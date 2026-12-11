"""NAS-side forced command for the Paseo account summary."""
from __future__ import annotations

from datetime import datetime, timedelta
import json
import math
from pathlib import Path
import sys
from urllib.request import build_opener, ProxyHandler, Request, HTTPRedirectHandler
from zoneinfo import ZoneInfo


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def project(call, credential, now):
    rows = call("auth-files")["files"]
    auth, = [row for row in rows if row.get("id") == credential
             and row.get("provider") == "codex" and row.get("status") == "active"
             and row.get("disabled") is False]
    identity = auth["id_token"]
    identity_fields = {
        "auth_provider_snapshot": "codex", "auth_file_snapshot": auth["name"],
        "auth_index": auth["auth_index"], "account_snapshot": auth["account"],
        "auth_account_id_snapshot": identity["chatgpt_account_id"],
    }
    if not all(isinstance(value, str) and value for value in identity_fields.values()):
        raise ValueError("Unverified credential identity")
    quota, = call("quota-snapshots/query", {
        "accounts": [{"row_key": "account", "provider": "codex", "account": identity_fields}],
    })["items"]
    if quota.get("row_key") != "account" or quota.get("provider") != "codex":
        raise ValueError("Unexpected quota identity")
    windows = [window for window in quota["windows"] if window.get("window_kind") == "weekly"
               and window.get("duration_seconds") == 604800 and window.get("stale") is False]
    now_ms = int(now.timestamp() * 1000)
    usage_day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    periods = {"today": usage_day, "week": usage_day - timedelta(days=6)}
    items = call("monitoring/account-window-usage", {"windows": [
        {"row_key": name, "window_key": name, "from_ms": int(start.timestamp() * 1000),
         "to_ms": now_ms, **identity_fields} for name, start in periods.items()
    ]})["items"]
    result = {"observedAt": now_ms, "day": usage_day.date().isoformat()}
    plan = identity.get("plan_type")
    if plan in {"free", "go", "plus", "pro", "team", "business", "enterprise", "edu"}:
        result["plan"] = plan
    expires = identity.get("chatgpt_subscription_active_until")
    if isinstance(expires, str):
        try:
            expiry = datetime.fromisoformat(expires.replace("Z", "+00:00"))
            if expiry.tzinfo is not None:
                result["subscription"] = expiry.isoformat()
        except ValueError:
            pass
    if len(windows) == 1:
        used = windows[0].get("used_percent")
        reset = windows[0].get("cycle_end_ms")
        if (type(used) in (int, float) and math.isfinite(used) and 0 <= used <= 100
                and type(reset) is int and now_ms < reset < 253402300799000):
            result["quota"] = {"used": used, "resetAt": reset // 1000}
            observed = windows[0].get("observed_at_ms")
            if type(observed) is int and 0 < observed <= now_ms:
                result["quotaObservedAt"] = observed
    for name, start in periods.items():
        matches = [row for row in items if row.get("row_key") == name]
        if len(matches) != 1:
            raise ValueError("Unexpected usage window identity")
        row = matches[0]
        counters = {"tokens": row.get("total_tokens"), "requests": row.get("total_requests")}
        seen = row.get("last_seen_ms")
        if (row.get("matched") is True and row.get("sync_status") == "ready"
                and row.get("scope_match_status") == "complete" and row.get("unmatched_requests") == 0
                and row.get("from_ms") == int(start.timestamp() * 1000) and row.get("to_ms") == now_ms
                and type(seen) is int and row["from_ms"] <= seen < now_ms
                and all(type(value) is int and 0 <= value < 2**53 for value in counters.values())):
            result[name] = {**counters, "lastSeen": seen}
    return result


def main():
    config = json.loads(Path(sys.argv[1]).read_text())
    key = Path(config["panel_key_file"]).read_text().strip()
    opener = build_opener(ProxyHandler({}), NoRedirect())

    def call(path, data=None):
        request = Request(f'{config["panel_origin"]}/v0/management/{path}',
                          data=None if data is None else json.dumps(data).encode(),
                          headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        with opener.open(request, timeout=3) as response:
            raw = response.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError("Manager response exceeds limit")
        return json.loads(raw)

    result = project(call, config["credential_id"], datetime.now(ZoneInfo("Asia/Shanghai")))
    print(json.dumps(result, separators=(",", ":")))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit("CPA account summary unavailable")
