import unittest
from datetime import datetime
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from cpa_account_projection import AccountUnavailable, project


class ProjectionTests(unittest.TestCase):
    def test_measurement_requires_source_and_matching_totals(self):
        now = datetime(2026, 12, 11, 12, tzinfo=ZoneInfo("Asia/Shanghai"))
        stamp = int(now.timestamp() * 1000)
        sourced = True
        matching = True
        omit_week = False
        incomplete_month = False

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
                                       unmatched_requests=0, total_tokens=20, total_requests=2,
                                       success_calls=2, last_seen_ms=stamp - 1) for row in body["windows"]
                                  if not omit_week or row["row_key"] != "week"]}
            self.assertEqual(body["filters"], {"accounts": ["private"]})
            return {"coverage": {"raw_complete": not incomplete_month or stamp - body["from_ms"] < 28 * 86400_000},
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
        with self.assertRaises(AccountUnavailable):
            project(call, "revoked", now)
