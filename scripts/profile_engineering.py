"""Validate optional engineering metadata without collecting or publishing it.

Collection completeness is separate from evidence certainty. A complete
observation contains every qualifying repository and has no collection
failures, but may still contain explicitly unverified evidence. A partial
observation retains the full inventory with individual unavailable fields.
An unavailable observation has no inventory and records a bounded reason.

Curated source and documentation references are pinned to public repository
commits. CI observations describe GitHub's latest completed default-branch
test run. The observation time describes collection freshness, independently
of the run's execution time or conclusion.
"""

import re
from urllib.parse import quote

if __package__:
    from .profile_activity import COMMIT_SHA
    from .profile_projects import REPOSITORY_NAME, collection_observation, project_timestamp, project_url, xml_text
else:
    from profile_activity import COMMIT_SHA
    from profile_projects import REPOSITORY_NAME, collection_observation, project_timestamp, project_url, xml_text


ENGINEERING_SCHEMA_VERSION = 1
PROFILE_OWNER = "m-mehdi-sec"

# Curated workflow identities from the verified discovery baseline. These
# public source references establish which workflow executes tests. They are
# independent of any observed run, release, or current workflow state.
VERIFIED_TEST_WORKFLOWS = {
    "LogVigil": {
        "id": 385975144,
        "name": "Python Tests",
        "path": ".github/workflows/tests.yml",
        "source_url": (
            "https://github.com/m-mehdi-sec/LogVigil/blob/"
            "460f9c5f7a56fb9562af5adea0a481aad062b07c/.github/workflows/tests.yml"
        ),
    },
    "SecOpsForge": {
        "id": 397575278,
        "name": "PowerShell CI",
        "path": ".github/workflows/powershell-ci.yml",
        "source_url": (
            "https://github.com/m-mehdi-sec/SecOpsForge/blob/"
            "8c9900ca93ddecadf752e13f8e268198215a2e84/.github/workflows/powershell-ci.yml"
        ),
    },
}

FAILURE_REASONS = frozenset({
    "access_denied", "not_found", "rate_limited", "deadline_exceeded",
    "request_failed", "invalid_metadata", "history_limit",
})
WORKFLOW_STATES = frozenset({
    "active", "deleted", "disabled_fork", "disabled_inactivity", "disabled_manually",
})
CI_CONCLUSIONS = frozenset({
    "success", "failure", "neutral", "cancelled", "skipped", "timed_out",
    "action_required", "stale", "startup_failure",
})
DEFAULT_BRANCH_EVENTS = frozenset({"push", "workflow_dispatch", "schedule"})
HISTORICAL_COUNTS = ("total", "passed", "failed", "errors", "skipped")


def require_fields(record, fields, context):
    if not isinstance(record, dict) or set(record) != set(fields):
        raise ValueError(f"Invalid {context} fields.")


def valid_choice(value, choices):
    return isinstance(value, str) and value in choices


def valid_id(value):
    return type(value) is int and value > 0


def valid_sha(value):
    return isinstance(value, str) and COMMIT_SHA.fullmatch(value) is not None and value != "0" * 40


def valid_label(value):
    return (xml_text(value) and 0 < len(value) <= 128 and value.isprintable()
            and value == value.strip())


def valid_ref(value):
    """Validate Git ref name syntax without invoking Git."""
    return (xml_text(value) and bool(value) and value.isprintable()
            and value != "@" and ".." not in value
            and "@{" not in value and not value.endswith(".")
            and not re.search(r"[\s~^:?*\[\\\x7f]", value)
            and all(part and not part.startswith(".") and not part.endswith(".lock")
                    for part in value.split("/")))


def valid_default_branch(value):
    return valid_ref(value) and value != "HEAD" and not value.startswith("-")


def validate_labels(values, context):
    if (not isinstance(values, list) or not values
            or any(not valid_label(value) for value in values)
            or len({value.casefold() for value in values}) != len(values)):
        raise ValueError(f"Invalid {context} labels.")


def validate_status(record, choices, context):
    status = record["status"]
    reason = record["failure_reason"]
    if (not valid_choice(status, choices)
            or (status == "unavailable" and not valid_choice(reason, FAILURE_REASONS))
            or (status != "unavailable" and reason is not None)):
        raise ValueError(f"Invalid {context} availability.")
    return status


def validate_reference(reference, repository_url, kind):
    """Accept only a pinned, canonical public GitHub source reference."""
    require_fields(reference, ("kind", "commit_sha", "version", "location", "path", "url"),
                   "engineering evidence source")
    sha, version = reference["commit_sha"], reference["version"]
    location, path = reference["location"], reference["path"]
    if (reference["kind"] != kind or not valid_sha(sha)
            or (version is not None and not valid_ref(version))
            or not valid_choice(location, {"blob", "tree"})
            or (kind == "documentation" and location != "blob")):
        raise ValueError("Invalid engineering evidence source metadata.")
    if path is None:
        if location != "tree":
            raise ValueError("A file evidence reference requires a path.")
        suffix = ""
    else:
        if (not xml_text(path) or not path.isprintable() or "\\" in path
                or any(part in {"", ".", "..", ".git"} for part in path.split("/"))):
            raise ValueError("Invalid engineering evidence source path.")
        suffix = "/" + quote(path, safe="/")
    if reference["url"] != f"{repository_url}/{location}/{sha}{suffix}":
        raise ValueError("Invalid engineering evidence source URL.")


def validate_test_suite(suite, repository_url):
    require_fields(suite, ("status", "frameworks", "source", "failure_reason"), "test suite")
    status = validate_status(suite, {"present", "absent", "unverified", "unavailable"}, "test suite")
    frameworks, source = suite["frameworks"], suite["source"]
    if status in {"present", "absent"}:
        validate_reference(source, repository_url, "source")
        if status == "present" and frameworks is not None:
            validate_labels(frameworks, "test framework")
        elif status == "absent" and frameworks != []:
            raise ValueError("An absent test suite must have an empty framework list.")
    elif frameworks is not None or source is not None:
        raise ValueError("Unknown test suite information must remain null.")


def validate_historical_tests(result, repository_url):
    require_fields(result, ("status", "source", "failure_reason", "reported_outcome", *HISTORICAL_COUNTS),
                   "historical test result")
    status = validate_status(result, {"documented", "unverified", "unavailable"}, "historical tests")
    counts = [result[key] for key in HISTORICAL_COUNTS]
    outcome = result["reported_outcome"]
    if status == "documented":
        validate_reference(result["source"], repository_url, "documentation")
        if any(value is not None and (type(value) is not int or value < 0) for value in counts):
            raise ValueError("Invalid historical test count.")
        if outcome is not None and not valid_choice(outcome, {"success", "failure"}):
            raise ValueError("Invalid documented historical test outcome.")
        if outcome is None and all(value is None for value in counts):
            raise ValueError("Documented tests require a reported outcome or count.")
        if outcome == "success" and (result["failed"] or result["errors"]):
            raise ValueError("Documented success conflicts with reported test failures.")
        total, *outcomes = counts
        known = sum(value for value in outcomes if value is not None)
        if total is not None and (known > total or (None not in outcomes and known != total)):
            raise ValueError("Inconsistent historical test counts.")
    elif result["source"] is not None or outcome is not None or any(value is not None for value in counts):
        raise ValueError("Unknown historical test results must remain null.")


def validate_live_integration(integration, repository_url):
    require_fields(integration, ("status", "integrations", "source", "failure_reason"), "live integration")
    status = validate_status(integration, {"documented", "not_documented", "unverified", "unavailable"},
                             "live integration")
    if status in {"documented", "not_documented"}:
        validate_reference(integration["source"], repository_url, "documentation")
        if status == "documented":
            validate_labels(integration["integrations"], "live integration")
        elif integration["integrations"] != []:
            raise ValueError("A review without documented integrations requires an empty list.")
    elif integration["integrations"] is not None or integration["source"] is not None:
        raise ValueError("Unknown live integration information must remain null.")


def validate_security_project(classification, repository_url):
    require_fields(classification, ("status", "source", "failure_reason"), "security project classification")
    status = validate_status(classification, {"verified", "unverified", "unavailable"}, "security project")
    if status == "verified":
        validate_reference(classification["source"], repository_url, "source")
    elif classification["source"] is not None:
        raise ValueError("Unknown security project classification must remain null.")


def validate_completed_run(observation, workflow, repository_url, default_branch, observed):
    require_fields(observation, ("status", "run", "failure_reason"), "CI run observation")
    status = validate_status(observation, {"observed", "none", "unverified", "unavailable"}, "CI run")
    run = observation["run"]
    if default_branch is None and status in {"observed", "none"}:
        raise ValueError("A default-branch CI observation requires the default branch identity.")
    if status != "observed":
        if run is not None:
            raise ValueError("A missing or unavailable CI run must remain null.")
        return status

    require_fields(run, ("id", "workflow_id", "status", "conclusion", "head_sha", "head_branch",
                         "event", "url", "run_started_at", "updated_at", "run_attempt"), "completed CI run")
    if (not valid_id(run["id"]) or not valid_id(run["workflow_id"])
            or run["workflow_id"] != workflow["id"] or not valid_id(run["run_attempt"])
            or run["status"] != "completed" or not valid_choice(run["conclusion"], CI_CONCLUSIONS)
            or not valid_sha(run["head_sha"]) or run["head_branch"] != default_branch
            or not valid_choice(run["event"], DEFAULT_BRANCH_EVENTS)
            or run["url"] != f"{repository_url}/actions/runs/{run['id']}"):
        raise ValueError("Invalid completed default-branch CI run metadata.")
    updated = project_timestamp(run["updated_at"])
    started = run["run_started_at"]
    if updated > observed or (started is not None and project_timestamp(started) > updated):
        raise ValueError("Invalid CI execution chronology.")
    return status


def validate_ci(ci, name, repository_url, default_branch, observed):
    require_fields(ci, ("status", "workflow", "latest_completed_run", "failure_reason"), "test CI")
    status = validate_status(ci, {"present", "absent", "unverified", "unavailable"}, "test CI")
    workflow, run = ci["workflow"], ci["latest_completed_run"]
    if status != "present":
        if workflow is not None or run is not None:
            raise ValueError("Unknown or absent CI metadata must remain null.")
        return status == "unavailable"

    require_fields(workflow, ("id", "name", "path", "state"), "CI workflow")
    verified = VERIFIED_TEST_WORKFLOWS.get(name)
    if (verified is None or not valid_id(workflow["id"])
            or any(workflow[key] != verified[key] for key in ("id", "name", "path"))
            or not valid_choice(workflow["state"], WORKFLOW_STATES)):
        raise ValueError("CI workflow identity is not a verified test workflow.")
    return validate_completed_run(run, workflow, repository_url, default_branch, observed) == "unavailable"


def validated_engineering(snapshot, *, expected_repositories=None):
    """Return validated metadata, or None for a legacy snapshot without it.

    An unavailable observation remains an explicit object. The optional
    expected_repositories mapping (canonical name to GitHub repository ID)
    lets a future collector reconcile against the independently discovered
    public inventory. No other optional snapshot section is required.
    """
    if snapshot is None or (isinstance(snapshot, dict) and "engineering" not in snapshot):
        return None
    if (not isinstance(snapshot, dict) or snapshot.get("github_login") != PROFILE_OWNER
            or type(snapshot.get("schema_version")) is not int or snapshot["schema_version"] != 1):
        raise ValueError("Invalid engineering snapshot identity.")
    engineering = snapshot["engineering"]
    require_fields(engineering, ("schema_version", "status", "observed_at", "items", "failure_reason"),
                   "engineering observation")
    if type(engineering["schema_version"]) is not int or engineering["schema_version"] != ENGINEERING_SCHEMA_VERSION:
        raise ValueError("Invalid engineering schema version.")
    status = validate_status(engineering, {"complete", "partial", "unavailable"}, "engineering observation")
    observed = collection_observation(snapshot, engineering["observed_at"], attempted=status == "unavailable")
    count = snapshot.get("public_code_project_count")
    if type(count) is not int or count < 0:
        raise ValueError("Invalid qualifying project count.")
    items = engineering["items"]
    if status == "unavailable":
        if items is not None:
            raise ValueError("An unavailable engineering inventory must remain null.")
        return engineering

    if not isinstance(items, list) or len(items) != count:
        raise ValueError("Engineering inventory count does not match the qualifying project count.")
    names, ids = set(), set()
    identities = {}
    has_failure = False
    for item in items:
        require_fields(item, ("repository_id", "name", "url", "visibility", "default_branch", "curated", "ci"),
                       "engineering repository")
        name, identifier = item["name"], item["repository_id"]
        if (not isinstance(name, str) or not REPOSITORY_NAME.fullmatch(name) or name in {".", ".."}
                or name.casefold() == PROFILE_OWNER.casefold() or name.casefold() in names
                or not valid_id(identifier) or identifier in ids or item["visibility"] != "public"
                or item["url"] != project_url(PROFILE_OWNER, name)):
            raise ValueError("Invalid or duplicate engineering repository identity.")
        names.add(name.casefold())
        ids.add(identifier)
        identities[name] = identifier
        default_branch = item["default_branch"]
        if default_branch is not None and not valid_default_branch(default_branch):
            raise ValueError("Invalid default branch identity.")

        curated = item["curated"]
        fields = ("test_suite", "historical_tests", "live_integration")
        # Older version 1 observations predate explicit security classification.
        if isinstance(curated, dict) and "security_project" in curated:
            fields += ("security_project",)
        require_fields(curated, fields, "curated engineering evidence")
        if "security_project" in curated:
            validate_security_project(curated["security_project"], item["url"])
        validate_test_suite(curated["test_suite"], item["url"])
        validate_historical_tests(curated["historical_tests"], item["url"])
        validate_live_integration(curated["live_integration"], item["url"])
        ci_failed = validate_ci(item["ci"], name, item["url"], default_branch, observed)
        has_failure = has_failure or ci_failed or any(row["status"] == "unavailable" for row in curated.values())

    if expected_repositories is not None:
        if (not isinstance(expected_repositories, dict)
                or any(not valid_id(identifier) for identifier in expected_repositories.values())
                or identities != expected_repositories):
            raise ValueError("Engineering identities do not match the discovered public repositories.")
    if (status == "partial") != has_failure:
        raise ValueError("Engineering collection status does not match repository availability.")
    return engineering
