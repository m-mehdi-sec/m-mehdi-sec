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


def snapshot(*, covered=15, views=24, clones=6):
    start = date(2026, 11, 28)
    daily = [
        {"date": (start + timedelta(days=index)).isoformat(),
         "views": views if index == 0 else 0, "clones": clones if index == 13 else 0}
        for index in range(14)
    ]
    return {
        "schema_version": 1,
        "github_login": "m-mehdi-sec",
        "collected_at": "2026-12-11T12:00:00Z",
        "contributions": {
            "from": "2025-12-12T00:00:00Z", "to": "2026-12-11T12:00:00Z", "total": 0,
        },
        "public_repository_count": 16,
        "public_code_project_count": 0,
        "language_total_bytes": 0,
        "language_bytes": {},
        "repository_traffic": {
            "status": "complete" if covered == 16 else "partial",
            "public_repository_count": 16,
            "covered_repository_count": covered,
            "window_start": "2026-11-28T00:00:00Z",
            "window_end_exclusive": "2026-12-12T00:00:00Z",
            "totals": {
                "views": views, "summed_repository_unique_visitors": views // 2,
                "clones": clones, "summed_repository_unique_cloners": clones // 2,
            },
            "daily": daily,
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
                      "Partial data", "15 of 16 public repos covered", "Scheduled every 6 hours"):
            self.assertIn(label, text)
        self.assertTrue(any("summed per repository" in label for label in text))
        groups = {node.get("class"): node for node in svg.iter(renderer.SVG + "g") if node.get("class")}
        still = list(groups["still"])
        animated = list(groups["motion"])
        self.assertEqual([node.attrib for node in still], [node.attrib for node in animated])
        self.assertEqual([node.get("stroke") for node in still], ["#8CE9F9", "#8CDEB1"])
        self.assertTrue(all(len(node.get("points").split()) == 14 for node in still))
        self.assertIn("prefers-reduced-motion: reduce", svg.findtext(renderer.SVG + "style"))
        self.assertTrue(any(node.get("attributeName") == "width" for node in svg.iter(renderer.SVG + "animate")))

    def test_verified_zero_keeps_a_fourteen_day_flat_chart(self):
        svg, text = self.render(snapshot(covered=16, views=0, clones=0))
        self.assertIn("Complete", text)
        self.assertEqual(text.count("0"), 5)  # Four tiles and the chart baseline.
        for line in svg.iter(renderer.SVG + "polyline"):
            self.assertEqual({point.split(",")[1] for point in line.get("points").split()}, {"321.00"})

    def test_missing_unavailable_or_inconsistent_data_never_displays_zero(self):
        incomplete = snapshot()
        incomplete["repository_traffic"]["daily"].pop()
        unavailable = snapshot() | {"repository_traffic": {
            "status": "unavailable", "covered_repository_count": 0, "public_repository_count": 16,
        }}
        for data in (None, {}, incomplete, unavailable):
            with self.subTest(data=data):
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

    def test_cli_retains_previous_traffic_and_refreshes_both_base_cards(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            input_path = root / "snapshot.json"
            previous = root / renderer.TRAFFIC_CARD
            retained = renderer.repository_traffic_card(snapshot()).replace("\n", "\r\n").encode()
            previous.write_bytes(retained)
            output = root / "artifact"
            command = [
                sys.executable, str(renderer.ROOT / "scripts" / "render_profile_stats.py"),
                "--input", str(input_path), "--output-dir", str(output),
                "--previous-traffic-card", str(previous),
            ]
            for traffic in (None, {"status": "unavailable"}, snapshot()["repository_traffic"] | {"daily": []}):
                with self.subTest(traffic=traffic):
                    data = snapshot() | {"repository_traffic": traffic}
                    input_path.write_text(json.dumps(data), encoding="utf-8")
                    run = subprocess.run(command, capture_output=True, text=True)
                    self.assertEqual(run.returncode, 0, run.stderr)
                    self.assertIn("Retaining the previous Repository Traffic SVG", run.stderr)
                    self.assertEqual((output / renderer.TRAFFIC_CARD).read_bytes(), retained)
                    for name, card in zip(renderer.CARD_NAMES, (renderer.github_card, renderer.languages_card)):
                        self.assertEqual((output / name).read_bytes(), card(data).encode())

            data = snapshot(covered=16)
            input_path.write_text(json.dumps(data), encoding="utf-8")
            run = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual((output / renderer.TRAFFIC_CARD).read_bytes(),
                             renderer.repository_traffic_card(data).encode())

    def test_unavailable_traffic_does_not_reuse_invalid_svg(self):
        with TemporaryDirectory() as temp:
            previous = Path(temp) / renderer.TRAFFIC_CARD
            previous.write_text("<invalid")
            rendered = renderer.repository_traffic_card(None, previous=previous)
            renderer.validate_svg(rendered, size=renderer.TRAFFIC_SIZE)
            self.assertIn("Traffic data unavailable", rendered)
