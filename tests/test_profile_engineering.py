"""Synthetic engineering metadata tests; fixtures are never published."""

from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import quote

from scripts import render_profile_stats as renderer
from scripts.profile_engineering import VERIFIED_TEST_WORKFLOWS, validated_engineering
from scripts.profile_engineering_evidence import REVIEWED_PROJECTS, curated_evidence
from test_project_dashboard import LOGIN, project, snapshot


SHA = "a" * 40
OBSERVED = "2026-12-24T12:00:10Z"
OLD_RUN_START = "2025-01-01T10:00:00Z"
OLD_RUN_UPDATE = "2025-01-01T10:02:00Z"


def reference(name, *, kind="source", path="tests", location="tree", version="v1.0.0"):
    return {"kind": kind, "commit_sha": SHA, "version": version, "location": location, "path": path,
            "url": f"https://github.com/{LOGIN}/{name}/{location}/{SHA}" + ("/" + quote(path, safe="/") if path else "")}


def unknown_evidence():
    return {
        "test_suite": {"status": "unverified", "frameworks": None, "source": None, "failure_reason": None},
        "historical_tests": {"status": "unverified", "source": None, "failure_reason": None,
                             "reported_outcome": None, "total": None, "passed": None, "failed": None,
                             "errors": None, "skipped": None},
        "live_integration": {"status": "unverified", "integrations": None, "source": None, "failure_reason": None},
    }


def repository(name, identifier):
    return {"name": name, "repository_id": identifier, "url": f"https://github.com/{LOGIN}/{name}",
            "visibility": "public", "default_branch": "main", "curated": unknown_evidence(),
            "ci": {"status": "unverified", "workflow": None, "latest_completed_run": None, "failure_reason": None}}


def ci_observation(name):
    verified = VERIFIED_TEST_WORKFLOWS[name]
    workflow = {key: verified[key] for key in ("id", "name", "path")} | {"state": "active"}
    run = {"id": 12345, "workflow_id": workflow["id"], "status": "completed", "conclusion": "success",
           "head_sha": SHA, "head_branch": "main", "event": "push",
           "url": f"https://github.com/{LOGIN}/{name}/actions/runs/12345", "run_started_at": OLD_RUN_START,
           "updated_at": OLD_RUN_UPDATE, "run_attempt": 1}
    return {"status": "present", "workflow": workflow, "failure_reason": None,
            "latest_completed_run": {"status": "observed", "run": run, "failure_reason": None}}


def engineering_snapshot():
    items = [repository("LogVigil", 1), repository("SecOpsForge", 2), repository("synthetic-project", 3)]
    items[0]["ci"] = ci_observation("LogVigil")
    items[1]["ci"] = ci_observation("SecOpsForge")
    curated = items[0]["curated"]
    curated["test_suite"] = {"status": "present", "frameworks": ["pytest"], "source": reference("LogVigil"),
                             "failure_reason": None}
    docs = reference("LogVigil", kind="documentation", path="README.md", location="blob")
    curated["historical_tests"] = {"status": "documented", "source": docs, "reported_outcome": "success",
                                   "total": 50, "passed": 49,
                                   "failed": 0, "errors": 0, "skipped": 1, "failure_reason": None}
    curated["live_integration"] = {"status": "documented", "source": docs,
                                   "integrations": ["SMB log import"], "failure_reason": None}
    data = snapshot([project(item["name"]) for item in items])
    data["engineering"] = {"schema_version": 1, "status": "complete", "observed_at": OBSERVED,
                           "items": items, "failure_reason": None}
    return data


def at_path(data, path):
    for key in path:
        data = data[key]
    return data


class EngineeringValidationTests(unittest.TestCase):
    def setUp(self):
        self.data = engineering_snapshot()
        self.item_path = ("engineering", "items", 0)
        self.ci_path = (*self.item_path, "ci")
        self.workflow_path = (*self.ci_path, "workflow")
        self.run_observation_path = (*self.ci_path, "latest_completed_run")
        self.run_path = (*self.run_observation_path, "run")
        self.curated_path = (*self.item_path, "curated")

    def reject_values(self, path, key, values):
        for value in values:
            with self.subTest(path=path, field=key, value=value):
                data = deepcopy(self.data)
                at_path(data, path)[key] = value
                with self.assertRaises(ValueError):
                    validated_engineering(data)

    def test_complete_metadata_is_independent_of_other_optional_observations(self):
        data = self.data
        data["projects"] = {"schema_version": 1, "status": "unavailable"}
        data["development_activity"] = {"schema_version": 1, "status": "unavailable"}
        data["repository_traffic"] = {"status": "unavailable"}
        before = deepcopy(data)
        observed = validated_engineering(data, expected_repositories={
            "LogVigil": 1, "SecOpsForge": 2, "synthetic-project": 3,
        })
        self.assertEqual(observed, data["engineering"])
        self.assertEqual(data, before)
        self.assertIsNone(observed["items"][2]["curated"]["test_suite"]["frameworks"])
        self.assertEqual(observed["items"][0]["curated"]["historical_tests"]["passed"], 49)

    def test_legacy_and_unavailable_observations_are_distinct(self):
        data = deepcopy(self.data)
        del data["engineering"]
        self.assertIsNone(validated_engineering(data))
        self.assertIsNone(validated_engineering(None))
        data["engineering"] = {"schema_version": 1, "status": "unavailable", "observed_at": OBSERVED,
                               "items": None, "failure_reason": "request_failed"}
        self.assertEqual(validated_engineering(data)["status"], "unavailable")
        for items in ([], self.data["engineering"]["items"]):
            data["engineering"]["items"] = items
            with self.assertRaises(ValueError):
                validated_engineering(data)

    def test_zero_qualifying_projects_is_a_valid_complete_observation(self):
        data = snapshot([])
        data["engineering"] = {"schema_version": 1, "status": "complete", "observed_at": OBSERVED,
                               "items": [], "failure_reason": None}
        self.assertEqual(validated_engineering(data, expected_repositories={})["items"], [])

    def test_partial_failure_retains_other_repositories_and_curated_evidence(self):
        self.data["engineering"]["status"] = "partial"
        ci = at_path(self.data, self.ci_path)
        ci["latest_completed_run"] = {"status": "unavailable", "run": None, "failure_reason": "rate_limited"}
        result = validated_engineering(self.data)
        self.assertEqual(result["items"][0]["ci"]["status"], "present")
        self.assertIsNone(result["items"][0]["ci"]["latest_completed_run"]["run"])
        self.assertEqual(result["items"][0]["curated"]["test_suite"]["status"], "present")
        self.assertEqual(result["items"][1]["ci"]["latest_completed_run"]["run"]["conclusion"], "success")
        self.data["engineering"]["status"] = "complete"
        with self.assertRaises(ValueError):
            validated_engineering(self.data)

    def test_collection_error_states_require_a_bounded_reason(self):
        self.reject_values(("engineering",), "status", ["partial", "unknown", True, [], None])
        self.reject_values(("engineering",), "failure_reason", ["request_failed", "secret-error-text", {}, 0])
        self.data["engineering"]["status"] = "partial"
        item = at_path(self.data, self.item_path)
        item["ci"] = {"status": "unavailable", "workflow": None, "latest_completed_run": None,
                      "failure_reason": "access_denied"}
        self.assertEqual(validated_engineering(self.data)["items"][0]["ci"]["status"], "unavailable")
        self.reject_values(self.ci_path, "failure_reason", [None, "token=synthetic-secret", []])

    def test_schema_and_repository_count_require_exact_types(self):
        self.reject_values((), "schema_version", [True, "1", 2, None])
        self.reject_values(("engineering",), "schema_version", [True, "1", 0, 2, None])
        self.reject_values(("engineering",), "items", [None, {}, [], [repository("one", 1)]])
        self.reject_values((), "public_code_project_count", [True, "3", -1, 2, None])
        self.reject_values((), "github_login", ["another-owner", None, 1])

    def test_identity_validation_and_duplicates(self):
        self.reject_values(self.item_path, "repository_id", [True, 0, -1, "1", 2, None])
        self.reject_values(self.item_path, "name", [".", "..", "invalid/name", LOGIN, "", 1])
        self.reject_values(self.item_path, "visibility", ["private", "internal", True, None])
        self.reject_values(self.item_path, "url", ["http://github.com/m-mehdi-sec/LogVigil",
                                                  "https://github.com/m-mehdi-sec/LogVigil?token=fake",
                                                  "https://github.com/other/LogVigil", "https://github.com.evil/LogVigil"])
        for name in ("LogVigil", "logvigil"):
            with self.subTest(name=name):
                data = deepcopy(self.data)
                data["engineering"]["items"][2] = repository(name, 3)
                with self.assertRaises(ValueError):
                    validated_engineering(data)
        with self.assertRaises(ValueError):
            validated_engineering(self.data, expected_repositories={"LogVigil": 1, "SecOpsForge": 2, "other": 3})
        with self.assertRaises(ValueError):
            validated_engineering(self.data, expected_repositories={"LogVigil": True, "SecOpsForge": 2, "synthetic-project": 3})

    def test_unknown_branch_is_explicit_and_needs_unverified_run_state(self):
        self.reject_values(self.item_path, "default_branch", [None, "", "bad branch", "../main", "x/.hidden",
                                                               "main.lock", "main/", "main?", "HEAD", "-main", 1])
        item = at_path(self.data, self.item_path)
        item["default_branch"] = None
        item["ci"]["latest_completed_run"] = {"status": "unverified", "run": None, "failure_reason": None}
        self.assertIsNone(validated_engineering(self.data)["items"][0]["default_branch"])

    def test_default_branch_can_have_a_valid_non_main_name(self):
        at_path(self.data, self.item_path)["default_branch"] = "release/v1.0"
        at_path(self.data, self.run_path)["head_branch"] = "release/v1.0"
        self.assertEqual(validated_engineering(self.data)["items"][0]["default_branch"], "release/v1.0")

    def test_known_workflow_catalog_is_pinned_to_public_sources(self):
        self.assertEqual(VERIFIED_TEST_WORKFLOWS["LogVigil"]["id"], 385975144)
        self.assertEqual(VERIFIED_TEST_WORKFLOWS["SecOpsForge"]["id"], 397575278)
        for name, metadata in VERIFIED_TEST_WORKFLOWS.items():
            self.assertRegex(metadata["source_url"], rf"^https://github\.com/{LOGIN}/{name}/blob/[0-9a-f]{{40}}/")
            self.assertTrue(metadata["source_url"].endswith("/" + metadata["path"]))

    def test_unrelated_or_unverified_workflows_are_rejected(self):
        self.reject_values(self.workflow_path, "id", [True, 397575278, 9999, "385975144"])
        self.reject_values(self.workflow_path, "name", ["Dependency Graph", "Python Tests Copy", None])
        self.reject_values(self.workflow_path, "path", [".github/workflows/dependency-graph.yml", "../tests.yml", None])
        data = deepcopy(self.data)
        data["engineering"]["items"][2]["ci"] = ci_observation("LogVigil")
        with self.assertRaises(ValueError):
            validated_engineering(data)

    def test_workflow_state_and_absent_ci_are_independent_of_run_result(self):
        self.reject_values(self.workflow_path, "state", ["unknown", "success", None, []])
        at_path(self.data, self.workflow_path)["state"] = "disabled_inactivity"
        self.assertEqual(validated_engineering(self.data)["items"][0]["ci"]["latest_completed_run"]["run"]["conclusion"],
                         "success")
        item = at_path(self.data, self.item_path)
        item["ci"] = {"status": "absent", "workflow": None, "latest_completed_run": None, "failure_reason": None}
        self.assertEqual(validated_engineering(self.data)["items"][0]["ci"]["status"], "absent")
        self.reject_values(self.ci_path, "workflow", [ci_observation("LogVigil")["workflow"], {}])

    def test_missing_completed_run_is_distinct_from_failure_and_success(self):
        observation = at_path(self.data, self.run_observation_path)
        observation.update(status="none", run=None)
        self.assertEqual(validated_engineering(self.data)["items"][0]["ci"]["latest_completed_run"]["status"], "none")
        self.reject_values(self.run_observation_path, "run", [ci_observation("LogVigil")["latest_completed_run"]["run"], {}])
        self.reject_values(self.run_observation_path, "status", ["success", "pending", "unavailable", None])

    def test_old_successful_run_remains_successful_and_timestamp_is_preserved(self):
        data = validated_engineering(self.data)
        run = data["items"][0]["ci"]["latest_completed_run"]["run"]
        self.assertEqual(run["conclusion"], "success")
        self.assertEqual(run["run_started_at"], OLD_RUN_START)
        self.assertEqual(data["observed_at"], OBSERVED)
        for conclusion in ("failure", "cancelled", "skipped", "timed_out", "neutral", "stale", "action_required",
                           "startup_failure"):
            at_path(self.data, self.run_path)["conclusion"] = conclusion
            self.assertEqual(validated_engineering(self.data)["items"][0]["ci"]["latest_completed_run"]["run"]["conclusion"],
                             conclusion)

    def test_ci_run_identity_and_completed_state_are_strict(self):
        self.reject_values(self.run_path, "id", [True, -1, 0, "12345", 12346])
        self.reject_values(self.run_path, "workflow_id", [True, 397575278, "385975144"])
        self.reject_values(self.run_path, "run_attempt", [0, True, "1", None])
        self.reject_values(self.run_path, "head_sha", ["a" * 39, "A" * 40, "g" * 40, "0" * 40, 1, None])
        self.reject_values(self.run_path, "head_branch", ["feature", "Main", None])
        self.reject_values(self.run_path, "event", ["pull_request", "pull_request_target", None])
        self.reject_values(self.run_path, "status", ["queued", "in_progress", None])
        self.reject_values(self.run_path, "conclusion", ["unknown", "pending", None, [], True])
        self.reject_values(self.run_path, "url", ["https://github.com/m-mehdi-sec/SecOpsForge/actions/runs/12345",
                                                  "https://github.com/m-mehdi-sec/LogVigil/actions/runs/12345?token=fake",
                                                  "http://github.com/m-mehdi-sec/LogVigil/actions/runs/12345"])

    def test_timestamp_validation_and_chronology(self):
        invalid = ["2026-13-24T12:00:10Z", "2026-12-24T12:00:10+00:00", "2026-12-24", "", True, None]
        self.reject_values(("engineering",), "observed_at", [*invalid, "2026-12-24T11:59:59Z"])
        self.reject_values(("engineering",), "observed_at", ["2026-12-24T12:07:01Z", "2099-01-01T00:00:00Z"])
        self.reject_values((), "collected_at", invalid)
        self.reject_values(self.run_path, "updated_at", [*invalid, "2026-12-24T12:00:11Z", "2024-01-01T12:00:00Z"])
        self.reject_values(self.run_path, "run_started_at", [*invalid[:-1], "2025-01-01T10:02:01Z"])
        at_path(self.data, self.run_path)["run_started_at"] = None
        self.assertIsNone(validated_engineering(self.data)["items"][0]["ci"]["latest_completed_run"]["run"]["run_started_at"])

    def test_source_reference_must_be_public_pinned_and_repository_bound(self):
        source = (*self.curated_path, "test_suite", "source")
        self.reject_values(source, "kind", ["documentation", "local", None])
        self.reject_values(source, "commit_sha", ["main", "a" * 39, "0" * 40, None])
        self.reject_values(source, "version", ["", "v1 bad", True, "../v1"])
        self.reject_values(source, "path", ["C:\\private\\tests", "../tests", "/tests", "tests//unit", ".git/config"])
        self.reject_values(source, "url", ["https://github.com/m-mehdi-sec/LogVigil/tree/main/tests",
                                          f"https://github.com/m-mehdi-sec/SecOpsForge/tree/{SHA}/tests",
                                          f"https://github.com/m-mehdi-sec/LogVigil/tree/{SHA}/tests?secret=fake"])
        at_path(self.data, source)["version"] = None
        self.assertIsNone(validated_engineering(self.data)["items"][0]["curated"]["test_suite"]["source"]["version"])
        docs = reference("LogVigil", kind="documentation", path="docs/validation evidence.md", location="blob")
        at_path(self.data, (*self.curated_path, "live_integration"))["source"] = docs
        self.assertEqual(validated_engineering(self.data)["items"][0]["curated"]["live_integration"]["source"], docs)

    def test_test_suite_unknown_framework_and_confirmed_absence(self):
        suite = (*self.curated_path, "test_suite")
        self.reject_values(suite, "frameworks", [[], ["pytest", "PYTEST"], [""], [True], "pytest"])
        at_path(self.data, suite)["frameworks"] = None
        self.assertIsNone(validated_engineering(self.data)["items"][0]["curated"]["test_suite"]["frameworks"])
        at_path(self.data, suite).update(status="absent", frameworks=[], source=reference("LogVigil", path=None))
        self.assertEqual(validated_engineering(self.data)["items"][0]["curated"]["test_suite"]["frameworks"], [])
        self.reject_values(suite, "frameworks", [None, ["pytest"]])
        self.reject_values(suite, "source", [None, {}])

    def test_historical_counts_are_nullable_and_arithmetically_consistent(self):
        path = (*self.curated_path, "historical_tests")
        self.reject_values(path, "passed", [True, -1, "49", 51, 48])
        self.reject_values(path, "total", [True, -1, 49, 51])
        self.reject_values((*path, "source"), "kind", ["source", "local"])
        result = at_path(self.data, path)
        result.update(total=None, failed=None, errors=None, skipped=None)
        self.assertEqual(validated_engineering(self.data)["items"][0]["curated"]["historical_tests"]["passed"], 49)
        result["passed"] = None
        self.assertIsNone(validated_engineering(self.data)["items"][0]["curated"]["historical_tests"]["passed"])
        self.assertEqual(validated_engineering(self.data)["items"][0]["curated"]["historical_tests"]["reported_outcome"],
                         "success")
        self.reject_values(path, "reported_outcome", [True, "unknown", "passed", None])
        self.reject_values(path, "failed", [1])
        result["reported_outcome"] = None
        with self.assertRaises(ValueError):
            validated_engineering(self.data)

    def test_invalid_container_types_and_unknown_curated_values(self):
        self.reject_values((), "engineering", [None, [], "complete", {}])
        self.reject_values(self.item_path, "curated", [[], None, True])
        self.reject_values(self.curated_path, "test_suite", [[], None, True])
        self.reject_values(self.ci_path, "latest_completed_run", [[], None, True])
        path = ("engineering", "items", 2, "curated", "historical_tests")
        self.reject_values(path, "reported_outcome", ["success", "failure"])
        self.reject_values(path, "passed", [0, 1])

    def test_curated_live_integration_states_are_explicit(self):
        path = (*self.curated_path, "live_integration")
        self.reject_values(path, "status", ["live", "success", "unknown", None])
        self.reject_values(path, "integrations", [None, [], [""], ["SMB", "smb"], "SMB"])
        integration = at_path(self.data, path)
        integration.update(status="not_documented", integrations=[])
        self.assertEqual(validated_engineering(self.data)["items"][0]["curated"]["live_integration"]["status"],
                         "not_documented")
        integration.update(status="unavailable", source=None, integrations=None, failure_reason="not_found")
        self.data["engineering"]["status"] = "partial"
        self.assertEqual(validated_engineering(self.data)["status"], "partial")

    def test_missing_and_unexpected_fields_at_every_level_are_rejected(self):
        paths = [("engineering",), self.item_path, self.curated_path, self.ci_path, self.workflow_path,
                 self.run_observation_path, self.run_path]
        for key in ("test_suite", "historical_tests", "live_integration"):
            paths.extend([(*self.curated_path, key), (*self.curated_path, key, "source")])
        for path in paths:
            for key in at_path(self.data, path):
                with self.subTest(path=path, missing=key):
                    data = deepcopy(self.data)
                    del at_path(data, path)[key]
                    with self.assertRaises(ValueError):
                        validated_engineering(data)
            with self.subTest(path=path, extra="credentials"):
                data = deepcopy(self.data)
                at_path(data, path)["credentials"] = "synthetic-secret"
                with self.assertRaises(ValueError):
                    validated_engineering(data)

    def test_existing_snapshot_consumers_remain_compatible(self):
        legacy = deepcopy(self.data)
        del legacy["engineering"]
        with TemporaryDirectory() as directory:
            path = Path(directory) / "snapshot.json"
            path.write_text(json.dumps(self.data), encoding="utf-8")
            loaded = renderer.read_snapshot(path)
        self.assertEqual(validated_engineering(loaded), self.data["engineering"])
        # Publication requires the checked-in reviewed catalog. The generic
        # model above continues to validate synthetic or future source records.
        for item in loaded["engineering"]["items"]:
            if item["name"] in REVIEWED_PROJECTS:
                item["repository_id"] = REVIEWED_PROJECTS[item["name"]]["repository_id"]
                item["curated"] = curated_evidence(item["name"], repository_id=item["repository_id"])
        published = renderer.publication_snapshot(loaded)
        self.assertEqual(published.pop("engineering"), loaded["engineering"])
        self.assertEqual(published, renderer.publication_snapshot(legacy))

    def test_publication_rejects_unreviewed_provenance_and_replacement_identity(self):
        item = repository("LogVigil", REVIEWED_PROJECTS["LogVigil"]["repository_id"])
        item["curated"] = curated_evidence("LogVigil", repository_id=item["repository_id"])
        item["ci"] = ci_observation("LogVigil")
        data = snapshot([project("LogVigil")])
        data["engineering"] = {"schema_version": 1, "status": "complete", "observed_at": OBSERVED,
                               "items": [item], "failure_reason": None}
        self.assertEqual(renderer.publication_snapshot(data)["engineering"], data["engineering"])
        for mutate in (
            lambda row: row.update(repository_id=999999999),
            lambda row: row["curated"]["historical_tests"].update(passed=999999),
            lambda row: row.update(ci={"status": "absent", "workflow": None,
                                       "latest_completed_run": None, "failure_reason": None}),
        ):
            changed = deepcopy(data)
            mutate(changed["engineering"]["items"][0])
            # Structurally valid data alone does not establish provenance.
            self.assertIsNotNone(validated_engineering(changed))
            self.assertIsNone(renderer.publication_snapshot(changed)["engineering"])


if __name__ == "__main__":
    unittest.main()
