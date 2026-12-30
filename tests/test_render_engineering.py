"""Synthetic engineering SVG fixtures and rendering/security regressions."""

from copy import deepcopy
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from scripts import render_engineering as engineering, render_profile_stats as renderer
from scripts.profile_engineering import CI_CONCLUSIONS, FAILURE_REASONS, VERIFIED_TEST_WORKFLOWS, WORKFLOW_STATES
from scripts.profile_engineering_evidence import REVIEWED_PROJECTS, curated_evidence
from test_profile_engineering import (OBSERVED, ci_observation, engineering_snapshot, reference, repository,
                                      unknown_evidence)
from test_project_dashboard import project, snapshot


SVG = renderer.SVG


def reviewed_item(name, identifier, *, tests, live, ci=None):
    """All contents, including source references and run results, are synthetic."""
    item = repository(name, identifier)
    docs = reference(name, kind="documentation", path="README.md", location="blob")
    item["curated"] = unknown_evidence() | {
        "security_project": {"status": "verified", "source": reference(name, path=None), "failure_reason": None},
        "test_suite": {"status": "present" if tests else "absent", "frameworks": ["Synthetic framework"] if tests else [],
                       "source": reference(name, path="tests" if tests else None), "failure_reason": None},
        "live_integration": {"status": "documented" if live else "not_documented",
                             "integrations": ["Synthetic integration"] if live else [], "source": docs, "failure_reason": None},
        "historical_tests": {"status": "documented", "source": docs, "reported_outcome": "success",
                             "total": 98765, "passed": 98765, "failed": 0, "errors": 0, "skipped": 0, "failure_reason": None},
    }
    if ci is not None:
        item["ci"] = ci
    return item


def dashboard_snapshot(items=None):
    """Deterministic fixture used by tests and the ignored local SVG preview."""
    if items is None:
        log = reviewed_item("LogVigil", 1, tests=True, live=True, ci=ci_observation("LogVigil"))
        forge = reviewed_item("SecOpsForge", 2, tests=True, live=True, ci=ci_observation("SecOpsForge"))
        forge["ci"]["workflow"]["state"] = "disabled_manually"
        forge["ci"]["latest_completed_run"]["run"]["conclusion"] = "failure"
        forge["ci"]["latest_completed_run"]["run"]["run_started_at"] = "2026-12-20T08:15:00Z"
        forge["ci"]["latest_completed_run"]["run"]["updated_at"] = "2026-12-20T08:18:00Z"
        log["ci"]["latest_completed_run"]["run"]["run_started_at"] = "2026-11-12T10:00:00Z"
        log["ci"]["latest_completed_run"]["run"]["updated_at"] = "2026-11-12T10:03:00Z"
        lab = reviewed_item("SyntheticLab", 3, tests=True, live=False)
        audit = reviewed_item("SyntheticAudit", 4, tests=False, live=False)
        audit["ci"] = {"status": "absent", "workflow": None, "latest_completed_run": None, "failure_reason": None}
        items = [log, forge, lab, audit]
    data = snapshot([project(item["name"]) for item in items])
    data["engineering"] = {"schema_version": 1, "status": "complete", "observed_at": OBSERVED,
                           "items": items, "failure_reason": None}
    return data


def parsed(source):
    return ET.fromstring(source)


def all_text(source):
    return [node.text for node in parsed(source).iter(SVG + "text")]


def tiles(source):
    return [tuple(text.text for text in group.findall(SVG + "text"))
            for group in parsed(source).findall(SVG + "g") if group.find(f"{SVG}rect[@width='306']") is not None]


def ci_rows(source):
    return [group for group in parsed(source).findall(SVG + "g") if group.find(f"{SVG}rect[@width='624']") is not None]


def text_width(text):
    return sum(map(renderer.project_character_width, text.text or "")) * float(text.get("font-size"))


class EngineeringRenderingTests(unittest.TestCase):
    def test_complete_dashboard_values_are_calculated_from_fixture(self):
        source = engineering.engineering_dashboard_card(dashboard_snapshot(), synthetic_preview=True)
        engineering.validate_engineering_svg(source)
        self.assertEqual(parsed(source).get("width"), str(renderer.DASHBOARD_WIDTH))
        self.assertEqual([tile[1] for tile in tiles(source)], ["4", "3", "2", "2"])
        self.assertEqual([tile[2] for tile in tiles(source)], ["Source review", "Source review",
                                                             "GitHub Actions · 1 unknown", "Documentation"])
        texts = all_text(source)
        for value in ("Security Engineering", "Synthetic preview · Engineering evidence", "Continuous integration",
                      "LogVigil", "SecOpsForge", "Python Tests", "PowerShell CI", "Success", "Failure", "Disabled · manual",
                      "Run 2026-11-12 UTC", "Run 2026-12-20 UTC", "Collected 2026-12-24 12:00 UTC · Complete"):
            self.assertIn(value, texts)
        self.assertNotIn("98765", source)  # historical test execution count
        self.assertNotIn("https://github.com/", source)
        self.assertNotIn("tested current", source.lower())
        self.assertNotIn("Dependency Graph", source)

    def test_metrics_update_with_evidence_and_unreviewed_projects(self):
        data = dashboard_snapshot()
        items = data["engineering"]["items"]
        items.append(repository("new-code", 5))
        data = dashboard_snapshot(items)
        source = engineering.engineering_dashboard_card(data)
        self.assertEqual([tile[1] for tile in tiles(source)], ["4", "3", "2", "2"])
        self.assertEqual([tile[2] for tile in tiles(source)], ["Source review · 1 unknown", "Source review · 1 unknown",
                                                             "GitHub Actions · 2 unknown", "Documentation · 1 unknown"])
        items.append(reviewed_item("new-security", 6, tests=True, live=False))
        updated = engineering.engineering_dashboard_card(dashboard_snapshot(items))
        self.assertEqual([tile[1] for tile in tiles(updated)], ["5", "4", "2", "2"])
        self.assertNotIn("new-code", updated)  # no unverified CI row

    def test_curated_discovery_metrics_and_unverified_ci_count(self):
        items = []
        for identifier, name in enumerate(REVIEWED_PROJECTS, 101):
            item = repository(name, identifier)
            item["curated"] = curated_evidence(name)
            if name in VERIFIED_TEST_WORKFLOWS:
                item["ci"] = ci_observation(name)
            items.append(item)
        source = engineering.engineering_dashboard_card(dashboard_snapshot(items))
        self.assertEqual([tile[1] for tile in tiles(source)], ["9", "5", "2", "3"])
        self.assertEqual(tiles(source)[2][2], "GitHub Actions · 7 unknown")

    def test_partial_run_failure_preserves_workflow_and_curated_metric_counts(self):
        data = dashboard_snapshot()
        data["engineering"]["status"] = "partial"
        data["engineering"]["items"][0]["ci"]["latest_completed_run"] = {
            "status": "unavailable", "run": None, "failure_reason": "rate_limited",
        }
        source = engineering.engineering_dashboard_card(data)
        self.assertEqual([tile[1] for tile in tiles(source)], ["4", "3", "2", "2"])
        self.assertIn("Collected 2026-12-24 12:00 UTC · Partial", all_text(source))
        self.assertIn("Run unavailable", all_text(source))
        self.assertIn("Rate limited", all_text(source))
        self.assertNotIn("Success", all_text(source))
        data["engineering"]["items"][0]["ci"] = {"status": "unavailable", "workflow": None,
                                                "latest_completed_run": None, "failure_reason": "access_denied"}
        source = engineering.engineering_dashboard_card(data)
        self.assertEqual(tiles(source)[2], ("Projects with verified CI", "1", "GitHub Actions · 2 unknown"))
        self.assertIn("Curated workflow identity", all_text(source))
        self.assertIn("Access denied", all_text(source))

    def test_unknown_evidence_is_not_displayed_as_zero(self):
        source = engineering.engineering_dashboard_card(dashboard_snapshot([repository("unreviewed", 1)]))
        self.assertEqual([tile[1] for tile in tiles(source)], ["—"] * 4)
        self.assertTrue(all("1 unknown" in tile[2] for tile in tiles(source)))
        self.assertFalse(ci_rows(source))
        legacy = engineering_snapshot()
        source = engineering.engineering_dashboard_card(legacy)
        self.assertEqual([tile[1] for tile in tiles(source)], ["—"] * 4)
        self.assertIn("Security project unverified", all_text(source))
        self.assertEqual(len(ci_rows(source)), 2)

    def test_empty_inventory_zero_and_unavailable_observation_are_distinct(self):
        empty = engineering.engineering_dashboard_card(dashboard_snapshot([]))
        self.assertEqual([tile[1] for tile in tiles(empty)], ["0"] * 4)
        self.assertIn("No qualifying code projects.", all_text(empty))
        unavailable = dashboard_snapshot()
        unavailable["engineering"].update(status="unavailable", items=None, failure_reason="request_failed")
        for data in (None, {}, unavailable):
            with self.subTest(data=data is None):
                source = engineering.engineering_dashboard_card(data)
                self.assertEqual([tile[1] for tile in tiles(source)], ["—"] * 4)
                self.assertEqual([tile[2] for tile in tiles(source)], ["Unavailable"] * 4)
                self.assertIn("Engineering CI data unavailable.", all_text(source))
        self.assertIn("Attempted 2026-12-24 12:00 UTC · Unavailable", all_text(engineering.engineering_dashboard_card(unavailable)))

    def test_supported_conclusions_and_workflow_states_render_accurately(self):
        self.assertEqual(set(engineering.CONCLUSIONS), CI_CONCLUSIONS)
        self.assertEqual(set(engineering.WORKFLOW_LABELS), WORKFLOW_STATES)
        self.assertEqual(set(engineering.FAILURE_LABELS), FAILURE_REASONS)
        data = dashboard_snapshot()
        ci = data["engineering"]["items"][0]["ci"]
        for conclusion, (label, color) in engineering.CONCLUSIONS.items():
            with self.subTest(conclusion=conclusion):
                ci["latest_completed_run"]["run"]["conclusion"] = conclusion
                source = engineering.engineering_dashboard_card(data)
                labels = [node for node in ci_rows(source)[0].findall(SVG + "text") if node.text == label]
                self.assertEqual(len(labels), 1)
                self.assertEqual(labels[0].get("fill"), color)
        for state, label in engineering.WORKFLOW_LABELS.items():
            with self.subTest(state=state):
                ci["workflow"]["state"] = state
                self.assertIn(label, all_text(engineering.engineering_dashboard_card(data)))

    def test_run_date_unknown_and_completed_history_absence_are_explicit(self):
        data = dashboard_snapshot()
        ci = data["engineering"]["items"][0]["ci"]
        ci["latest_completed_run"]["run"]["run_started_at"] = None
        texts = all_text(engineering.engineering_dashboard_card(data))
        self.assertIn("Execution date unknown", texts)
        self.assertIn("Updated 2026-11-12 UTC", texts)
        self.assertNotIn("Run 2026-11-12 UTC", texts)
        for status, label in (("none", "No completed run"), ("unverified", "Run unverified")):
            ci["latest_completed_run"] = {"status": status, "run": None, "failure_reason": None}
            self.assertIn(label, all_text(engineering.engineering_dashboard_card(data)))
        for status, label in (("absent", "Workflow absent"), ("unverified", "CI unverified")):
            data["engineering"]["items"][0]["ci"] = {"status": status, "workflow": None,
                                                    "latest_completed_run": None, "failure_reason": None}
            self.assertIn(label, all_text(engineering.engineering_dashboard_card(data)))

    def test_long_repository_and_workflow_names_wrap_and_escape(self):
        name = "Synthetic-" + "W" * 88
        label = "Long synthetic verification <&> " + "Wide workflow name " * 12
        verified = {"id": 800001, "name": label, "path": ".github/workflows/test.yml", "source_url": "synthetic"}
        with patch.dict(VERIFIED_TEST_WORKFLOWS, {name: verified}):
            item = reviewed_item(name, 100, tests=True, live=True, ci=ci_observation(name))
            source = engineering.engineering_dashboard_card(dashboard_snapshot([item]))
        engineering.validate_engineering_svg(source)
        self.assertIn("&lt;&amp;&gt;", source)
        self.assertNotIn("<&>", source)
        row = ci_rows(source)[0]
        name_text = [node.text for node in row.findall(SVG + "text") if node.get("font-size") == "17"]
        workflow_text = [node.text for node in row.findall(SVG + "text") if node.get("font-size") == "14"]
        self.assertGreater(len(name_text), 1)
        self.assertGreater(len(workflow_text), 2)
        self.assertEqual("".join(name_text), name)
        self.assertEqual("".join(workflow_text).replace(" ", ""), label.replace(" ", ""))
        self.assert_layout(source)

    def assert_layout(self, source):
        root = parsed(source)
        height = int(root.get("height"))
        for group in root.findall(SVG + "g"):
            rect = group.find(SVG + "rect")
            if rect is None or rect.get("width") not in {"306", "624"}:
                continue
            x, y, width, row_height = (int(rect.get(key)) for key in ("x", "y", "width", "height"))
            self.assertLessEqual(x + width, 652)
            self.assertLessEqual(y + row_height, height - 12)
            texts = group.findall(SVG + "text")
            for text in texts:
                tx, ty, size = (float(text.get(key)) for key in ("x", "y", "font-size"))
                estimated = text_width(text)
                left = tx - estimated if text.get("text-anchor") == "end" else tx
                right = tx if text.get("text-anchor") == "end" else tx + estimated
                self.assertGreaterEqual(left, x + 12)
                self.assertLessEqual(right, x + width - 12)
                self.assertGreaterEqual(ty - size, y + 4)
                self.assertLessEqual(ty, y + row_height - 10)
                if width == 624 and tx < 426:
                    self.assertLessEqual(right, 426 - 8)
            if width == 306:
                value, annotation = texts[1:]
                self.assertLessEqual(float(value.get("x")) + text_width(value) + 10,
                                     float(annotation.get("x")) - text_width(annotation))
        rows = ci_rows(source)
        for first, second in zip(rows, rows[1:]):
            a, b = first.find(SVG + "rect"), second.find(SVG + "rect")
            self.assertLessEqual(int(a.get("y")) + int(a.get("height")) + 12, int(b.get("y")))
        header = [node for node in root.findall(SVG + "text") if node.get("y") == "63"]
        self.assertLessEqual(float(header[0].get("x")) + text_width(header[0]) + 12,
                             float(header[1].get("x")) - text_width(header[1]))

    def test_layout_bounds_determinism_and_native_style(self):
        data = dashboard_snapshot()
        source = engineering.engineering_dashboard_card(data, synthetic_preview=True)
        self.assertEqual(source, engineering.engineering_dashboard_card(deepcopy(data), synthetic_preview=True))
        self.assert_layout(source)
        self.assertLess(int(parsed(source).get("height")), 560)
        self.assert_layout(engineering.engineering_dashboard_card(None))
        project_card = parsed(renderer.project_dashboard_card(None))
        root = parsed(source)
        self.assertEqual(root.get("width"), project_card.get("width"))
        for suffix in ("background", "edge", "halo"):
            current = root.find(f".//*[@id='engineering-{suffix}']")
            existing = project_card.find(f".//*[@id='dashboard-{suffix}']")
            self.assertEqual([node.attrib for node in current], [node.attrib for node in existing])
        ids = [node.get("id") for node in root.iter() if node.get("id")]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertIn("profile-grid", ids)
        self.assertIn("profile-signal-glow", ids)

    def test_unavailable_engineering_does_not_change_existing_card_outputs(self):
        data = dashboard_snapshot()
        before = deepcopy(data)
        before.pop("engineering")
        data["engineering"].update(status="unavailable", items=None, failure_reason="request_failed")
        for card in (renderer.github_card, renderer.languages_card, renderer.repository_traffic_card,
                     renderer.project_dashboard_card, renderer.development_activity_card):
            self.assertEqual(card(before), card(data))
        published = renderer.publication_snapshot(data)
        self.assertEqual(published.pop("engineering"), data["engineering"])
        self.assertEqual(renderer.publication_snapshot(before), published)


class EngineeringSVGSecurityTests(unittest.TestCase):
    def setUp(self):
        self.data = dashboard_snapshot()
        self.source = engineering.engineering_dashboard_card(self.data)

    def test_invalid_engineering_model_evidence_is_rejected_before_rendering(self):
        def mutate(data, path, value):
            record = data
            for key in path[:-1]:
                record = record[key]
            record[path[-1]] = value

        paths = ((["engineering", "items", 0, "name"], "<svg onload='evil'>"),
                 (["engineering", "items", 0, "url"], "https://evil.invalid/LogVigil"),
                 (["engineering", "items", 0, "ci", "workflow", "name"], "Dependency Graph"),
                 (["engineering", "items", 0, "ci", "latest_completed_run", "run", "url"], "https://evil.invalid/run"),
                 (["engineering", "items", 0, "curated", "raw_token"], "synthetic-secret"),
                 (["engineering", "observed_at"], "<script>"))
        for path, value in paths:
            with self.subTest(path=path):
                data = deepcopy(self.data)
                mutate(data, path, value)
                with self.assertRaises(ValueError):
                    engineering.engineering_dashboard_card(data)

    def test_invalid_elements_attributes_urls_and_markup_are_rejected(self):
        unsafe = (
            '<script>alert(1)</script>', '<foreignObject/>', '<image href="https://evil.invalid/a.png"/>',
            '<a href="javascript:alert(1)"><text>Click</text></a>', '<set attributeName="fill" to="red"/>',
            '<rect onload="alert(1)"/>', '<rect fill="https://evil.invalid"/>', '<rect fill="url(https://evil.invalid)"/>',
            '<rect fill="url(#missing)"/>', '<rect fill="none" width="-1"/>',
            '<rect style="background:url(//evil.invalid)"/>', '<g id="engineering-title"/>',
            '<text><rect/></text>', '<svg/>', '<style>@import "https://evil.invalid/style.css";</style>',
        )
        for markup in unsafe:
            with self.subTest(markup=markup):
                with self.assertRaises(ValueError):
                    engineering.validate_engineering_svg(self.source.replace("</svg>", markup + "</svg>"))
        with self.assertRaises(ValueError):
            engineering.validate_engineering_svg('<?xml-stylesheet type="text/css" href="https://evil.invalid/a.css"?>' + self.source)

    def test_animation_attributes_synchronization_and_static_fallback(self):
        root = parsed(self.source)
        motion = root.find(f".//{SVG}g[@id='profile-circuit-motion']")
        self.assertGreater(len(motion), 4)
        self.assertIn("prefers-reduced-motion: reduce", self.source)
        self.assertTrue(all(node.tag != SVG + "text" for node in motion.iter()))
        self.assertTrue(all(node.get("opacity") == "0" for route in motion for node in route))
        self.assertTrue(all(node.get("repeatCount") == "indefinite" for node in motion.iter()
                            if node.tag in {SVG + "animate", SVG + "animateMotion"}))
        # Removing the motion layer leaves the visible metric and CI texts.
        root.remove(motion)
        self.assertEqual([node.text for node in root.iter(SVG + "text")], all_text(self.source))
        mutations = (
            self.source.replace('attributeName="opacity"', 'attributeName="href"', 1),
            self.source.replace('values="0;.85;.85;0;0"', 'values="0;javascript:alert(1);0"', 1),
            self.source.replace('keyPoints="0;1;1"', 'keyPoints="0;2;1"', 1),
            re.sub(r'dur="[^"]+"', 'dur="0.01s"', self.source, count=1),
            re.sub(r'begin="[^"]+"', 'begin="click"', self.source, count=1),
            re.sub(r'dur="[^"]+"', 'dur="10s"', self.source, count=1),
            self.source.replace('repeatCount="indefinite"', 'repeatCount="NaN"', 1),
            re.sub(r'<animateMotion path="[^"]+"', '<animateMotion path="M0 0L1 1"', self.source, count=1),
            re.sub(r'transform="translate\([^\"]+\)"', 'transform="translate(0 0)"', self.source, count=1),
            self.source.replace('keyTimes="', 'keyTimes="0;0;', 1),
        )
        for index, mutated in enumerate(mutations):
            with self.subTest(mutated=index):
                self.assertNotEqual(mutated, self.source)
                with self.assertRaises(ValueError):
                    engineering.validate_engineering_svg(mutated)

    def test_preview_paths_are_confined_to_ignored_preview_directories(self):
        self.assertEqual(engineering.preview_path(renderer.ROOT / "preview-engineering"),
                         renderer.ROOT / "preview-engineering" / engineering.ENGINEERING_CARD)
        for path in (renderer.ROOT / "assets", renderer.ROOT, renderer.ROOT / "preview-engineering" / ".." / "assets"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                engineering.preview_path(path)

    def test_preview_replacement_preserves_previous_file_on_failure(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / engineering.ENGINEERING_CARD
            engineering.write_preview(path, self.source)
            self.assertEqual(path.read_bytes(), self.source.encode("utf-8"))
            with patch.object(engineering.os, "replace", side_effect=OSError("synthetic replacement failure")):
                with self.assertRaises(OSError):
                    engineering.write_preview(path, engineering.engineering_dashboard_card(None))
            self.assertEqual(path.read_bytes(), self.source.encode("utf-8"))
            self.assertEqual(list(path.parent.iterdir()), [path])


if __name__ == "__main__":
    unittest.main()
