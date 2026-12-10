#!/usr/bin/env python3
"""Collect a snapshot of GitHub statistics for the m-mehdi-sec profile."""

import argparse
from collections import Counter
from datetime import datetime, time, timedelta, timezone
import http.client
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time as clock
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener


LOGIN = "m-mehdi-sec"
PROFILE_REPOSITORY = f"{LOGIN}/{LOGIN}"
API_URL = "https://api.github.com"
API_VERSION = "2022-11-28"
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


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = build_opener(NoRedirects())


def fetch(path, *, query=None, token=None, raw=False):
    headers = {
        "Accept": "application/vnd.github.raw+json" if raw else "application/vnd.github+json",
        "User-Agent": "m-mehdi-sec-profile-statistics",
        "X-GitHub-Api-Version": API_VERSION,
    }
    body = None
    if query is not None:
        headers["Authorization"] = f"Bearer {token}"
        headers["Content-Type"] = "application/json"
        body = json.dumps(query).encode("utf-8")
    request = Request(API_URL + path, data=body, headers=headers)

    for attempt in range(3):
        delay = 2 ** attempt
        try:
            with OPENER.open(request, timeout=15) as response:
                return response.read().decode("utf-8") if raw else json.load(response)
        except HTTPError as error:
            status = error.code
            retry_after = error.headers.get("Retry-After", "")
            reset = error.headers.get("X-RateLimit-Reset", "")
            exhausted = error.headers.get("X-RateLimit-Remaining") == "0"
            error.close()
            retryable = status in {429, 500, 502, 503, 504} or (
                status == 403 and (bool(retry_after) or exhausted)
            )
            if retry_after.isdecimal():
                delay = max(delay, int(retry_after))
            elif status == 429 and not exhausted:
                delay = 60
            if status in {403, 429} and exhausted and reset.isdecimal():
                delay = max(delay, int(reset) - int(clock.time()) + 1)
            if not retryable or attempt == 2 or delay > 60:
                raise CollectionError(f"GitHub returned HTTP {status} for {path}.") from None
        except (URLError, TimeoutError, ConnectionError, http.client.HTTPException):
            if attempt == 2:
                raise CollectionError(f"Could not complete the request for {path}.") from None
        except ValueError:
            raise CollectionError(f"GitHub returned an unreadable response for {path}.") from None
        clock.sleep(delay)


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


def contributions(token, now):
    midnight = datetime.combine(now.date(), time.min, tzinfo=timezone.utc)
    start = utc_string(midnight - timedelta(days=365))
    end = utc_string(midnight - timedelta(seconds=1))
    response = as_dict(
        fetch(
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


def public_repositories():
    user_path = f"/users/{LOGIN}"
    user = as_dict(fetch(user_path), "public user")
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
        page = fetch(f"{user_path}/repos?{params}")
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


def project_languages(repositories, types):
    count = 0
    total = Counter()
    for repo in repositories:
        name = repo["name"]
        if f"{LOGIN}/{name.casefold()}" == PROFILE_REPOSITORY or any(
            repo[flag] for flag in ("fork", "archived", "disabled")
        ):
            continue
        path = f"/repos/{LOGIN}/{quote(name, safe='')}/languages"
        languages = as_dict(fetch(path), f"languages in {name}")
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


def collect(token):
    now = datetime.now(timezone.utc)
    contribution_stats = contributions(token, now)
    public_count, repositories = public_repositories()
    types = language_types(fetch(LINGUIST_PATH, raw=True))
    code_project_count, language_bytes = project_languages(repositories, types)
    return {
        "schema_version": 1,
        "github_login": LOGIN,
        "collected_at": utc_string(now),
        "contributions": contribution_stats,
        "public_repository_count": public_count,
        "public_code_project_count": code_project_count,
        "language_bytes": language_bytes,
        "language_total_bytes": sum(language_bytes.values()),
    }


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
        snapshot = collect(token)
        write_snapshot(args.output, snapshot)
    except (CollectionError, OSError) as error:
        print(f"Profile statistics update failed: {error}", file=sys.stderr)
        return 1
    print(f"Wrote profile statistics to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
