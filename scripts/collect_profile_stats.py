#!/usr/bin/env python3
"""Collect a snapshot of GitHub statistics for the m-mehdi-sec profile."""

import argparse
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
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
from urllib.parse import quote, unquote_plus, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

if __package__:
    from .profile_projects import (COLLECTION_DEADLINE_SECONDS, REPOSITORY_NAME, primary_language, project_timestamp, project_url,
                                   validate_release, validated_projects, xml_text)
    from .profile_activity import (ACTIVITY_LIMIT, COMMIT_PAGE_SIZE, MAX_COMMIT_PAGES, COMMIT_SHA,
                                   commit_url, release_url, select_activity, validated_activity)
    from .collect_engineering import (ENGINEERING_MAX_SECONDS, EngineeringRequestError,
                                      collect_engineering, unavailable_engineering)
    from .profile_engineering_history import inventory_from_repositories
    from .profile_json import MAX_SNAPSHOT_BYTES, strict_json_loads
else:
    from profile_projects import (COLLECTION_DEADLINE_SECONDS, REPOSITORY_NAME, primary_language, project_timestamp, project_url,
                                  validate_release, validated_projects, xml_text)
    from profile_activity import (ACTIVITY_LIMIT, COMMIT_PAGE_SIZE, MAX_COMMIT_PAGES, COMMIT_SHA,
                                  commit_url, release_url, select_activity, validated_activity)
    from collect_engineering import (ENGINEERING_MAX_SECONDS, EngineeringRequestError,
                                     collect_engineering, unavailable_engineering)
    from profile_engineering_history import inventory_from_repositories
    from profile_json import MAX_SNAPSHOT_BYTES, strict_json_loads

LOGIN = "m-mehdi-sec"
PROFILE_REPOSITORY = f"{LOGIN}/{LOGIN}"
API_URL = "https://api.github.com"
API_VERSION = "2022-11-28"
RETRY_WAIT_BUDGET = 120
REVALIDATION_RESERVE_SECONDS = 60
REQUEST_TIMEOUT_SECONDS = 15
ENGINEERING_MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_TRAFFIC_BUCKETS = 15
TRAFFIC_REPORTING_LAG_DAYS = 3
LINGUIST_REVISION = "ebda35ed17a8c60935e25f0a9845507b1417e479"  # v9.8.2
LINGUIST_PATH = (
    "/repos/github-linguist/linguist/contents/lib/linguist/languages.yml"
    f"?ref={LINGUIST_REVISION}"
)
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


class CollectionDeadline(CollectionError):
    """The remaining collection time must be reserved for final verification."""


class InvalidGitHubResponse(CollectionError):
    """GitHub returned an unreadable response body."""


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


class RequestBudget:
    """Share a wall-clock deadline and outstanding rate-limit cooldowns."""

    def __init__(self, seconds):
        self.deadline = clock.monotonic() + seconds
        self.cooldowns = {}

    def remaining(self, reserve=0):
        remaining = self.deadline - clock.monotonic() - reserve
        if remaining <= 0:
            raise CollectionDeadline("Collection time budget exhausted.")
        return remaining

    def check(self, path, token, reserve):
        remaining = self.remaining(reserve)
        until, status = self.cooldowns.get(token, (0, 429))
        if clock.monotonic() < until:
            raise GitHubHTTPError(path, status, rate_limited=True)
        return remaining

    def defer(self, token, status, delay):
        self.cooldowns[token] = (clock.monotonic() + delay, status)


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
        return int(digits) if len(digits) <= 12 else float("inf")
    if header:
        try:
            retry_at = parsedate_to_datetime(header)
            if retry_at.tzinfo is not None:
                return max(0, retry_at.timestamp() - clock.time())
        except (OSError, ValueError, OverflowError):
            pass
    return None


def fetch(path, *, query=None, token=None, raw=False, wait=None, budget=None, reserve=0, max_bytes=MAX_SNAPSHOT_BYTES):
    if not path.startswith("/") or path.startswith("//"):
        raise CollectionError("Expected a relative GitHub API path.")
    headers = {
        "Accept": "application/vnd.github.raw+json" if raw else "application/vnd.github+json",
        "User-Agent": "m-mehdi-sec-profile-statistics",
        "X-GitHub-Api-Version": API_VERSION,
        "Cache-Control": "no-cache",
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
        timeout = min(REQUEST_TIMEOUT_SECONDS, budget.check(path, token, reserve)) if budget else REQUEST_TIMEOUT_SECONDS
        try:
            with OPENER.open(request, timeout=timeout) as response:
                # Successful responses can consume the last request in a rate window.
                response_headers = getattr(response, "headers", {})
                if budget and response_headers.get("X-RateLimit-Remaining") == "0":
                    reset = response_headers.get("X-RateLimit-Reset", "")
                    delay_until_reset = max(0, int(reset) - clock.time() + 1) if re.fullmatch(
                        r"[0-9]{1,12}", reset
                    ) else float("inf")
                    budget.defer(token, 429, delay_until_reset)
                if path == "/graphql" and "repo" in {
                    scope.strip() for scope in response_headers.get("X-OAuth-Scopes", "").split(",")
                }:
                    raise CollectionError("The statistics credential has the private-repository repo scope.")
                # Check the wall clock while consuming a response rather than
                # letting a slowly streaming body reset the socket timeout forever.
                chunks = []
                received = 0
                while True:
                    if budget:
                        budget.remaining(reserve)
                    chunk = response.read1(65536) if hasattr(response, "read1") else response.read(65536)
                    if not chunk:
                        break
                    received += len(chunk)
                    if received > max_bytes:
                        raise InvalidGitHubResponse("GitHub response exceeds the configured response size limit.")
                    chunks.append(chunk)
                data = b"".join(chunks)
                result = data.decode("utf-8") if raw else strict_json_loads(data)
                if budget:
                    budget.remaining(reserve)
                return result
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
                        if budget:
                            budget.remaining(reserve)
                        rate_limited = b"rate limit" in error.read(8192).lower()
                    except (CollectionDeadline, OSError, http.client.HTTPException):
                        # An unreadable 403 may be a secondary rate limit. Avoid
                        # immediately making another request with that credential.
                        if budget:
                            budget.defer(token, status, 60)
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
                    delay = float("inf")
            elif rate_limited and retry_after is None:
                delay = 60 * (2 ** attempt)
            can_wait = not budget or delay < budget.deadline - clock.monotonic() - reserve
            if not retryable or attempt == 2 or not can_wait or not wait(delay):
                if rate_limited and budget:
                    budget.defer(token, status, delay)
                raise GitHubHTTPError(path, status, rate_limited=rate_limited) from None
        except (OSError, http.client.HTTPException):
            if attempt == 2 or (budget and delay >= budget.remaining(reserve)) or not wait(delay):
                raise CollectionError(f"Could not complete the request for {path}.") from None
        except ValueError:
            raise InvalidGitHubResponse(f"GitHub returned an unreadable response for {path}.") from None


def engineering_request(path, *, wait, budget, reserve, credentials=()):
    """Use the shared transport for public-only, unauthenticated Actions reads."""
    if contains_credential(unquote_plus(path), credentials):
        raise EngineeringRequestError("invalid_metadata")
    try:
        return fetch(path, token=None, wait=wait, budget=budget, reserve=reserve,
                     max_bytes=ENGINEERING_MAX_RESPONSE_BYTES)
    except CollectionDeadline:
        raise EngineeringRequestError("deadline_exceeded") from None
    except GitHubHTTPError as error:
        reason = "rate_limited" if error.rate_limited else {
            401: "access_denied", 403: "access_denied", 404: "not_found",
        }.get(error.status, "request_failed")
        raise EngineeringRequestError(reason) from None
    except InvalidGitHubResponse:
        raise EngineeringRequestError("invalid_metadata") from None
    except (CollectionError, OSError):
        raise EngineeringRequestError("request_failed") from None


def contains_credential(snapshot, credentials):
    serialized = json.dumps(snapshot, ensure_ascii=False)
    return any(credential and json.dumps(credential, ensure_ascii=False)[1:-1] in serialized
               for credential in credentials)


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
    login, owner_id = user.get("login"), user.get("id")
    if not isinstance(login, str) or login.casefold() != LOGIN or type(owner_id) is not int or owner_id <= 0:
        raise CollectionError("GitHub returned an unexpected public account identity.")
    expected_count = as_count(user.get("public_repos"), "public repositories")
    repositories = {}
    identities = set()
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
            identity = repo.get("id")
            owner = as_dict(repo.get("owner"), "repository owner")
            owner_login = owner.get("login")
            if (
                not isinstance(name, str)
                or not REPOSITORY_NAME.fullmatch(name)
                or name in {".", ".."}
                or not isinstance(owner_login, str)
                or owner_login.casefold() != LOGIN
                or type(owner.get("id")) is not int or owner["id"] != owner_id
                or type(identity) is not int or identity <= 0 or identity in identities
                or repo.get("private") is not False
                or repo.get("visibility") != "public"
                or any(type(repo.get(flag)) is not bool for flag in ("fork", "archived", "disabled"))
            ):
                raise CollectionError("GitHub returned unexpected repository metadata.")
            if name.casefold() in repositories:
                raise CollectionError("The public repository listing contains a duplicate.")
            repositories[name.casefold()] = repo
            identities.add(identity)
        if len(repositories) > expected_count:
            break
        if len(page) < 100:
            break
        page_number += 1

    if len(repositories) != expected_count:
        raise CollectionError("GitHub's public repository count and listing disagree.")
    return expected_count, repositories.values()


def repository_identities(repositories):
    """Bind the public inventory to GitHub's stable IDs and qualification flags."""
    return {(
        repo["id"], repo["name"].casefold(), repo["owner"]["id"], repo["owner"]["login"].casefold(),
        repo["visibility"], repo["private"], repo["fork"], repo["archived"], repo["disabled"],
    ) for repo in repositories}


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


def project_languages(repositories, types, token, *, request=None, discovered=None):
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
                    f"GitHub reported an unclassified language in {name}. "
                    "Review the pinned Linguist catalog."
                )
            if types[language] == "programming":
                programming[language] = byte_count
        if programming:
            count += 1
            total.update(programming)
            if discovered is not None:
                discovered.append((repo, programming))
    return count, dict(total)


def latest_stable_release(name, token, *, request, release_events=None):
    """Select the newest publication across all release pages, ignoring drafts/prereleases."""
    seen = set()
    latest = None
    latest_key = None
    page_number = 1
    while True:
        path = f"/repos/{LOGIN}/{quote(name, safe='')}/releases?per_page=100&page={page_number}"
        page = request(path, token=token)
        if not isinstance(page, list) or len(page) > 100:
            raise CollectionError("Invalid project release page.")
        for item in page:
            release = as_dict(item, "project release")
            identifier = release.get("id")
            if (type(identifier) is not int or identifier <= 0 or identifier in seen
                    or any(type(release.get(flag)) is not bool for flag in ("draft", "prerelease"))):
                raise CollectionError("Invalid or duplicate release metadata.")
            seen.add(identifier)
            if release["draft"] or release["prerelease"]:
                continue
            candidate = {"tag": release.get("tag_name"), "published_at": release.get("published_at")}
            key = (validate_release(candidate), identifier)
            if latest_key is None or key > latest_key:
                latest, latest_key = candidate, key
            if release_events is not None:
                # Reuse the release listing already needed by the dashboard.
                # Keep only the best six release candidates across repositories.
                release_events.append({"kind": "release", "repository": name, "release_id": identifier,
                                       "tag": candidate["tag"], "timestamp": candidate["published_at"],
                                       "url": release_url(LOGIN, name, candidate["tag"])})
                release_events[:] = select_activity(release_events)
        if len(page) < 100:
            return latest
        page_number += 1


def collect_project_inventory(discovered, snapshot, token, *, request, release_events=None):
    if len(discovered) != snapshot["public_code_project_count"]:
        raise CollectionError("Project discovery did not match the qualifying project count.")
    items = []
    for repo, languages in discovered:
        name = repo["name"]
        url = project_url(LOGIN, name)
        published_url = repo.get("html_url")
        if not isinstance(published_url, str) or published_url.casefold() != url.casefold():
            raise CollectionError("Invalid project repository URL.")
        description = repo.get("description")
        if description is not None and not xml_text(description):
            raise CollectionError("Invalid project description.")
        description = " ".join(description.split()) if description is not None else ""
        items.append({
            "name": name,
            "url": url,
            "description": description or None,
            "language_bytes": languages,
            "primary_language": primary_language(languages),
            "pushed_at": repo.get("pushed_at"),
            "latest_stable_release": latest_stable_release(name, token, request=request, release_events=release_events),
        })
    inventory = {"schema_version": 1, "status": "complete", "observed_at": utc_string(datetime.now(timezone.utc)),
                 "items": items}
    # Validate the entire inventory before exposing any of it to the renderer.
    inventory["items"] = validated_projects(snapshot | {"projects": inventory})
    return inventory


def recent_project_commits(name, token, *, request):
    """Scan a bounded default-branch commit listing, verifying GitHub attribution."""
    events = []
    for page_number in range(1, MAX_COMMIT_PAGES + 1):
        # GitHub's list-commits endpoint defaults to the current default branch.
        # Its author query filter can omit commits whose returned GitHub author
        # is the account itself, so filter the observed identity locally.
        params = urlencode({"per_page": COMMIT_PAGE_SIZE, "page": page_number})
        path = f"/repos/{LOGIN}/{quote(name, safe='')}/commits?{params}"
        page = request(path, token=token)
        if not isinstance(page, list) or len(page) > COMMIT_PAGE_SIZE:
            raise CollectionError("Invalid development commit page.")
        for item in page:
            record = as_dict(item, "development commit")
            if "author" not in record:
                raise CollectionError("Missing GitHub commit author metadata.")
            if record["author"] is None:
                continue
            author = as_dict(record["author"], "GitHub commit author")
            login, kind = author.get("login"), author.get("type")
            if not isinstance(login, str) or not isinstance(kind, str):
                raise CollectionError("Invalid GitHub commit author metadata.")
            if kind != "User" or login.casefold() != LOGIN:
                continue
            sha = record.get("sha")
            commit = as_dict(record.get("commit"), "commit metadata")
            committer = as_dict(commit.get("committer"), "commit timestamp")
            message = commit.get("message")
            if not isinstance(sha, str) or not COMMIT_SHA.fullmatch(sha) or not isinstance(message, str):
                raise CollectionError("Invalid attributed commit metadata.")
            url = commit_url(LOGIN, name, sha)
            published_url = record.get("html_url")
            if not isinstance(published_url, str) or published_url.casefold() != url.casefold():
                raise CollectionError("Invalid canonical commit URL.")
            lines = message.splitlines()
            first_line = lines[0] if lines else ""
            project_timestamp(committer.get("date"))
            if not xml_text(first_line):
                raise CollectionError("Invalid commit message text.")
            events.append({"kind": "commit", "repository": name, "sha": sha,
                           "message": first_line, "author_login": login, "author_type": kind,
                           "timestamp": committer.get("date"), "url": url})
        events = select_activity(events)
        if len(page) < COMMIT_PAGE_SIZE or len(events) >= ACTIVITY_LIMIT:
            break
    return events


def collect_development_activity(snapshot, release_events, token, *, request):
    projects = validated_projects(snapshot)
    if projects is None:
        raise CollectionError("Complete project inventory is required for development activity.")
    events = list(release_events)
    for project in projects:
        events.extend(recent_project_commits(project["name"], token, request=request))
    activity = {"schema_version": 1, "status": "complete", "observed_at": utc_string(datetime.now(timezone.utc)),
                "items": select_activity(events)}
    validated_activity(snapshot | {"development_activity": activity})
    return activity


def traffic_metric(repo, metric, token, today, *, request):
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
        try:
            if not isinstance(timestamp, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T00:00:00Z", timestamp):
                raise ValueError
            day = date.fromisoformat(timestamp[:10])
        except ValueError:
            raise CollectionError(f"Invalid UTC midnight traffic timestamp for {path}.") from None
        if day > today or day in daily:
            raise CollectionError(
                f"Duplicate or future traffic date {day.isoformat()} for {path}."
            )
        daily[day] = as_count(row.get("count"), path)
        unique = as_count(row.get("uniques"), path)
        if unique > daily[day]:
            raise CollectionError(f"Inconsistent daily traffic counts for {path}.")
        daily_uniques.append(unique)

    if daily:
        first, last = min(daily), max(daily)
        if (last - first).days >= MAX_TRAFFIC_BUCKETS:
            raise CollectionError(
                f"Traffic dates span more than 15 UTC buckets for {path}: {first} through {last}."
            )
    if sum(daily.values()) != total or not max(daily_uniques, default=0) <= uniques <= sum(daily_uniques):
        raise CollectionError(f"Inconsistent traffic totals for {path}.")
    return {"count": total, "uniques": uniques, "daily": {day.isoformat(): value for day, value in daily.items()}}


def traffic_freshness(latest, today):
    if latest is None:
        return "no_observations"
    if (today - latest).days > TRAFFIC_REPORTING_LAG_DAYS:
        return "stale"
    return None


def repository_traffic(repositories, token, now, *, request=None):
    request = request or fetch
    repositories = list(repositories)
    names = set()
    for repo in repositories:
        name = repo.get("name") if isinstance(repo, dict) else None
        if (not isinstance(name, str) or not REPOSITORY_NAME.fullmatch(name)
                or name in {".", ".."} or name.casefold() in names):
            raise CollectionError("Invalid or duplicate traffic repository identity.")
        names.add(name.casefold())
    if now.tzinfo is None or now.utcoffset() is None:
        raise CollectionError("Traffic observation requires a timezone-aware timestamp.")
    now = now.astimezone(timezone.utc)
    today = now.date()
    reports = []
    covered = 0
    blocked = False
    for repo in repositories:
        name = repo["name"]
        report = {"repository": name, "issues": {}}
        reports.append(report)
        for metric in ("views", "clones"):
            if blocked:
                report["issues"][metric] = {"reason": "not_attempted"}
                continue
            try:
                endpoint = traffic_metric(name, metric, token, today, request=request)
            except GitHubHTTPError as error:
                reason = "rate_limited" if error.rate_limited else {
                    401: "authentication_failed", 403: "access_denied", 404: "access_or_not_found",
                }.get(error.status, "request_failed")
                report["issues"][metric] = {"reason": reason, "http_status": error.status}
                blocked = error.rate_limited or error.status == 401
                print(f"Traffic excluded for {name} {metric}: HTTP {error.status} ({reason}).", file=sys.stderr)
            except (CollectionError, OSError) as error:
                detail = str(error) if isinstance(error, CollectionError) else "Traffic request failed."
                report["issues"][metric] = {"reason": "invalid_or_unavailable", "detail": detail}
                blocked = isinstance(error, CollectionDeadline)
                print(f"Traffic excluded for {name} {metric}: {detail}", file=sys.stderr)
            else:
                report[metric] = endpoint
                last = max(endpoint["daily"], default=None)
                latest = date.fromisoformat(last) if last is not None else None
                reason = traffic_freshness(latest, today)
                if reason:
                    report["issues"][metric] = {"reason": reason, "latest_date": last}
                    detail = f"latest bucket {last} UTC" if last else "no explicit daily buckets"
                    print(f"Traffic excluded for {name} {metric}: {reason} ({detail}).", file=sys.stderr)
        if not report["issues"]:
            covered += 1
    return {
        "schema_version": 2,
        "observed_at": utc_string(now),
        "status": ("complete" if covered == len(reports) else "partial") if covered else "unavailable",
        "public_repository_count": len(reports),
        "covered_repository_count": covered,
        "repositories": reports,
    }


def collect(token, traffic_token=None, *, deadline_seconds=COLLECTION_DEADLINE_SECONDS):
    now = datetime.now(timezone.utc)
    budget = RequestBudget(deadline_seconds)
    wait = retry_waiter()
    reserve = min(REVALIDATION_RESERVE_SECONDS, deadline_seconds / 4)
    request = partial(fetch, wait=wait, budget=budget, reserve=reserve)
    contribution_stats = contributions(token, now, request=request)
    public_count, repositories = public_repositories(token, request=request)
    initial_inventory = repository_identities(repositories)
    discovered = []
    release_events = []
    try:
        # These required reads verify access to the pinned upstream catalog and
        # every eligible repository before a snapshot can be published.
        types = language_types(request(LINGUIST_PATH, raw=True, token=token))
        code_project_count, language_bytes = project_languages(repositories, types, token, request=request,
                                                               discovered=discovered)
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
            traffic = {"status": "unavailable", "reason": reason,
                       "covered_repository_count": 0, "public_repository_count": public_count}
        else:
            print(
                f'Traffic coverage: {traffic["covered_repository_count"]} of '
                f'{traffic["public_repository_count"]} public repositories.',
                file=sys.stderr,
            )
        snapshot["repository_traffic"] = traffic
    try:
        # Keep the existing statistics and traffic collection ahead of these
        # additional reads, using the same authenticated client and retry budget.
        snapshot["projects"] = collect_project_inventory(discovered, snapshot, token, request=request,
                                                         release_events=release_events)
    except (CollectionError, ValueError, OSError) as error:
        reason = str(error) if isinstance(error, (CollectionError, ValueError)) else "Project request failed."
        print(f"Project dashboard unavailable: {reason}", file=sys.stderr)
        snapshot["projects"] = {"schema_version": 1, "status": "unavailable"}
    try:
        snapshot["development_activity"] = collect_development_activity(snapshot, release_events, token, request=request)
    except (CollectionError, ValueError, OSError) as error:
        reason = str(error) if isinstance(error, (CollectionError, ValueError)) else "Development activity request failed."
        print(f"Development activity unavailable: {reason}", file=sys.stderr)
        snapshot["development_activity"] = {"schema_version": 1, "status": "unavailable"}
    # A formerly public repository may have been renamed, transferred or made
    # private while a more privileged credential was still able to read it.
    final_count, final_repositories = public_repositories(token, request=partial(fetch, wait=wait, budget=budget))
    if final_count != public_count or repository_identities(final_repositories) != initial_inventory:
        raise CollectionError("The public repository inventory changed during collection. Keeping the previous snapshot.")
    remaining = budget.remaining()

    # Mandatory statistics and their public-inventory verification are finished.
    # Public-only Actions requests cannot read a repository that has since gone
    # private or consume either authenticated credential's request allowance.
    def timestamp():
        return utc_string(datetime.now(timezone.utc))

    try:
        final_by_id = {repo["id"]: repo for repo in final_repositories}
        qualifying = [final_by_id[repo["id"]] for repo, _ in discovered]
        identity_inventory = inventory_from_repositories(qualifying)
        if contains_credential(identity_inventory, (token, traffic_token)):
            raise ValueError("Invalid engineering identity inventory.")
        snapshot["engineering_inventory"] = identity_inventory
        engineering = collect_engineering(
            qualifying, snapshot, timestamp=timestamp,
            request=partial(engineering_request, wait=wait, budget=budget,
                            reserve=max(0, remaining - ENGINEERING_MAX_SECONDS), credentials=(token, traffic_token)),
        )
        if contains_credential(engineering, (token, traffic_token)):
            raise ValueError("Invalid engineering metadata.")
    except (ValueError, EngineeringRequestError) as error:
        reason = error.reason if isinstance(error, EngineeringRequestError) else "invalid_metadata"
        engineering = unavailable_engineering(timestamp, reason)
    snapshot["engineering"] = engineering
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
    traffic_token = os.environ.get("PROFILE_TRAFFIC_TOKEN", "").strip()
    try:
        if not re.fullmatch(r"[!-~]+", token):
            raise CollectionError("Invalid GITHUB_TOKEN format.")
        snapshot = collect(token, traffic_token)
        # Never persist a collection credential, even if a malformed response
        # echoed it into an otherwise usable field.
        if contains_credential(snapshot, (token, traffic_token)):
            raise CollectionError("A collection credential appeared in the snapshot. No output was written.")
        write_snapshot(args.output, snapshot)
    except (CollectionError, OSError) as error:
        print(f"Profile statistics update failed: {error}", file=sys.stderr)
        return 1
    print(f"Wrote profile statistics to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
