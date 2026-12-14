"""Verify authenticated public reads and bounded GitHub API retries."""

from contextlib import redirect_stderr
from email.message import Message
from email.utils import formatdate
from io import BytesIO, StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from scripts import collect_profile_stats as collector


LANGUAGES = f"/repos/{collector.LOGIN}/project/languages"
STATS = "mock-stats-credential"
TRAFFIC = "mock-traffic-credential"


def response(data):
    return BytesIO(json.dumps(data).encode())


def http_error(status=403, body=b"", **values):
    headers = Message()
    for name, value in values.items():
        headers[name.replace("_", "-")] = value
    return HTTPError(collector.API_URL + LANGUAGES, status, STATS, headers, BytesIO(body))


def base_responses():
    repo = {"name": "project", "owner": {"login": collector.LOGIN}, "visibility": "public",
            "private": False, "fork": False, "archived": False, "disabled": False}
    return [
        response({"data": {"user": {"login": collector.LOGIN, "contributionsCollection": {
            "contributionCalendar": {"totalContributions": 1},
        }}}}),
        response({"public_repos": 1}),
        response([repo]),
        BytesIO(b"Python:\n  type: programming\n"),
    ]


class PublicRestTests(unittest.TestCase):
    def test_stats_and_traffic_credentials_are_sent_only_to_their_own_endpoints(self):
        returned = base_responses() + [
            response({"Python": 200}),
            response({"count": 0, "uniques": 0, "views": []}),
            response({"count": 0, "uniques": 0, "clones": []}),
        ]
        with patch.object(collector.OPENER, "open", side_effect=returned) as open_url:
            snapshot = collector.collect(STATS, TRAFFIC)

        requests = [call.args[0] for call in open_url.call_args_list]
        self.assertEqual(len(requests), 7)
        self.assertEqual([request.selector.split("?")[0] for request in requests], [
            "/graphql", f"/users/{collector.LOGIN}", f"/users/{collector.LOGIN}/repos",
            collector.LINGUIST_PATH.split("?")[0], LANGUAGES,
            f"/repos/{collector.LOGIN}/project/traffic/views", f"/repos/{collector.LOGIN}/project/traffic/clones",
        ])
        self.assertTrue(all(request.host == "api.github.com" and request.type == "https" for request in requests))
        self.assertEqual([request.get_header("Authorization") for request in requests],
                         [f"Bearer {STATS}"] * 5 + [f"Bearer {TRAFFIC}"] * 2)
        self.assertEqual(snapshot["language_bytes"], {"Python": 200})
        self.assertEqual(snapshot["repository_traffic"]["status"], "unavailable")

    def test_cross_repository_denial_and_rate_exhaustion_preserve_the_snapshot(self):
        for error, expected in (
            (http_error(404), "Verify the statistics credential"),
            (http_error(body=STATS.encode(), Retry_After="121"), "rate limited"),
        ):
            with self.subTest(expected=expected), TemporaryDirectory() as temp:
                output = Path(temp) / "snapshot.json"
                output.write_bytes(b"previous snapshot")
                with (
                    patch.object(collector.OPENER, "open", side_effect=base_responses() + [error]) as open_url,
                    patch.object(collector.clock, "sleep") as sleep,
                    patch.object(sys, "argv", ["collect_profile_stats.py", "--output", str(output)]),
                    patch.dict(collector.os.environ, {"GITHUB_TOKEN": STATS, "PROFILE_TRAFFIC_TOKEN": TRAFFIC}),
                    redirect_stderr(StringIO()) as log,
                ):
                    self.assertEqual(collector.main(), 1)
                self.assertEqual(open_url.call_count, 5)
                sleep.assert_not_called()
                self.assertEqual(output.read_bytes(), b"previous snapshot")
                self.assertIn(expected, log.getvalue())
                self.assertNotIn(STATS, log.getvalue())
                self.assertNotIn(TRAFFIC, log.getvalue())

    def test_untrusted_path_and_redirect_do_not_forward_credentials(self):
        redirect = http_error(302, Location="https://elsewhere.invalid/endpoint")
        with patch.object(collector.OPENER, "open", side_effect=redirect) as open_url:
            for path in ("//elsewhere.invalid/endpoint", "@elsewhere.invalid/endpoint"):
                with self.assertRaises(collector.CollectionError):
                    collector.fetch(path, token=STATS)
            open_url.assert_not_called()
            with self.assertRaises(collector.GitHubHTTPError):
                collector.fetch(LANGUAGES, token=STATS)
            open_url.assert_called_once()
            self.assertEqual(open_url.call_args.args[0].host, "api.github.com")
        self.assertIsNone(collector.NoRedirects().redirect_request(
            None, None, 302, "", redirect.headers, redirect.headers["Location"],
        ))

    def test_primary_limit_honors_both_retry_after_and_reset(self):
        now = 1_800_000_000
        returned = [http_error(Retry_After="30", X_RateLimit_Remaining="0",
                               X_RateLimit_Reset=str(now + 75)), response({"Python": 200})]
        with (
            patch.object(collector.OPENER, "open", side_effect=returned),
            patch.object(collector.clock, "time", return_value=now),
            patch.object(collector.clock, "sleep") as sleep,
        ):
            self.assertEqual(collector.fetch(LANGUAGES, token=STATS), {"Python": 200})
        sleep.assert_called_once_with(76)

    def test_retry_after_http_date_waits_until_that_time(self):
        now = 1_800_000_000.5
        returned = [http_error(429, Retry_After=formatdate(now + 20, usegmt=True)), response({})]
        with (
            patch.object(collector.OPENER, "open", side_effect=returned),
            patch.object(collector.clock, "time", return_value=now),
            patch.object(collector.clock, "sleep") as sleep,
        ):
            collector.fetch(LANGUAGES, token=STATS)
        sleep.assert_called_once_with(19.5)

    def test_retry_budget_is_shared_across_calls_and_stops_before_next_attempt(self):
        wait = collector.retry_waiter()
        returned = [
            http_error(429, Retry_After="70"), response({}), http_error(
                body=b"Secondary rate limit. " + STATS.encode(),
            ),
        ]
        with (
            patch.object(collector.OPENER, "open", side_effect=returned) as open_url,
            patch.object(collector.clock, "sleep") as sleep,
        ):
            collector.fetch(LANGUAGES, token=STATS, wait=wait)
            with self.assertRaises(collector.GitHubHTTPError) as error:
                collector.fetch(LANGUAGES, token=STATS, wait=wait)
        sleep.assert_called_once_with(70)
        self.assertEqual(open_url.call_count, 3)
        self.assertTrue(error.exception.rate_limited)
        self.assertNotIn(STATS, str(error.exception))
