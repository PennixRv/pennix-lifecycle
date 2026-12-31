"""Install or remove the one active lifecycle release."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import tempfile
import hashlib
import json
import re
import stat
import uuid
import shlex
import tomllib

import owned_files
import runtime_environment
import candidates
import apply_journal


ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ("pennix", "scripts", "references", "config", "templates", "VERSION")
OLD_RELEASE_CONTENTS = {".gitignore", "README.md", "bootstrap.sh", "config", "pennix", "references", "scripts", "templates", "tests"}
VERSION_NAME = re.compile(r"^(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)$")


class ReleaseError(RuntimeError):
    pass


def _locations() -> tuple[Path, Path]:
    data = owned_files.xdg_home("XDG_DATA_HOME", Path.home() / ".local/share")
    return data / "pennix-lifecycle" / "releases", Path.home() / ".local/bin/pennix"


def _receipt_path() -> Path:
    return owned_files.state_root() / "release.json"


def _switch_path() -> Path:
    return owned_files.state_root() / "release-switch.json"


def _removal_inventory(root: Path) -> dict:
    owned_files.safe_path(root)
    inventory = {}
    if not root.exists() and not root.is_symlink():
        return inventory
    for path in [root, *sorted(root.rglob("*"))]:
        info = path.lstat()
        if info.st_uid != os.getuid():
            raise ReleaseError("待清理发行的文件归属改变")
        mode = stat.S_IMODE(info.st_mode)
        if stat.S_ISLNK(info.st_mode):
            value = ["link", mode, str(path.readlink())]
        elif stat.S_ISDIR(info.st_mode):
            value = ["directory", mode]
        elif stat.S_ISREG(info.st_mode):
            value = ["file", mode, hashlib.sha256(path.read_bytes()).hexdigest()]
        else:
            raise ReleaseError("待清理发行包含特殊文件")
        inventory[str(path.relative_to(root))] = value
    return inventory


def _remove_frozen(root: Path, inventory: dict) -> None:
    actual = _removal_inventory(root)
    if not inventory or any(inventory.get(name) != value for name, value in actual.items()):
        raise ReleaseError("待清理发行发生外部修改；保留恢复意图和剩余文件")
    if actual:
        shutil.rmtree(root)
        owned_files.sync_directory(root.parent)


def _finish_cleanup(pending: dict, releases: Path) -> None:
    for name, inventory in pending.get("cleanup", {}).items():
        root = Path(name)
        if root.parent != releases or not VERSION_NAME.fullmatch(root.name) or root == Path(pending["after"]["path"]):
            raise ReleaseError("发行清理意图越界或指向活动发行")
        _remove_frozen(root, inventory)
    owned_files.replace(_switch_path(), None, owned_files.read(_switch_path(), private=True))


def transaction_status() -> dict:
    pending = owned_files.read_json(_switch_path())
    if pending is None:
        return {"state": "idle"}
    if not isinstance(pending, dict):
        raise ReleaseError("发行事务记录无效；保留现场")
    operation = pending.get("operation", "switch")
    result = {"state": "pending", "operation": operation, "version": pending.get("version")}
    if operation == "uninstall":
        result["recover_with"] = "bootstrap.sh uninstall"
    elif operation in {"switch", "runtime"} and VERSION_NAME.fullmatch(str(pending.get("version", ""))):
        result["recover_with"] = f"bootstrap.sh install --release v{pending['version']}"
    return result


def _recover_runtime(pending, version, source_digest, releases, entry, *, rollback=False):
    target = releases / version
    record = _receipt(owned_files.read(_receipt_path(), private=True))
    fields = {"schema", "operation", "version", "source_digest", "previous_link", "before", "after",
              "before_manifest", "after_manifest", "backup", "interrupted"}
    if (not isinstance(pending, dict) or set(pending) != fields or pending["schema"] != 1
            or pending["version"] != version or pending["source_digest"] != source_digest
            or not entry.is_symlink() or str(entry.readlink()) != pending["previous_link"]
            or entry.resolve(strict=True) != target / "pennix" or _runtime_digest(target) != source_digest
            or record not in (pending["before"], pending["after"])
            or not isinstance(pending["backup"], dict)
            or not re.fullmatch(r"[0-9a-f]{32}", str(pending["interrupted"]))):
        raise ReleaseError("同版工具运行环境事务身份不同；保留现场")
    environment = target / runtime_environment.DIRECTORY
    manifest = target / runtime_environment.MANIFEST
    backup = target / ".runtime-previous"
    if {item.name for item in target.iterdir()} - set(RUNTIME) - {environment.name, manifest.name, backup.name}:
        raise ReleaseError("工具运行环境目录有未知文件；保留现场")
    before_manifest = pending["before_manifest"]
    after_manifest = pending["after_manifest"]
    current_manifest = owned_files.read_json(manifest)
    if current_manifest not in (None, before_manifest, after_manifest):
        raise ReleaseError("工具运行环境记录已被修改；保留现场")
    present_backup = _removal_inventory(backup)
    if pending["after"] is not None and (not rollback or record == pending["after"]):
        expected_after = _receipt(owned_files.json_bytes(pending["after"]))
        if (not isinstance(after_manifest, dict) or expected_after["path"] != str(target)
                or expected_after["version"] != version or runtime_environment.digest(environment) != after_manifest.get("digest")
                or any(pending["backup"].get(name) != value for name, value in present_backup.items())
                or record != expected_after and present_backup != pending["backup"]):
            raise ReleaseError("已核验的新工具运行环境发生变化；保留现场")
        owned_files.replace(manifest, owned_files.json_bytes(after_manifest), owned_files.read(manifest, private=True))
        if _installed_digest(target, allow_backup=True) != pending["after"]["digest"]:
            raise ReleaseError("工具运行环境后置归属不同；保留现场")
        owned_files.replace(_receipt_path(), owned_files.json_bytes(pending["after"]),
                            owned_files.read(_receipt_path(), private=True))
        if present_backup:
            _remove_frozen(backup, pending["backup"])
    else:
        before_runtime = pending["backup"]
        if present_backup and present_backup != before_runtime:
            raise ReleaseError("旧工具运行环境备份发生变化；保留现场")
        if present_backup or not before_runtime:
            if _removal_inventory(environment):
                interrupted = releases.parent / f"runtime-interrupted-{pending['interrupted']}"
                owned_files.safe_path(interrupted)
                if interrupted.exists():
                    raise ReleaseError("已保全的中断运行环境与现状冲突")
                os.replace(environment, interrupted)
                owned_files.sync_directory(interrupted.parent)
            if present_backup:
                os.replace(backup, environment)
                owned_files.sync_directory(target)
        elif _removal_inventory(environment) != before_runtime:
            raise ReleaseError("旧工具运行环境与恢复记录不同；保留现场")
        owned_files.replace(manifest, owned_files.json_bytes(before_manifest) if before_manifest else None,
                            owned_files.read(manifest, private=True))
    owned_files.replace(_switch_path(), None, owned_files.json_bytes(pending))


def _rebuild_runtime(target, entry, source_digest, previous_receipt):
    environment = target / runtime_environment.DIRECTORY
    manifest = target / runtime_environment.MANIFEST
    backup = target / ".runtime-previous"
    pending = {"schema": 1, "operation": "runtime", "version": target.name, "source_digest": source_digest,
               "previous_link": str(entry.readlink()), "before": _receipt(previous_receipt), "after": None,
               "before_manifest": owned_files.read_json(manifest), "after_manifest": None,
               "backup": _removal_inventory(environment), "interrupted": uuid.uuid4().hex}
    owned_files.replace(_switch_path(), owned_files.json_bytes(pending), None)
    if pending["backup"]:
        os.replace(environment, backup)
        owned_files.sync_directory(target)
    owned_files.replace(manifest, None, owned_files.read(manifest, private=True))

    def seal(record):
        before = owned_files.json_bytes(pending)
        digest = hashlib.sha256(owned_files.json_bytes(record)).hexdigest()
        pending["after_manifest"] = record
        pending["after"] = {"schema": 1, "version": target.name, "path": str(target),
                            "digest": hashlib.sha256((source_digest + digest).encode()).hexdigest()}
        owned_files.replace(_switch_path(), owned_files.json_bytes(pending), before)

    try:
        runtime_environment.prepare(target, seal=seal)
        _recover_runtime(pending, target.name, source_digest, target.parent, entry)
    except Exception:
        _recover_runtime(owned_files.read_json(_switch_path()), target.name, source_digest, target.parent, entry,
                         rollback=True)
        raise


def _recover_switch(version: str, source_digest: str, releases: Path, entry: Path) -> bool:
    pending = owned_files.read_json(_switch_path())
    if pending is None:
        return False
    if isinstance(pending, dict) and pending.get("operation") == "uninstall":
        raise ReleaseError("发行卸载未完成；须从可信发行包续接卸载，不能安装覆盖")
    if isinstance(pending, dict) and pending.get("operation") == "runtime":
        _recover_runtime(pending, version, source_digest, releases, entry)
        return True
    fields = {"schema", "version", "source_digest", "before", "after", "previous_link"}
    if (not isinstance(pending, dict) or set(pending) not in (fields, fields | {"cleanup"}) or pending["schema"] != 1
            or not isinstance(pending.get("cleanup", {}), dict)
            or pending["version"] != version or pending["source_digest"] != source_digest):
        raise ReleaseError("发行切换未完成；须用同一固定新发行 bootstrap 续接")
    after = pending["after"]
    before = pending["before"]
    if not isinstance(after, dict) or _receipt(owned_files.json_bytes(after)) != after:
        raise ReleaseError("发行切换目标归属记录无效")
    if before is not None:
        _receipt(owned_files.json_bytes(before))
    target = releases / version
    if (after["path"] != str(target) or after["version"] != version
            or _runtime_digest(target) != source_digest or _installed_digest(target) != after["digest"]):
        raise ReleaseError("发行切换目标内容漂移；保留现场")
    previous = pending["previous_link"]
    if previous is not None:
        if not isinstance(previous, str):
            raise ReleaseError("发行切换前入口无效")
        old = (entry.parent / previous).resolve()
        if old.parent.parent != releases or old.name != "pennix":
            raise ReleaseError("发行切换前入口越界")
        if before is not None and (before["path"] != str(old.parent) or
                str(old.parent) not in pending.get("cleanup", {}) and _installed_digest(old.parent) != before["digest"]):
            raise ReleaseError("发行切换前内容漂移")
    if entry.is_symlink():
        if entry.resolve(strict=True) != target / "pennix" and str(entry.readlink()) != previous:
            raise ReleaseError("发行切换入口被其他 writer 修改")
    elif entry.exists() or previous is not None:
        raise ReleaseError("发行切换入口不匹配")
    raw = owned_files.read(_receipt_path(), private=True)
    if _receipt(raw) not in [before, after]:
        raise ReleaseError("发行切换归属记录被其他 writer 修改")
    link = entry.parent / f".pennix.{os.getpid()}.recover"
    if link.exists() or link.is_symlink():
        raise ReleaseError("发行恢复暂存入口已存在")
    link.symlink_to(target / "pennix")
    os.replace(link, entry)
    owned_files.replace(_receipt_path(), owned_files.json_bytes(after), raw)
    _finish_cleanup(pending, releases)
    return True


def _receipt(raw: bytes | None) -> dict | None:
    if raw is None:
        return None
    try:
        value = json.loads(raw, object_pairs_hook=owned_files.unique_pairs)
    except (ValueError, UnicodeError) as error:
        raise ReleaseError("当前发行归属记录无效") from error
    if (not isinstance(value, dict) or set(value) != {"schema", "version", "path", "digest"}
            or value["schema"] != 1 or not all(isinstance(value[key], str) for key in ("version", "path", "digest"))):
        raise ReleaseError("当前发行归属记录格式无效")
    return value


def _version(source: Path) -> str:
    try:
        version = (source / "VERSION").read_text(encoding="ascii").strip()
    except OSError as error:
        raise ReleaseError("发行包缺少 VERSION") from error
    if not VERSION_NAME.fullmatch(version):
        raise ReleaseError("发行版本号无效")
    return version


def _runtime_digest(path: Path) -> str:
    if not (path / "pennix").is_file() or not os.access(path / "pennix", os.X_OK):
        raise ReleaseError("发行包缺少可执行入口 pennix")
    digest = hashlib.sha256()
    for name in RUNTIME:
        item = path / name
        if item.is_symlink() or not item.exists():
            raise ReleaseError(f"发行包运行文件缺失或为符号链接: {name}")
        digest.update(name.encode() + b"\0")
        if item.is_dir():
            digest.update(owned_files.digest(item).encode())
        else:
            info = item.stat()
            if not item.is_file() or info.st_uid != os.getuid() or info.st_mode & 0o022:
                raise ReleaseError(f"发行文件类型、归属或权限不安全: {name}")
            digest.update(str(info.st_mode & 0o111).encode() + b"\0")
            digest.update(hashlib.sha256(item.read_bytes()).digest())
    return digest.hexdigest()


def _active_target(entry: Path, releases: Path) -> Path | None:
    if not entry.exists() and not entry.is_symlink():
        return None
    if not entry.is_symlink():
        raise ReleaseError(f"拒绝覆盖非本工具符号链接: {entry}")
    target = entry.resolve(strict=True)
    if target.parent.parent != releases or target.name != "pennix":
        raise ReleaseError(f"现有入口未指向本工具发行目录: {entry}")
    current_digest = _installed_digest(target.parent)
    stored = _receipt(owned_files.read(_receipt_path(), private=True))
    if stored is None and {item.name for item in target.parent.iterdir()} == OLD_RELEASE_CONTENTS:
        return target.parent
    if stored != {"schema": 1, "version": target.parent.name, "path": str(target.parent), "digest": current_digest}:
        raise ReleaseError("当前发行与唯一归属记录不匹配；拒绝覆盖或删除")
    return target.parent


def _installed_digest(path: Path, *, allow_backup=False) -> str:
    if path.is_symlink() or not path.is_dir() or not VERSION_NAME.fullmatch(path.name):
        raise ReleaseError(f"非受管发行目录: {path}")
    contents = {item.name for item in path.iterdir()}
    if allow_backup:
        contents.discard(".runtime-previous")
    if contents == OLD_RELEASE_CONTENTS:
        # Only recognize complete old installations for removal, never run or copy them.
        if not os.access(path / "pennix", os.X_OK):
            raise ReleaseError("旧发行缺少可执行入口")
        return owned_files.digest(path)
    has_runtime = contents == set(RUNTIME) | {runtime_environment.DIRECTORY, runtime_environment.MANIFEST}
    if contents != set(RUNTIME) and not has_runtime or _version(path) != path.name:
        raise ReleaseError(f"发行目录包含非发行资源，拒绝自动清理: {path}")
    source = _runtime_digest(path)
    if has_runtime:
        return hashlib.sha256((source + runtime_environment.verify(path)).encode()).hexdigest()
    return source


def _assert_release_tree(releases: Path, *allowed: Path | None) -> dict[Path, str]:
    allowed_paths = {path for path in allowed if path is not None}
    inactive = {}
    for item in releases.iterdir():
        if item in allowed_paths:
            continue
        if item.is_symlink() or not item.is_dir() or not VERSION_NAME.fullmatch(item.name):
            raise ReleaseError(f"发行目录包含未知或不安全资源，拒绝自动清理: {item}")
        inactive[item] = _installed_digest(item)
    return inactive


def _install(source: Path, *, rollback=False) -> str:
    source = source.resolve(strict=True)
    version = _version(source)
    source_digest = _runtime_digest(source)
    releases, entry = _locations()
    releases.mkdir(parents=True, mode=0o700, exist_ok=True)
    owned_files.safe_path(releases)
    if releases.stat().st_uid != os.getuid():
        raise ReleaseError("发行目录不属于当前用户")
    entry.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    owned_files.safe_path(entry.parent)
    if entry.parent.stat().st_uid != os.getuid():
        raise ReleaseError("入口目录不属于当前用户")

    resumed = _recover_switch(version, source_digest, releases, entry)
    current = _active_target(entry, releases)
    if current and VERSION_NAME.fullmatch(current.name):
        descending = tuple(map(int, version.split("."))) < tuple(map(int, current.name.split(".")))
        if descending != rollback and not (resumed and version == current.name):
            raise ReleaseError("普通安装禁止隐式降级；回退必须指定更旧的同源固定发行")
    elif rollback:
        raise ReleaseError("没有可核验的活动发行，无法回退")
    current_digest = _installed_digest(current) if current else None
    receipt_path = _receipt_path()
    previous_receipt = owned_files.read(receipt_path, private=True)
    if current is None and previous_receipt is not None:
        raise ReleaseError("存在无活动入口的发行归属记录；拒绝覆盖")
    target = releases / version
    created_target = False
    inactive = _assert_release_tree(releases, current, target)
    if current and current != target:
        stored = _receipt(previous_receipt)
        if _installed_digest(current) != current_digest or (stored is not None and current_digest != stored["digest"]):
            raise ReleaseError("旧发行内容发生变化；拒绝切换发行")
    if target.exists():
        if _runtime_digest(target) != source_digest:
            raise ReleaseError(f"目标发行目录已存在且不能安全复用: {target}")
        if current == target:
            if runtime_environment.rebuild_needed(target):
                _rebuild_runtime(target, entry, source_digest, previous_receipt)
            if inactive:
                active_receipt = owned_files.read_json(receipt_path)
                pending = {"schema": 1, "version": version, "source_digest": source_digest,
                           "before": active_receipt, "after": active_receipt,
                           "previous_link": str(entry.readlink()), "cleanup": {}}
                for item, expected in inactive.items():
                    if _installed_digest(item) != expected:
                        raise ReleaseError("非活动发行在清理前发生变化")
                    pending["cleanup"][str(item)] = _removal_inventory(item)
                owned_files.replace(_switch_path(), owned_files.json_bytes(pending), None)
                _finish_cleanup(pending, releases)
            return f"current {version}"
    else:
        staging = Path(tempfile.mkdtemp(prefix=f".{version}.", dir=releases))
        try:
            for name in RUNTIME:
                item = source / name
                if item.is_symlink() or not item.exists():
                    raise ReleaseError(f"发行包运行文件缺失或为符号链接: {name}")
                destination = staging / name
                if item.is_dir():
                    shutil.copytree(item, destination, symlinks=False,
                                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
                else:
                    shutil.copy2(item, destination, follow_symlinks=False)
            if _runtime_digest(staging) != source_digest:
                raise ReleaseError("暂存发行内容核验失败")
            os.replace(staging, target)
            created_target = True
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise

    try:
        runtime_environment.prepare(target)
    except BaseException:
        if created_target and _runtime_digest(target) == source_digest and {item.name for item in target.iterdir()} == set(RUNTIME):
            shutil.rmtree(target)
        raise
    installed_digest = _installed_digest(target)
    link = entry.parent / f".pennix.{os.getpid()}.tmp"
    link.symlink_to(target / "pennix")
    previous = entry.readlink() if entry.is_symlink() else None
    record = owned_files.json_bytes({
        "schema": 1, "version": version, "path": str(target), "digest": installed_digest,
    })
    if current and current != target:
        inactive[current] = current_digest
    cleanup = {}
    for item, expected in inactive.items():
        if _installed_digest(item) != expected:
            raise ReleaseError("旧发行在切换前发生变化")
        cleanup[str(item)] = _removal_inventory(item)
    switch = owned_files.json_bytes({"schema": 1, "version": version, "source_digest": source_digest,
        "before": _receipt(previous_receipt), "after": json.loads(record),
        "previous_link": str(previous) if previous is not None else None, "cleanup": cleanup})
    owned_files.replace(_switch_path(), switch, None)
    try:
        os.replace(link, entry)
        if entry.resolve(strict=True) != target / "pennix":
            raise ReleaseError("入口切换核验失败")
        owned_files.replace(receipt_path, record, previous_receipt)
    except BaseException:
        link.unlink(missing_ok=True)
        if previous is not None:
            restore = entry.parent / f".pennix.{os.getpid()}.restore"
            restore.symlink_to(previous)
            os.replace(restore, entry)
        else:
            entry.unlink(missing_ok=True)
        if owned_files.read(receipt_path, private=True) != previous_receipt:
            try:
                owned_files.replace(receipt_path, previous_receipt, owned_files.read(receipt_path, private=True))
            except (OSError, owned_files.OwnershipError) as error:
                raise ReleaseError("入口已恢复，但归属记录恢复失败；保留现场核验") from error
        owned_files.replace(_switch_path(), None, switch)
        if current and current != target:
            raise ReleaseError("入口切换失败；原发行版已恢复")
        raise

    try:
        _finish_cleanup(json.loads(switch), releases)
    except BaseException as error:
        raise ReleaseError("新发行已生效，旧发行清理未完成；保留同次切换意图") from error
    return f"installed {version}"


def _assert_no_command_consumers() -> None:
    releases, entry = _locations()
    homes = {Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex")))}
    registered = owned_files.read_json(owned_files.shared_root() / "target.json")
    if registered is not None:
        if (not isinstance(registered, dict) or registered.get("schema") != 1
                or set(registered) != {"schema", "home", "codex_home", "state_root"}
                or registered.get("home") != str(Path.home())
                or registered.get("state_root") != str(owned_files.state_root())
                or not isinstance(registered.get("codex_home"), str)
                or not Path(registered["codex_home"]).is_absolute()):
            raise ReleaseError("Lifecycle 目标登记无法核验；保留工具入口")
        homes.add(Path(registered["codex_home"]))
    if any(not home.is_absolute() or ".." in home.parts for home in homes):
        raise ReleaseError("原生配置目录无效；保留工具入口")

    def uses_owner(command: str, depth: int = 0) -> bool:
        if depth > 3:
            raise ReleaseError("原生命令嵌套过深，不能证明可卸载")
        if command == str(entry):
            return True
        try:
            words = shlex.split(command)
        except ValueError as error:
            raise ReleaseError("原生命令格式损坏，不能证明可卸载") from error
        executable = 0
        while executable < len(words) and (
                words[executable] in {"exec", "command", "env"} or words[executable].startswith("-")
                or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", words[executable])):
            executable += 1
        for word in words[executable:executable + 1]:
            expanded = word.replace("$HOME/", str(Path.home()) + "/").replace("${HOME}/", str(Path.home()) + "/")
            if expanded in {"pennix", str(entry)} or expanded.startswith(str(releases) + "/"):
                return True
        if executable < len(words) and Path(words[executable]).name.startswith(("python", "node")):
            for argument in words[executable + 1:]:
                if argument in {"-c", "-m", "-e", "--eval", "--print"}:
                    break
                if argument.startswith("-"):
                    continue
                expanded = argument.replace("$HOME/", str(Path.home()) + "/").replace("${HOME}/", str(Path.home()) + "/")
                if expanded.startswith(str(releases) + "/"):
                    return True
                break
        return any(uses_owner(words[index + 1], depth + 1)
                   for index, word in enumerate(words[:-1]) if word in {"-c", "-lc"})

    def visit(value, location: str) -> None:
        if isinstance(value, dict):
            command = value.get("command")
            if isinstance(command, str) and uses_owner(command):
                raise ReleaseError(f"仍有原生命令消费者引用 Lifecycle：{location}；先由配置或 Hook owner 撤回")
            if isinstance(command, str) and Path(command).name.startswith(("python", "node")) and isinstance(value.get("args"), list):
                if any(isinstance(item, str) and item.startswith(str(releases) + "/") for item in value["args"]):
                    raise ReleaseError(f"仍有原生命令消费者引用 Lifecycle：{location}；先由配置 owner 撤回")
            for key, child in value.items():
                visit(child, f"{location}.{key}")
        elif isinstance(value, list):
            for index, child in enumerate(value):
                visit(child, f"{location}[{index}]")

    for home in sorted(homes):
        for name, parser in (("config.toml", tomllib.loads), ("hooks.json", json.loads)):
            raw = owned_files.read(home / name)
            if raw is None:
                continue
            try:
                value = parser(raw.decode("utf-8"))
            except (ValueError, UnicodeError) as error:
                raise ReleaseError(f"原生配置无法核验：{home / name}；保留工具入口") from error
            visit(value, str(home / name))


def _uninstall() -> str:
    _assert_no_command_consumers()
    releases, entry = _locations()
    pending = owned_files.read_json(_switch_path())
    if pending is not None:
        return _resume_uninstall(pending, releases, entry)
    current = _active_target(entry, releases)
    if current is None:
        if (owned_files.read(_receipt_path(), private=True) is not None
                or releases.exists() and any(releases.iterdir())):
            raise ReleaseError("存在无活动入口的发行资产或归属记录，且没有同次卸载意图；保留现场")
        return "absent"
    receipt_path = _receipt_path()
    previous_receipt = owned_files.read(receipt_path, private=True)
    inactive = _assert_release_tree(releases, current)
    if inactive:
        raise ReleaseError("存在非活动发行；先安装当前发行收敛后再卸载")
    previous_link = entry.readlink()
    tombstone = releases / f".remove-{current.name}"
    if tombstone.exists() or tombstone.is_symlink():
        raise ReleaseError("发行卸载暂存路径已存在")
    pending = {"schema": 1, "operation": "uninstall", "before": _receipt(previous_receipt),
               "path": str(current), "previous_link": str(previous_link),
               "inventory": _removal_inventory(current)}
    owned_files.replace(_switch_path(), owned_files.json_bytes(pending), None)
    return _resume_uninstall(pending, releases, entry)


def _resume_uninstall(pending: dict, releases: Path, entry: Path) -> str:
    if (not isinstance(pending, dict)
            or set(pending) != {"schema", "operation", "before", "path", "previous_link", "inventory"}
            or pending["schema"] != 1 or pending["operation"] != "uninstall"
            or not isinstance(pending["path"], str) or not isinstance(pending["previous_link"], str)
            or not isinstance(pending["inventory"], dict)):
        raise ReleaseError("存在未完成发行切换；先以同一固定新发行续接")
    current = Path(pending["path"])
    before = pending["before"]
    if before is not None:
        _receipt(owned_files.json_bytes(before))
    if (current.parent != releases or not VERSION_NAME.fullmatch(current.name)
            or before is not None and (before["path"] != str(current) or before["version"] != current.name)
            or (entry.parent / pending["previous_link"]).resolve() != current / "pennix"):
        raise ReleaseError("卸载恢复目标或原入口身份不同")
    tombstone = releases / f".remove-{current.name}"
    if entry.is_symlink():
        if str(entry.readlink()) != pending["previous_link"]:
            raise ReleaseError("卸载期间入口发生外部修改")
    elif entry.exists():
        raise ReleaseError("卸载期间入口被外部文件替换")
    receipt_path = _receipt_path()
    raw = owned_files.read(receipt_path, private=True)
    if _receipt(raw) not in [None, before]:
        raise ReleaseError("卸载期间归属记录发生外部修改")
    if current.exists() or current.is_symlink():
        if tombstone.exists() or tombstone.is_symlink() or _removal_inventory(current) != pending["inventory"]:
            raise ReleaseError("卸载前发行或墓碑内容改变")
        os.replace(current, tombstone)
        owned_files.sync_directory(releases)
    # Check all remaining bytes before withdrawing the still-visible entry or receipt.
    actual = _removal_inventory(tombstone)
    if not pending["inventory"] or any(pending["inventory"].get(name) != value for name, value in actual.items()):
        raise ReleaseError("卸载墓碑内容发生外部修改")
    if entry.is_symlink():
        entry.unlink()
        owned_files.sync_directory(entry.parent)
    owned_files.replace(receipt_path, None, raw)
    _remove_frozen(tombstone, pending["inventory"])
    owned_files.replace(_switch_path(), None, owned_files.read(_switch_path(), private=True))
    try:
        releases.rmdir()
        releases.parent.rmdir()
    except OSError:
        pass
    return "uninstalled"


def install(source: Path, *, rollback=False) -> str:
    with owned_files.locked():
        if apply_journal.read() is not None:
            raise ReleaseError("存在未完成 lifecycle 事务；先从原入口或 recover 恢复")
        return _install(source, rollback=rollback)


def uninstall() -> str:
    with owned_files.locked():
        if apply_journal.read() is not None:
            raise ReleaseError("存在未完成 lifecycle 事务；先从原入口或 recover 恢复")
        return _uninstall()


def latest() -> dict:
    result = candidates._run(['curl', '--disable', '--proto', '=https', '--proto-redir', '=https', '--tlsv1.2',
        '--connect-timeout', '10', '--max-time', '45', '-fsSIL', '-o', '/dev/null', '-w', '%{url_effective}',
        'https://github.com/PennixRv/pennix-lifecycle/releases/latest'])
    prefix = 'https://github.com/PennixRv/pennix-lifecycle/releases/tag/'
    resolved = result.stdout.strip()
    tag = resolved.removeprefix(prefix)
    if result.returncode:
        raise ReleaseError("公开发行查询失败（网络、TLS 或 HTTP）；检查连接后重试 pennix tool update --plan")
    if not resolved.startswith(prefix):
        raise ReleaseError('公开发行版本格式无效')
    return published(tag)


def published(tag: str) -> dict:
    if not tag.startswith('v') or not VERSION_NAME.fullmatch(tag[1:]):
        raise ReleaseError('公开发行版本格式无效')
    name = f'pennix-lifecycle-{tag[1:]}.tar.gz'
    base = f'https://github.com/PennixRv/pennix-lifecycle/releases/download/{tag}/'
    with tempfile.TemporaryDirectory(prefix='pennix-tool-query-') as directory:
        checksum = Path(directory)/'checksum'
        owned_files.download(base + name + '.sha256', checksum, limit=1024)
        fields = checksum.read_text().split()
        if len(fields) != 2 or not re.fullmatch('[0-9a-f]{64}', fields[0]) or fields[1] != name:
            raise ReleaseError('公开发行摘要格式或资产名称无效')
    return {'version': tag[1:], 'tag': tag, 'url': base + name, 'name': name,
            'digest': 'sha256:' + fields[0]}


def update(target: dict, *, rollback=False, local_archive: Path | None = None) -> str:
    # 调用方已持有 Lifecycle 锁；切换后禁止沿用旧进程 catalog。
    with tempfile.TemporaryDirectory(prefix='pennix-tool-update-') as directory:
        root = Path(directory)
        archive = root / target['name']
        if local_archive is None:
            checksum = root / 'checksum'
            owned_files.download(target['url'], archive)
            owned_files.download(target['url'] + '.sha256', checksum, limit=1024)
            fields = checksum.read_text().split()
        else:
            if not rollback or not target['digest'] or local_archive.name != target['name']:
                raise ReleaseError('回退归档须对应已核验的公开发行名称及摘要')
            owned_files.safe_path(local_archive)
            if not stat.S_ISREG(local_archive.lstat().st_mode):
                raise ReleaseError('回退归档须为本地普通文件')
            payload = owned_files.read(local_archive)
            if not payload:
                raise ReleaseError('回退归档为空或不可读')
            archive.write_bytes(payload)
            fields = [target['digest'].removeprefix('sha256:'), target['name']]
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        if (fields != [digest, target['name']] or target['digest'] and target['digest'] != 'sha256:' + digest):
            raise ReleaseError('公开发行载荷摘要不一致')
        source = owned_files.extract(archive, root / 'unpacked')
        if source.name != 'pennix-lifecycle' or _version(source) != target['version']:
            raise ReleaseError('公开载荷身份与已审阅发行不一致')
        return _install(source, rollback=rollback)

