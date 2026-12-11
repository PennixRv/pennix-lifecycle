"""Persist the selected Paseo tool policy without contacting the daemon."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

import config_model
import owned_files
from paseo_service import PaseoServiceError

REVISION = 1
TOOL = "create_agent"


def run(kconf, paseo: Path, confirm: str | None, release: str) -> dict:
    def setting(name):
        return config_model.config_value(kconf, "PENNIX_PASEO_" + name)

    enabled = setting("MANAGED_PROVIDER_TOOLS") == "y"
    selected = setting("MANAGED_PROVIDER_IDS").split() if enabled else []
    if enabled and (not selected or len(set(selected)) != len(selected)
                    or any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", item)
                           for item in selected)):
        raise PaseoServiceError("须配置无重复的确切 Paseo Provider ID")

    home = Path(setting("HOME"))
    config = home / "config.json"
    receipt_path = owned_files.state_root() / "paseo-tool-policy.json"
    receipt_raw = owned_files.read(receipt_path, private=True)
    receipt = _decode_object(receipt_raw, "策略回执") if receipt_raw is not None else None
    if receipt is not None and (not isinstance(receipt, dict) or receipt.get("policy_revision") != REVISION
                                or receipt.get("home") != str(home) or not isinstance(receipt.get("owned"), dict)):
        raise PaseoServiceError("Paseo 工具策略回执与当前目标不符")
    if not selected and receipt is None:
        return {"state": "no-op", "policy_revision": REVISION}
    if not home.is_absolute() or home.resolve(strict=True) != home:
        raise PaseoServiceError("受管 Paseo home 不可核验")
    before_raw = owned_files.read(config, private=True)
    if before_raw is None:
        raise PaseoServiceError("Paseo 持久配置不存在")
    data = _decode_object(before_raw, "持久配置")
    agents = data.get("agents", {})
    providers = agents.get("providers", {}) if isinstance(agents, dict) else None
    if not isinstance(providers, dict):
        raise PaseoServiceError("Paseo 持久配置的 Provider 表无效")
    settled = receipt and receipt.get("pending") is None
    old = receipt["owned"] if receipt else {}
    created_tables = receipt.get("created_tables", []) if receipt else [
        key for key, table in (("agents", data), ("providers", agents)) if key not in table]
    if receipt and not settled:
        pending = receipt["pending"]
        fingerprint = hashlib.sha256(before_raw).hexdigest()
        if fingerprint == pending["after"]:
            old = pending["owned"]
        elif fingerprint != pending["before"]:
            raise PaseoServiceError("上次策略写入未结算且配置已漂移；保留现场")
    missing = set(selected) - providers.keys() - old.keys()
    if missing:
        _require_native_providers(paseo, home, missing)
    changes = {}
    owned = dict(old)
    for provider in sorted(set(selected) | set(old)):
        entry = providers.get(provider, {} if provider in missing else None)
        if not isinstance(entry, dict):
            raise PaseoServiceError(f"Paseo 持久配置未定义 Provider：{provider}")
        tools = entry.get("paseoTools", {})
        if not isinstance(tools, dict):
            raise PaseoServiceError(f"Paseo Provider 工具配置无效：{provider}")
        current = tools.get("disabledTools")
        if current is not None and (not isinstance(current, list) or any(not isinstance(value, str) for value in current)):
            raise PaseoServiceError(f"Paseo Provider 禁用列表无效：{provider}")
        if provider in old:
            prior = old[provider]
            if current != (prior["disabledTools"] or []) + [TOOL]:
                raise PaseoServiceError(f"受管工具列表已被外部改动，未覆盖：{provider}")
            if provider in selected:
                continue
            if prior["disabledTools"] is None:
                tools.pop("disabledTools")
            else:
                tools["disabledTools"] = prior["disabledTools"]
            if not tools and not prior["had_paseo_tools"]:
                entry.pop("paseoTools")
            if not entry and not prior.get("had_provider", True):
                providers.pop(provider)
            owned.pop(provider)
            changes[provider] = "remove"
        elif TOOL not in (current or []):
            owned[provider] = {"disabledTools": current, "had_paseo_tools": "paseoTools" in entry,
                               "had_provider": provider in providers}
            entry["paseoTools"] = {**tools, "disabledTools": (current or []) + [TOOL]}
            providers[provider] = entry
            changes[provider] = "add"

    version = _validate(paseo, before_raw, providers)
    if changes:
        data["agents"] = agents
        if providers or "providers" not in created_tables:
            agents["providers"] = providers
        else:
            agents.pop("providers", None)
        if not agents and "agents" in created_tables:
            data.pop("agents")
    after_raw = owned_files.json_bytes(data) if changes else before_raw
    pending = {"before": hashlib.sha256(before_raw).hexdigest(),
               "after": hashlib.sha256(after_raw).hexdigest(), "owned": owned}
    review = {"home": str(home), "lifecycle_version": release, "policy_revision": REVISION,
              "paseo_cli_version": version, "providers": sorted(selected), "changes": changes}
    final = {**review, "owned": owned, "created_tables": created_tables, "pending": None}
    if not changes and settled and all(receipt.get(key) == value for key, value in final.items() if key != "changes"):
        return {**review, "state": "no-op"}
    fingerprint = hashlib.sha256(owned_files.json_bytes({"review": review,
        "pending": pending, "receipt_before": hashlib.sha256(receipt_raw or b"").hexdigest()})).hexdigest()
    if confirm is None:
        return {**review, "state": "review-required", "confirm": fingerprint}
    if confirm != fingerprint or owned_files.read(config, private=True) != before_raw:
        raise PaseoServiceError("Paseo 策略确认与当前目标不符，请重新预览")
    intent = owned_files.json_bytes({**final, "owned": old, "pending": pending})
    owned_files.replace(receipt_path, intent, receipt_raw)
    if changes:
        owned_files.replace(config, after_raw, before_raw)
    if owned_files.read(config, private=True) != after_raw:
        raise PaseoServiceError("Paseo 策略写盘回读不符，保留写入意图")
    owned_files.replace(receipt_path, owned_files.json_bytes(final), intent)
    return {**review, "state": "persisted", "runtime_verified": False, "reload": "manual"}


def _decode_object(raw: bytes, name: str) -> dict:
    try:
        value = json.loads(raw, object_pairs_hook=owned_files.unique_pairs)
    except (ValueError, UnicodeError, owned_files.OwnershipError) as error:
        raise PaseoServiceError(f"Paseo {name}无效；未写入") from error
    if not isinstance(value, dict):
        raise PaseoServiceError(f"Paseo {name}无效；未写入")
    return value


def _require_native_providers(paseo: Path, home: Path, missing: set[str]) -> None:
    try:
        result = subprocess.run([str(paseo), "provider", "ls", "--home", str(home), "--json"],
                                capture_output=True, timeout=15, check=True)
        rows = json.loads(result.stdout)
        if not isinstance(rows, list):
            raise ValueError("expected the native provider list")
        observed = {row.get("provider") for row in rows if isinstance(row, dict)}
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        raise PaseoServiceError("无持久覆盖时须从指定 Paseo 实例核验 Provider ID；未写入") from error
    if missing - observed:
        raise PaseoServiceError(f"Paseo 未登记指定 Provider：{', '.join(sorted(missing - observed))}")


def _validate(paseo: Path, before: bytes, providers: dict) -> str:
    node = shutil.which("node")
    if not node:
        raise PaseoServiceError("Paseo 配置校验需要 Node.js")
    with tempfile.TemporaryDirectory(prefix="pennix-paseo-provider-policy-") as directory:
        config = Path(directory) / "config.json"
        config.write_bytes(before)
        try:
            result = subprocess.run([node, str(Path(__file__).with_name("paseo-skills.mjs")),
                                     "offline-provider-tools", str(paseo), directory],
                                    input=owned_files.json_bytes(providers), capture_output=True,
                                    timeout=30, check=False)
        except subprocess.TimeoutExpired as error:
            raise PaseoServiceError("Paseo 离线配置校验超时，未写入") from error
        if result.returncode != 0:
            raise PaseoServiceError("已装 Paseo 缺少兼容的离线配置接口，或原生校验拒绝该配置")
        body = json.loads(result.stdout)
        observed = json.loads(config.read_bytes())["agents"]["providers"]
        if set(body["providerIds"]) != providers.keys() or any(
                observed[key].get("paseoTools") != value.get("paseoTools") for key, value in providers.items()):
            raise PaseoServiceError("原生离线策略回读不符")
        return body["version"]
