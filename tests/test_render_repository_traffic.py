"""Verify traffic SVG rendering with synthetic snapshot data."""

from datetime import date, timedelta
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
import xml.etree.ElementTree as ET

from scripts import render_profile_stats as renderer


def snapshot(*, covered=15, views=24, clones=6, start=date(2026, 11, 28), observed_on=date(2026, 12, 11)):
    dates = [(start + timedelta(days=index)).isoformat() for index in range(14)]
    reports = [
        {"repository": f"repo-{index}", "issues": {},
         "views": {"count": views if index == 0 else 0, "uniques": views // 2 if index == 0 else 0,
                   "daily": {day: views if index == 0 and day == dates[0] else 0 for day in dates}},
         "clones": {"count": clones if index == 0 else 0, "uniques": clones // 2 if index == 0 else 0,
                    "daily": {day: clones if index == 0 and day == dates[-1] else 0 for day in dates}}}
        for index in range(covered)
    ] + [{"repository": f"repo-{index}", "issues": {"clones": {"reason": "access_denied"}}}
         for index in range(covered, 16)]
    return {
        "schema_version": 1,
        "github_login": "m-mehdi-sec",
        "collected_at": f"{observed_on}T12:00:00Z",
        "contributions": {
            "from": f"{observed_on - timedelta(days=364)}T00:00:00Z",
            "to": f"{observed_on}T12:00:00Z",
            "total": 0,
        },
        "public_repository_count": 16,
        "public_code_project_count": 0,
        "language_total_bytes": 0,
        "language_bytes": {},
        "repository_traffic": {
            "status": "complete" if covered == 16 else "partial",
            "public_repository_count": 16,
            "covered_repository_count": covered,
            "schema_version": 2,
            "observed_at": f"{observed_on}T12:05:00Z",
            "repositories": reports,
        },
    }


class TrafficRenderingTests(unittest.TestCase):
    def render(self, data):
        source = renderer.repository_traffic_card(data)
        renderer.validate_svg(source, size=renderer.TRAFFIC_SIZE)
        svg = ET.fromstring(source)
        return svg, [node.text for node in svg.iter(renderer.SVG + "text")]

    def test_partial_snapshot_draws_both_series_and_labels_coverage(self):
        svg, text = self.render(snapshot())
        self.assertEqual(svg.get("viewBox"), "0 0 1000 400")
        for label in ("24", "12", "6", "3", "30", "Nov 28", "Dec 11",
                      "Provisional at collection", "15 of 16 public repos covered", "Collected Dec 11, 2026 UTC"):
            self.assertIn(label, text)
        self.assertIn("Reported Nov 28\u2013Dec 11, 2026 UTC \u00b7 Totals share reported dates", text)
        self.assertIn("summed per repository", svg.findtext(renderer.SVG + "desc"))
        tiles = [node for node in svg.iter(renderer.SVG + "rect") if node.get("y") == "85"]
        self.assertEqual([(node.get("x"), node.get("width"), node.get("height"), node.get("fill")) for node in tiles],
                         [(x, "224", "60", "#0C1928") for x in ("28", "268", "508", "748")])
        chart = next(node for node in svg.iter(renderer.SVG + "rect") if node.get("y") == "158")
        self.assertEqual((chart.get("width"), chart.get("height"), chart.get("stroke")), ("944", "194", "#2D4B5D"))

        groups = {node.get("class"): node for node in svg.iter(renderer.SVG + "g") if node.get("class")}
        still = list(groups["still"])
        animated = list(groups["motion"])
        self.assertEqual([node.attrib for node in still], [node.attrib for node in animated])
        self.assertEqual([node.get("stroke") for node in still], ["#8CE9F9", "#8CDEB1"])
        self.assertEqual(still[1].get("stroke-dasharray"), "6 5")
        self.assertTrue(all(len(node.get("points").split()) == 14 for node in still))
        self.assertIn("prefers-reduced-motion: reduce", svg.findtext(renderer.SVG + "style"))
        self.assertTrue(any(node.get("attributeName") == "width" for node in svg.iter(renderer.SVG + "animate")))

    def test_verified_zero_keeps_a_fourteen_day_flat_chart(self):
        svg, text = self.render(snapshot(covered=16, views=0, clones=0))
        self.assertIn("Provisional at collection", text)
        self.assertEqual(text.count("0"), 5)  # Four tiles and the chart baseline.
        for line in svg.iter(renderer.SVG + "polyline"):
            self.assertEqual({point.split(",")[1] for point in line.get("points").split()}, {"321.00"})

    def test_collection_date_advances_when_reported_dates_and_counts_stay_the_same(self):
        before_svg, before = self.render(snapshot(covered=16, observed_on=date(2026, 12, 12)))
        after_svg, after = self.render(snapshot(covered=16, observed_on=date(2026, 12, 13)))

        self.assertIn("Collected Dec 12, 2026 UTC", before)
        self.assertIn("Collected Dec 13, 2026 UTC", after)
        self.assertIn("Recent at collection", before)
        self.assertIn("Delayed at collection", after)
        for svg, text in ((before_svg, before), (after_svg, after)):
            self.assertIn("Reported Nov 28–Dec 11, 2026 UTC · Totals share reported dates", text)
            tiles = [node.text for node in svg.iter(renderer.SVG + "text") if node.get("y") == "133"]
            self.assertEqual(tiles, ["24", "12", "6", "3"])

    def test_reporting_period_advances_with_reported_dates_even_when_counts_stay_the_same(self):
        before_svg, before = self.render(snapshot(covered=16, observed_on=date(2026, 12, 12)))
        after_svg, after = self.render(snapshot(
            covered=16, start=date(2026, 11, 29), observed_on=date(2026, 12, 13),
        ))

        self.assertIn("Reported Nov 28–Dec 11, 2026 UTC · Totals share reported dates", before)
        self.assertIn("Reported Nov 29–Dec 12, 2026 UTC · Totals share reported dates", after)
        for svg, text in ((before_svg, before), (after_svg, after)):
            self.assertIn("Recent at collection", text)
            tiles = [node.text for node in svg.iter(renderer.SVG + "text") if node.get("y") == "133"]
            self.assertEqual(tiles, ["24", "12", "6", "3"])

    def test_missing_unavailable_or_inconsistent_data_never_displays_zero(self):
        incomplete = snapshot()
        incomplete["repository_traffic"]["repositories"][0]["views"]["count"] += 1
        unavailable = snapshot() | {"repository_traffic": {
            "status": "unavailable", "covered_repository_count": 0, "public_repository_count": 16,
        }}
        legacy = snapshot() | {"repository_traffic": {
            "status": "complete", "covered_repository_count": 16, "public_repository_count": 16,
            "daily": [{"date": "2026-12-11", "views": 2, "clones": 0}],
        }}
        for key, data in enumerate((None, {}, incomplete, unavailable, legacy)):
            with self.subTest(case=key):
                svg, text = self.render(data)
                self.assertIn("Traffic data unavailable", text)
                self.assertEqual(text.count("—"), 4)
                self.assertEqual(list(svg.iter(renderer.SVG + "polyline")), [])
        self.assertIn("0 of 16 public repos covered", self.render(unavailable)[1])

    def test_cli_writes_traffic_svg_from_snapshot(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            input_path = root / "snapshot.json"
            data = snapshot()
            input_path.write_text(json.dumps(data), encoding="utf-8")
            output = root / "cards"
            run = subprocess.run(
                [sys.executable, str(renderer.ROOT / "scripts" / "render_profile_stats.py"),
                 "--input", str(input_path), "--output-dir", str(output)],
                capture_output=True, text=True,
            )
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(
                (output / renderer.TRAFFIC_CARD).read_bytes(),
                renderer.repository_traffic_card(data).encode("utf-8"),
            )

    def test_cli_replaces_previous_traffic_and_refreshes_both_base_cards(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            input_path = root / "snapshot.json"
            previous = root / renderer.TRAFFIC_CARD
            retained = renderer.repository_traffic_card(snapshot()).replace("\n", "\r\n").encode()
            previous.write_bytes(retained)
            output = root
            command = [
                sys.executable, str(renderer.ROOT / "scripts" / "render_profile_stats.py"),
                "--input", str(input_path), "--output-dir", str(output),
            ]
            for traffic in (None, {"status": "unavailable"}, snapshot()["repository_traffic"] | {"repositories": []}):
                with self.subTest(traffic=traffic):
                    data = snapshot() | {"repository_traffic": traffic}
                    input_path.write_text(json.dumps(data), encoding="utf-8")
                    run = subprocess.run(command, capture_output=True, text=True)
                    self.assertEqual(run.returncode, 0, run.stderr)
                    output_svg = (output / renderer.TRAFFIC_CARD).read_bytes()
                    self.assertNotEqual(output_svg, retained)
                    self.assertIn(b"Traffic data unavailable", output_svg)
                    self.assertIn(b"Collected Dec 11, 2026 UTC", output_svg)
                    for name, card in zip(renderer.CARD_NAMES, (renderer.github_card, renderer.languages_card)):
                        self.assertEqual((output / name).read_bytes(), card(data).encode())

            data = snapshot(covered=16)
            input_path.write_text(json.dumps(data), encoding="utf-8")
            run = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual((output / renderer.TRAFFIC_CARD).read_bytes(),
                             renderer.repository_traffic_card(data).encode())

    def test_gaps_split_polylines_and_a_single_explicit_zero_is_visible(self):
        data = snapshot()
        for report in data["repository_traffic"]["repositories"][:15]:
            for day in ("2026-11-30", "2026-12-03"):
                del report["views"]["daily"][day]
            report["clones"]["daily"] = {"2026-12-09": 0}
            report["clones"]["count"] = report["clones"]["uniques"] = 0
        svg, text = self.render(data)
        traces = next(node for node in svg.iter(renderer.SVG + "g") if node.get("class") == "still")
        views = [node for node in traces if node.get("stroke") == "#8CE9F9"]
        self.assertEqual([len(node.get("points").split()) for node in views], [2, 2, 8])
        marker = next(node for node in traces if node.tag == renderer.SVG + "circle")
        self.assertEqual((marker.get("fill"), marker.get("cy")), ("#8CDEB1", "321.00"))
        self.assertIn("Reported Nov 28\u2013Dec 11, 2026 UTC \u00b7 Totals sum varying windows", text)

    def test_valid_window_totals_with_no_shared_dates_have_no_chart_trace(self):
        data = snapshot(covered=2, views=0, clones=0)
        reports = data["repository_traffic"]["repositories"]
        for report, day in zip(reports, ("2026-12-09", "2026-12-10")):
            for metric in ("views", "clones"):
                report[metric]["daily"] = {day: 0}
        svg, text = self.render(data)
        self.assertIn("No dates shared by all covered repositories for either metric.", text)
        self.assertEqual(list(svg.iter(renderer.SVG + "polyline")), [])
        self.assertEqual(text.count("0"), 5)

    def test_stale_current_format_and_wrong_coverage_fall_back_to_unavailable(self):
        for updates in ({"observed_at": "2026-12-15T00:00:00Z"}, {"covered_repository_count": 14}):
            data = snapshot()
            data["repository_traffic"].update(updates)
            _, text = self.render(data)
            self.assertIn("Traffic data unavailable", text)
            self.assertIn("Repository coverage unavailable", text)
