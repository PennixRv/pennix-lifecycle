"""Ownership-aware adapters for native MCP integrations and shared hooks."""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tomllib
import tomlkit

import owned_files
import hook_integrations
import context_mode_integration as context_mode
import codegraph_integration as codegraph
import copilot_integrations as copilot
import siyuan_integration as siyuan
import sys


NativeIntegrationError = context_mode.ContextModeError


EVENTS = {"PreToolUse", "PostToolUse", "SessionStart", "PreCompact", "UserPromptSubmit", "Stop"}


def _receipt_path(key: str) -> Path:
    return owned_files.state_root() / "native" / f"{key}.json"


def _digest(value: dict) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _toml(path: Path) -> dict:
    raw = owned_files.read(path)
    try:
        return tomllib.loads(raw.decode("utf-8")) if raw is not None else {}
    except (UnicodeError, tomllib.TOMLDecodeError) as error:
        raise NativeIntegrationError(f"native owner 配置不是有效 TOML: {path}") from error


def _hooks(codex_home: Path) -> tuple[dict, bytes | None]:
    try:
        return hook_integrations.read_document(codex_home)
    except hook_integrations.HookError as error:
        raise NativeIntegrationError(str(error)) from error


def _marked(entry: object) -> bool:
    return isinstance(entry, dict) and isinstance(entry.get("hooks"), list) and any(
        isinstance(hook, dict) and "context-mode" in str(hook.get("command", ""))
        for hook in entry["hooks"]
    )


def _managed_hooks(document: dict) -> dict:
    return {event: selected for event, entries in document.get("hooks", {}).items()
            if (selected := [entry for entry in entries if _marked(entry)])}


def _edit_hooks(codex_home: Path, previous: dict, desired: dict, *, remove_empty: bool = False, dry_run: bool = False) -> None:
    document, before = _hooks(codex_home)
    if _managed_hooks(document) != previous:
        raise NativeIntegrationError("context-mode Hook 条目已漂移或由其他 owner 管理")
    hooks = context_mode.merge_hooks(document.get("hooks", {}), previous, desired)
    try:
        hook_integrations.preserve_foreign_trust(codex_home, document.get("hooks", {}), hooks, _marked)
    except hook_integrations.HookError as error:
        raise NativeIntegrationError(str(error)) from error
    if dry_run:
        return
    document["hooks"] = hooks
    if not hooks:
        document.pop("hooks", None)
    output = None if not document and remove_empty else owned_files.json_bytes(document)
    owned_files.replace(codex_home / "hooks.json", output, before)


def _context_target(codex_home: Path, receipt: dict | None = None, *, configure: bool = False) -> dict:
    path = receipt["mcp"].get("env", {}).get("PATH") if receipt else None
    if path is None and configure:
        path = context_mode.configured_path(codex_home)
    return context_mode.target(codex_home, path)


def _desired(key: str, codex_home: Path, *, enabled: bool, receipt: dict | None = None,
             configure: bool = False, siyuan_url: str | None = None) -> dict:
    if key not in {"codegraph", "context-mode", "siyuan"}:
        raise NativeIntegrationError(f"未知 native integration: {key}")
    value = {"key": key, "enabled": enabled, "codex_home": str(codex_home)}
    if key == "context-mode":
        value.update(_context_target(codex_home, receipt, configure=configure))
    elif key == "codegraph":
        value["mcp"] = {"command": _command(key), "args": ["serve", "--mcp"], "env": {"CODEGRAPH_MANAGED": "1"}}
        value.update(codegraph.target(sys.modules[__name__]))
    else:
        helper = Path.home() / ".agents/skills/pennix-skills/pennix-siyuan-knowledge/scripts/mcp_headers.py"
        # The stdlib-only helper outlives this release's private virtualenv.
        python = shutil.which("python3", path="/usr/bin")
        if python is None or not helper.is_file():
            raise NativeIntegrationError("SiYuan 本机 helper 不可用")
        url = siyuan_url
        if url is None:
            try:
                result = subprocess.run([python, str(helper), "--metadata"], capture_output=True, text=True, timeout=15, check=False)
            except (OSError, subprocess.TimeoutExpired) as error:
                raise NativeIntegrationError("SiYuan 本机连接 metadata 未完成；保留配置") from error
            try:
                url = json.loads(result.stdout)["url"]
                if result.returncode or not isinstance(url, str):
                    raise ValueError()
            except (ValueError, KeyError, TypeError) as error:
                raise NativeIntegrationError("SiYuan 本机连接 metadata 不可用") from error
        value["mcp"] = {"url": url, "http_headers_helper": shlex.join([python, str(helper)])}
    return value


def _read_receipt(key: str) -> dict | None:
    value = owned_files.read_json(_receipt_path(key))
    if value is None:
        return None
    if key == "context-mode":
        return context_mode.validate_receipt(value)
    if key == "codegraph":
        return codegraph.validate_receipt(value)
    fields = {"schema", "key", "codex_home", "desired_digest"}
    if key == "context-mode":
        fields |= {"mcp", "hooks", "hooks_file_created"}
    else:
        fields |= {"mcp", "baseline"}
    if key == "siyuan" and isinstance(value, dict) and not fields.intersection(value):
        return None
    if (not isinstance(value, dict) or (not fields <= set(value) if key == "siyuan" else set(value) != fields)
            or value.get("schema") != 1 or value.get("key") != key
            or not all(isinstance(value.get(name), str) for name in ("codex_home", "desired_digest"))):
        raise NativeIntegrationError(f"{key} native integration receipt 无效")
    if key == "siyuan":
        names = {"url", "http_headers_helper"}
        if (not isinstance(value["mcp"], dict) or set(value["mcp"]) != names
                or not all(isinstance(item, str) for item in value["mcp"].values())
                or value["baseline"] is not None and (
                    not isinstance(value["baseline"], dict) or not set(value["baseline"]) <= names
                    or not all(isinstance(item, str) for item in value["baseline"].values()))):
            raise NativeIntegrationError("SiYuan MCP 归属字段无效")
    if key == "context-mode" and (not isinstance(value["mcp"], dict) or not isinstance(value["hooks"], dict)
                                   or not isinstance(value["hooks_file_created"], bool)):
        raise NativeIntegrationError("context-mode 条目归属记录无效")
    return value


def _write_receipt(key: str, desired: dict, *, previous: bytes | None, hooks_file_created: bool = False, baseline: dict | None = None, trust: dict | None = None) -> None:
    record = {"schema": 1, "key": key, "codex_home": desired["codex_home"], "desired_digest": _digest(desired)}
    if key == "context-mode":
        record.update(schema=2, mcp=desired["mcp"], hooks=desired["hooks"], hooks_file_created=hooks_file_created,
                      trust=trust, skills=desired["skills"])
        if "skill_root" in desired:
            record.update(schema=3, skill_root=desired["skill_root"])
        if "skill_policy" in desired:
            root = desired.get("skill_root", str(Path(desired["codex_home"]) / "skills"))
            record.update(schema=4, skill_root=root, skill_policy=desired["skill_policy"])
    else:
        record.update(mcp=desired["mcp"], baseline=baseline)
        if key == "codegraph" and "hooks" in desired:
            record.update(schema=2, hooks=desired["hooks"], trust=trust, hooks_file_created=hooks_file_created)
    if key == "siyuan":
        record = {**(owned_files.read_json(_receipt_path(key)) or {}), **record}
    owned_files.replace(_receipt_path(key), owned_files.json_bytes(record), previous)


def _run(command: list[str], codex_home: Path, timeout: int = 600) -> None:
    try:
        result = subprocess.run(command, env={**os.environ, "CODEX_HOME": str(codex_home)},
                                capture_output=True, text=True, check=False, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise NativeIntegrationError("native owner 未完成") from error
    if result.returncode:
        raise NativeIntegrationError(f"native owner 拒绝操作（退出码 {result.returncode}）: {(result.stderr or result.stdout)[-2000:]}")


def _command(key: str) -> str:
    value = shutil.which("codex" if key == "context-mode" else key)
    if value is None:
        raise NativeIntegrationError(f"{key} native owner 不可用")
    return value


def _server(key: str, codex_home: Path) -> object:
    servers = _toml(codex_home / "config.toml").get("mcp_servers", {})
    if not isinstance(servers, dict):
        raise NativeIntegrationError("mcp_servers 不是 TOML table")
    return servers.get(key)


def _context_present(codex_home: Path) -> bool:
    document, _ = _hooks(codex_home)
    config = _toml(codex_home / "config.toml")
    plugins = config.get("plugins", {})
    if not isinstance(plugins, dict):
        raise NativeIntegrationError("plugins 不是 TOML table")
    plugin_enabled = any("context-mode" in name and isinstance(value, dict) and value.get("enabled", True)
                         for name, value in plugins.items())
    return _server("context-mode", codex_home) is not None or bool(_managed_hooks(document)) or plugin_enabled


def _context_matches(codex_home: Path, record: dict) -> bool:
    return context_mode.matches(sys.modules[__name__], codex_home, record)


def inspect(key: str, codex_home: Path, *, enabled: bool) -> dict[str, object]:
    if key == "aoe":
        return hook_integrations.inspect(key, codex_home, enabled=enabled)
    if key not in {"context-mode", "codegraph", "siyuan"}:
        raise NativeIntegrationError(f"未知 native integration: {key}")
    if key == "siyuan" and siyuan.pending():
        return {"state": "pending", "owned": True, "detail": "SiYuan MCP 配对操作未结算"}
    try:
        receipt = _read_receipt(key)
    except (NativeIntegrationError, owned_files.OwnershipError, OSError) as error:
        return {"state": "blocked", "owned": True, "detail": str(error), "available": False}
    policy = mcp_policy(key, codex_home) if enabled else None
    if policy:
        return {"state": "blocked", "owned": receipt is not None,
                "detail": policy, "configuration_owned": receipt is not None, "available": False}
    try:
        present = _context_present(codex_home) if key == "context-mode" else _server(key, codex_home) is not None
    except (NativeIntegrationError, owned_files.OwnershipError, OSError) as error:
        return {"state": "blocked", "owned": receipt is not None, "detail": str(error), "available": False}
    if receipt is None:
        return {"state": "external" if present else "absent", "owned": False, "detail": "native config has no lifecycle receipt" if present else "not configured"}
    if receipt["codex_home"] != str(codex_home):
        return {"state": "blocked", "owned": False, "detail": "native receipt belongs to another CODEX_HOME"}
    current = (_context_matches(codex_home, receipt) if key == "context-mode" else
               _mcp_fields(key, codex_home) == receipt["mcp"])
    if key == "codegraph":
        current = current and codegraph.matches(sys.modules[__name__], codex_home, receipt)
    if not current:
        return {"state": "drifted", "owned": True, "detail": "native owner configuration changed"}
    if not enabled:
        return {"state": "owned", "owned": True, "detail": "native integration receipt"}
    if key == "context-mode" and "PATH" not in receipt["mcp"].get("env", {}):
        return {"state": "update-required", "owned": True, "detail": "native MCP PATH requires explicit configuration"}
    desired = _desired(key, codex_home, enabled=True, receipt=receipt)
    return {"state": "current" if receipt["desired_digest"] == _digest(desired) else "update-required",
            "owned": True, "detail": ("native owner configuration; loaded MCP server generation and next model turn unverified; old-thread ACK is not proof"
                                     if key == "codegraph" else "native owner configuration")}


def mcp_policy(key: str, home: Path) -> str | None:
    server = _server(key, home)
    if not isinstance(server, dict):
        return None
    if server.get("enabled", True) is not True:
        return "MCP 被用户策略禁用；保留配置，不自动启用"
    required = {"codegraph": {"codegraph_explore"},
                "context-mode": {"ctx_execute", "ctx_index", "ctx_search"}}.get(key)
    allowed, denied = server.get("enabled_tools"), server.get("disabled_tools", [])
    if (allowed is not None and (not isinstance(allowed, list) or not all(isinstance(x, str) for x in allowed))
            or not isinstance(denied, list) or not all(isinstance(x, str) for x in denied)):
        return "MCP 工具过滤策略无效；保留用户字段"
    if required is None:
        restricted = allowed is not None or bool(denied)
    else:
        restricted = (allowed is not None and not required <= set(allowed)) or bool(required & set(denied))
    return "MCP 工具过滤限制所需能力；保留用户策略，不宣称可用" if restricted else None


def _mcp_add(codex_home: Path, expected: dict) -> None:
    if _server("context-mode", codex_home) is not None:
        raise NativeIntegrationError("拒绝覆盖已有 context-mode MCP")
    args = [_command("context-mode"), "mcp", "add", "context-mode"]
    for key, value in expected.get("env", {}).items():
        args += ["--env", f"{key}={value}"]
    _run([*args, "--", expected["command"], *expected.get("args", [])], codex_home)
    extras = {key: value for key, value in expected.items() if key not in {"command", "args", "env"}}
    if extras:
        path = codex_home / "config.toml"
        before = owned_files.read(path)
        document = tomlkit.parse(before.decode() if before else "")
        current = document.get("mcp_servers", {}).get("context-mode")
        core = {key: value for key, value in expected.items() if key in {"command", "args", "env"}}
        if current != core:
            raise NativeIntegrationError("native MCP add 结果与计划不一致")
        for key, value in extras.items():
            current[key] = value
        owned_files.replace(path, tomlkit.dumps(document).encode(), before)
    if _server("context-mode", codex_home) != expected:
        raise NativeIntegrationError("native MCP 写入后核验失败")


def _mcp_remove(codex_home: Path, expected: dict) -> None:
    if _server("context-mode", codex_home) != expected:
        raise NativeIntegrationError("context-mode MCP 发生漂移，拒绝移除")
    _run([_command("context-mode"), "mcp", "remove", "context-mode"], codex_home)


def _context_apply(codex_home: Path, desired: dict, receipt: dict | None, *, repair: bool = False) -> str:
    return context_mode.apply(sys.modules[__name__], codex_home, desired, receipt, repair=repair)


def _mcp_fields(key: str, home: Path) -> dict | None:
    return _managed_mcp_fields(key, _server(key, home))


def _managed_mcp_fields(key: str, server: object) -> dict | None:
    if server is None:
        return None
    if not isinstance(server, dict):
        raise NativeIntegrationError(f"{key} MCP 不是 table")
    names = ("url", "http_headers_helper") if key == "siyuan" else ("command", "args")
    result = {name: server[name] for name in names if name in server}
    if key == "codegraph" and "CODEGRAPH_MANAGED" in server.get("env", {}):
        result["env"] = {"CODEGRAPH_MANAGED": server["env"]["CODEGRAPH_MANAGED"]}
    return result


def can_adopt(key: str, home: Path) -> bool:
    if key == "aoe":
        return hook_integrations._read(key, home)[1] == hook_integrations.desired(key)
    if key == "codegraph":
        fields = _mcp_fields(key, home)
        return bool(fields and isinstance(fields.get("command"), str)
                    and Path(fields["command"]).name == "codegraph" and fields.get("args") == ["serve", "--mcp"])
    if key == "siyuan":
        current = _mcp_fields(key, home)
        expected = _desired(key, home, enabled=True)["mcp"]
        if current is None:
            return False
        try:
            actual_helper, helper = shlex.split(current["http_headers_helper"]), shlex.split(expected["http_headers_helper"])
            return (current["url"] == expected["url"] and len(actual_helper) == len(helper) == 2
                    and Path(actual_helper[0]).samefile(helper[0]) and actual_helper[1] == helper[1])
        except (OSError, ValueError, TypeError, KeyError):
            return False
    return False


def _mcp_edit(key: str, home: Path, fields: dict | None, expected: dict | None) -> None:
    path = home / "config.toml"
    before = owned_files.read(path)
    try:
        document = tomlkit.parse(before.decode() if before else "")
    except (UnicodeError, tomlkit.exceptions.ParseError) as error:
        raise NativeIntegrationError("native MCP 配置不是有效 UTF-8 TOML；保留现场") from error
    existing = document.get("mcp_servers", {})
    if not isinstance(existing, dict) or _managed_mcp_fields(key, existing.get(key)) != expected:
        raise NativeIntegrationError(f"{key} MCP 在操作期间改变")
    servers = document.setdefault("mcp_servers", tomlkit.table())
    server = servers.setdefault(key, tomlkit.table())
    if key == "codegraph":
        environment = server.get("env", {})
        if not isinstance(environment, dict):
            raise NativeIntegrationError("CodeGraph env 不是 table")
        wanted = (fields or {}).get("env", {})
        if "CODEGRAPH_MANAGED" in wanted:
            server.setdefault("env", tomlkit.table())["CODEGRAPH_MANAGED"] = wanted["CODEGRAPH_MANAGED"]
        elif "env" in server:
            server["env"].pop("CODEGRAPH_MANAGED", None)
            if not server["env"]:
                server.pop("env")
    for name in (("url", "http_headers_helper") if key == "siyuan" else ("command", "args")):
        if fields is not None and name in fields:
            server[name] = fields[name]
        else:
            server.pop(name, None)
    if not server:
        servers.pop(key, None)
    if not servers:
        document.pop("mcp_servers", None)
    owned_files.replace(path, tomlkit.dumps(document).encode(), before)


def apply(key: str, codex_home: Path, *, adopt: bool = False, repair: bool = False) -> str:
    if key == "aoe":
        return hook_integrations.apply(key, codex_home, adopt=adopt)
    status = inspect(key, codex_home, enabled=True)
    if key == "siyuan" and status["state"] == "pending":
        raise NativeIntegrationError("SiYuan MCP 必须从同一配对操作恢复")
    if status["state"] == "blocked" or status["state"] == "external" and not (adopt and can_adopt(key, codex_home)):
        raise NativeIntegrationError(f"{key} native 配置无法安全接管: {status['state']}")
    if status["state"] == "current":
        return "no-op"
    desired = _desired(key, codex_home, enabled=True, receipt=_read_receipt(key), configure=True)
    if key == "context-mode":
        return _context_apply(codex_home, desired, _read_receipt(key), repair=repair)
    if key == "codegraph":
        return codegraph.configure(sys.modules[__name__], codex_home, desired, _read_receipt(key))
    previous = owned_files.read(_receipt_path(key), private=True)
    receipt = _read_receipt(key)
    before = _mcp_fields(key, codex_home)
    baseline = receipt["baseline"] if receipt else before
    _mcp_edit(key, codex_home, desired["mcp"], before)
    try:
        _write_receipt(key, desired, previous=previous, baseline=baseline)
    except BaseException as error:
        _mcp_edit(key, codex_home, before, desired["mcp"])
        raise NativeIntegrationError("codegraph 归属记录失败，已撤回配置") from error
    if inspect(key, codex_home, enabled=True)["state"] != "current":
        raise NativeIntegrationError(f"{key} native owner 写入后核验失败")
    return "changed"


def unconfigure(key: str, codex_home: Path) -> str:
    if key == "aoe":
        return hook_integrations.apply(key, codex_home, remove=True)
    if key == "siyuan" and siyuan.pending():
        raise NativeIntegrationError("SiYuan MCP 必须从同一配对操作恢复")
    receipt = _read_receipt(key)
    if receipt is None:
        return "preserved"
    if receipt["codex_home"] != str(codex_home) or inspect(key, codex_home, enabled=False)["state"] != "owned":
        raise NativeIntegrationError(f"{key} native 配置无法安全撤回")
    path = _receipt_path(key)
    before = owned_files.read(path, private=True)
    if key == "context-mode":
        return context_mode.unconfigure(sys.modules[__name__], codex_home, receipt)
    if key == "codegraph":
        return codegraph.configure(sys.modules[__name__], codex_home, {}, receipt, remove=True)
    _mcp_edit(key, codex_home, receipt["baseline"], receipt["mcp"])
    try:
        if key == "siyuan":
            siyuan._write_receipt(sys.modules[__name__], None,
                {name: receipt[name] for name in siyuan.RECEIPT_KEYS})
        else:
            owned_files.replace(path, None, before)
    except BaseException:
        _mcp_edit(key, codex_home, receipt["mcp"], receipt["baseline"])
        raise
    return "changed"
