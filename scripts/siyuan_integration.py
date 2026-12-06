"""Private, same-operation recovery for the SiYuan MCP owner."""
from __future__ import annotations

import re
import json
import tomllib

import owned_files as files


RECEIPT_KEYS = {"schema", "key", "codex_home", "desired_digest", "mcp", "baseline"}
TERMINAL = {"completed", "restored"}


def path():
    return files.state_root() / "native" / "siyuan-operation.json"


def read():
    value = files.read_json(path())
    if value is not None:
        if (not isinstance(value, dict) or type(value.get("schema")) is not int or value["schema"] != 1
                or not isinstance(value.get("state"), str)
                or value["state"] not in {"prepared", "writing", "pending", "restoring", *TERMINAL}
                or not isinstance(value.get("identity"), dict)
                or not isinstance(value.get("home"), str)
                or not isinstance(value.get("config_created"), bool)
                or not isinstance(value.get("effect"), str) or value["effect"] not in {"none", "changed"}
                or not all(isinstance(value.get(key), dict) and set(value[key]) == {"mcp", "receipt"}
                           and all(isinstance(item, str) and re.fullmatch(r"[0-9a-f]{64}", item)
                                   for item in value[key].values())
                           for key in ("before_fingerprint", "after_fingerprint"))):
            raise files.OwnershipError("SiYuan MCP 恢复记录无效；保留现场")
        if value["state"] not in TERMINAL and not all(key in value for key in ("before", "after")):
            raise files.OwnershipError("SiYuan MCP 私有基线缺失；保留现场")
        try:
            valid_identity = identity(value["identity"]) == value["identity"]
        except (KeyError, TypeError):
            valid_identity = False
        if not valid_identity:
            raise files.OwnershipError("SiYuan MCP 恢复身份无效")
        for name in ("before", "after"):
            if name in value and (
                    not isinstance(value[name], dict) or set(value[name]) != {"mcp", "receipt"}
                    or any(item is not None and not isinstance(item, dict) for item in value[name].values())):
                raise files.OwnershipError("SiYuan MCP 私有基线无效")
    return value


def pending():
    value = read()
    return value is not None and value["state"] not in TERMINAL


def identity(request):
    result = {key: request[key] for key in ("operation_id", "operation")}
    if (not isinstance(result["operation_id"], str)
            or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,199}", result["operation_id"]) is None
            or not isinstance(result["operation"], str) or result["operation"] not in {"configure", "unconfigure"}):
        raise files.OwnershipError("SiYuan MCP 操作身份无效")
    if request.get("desired_digest") is not None:
        result["desired_digest"] = request["desired_digest"]
    if result["operation"] == "configure" and (
            not isinstance(result.get("desired_digest"), str)
            or re.fullmatch(r"[0-9a-f]{64}", result["desired_digest"]) is None):
        raise files.OwnershipError("SiYuan MCP 候选身份无效")
    return result


def _save(value):
    files.replace(path(), files.json_bytes(value), files.read(path(), private=True))


def _receipt(native):
    value = native._read_receipt("siyuan")
    return None if value is None else {key: value[key] for key in RECEIPT_KEYS}


def _current(native, home):
    # A table containing only foreign fields has no managed MCP fields.
    return {"mcp": native._mcp_fields("siyuan", home) or None, "receipt": _receipt(native)}


def _fingerprint(native, value):
    return {key: native._digest({"value": item}) for key, item in value.items()}


def _bound(request, home):
    value = read()
    if value is None or value["identity"] != identity(request) or value["home"] != str(home):
        raise files.OwnershipError("SiYuan MCP 不属于同一操作、候选或 CODEX_HOME")
    return value


def validate(native, home, request, *, url=None, adopt=False):
    value = read()
    if value is not None and value["state"] not in TERMINAL:
        if value["identity"] != identity(request) or value["home"] != str(home):
            raise files.OwnershipError("另一个 SiYuan MCP 配对操作未结算")
        return value
    if value is not None and value["identity"]["operation_id"] == request["operation_id"]:
        return _bound(request, home)
    before = _current(native, home)
    record = before["receipt"]
    if record is not None and (
            record["codex_home"] != str(home) or before["mcp"] != record["mcp"]):
        raise files.OwnershipError("SiYuan MCP 归属或受管字段漂移")
    if request["operation"] == "configure":
        policy = native.mcp_policy("siyuan", home)
        if policy:
            raise files.OwnershipError(policy)
        want = native._desired("siyuan", home, enabled=True, siyuan_url=url)
        if record is None and native._server("siyuan", home) is not None and not (
                adopt and before["mcp"] == want["mcp"]):
            raise files.OwnershipError("SiYuan MCP 无法安全接管")
        after = {"mcp": want["mcp"], "receipt": {
            "schema": 1, "key": "siyuan", "codex_home": str(home),
            "desired_digest": native._digest(want), "mcp": want["mcp"],
            "baseline": record["baseline"] if record else before["mcp"],
        }}
    else:
        after = {"mcp": (record["baseline"] or None) if record else before["mcp"], "receipt": None}
    return {"schema": 1, "identity": identity(request), "home": str(home), "state": "prepared",
            "config_created": files.read(home / "config.toml") is None,
            "before": before, "after": after, "effect": "none" if before == after else "changed",
            "before_fingerprint": _fingerprint(native, before),
            "after_fingerprint": _fingerprint(native, after)}


def prepare(native, home, request, *, url=None, adopt=False):
    value = validate(native, home, request, url=url, adopt=adopt)
    previous = read()
    if previous is None or previous["identity"] != value["identity"]:
        _save(value)
    return observe(native, home, request)


def observe(native, home, request):
    value = _bound(request, home)
    if any(name in value and _fingerprint(native, value[name]) != value[name + "_fingerprint"]
           for name in ("before", "after")):
        raise files.OwnershipError("SiYuan MCP 私有基线与冻结指纹不符")
    current = _fingerprint(native, _current(native, home))
    before, after = value["before_fingerprint"], value["after_fingerprint"]
    if value["state"] in TERMINAL:
        expected = before if value["state"] == "restored" else after
        state = value["state"] if current == expected else "unknown"
    else:
        # These are the two forward checkpoints and their reverse compensation.
        known = all(current[key] in (before[key], after[key]) for key in current)
        state = ("unknown" if not known else "restoring" if value["state"] == "restoring"
                 else "pending" if current == after else "prepared" if current == before else "writing")
    if request["operation"] == "configure" and native.mcp_policy("siyuan", home):
        state = "unknown"
    return {"state": state, "effect": "unknown" if state == "unknown" else
            "restored" if state == "restored" else value["effect"] if current == after else "none"}


def _write_receipt(native, wanted, expected):
    target = native._receipt_path("siyuan")
    before = files.read(target, private=True)
    try:
        current = json.loads(before, object_pairs_hook=files.unique_pairs) if before is not None else {}
    except (ValueError, UnicodeError) as error:
        raise files.OwnershipError("SiYuan MCP 归属记录无效；保留现场") from error
    if not isinstance(current, dict):
        raise files.OwnershipError("SiYuan MCP 归属记录不是对象")
    actual = {key: current[key] for key in RECEIPT_KEYS if key in current}
    if (actual or None) != expected:
        raise files.OwnershipError("SiYuan MCP 归属在操作期间改变")
    result = {key: value for key, value in current.items() if key not in RECEIPT_KEYS}
    result.update(wanted or {})
    files.replace(target, files.json_bytes(result) if result else None, before)


def _apply(native, home, value, side):
    current = _current(native, home)
    if not all(current[key] in (value["before"][key], value["after"][key]) for key in current):
        raise files.OwnershipError("SiYuan MCP 受管字段冲突；保留私有恢复材料")
    if current["mcp"] != value[side]["mcp"]:
        native._mcp_edit("siyuan", home, value[side]["mcp"], current["mcp"])
    if side == "before" and value["config_created"]:
        target = home / "config.toml"
        raw = files.read(target)
        if raw is not None and not tomllib.loads(raw.decode()):
            files.replace(target, None, raw)
    # Recheck both owners' files after the config write, before changing the receipt.
    current = _current(native, home)
    if (current["mcp"] != value[side]["mcp"]
            or current["receipt"] not in (value["before"]["receipt"], value["after"]["receipt"])):
        raise files.OwnershipError("SiYuan MCP 写入期间出现外部冲突")
    if current["receipt"] != value[side]["receipt"]:
        _write_receipt(native, value[side]["receipt"], current["receipt"])
    if _current(native, home) != value[side]:
        raise files.OwnershipError("SiYuan MCP 写入后态不匹配")


def write(native, home, request):
    value = _bound(request, home)
    status = observe(native, home, request)
    if status["state"] in {"unknown", "restored", "restoring"}:
        raise files.OwnershipError("SiYuan MCP 无法按原候选继续写入")
    if value["state"] == "completed":
        return status
    value["state"] = "writing"
    _save(value)
    _apply(native, home, value, "after")
    value["state"] = "pending"
    _save(value)
    return observe(native, home, request)


def settle(native, home, request, resolution):
    value = _bound(request, home)
    status = observe(native, home, request)
    wanted = "completed" if resolution == "complete" else "restored"
    if status["state"] == "unknown" or value["state"] in TERMINAL and value["state"] != wanted:
        raise files.OwnershipError("SiYuan MCP 无法结算该操作；保留现场")
    if value["state"] not in TERMINAL:
        if resolution == "restore":
            value["state"] = "restoring"
            _save(value)
            _apply(native, home, value, "before")
        elif status["state"] != "pending":
            raise files.OwnershipError("SiYuan MCP 后态尚未完成")
        value["state"] = wanted
        _save(value)
    # Persist terminal identity before removing potentially sensitive baselines.
    if observe(native, home, request)["state"] != wanted:
        raise files.OwnershipError("SiYuan MCP 结算期间出现外部冲突")
    value.pop("before", None)
    value.pop("after", None)
    _save(value)
    return observe(native, home, request)
