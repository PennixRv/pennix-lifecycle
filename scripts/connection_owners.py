"""Drive the non-Codex connection owners through their native contracts."""
from __future__ import annotations

import json
import hashlib
import os
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Any

import config_model
import secret_store
import native_integrations
import apply_journal
import owned_files
import skill_collections


class ConnectionError(RuntimeError):
    """A connection owner is unavailable or rejected a lifecycle operation."""

    def __init__(self, message: str, *, effect: str = "unknown"):
        super().__init__(message)
        self.effect = effect


class UnverifiedOwner(ConnectionError):
    pass


def _command(spec: dict[str, Any], codex_home: Path) -> list[str]:
    raw = spec.get("command")
    if not isinstance(raw, list) or not raw or any(not isinstance(item, str) or not item for item in raw):
        raise ConnectionError("owner command contract is invalid")
    values = [item.replace("$CODEX_HOME", str(codex_home)).replace("$HOME", str(Path.home())) for item in raw]
    executable = shutil.which(values[0]) if not os.path.isabs(values[0]) else values[0]
    if not executable:
        raise ConnectionError(f"owner command unavailable: {values[0]}")
    if not os.path.isfile(executable) or any(os.path.isabs(item) and not Path(item).is_file() for item in values[1:]):
        raise ConnectionError("owner command or script unavailable")
    if spec.get("owner") == "windsurf-code-search":
        try:
            executable = skill_collections.verified_command(spec["_collection"], codex_home, values[0], Path(executable))
        except (skill_collections.CollectionError, OSError, KeyError, ValueError) as error:
            raise UnverifiedOwner("Windsurf 有效命令的受管集合来源不可核验；未调用 owner", effect="none") from error
    values[0] = executable
    return values


def _secret_payload(spec: dict[str, Any], secrets_path: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    fields = spec.get("secrets", {})
    if not isinstance(fields, dict):
        raise ConnectionError("owner secret contract is invalid")
    for name, reference in fields.items():
        if not isinstance(name, str) or not isinstance(reference, str) or "." not in reference:
            raise ConnectionError("owner secret reference is invalid")
        table, field = reference.split(".", 1)
        result[name] = secret_store.get(secrets_path, table, field)
    return result


def _values(spec: dict[str, Any], kconf: Any) -> dict[str, str]:
    result: dict[str, str] = {}
    fields = spec.get("values", {})
    if not isinstance(fields, dict):
        raise ConnectionError("owner value contract is invalid")
    for name, key in fields.items():
        if not isinstance(name, str) or not isinstance(key, str):
            raise ConnectionError("owner value reference is invalid")
        value = config_model.config_value(kconf, key)
        if not value.strip():
            raise ConnectionError(f"缺少连接配置项: {key}")
        result[name] = value
    return result


def _inputs(target: str, spec: dict[str, Any], kconf: Any, secrets_path: Path) -> tuple[dict, dict]:
    values = _values(spec, kconf)
    if target == "windsurf" and config_model.config_value(kconf, "PENNIX_WINDSURF_OWNER_CREDENTIAL") == "y":
        return {**values, "credential_mode": "owner"}, {}
    return values, _secret_payload(spec, secrets_path)


def _run(command: list[str], action: str, payload: dict[str, Any] | None = None, *, codex_home: Path | None = None) -> dict[str, Any]:
    try:
        result = subprocess.run(
            [*command, "lifecycle", action, "--json"],
            input=json.dumps(payload or {}, ensure_ascii=False),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            env={**os.environ, **({"CODEX_HOME": str(codex_home)} if codex_home is not None else {})},
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ConnectionError(f"连接 owner {action} 未完成") from error
    try:
        value = json.loads(result.stdout)
    except (TypeError, ValueError) as error:
        raise ConnectionError(f"连接 owner {action} 回执不是有效 JSON") from error
    if not isinstance(value, dict) or not isinstance(value.get("state"), str) or not isinstance(value.get("owned"), bool):
        raise ConnectionError(f"连接 owner {action} 回执格式无效")
    paired = (payload or {}).get("paired") is True
    if action != "inspect" or paired:
        if (type(value.get("protocol_version")) is not int or value["protocol_version"] != 1
                or not isinstance(value.get("capabilities"), list)
                or any(not isinstance(item, str) for item in value["capabilities"])
                or not {"validate", "execution-effect"} <= set(value["capabilities"])
                or value.get("operation_id") != (payload or {}).get("operation_id")
                or not isinstance(value.get("effect"), str)
                or value["effect"] not in {"none", "changed", "restored", "unknown"}
                or action == "validate" and not paired and value["effect"] != "none"):
            raise ConnectionError(f"连接 owner {action} 协议或操作身份不匹配")
    if paired:
        if "paired-recovery" not in value["capabilities"]:
            raise ConnectionError("SiYuan owner 缺少 paired-recovery；请先升级", effect="none")
        transaction = value.get("transaction")
        if transaction is not None and (
                not isinstance(transaction, dict)
                or set(transaction) != {"operation_id", "operation", "state", "effect"}
                or transaction["operation_id"] != payload["operation_id"]
                or transaction["operation"] != payload["operation"]
                or transaction["state"] not in {"prepared", "writing", "pending", "completed", "restored"}
                or transaction["effect"] != value["effect"]):
            raise ConnectionError("SiYuan 配对回执不属于同一操作")
        if action in {"configure", "unconfigure", "complete", "restore"} and transaction is None:
            raise ConnectionError("SiYuan 配对回执缺少事务身份")
    if result.returncode:
        raise ConnectionError(f"连接 owner {action} 拒绝操作（退出码 {result.returncode}）",
                              effect=value.get("effect", "unknown"))
    allowed = {"state", "owned", "detail", "effect", "protocol_version", "capabilities", "operation_id"}
    if paired:
        allowed.add("transaction")
    return {key: item for key, item in value.items() if key in allowed}


def _desired_digest(target: str, values: dict[str, str], secrets: dict[str, str]) -> str:
    canonical = json.dumps(
        {"target": target, "values": values, "secrets": secrets},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def target_specs(catalog: dict[str, Any]) -> dict[str, dict[str, Any]]:
    value = catalog.get("configuration_targets")
    if not isinstance(value, dict):
        raise ConnectionError("catalog 缺少 configuration_targets")
    for target, spec in value.items():
        if not isinstance(target, str) or not isinstance(spec, dict):
            raise ConnectionError("configuration target contract is invalid")
        for key in ("select", "owner", "component", "command", "values", "secrets"):
            if key not in spec:
                raise ConnectionError(f"configuration target {target} 缺少 {key}")
    return {target: ({**spec, "_collection": catalog["components"][spec["component"]]}
                     if spec["owner"] == "windsurf-code-search" else spec)
            for target, spec in value.items()}


def inspect_target(
    target: str,
    spec: dict[str, Any],
    codex_home: Path,
    desired_digest: str | None = None,
    credential_mode: str | None = None,
    *, target_home: Path | None = None, enabled: bool = True,
) -> dict[str, Any]:
    try:
        if spec.get("host") == "copilot-cli":
            if target_home is None:
                raise ConnectionError("Copilot 目标根必须由当前配置明确提供")
            return {"target": target, "target_home": str(target_home),
                    **native_integrations.copilot.inspect(spec["native"], target_home, enabled=enabled)}
        payload: dict[str, Any] = {"target": target}
        if desired_digest is not None:
            payload["desired_digest"] = desired_digest
        if credential_mode is not None:
            payload["credential_mode"] = credential_mode
        return {"target": target, **_run(_command(spec, codex_home), "inspect", payload, codex_home=codex_home)}
    except (ConnectionError, native_integrations.NativeIntegrationError, OSError) as error:
        return {"target": target, "state": "blocked", "owned": False, "detail": str(error)}


def plan(kconf: Any, catalog: dict[str, Any], codex_home: Path, secrets_path: Path, *, installing: set[str] | None = None) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for target, spec in target_specs(catalog).items():
        selected = config_model.config_value(kconf, spec["select"]) == "y"
        if spec.get("host") == "copilot-cli":
            home = Path(config_model.config_value(kconf, "PENNIX_COPILOT_HOME"))
            status = inspect_target(target, spec, codex_home, target_home=home, enabled=selected)
            if selected and {spec["component"], "copilot-cli"} & (installing or set()):
                # 仅无归属且没有外来配置的首装可延迟模板检查。
                try:
                    baseline = native_integrations.copilot.inspect(spec["native"], home, enabled=False)
                    if baseline["state"] == "absent":
                        native_integrations.copilot.policy(home)
                        status = {**baseline, "state": "pending-owner", "detail": "依赖安装后核验 Copilot 原生模板"}
                except (native_integrations.NativeIntegrationError, OSError) as error:
                    status = {"state": "blocked", "owned": False, "detail": str(error)}
            action = ("keep" if status["state"] == "current" else "configure") if selected else (
                "unconfigure" if status.get("owned") else "keep")
            if status["state"] in {"blocked", "drifted", "external"}:
                action = "blocked" if selected or status.get("owned") else "keep"
            if action in {"configure", "unconfigure"} and status["state"] != "pending-owner":
                try:
                    validate_target(target, spec, kconf, codex_home, secrets_path, action)
                except (ConnectionError, native_integrations.NativeIntegrationError, OSError) as error:
                    action = "blocked"
                    status.update(state="blocked", detail=str(error))
            result[target] = {**status, "target": target, "selected": selected, "action": action}
            continue
        desired: tuple[dict[str, str], dict[str, str]] | None = None
        if selected:
            try:
                values, secrets = _inputs(target, spec, kconf, secrets_path)
                desired = (values, secrets)
            except (ConnectionError, secret_store.SecretError) as error:
                status = inspect_target(target, spec, codex_home)
                status.update(state="blocked", detail=str(error))
            else:
                try:
                    _command(spec, codex_home)
                except UnverifiedOwner as error:
                    status = {"target": target, "state": "blocked", "owned": False, "detail": str(error)}
                except ConnectionError:
                    status = ({"target": target, "state": "pending-owner", "owned": False,
                               "detail": "输入已预检；安装 owner 后重新核验"}
                              if spec["component"] in (installing or set()) else
                              inspect_target(target, spec, codex_home))
                else:
                    status = inspect_target(target, spec, codex_home, _desired_digest(target, *desired), values.get("credential_mode"))
                    if status["state"] == "blocked" and spec["component"] in (installing or set()):
                        status = {"target": target, "state": "pending-owner", "owned": False,
                                  "detail": "输入已预检；更新 owner 后重新核验其原生合同"}
        else:
            status = inspect_target(target, spec, codex_home)
        if target == "siyuan":
            try:
                mcp = native_integrations.inspect("siyuan", codex_home, enabled=selected)
                status["mcp_state"] = mcp["state"]
                if selected and status["state"] not in {"blocked", "invalid", "external", "pending-owner"}:
                    if mcp["state"] in {"blocked", "drifted"} or (mcp["state"] == "external" and not (
                            config_model.config_value(kconf, "PENNIX_ADOPT_EXISTING_PACKAGES") == "y"
                            and native_integrations.can_adopt("siyuan", codex_home))):
                        status.update(state="blocked", detail="SiYuan MCP 配置漂移或无法安全接管")
                    elif status["state"] == "current" and mcp["state"] != "current":
                        status["state"] = "configuration-required"
                status["owned"] = bool(status.get("owned") or mcp.get("owned"))
            except (native_integrations.NativeIntegrationError, OSError) as error:
                status.update(state="blocked", detail=str(error))
        if selected:
            action = "keep" if status["state"] == "current" else "configure"
            if status["state"] in {"blocked", "invalid", "external", "environment-override", "pending", "unknown"} or target == "windsurf" and status["state"] == "drifted":
                action = "blocked"
            if status["state"] == "adoptable" and config_model.config_value(kconf, "PENNIX_ADOPT_EXISTING_PACKAGES") != "y":
                action = "blocked"
        else:
            action = "unconfigure" if status.get("owned") else "keep"
        if action in {"configure", "unconfigure"} and status["state"] != "pending-owner":
            try:
                validate_target(target, spec, kconf, codex_home, secrets_path, action)
            except (ConnectionError, secret_store.SecretError) as error:
                action = "blocked"
                status.update(state="blocked", detail=str(error))
        result[target] = {**status, "target": target, "selected": selected, "action": action,
                          **({"inputs_digest": _desired_digest(target, *desired)} if desired else {})}
    return result


def _payload(target: str, spec: dict, kconf: Any, secrets_path: Path, action: str) -> dict:
    if action == "unconfigure":
        payload = {"target": target}
    elif action == "configure":
        values, secrets = _inputs(target, spec, kconf, secrets_path)
        payload = {
            "target": target,
            "values": values,
            "secrets": secrets,
            "desired_digest": _desired_digest(target, values, secrets),
            "adopt_existing": config_model.config_value(kconf, "PENNIX_ADOPT_EXISTING_PACKAGES") == "y",
        }
        if "credential_mode" in values:
            payload["credential_mode"] = values["credential_mode"]
    else:
        raise ConnectionError(f"unsupported connection action: {action}")
    return {**payload, "operation": action, "operation_id": uuid.uuid4().hex}


def validate_target(target: str, spec: dict, kconf: Any, codex_home: Path, secrets_path: Path, action: str) -> dict:
    if spec.get("host") == "copilot-cli":
        try:
            return native_integrations.copilot.validate(spec["native"],
                Path(config_model.config_value(kconf, "PENNIX_COPILOT_HOME")), action)
        except native_integrations.NativeIntegrationError as error:
            raise ConnectionError(str(error), effect="none") from error
    command = _command(spec, codex_home)
    payload = _payload(target, spec, kconf, secrets_path, action)
    if target == "siyuan":
        payload["paired"] = True
    value = _run(command, "validate", payload, codex_home=codex_home)
    if target == "siyuan":
        try:
            native_integrations.siyuan.validate(native_integrations, codex_home, payload,
                url=payload.get("values", {}).get("url"), adopt=payload.get("adopt_existing", False))
        except (native_integrations.NativeIntegrationError, owned_files.OwnershipError, OSError) as error:
            raise ConnectionError("SiYuan MCP 配对预检失败；未写入", effect="none") from error
    return value


def _recovery_request(payload):
    return {key: payload[key] for key in (
        "target", "paired", "operation_id", "operation", "desired_digest") if key in payload}


def _pair_sources(command):
    paths = [Path(item).resolve() for item in command[1:] if Path(item).suffix == ".py"]
    helper = Path.home() / ".agents/skills/pennix-skills/pennix-siyuan-knowledge/scripts/mcp_headers.py"
    if helper.is_file():
        paths.append(helper.resolve())
    return {str(path): apply_journal.digest(path) for path in paths}


def _pair_checkpoint(command, home, request, phase):
    active = apply_journal.read()
    if active is None:
        return
    item = next((step for step in active["steps"]
                 if (step.get("observed") or {}).get("siyuan_pair", {}).get("request") == request), None)
    if item is None:
        raise ConnectionError("SiYuan 配对缺少原 journal 操作身份")
    pair = item["observed"]["siyuan_pair"]
    if (pair["command"] != command or pair["home"] != str(home)
            or pair["sources"] != _pair_sources(command)):
        raise ConnectionError("SiYuan 配对 owner 来源或目标改变；保留原事务")
    apply_journal.observe(active, item["id"], {"siyuan_pair": {**pair, "phase": phase}})


def _bind_pair(command, home, payload):
    active = apply_journal.read()
    if active is None:
        return payload
    item = next((step for step in active["steps"]
                 if f"{active['transaction']}:{step['id']}" == payload["operation_id"]
                 and step["component"] == "connection:siyuan" and step["action"] == payload["operation"]), None)
    if item is None:
        raise ConnectionError("SiYuan 配对未绑定当前 journal 步骤", effect="none")
    prior = (item.get("observed") or {}).get("siyuan_pair")
    attempt = 0
    if prior is not None:
        attempt = prior["attempt"]
        payload = {**payload, "operation_id": prior["request"]["operation_id"]}
        if (prior["command"] != command or prior["home"] != str(home)
                or prior["sources"] != _pair_sources(command)
                or prior["request"] != _recovery_request(payload)):
            raise ConnectionError("SiYuan 配对 owner、目标或候选改变；保留原事务")
        if prior["phase"] == "restored" and (item.get("observed") or {}).get("effect") == "restored":
            attempt += 1
            payload["operation_id"] = f"{active['transaction']}:{item['id']}.retry-{attempt}"
    pair = {"request": _recovery_request(payload), "command": command, "sources": _pair_sources(command),
            "home": str(home),
            "attempt": attempt, "phase": "bound"}
    apply_journal.observe(active, item["id"], {"siyuan_pair": pair})
    return payload


def _pair_states(command, home, request):
    private = _run(command, "inspect", request, codex_home=home)
    mcp = native_integrations.siyuan.observe(native_integrations, home, request)
    if private["state"] in {"unknown", "blocked"} or mcp["state"] == "unknown":
        raise ConnectionError("SiYuan 配对存在冲突或未知结果；保留两个 owner 的恢复材料")
    return private, mcp


def _finish_pair(command, home, request):
    private, mcp = _pair_states(command, home, request)
    expected = "current" if request["operation"] == "configure" else "absent"
    if (private.get("transaction", {}).get("state") not in {"pending", "completed"}
            or private["state"] != expected or private["owned"] != (expected == "current")
            or mcp["state"] not in {"pending", "completed"}):
        raise ConnectionError("SiYuan 两个 owner 尚未达到同一目标后态")
    _pair_checkpoint(command, home, request, "written")
    _run(command, "complete", request, codex_home=home)
    _pair_checkpoint(command, home, request, "private-completed")
    native_integrations.siyuan.settle(native_integrations, home, request, "complete")
    # A lost receipt is not completion; read the same operation on both owners.
    private, mcp = _pair_states(command, home, request)
    if private.get("transaction", {}).get("state") != "completed" or mcp["state"] != "completed":
        raise ConnectionError("SiYuan 配对结算后态未证明")
    _pair_checkpoint(command, home, request, "completed")
    return "changed" if "changed" in {private["effect"], mcp["effect"]} else "no-op"


def _restore_pair(command, home, request):
    private, mcp = _pair_states(command, home, request)
    transaction = private.get("transaction")
    if transaction is None:
        active = apply_journal.read()
        pair = None
        for item in (active or {}).get("steps", []):
            candidate = (item.get("observed") or {}).get("siyuan_pair")
            if candidate and candidate["request"] == request:
                pair = candidate
                break
        if pair is None or pair["phase"] not in {"bound", "prepared"}:
            raise ConnectionError("SiYuan 私有 owner 缺少原操作证据；不认领其他操作后态")
    if (transaction or {}).get("state") == "completed" or mcp["state"] == "completed":
        raise ConnectionError("SiYuan 已结算操作不能补偿；请核验完成")
    # Restore the MCP owner first; a crash here retains both private baselines.
    native_integrations.siyuan.settle(native_integrations, home, request, "restore")
    if transaction is not None:
        _run(command, "restore", request, codex_home=home)
    elif private["effect"] != "none":
        raise ConnectionError("SiYuan 私有 owner 无同操作的未写入证据")
    private, mcp = _pair_states(command, home, request)
    if mcp["state"] != "restored" or (
            transaction is not None and private.get("transaction", {}).get("state") != "restored"):
        raise ConnectionError("SiYuan 配对补偿后态未证明")
    _pair_checkpoint(command, home, request, "restored")
    return "restored"


def recover_siyuan(spec, home, active, step, resolution):
    pair = (step.get("observed") or {}).get("siyuan_pair")
    if not pair:
        raise ConnectionError("旧 SiYuan 步骤缺少同操作配对证据；保留现场")
    command = _command(spec, home)
    request = pair["request"]
    expected_id = f"{active['transaction']}:{step['id']}"
    if pair["attempt"]:
        expected_id += f".retry-{pair['attempt']}"
    if (pair["command"] != command or pair["home"] != str(home)
            or pair["sources"] != _pair_sources(command)
            or request["operation_id"] != expected_id
            or request["operation"] != step["action"]
            or request.get("desired_digest") != step["target"].get("inputs_digest")):
        raise ConnectionError("SiYuan 恢复 owner、目标或冻结候选不符")
    mcp_record = native_integrations.siyuan.read()
    if (pair["phase"] == "bound" and
            (mcp_record is None or mcp_record["identity"] != native_integrations.siyuan.identity(request))):
        private = _run(command, "inspect", request, codex_home=home)
        if resolution == "restored" and private.get("transaction") is None and private["effect"] == "none":
            _pair_checkpoint(command, home, request, "restored")
            return "restored"
        raise ConnectionError("SiYuan 尚未写入；请核验恢复前值后从原入口重试")
    if resolution in {"restored", "not-started"}:
        if resolution == "not-started":
            raise ConnectionError("SiYuan 配对已冻结；请按同一操作核验完成或恢复前值")
        return _restore_pair(command, home, request)
    private, mcp = _pair_states(command, home, request)
    if private.get("transaction", {}).get("state") not in {"pending", "completed"}:
        raise ConnectionError("SiYuan 私有写入未完成；请恢复同操作前值")
    if mcp["state"] not in {"pending", "completed"}:
        native_integrations.siyuan.write(native_integrations, home, request)
    return _finish_pair(command, home, request)


def _apply_siyuan(command, home, payload):
    payload = _bind_pair(command, home, {**payload, "paired": True})
    request = _recovery_request(payload)
    try:
        # Both preflights are read-only; old producers are rejected before either write.
        _run(command, "validate", payload, codex_home=home)
        native_integrations.siyuan.prepare(native_integrations, home, request,
            url=payload.get("values", {}).get("url"), adopt=payload.get("adopt_existing", False))
    except (ConnectionError, native_integrations.NativeIntegrationError, owned_files.OwnershipError, OSError) as error:
        message = str(error) if isinstance(error, ConnectionError) else "SiYuan MCP 配对预检或准备失败；保留原操作"
        raise ConnectionError(message,
                              effect="unknown" if native_integrations.siyuan.pending() else "none") from error
    try:
        _pair_checkpoint(command, home, request, "prepared")
        _run(command, payload["operation"], payload, codex_home=home)
        _pair_checkpoint(command, home, request, "private-written")
        native_integrations.siyuan.write(native_integrations, home, request)
        return _finish_pair(command, home, request)
    except (ConnectionError, native_integrations.NativeIntegrationError, owned_files.OwnershipError,
            OSError, subprocess.TimeoutExpired):
        try:
            private, mcp = _pair_states(command, home, request)
            if (private.get("transaction", {}).get("state") in {"pending", "completed"}
                    and mcp["state"] in {"pending", "completed"}):
                return _finish_pair(command, home, request)
            _restore_pair(command, home, request)
        except (ConnectionError, native_integrations.NativeIntegrationError, owned_files.OwnershipError, OSError) as error:
            raise ConnectionError("SiYuan 配对结果未知；使用原 transaction/step 恢复，保留现场") from error
        raise ConnectionError("SiYuan 配对失败，两个 owner 已恢复前值；原步骤仍待完成",
                              effect="restored") from None


def apply_target(target: str, spec: dict[str, Any], kconf: Any, codex_home: Path, secrets_path: Path, action: str,
                  *, operation_id: str | None = None, repair: bool = False,
                  expected_inputs_digest: str | None = None) -> str:
    if action == "keep":
        return "no-op"
    if spec.get("host") == "copilot-cli":
        try:
            home = Path(config_model.config_value(kconf, "PENNIX_COPILOT_HOME"))
            if action == "unconfigure":
                return native_integrations.copilot.unconfigure(spec["native"], home, operation_id=operation_id)
            return native_integrations.copilot.apply(spec["native"], home, repair=repair, operation_id=operation_id)
        except native_integrations.NativeIntegrationError as error:
            raise ConnectionError(str(error), effect=getattr(error, "effect", "unknown")) from error
    command = _command(spec, codex_home)
    payload = _payload(target, spec, kconf, secrets_path, action)
    if expected_inputs_digest is not None and payload.get("desired_digest") != expected_inputs_digest:
        raise ConnectionError("连接输入与冻结候选不一致；未执行 owner 写入", effect="none")
    if operation_id is not None:
        payload["operation_id"] = operation_id
    if target == "siyuan":
        return _apply_siyuan(command, codex_home, payload)
    _run(command, "validate", payload, codex_home=codex_home)
    value = _run(command, action, payload, codex_home=codex_home)
    expected_state = "current" if action == "configure" else "absent"
    if value["state"] != expected_state or value["owned"] != (action == "configure"):
        raise ConnectionError(
            f"连接 owner {action} 未达到后置条件: {value.get('state')}"
        )
    return "changed" if value["effect"] != "none" else "no-op"


def functional_checks(catalog: dict[str, Any], connections: dict, codex_home: Path) -> dict:
    """Run only explicitly requested native probes; never expose their response bodies."""
    result = {}
    with tempfile.TemporaryDirectory(prefix="pennix-functional-") as directory:
        project = Path(directory)
        (project / "example.py").write_text("def lifecycle_probe():\n    return 'ok'\n")
        for target, status in connections.items():
            if not status["selected"]:
                continue
            spec = catalog["configuration_targets"][target]
            command = spec.get("functional_command")
            if status["action"] != "keep" or not command:
                result[target] = {"state": "blocked", "detail": "本地未就绪或 owner 未声明功能核验入口"}
                continue
            try:
                command = _command({**spec, "command": command}, codex_home)
                command = [value.replace("$VERIFY_PROJECT", directory) for value in command]
                completed = subprocess.run(command, cwd=project, capture_output=True, timeout=300, check=False,
                                           env={**os.environ, "CODEX_HOME": str(codex_home)})
                passed = completed.returncode == 0
                if passed and target == "windsurf":
                    # The owner returns bounded paths/ranges, not source text.
                    # The probe's declaration is on line 1 of our own fixture.
                    report = json.loads(completed.stdout)
                    passed = (isinstance(report, dict) and report.get("status") == "complete"
                              and report.get("truncated") is False
                              and isinstance(report.get("candidates"), list)
                              and any(isinstance(row, dict) and row.get("path") == "example.py"
                                      and type(row.get("start_line")) is int and row["start_line"] == 1
                                      and type(row.get("end_line")) is int and 1 <= row["end_line"] <= 2
                                      and row.get("reason") == "local_range_validated"
                                      for row in report["candidates"]))
                result[target] = {"state": "passed" if passed else "failed",
                                  "exit_code": completed.returncode}
            except (ConnectionError, ValueError, OSError, subprocess.TimeoutExpired):
                result[target] = {"state": "failed", "detail": "owner 功能核验未完成"}
    return result
