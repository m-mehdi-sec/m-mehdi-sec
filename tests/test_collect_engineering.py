"""Mocked public Actions collection and isolation checks."""

from copy import deepcopy
from contextlib import redirect_stderr
from datetime import datetime, timezone
from io import BytesIO, StringIO
import json
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from scripts import collect_engineering as engineering, collect_profile_stats as collector, render_profile_stats as renderer
from scripts.profile_engineering import VERIFIED_TEST_WORKFLOWS, validated_engineering
from scripts.profile_engineering_evidence import REVIEWED_PROJECTS, curated_evidence
from test_collect_profile_rest import STATS, TRAFFIC, http_error, response
from test_project_dashboard import LOGIN, project, repo, snapshot


NOW = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
OBSERVED = "2026-12-29T12:00:00Z"
SHA = "b" * 40
LOG = repo("LogVigil", id=REVIEWED_PROJECTS["LogVigil"]["repository_id"], default_branch="main")
FORGE = repo("SecOpsForge", id=REVIEWED_PROJECTS["SecOpsForge"]["repository_id"], default_branch="release/v1")


def timestamp():
    return OBSERVED


def workflow_path(name):
    return f"/repos/{LOGIN}/{name}/actions/workflows/{VERIFIED_TEST_WORKFLOWS[name]['id']}"


def workflow_record(name, /, **changes):
    verified = VERIFIED_TEST_WORKFLOWS[name]
    return {key: verified[key] for key in ("id", "name", "path")} | {
        "state": "active", "url": collector.API_URL + workflow_path(name),
        "badge_url": "https://example.invalid/unused", "raw_secret": "never-copied",
    } | changes


def run_record(repository, identifier=500, /, *, created="2025-01-01T10:00:00Z", **changes):
    name = repository["name"]
    verified = VERIFIED_TEST_WORKFLOWS[name]
    identity = {"id": repository["id"], "private": False, "full_name": f"{LOGIN}/{name}",
                "html_url": repository["html_url"]}
    path = f"/repos/{LOGIN}/{name}/actions/runs/{identifier}"
    return {"id": identifier, "workflow_id": verified["id"], "status": "completed", "conclusion": "success",
            "head_sha": SHA, "head_branch": repository["default_branch"], "event": "push",
            "path": verified["path"] + "@" + repository["default_branch"],
            "url": collector.API_URL + path, "html_url": f"{repository['html_url']}/actions/runs/{identifier}",
            "workflow_url": collector.API_URL + workflow_path(name), "created_at": created,
            "run_started_at": created, "updated_at": "2025-01-01T10:10:00Z", "run_attempt": 2,
            "repository": identity, "head_repository": dict(identity),
            "head_commit": {"message": "never-copied", "author": {"email": "private@example.invalid"}},
            "logs_url": "https://example.invalid/never-copied"} | changes


def page(*runs, total=None):
    return {"total_count": len(runs) if total is None else total, "workflow_runs": list(runs)}


def observe(repositories, request):
    data = snapshot([project(item["name"]) for item in repositories])
    data["collected_at"] = OBSERVED
    data["projects"]["observed_at"] = OBSERVED
    result = engineering.collect_engineering(repositories, data, request=request, timestamp=timestamp)
    return validated_engineering(data | {"engineering": result},
                                 expected_repositories={item["name"]: item["id"] for item in repositories})


def completed(item):
    return item["ci"]["latest_completed_run"]


class EngineeringCollectionTests(unittest.TestCase):
    def test_selects_two_verified_workflows_and_reuses_repository_metadata(self):
        unknown = repo("new-project", id=1003, default_branch="trunk")
        request = Mock(side_effect=[workflow_record("LogVigil"), page(run_record(LOG)),
                                    workflow_record("SecOpsForge"), page(run_record(FORGE, 600))])
        data = observe([LOG, unknown, FORGE], request)
        self.assertEqual(data["status"], "complete")
        self.assertEqual(request.call_count, 4)
        paths = [call.args[0] for call in request.call_args_list]
        for offset, repository in ((0, LOG), (2, FORGE)):
            path = workflow_path(repository["name"])
            self.assertEqual(paths[offset], path)
            query = urlsplit(paths[offset + 1])
            self.assertEqual(query.path, path + "/runs")
            self.assertEqual(parse_qs(query.query), {"branch": [repository["default_branch"]],
                                                    "status": ["completed"], "exclude_pull_requests": ["true"],
                                                    "per_page": [str(engineering.RUN_PAGE_SIZE)], "page": ["1"]})
        self.assertEqual(completed(data["items"][0])["run"]["head_sha"], SHA)
        self.assertEqual(completed(data["items"][2])["run"]["head_branch"], "release/v1")
        self.assertEqual(data["items"][1]["ci"]["status"], "unverified")
        self.assertEqual(data["items"][1]["curated"]["security_project"]["status"], "unverified")
        self.assertIsNone(data["items"][1]["curated"]["test_suite"]["frameworks"])
        serialized = json.dumps(data)
        for raw in ("never-copied", "private@example.invalid", "example.invalid", "head_commit", "logs_url"):
            self.assertNotIn(raw, serialized)

    def test_curated_discovery_evidence_is_versioned_and_independent(self):
        repositories = [repo(name, id=reviewed["repository_id"], default_branch="main")
                        for name, reviewed in REVIEWED_PROJECTS.items()]
        request = Mock(side_effect=[engineering.EngineeringRequestError("access_denied")] * 2)
        data = observe(repositories, request)
        self.assertEqual(data["status"], "partial")
        curated = [item["curated"] for item in data["items"]]
        self.assertEqual(sum(row["test_suite"]["status"] == "present" for row in curated), 5)
        self.assertEqual(sum(row["test_suite"]["status"] == "absent" for row in curated), 4)
        self.assertEqual(sum(row["live_integration"]["status"] == "documented" for row in curated), 3)
        self.assertTrue(all(row["security_project"]["status"] == "verified" for row in curated))
        for item in data["items"]:
            for entry in item["curated"].values():
                if entry["source"] is not None:
                    reference = entry["source"]
                    self.assertTrue(reference["url"].startswith(item["url"] + "/"))
                    self.assertIn(reference["commit_sha"], reference["url"])
                    self.assertIsNotNone(reference["version"])
        log = next(item for item in data["items"] if item["name"] == "LogVigil")
        self.assertEqual(log["curated"]["historical_tests"]["passed"], 420)
        self.assertIsNone(log["curated"]["historical_tests"]["total"])
        self.assertIsNone(log["ci"]["latest_completed_run"])
        self.assertEqual(request.call_count, 2)
        evidence = curated_evidence("LogVigil")
        evidence["test_suite"]["frameworks"].append("synthetic")
        self.assertEqual(curated_evidence("LogVigil")["test_suite"]["frameworks"], ["pytest"])

    def test_security_classification_validates_evidence_and_preserves_legacy_rows(self):
        data = snapshot([project("new-project")])
        data["collected_at"] = OBSERVED
        data["projects"]["observed_at"] = OBSERVED
        data["engineering"] = observe([repo("new-project", id=1003, default_branch="main")], Mock())
        classification = data["engineering"]["items"][0]["curated"]["security_project"]
        classification["status"] = "verified"
        with self.assertRaises(ValueError):
            validated_engineering(data)
        classification["status"] = "unverified"
        classification["source"] = curated_evidence("LogVigil")["security_project"]["source"]
        with self.assertRaises(ValueError):
            validated_engineering(data)
        del data["engineering"]["items"][0]["curated"]["security_project"]
        self.assertEqual(validated_engineering(data)["status"], "complete")

    def test_same_name_replacement_repo_has_no_reviewed_claims_or_ci_requests(self):
        replacement = LOG | {"id": 999999999}
        request = Mock()
        result = observe([replacement], request)
        self.assertEqual(result["items"][0]["curated"]["security_project"]["status"], "unverified")
        self.assertEqual(result["items"][0]["ci"]["status"], "unverified")
        request.assert_not_called()

    def test_pull_requests_with_same_branch_are_excluded_and_latest_run_selected(self):
        pr = run_record(LOG, 700, created="2025-01-01T10:05:00Z", event="pull_request",
                        head_repository={"id": 9999, "private": False, "full_name": "other/LogVigil"})
        latest = run_record(LOG, 600, created="2025-01-01T10:03:00Z", event="workflow_dispatch")
        older = run_record(LOG, 500, conclusion="failure")
        request = Mock(side_effect=[workflow_record("LogVigil"), page(pr, latest, older)])
        result = completed(observe([LOG], request)["items"][0])["run"]
        self.assertEqual(result["id"], 600)
        self.assertEqual(result["head_sha"], SHA)
        self.assertEqual(result["conclusion"], "success")
        self.assertEqual(result["run_started_at"], latest["run_started_at"])
        self.assertNotIn("current_head_sha", result)
        self.assertNotIn("current_commit_tested", result)

    def test_disabled_workflow_retains_completed_history_and_empty_runs_are_distinct(self):
        request = Mock(side_effect=[workflow_record("LogVigil", state="disabled_inactivity"), page(run_record(LOG)),
                                    workflow_record("SecOpsForge", state="disabled_manually"), page()])
        items = observe([LOG, FORGE], request)["items"]
        self.assertEqual(items[0]["ci"]["workflow"]["state"], "disabled_inactivity")
        self.assertEqual(completed(items[0])["run"]["conclusion"], "success")
        self.assertEqual(completed(items[1]), {"status": "none", "run": None, "failure_reason": None})
        self.assertEqual(items[1]["ci"]["workflow"]["state"], "disabled_manually")

    def test_preserves_each_supported_conclusion(self):
        for conclusion in ("success", "failure", "cancelled", "skipped", "timed_out", "neutral", "stale",
                           "action_required", "startup_failure"):
            with self.subTest(conclusion=conclusion):
                request = Mock(side_effect=[workflow_record("LogVigil"), page(run_record(LOG, conclusion=conclusion))])
                self.assertEqual(completed(observe([LOG], request)["items"][0])["run"]["conclusion"], conclusion)

    def test_missing_workflow_and_run_denial_preserve_unaffected_repository(self):
        request = Mock(side_effect=[engineering.EngineeringRequestError("not_found"),
                                    workflow_record("SecOpsForge"), page(run_record(FORGE))])
        data = observe([LOG, FORGE], request)
        self.assertEqual(data["status"], "partial")
        self.assertEqual(data["items"][0]["ci"]["failure_reason"], "not_found")
        self.assertEqual(completed(data["items"][1])["status"], "observed")
        request = Mock(side_effect=[workflow_record("LogVigil"), engineering.EngineeringRequestError("access_denied"),
                                    workflow_record("SecOpsForge"), page(run_record(FORGE))])
        data = observe([LOG, FORGE], request)
        self.assertEqual(data["items"][0]["ci"]["status"], "present")
        self.assertEqual(completed(data["items"][0])["failure_reason"], "access_denied")
        self.assertEqual(completed(data["items"][1])["status"], "observed")

    def test_workflow_identity_and_state_validation_excludes_dependency_graph(self):
        for changes in ({"id": 123}, {"name": "Dependency Graph"}, {"path": "dynamic/dependency-graph"},
                        {"url": "https://api.github.com/repos/other/LogVigil/actions/workflows/385975144"},
                        {"state": "unknown"}, {"state": None}):
            with self.subTest(changes=changes):
                request = Mock(return_value=workflow_record("LogVigil", **changes))
                data = observe([LOG], request)
                self.assertEqual(data["status"], "partial")
                self.assertEqual(data["items"][0]["ci"]["failure_reason"], "invalid_metadata")
                request.assert_called_once_with(workflow_path("LogVigil"))

    def test_rejects_malformed_run_metadata_and_unexpected_identities(self):
        for changes in ({"workflow_id": 123}, {"head_branch": "feature"}, {"head_sha": "bad"},
                        {"status": "in_progress"}, {"conclusion": None}, {"id": True},
                        {"run_attempt": 0}, {"event": "workflow_run"}, {"path": "other.yml"},
                        {"repository": {"id": 1001, "private": True}}, {"head_repository": {"id": 123}},
                        {"workflow_url": "https://api.github.com/other"}, {"url": "https://api.github.com/other"},
                        {"html_url": "https://evil.invalid/actions/runs/500"}, {"updated_at": "2030-01-01T00:00:00Z"},
                        {"created_at": "2026-12-28T00:00:00Z"}, {"run_started_at": "not-a-date"}):
            with self.subTest(changes=changes):
                request = Mock(side_effect=[workflow_record("LogVigil"), page(run_record(LOG, **changes))])
                data = observe([LOG], request)
                self.assertEqual(data["status"], "partial")
                self.assertEqual(data["items"][0]["ci"]["workflow"]["id"], VERIFIED_TEST_WORKFLOWS["LogVigil"]["id"])
                self.assertEqual(completed(data["items"][0])["failure_reason"], "invalid_metadata")

    def test_run_pages_require_valid_counts_and_order(self):
        for malformed in (None, [], {}, {"total_count": True, "workflow_runs": []},
                          {"total_count": 1, "workflow_runs": []}, {"total_count": -1, "workflow_runs": []},
                          page(run_record(LOG), total=0), page(None),
                          page(run_record(LOG), run_record(LOG, 501, created="2025-01-01T10:01:00Z")),
                          page(run_record(LOG), run_record(LOG))):
            with self.subTest(type=type(malformed).__name__):
                request = Mock(side_effect=[workflow_record("LogVigil"), malformed])
                self.assertEqual(completed(observe([LOG], request)["items"][0])["failure_reason"], "invalid_metadata")

    def test_bounded_run_pagination_does_not_invent_absence(self):
        first = page(run_record(LOG, 710, created="2025-01-01T10:05:00Z", event="pull_request"),
                     run_record(LOG, 711, created="2025-01-01T10:04:00Z", event="pull_request_target"), total=3)
        last = page(run_record(LOG, 712), total=3)
        with patch.object(engineering, "RUN_PAGE_SIZE", 2):
            request = Mock(side_effect=[workflow_record("LogVigil"), first, last])
            run = completed(observe([LOG], request)["items"][0])["run"]
            self.assertEqual(run["id"], 712)
            self.assertEqual(parse_qs(urlsplit(request.call_args.args[0]).query)["page"], ["2"])
            with patch.object(engineering, "MAX_RUN_PAGES", 1):
                request = Mock(side_effect=[workflow_record("LogVigil"), first])
                self.assertEqual(completed(observe([LOG], request)["items"][0])["failure_reason"], "history_limit")
                self.assertEqual(request.call_count, 2)

    def test_both_pagination_exhaustion_and_no_eligible_run_have_distinct_results(self):
        first = page(run_record(LOG, event="pull_request"))
        request = Mock(side_effect=[workflow_record("LogVigil"), first])
        self.assertEqual(completed(observe([LOG], request)["items"][0])["status"], "none")
        request = Mock(side_effect=[workflow_record("LogVigil"), page(run_record(LOG, event="pull_request"), total=2),
                                    page(run_record(LOG, 501, event="pull_request"), total=3)])
        with patch.object(engineering, "RUN_PAGE_SIZE", 1):
            self.assertEqual(completed(observe([LOG], request)["items"][0])["failure_reason"], "invalid_metadata")

    def test_deadline_and_rate_limit_stop_remaining_queries(self):
        for reason in ("deadline_exceeded", "rate_limited"):
            with self.subTest(reason=reason):
                request = Mock(side_effect=[workflow_record("LogVigil"), engineering.EngineeringRequestError(reason)])
                data = observe([LOG, FORGE], request)
                self.assertEqual(data["status"], "partial")
                self.assertEqual(completed(data["items"][0])["failure_reason"], reason)
                self.assertEqual(data["items"][1]["ci"]["failure_reason"], reason)
                self.assertEqual(data["items"][1]["curated"]["test_suite"]["status"], "present")
                self.assertEqual(request.call_count, 2)

    def test_missing_default_branch_never_defaults_to_main(self):
        for branch in (None, "../main", "HEAD"):
            request = Mock(return_value=workflow_record("LogVigil"))
            item = observe([LOG | {"default_branch": branch}], request)["items"][0]
            self.assertIsNone(item["default_branch"])
            self.assertEqual(completed(item)["failure_reason"], "invalid_metadata")
            request.assert_called_once()

    def test_rejects_private_or_unqualified_inventory_before_network_reads(self):
        for changes in ({"private": True}, {"visibility": "private"}, {"archived": True}, {"fork": True},
                        {"disabled": True}, {"owner": {"login": "another-user"}}, {"name": LOGIN}, {"id": True}):
            request = Mock()
            with self.assertRaises(ValueError):
                observe([LOG | changes], request)
            request.assert_not_called()
        request = Mock()
        with self.assertRaises(ValueError):
            observe([LOG, LOG], request)
        request.assert_not_called()

    def test_wrong_repository_url_isolated_before_workflow_request(self):
        request = Mock(side_effect=[workflow_record("SecOpsForge"), page(run_record(FORGE))])
        data = observe([LOG | {"html_url": "https://evil.invalid/LogVigil"}, FORGE], request)
        self.assertEqual(data["status"], "partial")
        self.assertEqual(data["items"][0]["ci"]["failure_reason"], "invalid_metadata")
        self.assertEqual(data["items"][0]["curated"]["security_project"]["status"], "unverified")
        self.assertEqual(completed(data["items"][1])["status"], "observed")


class EngineeringTransportTests(unittest.TestCase):
    def test_response_byte_depth_and_strict_json_limits_are_isolated(self):
        invalid = (b" " * 1025, b"[" * 65 + b"0" + b"]" * 65,
                   b'{"id":1,"id":2}', b'{"amount":NaN}', b'{"amount":1e999}')
        for body in invalid:
            with self.subTest(length=len(body)), patch.object(collector, "ENGINEERING_MAX_RESPONSE_BYTES", 1024), \
                    patch.object(collector.OPENER, "open", return_value=BytesIO(body)) as opener:
                with self.assertRaises(engineering.EngineeringRequestError) as error:
                    collector.engineering_request(workflow_path("LogVigil"), wait=Mock(),
                                                  budget=collector.RequestBudget(60), reserve=0)
                self.assertEqual(error.exception.reason, "invalid_metadata")
                opener.assert_called_once()
                self.assertIsNone(opener.call_args.args[0].get_header("Authorization"))
        value = {"name": '[{"id":1}]' * 8}
        with patch.object(collector.OPENER, "open", return_value=BytesIO(json.dumps(value).encode())):
            self.assertEqual(collector.engineering_request(workflow_path("LogVigil"), wait=Mock(),
                                                          budget=collector.RequestBudget(60), reserve=0), value)

    def test_http_and_response_failures_use_bounded_safe_reasons(self):
        path = workflow_path("LogVigil")
        for reply, reason in ((http_error(401, body=b"secret-error"), "access_denied"),
                              (http_error(403, body=b"denied"), "access_denied"),
                              (http_error(404), "not_found"), (http_error(302, Location="https://evil.invalid"), "request_failed"),
                              (http_error(429, Retry_After="600"), "rate_limited"),
                              (BytesIO(b"invalid json secret-error"), "invalid_metadata")):
            with self.subTest(reason=reason), patch.object(collector.OPENER, "open", side_effect=[reply] if isinstance(reply, Exception) else None,
                                                          return_value=reply) as opener:
                budget = collector.RequestBudget(420)
                with self.assertRaises(engineering.EngineeringRequestError) as error:
                    collector.engineering_request(path, wait=Mock(return_value=False), budget=budget, reserve=60)
                self.assertEqual(str(error.exception), reason)
                self.assertIsNone(opener.call_args.args[0].get_header("Authorization"))
                opener.assert_called_once()

    def test_network_timeouts_reuse_retry_and_timeout_limits(self):
        with patch.object(collector.OPENER, "open", side_effect=TimeoutError("synthetic-private-error")) as opener:
            with self.assertRaises(engineering.EngineeringRequestError) as error:
                collector.engineering_request(workflow_path("LogVigil"), wait=Mock(return_value=True),
                                              budget=collector.RequestBudget(420), reserve=60)
        self.assertEqual(error.exception.reason, "request_failed")
        self.assertEqual(opener.call_count, 3)
        self.assertTrue(all(call.kwargs["timeout"] <= collector.REQUEST_TIMEOUT_SECONDS for call in opener.call_args_list))

    def test_public_actions_rate_limit_does_not_block_authenticated_requests(self):
        budget = collector.RequestBudget(420)
        with patch.object(collector.OPENER, "open", side_effect=[http_error(429, Retry_After="600"), response({})]) as opener:
            with self.assertRaises(engineering.EngineeringRequestError) as error:
                collector.engineering_request(workflow_path("LogVigil"), wait=Mock(), budget=budget, reserve=60)
            self.assertEqual(error.exception.reason, "rate_limited")
            self.assertEqual(collector.fetch(f"/users/{LOGIN}", token=STATS, budget=budget), {})
        self.assertEqual(opener.call_count, 2)
        self.assertIsNone(opener.call_args_list[0].args[0].get_header("Authorization"))
        self.assertEqual(opener.call_args_list[1].args[0].get_header("Authorization"), f"Bearer {STATS}")

    def test_no_request_when_budget_exhausted_or_path_contains_credential(self):
        with patch.object(collector.OPENER, "open") as opener:
            with self.assertRaises(engineering.EngineeringRequestError) as error:
                collector.engineering_request(workflow_path("LogVigil"), wait=Mock(), budget=collector.RequestBudget(0), reserve=0)
            self.assertEqual(error.exception.reason, "deadline_exceeded")
            with self.assertRaises(engineering.EngineeringRequestError) as error:
                collector.engineering_request(workflow_path("LogVigil") + "/runs?branch=private%2Btoken", wait=Mock(),
                                              budget=collector.RequestBudget(60), reserve=0, credentials=("private+token",))
            self.assertEqual(error.exception.reason, "invalid_metadata")
            opener.assert_not_called()


class EngineeringIntegrationTests(unittest.TestCase):
    def collect_profile(self, *, failure=None, final_branch=None, bad_branch=None):
        repositories = [LOG | ({"default_branch": bad_branch} if bad_branch else {}), FORGE,
                        repo(LOGIN, id=1003), repo("archived-code", id=1004, archived=True),
                        repo("fork-code", id=1005, fork=True), repo("documentation-lab", id=1006),
                        repo("new-code", id=1007, default_branch="trunk")]
        calls = []
        scans = 0

        def request(path, *, token=None, **options):
            nonlocal scans
            calls.append((path, token, options))
            parsed = urlsplit(path)
            if parsed.path == "/graphql":
                return {"data": {"user": {"login": LOGIN, "contributionsCollection": {"contributionCalendar": {"totalContributions": 12}}}}}
            if parsed.path == f"/users/{LOGIN}":
                return {"public_repos": len(repositories), "login": LOGIN, "id": 1}
            if parsed.path == f"/users/{LOGIN}/repos":
                scans += 1
                if scans == 2 and final_branch:
                    return [repositories[0] | {"default_branch": final_branch}, *repositories[1:]]
                return repositories
            if path == collector.LINGUIST_PATH:
                return "Python:\n  type: programming\nMarkdown:\n  type: prose\n"
            if parsed.path.endswith("/languages"):
                return {"Markdown": 10} if "documentation-lab" in path else {"Python": 100}
            if parsed.path.endswith(("/releases", "/commits")):
                return []
            if "/traffic/" in parsed.path:
                metric = parsed.path.rsplit("/", 1)[-1]
                return {"count": 1, "uniques": 1, metric: [{"timestamp": "2026-12-28T00:00:00Z", "count": 1, "uniques": 1}]}
            if "/actions/workflows/" in parsed.path:
                self.assertEqual(scans, 2, "Actions reads must follow final inventory verification")
                self.assertIsNone(token)
                if failure is not None and "LogVigil" in path:
                    raise failure
                name = "LogVigil" if "LogVigil" in path else "SecOpsForge"
                if parsed.path.endswith("/runs"):
                    repository = repositories[0] if name == "LogVigil" else FORGE
                    if name == "LogVigil" and final_branch:
                        repository = repository | {"default_branch": final_branch}
                    return page(run_record(repository))
                return workflow_record(name)
            raise AssertionError(path)

        with (patch.object(collector, "fetch", side_effect=request),
              patch.object(collector, "datetime", wraps=datetime) as clock, redirect_stderr(StringIO())):
            clock.now.return_value = NOW
            data = collector.collect(STATS, TRAFFIC)
        return data, calls

    def test_full_collection_reuses_inventory_and_isolates_public_actions_requests(self):
        data, calls = self.collect_profile(final_branch="stable/v1")
        result = validated_engineering(data)
        self.assertEqual(data["public_code_project_count"], 3)
        self.assertEqual(data["language_bytes"], {"Python": 300})
        self.assertEqual(data["projects"]["status"], "complete")
        self.assertEqual(data["development_activity"]["status"], "complete")
        self.assertEqual(data["repository_traffic"]["status"], "complete")
        self.assertEqual({row["name"] for row in result["items"]}, {"LogVigil", "SecOpsForge", "new-code"})
        self.assertEqual(result["items"][0]["default_branch"], "stable/v1")
        actions = [call for call in calls if "/actions/" in call[0]]
        self.assertEqual(len(actions), 4)
        self.assertEqual(calls[-4:], actions)
        self.assertEqual(parse_qs(urlsplit(actions[1][0]).query)["branch"], ["stable/v1"])
        self.assertTrue(all(token is None for _, token, _ in actions))
        self.assertTrue(all(options["budget"] is calls[0][2]["budget"] and options["wait"] is calls[0][2]["wait"]
                            for _, _, options in actions))
        self.assertTrue(all(options["reserve"] > 0 for _, _, options in actions))
        self.assertEqual(sum(urlsplit(path).path == f"/users/{LOGIN}/repos" for path, _, _ in calls), 2)
        published = renderer.publication_snapshot(data)
        self.assertEqual(published["engineering"], result)
        self.assertEqual(published["engineering_inventory"], data["engineering_inventory"])
        legacy = deepcopy(data)
        del legacy["engineering"]
        del legacy["engineering_inventory"]
        self.assertEqual({key: value for key, value in published.items() if key not in {"engineering", "engineering_inventory"}},
                         renderer.publication_snapshot(legacy))

    def test_api_failures_do_not_invalidate_existing_statistics(self):
        successful, _ = self.collect_profile()
        for failure, reason, count in (
            (collector.GitHubHTTPError(workflow_path("LogVigil"), 401, rate_limited=False), "access_denied", 3),
            (collector.GitHubHTTPError(workflow_path("LogVigil"), 403, rate_limited=False), "access_denied", 3),
            (collector.GitHubHTTPError(workflow_path("LogVigil"), 404, rate_limited=False), "not_found", 3),
            (collector.GitHubHTTPError(workflow_path("LogVigil"), 429, rate_limited=True), "rate_limited", 1),
            (collector.CollectionDeadline("synthetic-timeout"), "deadline_exceeded", 1),
            (collector.InvalidGitHubResponse("synthetic-unreadable"), "invalid_metadata", 3),
        ):
            with self.subTest(reason=reason):
                data, calls = self.collect_profile(failure=failure)
                self.assertEqual(data["engineering"]["status"], "partial")
                self.assertEqual(data["engineering"]["items"][0]["ci"]["failure_reason"], reason)
                self.assertEqual({key: value for key, value in data.items() if key != "engineering"},
                                 {key: value for key, value in successful.items() if key != "engineering"})
                self.assertEqual(sum("/actions/" in path for path, _, _ in calls), count)

    def test_reflected_credential_in_engineering_metadata_is_never_sent_or_persisted(self):
        data, calls = self.collect_profile(bad_branch=STATS)
        self.assertEqual(data["engineering"]["status"], "unavailable")
        self.assertNotIn(STATS, json.dumps(data))
        self.assertFalse(any(STATS in path for path, _, _ in calls))
        self.assertEqual(data["projects"]["status"], "complete")


if __name__ == "__main__":
    unittest.main()
