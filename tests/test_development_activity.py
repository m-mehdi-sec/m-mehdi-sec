"""Synthetic development activity checks; no fixtures are published as data."""

from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
import xml.etree.ElementTree as ET

from scripts import collect_profile_stats as collector, render_profile_stats as renderer
from scripts.profile_activity import (ACTIVITY_LIMIT, ACTIVITY_DISPLAY_LIMIT, COMMIT_PAGE_SIZE, MAX_COMMIT_PAGES,
                                      commit_url, displayed_activity, release_url, replace_activity_links,
                                      select_activity, validated_activity)
from scripts.profile_projects import replace_project_links, validated_projects
from test_project_dashboard import LOGIN, TOKEN, NOW, project, repo, release, snapshot


README = (b"Outside before\r\n<!-- BEGIN GENERATED PROJECT LINKS -->\r\nold project links\r\n"
          b"<!-- END GENERATED PROJECT LINKS -->\r\nBetween blocks\r\n"
          b"<!-- BEGIN GENERATED ACTIVITY LINKS -->\r\nold activity links\r\n"
          b"<!-- END GENERATED ACTIVITY LINKS -->\r\nOutside after\n")


def sha_for(identifier):
    return f"{identifier:040x}"


def commit_record(repository, identifier, *, author=LOGIN, kind="User", timestamp="2026-12-23T12:00:00Z",
                  message="Documentation and navigation\nOther commit details"):
    sha = sha_for(identifier)
    return {"sha": sha, "html_url": commit_url(LOGIN, repository, sha),
            "author": None if author is None else {"login": author, "type": kind},
            "commit": {"message": message, "author": {"date": "2026-12-01T12:00:00Z"},
                       "committer": {"date": timestamp}}}


def commit_event(repository, identifier, *, timestamp="2026-12-23T12:00:00Z", message="Update README"):
    sha = sha_for(identifier)
    return {"kind": "commit", "repository": repository, "sha": sha, "message": message,
            "author_login": LOGIN, "author_type": "User", "timestamp": timestamp,
            "url": commit_url(LOGIN, repository, sha)}


def release_event(repository, identifier, tag="v1.0.0", timestamp="2026-12-21T12:00:00Z"):
    return {"kind": "release", "repository": repository, "release_id": identifier, "tag": tag,
            "timestamp": timestamp, "url": release_url(LOGIN, repository, tag)}


def activity_snapshot(events):
    data = snapshot([project("new-project", stable={"tag": "v1.0.0", "published_at": "2026-12-21T12:00:00Z"}),
                     project("other-project")])
    data["development_activity"] = {"schema_version": 1, "status": "complete", "observed_at": "2026-12-24T12:00:05Z",
                                    "items": select_activity(events)}
    return data


class ActivityCollectionTests(unittest.TestCase):
    def test_attribution_pagination_deduplication_and_committer_timestamp(self):
        # A full first page has too few eligible commits. Continue to the next page.
        genuine = commit_record("new-project", 1, message="Improve README navigation\nNot displayed")
        first = [genuine, genuine, commit_record("new-project", 2, author=None)]
        first += [commit_record("new-project", i, author="automation[bot]", kind="Bot")
                  for i in range(3, COMMIT_PAGE_SIZE)]
        second = [commit_record("new-project", 90+i, timestamp=f"2026-12-23T13:0{i}:00Z") for i in range(5)]
        with patch.object(collector, "fetch", side_effect=[first, second]) as request:
            items = collector.recent_project_commits("new-project", TOKEN, request=request)
        self.assertEqual(len(items), 6)
        self.assertEqual(request.call_count, 2)
        self.assertEqual(items[-1]["message"], "Improve README navigation")
        self.assertEqual(items[-1]["timestamp"], "2026-12-23T12:00:00Z")
        self.assertEqual(items[-1]["sha"], sha_for(1))
        for i, call in enumerate(request.call_args_list, 1):
            url = urlsplit(call.args[0])
            self.assertEqual(url.path, f"/repos/{LOGIN}/new-project/commits")
            self.assertEqual(parse_qs(url.query), {"per_page": [str(COMMIT_PAGE_SIZE)], "page": [str(i)]})
            self.assertEqual(call.kwargs["token"], TOKEN)

    def test_bounded_scan_excludes_other_authors_and_unattributed_commits(self):
        page = [commit_record("new-project", i, author="another-user") for i in range(COMMIT_PAGE_SIZE)]
        with patch.object(collector, "fetch", return_value=page) as request:
            self.assertEqual(collector.recent_project_commits("new-project", TOKEN, request=request), [])
        self.assertEqual(request.call_count, MAX_COMMIT_PAGES)

    def test_all_projects_are_scanned_and_commit_release_events_remain_distinct(self):
        data = activity_snapshot([])
        release_events = [release_event("new-project", 1), release_event("new-project", 2, "v0.9.0", "2026-12-20T12:00:00Z")]
        first = [commit_record("new-project", i, timestamp=f"2026-12-21T12:00:0{i}Z") for i in range(1, 7)]
        second = [commit_record("other-project", 20+i, timestamp=f"2026-12-23T12:00:0{i}Z") for i in range(4)]
        # Project order is deterministic by push timestamp/name.
        with patch.object(collector, "fetch", side_effect=[first, second]) as request, patch.object(collector, "datetime", wraps=datetime) as clock:
            clock.now.return_value = NOW.replace(second=10)
            observed = collector.collect_development_activity(data, release_events, TOKEN, request=request)
        self.assertEqual(request.call_count, 2)
        self.assertEqual(len(observed["items"]), ACTIVITY_LIMIT)
        self.assertEqual(observed["items"][0]["repository"], "other-project")
        same_time = [commit_event("new-project", 1, timestamp="2026-12-21T12:00:00Z"), release_events[0]]
        self.assertEqual([e["kind"] for e in select_activity([*same_time, same_time[0]])], ["commit", "release"])

    def test_new_project_activity_replaces_oldest_displayed_event(self):
        published = "2026-12-23T13:00:00Z"
        stable = {"tag": "v1", "published_at": published}
        projects = [project("alpha", stable=stable), project("zulu")]
        release_candidate = release_event("alpha", 1, "v1", published)
        records = {
            "alpha": [commit_record("alpha", 10, timestamp="2026-12-23T14:00:00Z"),
                      commit_record("alpha", 3, timestamp="2026-12-23T11:00:00Z"),
                      commit_record("alpha", 5, timestamp="2026-12-23T10:00:00Z")],
            "zulu": [commit_record("zulu", 20, timestamp="2026-12-23T12:00:00Z"),
                     commit_record("zulu", 4, timestamp="2026-12-23T11:00:00Z")],
            "new-project": [commit_record("new-project", 50, timestamp="2026-12-23T15:00:00Z")],
        }

        def observe(items):
            data = snapshot(items)
            called = []

            def request(path, *, token):
                name = urlsplit(path).path.split("/")[-2]
                called.append(name)
                return records[name]

            with patch.object(collector, "datetime", wraps=datetime) as clock:
                clock.now.return_value = NOW.replace(second=10)
                data["development_activity"] = collector.collect_development_activity(
                    data, [release_candidate], TOKEN, request=request,
                )
            self.assertCountEqual(called, [item["name"] for item in items])
            return validated_activity(data)

        previous = observe(projects)
        self.assertEqual(len(previous), ACTIVITY_LIMIT)
        self.assertEqual([event["url"] for event in displayed_activity(previous)], [
            commit_url(LOGIN, "alpha", sha_for(10)), release_candidate["url"],
            commit_url(LOGIN, "zulu", sha_for(20)), commit_url(LOGIN, "alpha", sha_for(3)),
        ])
        self.assertEqual(previous[3]["timestamp"], previous[4]["timestamp"])
        self.assertEqual(previous[4]["repository"], "zulu")
        updated = observe([*projects, project("new-project")])
        self.assertEqual(len(updated), ACTIVITY_LIMIT)
        self.assertEqual([event["url"] for event in displayed_activity(updated)],
                         [commit_url(LOGIN, "new-project", sha_for(50)),
                          *[event["url"] for event in displayed_activity(previous)[:3]]])

    def test_activity_failure_is_optional_and_does_not_replace_project_inventory(self):
        # A normal base collection plus valid release list and failed commit request.
        repositories = [repo("new-project")]

        def request(path, *, token, **kwargs):
            url = urlsplit(path)
            if url.path == "/graphql":
                return {"data": {"user": {"login": LOGIN, "contributionsCollection": {
                    "contributionCalendar": {"totalContributions": 12}}}}}
            if url.path == f"/users/{LOGIN}":
                return {"public_repos": 1, "login": LOGIN, "id": 1}
            if url.path == f"/users/{LOGIN}/repos":
                return repositories
            if path == collector.LINGUIST_PATH:
                return "Python:\n  type: programming\n"
            if path.endswith("/languages"):
                return {"Python": 100}
            if url.path.endswith("/releases"):
                return [release(1, "v1.0.0")]
            if url.path.endswith("/commits"):
                raise collector.GitHubHTTPError(path, 403, rate_limited=False)
            raise AssertionError(path)

        with patch.object(collector, "fetch", side_effect=request), patch.object(collector, "datetime", wraps=datetime) as clock:
            clock.now.return_value = NOW
            data = collector.collect(TOKEN)
        self.assertEqual(data["projects"]["status"], "complete")
        self.assertEqual(data["development_activity"], {"schema_version": 1, "status": "unavailable"})
        self.assertEqual(data["public_code_project_count"], 1)


class ActivityRenderingTests(unittest.TestCase):
    def test_compact_activity_rows_and_links_match_at_each_display_boundary(self):
        events = [commit_event("new-project", i, timestamp=f"2026-12-23T12:00:0{i}Z",
                               message=f"Verified commit message {i}") for i in range(1, 9)]
        heights = {}
        for count in (0, 3, 4, 6, 8):
            with self.subTest(count=count):
                data = activity_snapshot(list(reversed(events[:count])))
                observed = validated_activity(data)
                self.assertEqual(len(observed), min(count, ACTIVITY_LIMIT))
                expected = list(reversed(events[:count]))[:ACTIVITY_DISPLAY_LIMIT]
                self.assertEqual(displayed_activity(observed), expected)
                source = renderer.development_activity_card(data)
                renderer.validate_activity_svg(source)
                root = ET.fromstring(source)
                rows = [g for g in root.findall(renderer.SVG + "g") if (g.get("id") or "").startswith("activity-row-")]
                self.assertEqual(len(rows), len(expected))
                messages = [row.findall(f"{renderer.SVG}text[@x='138'][@font-size='9.5']")[1].text for row in rows]
                self.assertEqual(messages, [event["message"] for event in expected])
                self.assertIn(f"{len(expected)} recent events", root.findtext(renderer.SVG + "desc"))
                linked = replace_activity_links(README, observed)
                for event in events:
                    self.assertEqual(event["url"].encode() in linked, event in expected)
                layer = root.find(f"{renderer.SVG}g[@id='profile-circuit-motion']")
                self.assertEqual(len(layer), 5 + max(1, len(expected)))
                tops = [int(row.find(renderer.SVG + "text").get("y")) - 18 for row in rows]
                for i, row in enumerate(rows):
                    self.assertEqual(row.get("id"), f"activity-row-{i + 1}")
                    x = 18 if i % 2 == 0 else renderer.ACTIVITY_WIDTH - 18
                    bottom = tops[i + 1] - 8 if i + 1 < len(rows) else int(root.get("height")) - 20
                    y = bottom - 16
                    particle, endpoint = layer[5 + i]
                    motion = particle.find(renderer.SVG + "animateMotion")
                    self.assertTrue(motion.get("path").endswith(f"L{x} {y}"))
                    self.assertEqual(endpoint.get("transform"), f"translate({x} {y})")
                    blink = endpoint.find(renderer.SVG + "animate")
                    self.assertEqual((blink.get("begin"), blink.get("dur")), (motion.get("begin"), motion.get("dur")))
                heights[count] = int(root.get("height"))
        self.assertGreater(heights[3], heights[0])
        self.assertGreater(heights[4], heights[3])
        self.assertEqual(heights[4], heights[6])
        self.assertEqual(heights[4], heights[8])

    def test_publication_rejects_link_to_verified_but_undisplayed_activity(self):
        data = activity_snapshot([commit_event("new-project", i, timestamp=f"2026-12-23T12:00:0{i}Z")
                                  for i in range(1, 7)])
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source.json"
            source.write_text(json.dumps(data), encoding="utf-8")
            readme = root / "source.md"
            readme.write_bytes(README)
            out = root / "publication"
            run = subprocess.run([sys.executable, "-B", str(renderer.ROOT / "scripts/render_profile_stats.py"),
                                  "--input", str(source), "--output-dir", str(out), "--readme", str(readme),
                                  "--publication"], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            renderer.validate_publication(out, readme)
            published = renderer.read_snapshot(out / "profile-stats.json")
            self.assertEqual(len(validated_activity(published)), ACTIVITY_LIMIT)
            candidate = out / "README.md"
            content = candidate.read_bytes()
            hidden = commit_url(LOGIN, "new-project", sha_for(2)).encode()
            self.assertNotIn(hidden, content)
            candidate.write_bytes(content.replace(b"**Activity links**", b"**Activity links**\n\n[Hidden](" + hidden + b")"))
            with self.assertRaises(ValueError):
                renderer.validate_publication(out, readme)

    def test_publication_keeps_activity_from_repository_outside_five_project_dashboard(self):
        excluded = "outside-dashboard"
        data = snapshot([project(f"visible-{i}", pushed="2026-12-22T12:00:00Z") for i in range(5)]
                        + [project(excluded, pushed="2026-12-20T12:00:00Z")])
        data["development_activity"] = {"schema_version": 1, "status": "complete",
                                        "observed_at": "2026-12-24T12:00:05Z",
                                        "items": [commit_event(excluded, 1, timestamp="2026-12-19T12:00:00Z")]}
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "source.json"
            source.write_text(json.dumps(data), encoding="utf-8")
            readme = root / "source.md"
            readme.write_bytes(README)
            out = root / "publication"
            run = subprocess.run([sys.executable, "-B", str(renderer.ROOT / "scripts/render_profile_stats.py"),
                                  "--input", str(source), "--output-dir", str(out), "--readme", str(readme),
                                  "--publication"], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            renderer.validate_publication(out, readme)
            published = renderer.read_snapshot(out / "profile-stats.json")
            self.assertEqual(published["public_code_project_count"], 6)
            self.assertEqual(len(published["projects"]["items"]), 6)
            self.assertEqual(published["language_bytes"], {"Python": 600})
            self.assertNotIn(excluded.encode(), (out / renderer.DASHBOARD_CARD).read_bytes())
            self.assertIn(excluded.encode(), (out / renderer.ACTIVITY_CARD).read_bytes())
            candidate = out / "README.md"
            content = candidate.read_bytes()
            project_block, activity_block = content.split(b"<!-- END GENERATED PROJECT LINKS -->")
            self.assertNotIn(excluded.encode(), project_block)
            self.assertIn(commit_url(LOGIN, excluded, sha_for(1)).encode(), activity_block)
            forged_link = f"[{excluded}](https://github.com/{LOGIN}/{excluded}) ".encode()
            candidate.write_bytes(content.replace(b"[View all public repositories]", forged_link + b"[View all public repositories]"))
            with self.assertRaises(ValueError):
                renderer.validate_publication(out, readme)

    def test_snapshot_rejects_malformed_unattributed_and_duplicate_events(self):
        data = activity_snapshot([commit_event("new-project", 1), release_event("new-project", 1)])
        self.assertEqual(len(validated_activity(data)), 2)
        for change in (
            lambda items: items[0].update(author_login="another-user"),
            lambda items: items[0].update(author_type="Bot"),
            lambda items: items[0].update(sha="abcd"),
            lambda items: items[0].update(repository=LOGIN),
            lambda items: items[0].update(url="https://example.invalid/commit"),
            lambda items: items[0].update(message="two\nlines"),
            lambda items: items[0].update(timestamp="2027-01-01T00:00:00Z"),
            lambda items: items.append(deepcopy(items[0])),
            lambda items: items.reverse(),
        ):
            with self.subTest(change=change):
                invalid = deepcopy(data)
                change(invalid["development_activity"]["items"])
                with self.assertRaises(ValueError):
                    validated_activity(invalid)

    def test_rendered_activity_contains_authentic_types_metadata_and_aligned_animation(self):
        message = "README <script> documentation " + "long message " * 40
        data = activity_snapshot([commit_event("new-project", 1, message=message), release_event("new-project", 1)])
        source = renderer.development_activity_card(data)
        renderer.validate_activity_svg(source)
        root = ET.fromstring(source)
        text = [t.text for t in root.iter(renderer.SVG + "text")]
        self.assertIn("Commit", text)
        self.assertIn("Release", text)
        self.assertIn("Stable release v1.0.0", text)
        self.assertIn(f"Author {LOGIN} · SHA {sha_for(1)[:12]}", text)
        self.assertIn("Committer 2026-12-23 12:00:00 UTC", text)
        self.assertIn("Published 2026-12-21 12:00:00 UTC", text)
        self.assertEqual(root.find(f"{renderer.SVG}text[@font-size='14.3']").get("font-weight"), "500")
        rows = [g for g in root.findall(renderer.SVG + "g") if (g.get("id") or "").startswith("activity-row-")]
        self.assertEqual(len(rows), 2)
        tops = [int(row.find(renderer.SVG + "text").get("y")) - 18 for row in rows]
        for index, row in enumerate(rows):
            top = tops[index]
            bottom = tops[index + 1] - 8 if index + 1 < len(rows) else int(root.get("height")) - 20
            for label in row.findall(renderer.SVG + "text"):
                size = float(label.get("font-size"))
                width = sum(renderer.project_character_width(c) for c in label.text) * size
                x = int(label.get("x"))
                self.assertTrue(top + size <= int(label.get("y")) < bottom)
                if label.get("text-anchor") == "end":
                    self.assertGreaterEqual(x - width, 72)
                else:
                    self.assertLessEqual(x + width, 636)
            self.assertGreaterEqual(len(row.findall(f"{renderer.SVG}text[@x='138'][@font-size='9.5'][@font-weight='400']")), 2)
            self.assertTrue(row.findall(f"{renderer.SVG}text[@x='72'][@font-size='9.5'][@font-weight='600']"))
            self.assertTrue(row.findall(f"{renderer.SVG}text[@font-size='9'][@font-weight='400']"))
        self.assertNotIn("<script>", source)
        self.assertIn("&lt;script&gt;", source)
        self.assertIn("prefers-reduced-motion: reduce", source)
        self.assertGreater(int(root.get("height")), int(ET.fromstring(renderer.development_activity_card(None)).get("height")))
        layer = root.find(f"{renderer.SVG}g[@id='profile-circuit-motion']")
        static = root.find(f"{renderer.SVG}g[@clip-path='url(#profile-texture-clip)']")
        paths = {p.get("d") for p in static.iter(renderer.SVG + "path")}
        nodes = {(c.get("cx"), c.get("cy")) for c in static.iter(renderer.SVG + "circle")}
        for particle, endpoint in layer:
            motion = particle.find(renderer.SVG + "animateMotion")
            self.assertIn(motion.get("path"), paths)
            point = tuple(motion.get("path").rsplit("L", 1)[1].split())
            self.assertIn(point, nodes)
            self.assertEqual(endpoint.get("transform"), f"translate({' '.join(point)})")
            opacity = endpoint.find(renderer.SVG + "animate")
            self.assertEqual(opacity.get("begin"), motion.get("begin"))
            self.assertEqual(opacity.get("dur"), motion.get("dur"))
            self.assertEqual(opacity.get("keyTimes").split(";")[1], motion.get("keyTimes").split(";")[1])

    def test_timeline_signal_and_node_reactions_share_the_review_clock(self):
        events = [commit_event("new-project", 1), release_event("new-project", 1)]
        data = activity_snapshot(events)
        source = renderer.development_activity_card(data)
        self.assertEqual(source, renderer.development_activity_card(data))
        root = ET.fromstring(source)
        svg = renderer.SVG
        rail = root.find(f"{svg}path[@id='activity-timeline-rail']")
        timeline = root.find(f"{svg}g[@id='activity-timeline-motion']")
        self.assertEqual(timeline.get("class"), "motion")
        self.assertEqual(timeline.get("aria-hidden"), "true")
        signal = timeline.find(f"{svg}g[@id='activity-timeline-signal']")
        motion = signal.find(svg + "animateMotion")
        self.assertEqual(motion.get("path"), rail.get("d"))
        self.assertEqual(motion.get("dur"), signal.find(svg + "animate").get("dur"))
        for index, event in enumerate(displayed_activity(validated_activity(data)), 1):
            node = root.find(f".//{svg}g[@id='activity-node-{index}']")
            self.assertIsNotNone(node)
            self.assertEqual(node.find(svg + "path") is not None, event["kind"] == "release")
            position = node.findall(svg + "circle")[-1].get("cy")
            pulse = timeline.find(f"{svg}g[@id='activity-timeline-pulse-{index}']")
            self.assertEqual(pulse.get("transform"), f"translate(48 {position})")
            if event["kind"] == "release":
                self.assertEqual([path.get("d") for path in pulse.findall(svg + "path")],
                                 ["M0 -10.24L10.24 0L0 10.24L-10.24 0Z", "M0 -8.83L8.83 0L0 8.83L-8.83 0Z"])
                self.assertEqual([circle.get("r") for circle in pulse.findall(svg + "circle")], ["2"])
            else:
                self.assertEqual(pulse.findall(svg + "path"), [])
                self.assertEqual([circle.get("r") for circle in pulse.findall(svg + "circle")], ["8", "7", "2"])
            animation = pulse.find(svg + "animate")
            self.assertEqual(animation.get("dur"), motion.get("dur"))
            if index > 1:
                # The signal reaches the second node at the first keyframe
                # whose path fraction is one. The pulse begins there.
                times = motion.get("keyTimes").split(";")
                arrival = times[motion.get("keyPoints").split(";").index("1")]
                self.assertEqual(animation.get("keyTimes").split(";")[1], arrival)

    def test_long_summary_is_bounded_and_full_message_remains_accessible(self):
        message = "Readable long commit description " * 50
        event = commit_event("new-project", 1, message=message)
        root = ET.fromstring(renderer.development_activity_card(activity_snapshot([event])))
        row = root.find(f"{renderer.SVG}g[@id='activity-row-1']")
        summaries = [text.text for text in row.findall(f"{renderer.SVG}text[@x='138'][@font-size='9.5']")[1:]]
        self.assertEqual(len(summaries), 2)
        self.assertTrue(summaries[-1].endswith("…"))
        self.assertIn(message, root.findtext(renderer.SVG + "desc"))
        self.assertIn(event["url"].encode(), replace_activity_links(README, [event]))
        self.assertIsNone(root.find(f"{renderer.SVG}path[@id='activity-timeline-rail']"))
        self.assertIsNotNone(root.find(f".//{renderer.SVG}g[@id='activity-timeline-pulse-1']"))

    def test_empty_and_unavailable_activity_have_no_event_timeline(self):
        for data in (None, activity_snapshot([])):
            source = renderer.development_activity_card(data)
            renderer.validate_activity_svg(source)
            root = ET.fromstring(source)
            self.assertIsNone(root.find(f"{renderer.SVG}g[@id='activity-timeline-motion']"))
            self.assertIsNone(root.find(f"{renderer.SVG}path[@id='activity-timeline-rail']"))
            self.assertFalse(any((node.get("id") or "").startswith("activity-row-")
                                 for node in root.iter()))

    def test_generation_and_publication_keep_previous_activity_on_failure(self):
        data = activity_snapshot([commit_event("new-project", 1), release_event("new-project", 1)])
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source_readme = root / "README-source.md"
            source_readme.write_bytes(README)
            out = root / "generated"
            out.mkdir()
            path = out / "profile-stats.json"

            def run():
                path.write_text(json.dumps(data), encoding="utf-8")
                result = subprocess.run([sys.executable, "-B", str(renderer.ROOT / "scripts/render_profile_stats.py"),
                                         "--input", str(path), "--output-dir", str(out), "--readme", str(source_readme)],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)

            run()
            renderer.validate_project_publication(out, source_readme)
            card = out / renderer.ACTIVITY_CARD
            prior = card.read_bytes()
            candidate = out / "README.md"
            links = candidate.read_bytes()
            expected = replace_activity_links(replace_project_links(README, validated_projects(data), login=LOGIN), validated_activity(data))
            self.assertEqual(links, expected)
            self.assertIn(commit_url(LOGIN, "new-project", sha_for(1)).encode(), links)
            self.assertTrue(links.endswith(b"<!-- END GENERATED ACTIVITY LINKS -->\r\nOutside after\n"))
            card.write_text(renderer.development_activity_card(None), encoding="utf-8", newline="\n")
            with self.assertRaises(ValueError):
                renderer.validate_project_publication(out, source_readme)
            card.write_bytes(prior)
            candidate.write_bytes(links.replace(b"Between blocks", b"Tampered outside"))
            with self.assertRaises(ValueError):
                renderer.validate_project_publication(out, source_readme)
            source_readme.write_bytes(links)
            data["development_activity"] = {"schema_version": 1, "status": "unavailable"}
            run()
            self.assertEqual(card.read_bytes(), prior)
            self.assertEqual(candidate.read_bytes(), links)
            del data["development_activity"]  # Older snapshots also preserve activity.
            run()
            self.assertEqual(card.read_bytes(), prior)
            self.assertEqual(candidate.read_bytes(), links)
            out = root / "fresh"
            out.mkdir()
            path = out / "profile-stats.json"
            run()
            self.assertFalse((out / renderer.ACTIVITY_CARD).exists())
            renderer.validate_project_publication(out, source_readme)

    def test_workflow_explicitly_publishes_only_validated_activity_artifact(self):
        workflow = (renderer.ROOT / ".github/workflows/profile-statistics.yml").read_text(encoding="utf-8")
        self.assertIn("${{ runner.temp }}/profile-stats/live-development-activity.svg", workflow)
        self.assertIn('validate_publication(cards_dir, Path("README.md"))', workflow)
        self.assertIn('cards+=(assets/live-development-activity.svg)', workflow)


if __name__ == "__main__":
    unittest.main()
