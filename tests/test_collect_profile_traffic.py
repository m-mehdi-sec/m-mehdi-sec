"""Traffic collection checks with synthetic API responses."""

from contextlib import redirect_stderr
from datetime import datetime, timedelta, timezone
from email.message import Message
from io import BytesIO, StringIO
import json
from pathlib import Path
import ssl
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
import xml.etree.ElementTree as ET

from scripts import collect_profile_stats as collector
from scripts import render_profile_stats as renderer


NOW = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
FIRST_DAY = "2026-11-28T00:00:00Z"
LAST_DAY = "2026-12-11T00:00:00Z"
TOKEN = "mock-traffic-secret"


def traffic_response(metric, *days, uniques):
    return {
        "count": sum(count for _, count, _ in days),
        "uniques": uniques,
        metric: [
            {"timestamp": date, "count": count, "uniques": unique}
            for date, count, unique in days
        ],
    }


def denied(path, status=403, rate_limited=False):
    return collector.GitHubHTTPError(path, status, rate_limited=rate_limited)


class TrafficTests(unittest.TestCase):
    def test_documented_fifteen_bucket_response_preserves_totals_and_chart_dates(self):
        # GitHub's documented REST examples span October 10 through October 24.
        views = [440, 1308, 1486, 1170, 868, 495, 524, 1263, 1402, 1394, 1492, 1153, 566, 675, 614]
        visitors = [143, 414, 452, 401, 266, 157, 175, 412, 417, 424, 448, 332, 168, 184, 237]
        clones = [2, 17, 21, 8, 5, 2, 8, 26, 19, 19, 19, 9, 5, 6, 7]
        cloners = [1, 16, 15, 7, 5, 2, 7, 15, 17, 14, 15, 7, 5, 5, 5]
        dates = [f"2016-10-{day}T00:00:00Z" for day in range(10, 25)]
        responses = [
            traffic_response("views", *zip(dates, views, visitors), uniques=3782),
            traffic_response("clones", *zip(dates, clones, cloners), uniques=128),
        ]
        with patch.object(collector, "fetch", side_effect=responses):
            result = collector.repository_traffic(
                [{"name": "alpha"}], TOKEN, datetime(2016, 10, 24, 12, tzinfo=timezone.utc),
            )
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["window_start"], dates[0])
        self.assertEqual(result["window_end_exclusive"], "2016-10-25T00:00:00Z")
        self.assertEqual(result["totals"], {
            "views": 14850, "clones": 173,
            "summed_repository_unique_visitors": 3782, "summed_repository_unique_cloners": 128,
        })
        self.assertEqual(result["daily"], [
            {"date": timestamp[:10], "views": view_count, "clones": clone_count}
            for timestamp, view_count, clone_count in zip(dates, views, clones)
        ])
        card = renderer.repository_traffic_card({"repository_traffic": result})
        renderer.validate_svg(card, size=renderer.TRAFFIC_SIZE)
        lines = list(ET.fromstring(card).iter(renderer.SVG + "polyline"))
        self.assertEqual(len(lines), 4)  # Both metrics in the still and animated chart.
        self.assertTrue(all(len(line.get("points").split()) == 15 for line in lines))
        for label in ("15 UTC dates", ">Oct 10<", ">Oct 24<", ">14,850<", ">3,782<", ">173<", ">128<"):
            self.assertIn(label, card)

    def test_one_series_can_supply_the_earliest_bucket(self):
        earlier = "2026-11-27T00:00:00Z"
        responses = [
            traffic_response("views", (LAST_DAY, 2, 1), uniques=1),
            traffic_response("clones", (earlier, 3, 2), uniques=2),
        ]
        with patch.object(collector, "fetch", side_effect=responses):
            result = collector.repository_traffic([{"name": "alpha"}], TOKEN, NOW)
        self.assertEqual(result["window_start"], earlier)
        self.assertEqual(result["daily"][0], {"date": "2026-11-27", "views": 0, "clones": 3})

    def test_live_lagged_window_and_fresh_window_keep_all_reported_buckets(self):
        # Match the dates observed on the two live repositories, using synthetic counts.
        lagged_dates = [collector.utc_string(NOW.replace(hour=0) - timedelta(days=offset))
                        for offset in range(15, 1, -1)]
        fresh_dates = [collector.utc_string(NOW.replace(hour=0) - timedelta(days=offset))
                       for offset in range(13, -1, -1)]
        lagged = [traffic_response(metric, *((d, 2, 1) for d in lagged_dates), uniques=2)
                  for metric in ("views", "clones")]
        fresh = [traffic_response(metric, *((d, 3, 2) for d in fresh_dates), uniques=3)
                 for metric in ("views", "clones")]
        with patch.object(collector, "fetch", side_effect=lagged):
            stale = collector.repository_traffic([{"name": "lagged"}], TOKEN, NOW)
        self.assertEqual(stale["window_start"], "2026-11-26T00:00:00Z")
        self.assertEqual(stale["window_end_exclusive"], "2026-12-10T00:00:00Z")
        self.assertEqual(len(stale["daily"]), 14)

        with patch.object(collector, "fetch", side_effect=lagged + fresh):
            mixed = collector.repository_traffic([{"name": "lagged"}, {"name": "fresh"}], TOKEN, NOW)
        self.assertEqual(mixed["window_start"], stale["window_start"])
        self.assertEqual(mixed["window_end_exclusive"], "2026-12-12T00:00:00Z")
        self.assertEqual(len(mixed["daily"]), 16)
        self.assertEqual([row["views"] for row in mixed["daily"]], [2] * 2 + [5] * 12 + [3] * 2)
        self.assertEqual(mixed["totals"], {
            "views": 70, "clones": 70,
            "summed_repository_unique_visitors": 5, "summed_repository_unique_cloners": 5,
        })
        card = renderer.repository_traffic_card({"repository_traffic": mixed})
        renderer.validate_svg(card, size=renderer.TRAFFIC_SIZE)
        for label in ("16 UTC dates", ">Nov 26<", ">Dec 11<"):
            self.assertIn(label, card)

    def test_date_diagnostics_show_expected_bounds_without_echoing_untrusted_values(self):
        earliest = "2026-11-24T00:00:00Z"
        cases = (
            (("2026-11-23T00:00:00Z",), "2026-11-23T00:00:00Z"),
            ((LAST_DAY, LAST_DAY), LAST_DAY),
            ((TOKEN,), "<invalid timestamp>"),
        )
        for timestamps, expected in cases:
            response = traffic_response("views", *((d, 1, 1) for d in timestamps), uniques=1)
            with self.subTest(expected=expected), patch.object(collector, "fetch", return_value=response):
                with self.assertRaises(collector.CollectionError) as error:
                    collector.repository_traffic([{"name": "alpha"}], TOKEN, NOW)
            self.assertIn(f"traffic date {expected}", str(error.exception))
            self.assertIn(f"from {earliest} through {LAST_DAY}", str(error.exception))
            self.assertNotIn(TOKEN, str(error.exception))

        # Both endpoints of this sparse response are inside the permitted envelope.
        overwide = traffic_response("views", ("2026-11-25T00:00:00Z", 1, 1),
                                    ("2026-12-10T00:00:00Z", 1, 1), uniques=1)
        with patch.object(collector, "fetch", return_value=overwide):
            with self.assertRaisesRegex(collector.CollectionError, "span more than 15 UTC buckets"):
                collector.repository_traffic([{"name": "alpha"}], TOKEN, NOW)

    def test_december_twelve_delayed_response_stays_valid_across_utc_midnight(self):
        run_day = datetime(2026, 12, 12, tzinfo=timezone.utc)
        start = datetime(2026, 11, 26, tzinfo=timezone.utc)
        dates = [collector.utc_string(start + timedelta(days=index)) for index in range(14)]
        responses = [
            traffic_response(metric, *((date, 2, 1) for date in dates), uniques=3)
            for metric in ("views", "clones")
        ]
        snapshots = []
        for now in (run_day - timedelta(seconds=1), run_day + timedelta(minutes=5)):
            with patch.object(collector, "fetch", side_effect=responses):
                snapshots.append(collector.repository_traffic([{"name": "lagged"}], TOKEN, now))
        self.assertEqual(snapshots[0], snapshots[1])
        self.assertEqual(snapshots[1]["window_start"], dates[0])
        self.assertEqual(snapshots[1]["window_end_exclusive"], "2026-12-10T00:00:00Z")
        self.assertEqual(snapshots[1]["totals"]["summed_repository_unique_visitors"], 3)

    def test_renderer_keeps_all_eighteen_dates_in_mixed_reporting_windows(self):
        run_day = datetime(2026, 12, 12, tzinfo=timezone.utc)
        dates = [collector.utc_string(run_day - timedelta(days=offset)) for offset in range(17, -1, -1)]
        responses = [
            traffic_response(metric, *((date, 2, 1) for date in window), uniques=3)
            for window in (dates[:15], dates[-15:])
            for metric in ("views", "clones")
        ]
        with patch.object(collector, "fetch", side_effect=responses):
            snapshot = collector.repository_traffic([{"name": "lagged"}, {"name": "fresh"}], TOKEN, run_day)
        self.assertEqual([row["date"] for row in snapshot["daily"]], [date[:10] for date in dates])
        self.assertEqual(snapshot["totals"]["views"], 60)
        self.assertEqual(snapshot["totals"]["summed_repository_unique_visitors"], 6)
        source = renderer.repository_traffic_card({"repository_traffic": snapshot})
        renderer.validate_svg(source, size=renderer.TRAFFIC_SIZE)
        lines = list(ET.fromstring(source).iter(renderer.SVG + "polyline"))
        self.assertEqual(len(lines), 4)
        self.assertTrue(all(len(line.get("points").split()) == 18 for line in lines))

    def test_partial_coverage_and_daily_totals_use_the_same_repositories(self):
        names = [{"name": name} for name in ("alpha", "beta", "missing")]
        responses = [
            traffic_response("views", (FIRST_DAY, 5, 3), (LAST_DAY, 4, 3), uniques=4),
            traffic_response("clones", (LAST_DAY, 5, 3), uniques=3),
            traffic_response("views", (LAST_DAY, 2, 1), uniques=1),
            traffic_response("clones", uniques=0),
            traffic_response("views", (LAST_DAY, 100, 50), uniques=50),
            denied("/repos/m-mehdi-sec/missing/traffic/clones?per=day"),
        ]
        with patch.object(collector, "fetch", side_effect=responses) as fetch:
            result = collector.repository_traffic(names, TOKEN, NOW)

        self.assertEqual(fetch.call_count, 6)
        fetch.assert_any_call("/repos/m-mehdi-sec/alpha/traffic/views?per=day", token=TOKEN)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["covered_repository_count"], 2)
        self.assertEqual(result["public_repository_count"], 3)
        self.assertEqual(result["excluded_repositories"], [
            {"repository": "missing", "http_status": 403, "reason": "access_denied"},
        ])
        self.assertEqual(result["totals"], {
            "views": 11, "clones": 5,
            "summed_repository_unique_visitors": 5, "summed_repository_unique_cloners": 3,
        })
        self.assertEqual(len(result["daily"]), 14)
        self.assertEqual(result["daily"][0], {"date": "2026-11-28", "views": 5, "clones": 0})
        self.assertEqual(result["daily"][1], {"date": "2026-11-29", "views": 0, "clones": 0})
        self.assertEqual(result["daily"][-1], {"date": "2026-12-11", "views": 6, "clones": 5})
        self.assertNotIn(TOKEN, json.dumps(result))

    def test_no_access_returns_null_instead_of_zero(self):
        with patch.object(collector, "fetch", side_effect=denied("/traffic/views", 404)):
            result = collector.repository_traffic([{"name": "missing"}], TOKEN, NOW)
        self.assertEqual(result["status"], "unavailable")
        self.assertIsNone(result["totals"])
        self.assertIsNone(result["daily"])
        self.assertEqual(result["excluded_repositories"][0]["reason"], "access_or_not_found")

    def test_invalid_breakdowns_are_rejected(self):
        valid = traffic_response("views", (LAST_DAY, 4, 3), uniques=3)
        for invalid in (
            valid | {"count": 5},
            valid | {"views": valid["views"] * 2},
            valid | {"views": [valid["views"][0] | {"timestamp": "2026-12-12T00:00:00Z"}]},
            valid | {"uniques": 5},
            {"count": 0, "uniques": 0},
        ):
            with self.subTest(response=invalid), patch.object(collector, "fetch", return_value=invalid):
                with self.assertRaises(collector.CollectionError):
                    collector.repository_traffic([{"name": "alpha"}], TOKEN, NOW)

    def test_authenticated_rest_and_rate_limit_errors_do_not_leak_the_body(self):
        path = "/repos/m-mehdi-sec/alpha/traffic/views?per=day"
        headers = Message()
        headers["Retry-After"] = "121"
        error = HTTPError(collector.API_URL + path, 403, TOKEN, headers, BytesIO(TOKEN.encode()))
        with patch.object(collector.OPENER, "open", side_effect=error) as request:
            with self.assertRaises(collector.GitHubHTTPError) as raised:
                collector.repository_traffic([{"name": "alpha"}, {"name": "beta"}], TOKEN, NOW)
        self.assertTrue(raised.exception.rate_limited)
        self.assertNotIn(TOKEN, str(raised.exception))
        request.assert_called_once()
        sent = request.call_args.args[0]
        self.assertEqual(sent.get_method(), "GET")
        self.assertEqual(sent.get_header("Authorization"), f"Bearer {TOKEN}")

    def test_auth_failure_preserves_base_snapshot(self):
        with (
            patch.object(collector, "contributions", return_value={"total": 42}),
            patch.object(collector, "public_repositories", return_value=(1, [{"name": "alpha"}])),
            patch.object(collector, "project_languages", return_value=(1, {"Python": 10})),
            patch.object(collector, "fetch", return_value="Python:\n  type: programming\n"),
            patch.object(collector, "repository_traffic", side_effect=denied("/traffic/views", 401)),
            redirect_stderr(StringIO()) as log,
        ):
            snapshot = collector.collect("mock-stats-token", TOKEN)
        self.assertEqual(snapshot["contributions"], {"total": 42})
        self.assertEqual(snapshot["language_total_bytes"], 10)
        self.assertEqual(snapshot["repository_traffic"]["status"], "unavailable")
        self.assertIn("HTTP 401", log.getvalue())
        self.assertNotIn(TOKEN, log.getvalue())

    def test_network_and_tls_read_failures_allow_card_refresh_and_traffic_retention(self):
        class InterruptedResponse(BytesIO):
            def read(self, *args):
                raise ssl.SSLError(TOKEN)

        for responses in ([OSError(TOKEN)] * 3, [InterruptedResponse() for _ in range(3)]):
            with self.subTest(failure=type(responses[0]).__name__), TemporaryDirectory() as temp:
                root = Path(temp)
                now = collector.utc_string(NOW)
                contributions = {"total": 42, "from": "2025-12-12T00:00:00Z", "to": now}
                with (
                    patch.object(collector, "datetime", wraps=datetime) as clock,
                    patch.object(collector, "contributions", return_value=contributions),
                    patch.object(collector, "public_repositories", return_value=(1, [{"name": "alpha"}])),
                    patch.object(collector, "project_languages", return_value=(1, {"Python": 10})),
                    patch.object(collector.OPENER, "open",
                                 side_effect=[BytesIO(b"Python:\n  type: programming\n"), *responses]) as open_url,
                    patch.object(collector.clock, "sleep"),
                    redirect_stderr(StringIO()) as log,
                ):
                    clock.now.return_value = NOW
                    result = collector.collect("mock-stats-token", TOKEN)
                self.assertEqual(open_url.call_count, 4)
                self.assertEqual(result["repository_traffic"]["status"], "unavailable")
                self.assertIn("Could not complete the request", log.getvalue())
                self.assertNotIn(TOKEN, log.getvalue())
                self.assertNotIn(TOKEN, json.dumps(result))

                with patch.object(collector, "fetch", side_effect=[
                    traffic_response(metric, uniques=0) for metric in ("views", "clones")
                ]):
                    previous = dict(result, repository_traffic=collector.repository_traffic(
                        [{"name": "alpha"}], TOKEN, NOW,
                    ))
                retained = renderer.repository_traffic_card(previous).encode()
                (root / renderer.TRAFFIC_CARD).write_bytes(retained)
                snapshot_path = root / "snapshot.json"
                collector.write_snapshot(snapshot_path, result)
                subprocess.run(
                    [sys.executable, str(renderer.ROOT / "scripts" / "render_profile_stats.py"),
                     "--input", str(snapshot_path), "--output-dir", str(root)],
                    capture_output=True, text=True, check=True,
                )
                self.assertEqual((root / renderer.TRAFFIC_CARD).read_bytes(), retained)
                for name, card in zip(renderer.CARD_NAMES, (renderer.github_card, renderer.languages_card)):
                    self.assertEqual((root / name).read_bytes(), card(result).encode())

    def test_secondary_rate_limit_without_headers_retries_instead_of_excluding(self):
        body = BytesIO(b'{"message":"You have exceeded a secondary rate limit."}')
        limit = HTTPError(collector.API_URL, 403, "Forbidden", Message(), body)
        views = BytesIO(json.dumps(traffic_response("views", uniques=0)).encode())
        clones = BytesIO(json.dumps(traffic_response("clones", uniques=0)).encode())
        with (
            patch.object(collector.OPENER, "open", side_effect=[limit, views, clones]),
            patch.object(collector.clock, "sleep") as sleep,
        ):
            result = collector.repository_traffic([{"name": "alpha"}], TOKEN, NOW)
        sleep.assert_called_once_with(60)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["covered_repository_count"], 1)
        self.assertEqual(result["totals"]["views"], 0)
        self.assertEqual(result["totals"]["clones"], 0)
