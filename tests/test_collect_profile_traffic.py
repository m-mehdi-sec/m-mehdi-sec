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

from scripts import collect_profile_stats as collector
from scripts import render_profile_stats as renderer


NOW = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
FIRST_DAY = "2026-11-28T00:00:00Z"
LAST_DAY = "2026-12-11T00:00:00Z"
TOKEN = "mock-traffic-secret"
PUBLIC_REPO = {"name": "alpha", "id": 101, "owner": {"login": collector.LOGIN, "id": 1},
               "visibility": "public", "private": False, "fork": False, "archived": False, "disabled": False}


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
        totals, chart_dates, series, scope, delayed, provisional = renderer.traffic_data(
            result, datetime(2016, 10, 24).date(),
        )
        self.assertEqual(totals, {
            "views": 14850, "clones": 173,
            "summed_repository_unique_visitors": 3782, "summed_repository_unique_cloners": 128,
        })
        self.assertEqual([day.isoformat() for day in chart_dates], [d[:10] for d in dates])
        self.assertEqual(list(series["views"].values()), views)
        self.assertEqual(list(series["clones"].values()), clones)
        self.assertEqual(scope, "Totals share reported dates")
        self.assertFalse(delayed)
        self.assertTrue(provisional)

    def test_identical_source_window_never_regresses_across_midnight(self):
        dates = [collector.utc_string(NOW - timedelta(days=offset)).split("T")[0] + "T00:00:00Z"
                 for offset in range(13, -1, -1)]
        responses = [traffic_response(metric, *((day, 2, 1) for day in dates), uniques=3)
                     for metric in ("views", "clones")]
        results = []
        for day in (12, 13):
            result = self.collect_reports(("alpha",), responses, now=NOW.replace(day=day, hour=0))
            results.append(result)
            card = renderer.repository_traffic_card({"repository_traffic": result})
            self.assertIn("Reported Nov 28\u2013Dec 11, 2026 UTC", card)
            self.assertNotIn(">Dec 12</text>", card)
        self.assertEqual(results[0]["repositories"], results[1]["repositories"])

    def test_mixed_and_mismatched_windows_only_plot_shared_buckets_per_metric(self):
        days = [f"2026-12-{day:02d}T00:00:00Z" for day in range(8, 12)]
        responses = [
            traffic_response("views", (days[0], 5, 2), (days[1], 0, 0), (days[2], 2, 1), uniques=2),
            traffic_response("clones", (days[1], 5, 1), (days[3], 3, 1), uniques=1),
            traffic_response("views", (days[1], 0, 0), (days[2], 3, 2), (days[3], 4, 1), uniques=2),
            traffic_response("clones", (days[2], 2, 1), (days[3], 1, 1), uniques=1),
        ]
        result = self.collect_reports(("alpha", "beta"), responses)
        totals, dates, series, scope, _, _ = renderer.traffic_data(result, NOW.date())
        self.assertEqual([day.day for day in dates], [8, 9, 10, 11])
        self.assertEqual({day.day: count for day, count in series["views"].items()}, {9: 0, 10: 5})
        self.assertEqual({day.day: count for day, count in series["clones"].items()}, {11: 4})
        self.assertEqual(totals, {
            "views": 14, "clones": 11,
            "summed_repository_unique_visitors": 4, "summed_repository_unique_cloners": 2,
        })
        self.assertEqual(scope, "Totals sum varying windows")

    def test_three_day_latest_bucket_is_accepted_and_four_day_bucket_is_excluded(self):
        responses = [
            traffic_response("views", ("2026-11-24T00:00:00Z", 1, 1),
                             ("2026-12-08T00:00:00Z", 1, 1), uniques=1),
            traffic_response("clones", (LAST_DAY, 1, 1), uniques=1),
            traffic_response("views", ("2026-12-07T00:00:00Z", 1, 1), uniques=1),
            traffic_response("clones", (LAST_DAY, 1, 1), uniques=1),
            traffic_response("views", (LAST_DAY, 100, 50), uniques=50),
            denied("/traffic/clones"),
        ]
        result = self.collect_reports(("lagged", "stale", "inaccessible"), responses)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["covered_repository_count"], 1)
        self.assertEqual(result["repositories"][1]["issues"], {
            "views": {"reason": "stale", "latest_date": "2026-12-07"},
        })
        self.assertEqual(result["repositories"][2]["issues"]["clones"], {
            "reason": "access_denied", "http_status": 403,
        })
        totals, dates, _, _, delayed, provisional = renderer.traffic_data(result, NOW.date())
        self.assertEqual((dates[0].isoformat(), len(dates)), ("2026-11-24", 18))
        self.assertEqual(totals["views"], 2)
        self.assertTrue(delayed)
        self.assertTrue(provisional)
        card = renderer.repository_traffic_card({"repository_traffic": result})
        self.assertIn("1 of 3 public repos covered", card)
        self.assertIn("Delayed at collection \u00b7 Provisional at collection", card)

    def test_empty_window_preserves_zero_totals_without_inventing_dates(self):
        result = self.collect_reports(("alpha",), [
            traffic_response("views", uniques=0),
            traffic_response("clones", (LAST_DAY, 0, 0), uniques=0),
        ])
        self.assertEqual(result["status"], "unavailable")
        report = result["repositories"][0]
        self.assertEqual(report["views"], {"count": 0, "uniques": 0, "daily": {}})
        self.assertEqual(report["clones"]["daily"], {"2026-12-11": 0})
        self.assertEqual(report["issues"], {"views": {"reason": "no_observations", "latest_date": None}})
        self.assertIn("Traffic data unavailable", renderer.repository_traffic_card({"repository_traffic": result}))

    def test_valid_source_correction_can_lower_totals_and_remove_latest_bucket(self):
        earlier = ("2026-12-10T00:00:00Z", 2, 1)
        newest = (LAST_DAY, 4, 2)
        original = self.collect_reports(("alpha",), [
            traffic_response(metric, earlier, newest, uniques=2) for metric in ("views", "clones")
        ])
        corrected = self.collect_reports(("alpha",), [
            traffic_response(metric, earlier, uniques=1) for metric in ("views", "clones")
        ])
        for report, total, last in ((original, 6, 11), (corrected, 2, 10)):
            data = renderer.traffic_data(report, NOW.date())
            self.assertEqual(data[0]["views"], total)
            self.assertEqual(data[1][-1].day, last)
            card = renderer.repository_traffic_card({"repository_traffic": report})
            self.assertIn(f"views: {total}", card)
            self.assertIn(f"Dec {last}, 2026 UTC", card)

    def test_invalid_breakdowns_are_excluded_and_diagnostics_are_safe(self):
        valid = traffic_response("views", (LAST_DAY, 4, 3), uniques=3)
        for invalid, detail in (
            (valid | {"count": 5}, "Inconsistent traffic totals"),
            (valid | {"views": valid["views"] * 2}, "Duplicate or future traffic date"),
            (traffic_response("views", ("2026-12-12T00:00:00Z", 1, 1), uniques=1), "future traffic date"),
            (traffic_response("views", (TOKEN, 1, 1), uniques=1), "Invalid UTC midnight"),
            (traffic_response("views", ("2026-02-31T00:00:00Z", 1, 1), uniques=1), "Invalid UTC midnight"),
            (traffic_response("views", ("2026-11-25T00:00:00Z", 1, 1),
                              ("2026-12-10T00:00:00Z", 1, 1), uniques=1), "span more than 15"),
            (valid | {"uniques": 5}, "Inconsistent traffic totals"),
            ({"count": 0, "uniques": 0}, "Invalid daily traffic rows"),
        ):
            with self.subTest(detail=detail):
                result = self.collect_reports(("alpha",), [
                    invalid, traffic_response("clones", (LAST_DAY, 0, 0), uniques=0),
                ])
                self.assertEqual(result["status"], "unavailable")
                issue = result["repositories"][0]["issues"]["views"]
                self.assertIn(detail, issue["detail"])
                self.assertNotIn(TOKEN, json.dumps(result))

    def test_not_found_pair_is_unavailable(self):
        result = self.collect_reports(("missing",), [
            denied("/traffic/views", 404), traffic_response("clones", (LAST_DAY, 0, 0), uniques=0),
        ])
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["covered_repository_count"], 0)
        self.assertEqual(result["repositories"][0]["issues"]["views"]["reason"], "access_or_not_found")

    def test_rate_limit_keeps_completed_pair_and_stops_remaining_requests(self):
        result = self.collect_reports(("usable", "limited", "skipped"), [
            traffic_response("views", (LAST_DAY, 4, 2), uniques=2),
            traffic_response("clones", (LAST_DAY, 0, 0), uniques=0),
            denied("/traffic/views", 429, rate_limited=True),
        ])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["covered_repository_count"], 1)
        self.assertEqual(result["repositories"][2]["issues"], {
            "views": {"reason": "not_attempted"}, "clones": {"reason": "not_attempted"},
        })
        totals, _, _, _, _, _ = renderer.traffic_data(result, NOW.date())
        self.assertEqual(totals["views"], 4)

    def collect_reports(self, names, responses, now=NOW):
        with patch.object(collector, "fetch", side_effect=responses), redirect_stderr(StringIO()):
            return collector.repository_traffic([{"name": name} for name in names], TOKEN, now)

    def test_authenticated_rest_and_rate_limit_errors_do_not_leak_the_body(self):
        path = "/repos/m-mehdi-sec/alpha/traffic/views?per=day"
        headers = Message()
        headers["Retry-After"] = "121"
        error = HTTPError(collector.API_URL + path, 403, TOKEN, headers, BytesIO(TOKEN.encode()))
        with patch.object(collector.OPENER, "open", side_effect=error) as request, redirect_stderr(StringIO()) as log:
            result = collector.repository_traffic([{"name": "alpha"}, {"name": "beta"}], TOKEN, NOW)
        self.assertEqual(result["repositories"][0]["issues"]["views"]["reason"], "rate_limited")
        self.assertEqual(result["repositories"][1]["issues"]["views"]["reason"], "not_attempted")
        self.assertNotIn(TOKEN, log.getvalue())
        self.assertNotIn(TOKEN, json.dumps(result))
        request.assert_called_once()
        sent = request.call_args.args[0]
        self.assertEqual(sent.get_method(), "GET")
        self.assertEqual(sent.get_header("Authorization"), f"Bearer {TOKEN}")

    def test_auth_failure_preserves_base_snapshot(self):
        with (
            patch.object(collector, "contributions", return_value={"total": 42}),
            patch.object(collector, "public_repositories", return_value=(1, [PUBLIC_REPO])),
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

    def test_network_and_tls_read_failures_allow_card_refresh_and_traffic_unavailable(self):
        class InterruptedResponse(BytesIO):
            def read(self, *args):
                raise ssl.SSLError(TOKEN)

            read1 = read

        for responses in ([OSError(TOKEN)] * 6, [InterruptedResponse() for _ in range(6)]):
            with self.subTest(failure=type(responses[0]).__name__), TemporaryDirectory() as temp:
                root = Path(temp)
                now = collector.utc_string(NOW)
                contributions = {"total": 42, "from": "2025-12-12T00:00:00Z", "to": now}
                with (
                    patch.object(collector, "datetime", wraps=datetime) as clock,
                    patch.object(collector, "contributions", return_value=contributions),
                    patch.object(collector, "public_repositories", return_value=(1, [PUBLIC_REPO])),
                    patch.object(collector, "project_languages", return_value=(1, {"Python": 10})),
                    patch.object(collector.OPENER, "open",
                                 side_effect=[BytesIO(b"Python:\n  type: programming\n"), *responses]) as open_url,
                    patch.object(collector.clock, "sleep"),
                    redirect_stderr(StringIO()) as log,
                ):
                    clock.now.return_value = NOW
                    result = collector.collect("mock-stats-token", TOKEN)
                self.assertEqual(open_url.call_count, 7)
                self.assertEqual(result["repository_traffic"]["status"], "unavailable")
                self.assertIn("Could not complete the request", log.getvalue())
                self.assertNotIn(TOKEN, log.getvalue())
                self.assertNotIn(TOKEN, json.dumps(result))

                with patch.object(collector, "fetch", side_effect=[
                    traffic_response(metric, (LAST_DAY, 8, 2), uniques=2) for metric in ("views", "clones")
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
                new = (root / renderer.TRAFFIC_CARD).read_bytes()
                self.assertNotEqual(new, retained)
                self.assertIn(b"Traffic data unavailable", new)
                for name, card in zip(renderer.CARD_NAMES, (renderer.github_card, renderer.languages_card)):
                    self.assertEqual((root / name).read_bytes(), card(result).encode())

    def test_secondary_rate_limit_without_headers_retries_instead_of_excluding(self):
        body = BytesIO(b'{"message":"You have exceeded a secondary rate limit."}')
        limit = HTTPError(collector.API_URL, 403, "Forbidden", Message(), body)
        views = BytesIO(json.dumps(traffic_response("views", (LAST_DAY, 0, 0), uniques=0)).encode())
        clones = BytesIO(json.dumps(traffic_response("clones", (LAST_DAY, 0, 0), uniques=0)).encode())
        with (
            patch.object(collector.OPENER, "open", side_effect=[limit, views, clones]),
            patch.object(collector.clock, "sleep") as sleep,
        ):
            result = collector.repository_traffic([{"name": "alpha"}], TOKEN, NOW)
        sleep.assert_called_once_with(60)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["covered_repository_count"], 1)
        self.assertEqual(result["repositories"][0]["views"]["daily"], {"2026-12-11": 0})
        self.assertEqual(result["repositories"][0]["clones"]["daily"], {"2026-12-11": 0})
