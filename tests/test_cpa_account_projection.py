import unittest
from datetime import datetime
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from cpa_account_projection import project


class ProjectionTests(unittest.TestCase):
    def test_measurement_requires_source_and_matching_totals(self):
        now = datetime(2026, 12, 11, 12, tzinfo=ZoneInfo("Asia/Shanghai"))
        stamp = int(now.timestamp() * 1000)
        sourced = True
        matching = True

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
                return {"items": [dict(row, matched=True, sync_status="ready", scope_match_status="complete",
                                       unmatched_requests=0, total_tokens=20, total_requests=2,
                                       success_calls=2, last_seen_ms=stamp - 1) for row in body["windows"]]}
            self.assertEqual(body["filters"], {"accounts": ["private"]})
            return {"summary": {"total_calls": 2, "total_tokens": 20 if matching else 21,
                                "success_calls": 2, "input_tokens": 10, "cache_hit_rate": 0.5,
                                "total_cost": 7}}

        result = project(call, "fixed", now)
        self.assertEqual(result["cards"], {"count": 1, "incomplete": True})
        self.assertEqual(result["today"]["cache"], 50)
        self.assertNotIn("cost", result["today"])
        self.assertNotIn("private", str(result))
        sourced = matching = False
        result = project(call, "fixed", now)
        self.assertNotIn("cards", result)
        self.assertNotIn("cache", result["today"])
        self.assertEqual(result["today"]["tokens"], 20)
