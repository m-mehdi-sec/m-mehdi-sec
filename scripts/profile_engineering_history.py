"""Reconcile last-valid public engineering evidence against verified repository identities."""

import json

if __package__:
    from .profile_engineering import (PROFILE_OWNER, require_fields, valid_default_branch, valid_id,
                                      validated_engineering)
    from .profile_engineering_evidence import validate_catalog_item
    from .profile_json import read_json_file
    from .profile_projects import REPOSITORY_NAME, project_timestamp
else:
    from profile_engineering import (PROFILE_OWNER, require_fields, valid_default_branch, valid_id,
                                     validated_engineering)
    from profile_engineering_evidence import validate_catalog_item
    from profile_json import read_json_file
    from profile_projects import REPOSITORY_NAME, project_timestamp


HISTORY_FILE = "security-engineering-evidence.json"


def identity(item):
    return {key: item[key] for key in ("name", "repository_id", "default_branch")}


def inventory_from_repositories(repositories):
    return sorted([{"name": repo["name"], "repository_id": repo["id"],
                    "default_branch": repo.get("default_branch") if valid_default_branch(repo.get("default_branch")) else None}
                   for repo in repositories], key=lambda item: item["name"])


def validated_inventory(snapshot, *, projects=None, engineering=None):
    """Current identities come from the collector's final verified public inventory."""
    if "engineering_inventory" not in snapshot:
        return None
    items = snapshot["engineering_inventory"]
    if not isinstance(items, list) or len(items) != snapshot["public_code_project_count"]:
        raise ValueError("Invalid engineering identity inventory.")
    names, ids = set(), set()
    for item in items:
        require_fields(item, ("name", "repository_id", "default_branch"), "engineering identity")
        name, identifier, branch = item["name"], item["repository_id"], item["default_branch"]
        if (not isinstance(name, str) or not REPOSITORY_NAME.fullmatch(name) or name in {".", ".."}
                or name.casefold() == PROFILE_OWNER or name.casefold() in names or not valid_id(identifier)
                or identifier in ids or (branch is not None and not valid_default_branch(branch))):
            raise ValueError("Invalid or duplicate engineering identity.")
        names.add(name.casefold())
        ids.add(identifier)
    if items != sorted(items, key=lambda item: item["name"]):
        raise ValueError("Engineering identity inventory is not canonical.")
    if projects is not None and {item["name"] for item in items} != {item["name"] for item in projects}:
        raise ValueError("Engineering identity inventory differs from projects.")
    if engineering is not None and engineering["items"] is not None:
        if items != sorted(map(identity, engineering["items"]), key=lambda item: item["name"]):
            raise ValueError("Engineering observation differs from verified identities.")
    return items


def item_failed(item):
    ci = item["ci"]
    run = ci["latest_completed_run"]
    return (ci["status"] == "unavailable" or (run is not None and run["status"] == "unavailable")
            or any(evidence["status"] == "unavailable" for evidence in item["curated"].values()))


def ci_failed(item):
    ci = item["ci"]
    run = ci["latest_completed_run"]
    return ci["status"] == "unavailable" or (run is not None and run["status"] == "unavailable")


def known_run(item):
    run = item["ci"]["latest_completed_run"]
    return run is not None and run["status"] in {"observed", "none"}


def known_run_record(record):
    if record is None:
        return None
    return record if known_run(record["item"]) else record.get("retained_run")


def oldest_observation(record):
    retained = record.get("retained_run")
    return retained["observed_at"] if retained is not None else record["observed_at"]


def history_document(records):
    return {"schema_version": 1, "github_login": PROFILE_OWNER,
            "records": sorted(records, key=lambda record: record["item"]["name"])}


def validate_record(record, *, allow_retained=False):
    fields = ("collected_at", "observed_at", "item")
    if allow_retained and isinstance(record, dict) and "retained_run" in record:
        fields += ("retained_run",)
    require_fields(record, fields, "historical engineering observation")
    item = record["item"]
    if not isinstance(item, dict):
        raise ValueError("Invalid historical engineering item.")
    try:
        status = "partial" if item_failed(item) else "complete"
        validated_engineering({"schema_version": 1, "github_login": PROFILE_OWNER,
            "collected_at": record["collected_at"], "public_code_project_count": 1,
            "engineering": {"schema_version": 1, "status": status, "observed_at": record["observed_at"],
                            "items": [item], "failure_reason": None}})
        validate_catalog_item(item)
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError("Invalid historical engineering item.") from error
    if "retained_run" in record:
        prior = record["retained_run"]
        validate_record(prior)
        if (item["ci"]["status"] != "present" or not ci_failed(item) or not known_run(prior["item"])
                or identity(item) != identity(prior["item"])
                or project_timestamp(prior["observed_at"]) > project_timestamp(record["collected_at"])):
            raise ValueError("Invalid retained run observation or collection chronology.")


def validate_history(history):
    """Validate each retained item and run in its own original collection context."""
    require_fields(history, ("schema_version", "github_login", "records"), "engineering history")
    if (type(history["schema_version"]) is not int or history["schema_version"] != 1
            or history["github_login"] != PROFILE_OWNER or not isinstance(history["records"], list)):
        raise ValueError("Invalid engineering history schema.")
    names, ids = set(), set()
    for record in history["records"]:
        validate_record(record, allow_retained=True)
        item = record["item"]
        name, identifier = item["name"].casefold(), item["repository_id"]
        if name in names or identifier in ids:
            raise ValueError("Duplicate historical engineering identity.")
        names.add(name)
        ids.add(identifier)
    if history != history_document(history["records"]):
        raise ValueError("Noncanonical engineering history order.")
    return history


def read_history(path):
    """A missing or invalid last-valid file cannot supply historical evidence."""
    try:
        if path.is_symlink():
            raise ValueError("Historical evidence must be a regular file.")
        return validate_history(read_json_file(path))
    except (OSError, ValueError, TypeError, KeyError):
        return history_document([])


def matching_history(snapshot, history, *, projects=None, engineering=None):
    """Allow retention only for the same public name, stable ID and known branch."""
    inventory = validated_inventory(snapshot, projects=projects, engineering=engineering)
    if inventory is None:
        return {}
    current = {item["name"]: item for item in inventory}
    collected = project_timestamp(snapshot["collected_at"])
    return {record["item"]["name"]: record for record in validate_history(history)["records"]
            if identity(record["item"]) == current.get(record["item"]["name"])
            and record["item"]["default_branch"] is not None
            and project_timestamp(record["observed_at"]) <= collected}


def updated_history(snapshot, previous, *, projects, engineering):
    """Retain usable prior CI during failures, advancing every successful observation."""
    records = matching_history(snapshot, previous, projects=projects, engineering=engineering)
    if engineering is not None and engineering["items"] is not None:
        for item in engineering["items"]:
            prior = records.get(item["name"])
            record = {"collected_at": snapshot["collected_at"], "observed_at": engineering["observed_at"], "item": item}
            previous_run = known_run_record(prior)
            if ci_failed(item) and previous_run is not None:
                if item["ci"]["status"] != "present":
                    # The workflow state read failed too. Preserve its last
                    # observed state and any separately retained run.
                    continue
                # The workflow state was observed successfully. Keep that
                # newer observation and the older run in separate envelopes.
                record["retained_run"] = previous_run
            records[item["name"]] = record
    return validate_history(history_document(list(records.values())))


def history_bytes(history):
    return (json.dumps(validate_history(history), ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
