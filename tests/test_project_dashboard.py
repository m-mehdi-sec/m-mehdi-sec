"""Synthetic project inventory, rendering and publication checks."""

from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
import xml.etree.ElementTree as ET

from scripts import collect_profile_stats as collector, render_profile_stats as renderer
from scripts.profile_projects import displayed_projects, primary_language, replace_project_links, validated_projects


NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
LOGIN = collector.LOGIN
TOKEN = "synthetic-stats-token"
README = (b"Outside before\r\n<!-- BEGIN GENERATED PROJECT LINKS -->\r\n"
          b"previous links\r\n<!-- END GENERATED PROJECT LINKS -->\r\nOutside after\n")


def repo(name, **changes):
    return {"name": name, "id": int.from_bytes(name.encode(), "big"),
            "owner": {"login": LOGIN, "id": 1}, "visibility": "public", "private": False,
            "fork": False, "archived": False, "disabled": False,
            "html_url": f"https://github.com/{LOGIN}/{name}", "description": None,
            "pushed_at": "2026-12-20T12:00:00Z"} | changes


def release(id_, tag, *, draft=False, prerelease=False, published="2026-12-21T12:00:00Z"):
    return {"id": id_, "tag_name": tag, "draft": draft, "prerelease": prerelease,
            "published_at": published}


def project(name, *, languages=None, pushed="2026-12-20T12:00:00Z", stable=None, description=None):
    languages = {"Python": 100} if languages is None else languages
    return {"name": name, "url": f"https://github.com/{LOGIN}/{name}", "description": description,
            "language_bytes": languages, "primary_language": primary_language(languages),
            "pushed_at": pushed, "latest_stable_release": stable}


def snapshot(items):
    totals = {}
    for item in items:
        for language, size in item["language_bytes"].items():
            totals[language] = totals.get(language, 0) + size
    return {"schema_version": 1, "github_login": LOGIN, "collected_at": "2026-12-24T12:00:00Z",
            "contributions": {"total": 12, "from": "2025-12-25T00:00:00Z", "to": "2026-12-24T12:00:00Z"},
            "public_repository_count": len(items) + 1, "public_code_project_count": len(items),
            "language_bytes": totals, "language_total_bytes": sum(totals.values()),
            "projects": {"schema_version": 1, "status": "complete", "observed_at": "2026-12-24T12:00:04Z",
                         "items": items}}


class ProjectCollectionTests(unittest.TestCase):
    def collect_inventory(self, fail_release=False, extra_repositories=()):
        repositories = [repo(LOGIN), repo("archived", archived=True), repo("disabled", disabled=True),
                        repo("fork", fork=True), repo("docs"), repo("old-project"), repo("future-project"),
                        *extra_repositories]
        calls = []

        def request(path, *, token, **kwargs):
            self.assertEqual(token, TOKEN)
            calls.append(path)
            url = urlsplit(path)
            if url.path == "/graphql":
                return {"data": {"user": {"login": LOGIN, "contributionsCollection": {
                    "contributionCalendar": {"totalContributions": 12}}}}}
            if url.path == f"/users/{LOGIN}":
                return {"public_repos": len(repositories), "login": LOGIN, "id": 1}
            if url.path == f"/users/{LOGIN}/repos":
                return repositories
            if path == collector.LINGUIST_PATH:
                return "Python:\n  type: programming\nShell:\n  type: programming\nMarkdown:\n  type: prose\n"
            if path.endswith("/languages"):
                name = path.split("/")[-2]
                return {"docs": {"Markdown": 200}, "old-project": {"Python": 30, "Shell": 5},
                        "future-project": {"Shell": 40, "Markdown": 300}}.get(name, {"Python": 10})
            if url.path.endswith("/releases"):
                self.assertEqual(parse_qs(url.query), {"per_page": ["100"], "page": ["1"]})
                if "future-project" in path:
                    if fail_release:
                        raise collector.GitHubHTTPError(path, 404, rate_limited=False)
                    return []  # Not an error, and the project still qualifies.
                return [release(1, "v1"), release(2, "v2-rc", prerelease=True), release(3, "draft", draft=True)]
            if url.path.endswith("/commits"):
                self.assertEqual(parse_qs(url.query), {"per_page": ["30"], "page": ["1"]})
                return []
            raise AssertionError(path)

        with patch.object(collector, "fetch", side_effect=request), patch.object(collector, "datetime", wraps=datetime) as clock:
            clock.now.return_value = NOW
            result = collector.collect(TOKEN)
        return result, calls

    def test_automatic_discovery_reuses_qualification_and_language_reads(self):
        result, calls = self.collect_inventory()
        projects = validated_projects(result)
        self.assertEqual([p["name"] for p in projects], ["future-project", "old-project"])
        self.assertEqual(result["public_code_project_count"], 2)
        self.assertEqual(result["language_bytes"], {"Python": 30, "Shell": 45})
        self.assertEqual([p["primary_language"] for p in projects], ["Shell", "Python"])
        self.assertIsNone(projects[0]["latest_stable_release"])
        self.assertEqual(projects[1]["latest_stable_release"]["tag"], "v1")
        self.assertEqual(len([p for p in calls if p.endswith("/languages")]), 3)
        self.assertEqual(len([p for p in calls if "/releases?" in p]), 2)
        self.assertEqual(len([p for p in calls if "/commits?" in p]), 2)
        self.assertEqual([item["kind"] for item in result["development_activity"]["items"]], ["release"])
        self.assertFalse(any(f"/{name}/languages" in p for p in calls for name in (LOGIN, "archived", "disabled", "fork")))

    def test_newly_discovered_project_enters_five_rows_without_limiting_collection(self):
        extra = [repo("Zulu", pushed_at="2026-12-20T12:00:00Z"),
                 repo("alpha", pushed_at="2026-12-20T12:00:00Z"),
                 repo("older", pushed_at="2026-12-19T12:00:00Z"),
                 repo("missing-date", pushed_at=None)]
        before, _ = self.collect_inventory(extra_repositories=extra)
        previous = displayed_projects(validated_projects(before))
        self.assertEqual([p["name"] for p in previous], ["alpha", "future-project", "old-project", "Zulu", "older"])

        data, calls = self.collect_inventory(extra_repositories=[*extra, repo("new-project", pushed_at="2026-12-23T12:00:00Z")])
        projects = validated_projects(data)
        self.assertEqual([p["name"] for p in projects],
                         ["new-project", "alpha", "future-project", "old-project", "Zulu", "older", "missing-date"])
        self.assertEqual(displayed_projects(projects)[0]["name"], "new-project")
        self.assertEqual(len(displayed_projects(projects)), 5)
        self.assertEqual(data["public_code_project_count"], 7)
        self.assertEqual(data["language_bytes"], {"Python": 80, "Shell": 45})
        self.assertEqual(len(renderer.publication_snapshot(data)["projects"]["items"]), 7)
        self.assertEqual(len([p for p in calls if "/releases?" in p]), 7)
        self.assertEqual(len([p for p in calls if "/commits?" in p]), 7)

    def test_listing_rejects_nonpublic_or_unowned_repository_metadata(self):
        for invalid in (repo("private", private=True, visibility="private"),
                        repo("foreign", owner={"login": "another-user"})):
            with self.subTest(repository=invalid["name"]):
                with patch.object(collector, "fetch", side_effect=[
                    {"public_repos": 1, "login": LOGIN, "id": 1}, [invalid],
                ]) as request:
                    with self.assertRaises(collector.CollectionError):
                        collector.public_repositories(TOKEN)
                self.assertEqual(request.call_count, 2)

    def test_release_pages_select_newest_publication_and_exclude_nonstable(self):
        first = [release(1, "v-old", published="2026-12-01T12:00:00Z")]
        first += [release(i, f"draft-{i}", draft=True, published=None) for i in range(2, 101)]
        second = [release(101, "v-newest"), release(102, "v-rc", prerelease=True,
                                                   published="2026-12-23T12:00:00Z")]
        with patch.object(collector, "fetch", side_effect=[first, second]) as request:
            self.assertEqual(collector.latest_stable_release("project", TOKEN, request=request),
                             {"tag": "v-newest", "published_at": "2026-12-21T12:00:00Z"})
        self.assertEqual(request.call_count, 2)
        self.assertIsNone(collector.latest_stable_release("project", TOKEN, request=lambda *a, **k: []))
        with self.assertRaises(collector.CollectionError):
            collector.latest_stable_release("project", TOKEN, request=lambda *a, **k: [{"id": 1}])
        with self.assertRaises(ValueError):
            collector.latest_stable_release("project", TOKEN, request=lambda *a, **k: [release(1, "v1", published=None)])

    def test_partial_release_failure_keeps_base_statistics_without_partial_inventory(self):
        result, calls = self.collect_inventory(fail_release=True)
        self.assertEqual(result["public_code_project_count"], 2)
        self.assertEqual(result["language_bytes"], {"Python": 30, "Shell": 45})
        self.assertEqual(result["projects"], {"schema_version": 1, "status": "unavailable"})
        self.assertIsNone(validated_projects(result))
        self.assertEqual(len([p for p in calls if "/releases?" in p]), 2)


class DashboardRenderingTests(unittest.TestCase):
    def render(self, data):
        source = renderer.project_dashboard_card(data)
        renderer.validate_dashboard_svg(source)
        return source, ET.fromstring(source)

    def test_metadata_validation_rejects_partial_and_inconsistent_inventory(self):
        good = snapshot([project("first"), project("second")])
        invalid = [
            lambda s: s["projects"]["items"].pop(),
            lambda s: s["projects"]["items"][1].update(s["projects"]["items"][0]),
            lambda s: s["projects"]["items"][0].update(url="https://elsewhere.invalid/first"),
            lambda s: s["projects"]["items"][0].update(primary_language="Shell"),
            lambda s: s["projects"]["items"][0].update(pushed_at="2027-01-01T00:00:00Z"),
            lambda s: s["projects"]["items"][0].update(description="bad\x00text"),
            lambda s: s["projects"]["items"][0].pop("latest_stable_release"),
            lambda s: s["projects"]["items"][0]["language_bytes"].update(Python=200),
        ]
        for change in invalid:
            with self.subTest(change=change):
                data = deepcopy(good)
                change(data)
                with self.assertRaises(ValueError):
                    validated_projects(data)

    def test_order_dimensions_wrapping_empty_state_and_animation(self):
        tag = {"tag": "v" + "W" * 80, "published_at": "2026-12-21T12:00:00Z"}
        long_name = "W" * 100
        data = snapshot([project("zeta", pushed=None),
                         project("beta", stable={"tag": "v1.0.0", "published_at": "2026-12-21T12:00:00Z"}), project("Alpha"),
                         project(long_name, pushed="2026-12-22T00:00:00Z", stable=tag,
                                 description="<script> & " + "Wide text 日本語 " * 50)])
        self.assertEqual([p["name"] for p in validated_projects(data)], [long_name, "Alpha", "beta", "zeta"])
        source, root = self.render(data)
        _, empty = self.render(snapshot([]))
        _, unavailable = self.render(None)
        self.assertGreater(int(root.get("height")), int(empty.get("height")))
        self.assertIn("No qualifying public code projects.", [n.text for n in empty.iter(renderer.SVG + "text")])
        self.assertIn("Unavailable", [n.text for n in unavailable.iter(renderer.SVG + "text")])
        self.assertNotIn("<script>", source)
        self.assertIn("&lt;script&gt; &amp;", source)
        rows = [g for g in root.findall(renderer.SVG + "g") if g.find(f"{renderer.SVG}rect[@width='624']") is not None]
        self.assertEqual(len(rows), 4)
        for row in rows:
            rect = row.find(renderer.SVG + "rect")
            top, bottom = int(rect.get("y")), int(rect.get("y")) + int(rect.get("height"))
            for label in row.findall(renderer.SVG + "text"):
                self.assertTrue(top < int(label.get("y")) < bottom)
                width = sum(renderer.project_character_width(c) for c in label.text) * float(label.get("font-size"))
                for span in label.findall(renderer.SVG + "tspan"):
                    width += int(span.get("dx")) + sum(renderer.project_character_width(c) for c in span.text) * float(span.get("font-size"))
                    self.assertEqual(span.get("font-weight"), "400")
                self.assertLessEqual(int(label.get("x")) + width, 652)
        first_row_text = rows[0].findall(renderer.SVG + "text")
        self.assertEqual("".join(t.text for t in first_row_text if t.get("font-size") == "16" and t.get("font-weight") == "500"), long_name)
        description_lines = [t for t in first_row_text if t.get("font-size") == "11.25" and t.get("fill") == "#BBD5E5"]
        self.assertEqual(" ".join(t.text for t in description_lines),
                         " ".join(validated_projects(data)[0]["description"].split()))
        self.assertTrue(all(int(b.get("y")) - int(a.get("y")) == 20 for a, b in zip(description_lines, description_lines[1:])))
        self.assertEqual(root.find(f"{renderer.SVG}text[@font-size='22']").get("font-weight"), "500")
        self.assertTrue(root.findall(f".//{renderer.SVG}tspan[@font-size='10'][@font-weight='400']"))
        for row in rows:
            self.assertIsNotNone(row.find(f"{renderer.SVG}path[@stroke='#2D4B5D']"))
            for label in row.findall(renderer.SVG + "text"):
                expected = "500" if label.get("font-size") == "16" else "400"
                self.assertEqual(label.get("font-weight"), expected)
        self.assertTrue(all(t.get("font-weight") in {"400", "500"} for t in root.iter(renderer.SVG + "text")))
        self.assertNotIn("Primary language", source)
        layer = root.find(f"{renderer.SVG}g[@id='profile-circuit-motion']")
        self.assertEqual(layer.get("class"), "motion")
        self.assertEqual(layer.get("mask"), "url(#profile-dashboard-clearance)")
        self.assertEqual(len(layer), 7 + len(data["projects"]["items"]))
        static = root.find(f"{renderer.SVG}g[@clip-path='url(#profile-texture-clip)']")
        paths = {p.get("d") for p in static.iter(renderer.SVG + "path")}
        nodes = {(c.get("cx"), c.get("cy")) for c in static.iter(renderer.SVG + "circle")}
        for particle, endpoint in layer:
            motion = particle.find(renderer.SVG + "animateMotion")
            self.assertIn(motion.get("path"), paths)
            point = tuple(motion.get("path").rsplit("L", 1)[1].split())
            self.assertIn(point, nodes)
            self.assertEqual(endpoint.get("transform"), f"translate({' '.join(point)})")
            a, b = particle.find(renderer.SVG + "animate"), endpoint.find(renderer.SVG + "animate")
            for key in ("dur", "begin", "repeatCount"):
                self.assertEqual(a.get(key), b.get(key))
                self.assertEqual(a.get(key), motion.get(key))
            self.assertEqual(motion.get("keyTimes").split(";")[1], b.get("keyTimes").split(";")[1])
            self.assertTrue(a.get("values").endswith(";0;0") and b.get("values").endswith(";0;0"))
        self.assertIn("prefers-reduced-motion: reduce", source)

    def test_generated_links_and_publication_are_guarded(self):
        data = snapshot([project("new_project"), project("alpha")])
        projects = validated_projects(data)
        generated = replace_project_links(README, projects)
        self.assertTrue(generated.startswith(b"Outside before\r\n<!-- BEGIN GENERATED PROJECT LINKS -->\r\n"))
        self.assertTrue(generated.endswith(b"<!-- END GENERATED PROJECT LINKS -->\r\nOutside after\n"))
        self.assertIn(b"[new\\_project](https://github.com/m-mehdi-sec/new_project)", generated)
        for invalid in (b"missing", README + README, README.replace(b"BEGIN", b"END", 1)):
            with self.assertRaises(ValueError):
                replace_project_links(invalid, projects, login=LOGIN)
        with TemporaryDirectory() as temp:
            directory = Path(temp)
            source_readme = directory / "source.md"
            source_readme.write_bytes(README)
            (directory / "profile-stats.json").write_text(json.dumps(data), encoding="utf-8")
            dashboard = directory / renderer.DASHBOARD_CARD
            dashboard.write_text(renderer.project_dashboard_card(data), encoding="utf-8", newline="\n")
            candidate = directory / "README.md"
            candidate.write_bytes(generated)
            renderer.validate_project_publication(directory, source_readme)
            candidate.write_bytes(generated.replace(b"Outside before", b"Changed outside"))
            with self.assertRaises(ValueError):
                renderer.validate_project_publication(directory, source_readme)
            candidate.write_bytes(generated)
            dashboard.write_text(renderer.project_dashboard_card(None), encoding="utf-8", newline="\n")
            with self.assertRaises(ValueError):
                renderer.validate_project_publication(directory, source_readme)
            data["projects"] = {"schema_version": 1, "status": "unavailable"}
            (directory / "profile-stats.json").write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(ValueError):
                renderer.validate_project_publication(directory, source_readme)

    def test_compact_dashboard_and_links_agree_at_every_display_boundary(self):
        items = [project(f"project-{i}", pushed=f"2026-12-{i + 15:02d}T12:00:00Z",
                         stable={"tag": "v1", "published_at": "2026-12-21T12:00:00Z"})
                 for i in range(7)]
        heights = {}
        for total in (0, 3, 5, 7):
            with self.subTest(total=total):
                data = snapshot(items[:total])
                projects = validated_projects(data)
                selected = displayed_projects(projects)
                expected = [f"project-{i}" for i in reversed(range(total))][:5]
                source, root = self.render(data)
                rows = [g for g in root.findall(renderer.SVG + "g") if g.find(f"{renderer.SVG}rect[@width='624']") is not None]
                self.assertEqual(len(rows), min(total, 5))
                self.assertEqual([row.find(f"{renderer.SVG}text[@font-size='16']").text for row in rows], expected)
                self.assertIn(f"Showing {min(total, 5)} of {total} projects", [n.text for n in root.iter(renderer.SVG + "text")])
                metrics = [n.text for n in root.iter(renderer.SVG + "text") if n.get("font-size") == "24"]
                self.assertEqual(metrics, [str(total), str(total)])
                links = replace_project_links(README, projects, login=LOGIN)
                self.assertIn(f"Showing {min(total, 5)} of {total} projects".encode(), links)
                self.assertIn(f"[View all public repositories](https://github.com/{LOGIN}?tab=repositories&type=public)".encode(), links)
                self.assertEqual(re.findall(rb"\]\(https://github\.com/m-mehdi-sec/(project-\d+)\)", links),
                                 [name.encode() for name in expected])
                self.assertEqual([p["name"] for p in selected], expected)
                self.assertEqual(len(projects), total)
                heights[total] = int(root.get("height"))
                layer = root.find(f"{renderer.SVG}g[@id='profile-circuit-motion']")
                self.assertEqual(len(layer), 7 + max(1, min(total, 5)))
        self.assertGreater(heights[3], heights[0])
        self.assertGreater(heights[5], heights[3])
        self.assertEqual(heights[5], heights[7])

    def test_renderer_preserves_existing_dashboard_on_unavailable_and_legacy_snapshots(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            data = snapshot([project("verified")])
            path = root / "profile-stats.json"
            readme = root / "source.md"
            readme.write_bytes(README)
            out = root / "output"

            def run():
                path.write_text(json.dumps(data), encoding="utf-8")
                result = subprocess.run([sys.executable, "-B", str(renderer.ROOT / "scripts/render_profile_stats.py"),
                                         "--input", str(path), "--output-dir", str(out), "--readme", str(readme)],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)

            run()
            dashboard = out / renderer.DASHBOARD_CARD
            links = out / "README.md"
            previous = dashboard.read_bytes(), links.read_bytes()
            data["projects"] = {"schema_version": 1, "status": "unavailable"}
            run()
            self.assertEqual((dashboard.read_bytes(), links.read_bytes()), previous)
            del data["projects"]
            run()
            self.assertEqual((dashboard.read_bytes(), links.read_bytes()), previous)
            out = root / "fresh"
            run()
            self.assertFalse((out / renderer.DASHBOARD_CARD).exists())
            self.assertFalse((out / "README.md").exists())

    def test_dashboard_and_readme_are_rolled_back_together_on_write_failure(self):
        with TemporaryDirectory() as temp:
            directory = Path(temp)
            old = snapshot([project("old-project")])
            new = snapshot([project("new-project")])
            dashboard = directory / renderer.DASHBOARD_CARD
            readme = directory / "README.md"
            renderer.write_cards({renderer.DASHBOARD_CARD: renderer.project_dashboard_card(old)}, directory,
                                 readme=replace_project_links(README, validated_projects(old), login=LOGIN))
            previous = dashboard.read_bytes(), readme.read_bytes()
            replace = os.replace

            def fail_on_readme(source, target):
                if target == readme:
                    raise OSError("synthetic README replacement failure")
                return replace(source, target)

            with patch.object(renderer.os, "replace", side_effect=fail_on_readme):
                with self.assertRaises(OSError):
                    renderer.write_cards({renderer.DASHBOARD_CARD: renderer.project_dashboard_card(new)}, directory,
                                         readme=replace_project_links(README, validated_projects(new), login=LOGIN))
            self.assertEqual((dashboard.read_bytes(), readme.read_bytes()), previous)

    def test_workflow_uses_validated_optional_artifacts(self):
        workflow = (renderer.ROOT / ".github/workflows/profile-statistics.yml").read_text(encoding="utf-8")
        self.assertIn("--readme README.md", workflow)
        self.assertIn("${{ runner.temp }}/profile-stats/security-project-dashboard.svg", workflow)
        self.assertIn("${{ runner.temp }}/profile-stats/README.md", workflow)
        self.assertIn('validate_publication(cards_dir, Path("README.md"))', workflow)
        self.assertIn('cards+=(assets/security-project-dashboard.svg README.md)', workflow)
        self.assertIn('git add -- "${cards[@]}"', workflow)


if __name__ == "__main__":
    unittest.main()
