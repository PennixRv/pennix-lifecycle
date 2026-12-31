"""Small durable journal for lifecycle mutations and safe apply resumption."""
from __future__ import annotations

import hashlib
import re
import os
import uuid
from pathlib import Path

import owned_files


class JournalError(ValueError):
    pass


SCHEMA = 2
STATUSES = {"pending", "started", "verified", "unknown"}
STEP_ID = re.compile(r"[A-Za-z0-9_.:-]+")


def path() -> Path:
    return owned_files.state_root() / "apply-journal.json"


def digest(pathname: Path) -> str | None:
    raw = owned_files.read(pathname)
    return None if raw is None else hashlib.sha256(raw).hexdigest()


def _validate(value: object) -> dict:
    if not isinstance(value, dict):
        raise JournalError("生命周期 journal 格式无效")
    fields = {"schema", "command", "component", "config_digest", "lock_digest", "steps"}
    if set(value) != (fields if value.get("schema") == 1 else fields | {"transaction", "identity"}):
        raise JournalError("生命周期 journal 格式无效")
    if (type(value["schema"]) is not int or value["schema"] not in {1, SCHEMA}
            or not isinstance(value["command"], str) or value["command"] not in {"apply", "update", "update-all", "reconcile", "repair", "uninstall", "paseo-plugins"}
            or (value["component"] is not None and not isinstance(value["component"], str))
            or not isinstance(value["config_digest"], str) or not re.fullmatch(r"[0-9a-f]{64}", value["config_digest"])
            or (value["lock_digest"] is not None and (not isinstance(value["lock_digest"], str) or not re.fullmatch(r"[0-9a-f]{64}", value["lock_digest"])))
            or not isinstance(value["steps"], list) or not value["steps"]):
        raise JournalError("生命周期 journal 元数据无效")
    if value["schema"] == SCHEMA:
        if (not isinstance(value["transaction"], str) or not re.fullmatch(r"[0-9a-f]{32}", value["transaction"])
                or not isinstance(value["identity"], dict)
                or set(value["identity"]) != {"home", "codex_home", "state_root"}
                or any(not isinstance(path, str) or not Path(path).is_absolute() for path in value["identity"].values())):
            raise JournalError("生命周期 journal 事务或目标身份无效")
    seen = set()
    for step in value["steps"]:
        if (not isinstance(step, dict)
                or set(step) != {"id", "component", "action", "target", "status", "observed"}
                or not isinstance(step["id"], str) or not STEP_ID.fullmatch(step["id"])
                or step["id"] in seen or not isinstance(step["component"], str)
                or not isinstance(step["action"], str) or not isinstance(step["target"], dict)
                or not isinstance(step["status"], str) or step["status"] not in STATUSES
                or (step["observed"] is not None and not isinstance(step["observed"], dict))):
            raise JournalError("生命周期 journal 步骤无效")
        seen.add(step["id"])
    return value


def read() -> dict | None:
    value = owned_files.read_json(path())
    return None if value is None else _validate(value)


def _write(value: dict, before: bytes | None) -> None:
    _validate(value)
    owned_files.replace(path(), owned_files.json_bytes(value), before)


def start(command: str, component: str | None, config_digest: str,
          lock_digest: str | None, steps: list[dict]) -> dict:
    existing = read()
    if existing is not None:
        if not complete(existing):
            raise JournalError("存在未完成生命周期事务；不能覆盖")
        clear()
    value = {"schema": SCHEMA, "command": command, "component": component,
             "transaction": uuid.uuid4().hex,
             "identity": {"home": str(Path.home()), "codex_home": os.environ.get("CODEX_HOME", str(Path.home() / ".codex")),
                          "state_root": str(owned_files.state_root())},
             "config_digest": config_digest, "lock_digest": lock_digest,
             "steps": [{"id": step["id"], "component": step["component"],
                        "action": step["action"], "target": dict(step.get("target", {})),
                        "status": "pending", "observed": None} for step in steps]}
    _write(value, owned_files.read(path(), private=True))
    return value


def _replace(value: dict, step_id: str, *, status: str | None = None,
             target: dict | None = None, observed: dict | None = None) -> dict:
    if status is not None and status not in STATUSES:
        raise JournalError("生命周期 journal 状态无效")
    updated = {**value, "steps": [dict(step) for step in value["steps"]]}
    before = owned_files.read(path(), private=True)
    if before != owned_files.json_bytes(value):
        raise JournalError("生命周期 journal 在步骤更新前发生变化")
    for step in updated["steps"]:
        if step["id"] == step_id:
            if status is not None:
                step["status"] = status
            if target is not None:
                step["target"] = dict(target)
            if observed is not None:
                step["observed"] = dict(observed)
            _write(updated, before)
            return updated
    raise JournalError(f"生命周期 journal 缺少步骤: {step_id}")


def set_target(value: dict, step_id: str, target: dict) -> dict:
    return _replace(value, step_id, target=target)


def observe(value: dict, step_id: str, evidence: dict) -> dict:
    return _replace(value, step_id, observed={**(step(value, step_id)["observed"] or {}), **evidence})


def prepare_lock(pathname: Path, before: str | None, after: str, step_id: str | None = None) -> None:
    value = read()
    if value is None:
        return
    steps = [item for item in value["steps"] if item["id"] == step_id] if step_id else [
        item for item in value["steps"] if item["status"] in {"started", "unknown"}]
    if len(steps) != 1 or value["lock_digest"] != before:
        raise JournalError("写锁缺少同一事务的唯一步骤或前值检查点")
    item = steps[0]
    intent = {"path": str(pathname), "before": before, "after": after}
    observed = item["observed"] or {}
    if observed.get("lock_write", intent) != intent:
        raise JournalError("已有不同的未完成写锁意图")
    _replace(value, item["id"], observed={**observed, "lock_write": intent})


def recover_lock(value: dict, pathname: Path, step_id: str | None = None) -> dict:
    """Acknowledge only the write-ahead lock bytes from this exact transaction."""
    for item in value["steps"]:
        if step_id is not None and item["id"] != step_id:
            continue
        intent = (item["observed"] or {}).get("lock_write")
        if intent is None:
            continue
        if (not isinstance(intent, dict) or set(intent) != {"path", "before", "after"}
                or intent["path"] != str(pathname) or intent["before"] != value["lock_digest"]
                or not isinstance(intent["after"], str) or not re.fullmatch(r"[0-9a-f]{64}", intent["after"])):
            raise JournalError("写锁恢复意图与当前事务或目标不符")
        actual = digest(pathname)
        if actual not in {intent["before"], intent["after"]}:
            raise JournalError("锁文件不是同次写入的前值或目标，保留现场")
        if actual == intent["after"]:
            checkpoint_lock(actual)
            return read()
        observed = {key: val for key, val in item["observed"].items() if key != "lock_write"}
        return _replace(value, item["id"], observed=observed)
    return value


def checkpoint_lock(lock_digest: str) -> None:
    value = read()
    if value is not None:
        for item in value["steps"]:
            intent = (item["observed"] or {}).get("lock_write")
            if intent is not None:
                if intent["after"] != lock_digest:
                    raise JournalError("锁检查点不是已冻结的写入目标")
                item["observed"] = {key: val for key, val in item["observed"].items() if key != "lock_write"}
        value["lock_digest"] = lock_digest
        _write(value, owned_files.read(path(), private=True))


def replan(value: dict, steps: list[dict]) -> dict:
    if any(step["status"] not in {"pending", "verified"} for step in value["steps"]):
        raise JournalError("不能替换存在未知副作用的计划")
    verified_steps = [step for step in value["steps"] if step["status"] == "verified"]
    verified_ids = {step["id"] for step in verified_steps}
    pending = {step['id']: step for step in value['steps'] if step['status'] == 'pending'}
    remaining = []
    for step in steps:
        if step['id'] in verified_ids:
            continue
        previous = pending.get(step['id'])
        if previous and previous['target'] and not step['target']:
            if any(previous[key] != step[key] for key in ['component', 'action']):
                raise JournalError('重规划不能将冻结目标交给其他步骤')
            step = {**step, 'target': previous['target']}
        remaining.append({**step, 'status': 'pending', 'observed': None})
    updated = {**value, "steps": verified_steps + remaining}
    _write(updated, owned_files.json_bytes(value))
    return updated


def started(value: dict, step_id: str, *, observed: dict | None = None) -> dict:
    return _replace(value, step_id, status="started", observed=observed)


def verified(value: dict, step_id: str, observed: dict | None = None) -> dict:
    if (step(value, step_id)["observed"] or {}).get("lock_write"):
        raise JournalError("步骤仍有未结算的写锁意图，不能标为 verified")
    return _replace(value, step_id, status="verified", observed=observed or {})


def unknown(value: dict, step_id: str) -> dict:
    return _replace(value, step_id, status="unknown")


def rejected(value: dict, step_id: str, effect: str) -> dict:
    observed = step(value, step_id)["observed"] or {}
    if effect not in {"none", "restored"}:
        return _replace(value, step_id, status="unknown", observed={**observed, "effect": "unknown"})
    return _replace(value, step_id, status="pending", observed={**observed, "effect": effect})


def retry(value: dict, step_id: str) -> dict:
    if step(value, step_id)["status"] != "unknown":
        raise JournalError("only an unknown step can be retried after owner verification")
    return _replace(value, step_id, status="pending")


def step(value: dict, step_id: str) -> dict:
    for item in value["steps"]:
        if item["id"] == step_id:
            return item
    raise JournalError(f"生命周期 journal 缺少步骤: {step_id}")


def close_rejected(value: dict) -> None:
    """Archive an owner-proven rejection without calling its target applied."""
    if read() != value or not rejected_complete(value):
        raise JournalError("未证明全部步骤无副作用或已恢复；保留事务")
    _archive(value)


def rejected_complete(value: dict) -> bool:
    """A resolved rejection may include later steps that never started."""
    return bool(value["steps"]) and any(
        (item.get("observed") or {}).get("effect") in {"none", "restored"} for item in value["steps"]
    ) and all(item["status"] == "pending" and not (item.get("observed") or {}).get("lock_write")
              and (item["observed"] is None or item["observed"].get("effect") in {"none", "restored"})
              for item in value["steps"])


def clear() -> None:
    value = read()
    if value is not None and not complete(value):
        raise JournalError("未知或未完成事务不能清除")
    _archive(value)


def _archive(expected: dict | None) -> None:
    journal_path = path()
    before = owned_files.read(journal_path, private=True)
    if before is None and expected is not None:
        raise JournalError("归档前事务消失；未登记恢复完成")
    if before is not None:
        value = read()
        if value != expected:
            raise JournalError("归档前事务已变化；保留现场")
        transaction = value.get("transaction", hashlib.sha256(before).hexdigest()[:32])
        archive = owned_files.state_root() / "transactions" / f"{transaction}.json"
        previous = owned_files.read(archive, private=True)
        if previous is not None and previous != before:
            raise JournalError("事务处置证据已存在且不匹配")
        owned_files.replace(archive, before, previous)
        owned_files.replace(journal_path, None, before)


def complete(value: dict) -> bool:
    return all(item["status"] == "verified" and not (item.get("observed") or {}).get("lock_write")
               for item in value["steps"])


def plan_ids(value: dict) -> tuple[str, ...]:
    return tuple(item["id"] for item in value["steps"])
