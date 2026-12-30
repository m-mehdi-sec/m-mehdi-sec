"""Exercise the local collection-to-publication contract with synthetic observations."""

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import textwrap
import unittest
from unittest.mock import patch

from scripts import render_profile_stats as renderer
from scripts.profile_engineering_history import HISTORY_FILE, identity, validate_history
from scripts.profile_engineering_evidence import REVIEWED_PROJECTS
from scripts.profile_projects import displayed_projects, replace_project_links, validated_projects
from scripts.profile_activity import replace_activity_links, validated_activity
from test_development_activity import README, commit_event
from test_profile_engineering import repository
from test_project_dashboard import project, snapshot
from test_profile_statistics_workflow import bash_executable
from test_render_unified_dashboard import unified_fixture, project_rows, root_of, text_nodes


def collection(hour=12):
    # Mock the verified collector's output. Actual preview fixtures retain
    # their explicit synthetic marker and are rejected by publication.
    data = unified_fixture()
    del data["synthetic_preview"]
    data["engineering_inventory"] = sorted(map(identity, data["engineering"]["items"]), key=lambda item: item["name"])
    data["collected_at"] = data["contributions"]["to"] = f"2026-12-24T{hour:02d}:00:00Z"
    data["projects"]["observed_at"] = f"2026-12-24T{hour:02d}:00:04Z"
    data["engineering"]["observed_at"] = f"2026-12-24T{hour:02d}:00:10Z"
    data["development_activity"] = {"schema_version": 1, "status": "complete",
                                    "observed_at": f"2026-12-24T{hour:02d}:00:06Z", "items": []}
    return data


def unavailable(data):
    data["engineering"].update(status="unavailable", items=None, failure_reason="rate_limited")
    return data


class UnifiedPublicationTests(unittest.TestCase):
    def setUp(self):
        # Supply an explicitly synthetic source-review catalog, while running
        # the real catalog-to-snapshot validation and history reconciliation.
        catalog = {}
        for item in unified_fixture()["engineering"]["items"]:
            curated = item["curated"]
            if curated.get("security_project", {}).get("status") != "verified":
                continue
            source = curated["security_project"]["source"]
            catalog[item["name"]] = {"repository_id": item["repository_id"], "sha": source["commit_sha"],
                "version": source["version"], "frameworks": curated["test_suite"]["frameworks"],
                "tests": curated["test_suite"]["source"]["path"], "live": curated["live_integration"]["integrations"],
                "docs": curated["live_integration"]["source"]["path"],
                "verified_ci_absent": item["name"] == "SyntheticDriftCollector",
                "historical": {key: curated["historical_tests"][key] for key in ("total", "passed", "failed", "errors", "skipped")}}
        catalog_patch = patch.dict(REVIEWED_PROJECTS, catalog, clear=True)
        catalog_patch.start()
        self.addCleanup(catalog_patch.stop)
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.readme = self.root / "README.md"
        self.readme.write_bytes(README)
        self.source = self.root / "collection.json"
        self.assets = self.root / "assets"
        self.assets.mkdir()
        self.sequence = 0

    def render(self, data, *, expect_success=True, input_path=None):
        self.sequence += 1
        out = self.root / f"artifact-{self.sequence}"
        source = input_path or self.source
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text(json.dumps(data), encoding="utf-8")
        with patch.object(sys, "argv", ["render_profile_stats.py", "--input", str(source), "--output-dir", str(out),
                                       "--readme", str(self.readme), "--publication"]), redirect_stdout(StringIO()), redirect_stderr(StringIO()) as errors:
            code = renderer.main()
        self.assertEqual(code, 0 if expect_success else 1, errors.getvalue())
        if expect_success:
            renderer.validate_publication(out, self.readme)
        return out

    def simulate_publication(self, out):
        for name in (*renderer.CARD_NAMES, renderer.TRAFFIC_CARD, renderer.DASHBOARD_CARD, renderer.ACTIVITY_CARD, HISTORY_FILE):
            if (out / name).exists():
                shutil.copyfile(out / name, self.assets / name)
        if (out / "README.md").exists():
            shutil.copyfile(out / "README.md", self.readme)

    def test_complete_unified_artifact_uses_existing_path_and_canonical_metadata(self):
        data = collection()
        data["raw_response"] = "synthetic-private-field"
        out = self.render(data)
        published = renderer.read_snapshot(out / "profile-stats.json")
        self.assertEqual(published["engineering"], data["engineering"])
        self.assertEqual(published["engineering_inventory"], data["engineering_inventory"])
        self.assertEqual(published["unified_publication"], "rendered")
        self.assertNotIn("raw_response", published)
        source = (out / renderer.DASHBOARD_CARD).read_text(encoding="utf-8")
        root = root_of(source)
        self.assertEqual((root.get("width"), root.get("height")), ("680", "681"))
        self.assertEqual(root.get("aria-labelledby"), "unified-title unified-description")
        self.assertIn("6 unverified", text_nodes(root))
        self.assertNotIn("Synthetic preview", source)
        self.assertNotIn("https://github.com/", source)
        history = validate_history(json.loads((out / HISTORY_FILE).read_bytes()))
        self.assertEqual(len(history["records"]), data["public_code_project_count"])
        self.assertEqual({row["observed_at"] for row in history["records"]}, {data["engineering"]["observed_at"]})
        self.assertEqual({p.name for p in out.iterdir()}, {*renderer.CARD_NAMES, renderer.TRAFFIC_CARD,
                         renderer.DASHBOARD_CARD, renderer.ACTIVITY_CARD, HISTORY_FILE, "README.md", "profile-stats.json"})
        expected = replace_activity_links(replace_project_links(README, validated_projects(data)), validated_activity(data))
        self.assertEqual((out / "README.md").read_bytes(), expected)

    def test_automatic_rotation_and_stable_release_refresh(self):
        first = self.render(collection())
        self.simulate_publication(first)
        data = collection(13)
        items = data["projects"]["items"]
        items.append(project("NewQualifyingCode", pushed="2026-12-24T12:30:00Z",
                             stable={"tag": "v2.0.0", "published_at": "2026-12-24T12:29:00Z"}))
        existing = next(item for item in items if item["name"] == "SyntheticBaselineAnalyzer")
        existing["latest_stable_release"] = {"tag": "v3.0.0", "published_at": "2026-12-24T12:15:00Z"}
        totals = snapshot(items)
        for key in ("public_repository_count", "public_code_project_count", "language_bytes", "language_total_bytes"):
            data[key] = totals[key]
        new = repository("NewQualifyingCode", 999)
        data["engineering"]["items"].append(new)
        data["engineering_inventory"] = sorted(map(identity, data["engineering"]["items"]), key=lambda item: item["name"])
        out = self.render(data)
        root = root_of((out / renderer.DASHBOARD_CARD).read_bytes())
        rows = project_rows(root)
        self.assertEqual(len(rows), 5)
        self.assertIn("NewQualifyingCode", text_nodes(rows[0]))
        self.assertIn("v2.0.0", text_nodes(rows[0]))
        self.assertIn("v3.0.0", text_nodes(rows[1]))
        selected = displayed_projects(validated_projects(data))
        self.assertEqual([text_nodes(row)[0] for row in rows], [item["name"] for item in selected])
        self.assertEqual((out / "README.md").read_bytes(), replace_activity_links(
            replace_project_links(self.readme.read_bytes(), validated_projects(data)), validated_activity(data)))

    def test_verified_absence_differs_from_unverified_and_failed_ci(self):
        data = collection()
        item = next(item for item in data["engineering"]["items"] if item["name"] == "SyntheticDriftCollector")
        item["ci"]["status"] = "absent"
        out = self.render(data)
        texts = text_nodes(root_of((out / renderer.DASHBOARD_CARD).read_bytes()))
        self.assertIn("5 unverified", texts)
        self.assertNotIn("6 unverified", texts)
        item["ci"].update(status="unavailable", failure_reason="request_failed")
        data["engineering"]["status"] = "partial"
        out = self.render(data)
        texts = text_nodes(root_of((out / renderer.DASHBOARD_CARD).read_bytes()))
        self.assertIn("5 unverified · 1 failed", texts)

    def test_partial_and_unavailable_collection_retain_timestamped_evidence(self):
        first = self.render(collection())
        self.simulate_publication(first)
        data = collection(13)
        data["engineering"]["status"] = "partial"
        log, forge = data["engineering"]["items"][:2]
        log["ci"] = {"status": "unavailable", "workflow": None, "latest_completed_run": None, "failure_reason": "rate_limited"}
        forge["ci"]["latest_completed_run"]["run"]["conclusion"] = "failure"
        partial = self.render(data)
        source = (partial / renderer.DASHBOARD_CARD).read_text(encoding="utf-8")
        self.assertIn("Retained success", source)
        self.assertIn("Workflow unknown", source)
        self.assertIn("Failure", text_nodes(root_of(source)))
        self.assertIn("2026-12-24 12:00 UTC", source)
        self.assertIn("Collected 2026-12-24 13:00 UTC", source)
        records = {record["item"]["name"]: record for record in json.loads((partial / HISTORY_FILE).read_bytes())["records"]}
        self.assertEqual(records["LogVigil"]["observed_at"], "2026-12-24T12:00:10Z")
        self.assertEqual(records["SecOpsForge"]["observed_at"], "2026-12-24T13:00:10Z")
        self.simulate_publication(partial)
        out = self.render(unavailable(collection(14)))
        source = (out / renderer.DASHBOARD_CARD).read_text(encoding="utf-8")
        self.assertIn("Retained success", source)
        self.assertIn("Retained failure", source)
        self.assertIn("Last known active", source)
        self.assertIn("oldest 2026-12-24 12:00 UTC", source)
        self.assertIn("New collection attempted 2026-12-24 14:00 UTC", source)
        self.assertEqual((out / HISTORY_FILE).read_bytes(), (partial / HISTORY_FILE).read_bytes())
        self.assertEqual(renderer.read_snapshot(out / "profile-stats.json")["engineering"]["status"], "unavailable")

    def test_changed_identity_or_default_branch_excludes_prior_evidence(self):
        self.simulate_publication(self.render(collection()))
        for key, value in (("repository_id", 9000), ("default_branch", "different")):
            with self.subTest(key=key):
                data = unavailable(collection(13))
                log = next(item for item in data["engineering_inventory"] if item["name"] == "LogVigil")
                log[key] = value
                out = self.render(data)
                self.assertIn("CI data unavailable", text_nodes(root_of((out / renderer.DASHBOARD_CARD).read_bytes())))
                records = json.loads((out / HISTORY_FILE).read_bytes())["records"]
                self.assertNotIn("LogVigil", {record["item"]["name"] for record in records})

    def test_removed_renamed_and_corrupt_history_are_never_reclassified(self):
        self.simulate_publication(self.render(collection()))
        for rename in (False, True):
            data = unavailable(collection(13))
            project_item = next(item for item in data["projects"]["items"] if item["name"] == "LogVigil")
            identity_item = next(item for item in data["engineering_inventory"] if item["name"] == "LogVigil")
            if rename:
                project_item.update(name="RenamedProject", url="https://github.com/m-mehdi-sec/RenamedProject")
                identity_item["name"] = "RenamedProject"
                data["engineering_inventory"].sort(key=lambda item: item["name"])
            else:
                data["projects"]["items"].remove(project_item)
                data["engineering_inventory"].remove(identity_item)
                totals = snapshot(data["projects"]["items"])
                for key in ("public_repository_count", "public_code_project_count", "language_bytes", "language_total_bytes"):
                    data[key] = totals[key]
            artifact = self.render(data)
            records = json.loads((artifact / HISTORY_FILE).read_bytes())["records"]
            self.assertNotIn("LogVigil", {record["item"]["name"] for record in records})
            self.assertNotIn("LogVigil", (artifact / renderer.DASHBOARD_CARD).read_text(encoding="utf-8"))
        (self.assets / HISTORY_FILE).write_text('{"schema_version":1,"schema_version":2}', encoding="utf-8")
        artifact = self.render(unavailable(collection(13)))
        self.assertIn("CI data unavailable", text_nodes(root_of((artifact / renderer.DASHBOARD_CARD).read_bytes())))
        self.assertEqual(json.loads((artifact / HISTORY_FILE).read_bytes())["records"], [])

    def test_retained_run_preserves_current_disabled_workflow_state(self):
        self.simulate_publication(self.render(collection()))
        data = collection(13)
        data["engineering"]["status"] = "partial"
        ci = data["engineering"]["items"][0]["ci"]
        ci["workflow"]["state"] = "disabled_manually"
        ci["latest_completed_run"] = {"status": "unavailable", "run": None, "failure_reason": "request_failed"}
        out = self.render(data)
        root = root_of((out / renderer.DASHBOARD_CARD).read_bytes())
        cell = root.find(f".//{renderer.SVG}g[@id='unified-ci-1']")
        self.assertIn("Retained success", text_nodes(cell))
        self.assertIn("Disabled · manual", text_nodes(cell))
        self.assertNotIn("Workflow active", text_nodes(cell))
        self.assertEqual(renderer.read_snapshot(out / "profile-stats.json")["engineering"]["items"][0]["ci"], ci)
        record = next(record for record in json.loads((out / HISTORY_FILE).read_bytes())["records"]
                      if record["item"]["name"] == "LogVigil")
        self.assertEqual(record["observed_at"], "2026-12-24T13:00:10Z")
        self.assertEqual(record["retained_run"]["observed_at"], "2026-12-24T12:00:10Z")
        self.simulate_publication(out)
        outage = self.render(unavailable(collection(14)))
        root = root_of((outage / renderer.DASHBOARD_CARD).read_bytes())
        cell = root.find(f".//{renderer.SVG}g[@id='unified-ci-1']")
        self.assertIn("Retained success", text_nodes(cell))
        self.assertIn("Last known disabled · manual", text_nodes(cell))
        self.assertNotIn("Last known active", text_nodes(cell))

    def test_invalid_engineering_and_invalid_projects_are_isolated(self):
        malformed = collection()
        malformed["engineering"]["items"][0]["ci"]["workflow"]["name"] = "Dependency Graph"
        out = self.render(malformed)
        published = renderer.read_snapshot(out / "profile-stats.json")
        self.assertIsNone(published["engineering"])
        self.assertIn("Invalid engineering metadata", text_nodes(root_of((out / renderer.DASHBOARD_CARD).read_bytes())))
        self.assertNotIn("Dependency Graph", (out / "profile-stats.json").read_text(encoding="utf-8"))
        self.simulate_publication(self.render(collection()))
        previous = (self.assets / renderer.DASHBOARD_CARD).read_bytes(), self.readme.read_bytes()
        for projects in ({"schema_version": 1, "status": "unavailable"}, {"schema_version": 1, "status": "complete", "items": [None]}):
            data = collection(13)
            data["projects"] = projects
            out = self.render(data)
            self.assertEqual(renderer.read_snapshot(out / "profile-stats.json")["unified_publication"], "retained")
            self.assertFalse((out / renderer.DASHBOARD_CARD).exists())
            self.assertFalse((out / HISTORY_FILE).exists())
            self.assertFalse((out / "README.md").exists())
            self.assertTrue((out / renderer.CARD_NAMES[0]).exists())
            self.simulate_publication(out)
            self.assertEqual(previous, ((self.assets / renderer.DASHBOARD_CARD).read_bytes(), self.readme.read_bytes()))

    def test_render_failure_preserves_dashboard_and_updates_independent_activity(self):
        self.simulate_publication(self.render(collection()))
        previous = (self.assets / renderer.DASHBOARD_CARD).read_bytes()
        history = (self.assets / HISTORY_FILE).read_bytes()
        data = collection(13)
        data["development_activity"]["items"] = [commit_event("LogVigil", 61)]
        with patch.object(renderer, "unified_artifacts", side_effect=ValueError("synthetic SVG validation failure")):
            out = self.render(data)
        self.assertFalse((out / renderer.DASHBOARD_CARD).exists())
        self.assertFalse((out / HISTORY_FILE).exists())
        self.assertEqual((out / "README.md").read_bytes(), replace_activity_links(self.readme.read_bytes(), validated_activity(data)))
        self.assertTrue((out / renderer.ACTIVITY_CARD).exists())
        self.simulate_publication(out)
        self.assertEqual((self.assets / renderer.DASHBOARD_CARD).read_bytes(), previous)
        self.assertEqual((self.assets / HISTORY_FILE).read_bytes(), history)

    def test_publication_staging_rejects_nonempty_targets_and_isolates_late_svg_failure(self):
        data = collection()
        existing = self.root / "existing"
        existing.mkdir()
        sentinel = existing / renderer.DASHBOARD_CARD
        sentinel.write_bytes(b"previous")
        with self.assertRaises(ValueError):
            renderer.write_publication_bundle({}, data, existing, self.readme, readme=None, history=None)
        self.assertEqual(sentinel.read_bytes(), b"previous")
        # A candidate that fails the second SVG validation must not leave
        # inconsistent optional artifacts in the output directory.
        with patch.object(renderer, "unified_artifacts", return_value=("<broken", b"{}")):
            artifact = self.render(data)
        self.assertEqual({path.name for path in artifact.iterdir()}, {*renderer.CARD_NAMES, renderer.TRAFFIC_CARD, "profile-stats.json"})
        self.assertEqual(renderer.read_snapshot(artifact / "profile-stats.json")["unified_publication"], "retained")
        with patch.object(renderer, "github_card", return_value="<broken"):
            self.assertFalse(self.render(data, expect_success=False).exists())

    def test_activity_renderer_exception_keeps_unified_dashboard_and_project_links(self):
        data = collection()
        with patch.object(renderer, "development_activity_card", side_effect=RuntimeError("synthetic renderer failure")):
            out = self.render(data)
        self.assertTrue((out / renderer.DASHBOARD_CARD).exists())
        self.assertTrue((out / HISTORY_FILE).exists())
        self.assertFalse((out / renderer.ACTIVITY_CARD).exists())
        self.assertEqual((out / "README.md").read_bytes(), replace_project_links(README, validated_projects(data)))

    def test_legacy_or_unreconciled_observation_preserves_existing_unified_publication(self):
        self.simulate_publication(self.render(collection()))
        for data in (collection(13), unavailable(collection(13))):
            del data["engineering_inventory"]
            if data["engineering"]["status"] == "complete":
                del data["engineering"]
            out = self.render(data)
            self.assertFalse((out / renderer.DASHBOARD_CARD).exists())
            self.assertFalse((out / HISTORY_FILE).exists())
            self.assertTrue((out / renderer.ACTIVITY_CARD).exists())

    def test_canonical_artifacts_and_synthetic_preview_exclusion(self):
        out = self.render(collection())
        for name in (renderer.DASHBOARD_CARD, HISTORY_FILE, "README.md"):
            path = out / name
            original = path.read_bytes()
            path.write_bytes(original + b"\n")
            with self.assertRaises(renderer.OptionalPublicationError):
                renderer.validate_publication(out, self.readme)
            path.write_bytes(original)
        base = out / renderer.CARD_NAMES[0]
        original = base.read_bytes()
        base.write_bytes(original + b"\n")
        with self.assertRaises(ValueError) as error:
            renderer.validate_publication(out, self.readme)
        self.assertNotIsInstance(error.exception, renderer.OptionalPublicationError)
        base.write_bytes(original)
        data = json.loads((out / "profile-stats.json").read_bytes())
        data["engineering"]["items"][0]["ci"]["credential"] = "fake-private-field"
        (out / "profile-stats.json").write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(ValueError) as error:
            renderer.validate_publication(out, self.readme)
        self.assertNotIsInstance(error.exception, renderer.OptionalPublicationError)
        strict = json.dumps(renderer.publication_snapshot(collection()) | {"unified_publication": "rendered"})
        (out / "profile-stats.json").write_text(strict.replace('"schema_version": 1', '"schema_version": 1, "schema_version": 1', 1), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Duplicate JSON"):
            renderer.validate_publication(out, self.readme)
        self.assertFalse(self.render(unified_fixture(), expect_success=False).exists())
        self.assertFalse(self.render(collection(), expect_success=False, input_path=self.root / "preview-engineering" / "fixture.json").exists())

    def test_historical_records_reject_duplicate_identities_and_invalid_chronology(self):
        out = self.render(collection())
        original = json.loads((out / HISTORY_FILE).read_bytes())
        for mutate in (lambda data: data["records"].append(deepcopy(data["records"][0])),
                       lambda data: data["records"][0].update(observed_at="2025-01-01T00:00:00Z"),
                       lambda data: data["records"][0]["item"].update(url="https://evil.invalid/repo")):
            changed = deepcopy(original)
            mutate(changed)
            with self.assertRaises(ValueError):
                validate_history(changed)

    def test_workflow_uses_existing_permissions_and_allowlisted_history(self):
        workflow = (renderer.ROOT / ".github/workflows/profile-statistics.yml").read_text(encoding="utf-8")
        self.assertIn('cron: "37 * * * *"', workflow)
        self.assertEqual(workflow.count("contents: read"), 1)
        self.assertEqual(workflow.count("contents: write"), 1)
        self.assertIn("permissions: {}", workflow)
        self.assertNotIn("actions: read", workflow)
        self.assertIn("${{ runner.temp }}/profile-stats/" + HISTORY_FILE, workflow)
        self.assertIn("cards+=(assets/" + HISTORY_FILE + ")", workflow)
        self.assertIn('validate_publication(cards_dir, Path("README.md"))', workflow)
        self.assertIn('except OptionalPublicationError:', workflow)
        self.assertEqual(workflow.count('"$publication_scope" == all'), 3)

    @unittest.skipUnless(bash_executable(), "Bash is required to exercise the publish scope")
    def test_publisher_base_only_scope_never_copies_optional_artifacts(self):
        workflow = (renderer.ROOT / ".github/workflows/profile-statistics.yml").read_text(encoding="utf-8")
        step = workflow.split("- name: Validate, commit and push changed cards\n", 1)[1]
        run = textwrap.dedent(step.split("        run: |\n", 1)[1])
        cards = self.root / "profile-stats"
        cards.mkdir()
        # Use a private mock checkout, even for the destination type checks.
        checkout = self.root / "checkout"
        checkout.mkdir()
        (checkout / "assets").mkdir()
        (checkout / "README.md").touch()
        for name in (*renderer.CARD_NAMES, renderer.TRAFFIC_CARD, renderer.DASHBOARD_CARD,
                     renderer.ACTIVITY_CARD, HISTORY_FILE, "README.md"):
            (cards / name).touch()
        # Exercise the actual shell branches without executing a Git command,
        # copying an asset, starting Actions, or performing a network write.
        mocks = '''git() {
  if [[ "$1" == rev-parse ]]; then printf '%s\\n' "$SOURCE_SHA"; fi
  if [[ "$1" == commit || "$1" == push ]]; then return 99; fi
  return 0
}
python3() { cat >/dev/null; printf '%s\\n' "$TEST_SCOPE"; }
cp() { printf '%s\\n' "COPY ${@: -1}"; }
'''
        for scope in ("all", "base-only"):
            result = subprocess.run([bash_executable(), "--noprofile", "--norc", "-e", "-s"],
                input=(mocks + run).encode(), capture_output=True, check=True,
                cwd=checkout, env=os.environ | {"SOURCE_SHA": "test-source", "RUNNER_TEMP": self.root.as_posix(), "TEST_SCOPE": scope})
            copies = {line.removeprefix("COPY ") for line in result.stdout.decode().splitlines() if line.startswith("COPY ")}
            expected = {f"assets/{name}" for name in (*renderer.CARD_NAMES, renderer.TRAFFIC_CARD)}
            if scope == "all":
                expected.update({f"assets/{renderer.DASHBOARD_CARD}", f"assets/{renderer.ACTIVITY_CARD}",
                                 f"assets/{HISTORY_FILE}", "README.md"})
            self.assertEqual(copies, expected)
        (checkout / "assets" / HISTORY_FILE).mkdir()
        invalid = subprocess.run([bash_executable(), "--noprofile", "--norc", "-e", "-s"],
            input=(mocks + run).encode(), capture_output=True, cwd=checkout,
            env=os.environ | {"SOURCE_SHA": "test-source", "RUNNER_TEMP": self.root.as_posix(), "TEST_SCOPE": "all"})
        self.assertNotEqual(invalid.returncode, 0)
        self.assertNotIn(b"COPY ", invalid.stdout)


if __name__ == "__main__":
    unittest.main()
