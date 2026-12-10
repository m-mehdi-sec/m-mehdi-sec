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
        "from": "2025-01-01T00:00:00Z",
        "to": "2025-12-31T23:59:59Z",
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
        badge = ET.parse(renderer.ROOT / "assets" / "github-badge.svg")
        icon = next(node for node in badge.iter(svg + "path") if node.get("fill") == "#FFFFFF")
        self.assertEqual(renderer.GITHUB_ICON, icon.get("d"))
        self.assertEqual(
            [node.text for node in languages.iter(svg + "text") if node.text.endswith("%")],
            ["60.0%", "30.0%", "10.0%"],
        )
        self.assertEqual(len(list(languages.iter(svg + "animate"))), 3)
        segments = languages.find(f"{svg}g[@clip-path='url(#languages-distribution)']")
        self.assertAlmostEqual(sum(float(node.get("width")) for node in segments), renderer.BAR_WIDTH)
        for data in self.cards().values():
            self.assertIn(b"prefers-reduced-motion", data)

    def test_grouping_preserves_the_total_width_and_escapes_language_names(self):
        byte_counts = {"C & C++": 500, "Python": 200, "Shell": 100, "Go": 80, "C": 70, "Lua": 50}
        body, description = renderer.distribution(byte_counts)
        self.assertIn("C &amp; C++", body)
        self.assertIn("Other: 12.0%", description)
        self.assertEqual(body.count("<animate "), renderer.MAX_LANGUAGE_ROWS)
        self.assertEqual(renderer.apportion([1, 1, 1], 1000), [334, 333, 333])
        self.assertEqual(renderer.percentage(0), "<0.1%")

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
        self.assertEqual({path.name for path in self.output.iterdir()}, set(renderer.CARD_NAMES))


if __name__ == "__main__":
    unittest.main()
