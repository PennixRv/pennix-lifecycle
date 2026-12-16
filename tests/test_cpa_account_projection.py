import unittest
from io import BytesIO
from datetime import datetime
from pathlib import Path
import sys
from urllib.error import HTTPError
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from cpa_account_projection import AccountUnavailable, project


class ProjectionTests(unittest.TestCase):
    def test_first_read_distinguishes_manager_denial_from_transport_failure(self):
        now = datetime(2026, 12, 16, tzinfo=ZoneInfo("Asia/Shanghai"))
        for code in (401, 403, 503):
            error = HTTPError("http://localhost", code, "failure", {}, BytesIO())
            self.addCleanup(error.close)
            def call(path):
                self.assertEqual(path, "auth-files")
                raise error
            with self.subTest(code=code), self.assertRaises(AccountUnavailable if code != 503 else HTTPError):
                project(call, "fixed", now)

    def test_measurement_requires_source_and_matching_totals(self):
        now = datetime(2026, 12, 11, 12, tzinfo=ZoneInfo("Asia/Shanghai"))
        stamp = int(now.timestamp() * 1000)
        sourced = True
        matching = True
        omit_week = False
        incomplete_month = False
        coverage_replies = {}
        zero = False

        def call(path, body=None):
            if path == "auth-files":
                return {"files": [{"id": "fixed", "provider": "codex", "status": "active",
                                   "disabled": False, "name": "file", "auth_index": "index",
                                   "account": "private", "id_token": {"chatgpt_account_id": "private-id"}}]}
            if path == "quota-snapshots/query":
                return {"items": [{"row_key": "account", "provider": "codex", "windows": [{
                    "window_kind": "weekly", "duration_seconds": 604800, "stale": False,
                    "reset_credits_available": 1, "reset_credits": [],
                    "field_sources": {"reset_credits_available": {"observed_at_ms": stamp - 1}} if sourced else {},
                }]}]}
            if path == "monitoring/account-window-usage":
                self.assertEqual([row["row_key"] for row in body["windows"]], ["today", "week", "month"])
                self.assertEqual(body["windows"][-1]["from_ms"],
                                 int(datetime(2026, 11, 12, tzinfo=now.tzinfo).timestamp() * 1000))
                return {"items": [dict(row, matched=True, sync_status="ready", scope_match_status="complete",
                                       unmatched_requests=0, total_tokens=0 if zero else 20,
                                       total_requests=0 if zero else 2, success_calls=0 if zero else 2,
                                       last_seen_ms=None if zero else stamp - 1) for row in body["windows"]
                                  if not omit_week or row["row_key"] != "week"]}
            self.assertEqual(body["filters"], {"accounts": ["private"]})
            self.assertEqual((body["to_ms"], body["now_ms"], body["time_zone"]), (stamp, stamp, "Asia/Shanghai"))
            days = (stamp - body["from_ms"]) // 86400_000
            envelope = {"generated_at_ms": stamp + 1, "granularity": "day"}
            if days in coverage_replies:
                reply = coverage_replies[days]
                if isinstance(reply, OSError):
                    raise reply
                return reply if reply == {} else {**envelope, **reply}
            return {**envelope, "coverage": {"raw_complete": not incomplete_month or days < 28},
                    "credential_stats": [
                        {"auth_provider_snapshot": "codex", "auth_account_id_snapshot": "private-id",
                         "calls": 1, "total_tokens": 4, "success_calls": 1, "input_tokens": 2,
                         "cached_tokens": 0, "cache_read_tokens": 2},
                        {"auth_provider_snapshot": "codex", "auth_account_id_snapshot": "private-id",
                         "calls": 1, "total_tokens": 16 if matching else 17, "success_calls": 1, "input_tokens": 8,
                         "cached_tokens": 3, "cache_read_tokens": 0},
                        {"auth_provider_snapshot": "codex", "auth_account_id_snapshot": "other",
                         "calls": 999, "total_tokens": 999, "success_calls": 999, "input_tokens": 999,
                         "cached_tokens": 0, "cache_read_tokens": 0},
                    ]}

        result = project(call, "fixed", now)
        self.assertEqual(result["cards"], {"count": 1, "incomplete": True})
        self.assertEqual(result["today"]["cache"], 50)
        self.assertEqual(result["month"]["cache"], 50)
        self.assertNotIn("cost", result["today"])
        self.assertNotIn("private", str(result))
        sourced = matching = False
        result = project(call, "fixed", now)
        self.assertNotIn("cards", result)
        self.assertNotIn("cache", result["today"])
        self.assertEqual(result["today"]["tokens"], 20)
        omit_week = incomplete_month = True
        result = project(call, "fixed", now)
        self.assertIn("today", result)
        self.assertNotIn("week", result)
        self.assertNotIn("month", result)
        omit_week = False
        zero = True
        for unknown in ({}, {"coverage": {}}, {"coverage": None}, OSError("timeout")):
            with self.subTest(unknown=unknown):
                # An unarchived Manager response legitimately omits coverage and empty stats.
                coverage_replies.update({0: {"granularity": "hour"}, 6: unknown})
                result = project(call, "fixed", now)
                self.assertEqual(result["today"], {"tokens": 0, "requests": 0, "lastSeen": None})
                self.assertNotIn("week", result)
                self.assertNotIn("month", result)
        with self.assertRaises(AccountUnavailable):
            project(call, "revoked", now)
