"""Synthetic unified dashboard fixtures and focused composition regressions."""

from copy import deepcopy
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from scripts import dashboard_logos, render_engineering as engineering, render_profile_stats as renderer, render_unified_dashboard as unified
from scripts.profile_engineering import CI_CONCLUSIONS, WORKFLOW_STATES
from scripts.profile_projects import displayed_projects, replace_project_links, validated_projects
from test_profile_engineering import OBSERVED, repository
from test_project_dashboard import README, project, snapshot
from test_render_engineering import dashboard_snapshot, reviewed_item, text_width


SVG = renderer.SVG
PREVIEW_CASES = ("complete", "partial", "engineering-unavailable", "long-text", "mixed-ci")


def unified_fixture(case="complete"):
    """Deterministic synthetic project data and synthetic CI observations."""
    base = dashboard_snapshot()
    items = base["engineering"]["items"][:2]
    if case != "mixed-ci":
        items[1]["ci"]["workflow"]["state"] = "active"
        items[1]["ci"]["latest_completed_run"]["run"]["conclusion"] = "success"
    specifications = [
        ("SyntheticBaselineAnalyzer", "Python", True, False, "v1.1.0", "2026-12-23",
         "Endpoint baseline evaluation, validated system inventory, weighted risk prioritization and structured security reporting."),
        ("SyntheticDriftCollector", "Python", True, True, "v1.2.0", "2026-12-22",
         "Hybrid Windows and Linux collection with security snapshots, input validation, historical comparison and controlled drift reporting."),
        ("SyntheticIdentityCorrelation", "PowerShell", True, False, "v1.1.0", "2026-12-21",
         "Identity-aware authentication correlation, time-window analysis, duplicate detection and structured findings for initial investigation."),
        ("FjordvikSecurityAudit", "Shell", False, False, None, "2026-12-20",
         "Cross-shell security auditing for simulated server inventories, authentication events and consistent CSV reporting."),
        ("SyntheticLogAnalysis", "PowerShell", True, False, "v1.0.0", "2026-12-19",
         "Configurable authentication thresholds, evidence preservation, input validation and detection of suspicious login patterns."),
    ]
    if case == "long-text":
        specifications[0] = (
            "SyntheticEndpointSecurityBaselineAndIdentityCorrelation-" + "W" * 37,
            "Python", True, False, "v2026.12-" + "release-integrity-verification-" * 3 + "final", "2026-12-23",
            ("Synthetic long-description layout fixture containing intentionally detailed project evidence. "
             "The example covers input and output validation, cross-platform collection, source-referenced security "
             "observations, historical comparison, and controlled exception handling. "
             "It also includes a long unbroken identifier " + "W" * 100 + " and explicitly escaped text <input> & <report>."),
        )
    projects = []
    for index, (name, language, tests, live, tag, day, description) in enumerate(specifications, 10):
        item = reviewed_item(name, index, tests=tests, live=live)
        items.append(item)
        stable = {"tag": tag, "published_at": day + "T08:00:00Z"} if tag else None
        projects.append(project(name, languages={language: 100 + index}, pushed=day + "T12:00:00Z",
                                stable=stable, description=description))
    projects.extend([
        project("LogVigil", languages={"Python": 230}, pushed="2026-11-12T10:00:00Z", description="Synthetic CI layout fixture."),
        project("SecOpsForge", languages={"PowerShell": 170}, pushed="2026-11-10T10:00:00Z", description="Synthetic CI layout fixture."),
    ])
    unknown = repository("SyntheticUnreviewedCode", 30)
    items.append(unknown)
    projects.append(project(unknown["name"], pushed=None))
    # Deliberately reverse the incoming order; selection must use push order.
    data = snapshot(list(reversed(projects)))
    data["synthetic_preview"] = True
    data["engineering"] = {"schema_version": 1, "status": "complete", "observed_at": OBSERVED,
                           "items": items, "failure_reason": None}
    if case == "partial":
        data["engineering"]["status"] = "partial"
        items[1]["ci"]["latest_completed_run"] = {"status": "unavailable", "run": None, "failure_reason": "rate_limited"}
        items[2]["curated"]["live_integration"] = {"status": "unavailable", "source": None,
                                                    "integrations": None, "failure_reason": "not_found"}
    elif case == "engineering-unavailable":
        data["engineering"].update(status="unavailable", items=None, failure_reason="request_failed")
    elif case not in {"complete", "long-text", "mixed-ci"}:
        raise ValueError("Unknown unified preview fixture.")
    return data


def root_of(source):
    return ET.fromstring(source)


def find_group(root, identifier):
    return root.find(f".//{SVG}g[@id='{identifier}']")


def text_nodes(node):
    return [text.text for text in node.iter(SVG + "text")]


def project_rows(root):
    group = find_group(root, "unified-project-list")
    return [row for row in group.findall(SVG + "g") if row.get("id", "").startswith("unified-project-row-")]


def metric_value(root, index):
    return find_group(root, f"unified-metric-{index}").findall(SVG + "text")[0].text


class UnifiedDashboardTests(unittest.TestCase):
    def test_composition_preserves_project_selection_metadata_and_link_mechanism(self):
        data = unified_fixture()
        original = deepcopy(data)
        source = unified.unified_dashboard_card(data, synthetic_preview=True)
        self.assertEqual(data, original)
        unified.validate_unified_svg(source)
        root = root_of(source)
        sections = unified.resolve_dashboard_sections(data)
        selected = displayed_projects(validated_projects(data))
        self.assertEqual(len(selected), 5)
        self.assertEqual(sections.projects, validated_projects(data))
        rows = project_rows(root)
        self.assertEqual(len(rows), 5)
        for row, item in zip(rows, selected):
            texts = text_nodes(row)
            self.assertEqual(texts[0], item["name"])
            release = item["latest_stable_release"]
            self.assertIn(release["tag"] if release else "No stable release", texts)
            self.assertNotIn(item["description"], texts)
            self.assertNotIn("Language", texts)
            self.assertNotIn("Latest release", texts)
            self.assertNotIn("Last push", texts)
            if release:
                self.assertNotIn(release["published_at"][:10], texts)
            self.assertIsNotNone(row.find(SVG + "g"))
        links = replace_project_links(README, sections.projects)
        self.assertEqual(re.findall(rb"https://github\.com/m-mehdi-sec/([^\s)]+)\)", links)[:5],
                         [project["name"].encode() for project in selected])
        texts = text_nodes(root)
        self.assertIn(unified.TITLE, texts)
        self.assertIn("Synthetic preview", texts)
        self.assertIn("5 of 8 · 2026-12-24 12:00 UTC", texts)
        self.assertNotIn("4 with stable releases", texts)
        self.assertEqual([metric_value(root, number) for number in range(1, 5)], ["7", "6", "2", "3"])
        self.assertIn("Projects & tests: reviewed · CI: GitHub · Live: documented", texts)
        self.assertIn("LogVigil", text_nodes(find_group(root, "unified-ci-list")))
        self.assertIn("SecOpsForge", text_nodes(find_group(root, "unified-ci-list")))
        self.assertIn("Success", texts)
        self.assertEqual(texts.count("Success"), 2)
        self.assertNotIn("Failure", texts)
        self.assertNotIn("98765", source)
        self.assertNotIn("https://github.com/", source)

    def test_engineering_unavailable_and_legacy_preserve_project_rows(self):
        complete = root_of(unified.unified_dashboard_card(unified_fixture()))
        data = unified_fixture("engineering-unavailable")
        for legacy in (False, True):
            if legacy:
                del data["engineering"]
            sections = unified.resolve_dashboard_sections(data)
            self.assertEqual(sections.project_status, "complete")
            self.assertEqual(sections.engineering_status, "uncollected" if legacy else "unavailable")
            root = root_of(unified.unified_dashboard_card(data))
            self.assertEqual([ET.tostring(row) for row in project_rows(root)],
                             [ET.tostring(row) for row in project_rows(complete)])
            self.assertEqual([metric_value(root, index) for index in range(1, 5)], ["—"] * 4)
            self.assertIn("CI data unavailable", text_nodes(root))

    def test_project_unavailable_or_invalid_still_renders_engineering(self):
        for malformed in (False, True):
            data = unified_fixture()
            if malformed:
                data["projects"]["items"][0]["url"] = "https://evil.invalid/project"
            else:
                data["projects"] = {"schema_version": 1, "status": "unavailable"}
            sections = unified.resolve_dashboard_sections(data)
            self.assertIsNone(sections.projects)
            self.assertEqual(sections.project_status, "invalid" if malformed else "unavailable")
            self.assertEqual(sections.engineering_status, "complete")
            source = unified.unified_dashboard_card(data)
            root = root_of(source)
            self.assertEqual(project_rows(root), [])
            self.assertIn("Project data unavailable", text_nodes(root))
            self.assertEqual(metric_value(root, 1), "7")
            self.assertIn("Success", text_nodes(root))
            self.assertNotIn("https://evil.invalid", source)

    def test_malformed_optional_sections_remain_independent(self):
        for invalid in (None, [], {"schema_version": True, "status": "complete", "items": []},
                        {"schema_version": 1, "status": "complete", "items": [None]}):
            with self.subTest(invalid=invalid):
                data = unified_fixture()
                data["projects"] = invalid
                sections = unified.resolve_dashboard_sections(data)
                self.assertEqual(sections.project_status, "invalid")
                self.assertEqual(sections.engineering_status, "complete")
                data = unified_fixture()
                data["engineering"] = invalid
                sections = unified.resolve_dashboard_sections(data)
                self.assertEqual(sections.engineering_status, "invalid")
                self.assertEqual(sections.project_status, "complete")

    def test_partial_engineering_and_missing_ci_results(self):
        data = unified_fixture("partial")
        root = root_of(unified.unified_dashboard_card(data))
        self.assertEqual(len(project_rows(root)), 5)
        self.assertEqual(metric_value(root, 3), "2")
        self.assertIn("Collected 2026-12-24 12:00 UTC · Partial", text_nodes(root))
        self.assertIn("Run unavailable", text_nodes(root))
        self.assertIn("Rate limited", text_nodes(root))
        self.assertIn("Success", text_nodes(root))
        ci = data["engineering"]["items"][1]["ci"]
        ci["latest_completed_run"] = {"status": "none", "run": None, "failure_reason": None}
        root = root_of(unified.unified_dashboard_card(data))
        self.assertIn("No completed run", text_nodes(root))
        self.assertNotIn("Failure", text_nodes(root))

    def test_invalid_engineering_model_and_conflicting_inventory_are_isolated(self):
        for mutate in (
            lambda data: data["engineering"]["items"][0]["ci"]["workflow"].update(name="Dependency Graph"),
            lambda data: data["engineering"]["items"][0]["curated"].update(raw_token="synthetic-secret"),
            lambda data: data["engineering"]["items"].__setitem__(-1, repository("DifferentCodeProject", 30)),
        ):
            data = unified_fixture()
            mutate(data)
            self.assertEqual(unified.resolve_dashboard_sections(data).engineering_status, "invalid")
            source = unified.unified_dashboard_card(data)
            root = root_of(source)
            self.assertEqual(len(project_rows(root)), 5)
            self.assertEqual([metric_value(root, index) for index in range(1, 5)], ["—"] * 4)
            self.assertIn("Invalid engineering metadata", text_nodes(root))
            self.assertNotIn("Dependency Graph", source)
            self.assertNotIn("synthetic-secret", source)

    def test_empty_inventory_and_unavailable_inventory_remain_distinct(self):
        data = dashboard_snapshot([])
        root = root_of(unified.unified_dashboard_card(data))
        self.assertEqual([metric_value(root, number) for number in range(1, 5)], ["0"] * 4)
        self.assertIn("0 of 0 · 2026-12-24 12:00 UTC", text_nodes(root))
        self.assertIn("No qualifying public code projects", text_nodes(root))
        root = root_of(unified.unified_dashboard_card(None))
        self.assertEqual([metric_value(root, number) for number in range(1, 5)], ["—"] * 4)
        self.assertNotIn("0 of 0 · 2026-12-24 12:00 UTC", text_nodes(root))

    def test_long_text_is_wrapped_and_preserved_with_xml_escaping(self):
        data = unified_fixture("long-text")
        source = unified.unified_dashboard_card(data, synthetic_preview=True)
        root = root_of(source)
        first = displayed_projects(validated_projects(data))[0]
        row = project_rows(root)[0]
        name_lines = [node.text for node in row.findall(SVG + "text") if node.get("x") == "162" and node.get("font-size") == "9.5" and node.get("font-weight") == "400"]
        self.assertEqual("".join(name_lines), first["name"])
        self.assertGreater(len(name_lines), 1)
        self.assertNotIn(first["description"], source)
        self.assertIn(first["latest_stable_release"]["tag"], "".join(text_nodes(row)))
        self.assertNotIn("<input>", source)
        self.assert_layout(source)
        first_original = next(item for item in data["projects"]["items"] if item["name"] == first["name"])
        self.assertEqual(first_original["description"], first["description"])
        first_original["latest_stable_release"]["tag"] = "v1<&>"
        escaped = unified.unified_dashboard_card(data, synthetic_preview=True)
        self.assertIn("v1&lt;&amp;&gt;", escaped)
        self.assertIn("v1<&>", text_nodes(root_of(escaped)))

    def assert_text_bounds(self, node, left, right, top, bottom):
        tx, ty, size = (float(node.get(key)) for key in ("x", "y", "font-size"))
        estimate = text_width(node)
        anchor = node.get("text-anchor")
        start = tx - estimate if anchor == "end" else tx - estimate / 2 if anchor == "middle" else tx
        end = tx if anchor == "end" else tx + estimate / 2 if anchor == "middle" else tx + estimate
        self.assertGreaterEqual(start, left, node.text)
        self.assertLessEqual(end, right, node.text)
        self.assertGreaterEqual(ty - size, top, node.text)
        self.assertLessEqual(ty + 3, bottom, node.text)

    def assert_layout(self, source):
        root = root_of(source)
        self.assertEqual(int(root.get("width")), 680)
        height = int(root.get("height"))
        for index in range(4):
            group = find_group(root, f"unified-metric-{index + 1}")
            center = 106 + index * 156
            geometry = group.find(SVG + "g")
            self.assertEqual(geometry.get("aria-hidden"), "true")
            for circle in geometry.findall(SVG + "circle"):
                self.assertLessEqual(int(circle.get("r")), 59)
                self.assertEqual(int(circle.get("cx")), center)
            for node in group.findall(SVG + "text"):
                self.assert_text_bounds(node, center - 74, center + 74, 80, 234)
        bottom = 249
        for identifier in ("unified-project-list", "unified-ci-list"):
            panel = find_group(root, identifier)
            rect = panel.find(SVG + "rect")
            x, y, width, panel_height = (int(rect.get(key)) for key in ("x", "y", "width", "height"))
            self.assertEqual((x, width), (28, 624))
            self.assertGreater(y, bottom)
            bottom = y + panel_height
            self.assertLess(bottom, height)
            for node in panel.iter(SVG + "text"):
                self.assert_text_bounds(node, x + 12, x + width - 12, y + 3, bottom - 4)
            if identifier == "unified-project-list":
                separators = [int(path.get("d").split(" ")[1].split("H")[0])
                              for path in panel.findall(SVG + "path")]
                bounds = [y, *separators, bottom]
                rows = project_rows(root)
                for index, row in enumerate(rows):
                    top, end = bounds[index:index + 2]
                    logo = row.find(SVG + "g")
                    if logo is not None:
                        logo_top = int(logo.get("transform").split()[1][:-1])
                        self.assertGreaterEqual(logo_top, top + 5)
                        self.assertLessEqual(logo_top + dashboard_logos.LOGO_HEIGHT, end - 5)
                    for node in row.findall(SVG + "text"):
                        tx = int(node.get("x"))
                        left, right = {96: (44, 148), 162: (162, 486), 566: (496, 636)}[tx]
                        self.assert_text_bounds(node, left, right, top + 3, end - 3)
            else:
                for index, cell in enumerate(panel.findall(SVG + "g")):
                    left = x + index % 2 * 312
                    for node in cell.findall(SVG + "text"):
                        self.assert_text_bounds(node, left + 12, left + 300, y + 3, bottom - 4)
                    lines = cell.findall(SVG + "text")
                    for first, second in zip(lines, lines[1:]):
                        if first.get("y") == second.get("y"):
                            self.assertLess(float(first.get("x")) + text_width(first),
                                            float(second.get("x")) - text_width(second))
        for left in root.findall(SVG + "text"):
            if left.get("x") != "28":
                continue
            right = next((node for node in root.findall(SVG + "text")
                          if node.get("y") == left.get("y") and node.get("text-anchor") == "end"), None)
            if right is not None:
                self.assertLessEqual(28 + text_width(left) + 10, 652 - text_width(right))

    def test_layout_compactness_native_style_determinism_and_iconography(self):
        data = unified_fixture()
        source = unified.unified_dashboard_card(data, synthetic_preview=True)
        self.assertEqual(source, unified.unified_dashboard_card(deepcopy(data), synthetic_preview=True))
        root = root_of(source)
        separate_height = sum(int(root_of(card(data)).get("height")) for card in
                              (renderer.project_dashboard_card, engineering.engineering_dashboard_card))
        self.assertLess(int(root.get("height")), separate_height)
        self.assertEqual(len(find_group(root, "unified-overview").findall(SVG + "rect")), 0)
        self.assertTrue(650 <= int(root.get("height")) <= 750)
        self.assertEqual(len(find_group(root, "unified-project-list").findall(SVG + "rect")), 1)
        self.assertEqual(len(find_group(root, "unified-ci-list").findall(SVG + "rect")), 1)
        icons = [find_group(root, f"unified-metric-{index}").find(SVG + "g") for index in range(1, 5)]
        self.assertEqual([len(icon.findall(SVG + "path")) for icon in icons], [16] * 4)
        self.assertEqual(len({tuple(circle.get("r") for circle in icon.findall(SVG + "circle")) for icon in icons}), 1)
        existing = root_of(renderer.project_dashboard_card(data))
        for gradient in ("background", "edge", "halo"):
            self.assertEqual([node.attrib for node in root.find(f".//*[@id='unified-{gradient}']")],
                             [node.attrib for node in existing.find(f".//*[@id='dashboard-{gradient}']")])
        for case in PREVIEW_CASES:
            with self.subTest(case=case):
                self.assert_layout(unified.unified_dashboard_card(unified_fixture(case), synthetic_preview=True))

    def test_radial_geometry_is_independent_of_values_and_uncertainty(self):
        complete = root_of(unified.unified_dashboard_card(unified_fixture()))
        for data in (unified_fixture("partial"), unified_fixture("engineering-unavailable"), dashboard_snapshot([])):
            root = root_of(unified.unified_dashboard_card(data))
            for index in range(1, 5):
                original = find_group(complete, f"unified-metric-{index}").find(SVG + "g")
                current = find_group(root, f"unified-metric-{index}").find(SVG + "g")
                self.assertEqual(ET.tostring(original), ET.tostring(current))
                self.assertFalse(list(current.iter(SVG + "animate")))
            self.assertNotIn("%", " ".join(text for text in text_nodes(root) if text))
        data = dashboard_snapshot([repository("Unreviewed", 90)])
        root = root_of(unified.unified_dashboard_card(data))
        self.assertEqual([metric_value(root, index) for index in range(1, 5)], ["—"] * 4)
        self.assertEqual(text_nodes(root).count("All metrics: 1 unverified"), 1)

    def test_compact_ci_conclusions_and_workflow_states_remain_independent(self):
        for conclusion in sorted(CI_CONCLUSIONS):
            data = unified_fixture("mixed-ci")
            ci = data["engineering"]["items"][1]["ci"]
            ci["latest_completed_run"]["run"]["conclusion"] = conclusion
            source = unified.unified_dashboard_card(data)
            cell = find_group(root_of(source), "unified-ci-2")
            self.assertIn(engineering.CONCLUSIONS[conclusion][0], text_nodes(cell))
            self.assertIn(engineering.WORKFLOW_LABELS["disabled_manually"], text_nodes(cell))
            self.assertIn("2026-12-20", text_nodes(cell))
            paths = [node.get("d") for node in cell.findall(SVG + "path")]
            self.assertEqual(len(paths), 2 if conclusion in {"failure", "startup_failure"} else 1)
            if conclusion == "success":
                self.assertEqual(paths[0].count("L"), 2)
            self.assert_layout(source)
        for state in sorted(WORKFLOW_STATES):
            data = unified_fixture()
            ci = data["engineering"]["items"][0]["ci"]
            ci["workflow"]["state"] = state
            ci["latest_completed_run"]["run"]["run_started_at"] = None
            source = unified.unified_dashboard_card(data)
            cell = find_group(root_of(source), "unified-ci-1")
            self.assertIn("Success", text_nodes(cell))
            self.assertIn("Execution date unknown", text_nodes(cell))
            self.assertIn(engineering.WORKFLOW_LABELS[state], text_nodes(cell))
            self.assertNotIn("2026-11-12", text_nodes(cell))
            self.assert_layout(source)

    def test_ci_unobserved_workflows_and_run_conclusions_are_explicit(self):
        for state, expected in (("absent", "Workflow absent"), ("unverified", "Workflow unverified"),
                                ("unavailable", "Workflow unknown")):
            data = unified_fixture()
            reason = "not_found" if state == "unavailable" else None
            data["engineering"]["items"][0]["ci"] = {"status": state, "workflow": None,
                "latest_completed_run": None, "failure_reason": reason}
            if reason:
                data["engineering"]["status"] = "partial"
            source = unified.unified_dashboard_card(data)
            cell = find_group(root_of(source), "unified-ci-1")
            self.assertIn(expected, text_nodes(cell))
            self.assertNotIn("Success", text_nodes(cell))
            self.assert_layout(source)
        data = unified_fixture()
        data["engineering"]["items"][0]["ci"]["latest_completed_run"] = {
            "status": "unverified", "run": None, "failure_reason": None}
        root = root_of(unified.unified_dashboard_card(data))
        cell = find_group(root, "unified-ci-1")
        self.assertIn("Run unverified", text_nodes(cell))
        self.assertIn("Workflow active", text_nodes(cell))
        self.assertNotIn("Success", text_nodes(cell))

    def test_logo_fallback_for_unknown_language_or_missing_reviewed_asset(self):
        self.assertIsNone(dashboard_logos.technology_logo({"name": "UnreviewedShell", "primary_language": "Shell"}))
        self.assertEqual(dashboard_logos.technology_logo({"name": "FjordvikSecurityAudit", "primary_language": "Shell"},
                                                        repository_id=1488781705), "bash")
        self.assertIsNone(dashboard_logos.technology_logo({"name": "FjordvikSecurityAudit", "primary_language": "Shell"}, repository_id=99))
        self.assertEqual(dashboard_logos.technology_logo({"name": "FjordvikSecurityAudit", "primary_language": "Python"}), "python")
        data = unified_fixture()
        original = deepcopy(data)
        with TemporaryDirectory() as directory:
            assets = Path(directory)
            # A syntactically valid but unreviewed replacement must fail the pin.
            (assets / "python.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"/>', encoding="utf-8")
            with patch.object(dashboard_logos, "ASSETS", assets):
                with self.assertRaises(ValueError):
                    dashboard_logos.load_approved_logo("python")
                source = unified.unified_dashboard_card(data)
                unified.validate_unified_svg(source)
            self.assertEqual(data, original)
        root = root_of(source)
        self.assertEqual(text_nodes(project_rows(root)[0])[0], "Python")
        self.assertEqual(text_nodes(project_rows(root)[3])[0], "Shell")
        self.assertFalse(any(node.get("id", "").startswith("unified-logo-") for node in root.iter()))
        self.assert_layout(source)


class UnifiedSVGSecurityTests(unittest.TestCase):
    def setUp(self):
        self.source = unified.unified_dashboard_card(unified_fixture())

    def test_unique_ids_internal_refs_static_fallback_and_synchronized_animation(self):
        root = root_of(self.source)
        ids = [node.get("id") for node in root.iter() if node.get("id")]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(set(re.findall(r"url\(#([A-Za-z0-9_-]+)\)", self.source)) <= set(ids))
        motion = find_group(root, "profile-circuit-motion")
        self.assertIn("prefers-reduced-motion: reduce", self.source)
        self.assertGreater(len(motion), 7)
        for route in motion:
            moving, pulse = route[0].find(SVG + "animateMotion"), route[1].find(SVG + "animate")
            self.assertEqual(moving.get("dur"), pulse.get("dur"))
            self.assertEqual(moving.get("begin"), pulse.get("begin"))
            self.assertEqual(route[1].get("transform"), f"translate({moving.get('path').rsplit('L', 1)[-1]})")
        before = text_nodes(root)
        sections = [find_group(root, identifier) for identifier in
                    ("unified-overview", "unified-project-list", "unified-ci-list")]
        static_geometry = [ET.tostring(section) for section in sections]
        root.remove(motion)
        self.assertEqual(before, text_nodes(root))
        self.assertEqual(static_geometry, [ET.tostring(section) for section in sections])

    def test_shared_strict_validator_rejects_unsafe_markup_and_animation(self):
        for markup in ('<script/>', '<image href="https://example.invalid/a"/>', '<foreignObject/>',
                       '<rect onload="alert(1)"/>', '<set attributeName="href" to="https://example.invalid"/>',
                       '<rect fill="url(#missing)"/>', '<g id="unified-project-list"/>', '<text><rect/></text>'):
            with self.subTest(markup=markup), self.assertRaises(ValueError):
                unified.validate_unified_svg(self.source.replace("</svg>", markup + "</svg>"))
        for changed in (self.source.replace('attributeName="opacity"', 'attributeName="href"', 1),
                        re.sub(r'dur="[^"]+"', 'dur="0.01s"', self.source, count=1),
                        re.sub(r'begin="[^"]+"', 'begin="click"', self.source, count=1),
                        self.source.replace('url(#unified-ring-halo)', 'url(https://example.invalid/paint)')):
            with self.assertRaises(ValueError):
                unified.validate_unified_svg(changed)
        with self.assertRaises(ValueError):
            engineering.validate_engineering_svg(self.source)

    def test_reviewed_logo_paths_are_preserved_and_unsafe_mutations_rejected(self):
        root = root_of(self.source)
        logos = {node.get("id").rsplit("-", 1)[-1]: node for node in root.iter(SVG + "g")
                 if node.get("id", "").startswith("unified-logo-")}
        self.assertEqual(set(logos), {"python", "powershell", "bash"})
        for technology, logo in logos.items():
            original = dashboard_logos.load_approved_logo(technology)
            self.assertEqual([node.get("d") for node in logo.iter(SVG + "path")],
                             [node.get("d") for node in original.iter(SVG + "path")])
            if technology == "powershell":
                embedded = logo.find(SVG + "svg")
                for tag in ("rect", "filter", "mask", "linearGradient"):
                    self.assertEqual(len(list(embedded.iter(SVG + tag))), len(list(original.iter(SVG + tag))))
                self.assertEqual([node.get("transform") for node in embedded.iter(SVG + "rect")],
                                 [node.get("transform") for node in original.iter(SVG + "rect")])
        for mutation in (lambda logo: logo.set("transform", "translate(44 80)"),
                         lambda logo: next(logo.iter(SVG + "path")).set("d", "M0 0L1 1"),
                         lambda logo: next(logo.iter(SVG + "path")).set("onload", "alert(1)"),
                         lambda logo: next(logo.iter(SVG + "path")).set("fill", "url(https://evil.invalid/logo)"),
                         lambda logo: ET.SubElement(logo, SVG + "animate", {"attributeName": "opacity"})):
            mutated = root_of(self.source)
            logo = find_group(mutated, "unified-logo-1-python")
            mutation(logo)
            with self.assertRaises(ValueError):
                unified.validate_unified_svg(ET.tostring(mutated, encoding="unicode"))

    def test_preview_path_confined_to_ignored_directory(self):
        self.assertEqual(unified.unified_preview_path(renderer.ROOT / "preview-engineering"),
                         renderer.ROOT / "preview-engineering" / unified.UNIFIED_CARD)
        with self.assertRaises(ValueError):
            unified.unified_preview_path(renderer.ROOT / "assets")


if __name__ == "__main__":
    unittest.main()
