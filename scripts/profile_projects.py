"""Shared project inventory validation and generated README navigation."""

from collections import Counter
from datetime import datetime, timedelta
import re


REPOSITORY_NAME = re.compile(r"[A-Za-z0-9._-]{1,100}")
LINKS_START = b"<!-- BEGIN GENERATED PROJECT LINKS -->"
LINKS_END = b"<!-- END GENERATED PROJECT LINKS -->"
PROJECT_DISPLAY_LIMIT = 5
COLLECTION_DEADLINE_SECONDS = 420
COLLECTION_STEP_TIMEOUT_SECONDS = 480


def project_timestamp(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", value):
        raise ValueError("Invalid project UTC timestamp.")
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def collection_observation(snapshot, value, *, attempted=False):
    observed = project_timestamp(value)
    collected = project_timestamp(snapshot.get("collected_at"))
    limit = COLLECTION_STEP_TIMEOUT_SECONDS if attempted else COLLECTION_DEADLINE_SECONDS
    if not timedelta(0) <= observed - collected <= timedelta(seconds=limit):
        raise ValueError("Observation is outside the collection window.")
    return observed


def xml_text(value):
    """Accept only characters that can be represented in XML 1.0."""
    return isinstance(value, str) and all(
        ch in "\t\n\r" or 0x20 <= ord(ch) <= 0xD7FF or
        0xE000 <= ord(ch) <= 0xFFFD or 0x10000 <= ord(ch) <= 0x10FFFF
        for ch in value
    )


def primary_language(languages):
    return min(languages, key=lambda name: (-languages[name], name.casefold(), name))


def project_url(login, name):
    return f"https://github.com/{login}/{name}"


def validate_release(release):
    if not isinstance(release, dict):
        raise ValueError("Invalid stable release metadata.")
    tag = release.get("tag")
    if not xml_text(tag) or not tag or any(ch.isspace() for ch in tag):
        raise ValueError("Invalid stable release tag.")
    return project_timestamp(release.get("published_at"))


def validated_projects(snapshot):
    """Return a complete inventory ordered by push date, or None if unavailable.

    Version 1 statistics snapshots without project metadata remain usable.
    A claimed complete inventory must reconcile with the base language totals.
    """
    if snapshot is None or "projects" not in snapshot:
        return None
    inventory = snapshot["projects"]
    if not isinstance(inventory, dict) or type(inventory.get("schema_version")) is not int or inventory["schema_version"] != 1:
        raise ValueError("Invalid project inventory schema.")
    if inventory.get("status") == "unavailable" and "items" not in inventory:
        return None
    items = inventory.get("items")
    if inventory.get("status") != "complete" or not isinstance(items, list):
        raise ValueError("Incomplete project inventory.")
    observed = collection_observation(snapshot, inventory.get("observed_at"))
    login = snapshot["github_login"]
    if len(items) != snapshot["public_code_project_count"]:
        raise ValueError("Project inventory count does not match the qualifying project count.")
    names = set()
    totals = Counter()
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Invalid project metadata.")
        name = item.get("name")
        if (not isinstance(name, str) or not REPOSITORY_NAME.fullmatch(name) or name in {".", ".."}
                or name.casefold() == login.casefold() or name.casefold() in names
                or item.get("url") != project_url(login, name)):
            raise ValueError("Invalid or duplicate project identity.")
        names.add(name.casefold())
        description = item.get("description")
        if description is not None and (not xml_text(description) or not description.strip()):
            raise ValueError("Invalid project description.")
        languages = item.get("language_bytes")
        if not isinstance(languages, dict) or not languages or any(
            not isinstance(language, str) or not language or language != language.strip()
            or not language.isprintable() or not xml_text(language)
            or type(size) is not int or size <= 0 for language, size in languages.items()
        ):
            raise ValueError("Invalid project programming language bytes.")
        if item.get("primary_language") != primary_language(languages):
            raise ValueError("Project primary language does not match its byte counts.")
        totals.update(languages)
        pushed = item.get("pushed_at")
        if pushed is not None and project_timestamp(pushed) > observed:
            raise ValueError("Project push timestamp is after collection.")
        if "latest_stable_release" not in item:
            raise ValueError("Missing stable release observation.")
        release = item["latest_stable_release"]
        if release is not None and validate_release(release) > observed:
            raise ValueError("Project release timestamp is after collection.")
    if dict(totals) != snapshot["language_bytes"]:
        raise ValueError("Project language totals do not match the statistics snapshot.")
    # Two stable sorts give descending push time and ascending name on ties.
    ordered = sorted(items, key=lambda item: (item["name"].casefold(), item["name"]))
    return sorted(ordered, key=lambda item: item.get("pushed_at") or "", reverse=True)


def displayed_projects(projects):
    """Select recent rows from the complete, push-ordered validated inventory."""
    return projects[:PROJECT_DISPLAY_LIMIT]


def replace_project_links(readme, projects, *, login="m-mehdi-sec"):
    """Replace only the generated block with links matching the dashboard rows."""
    selected = displayed_projects(projects)
    heading = f"**Repository links** · Showing {len(selected):,} of {len(projects):,} projects"
    if selected:
        links = []
        for project in selected:
            label = project["name"].replace("_", "\\_")
            links.append(f"[{label}]({project['url']})")
        content = " · ".join(links)
    else:
        content = "No qualifying public code projects were found."
    content = (f"{heading}\n\n{content}\n\n"
               f"[View all public repositories](https://github.com/{login}?tab=repositories&type=public)")
    return replace_generated_block(readme, LINKS_START, LINKS_END, content)


def replace_generated_block(readme, start_marker, end_marker, content):
    if readme.count(start_marker) != 1 or readme.count(end_marker) != 1:
        raise ValueError("Expected exactly one generated links block in README.")
    start = re.search(rb"(?m)^" + re.escape(start_marker) + rb"(\r?\n)", readme)
    end = re.search(rb"(?m)^" + re.escape(end_marker) + rb"\r?$", readme)
    if start is None or end is None or start.end() > end.start():
        raise ValueError("Invalid generated links block boundaries.")
    newline = start.group(1)
    return readme[:start.end()] + newline + content.encode("utf-8").replace(b"\n", newline) + newline * 2 + readme[end.start():]
