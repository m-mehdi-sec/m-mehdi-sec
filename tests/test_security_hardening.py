"""Synthetic regression checks for the Phase 8.2 security findings."""

from contextlib import redirect_stderr
from copy import deepcopy
from datetime import date, datetime, timezone
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import collect_profile_stats as collector, render_profile_stats as renderer
from test_collect_profile_rest import STATS, TRAFFIC, base_responses, http_error, response
from test_development_activity import README, activity_snapshot, commit_event, release_event
from test_render_repository_traffic import snapshot as traffic_snapshot


def full_snapshot():
    data = activity_snapshot([commit_event("new-project", 1), release_event("new-project", 2)])
    traffic = traffic_snapshot(covered=2, start=date(2026, 12, 11), observed_on=date(2026, 12, 24))[
        "repository_traffic"
    ]
    traffic["public_repository_count"] = 3
    traffic["observed_at"] = "2026-12-24T12:00:01Z"
    traffic["repositories"] = traffic["repositories"][:3]
    for report, name in zip(traffic["repositories"], ("new-project", "other-project", "excluded-repository")):
        report["repository"] = name
    traffic["repositories"][2]["issues"]["clones"]["detail"] = "private-exclusion-detail"
    traffic["repositories"][2]["views"] = {"count": 13579, "uniques": 1234, "daily": {"2026-12-24": 13579}}
    data["repository_traffic"] = traffic
    return data


class PublicationSecurityTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "profile-stats-private.json"
        self.readme = self.root / "source.md"
        self.readme.write_bytes(README)
        self.output = self.root / "profile-stats"

    def publish(self, data):
        collector.write_snapshot(self.source, data)
        run = subprocess.run([
            sys.executable, "-B", str(renderer.ROOT / "scripts/render_profile_stats.py"),
            "--input", str(self.source), "--output-dir", str(self.output), "--readme", str(self.readme),
            "--publication",
        ], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        renderer.validate_publication(self.output, self.readme)
        return renderer.read_snapshot(self.output / "profile-stats.json")

    def test_artifact_contains_only_display_aggregates_and_all_five_exact_outputs(self):
        data = full_snapshot()
        data["unexpected"] = "private-top-level-detail"
        data["repository_traffic"]["repositories"][0]["issues"] = {}
        published = self.publish(data)
        traffic = published["repository_traffic"]
        self.assertEqual(traffic["schema_version"], 3)
        self.assertEqual(traffic["covered_repository_count"], 2)
        self.assertEqual(traffic["aggregate"]["totals"], {
            "views": 24, "summed_repository_unique_visitors": 12,
            "clones": 6, "summed_repository_unique_cloners": 3,
        })
        expected = {
            renderer.CARD_NAMES[0]: renderer.github_card(data),
            renderer.CARD_NAMES[1]: renderer.languages_card(data),
            renderer.TRAFFIC_CARD: renderer.repository_traffic_card(data),
            renderer.DASHBOARD_CARD: renderer.project_dashboard_card(data),
            renderer.ACTIVITY_CARD: renderer.development_activity_card(data),
        }
        for name, card in expected.items():
            self.assertEqual((self.output / name).read_bytes(), card.encode())
        self.assertEqual({p.name for p in self.output.iterdir()}, {*expected, "README.md", "profile-stats.json"})
        bundle = b"\n".join(p.read_bytes() for p in self.output.iterdir())
        for secret in (b"excluded-repository", b"private-exclusion-detail", b"13579", b"private-top-level-detail",
                       STATS.encode(), TRAFFIC.encode()):
            self.assertNotIn(secret, bundle)
        self.assertNotIn("repositories", traffic)
        self.assertIn("repositories", json.loads(self.source.read_bytes())["repository_traffic"])

    def test_each_well_formed_but_changed_svg_is_rejected(self):
        self.publish(full_snapshot())
        for name in (*renderer.CARD_NAMES, renderer.TRAFFIC_CARD, renderer.DASHBOARD_CARD, renderer.ACTIVITY_CARD):
            with self.subTest(card=name):
                path = self.output / name
                original = path.read_bytes()
                changed = original.replace(b"</svg>", b"<!-- changed artifact --></svg>")
                self.assertNotEqual(changed, original)
                path.write_bytes(changed)
                with self.assertRaisesRegex(ValueError, "does not match"):
                    renderer.validate_publication(self.output, self.readme)
                path.write_bytes(original)
        (self.output / renderer.TRAFFIC_CARD).unlink()
        with self.assertRaises(FileNotFoundError):
            renderer.validate_publication(self.output, self.readme)

    def test_publication_rejects_raw_traffic_or_extra_snapshot_fields(self):
        data = full_snapshot()
        published = self.publish(data)
        path = self.output / "profile-stats.json"
        for invalid in (data, published | {"unnecessary": "private"},
                        published | {"repository_traffic": published["repository_traffic"] | {"repositories": []}}):
            with self.subTest(fields=invalid.keys()):
                collector.write_snapshot(path, invalid)
                with self.assertRaisesRegex(ValueError, "noncanonical"):
                    renderer.validate_publication(self.output, self.readme)
        collector.write_snapshot(path, published)
        (self.output / "unexpected-private.json").write_bytes(self.source.read_bytes())
        with self.assertRaisesRegex(ValueError, "Unexpected file"):
            renderer.validate_publication(self.output, self.readme)

    def test_unavailable_optional_observations_do_not_create_replacements(self):
        data = full_snapshot()
        for key in ("projects", "development_activity"):
            data[key] = {"schema_version": 1, "status": "unavailable"}
        self.publish(data)
        self.assertEqual({p.name for p in self.output.iterdir()}, {
            *renderer.CARD_NAMES, renderer.TRAFFIC_CARD, "profile-stats.json",
        })
        (self.output / renderer.DASHBOARD_CARD).write_text(renderer.project_dashboard_card(None), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Unexpected project artifacts"):
            renderer.validate_publication(self.output, self.readme)

    def test_workflow_only_uploads_minimized_directory_and_retains_hourly_schedule(self):
        workflow = (renderer.ROOT / ".github/workflows/profile-statistics.yml").read_text(encoding="utf-8")
        upload = workflow.split("- name: Upload the minimized snapshot", 1)[1].split("\n  publish:", 1)[0]
        self.assertIn('cron: "37 * * * *"', workflow)
        self.assertIn('timeout-minutes: 8', workflow)
        self.assertIn('--input "$RUNNER_TEMP/profile-stats-private.json"', workflow)
        self.assertIn("--publication", workflow)
        self.assertNotIn("profile-stats-private.json", upload)
        self.assertNotIn("secrets.", upload)
        self.assertIn("retention-days: 1", upload)
        self.assertIn('validate_publication(cards_dir, Path("README.md"))', workflow)

    def test_xml_stylesheets_and_case_insensitive_css_references_are_rejected(self):
        card = renderer.github_card(full_snapshot())
        pi = '<?xml-stylesheet type="text/css" href="https://example.invalid/a.css"?>'
        mutations = (
            pi + card, card + pi, card.replace("</svg>", pi + "</svg>"),
            card.replace("<style>", '<style>@IMPORT "https://example.invalid/a.css";'),
            card.replace("<style>", '<style>.motion{fill:URL(https://example.invalid/a.svg)}'),
            card.replace("url(#github-ring)", "UrL(https://example.invalid/a.svg)"),
            card.replace("<style>", r'<style>.motion{fill:u\72l(https://example.invalid/a.svg)}'),
            (pi + card).encode("utf-16"),
        )
        for source in mutations:
            with self.subTest(source=str(source)[:100]), self.assertRaises(ValueError):
                renderer.validate_svg(source)
        renderer.validate_svg(card.replace("url(#github-ring)", "URL(#github-ring)"))


class CollectionSecurityTests(unittest.TestCase):
    def test_final_inventory_changes_abort_and_preserve_existing_snapshot(self):
        original = json.loads(base_responses()[2].getvalue())[0]
        for repository in (original | {"id": 800}, original | {"name": "renamed"},
                           original | {"owner": {"login": "another-user", "id": 1}},
                           original | {"owner": {"login": collector.LOGIN, "id": 800}},
                           original | {"private": True, "visibility": "private"},
                           original | {"archived": True}):
            with self.subTest(repository=repository), TemporaryDirectory() as temp:
                path = Path(temp) / "snapshot.json"
                path.write_bytes(b"previous verified snapshot")
                replies = base_responses() + [response({"Python": 200}), response([]), response([]),
                                              base_responses()[1], response([repository])]
                with (patch.object(collector.OPENER, "open", side_effect=replies) as request,
                      patch.object(sys, "argv", ["collect_profile_stats.py", "--output", str(path)]),
                      patch.dict(collector.os.environ, {"GITHUB_TOKEN": STATS, "PROFILE_TRAFFIC_TOKEN": ""}),
                      redirect_stderr(StringIO())):
                    self.assertEqual(collector.main(), 1)
                self.assertEqual(request.call_count, 9)
                self.assertEqual(path.read_bytes(), b"previous verified snapshot")

    def test_deadline_stops_optional_reads_and_reserves_final_public_inventory(self):
        replies = iter(base_responses() + [response({"Python": 200}),
                       response({"count": 0, "uniques": 0, "views": []}), *base_responses()[1:3]])
        elapsed = [0]

        def open_request(request, *, timeout):
            if "/traffic/views" in request.selector:
                elapsed[0] = collector.COLLECTION_DEADLINE_SECONDS - collector.REVALIDATION_RESERVE_SECONDS
            self.assertLessEqual(timeout, collector.REQUEST_TIMEOUT_SECONDS)
            return next(replies)

        with (patch.object(collector.clock, "monotonic", side_effect=lambda: elapsed[0]),
              patch.object(collector.OPENER, "open", side_effect=open_request) as request,
              redirect_stderr(StringIO())):
            result = collector.collect(STATS, TRAFFIC)
        self.assertEqual(result["language_bytes"], {"Python": 200})
        self.assertEqual(result["repository_traffic"]["status"], "unavailable")
        self.assertEqual(result["projects"]["status"], "unavailable")
        self.assertEqual(result["development_activity"]["status"], "unavailable")
        paths = [call.args[0].selector.split("?")[0] for call in request.call_args_list]
        self.assertEqual(paths[-2:], [f"/users/{collector.LOGIN}", f"/users/{collector.LOGIN}/repos"])
        self.assertFalse(any(path.endswith(("/traffic/clones", "/releases", "/commits")) for path in paths))

    def test_shared_credential_cooldown_blocks_later_requests_but_not_other_credentials(self):
        budget = collector.RequestBudget(420)
        with (patch.object(collector.OPENER, "open", side_effect=[http_error(429, Retry_After="600"), response({})]) as request,
              patch.object(collector.clock, "sleep") as sleep):
            for path in ("/traffic/views", "/releases", "/users/m-mehdi-sec/repos"):
                with self.assertRaises(collector.GitHubHTTPError) as error:
                    collector.fetch(path, token=STATS, budget=budget, reserve=60)
                self.assertTrue(error.exception.rate_limited)
            self.assertEqual(request.call_count, 1)
            self.assertEqual(collector.fetch("/releases", token=TRAFFIC, budget=budget), {})
            self.assertEqual(request.call_count, 2)
            sleep.assert_not_called()

    def test_collection_does_not_bypass_a_shared_rate_limit_during_final_verification(self):
        replies = base_responses() + [response({"Python": 200}), http_error(429, Retry_After="600")]
        with (patch.object(collector.OPENER, "open", side_effect=replies) as request,
              patch.object(collector.clock, "sleep") as sleep, redirect_stderr(StringIO())):
            with self.assertRaises(collector.GitHubHTTPError) as error:
                collector.collect(STATS, STATS)
        self.assertTrue(error.exception.rate_limited)
        self.assertEqual(request.call_count, 6)
        sleep.assert_not_called()

    def test_successful_response_exhausting_rate_limit_preserves_reset(self):
        budget = collector.RequestBudget(420)
        reply = response({})
        reply.headers = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1800000300"}
        with (patch.object(collector.clock, "time", return_value=1800000000),
              patch.object(collector.OPENER, "open", return_value=reply) as request):
            self.assertEqual(collector.fetch("/traffic/views", token=STATS, budget=budget), {})
            with self.assertRaises(collector.GitHubHTTPError):
                collector.fetch("/users/m-mehdi-sec", token=STATS, budget=budget)
            request.assert_called_once()

    def test_request_timeout_is_capped_and_expired_budget_makes_no_request(self):
        with patch.object(collector.clock, "monotonic", return_value=100):
            budget = collector.RequestBudget(3)
            with patch.object(collector.OPENER, "open", return_value=response({})) as request:
                self.assertEqual(collector.fetch("/users/m-mehdi-sec", budget=budget), {})
                self.assertEqual(request.call_args.kwargs["timeout"], 3)
                with self.assertRaises(collector.CollectionDeadline):
                    collector.fetch("/users/m-mehdi-sec", budget=budget, reserve=3)
                request.assert_called_once()

    def test_private_repo_scope_is_rejected_and_contribution_label_is_neutral(self):
        reply = base_responses()[0]
        reply.headers = {"X-OAuth-Scopes": "read:user, repo"}
        with patch.object(collector.OPENER, "open", return_value=reply):
            with self.assertRaisesRegex(collector.CollectionError, "private-repository repo scope"):
                collector.contributions(STATS, datetime.now(timezone.utc))
        source = renderer.github_card(full_snapshot())
        self.assertIn("GitHub contribution activity", source)
        self.assertNotIn("public contributions", source.lower())
        self.assertNotIn("public contribution activity", (renderer.ROOT / "assets/github-stats.svg").read_text(encoding="utf-8").lower())

    def test_echoed_credentials_prevent_snapshot_replacement(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "snapshot.json"
            path.write_bytes(b"previous")
            credential = 'secret-with-"-and-\\'
            with (patch.object(collector, "collect", return_value={"echo": credential}),
                  patch.object(sys, "argv", ["collect_profile_stats.py", "--output", str(path)]),
                  patch.dict(collector.os.environ, {"GITHUB_TOKEN": credential, "PROFILE_TRAFFIC_TOKEN": TRAFFIC}),
                  redirect_stderr(StringIO()) as log):
                self.assertEqual(collector.main(), 1)
            self.assertEqual(path.read_bytes(), b"previous")
            self.assertNotIn(credential, log.getvalue())


class TrafficAndRecoveryTests(unittest.TestCase):
    def test_invalid_observation_times_and_identifiers_render_unavailable(self):
        original = traffic_snapshot()
        for timestamp in (None, "2026-12-11", "2026-12-11T12:05:00+00:00", "2026-12-11T25:00:00Z",
                          "2026-02-31T12:05:00Z", "2026-12-11T11:59:59Z", "2026-12-11T12:07:01Z"):
            data = deepcopy(original)
            data["repository_traffic"]["observed_at"] = timestamp
            with self.subTest(timestamp=timestamp):
                self.assertIn("Traffic data unavailable", renderer.repository_traffic_card(data))
                self.assertNotIn("aggregate", renderer.publication_traffic(data))
        for name in (".", "..", "repo/other", "REPO-1", "a" * 101, "répo"):
            data = deepcopy(original)
            data["repository_traffic"]["repositories"][0]["repository"] = name
            with self.subTest(name=name):
                self.assertIn("Traffic data unavailable", renderer.repository_traffic_card(data))
                with patch.object(collector, "fetch") as request:
                    with self.assertRaises(collector.CollectionError):
                        collector.repository_traffic([{"name": name}, {"name": "repo-1"}], TRAFFIC,
                                                     datetime.now(timezone.utc))
                    request.assert_not_called()

    def test_cross_midnight_observation_and_invalid_minimized_window(self):
        data = traffic_snapshot(observed_on=date(2026, 12, 11))
        data["collected_at"] = data["contributions"]["to"] = "2026-12-10T23:59:00Z"
        data["contributions"]["from"] = "2025-12-11T00:00:00Z"
        data["repository_traffic"]["observed_at"] = "2026-12-11T00:01:00Z"
        self.assertEqual(renderer.publication_traffic(data)["status"], "partial")
        projected = renderer.publication_snapshot(data)
        self.assertEqual(renderer.repository_traffic_card(data), renderer.repository_traffic_card(projected))
        projected["repository_traffic"]["aggregate"]["last_date"] = "2026-12-12"
        self.assertIn("Traffic data unavailable", renderer.repository_traffic_card(projected))
        full = full_snapshot()
        full["repository_traffic"]["observed_at"] = "2026-12-24T12:00:05Z"
        self.assertIn("Traffic data unavailable", renderer.repository_traffic_card(full))

    def test_rollback_continues_and_preserves_backup_when_restoration_fails(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            names = (*renderer.CARD_NAMES, renderer.TRAFFIC_CARD)
            for name in names:
                (root / name).write_bytes(f"previous {name}".encode())
            replace = renderer.os.replace

            def failing_replace(source, target):
                if target.name == renderer.TRAFFIC_CARD or (source.name.endswith(".previous") and target.name == names[1]):
                    raise OSError("synthetic replacement failure")
                return replace(source, target)

            candidates = dict(zip(names, (renderer.github_card(None), renderer.languages_card(None),
                                          renderer.repository_traffic_card(None))))
            with patch.object(renderer.os, "replace", side_effect=failing_replace):
                with self.assertRaisesRegex(OSError, "Recovery backups retained"):
                    renderer.write_cards(candidates, root)
            self.assertEqual((root / names[0]).read_bytes(), f"previous {names[0]}".encode())
            self.assertEqual((root / names[2]).read_bytes(), f"previous {names[2]}".encode())
            backups = list(root.glob(f".profile-cards-*-{names[1]}.previous"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_bytes(), f"previous {names[1]}".encode())
            self.assertTrue(all(path.name.endswith(".previous") for path in root.glob(".profile-cards-*")))
