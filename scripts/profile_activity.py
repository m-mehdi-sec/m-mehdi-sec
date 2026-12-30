"""Validation and deterministic selection of observed development activity."""

import re
from html import escape
from urllib.parse import quote

if __package__:
    from .profile_projects import collection_observation, project_timestamp, project_url, replace_generated_block, validated_projects, validate_release, xml_text
else:
    from profile_projects import collection_observation, project_timestamp, project_url, replace_generated_block, validated_projects, validate_release, xml_text


# Keep the bounded six-event observation and per-repository search compatible
# with existing verified snapshots. Only four events are presented.
ACTIVITY_LIMIT = 6
ACTIVITY_DISPLAY_LIMIT = 4
COMMIT_PAGE_SIZE = 30
MAX_COMMIT_PAGES = 3
COMMIT_SHA = re.compile(r"[0-9a-f]{40}")
ACTIVITY_LINKS_START = b"<!-- BEGIN GENERATED ACTIVITY LINKS -->"
ACTIVITY_LINKS_END = b"<!-- END GENERATED ACTIVITY LINKS -->"


def commit_url(login, repository, sha):
    return f"{project_url(login, repository)}/commit/{sha}"


def release_url(login, repository, tag):
    return f"{project_url(login, repository)}/releases/tag/{quote(tag, safe='')}"


def activity_identity(event):
    identifier = event["sha"] if event["kind"] == "commit" else str(event["release_id"])
    return event["repository"].casefold(), event["kind"], identifier


def select_activity(events):
    """Deduplicate by canonical event identity and use a stable timestamp tie-breaker."""
    unique = {}
    for event in events:
        identity = activity_identity(event)
        if identity in unique and unique[identity] != event:
            raise ValueError("Conflicting development activity records.")
        unique[identity] = event
    ordered = sorted(unique.values(), key=activity_identity)
    return sorted(ordered, key=lambda event: event["timestamp"], reverse=True)[:ACTIVITY_LIMIT]


def validated_activity(snapshot):
    """Validate complete bounded observations, or return None for unavailable/legacy data."""
    if snapshot is None or "development_activity" not in snapshot:
        return None
    activity = snapshot["development_activity"]
    if (not isinstance(activity, dict) or type(activity.get("schema_version")) is not int
            or activity["schema_version"] != 1):
        raise ValueError("Invalid development activity schema.")
    if activity.get("status") == "unavailable" and "items" not in activity:
        return None
    projects = validated_projects(snapshot)
    items = activity.get("items")
    if activity.get("status") != "complete" or projects is None or not isinstance(items, list):
        raise ValueError("Incomplete development activity observation.")
    observed = collection_observation(snapshot, activity.get("observed_at"))
    if observed < project_timestamp(snapshot["projects"]["observed_at"]):
        raise ValueError("Development activity predates project collection.")
    if len(items) > ACTIVITY_LIMIT:
        raise ValueError("Development activity exceeds the observation limit.")
    login = snapshot["github_login"]
    by_name = {item["name"]: item for item in projects}
    for event in items:
        if not isinstance(event, dict) or not isinstance(event.get("repository"), str):
            raise ValueError("Invalid development activity record.")
        repository = event["repository"]
        if repository not in by_name or project_timestamp(event.get("timestamp")) > observed:
            raise ValueError("Activity must belong to a qualifying project and precede observation.")
        if event.get("kind") == "commit":
            sha, message = event.get("sha"), event.get("message")
            author = event.get("author_login")
            if (not isinstance(sha, str) or not COMMIT_SHA.fullmatch(sha)
                    or not isinstance(author, str) or author.casefold() != login.casefold()
                    or event.get("author_type") != "User"
                    or not xml_text(message) or message != (message.splitlines() or [""])[0]
                    or event.get("url") != commit_url(login, repository, sha)):
                raise ValueError("Invalid attributed commit metadata.")
        elif event.get("kind") == "release":
            tag = event.get("tag")
            validate_release({"tag": tag, "published_at": event.get("timestamp")})
            identifier = event.get("release_id")
            latest = by_name[repository]["latest_stable_release"]
            if (type(identifier) is not int or identifier <= 0 or latest is None
                    or event["timestamp"] > latest["published_at"]
                    or event.get("url") != release_url(login, repository, tag)):
                raise ValueError("Invalid stable release activity metadata.")
        else:
            raise ValueError("Unknown development activity kind.")
    if items != select_activity(items):
        raise ValueError("Development activity must be unique and chronologically ordered.")
    return items


def displayed_activity(events):
    """Select recent rows from the complete, chronologically ordered observation."""
    return events[:ACTIVITY_DISPLAY_LIMIT]


def replace_activity_links(readme, events):
    """Generate compact direct links from the same validated events as the card."""
    links = []
    for event in displayed_activity(events):
        detail = event["sha"][:12] if event["kind"] == "commit" else event["tag"]
        label = f"{event['kind'].capitalize()} · {event['repository']} · {detail}"
        label = re.sub(r"([\\`*_\[\]])", r"\\\1", escape(label, quote=False))
        links.append(f"[{label}]({event['url']})")
    content = "**Activity links**\n\n" + " · ".join(links) if links else "No qualifying development activity was observed."
    return replace_generated_block(readme, ACTIVITY_LINKS_START, ACTIVITY_LINKS_END, content)
