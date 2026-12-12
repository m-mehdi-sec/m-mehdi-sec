#!/usr/bin/env python3
"""Collect a snapshot of GitHub statistics for the m-mehdi-sec profile."""

import argparse
from collections import Counter
from datetime import datetime, time, timedelta, timezone
from email.utils import parsedate_to_datetime
from functools import partial
import http.client
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time as clock
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener


LOGIN = "m-mehdi-sec"
PROFILE_REPOSITORY = f"{LOGIN}/{LOGIN}"
API_URL = "https://api.github.com"
API_VERSION = "2022-11-28"
RETRY_WAIT_BUDGET = 120
MAX_TRAFFIC_BUCKETS = 15
TRAFFIC_REPORTING_LAG_DAYS = 3
LINGUIST_REVISION = "ebda35ed17a8c60935e25f0a9845507b1417e479"  # v9.8.2
LINGUIST_PATH = (
    "/repos/github-linguist/linguist/contents/lib/linguist/languages.yml"
    f"?ref={LINGUIST_REVISION}"
)
REPOSITORY_NAME = re.compile(r"[A-Za-z0-9._-]+")
CONTRIBUTIONS_QUERY = """
query ProfileContributions($login: String!, $from: DateTime!, $to: DateTime!) {
  user(login: $login) {
    login
    contributionsCollection(from: $from, to: $to) {
      contributionCalendar { totalContributions }
    }
  }
}
"""


class CollectionError(Exception):
    """A complete, trustworthy snapshot could not be collected."""


class GitHubHTTPError(CollectionError):
    def __init__(self, path, status, *, rate_limited):
        self.status = status
        self.rate_limited = rate_limited
        detail = " (rate limited)" if rate_limited else ""
        super().__init__(f"GitHub returned HTTP {status}{detail} for {path}.")


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = build_opener(NoRedirects())


def retry_waiter():
    remaining = RETRY_WAIT_BUDGET

    def wait(delay):
        nonlocal remaining
        if delay > remaining:
            return False
        remaining -= delay
        clock.sleep(delay)
        return True

    return wait


def retry_after_seconds(header):
    if re.fullmatch(r"[0-9]+", header):
        digits = header.lstrip("0") or "0"
        # A longer delay exceeds the entire run budget without parsing a huge integer.
        return int(digits) if len(digits) <= 12 else RETRY_WAIT_BUDGET + 1
    if header:
        try:
            retry_at = parsedate_to_datetime(header)
            if retry_at.tzinfo is not None:
                return max(0, retry_at.timestamp() - clock.time())
        except (OSError, ValueError, OverflowError):
            pass
    return None


def fetch(path, *, query=None, token=None, raw=False, wait=None):
    if not path.startswith("/") or path.startswith("//"):
        raise CollectionError("Expected a relative GitHub API path.")
    headers = {
        "Accept": "application/vnd.github.raw+json" if raw else "application/vnd.github+json",
        "User-Agent": "m-mehdi-sec-profile-statistics",
        "X-GitHub-Api-Version": API_VERSION,
    }
    body = None
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    if query is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(query).encode("utf-8")
    request = Request(API_URL + path, data=body, headers=headers)
    wait = wait or retry_waiter()

    for attempt in range(3):
        delay = 2 ** attempt
        try:
            with OPENER.open(request, timeout=15) as response:
                return response.read().decode("utf-8") if raw else json.load(response)
        except HTTPError as error:
            status = error.code
            retry_header = error.headers.get("Retry-After", "")
            retry_after = retry_after_seconds(retry_header)
            reset = error.headers.get("X-RateLimit-Reset", "")
            exhausted = error.headers.get("X-RateLimit-Remaining") == "0"
            rate_limited = status == 429 or (status == 403 and (bool(retry_header) or exhausted))
            with error:
                # GitHub can signal a secondary limit in a 403 body without a retry header.
                if status == 403 and not rate_limited:
                    try:
                        rate_limited = b"rate limit" in error.read(8192).lower()
                    except (OSError, http.client.HTTPException):
                        raise CollectionError(f"Could not classify GitHub HTTP 403 for {path}.") from None
            retryable = rate_limited or status in {500, 502, 503, 504}
            if retry_after is not None:
                delay = max(delay, retry_after)
            if rate_limited and exhausted:
                if re.fullmatch(r"[0-9]{1,12}", reset):
                    delay = max(delay, int(reset) - clock.time() + 1)
                elif retry_after is None:
                    # The primary window is exhausted and its reset is unknown.
                    retryable = False
            elif rate_limited and retry_after is None:
                delay = 60 * (2 ** attempt)
            if not retryable or attempt == 2 or not wait(delay):
                raise GitHubHTTPError(path, status, rate_limited=rate_limited) from None
        except (OSError, http.client.HTTPException):
            if attempt == 2 or not wait(delay):
                raise CollectionError(f"Could not complete the request for {path}.") from None
        except ValueError:
            raise CollectionError(f"GitHub returned an unreadable response for {path}.") from None


def as_dict(value, context):
    if not isinstance(value, dict):
        raise CollectionError(f"Invalid GitHub response for {context}.")
    return value


def as_count(value, context):
    if type(value) is not int or value < 0:
        raise CollectionError(f"Invalid count for {context}.")
    return value


def utc_string(value):
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def contributions(token, now, *, request=None):
    request = request or fetch
    midnight = datetime.combine(now.date(), time.min, tzinfo=timezone.utc)
    start = utc_string(midnight - timedelta(days=364))
    end = utc_string(now)
    response = as_dict(
        request(
            "/graphql",
            query={
                "query": CONTRIBUTIONS_QUERY,
                "variables": {"login": LOGIN, "from": start, "to": end},
            },
            token=token,
        ),
        "contribution query",
    )
    if response.get("errors"):
        raise CollectionError(
            "GitHub GraphQL reported errors for the contribution query. "
            "Check the Actions token or the PROFILE_STATS_TOKEN secret."
        )
    data = as_dict(response.get("data"), "contribution data")
    user = as_dict(data.get("user"), "contribution user")
    login = user.get("login")
    if not isinstance(login, str) or login.casefold() != LOGIN:
        raise CollectionError("The contribution query returned an unexpected account.")
    collection = as_dict(user.get("contributionsCollection"), "contributions collection")
    calendar = as_dict(collection.get("contributionCalendar"), "contribution calendar")
    return {
        "from": start,
        "to": end,
        "total": as_count(calendar.get("totalContributions"), "calendar contributions"),
    }


def public_repositories(token, *, request=None):
    request = request or fetch
    user_path = f"/users/{LOGIN}"
    user = as_dict(request(user_path, token=token), "public user")
    expected_count = as_count(user.get("public_repos"), "public repositories")
    repositories = {}
    page_number = 1
    while True:
        params = urlencode(
            {
                "type": "owner",
                "sort": "full_name",
                "direction": "asc",
                "per_page": 100,
                "page": page_number,
            }
        )
        page = request(f"{user_path}/repos?{params}", token=token)
        if not isinstance(page, list) or len(page) > 100:
            raise CollectionError("GitHub returned an invalid repository page.")
        for item in page:
            repo = as_dict(item, "public repository")
            name = repo.get("name")
            owner = as_dict(repo.get("owner"), "repository owner")
            owner_login = owner.get("login")
            if (
                not isinstance(name, str)
                or not REPOSITORY_NAME.fullmatch(name)
                or name in {".", ".."}
                or not isinstance(owner_login, str)
                or owner_login.casefold() != LOGIN
                or repo.get("private") is not False
                or repo.get("visibility") != "public"
                or any(type(repo.get(flag)) is not bool for flag in ("fork", "archived", "disabled"))
            ):
                raise CollectionError("GitHub returned unexpected repository metadata.")
            if name.casefold() in repositories:
                raise CollectionError("The public repository listing contains a duplicate.")
            repositories[name.casefold()] = repo
        if len(repositories) > expected_count:
            break
        if len(page) < 100:
            break
        page_number += 1

    if len(repositories) != expected_count:
        raise CollectionError("GitHub's public repository count and listing disagree.")
    return expected_count, repositories.values()


def language_types(catalog):
    """Read only the top-level names and their direct type fields in Linguist."""
    types = {}
    names = set()
    current_name = None
    for line in catalog.splitlines():
        if not line or line.isspace() or line.startswith("#") or line in {"---", "..."}:
            continue
        if not line.startswith(" "):
            if not line.endswith(":") or ":" in line[:-1]:
                raise CollectionError("The pinned Linguist catalog format has changed.")
            current_name = line[:-1]
            if not current_name or current_name in names:
                raise CollectionError("The Linguist catalog contains an invalid language name.")
            names.add(current_name)
        elif line.startswith("  type: "):
            kind = line.removeprefix("  type: ")
            if (
                current_name is None
                or current_name in types
                or kind not in {"programming", "markup", "prose", "data"}
            ):
                raise CollectionError("The Linguist catalog contains an invalid language type.")
            types[current_name] = kind
    if not types or names != types.keys():
        raise CollectionError("The Linguist catalog is missing language classifications.")
    return types


def project_languages(repositories, types, token, *, request=None):
    request = request or fetch
    count = 0
    total = Counter()
    for repo in repositories:
        name = repo["name"]
        if f"{LOGIN}/{name.casefold()}" == PROFILE_REPOSITORY or any(
            repo[flag] for flag in ("fork", "archived", "disabled")
        ):
            continue
        path = f"/repos/{LOGIN}/{quote(name, safe='')}/languages"
        languages = as_dict(request(path, token=token), f"languages in {name}")
        programming = {}
        for language, value in languages.items():
            byte_count = as_count(value, f"language bytes in {name}")
            if byte_count == 0:
                continue
            if language not in types:
                raise CollectionError(
                    f"GitHub reported an unclassified language in {name}: {language!r}. "
                    "Review the pinned Linguist catalog."
                )
            if types[language] == "programming":
                programming[language] = byte_count
        if programming:
            count += 1
            total.update(programming)
    return count, dict(total)


def traffic_metric(repo, metric, token, dates, *, request):
    path = f"/repos/{LOGIN}/{quote(repo, safe='')}/traffic/{metric}?per=day"
    response = as_dict(request(path, token=token), path)
    total = as_count(response.get("count"), path)
    uniques = as_count(response.get("uniques"), path)
    rows = response.get(metric)
    if not isinstance(rows, list) or len(rows) > MAX_TRAFFIC_BUCKETS:
        raise CollectionError(f"Invalid daily traffic rows for {path}.")

    daily = {}
    daily_uniques = []
    for row in rows:
        row = as_dict(row, path)
        timestamp = row.get("timestamp")
        if not isinstance(timestamp, str) or timestamp not in dates or timestamp in daily:
            safe_timestamp = "<invalid timestamp>"
            if isinstance(timestamp, str) and re.fullmatch(
                r"\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:[Zz]|[+-]\d{2}:\d{2})",
                timestamp,
            ):
                safe_timestamp = timestamp
            raise CollectionError(
                f"Invalid, duplicate, or out-of-window traffic date {safe_timestamp} for {path}. "
                f"Expected UTC midnight from {dates[0]} through {dates[-1]}."
            )
        daily[timestamp] = as_count(row.get("count"), path)
        unique = as_count(row.get("uniques"), path)
        if unique > daily[timestamp]:
            raise CollectionError(f"Inconsistent daily traffic counts for {path}.")
        daily_uniques.append(unique)

    if daily:
        first, last = min(daily), max(daily)
        if dates.index(last) - dates.index(first) >= MAX_TRAFFIC_BUCKETS:
            raise CollectionError(
                f"Traffic dates span more than 15 UTC buckets for {path}: {first} through {last}."
            )
    if sum(daily.values()) != total or not max(daily_uniques, default=0) <= uniques <= sum(daily_uniques):
        raise CollectionError(f"Inconsistent traffic totals for {path}.")
    return total, uniques, daily


def repository_traffic(repositories, token, now, *, request=None):
    request = request or fetch
    midnight = datetime.combine(now.astimezone(timezone.utc).date(), time.min, tzinfo=timezone.utc)
    # GitHub's 14-day window can span 15 UTC dates, plus a bounded reporting lag.
    earliest_offset = MAX_TRAFFIC_BUCKETS - 1 + TRAFFIC_REPORTING_LAG_DAYS
    dates = [utc_string(midnight - timedelta(days=offset)) for offset in range(earliest_offset, -1, -1)]
    totals = Counter()
    daily_views = Counter()
    daily_clones = Counter()
    excluded = []
    covered = 0
    for repo in repositories:
        name = repo["name"]
        try:
            views, visitors, view_days = traffic_metric(name, "views", token, dates, request=request)
            clones, cloners, clone_days = traffic_metric(name, "clones", token, dates, request=request)
        except GitHubHTTPError as error:
            if error.rate_limited or error.status not in {403, 404}:
                raise
            reason = "access_denied" if error.status == 403 else "access_or_not_found"
            excluded.append({
                "repository": name,
                "http_status": error.status,
                "reason": reason,
            })
            print(f"Traffic excluded for {name}: HTTP {error.status} ({reason}).", file=sys.stderr)
            continue
        covered += 1
        totals.update(views=views, clones=clones,
                      summed_repository_unique_visitors=visitors,
                      summed_repository_unique_cloners=cloners)
        daily_views.update(view_days)
        daily_clones.update(clone_days)

    # Keep the union when GitHub returns different windows for covered repos.
    reported_dates = daily_views.keys() | daily_clones.keys()
    first = min(reported_dates, default=dates[-14])
    start = dates.index(min(first, dates[-14]))
    stop = len(dates)
    if first < dates[-MAX_TRAFFIC_BUCKETS]:
        # A lagged-only response should not imply traffic was measured through
        # today. Keep at least 14 buckets when GitHub omits quiet dates.
        stop = max(start + 14, dates.index(max(reported_dates)) + 1)
    dates = dates[start:stop]
    end = datetime.fromisoformat(dates[-1].replace("Z", "+00:00")) + timedelta(days=1)
    has_data = covered > 0 or not excluded
    keys = ("views", "clones", "summed_repository_unique_visitors", "summed_repository_unique_cloners")
    return {
        "status": "complete" if not excluded else ("partial" if covered else "unavailable"),
        "window_start": dates[0],
        "window_end_exclusive": utc_string(end),
        "public_repository_count": covered + len(excluded),
        "covered_repository_count": covered,
        "excluded_repositories": excluded,
        "totals": {key: totals[key] for key in keys} if has_data else None,
        "daily": [
            {"date": timestamp[:10], "views": daily_views[timestamp], "clones": daily_clones[timestamp]}
            for timestamp in dates
        ] if has_data else None,
        "unique_counts_note": "Sums of GitHub's per-repository unique counts, not globally unique individuals.",
    }


def collect(token, traffic_token=None):
    now = datetime.now(timezone.utc)
    request = partial(fetch, wait=retry_waiter())
    contribution_stats = contributions(token, now, request=request)
    public_count, repositories = public_repositories(token, request=request)
    try:
        # These required reads verify access to the pinned upstream catalog and
        # every eligible repository before a snapshot can be published.
        types = language_types(request(LINGUIST_PATH, raw=True, token=token))
        code_project_count, language_bytes = project_languages(repositories, types, token, request=request)
    except GitHubHTTPError as error:
        if error.status in {403, 404} and not error.rate_limited:
            raise CollectionError(
                f"{error} Verify the statistics credential can read the required public repositories."
            ) from None
        raise
    snapshot = {
        "schema_version": 1,
        "github_login": LOGIN,
        "collected_at": utc_string(now),
        "contributions": contribution_stats,
        "public_repository_count": public_count,
        "public_code_project_count": code_project_count,
        "language_bytes": language_bytes,
        "language_total_bytes": sum(language_bytes.values()),
    }
    if traffic_token:
        try:
            if not re.fullmatch(r"[!-~]+", traffic_token):
                raise CollectionError("Invalid PROFILE_TRAFFIC_TOKEN format.")
            traffic = repository_traffic(repositories, traffic_token, datetime.now(timezone.utc), request=request)
        except (CollectionError, OSError) as error:
            reason = str(error) if isinstance(error, CollectionError) else "Traffic request failed."
            print(f"Repository traffic unavailable: {reason}", file=sys.stderr)
            traffic = {"status": "unavailable", "reason": reason, "totals": None, "daily": None}
        else:
            print(
                f'Traffic coverage: {traffic["covered_repository_count"]} of '
                f'{traffic["public_repository_count"]} public repositories.',
                file=sys.stderr,
            )
        snapshot["repository_traffic"] = traffic
    return snapshot


def write_snapshot(path, snapshot):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=path.parent, delete=False
        ) as temporary:
            temporary_path = Path(temporary.name)
            json.dump(snapshot, temporary, ensure_ascii=False, indent=2, sort_keys=True)
            temporary.write("\n")
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="Destination JSON file")
    args = parser.parse_args()
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not token:
        parser.exit(1, "Set GITHUB_TOKEN in the environment for the GitHub GraphQL API.\n")
    try:
        snapshot = collect(token, os.environ.get("PROFILE_TRAFFIC_TOKEN", "").strip())
        write_snapshot(args.output, snapshot)
    except (CollectionError, OSError) as error:
        print(f"Profile statistics update failed: {error}", file=sys.stderr)
        return 1
    print(f"Wrote profile statistics to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
