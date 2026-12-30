"""Collect minimal public test CI metadata for previously discovered projects."""

from urllib.parse import quote, urlencode

if __package__:
    from .profile_engineering import (DEFAULT_BRANCH_EVENTS, ENGINEERING_SCHEMA_VERSION, PROFILE_OWNER,
                                      VERIFIED_TEST_WORKFLOWS, WORKFLOW_STATES, valid_choice,
                                      valid_default_branch, valid_id, validate_completed_run, validated_engineering)
    from .profile_engineering_evidence import curated_evidence, reviewed_identity
    from .profile_projects import REPOSITORY_NAME, project_timestamp, project_url
else:
    from profile_engineering import (DEFAULT_BRANCH_EVENTS, ENGINEERING_SCHEMA_VERSION, PROFILE_OWNER,
                                     VERIFIED_TEST_WORKFLOWS, WORKFLOW_STATES, valid_choice,
                                     valid_default_branch, valid_id, validate_completed_run, validated_engineering)
    from profile_engineering_evidence import curated_evidence, reviewed_identity
    from profile_projects import REPOSITORY_NAME, project_timestamp, project_url


RUN_PAGE_SIZE = 30
MAX_RUN_PAGES = 3
ENGINEERING_MAX_SECONDS = 60
PULL_REQUEST_EVENTS = frozenset({"pull_request", "pull_request_target"})


class EngineeringRequestError(Exception):
    """A bounded collection failure reason; no raw response or credential."""

    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


def unavailable_engineering(timestamp, reason):
    return {"schema_version": ENGINEERING_SCHEMA_VERSION, "status": "unavailable",
            "observed_at": timestamp(), "items": None, "failure_reason": reason}


def ci_observation(status, reason=None, *, workflow=None, run=None):
    return {"status": status, "workflow": workflow, "latest_completed_run": run, "failure_reason": reason}


def run_observation(status, reason=None, *, run=None):
    return {"status": status, "run": run, "failure_reason": reason}


def valid_run_repository(record, repository):
    """Bind API run metadata to the discovered public repository and its head."""
    return (isinstance(record, dict) and valid_id(record.get("id"))
            and record["id"] == repository["repository_id"] and record.get("private") is False
            and record.get("full_name") == f"{PROFILE_OWNER}/{repository['name']}"
            and record.get("html_url") == repository["url"])


def latest_completed_run(repository, workflow, workflow_path, *, request, timestamp):
    """Read the newest completed eligible run in GitHub's run creation order.

    The branch and status filters are sent to GitHub and verified locally.
    Pull-request runs are skipped even if their head branch has the same
    name as the default branch. The bounded search never reports absence
    when an unexamined page remains.
    """
    branch = repository["default_branch"]
    if branch is None:
        raise EngineeringRequestError("invalid_metadata")
    seen = set()
    total = None
    previous_created = None
    for page_number in range(1, MAX_RUN_PAGES + 1):
        params = urlencode({"branch": branch, "status": "completed", "exclude_pull_requests": "true",
                            "per_page": RUN_PAGE_SIZE, "page": page_number})
        response = request(f"{workflow_path}/runs?{params}")
        if not isinstance(response, dict):
            raise ValueError("Invalid workflow run page.")
        count, rows = response.get("total_count"), response.get("workflow_runs")
        if (type(count) is not int or count < 0 or not isinstance(rows, list)
                or (total is not None and count != total)
                or len(rows) != min(RUN_PAGE_SIZE, max(0, count - len(seen)))):
            raise ValueError("Incomplete or invalid workflow run page.")
        total = count
        latest = None
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("Invalid workflow run record.")
            identifier = row.get("id")
            run_path = row.get("path")
            if (not valid_id(identifier) or identifier in seen or row.get("workflow_id") != workflow["id"]
                    or row.get("workflow_url") != f"https://api.github.com{workflow_path}"
                    or row.get("status") != "completed" or row.get("head_branch") != branch
                    or not isinstance(run_path, str) or run_path.split("@", 1)[0] != workflow["path"]
                    or not valid_run_repository(row.get("repository"), repository)):
                raise ValueError("Unexpected default-branch workflow run identity.")
            seen.add(identifier)
            created = project_timestamp(row.get("created_at"))
            observed = project_timestamp(timestamp())
            if created > observed or (previous_created is not None and created > previous_created):
                raise ValueError("Unexpected workflow run creation order.")
            previous_created = created
            event = row.get("event")
            if valid_choice(event, PULL_REQUEST_EVENTS):
                continue
            if (not valid_choice(event, DEFAULT_BRANCH_EVENTS)
                    or not valid_run_repository(row.get("head_repository"), repository)
                    or row.get("url") != f"https://api.github.com/repos/{PROFILE_OWNER}/{repository['name']}/actions/runs/{identifier}"):
                raise ValueError("Unexpected workflow run source.")
            run = {key: row.get(key) for key in (
                "id", "workflow_id", "status", "conclusion", "head_sha", "head_branch", "event",
                "run_started_at", "updated_at", "run_attempt",
            )}
            run["url"] = row.get("html_url")
            if project_timestamp(run["updated_at"]) < created or (
                    run["run_started_at"] is not None and project_timestamp(run["run_started_at"]) < created):
                raise ValueError("Invalid workflow run chronology.")
            result = run_observation("observed", run=run)
            validate_completed_run(result, workflow, repository["url"], branch, observed)
            if latest is None:
                latest = result
        if latest is not None:
            return latest
        if len(seen) == total:
            return run_observation("none")
    raise EngineeringRequestError("history_limit")


def collect_ci(repository, *, request, timestamp):
    verified = VERIFIED_TEST_WORKFLOWS.get(repository["name"])
    if verified is None or not reviewed_identity(repository["name"], repository["repository_id"]):
        # A newly discovered project can have workflows, but source review is
        # required before classifying one as test CI.
        return ci_observation("unverified")
    path = f"/repos/{PROFILE_OWNER}/{quote(repository['name'], safe='')}/actions/workflows/{verified['id']}"
    try:
        raw = request(path)
        if (not isinstance(raw, dict) or not valid_id(raw.get("id"))
                or any(raw.get(key) != verified[key] for key in ("id", "name", "path"))
                or raw.get("url") != f"https://api.github.com{path}"
                or not valid_choice(raw.get("state"), WORKFLOW_STATES)):
            raise ValueError("Unexpected test workflow metadata.")
        workflow = {key: raw[key] for key in ("id", "name", "path", "state")}
    except EngineeringRequestError as error:
        return ci_observation("unavailable", error.reason)
    except ValueError:
        return ci_observation("unavailable", "invalid_metadata")

    try:
        observed_run = latest_completed_run(repository, workflow, path, request=request, timestamp=timestamp)
    except EngineeringRequestError as error:
        observed_run = run_observation("unavailable", error.reason)
    except ValueError:
        observed_run = run_observation("unavailable", "invalid_metadata")
    return ci_observation("present", workflow=workflow, run=observed_run)


def collect_engineering(repositories, snapshot, *, request, timestamp):
    """Reuse the verified qualifying inventory; isolate each test CI read."""
    items = []
    identities = {}
    names, ids = set(), set()
    for repo in repositories:
        if not isinstance(repo, dict):
            raise ValueError("Invalid qualifying engineering repository metadata.")
        name, identifier = repo.get("name"), repo.get("id")
        owner = repo.get("owner")
        if (not isinstance(name, str) or not REPOSITORY_NAME.fullmatch(name) or name in {".", ".."}
                or name.casefold() == PROFILE_OWNER.casefold() or name.casefold() in names
                or not valid_id(identifier) or identifier in ids or not isinstance(owner, dict)
                or not isinstance(owner.get("login"), str) or owner["login"].casefold() != PROFILE_OWNER
                or repo.get("private") is not False or repo.get("visibility") != "public"
                or any(repo.get(flag) is not False for flag in ("fork", "archived", "disabled"))):
            raise ValueError("Invalid qualifying engineering repository identity.")
        names.add(name.casefold())
        ids.add(identifier)
        identities[name] = identifier
        url = project_url(PROFILE_OWNER, name)
        branch = repo.get("default_branch")
        published_url = repo.get("html_url")
        url_valid = isinstance(published_url, str) and published_url.casefold() == url.casefold()
        items.append({"repository_id": identifier, "name": name, "url": url, "visibility": "public",
                      "default_branch": branch if valid_default_branch(branch) else None,
                      "curated": curated_evidence(name if url_valid else None, repository_id=identifier),
                      "ci": ci_observation("unverified") if url_valid else ci_observation("unavailable", "invalid_metadata")})
    if len(items) != snapshot["public_code_project_count"]:
        raise ValueError("Engineering inventory does not match the qualifying project count.")

    stop_reason = None
    partial = False
    for item in items:
        ci = item["ci"]
        if (ci["status"] != "unavailable" and item["name"] in VERIFIED_TEST_WORKFLOWS
                and reviewed_identity(item["name"], item["repository_id"])):
            ci = (ci_observation("unavailable", stop_reason) if stop_reason else
                  collect_ci(item, request=request, timestamp=timestamp))
            item["ci"] = ci
        run = ci["latest_completed_run"]
        reason = ci["failure_reason"] or (run["failure_reason"] if run is not None else None)
        if reason is not None:
            partial = True
        if reason in {"rate_limited", "deadline_exceeded"}:
            stop_reason = reason

    engineering = {"schema_version": ENGINEERING_SCHEMA_VERSION, "status": "partial" if partial else "complete",
                   "observed_at": timestamp(), "items": items, "failure_reason": None}
    validated_engineering(snapshot | {"engineering": engineering}, expected_repositories=identities)
    return engineering
