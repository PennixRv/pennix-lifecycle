"""NAS-side forced command for the Paseo account summary."""
from __future__ import annotations

from datetime import datetime, timedelta
import json
import math
from pathlib import Path
import sys
from urllib.error import HTTPError
from urllib.request import build_opener, ProxyHandler, Request, HTTPRedirectHandler
from zoneinfo import ZoneInfo


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class AccountUnavailable(ValueError):
    pass


def project(call, credential, now):
    try:
        rows = call("auth-files")["files"]
    except HTTPError as error:
        if error.code in (401, 403):
            raise AccountUnavailable("Manager rejected the configured key") from error
        raise
    matches = [row for row in rows if row.get("id") == credential]
    if len(matches) > 1:
        raise ValueError("Ambiguous credential identity")
    if not matches or (matches[0].get("provider"), matches[0].get("status"), matches[0].get("disabled")) != (
            "codex", "active", False):
        raise AccountUnavailable("Configured credential is not active")
    auth = matches[0]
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
    periods = {"today": usage_day, "week": usage_day - timedelta(days=6), "month": usage_day - timedelta(days=29)}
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
        window = windows[0]
        used = window.get("used_percent")
        reset = window.get("cycle_end_ms")
        if (type(used) in (int, float) and math.isfinite(used) and 0 <= used <= 100
                and type(reset) is int and now_ms < reset < 253402300799000):
            result["quota"] = {"used": used, "resetAt": reset // 1000}
            observed = window.get("observed_at_ms")
            if type(observed) is int and 0 < observed <= now_ms:
                result["quotaObservedAt"] = observed
        count = window.get("reset_credits_available")
        source = window.get("field_sources", {}).get("reset_credits_available") or {}
        observed = source.get("observed_at_ms")
        if type(count) is int and 0 <= count < 2**53 and type(observed) is int and 0 < observed <= now_ms:
            # The snapshot can have a reliable count without the individual expiry records.
            expiries = {credit["id"]: credit["expires_at_ms"] for credit in window.get("reset_credits", [])
                        if isinstance(credit.get("id"), str) and type(credit.get("expires_at_ms")) is int
                        and now_ms < credit["expires_at_ms"] < 253402300799000}
            complete = len(expiries) == count
            result["cards"] = {"count": count, "incomplete": not complete}
            if complete and expiries:
                result["cards"]["earliest"] = datetime.fromtimestamp(
                    min(expiries.values()) / 1000, now.tzinfo).isoformat()
    for name, start in periods.items():
        matches = [row for row in items if row.get("row_key") == name]
        if len(matches) != 1:
            continue
        row = matches[0]
        counters = {"tokens": row.get("total_tokens"), "requests": row.get("total_requests")}
        seen = row.get("last_seen_ms")
        if (row.get("matched") is True and row.get("sync_status") == "ready"
                and row.get("scope_match_status") == "complete"
                and type(row.get("unmatched_requests")) is int and row["unmatched_requests"] == 0
                and row.get("window_key") == name
                and row.get("from_ms") == int(start.timestamp() * 1000) and row.get("to_ms") == now_ms
                and all(type(value) is int and 0 <= value < 2**53 for value in counters.values())
                and (type(seen) is int and row["from_ms"] <= seen < now_ms
                     or seen is None and counters == {"tokens": 0, "requests": 0})):
            # The analytics endpoint filters by account text; require the exact
            # credential-scoped aggregate to corroborate its population first.
            try:
                response = call("monitoring/analytics", {
                    "from_ms": row["from_ms"], "to_ms": now_ms, "now_ms": now_ms,
                    "time_zone": "Asia/Shanghai", "filters": {"accounts": [auth["account"]]},
                    "include": {"credential_stats": True},
                })
                if (not isinstance(response, dict) or type(response.get("generated_at_ms")) is not int
                        or response["generated_at_ms"] <= 0 or response.get("granularity") not in ("hour", "day")):
                    continue
                # Manager Server omits coverage on a normal unarchived response.
                # A present but incomplete coverage object is not that response.
                if "coverage" in response:
                    coverage = response["coverage"]
                    if not isinstance(coverage, dict) or coverage.get("raw_complete") is not True:
                        continue
                groups = response.get("credential_stats", [])
                if not isinstance(groups, list) or any(not isinstance(group, dict) for group in groups):
                    continue
                result[name] = {**counters, "lastSeen": seen}
                groups = [group for group in groups
                          if group.get("auth_provider_snapshot") == "codex"
                          and group.get("auth_account_id_snapshot") == identity_fields["auth_account_id_snapshot"]]
                fields = ("calls", "total_tokens", "success_calls", "input_tokens", "cached_tokens", "cache_read_tokens")
                if groups and all(type(group.get(field)) is int and group[field] >= 0
                                  for group in groups for field in fields):
                    calls, tokens, success, input_tokens, cached, cache_read = (
                        sum(group[field] for group in groups) for field in fields)
                    if ((calls, tokens, success) == (counters["requests"], counters["tokens"], row.get("success_calls"))
                            and input_tokens > 0):
                        result[name]["cache"] = min(100.0, 100 * (cached + cache_read) / input_tokens)
            except (KeyError, ValueError, OSError, TypeError):
                continue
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

    try:
        result = project(call, config["credential_id"], datetime.now(ZoneInfo("Asia/Shanghai")))
    except AccountUnavailable:
        result = {"state": "forbidden"}
    print(json.dumps(result, separators=(",", ":")))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit("CPA account summary unavailable")
