"""Rendering checks. All counts in SYNTHETIC_TEST_SNAPSHOT are test data."""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from scripts import render_profile_stats as renderer


SYNTHETIC_TEST_SNAPSHOT = {
    "schema_version": 1,
    "github_login": "m-mehdi-sec",
    "collected_at": "2026-01-01T04:23:00Z",
    "contributions": {
        "from": "2025-01-02T00:00:00Z",
        "to": "2026-01-01T04:23:00Z",
        "total": 1234,
    },
    "public_repository_count": 13,
    "public_code_project_count": 5,
    "language_bytes": {"Python": 120, "PowerShell": 60, "Shell": 20},
    "language_total_bytes": 200,
}


class RenderingTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="synthetic-profile-card-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.input = self.root / "synthetic-test-snapshot.json"
        self.input.write_text(json.dumps(SYNTHETIC_TEST_SNAPSHOT), encoding="utf-8")
        self.output = self.root / "test-cards"

    def run_renderer(self, *args):
        return subprocess.run(
            [
                sys.executable,
                str(renderer.ROOT / "scripts" / "render_profile_stats.py"),
                "--output-dir",
                str(self.output),
                *args,
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    def cards(self):
        return {name: (self.output / name).read_bytes() for name in renderer.CARD_NAMES}

    def test_synthetic_snapshot_renders_verified_counts_and_segments(self):
        run = self.run_renderer("--input", str(self.input))
        self.assertEqual(run.returncode, 0, run.stderr)
        github, languages = [ET.fromstring(data) for data in self.cards().values()]
        svg = renderer.SVG
        self.assertEqual(github.get("viewBox"), languages.get("viewBox"))
        self.assertIn("1,234", [node.text for node in github.iter(svg + "text")])
        self.assertIn("13", [node.text for node in github.iter(svg + "text")])
        self.assertIn("5", [node.text for node in github.iter(svg + "text")])
        self.assertIsNotNone(github.find(f".//{svg}animateTransform"))
        self.assertTrue(
            any(
                node.get("d") == renderer.GITHUB_ICON
                for node in github.iter(svg + "path")
            )
        )
        self.assertEqual(
            [node.text for node in languages.iter(svg + "text") if node.text.endswith("%")],
            ["60.0%", "30.0%", "10.0%"],
        )
        # Circuit signals also animate opacity. Preserve the original check of
        # exactly three data-bar width animations.
        self.assertEqual(len(languages.findall(f".//{svg}animate[@attributeName='width']")), 3)
        segments = languages.find(f"{svg}g[@clip-path='url(#languages-distribution)']")
        self.assertAlmostEqual(sum(float(node.get("width")) for node in segments), renderer.BAR_WIDTH)
        for data in self.cards().values():
            self.assertIn(b"prefers-reduced-motion", data)

    def test_generated_circuit_signals_match_visible_nodes_and_share_timing(self):
        svg = renderer.SVG
        cards = (
            (renderer.github_card(SYNTHETIC_TEST_SNAPSHOT), (500, 300), 8),
            (renderer.languages_card(SYNTHETIC_TEST_SNAPSHOT), (500, 300), 8),
            (renderer.repository_traffic_card(SYNTHETIC_TEST_SNAPSHOT), renderer.TRAFFIC_SIZE, 12),
        )
        for source, size, count in cards:
            with self.subTest(size=size, title=ET.fromstring(source).findtext(svg + "title")):
                renderer.validate_svg(source, size=size)
                root = ET.fromstring(source)
                texture = root.find(f"{svg}g[@clip-path='url(#profile-texture-clip)']")
                traces = {node.get("d") for node in texture.iter(svg + "path")}
                endpoints = {(node.get("cx"), node.get("cy")) for node in texture.iter(svg + "circle")}
                signals = root.find(f"{svg}g[@id='profile-circuit-motion']")
                self.assertEqual(signals.get("class"), "motion")
                self.assertEqual(signals.get("mask"), "url(#profile-statistics-clearance)")
                self.assertEqual(len(signals), count)
                phases = set()
                for route in signals:
                    particle, endpoint = route
                    motion = particle.find(svg + "animateMotion")
                    particle_opacity = particle.find(svg + "animate")
                    endpoint_opacity = endpoint.find(svg + "animate")
                    self.assertIn(motion.get("path"), traces)
                    point = tuple(motion.get("path").rsplit("L", 1)[1].split())
                    self.assertIn(point, endpoints)
                    self.assertEqual(endpoint.get("transform"), f"translate({' '.join(point)})")
                    self.assertEqual(motion.get("keyPoints"), "0;1;1")
                    self.assertEqual(motion.get("calcMode"), "linear")
                    for animation in (particle_opacity, endpoint_opacity):
                        for attribute in ("dur", "begin", "repeatCount"):
                            self.assertEqual(animation.get(attribute), motion.get(attribute))
                        values = animation.get("values").split(";")
                        self.assertEqual((values[0], values[-1]), ("0", "0"))
                    motion_times, particle_times, endpoint_times = (
                        list(map(float, animation.get("keyTimes").split(";")))
                        for animation in (motion, particle_opacity, endpoint_opacity)
                    )
                    self.assertEqual(motion_times[1], particle_times[2])
                    self.assertEqual(motion_times[1], endpoint_times[1])
                    self.assertEqual(particle_times[3], endpoint_times[2])
                    cycle = float(motion.get("dur").removesuffix("s"))
                    for actual, expected in zip(
                        (cycle * (b - a) for a, b in zip(endpoint_times[1:], endpoint_times[2:])),
                        (.15, .45, .80, .20),
                    ):
                        self.assertAlmostEqual(actual, expected, places=6)
                    phases.add(motion.get("begin"))
                self.assertGreater(len(phases), 1)
                self.assertIn(".motion { display: none; }", root.findtext(svg + "style"))

    def test_circuit_layout_persists_when_snapshot_data_changes(self):
        self.assertEqual(self.run_renderer("--input", str(self.input)).returncode, 0)
        svg = renderer.SVG
        names = (*renderer.CARD_NAMES, renderer.TRAFFIC_CARD)

        def animations():
            return {
                name: ET.tostring(ET.parse(self.output / name).getroot().find(
                    f"{svg}g[@id='profile-circuit-motion']")) for name in names
            }

        previous = animations()
        updated = SYNTHETIC_TEST_SNAPSHOT | {
            "contributions": SYNTHETIC_TEST_SNAPSHOT["contributions"] | {"total": 2345},
            "language_bytes": {"Python": 100, "PowerShell": 70, "Shell": 30},
        }
        self.input.write_text(json.dumps(updated), encoding="utf-8")
        self.assertEqual(self.run_renderer("--input", str(self.input)).returncode, 0)
        self.assertEqual(animations(), previous)
        self.assertIn(b"2,345", self.cards()["github-stats.svg"])
        self.assertIn(b"50.0%", self.cards()["languages.svg"])

    def test_grouping_preserves_the_total_width_and_escapes_language_names(self):
        byte_counts = {"C & C++": 500, "Python": 200, "Shell": 100, "Go": 80, "C": 70, "Lua": 50}
        body, description = renderer.distribution(byte_counts)
        self.assertIn("C &amp; C++", body)
        self.assertIn("Other: 12.0%", description)
        self.assertEqual(body.count('<animate attributeName="width"'), renderer.MAX_LANGUAGE_ROWS)
        self.assertEqual(renderer.apportion([1, 1, 1], 1000), [334, 333, 333])
        self.assertEqual(renderer.percentage(0), "<0.1%")

    def test_language_bar_fill_and_signal_share_exact_endpoints_and_timing(self):
        languages = {"Python": 500, "PowerShell": 200, "Shell": 100, "Go": 80, "C": 70, "Lua": 50}
        source = renderer.languages_card({"language_bytes": languages, "language_total_bytes": sum(languages.values())})
        renderer.validate_svg(source)
        svg = renderer.SVG
        root = ET.fromstring(source)
        still = root.findall(f"{svg}rect[@class='still']")
        moving = root.findall(f"{svg}rect[@class='motion']")
        signals = [g for g in root.findall(f"{svg}g[@class='motion']") if g.find(svg + "animateTransform") is not None]
        expected = renderer.apportion([500, 200, 100, 80, 120], renderer.BAR_WIDTH * 1000)
        self.assertEqual(len(still), renderer.MAX_LANGUAGE_ROWS)
        self.assertEqual(len(moving), len(signals))
        self.assertEqual([bar.get("width") for bar in still], list(map(renderer.svg_units, expected)))
        starts = []
        for final, bar, signal, width in zip(still, moving, signals, expected):
            fill = bar.find(svg + "animate")
            advance = signal.find(svg + "animateTransform")
            opacity = signal.find(svg + "animate")
            self.assertEqual(bar.get("width"), "0")
            self.assertEqual(fill.get("from"), "0")
            self.assertEqual(fill.get("to"), final.get("width"))
            self.assertEqual(advance.get("from"), f'28 {float(bar.get("y")) + 2.5:g}')
            self.assertEqual(advance.get("to"), f'{renderer.svg_units(28000 + width)} {float(bar.get("y")) + 2.5:g}')
            for key in ("begin", "dur", "calcMode", "keyTimes", "keySplines", "fill"):
                self.assertEqual(fill.get(key), advance.get(key))
            self.assertEqual(fill.get("fill"), "freeze")
            self.assertEqual(opacity.get("begin"), fill.get("begin"))
            self.assertEqual(signal.get("opacity"), "0")
            self.assertEqual(opacity.get("values"), "0;.85;.85;0")
            self.assertEqual(opacity.get("fill"), "freeze")
            arrival = float(opacity.get("keyTimes").split(";")[2])
            self.assertAlmostEqual(arrival * float(opacity.get("dur").removesuffix("s")),
                                   float(fill.get("dur").removesuffix("s")), places=6)
            for animation in (fill, advance, opacity):
                self.assertIsNone(animation.get("repeatCount"))
            starts.append(float(fill.get("begin").removesuffix("s")))
        for a, b in zip(starts, starts[1:]):
            self.assertAlmostEqual(b - a, .20)
        segments = root.find(f"{svg}g[@clip-path='url(#languages-distribution)']")
        self.assertEqual([segment.get("width") for segment in segments], list(map(renderer.svg_units, expected)))
        self.assertEqual(sum(expected), renderer.BAR_WIDTH * 1000)
        self.assertIn("Other", [node.text for node in root.iter(svg + "text")])

    def test_language_tiny_widths_are_not_inflated_and_zero_bytes_are_excluded(self):
        languages = {"Python": 1_000_000_000, "PowerShell": 10_000, "Shell": 1, "Zero": 0}
        source = renderer.languages_card({"language_bytes": languages, "language_total_bytes": sum(languages.values())})
        renderer.validate_svg(source)
        svg = renderer.SVG
        root = ET.fromstring(source)
        still = root.findall(f"{svg}rect[@class='still']")
        moving = root.findall(f"{svg}rect[@class='motion']")
        signals = [g for g in root.findall(f"{svg}g[@class='motion']") if g.find(svg + "animateTransform") is not None]
        expected = renderer.apportion([1_000_000_000, 10_000, 1], renderer.BAR_WIDTH * 1000)
        self.assertEqual(expected[-1], 0)
        self.assertEqual([bar.get("width") for bar in still], list(map(renderer.svg_units, expected)))
        self.assertEqual([bar.find(svg + "animate").get("to") for bar in moving], list(map(renderer.svg_units, expected)))
        self.assertEqual(len(signals), 2)
        self.assertLess(float(signals[-1].findall(svg + "circle")[-1].get("r")), .01)
        labels = [node.text for node in root.iter(svg + "text")]
        self.assertEqual(labels.count("<0.1%"), 2)
        self.assertNotIn("Zero", labels)

    def test_language_reduced_motion_uses_final_widths_and_no_signals_for_empty_data(self):
        svg = renderer.SVG
        root = ET.fromstring(renderer.languages_card(SYNTHETIC_TEST_SNAPSHOT))
        styles = root.findtext(svg + "style")
        self.assertIn("@media (prefers-reduced-motion: reduce)", styles)
        self.assertIn(".motion { display: none; }", styles)
        self.assertIn(".still { display: inline; }", styles)
        self.assertEqual([bar.get("width") for bar in root.findall(f"{svg}rect[@class='still']")],
                         [bar.find(svg + "animate").get("to") for bar in root.findall(f"{svg}rect[@class='motion']")])
        for snapshot in (None, {"language_bytes": {}, "language_total_bytes": 0}):
            source = renderer.languages_card(snapshot)
            renderer.validate_svg(source)
            empty = ET.fromstring(source)
            self.assertFalse(empty.findall(f"{svg}rect[@class='still']"))
            self.assertFalse(empty.findall(f".//{svg}animate[@attributeName='width']"))
            self.assertFalse([g for g in empty.findall(f"{svg}g[@class='motion']") if g.find(svg + "animateTransform") is not None])
            self.assertEqual(len(empty.find(f"{svg}g[@id='profile-circuit-motion']")), 8)

    def test_initialize_uses_unavailable_states_and_leaves_existing_cards_alone(self):
        run = self.run_renderer("--initialize")
        self.assertEqual(run.returncode, 0, run.stderr)
        cards = self.cards()
        self.assertIn(b"Unavailable", cards["github-stats.svg"])
        self.assertIn(b"Language data unavailable", cards["languages.svg"])
        self.assertNotIn(b"1,234", cards["github-stats.svg"])
        self.assertNotIn(b"60.0%", cards["languages.svg"])
        self.assertEqual(self.run_renderer("--input", str(self.input)).returncode, 0)
        rendered = self.cards()
        (self.output / "languages.svg").unlink()
        self.assertEqual(self.run_renderer("--initialize").returncode, 0)
        self.assertEqual(self.cards()["github-stats.svg"], rendered["github-stats.svg"])
        self.assertEqual(self.cards()["languages.svg"], cards["languages.svg"])

    def test_missing_and_invalid_snapshots_keep_the_previous_cards(self):
        self.assertEqual(self.run_renderer("--input", str(self.input)).returncode, 0)
        previous = self.cards()
        self.assertNotEqual(self.run_renderer("--input", str(self.root / "missing.json")).returncode, 0)
        invalid = SYNTHETIC_TEST_SNAPSHOT | {"language_total_bytes": 999}
        self.input.write_text(json.dumps(invalid), encoding="utf-8")
        self.assertNotEqual(self.run_renderer("--input", str(self.input)).returncode, 0)
        self.assertEqual(self.cards(), previous)

    def test_zero_bytes_has_a_distinct_verified_empty_state(self):
        empty = SYNTHETIC_TEST_SNAPSHOT | {
            "public_code_project_count": 0,
            "language_bytes": {},
            "language_total_bytes": 0,
        }
        self.input.write_text(json.dumps(empty), encoding="utf-8")
        self.assertEqual(self.run_renderer("--input", str(self.input)).returncode, 0)
        language_card = self.cards()["languages.svg"]
        self.assertIn(b"No programming language bytes recorded", language_card)
        self.assertNotIn(b"Language data unavailable", language_card)
        self.assertNotIn(b"0.0%", language_card)

    def test_invalid_svg_and_failed_second_replace_keep_the_previous_pair(self):
        self.assertEqual(self.run_renderer("--input", str(self.input)).returncode, 0)
        previous = self.cards()
        candidates = dict(zip(renderer.CARD_NAMES, (renderer.github_card(None), renderer.languages_card(None))))
        with self.assertRaises(ET.ParseError):
            renderer.write_cards(candidates | {"languages.svg": "<broken"}, self.output)
        self.assertEqual(self.cards(), previous)

        replace = os.replace

        def fail_on_second_card(source, target):
            # Both rendered cards and rollback copies must inherit the
            # permissions of the directory that holds the final cards.
            self.assertEqual(source.parent, target.parent)
            if target.name == "languages.svg":
                raise OSError("synthetic test write failure")
            return replace(source, target)

        with patch.object(renderer.os, "replace", side_effect=fail_on_second_card):
            with self.assertRaises(OSError):
                renderer.write_cards(candidates, self.output)
        self.assertEqual(self.cards(), previous)
        self.assertEqual(
            {path.name for path in self.output.iterdir()},
            {*renderer.CARD_NAMES, renderer.TRAFFIC_CARD},
        )


if __name__ == "__main__":
    unittest.main()
