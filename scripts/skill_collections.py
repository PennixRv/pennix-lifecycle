"""Install fixed Skill collections using their own versioned manifests."""
from __future__ import annotations

import os
import hashlib
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import tempfile

import yaml
import apply_journal
import owned_files as files
import presentation_runtime

CollectionError = files.OwnershipError
safe_path = files.safe_path
digest = files.digest
NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
SHA = re.compile(r"[0-9a-f]{40}")


class UniqueYaml(yaml.SafeLoader):
    pass


def _mapping(loader, node):
    return files.unique_pairs((loader.construct_object(key), loader.construct_object(value))
                              for key, value in node.value)


UniqueYaml.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def relative(value: str) -> str:
    if not isinstance(value, str):
        raise CollectionError("集合路径必须是字符串")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or not path.parts or str(path) != value:
        raise CollectionError("集合包含非法相对路径")
    return value


def destination(component: dict, codex_home: Path) -> Path:
    name = component["collection_contract"]["directory"]
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise CollectionError("集合目录名称无效")
    path = Path.home() / ".agents/skills" / name
    safe_path(path)
    return path


def legacy_destination(component: dict, codex_home: Path) -> Path:
    path = codex_home / "skills" / destination(component, codex_home).name
    safe_path(path)
    return path


def _migration_dir(component: dict, codex_home: Path) -> Path:
    return files.shared_root() / "collection-migrations" / destination(component, codex_home).name


def _migration_receipt(component: dict, codex_home: Path) -> dict | None:
    workspace = _migration_dir(component, codex_home)
    saved = files.read_json(workspace / "migration.json")
    if saved is None:
        return None
    old = legacy_destination(component, codex_home)
    target = destination(component, codex_home)
    if not isinstance(saved, dict) or set(saved) != {"schema", "old", "target", "receipt"} or saved["schema"] != 1 or saved["old"] != str(old) or saved["target"] != str(target):
        raise CollectionError("集合迁移恢复目标不符")
    record = saved["receipt"]
    if not isinstance(record, dict) or record.get("destination") != old.name or record.get("target", str(old)) != str(old):
        raise CollectionError("集合迁移旧 receipt 身份不符")
    backup = workspace / target.name
    # Validate the saved receipt through the same trust boundary as an installation.
    receipt = read_receipt(backup)
    if receipt != {**record, "destination": backup.name, "target": str(backup)} or digest(backup) != record["digest"]:
        raise CollectionError("集合迁移恢复资产不符")
    validate_members(backup, record["manifest"])
    return record


def _available_path(component: dict, codex_home: Path) -> Path:
    target = destination(component, codex_home)
    legacy = legacy_destination(component, codex_home)
    if legacy.exists() or receipt_path(legacy).exists():
        if target.exists() or receipt_path(target).exists():
            raise CollectionError("共享集合与旧配置根副本冲突；先核验原生迁移状态")
        return legacy
    return target


def migrate(component: dict, codex_home: Path) -> str:
    """Replay a verified same-commit move; private evidence survives process interruption."""
    old = legacy_destination(component, codex_home)
    target = destination(component, codex_home)
    workspace = _migration_dir(component, codex_home)
    record = _migration_receipt(component, codex_home)
    if record is None:
        if target.exists() or receipt_path(target).exists():
            raise CollectionError("共享集合目标已存在，拒绝迁移覆盖")
        record = _verified(old)
        if record["source"] != source_identity(component):
            raise CollectionError("先 repair 迁移锁定提交，再 update 升级来源")
        frozen = {"schema": 1, "old": str(old), "target": str(target), "receipt": record}
        backup = workspace / target.name
        journal = apply_journal.read()
        bound = False
        if journal is not None:
            steps = [step for step in journal["steps"]
                     if step["component"] == component.get("id", target.name)
                     and step["status"] in {"started", "unknown"}]
            if (len(steps) != 1 or journal["identity"] != {
                    "home": str(Path.home()), "codex_home": str(codex_home),
                    "state_root": str(files.state_root())}):
                raise CollectionError("集合迁移缺少同目标 journal 步骤")
            step = steps[0]
            previous = (step["observed"] or {}).get("collection_migration")
            if previous is not None and previous != frozen:
                raise CollectionError("集合迁移冻结前值已改变")
            if previous is None and (backup.exists() or files.read(receipt_path(backup)) is not None):
                raise CollectionError(f"存在未确认迁移暂存资产: {workspace}")
            bound = previous == frozen
            apply_journal.observe(journal, step["id"], {"collection_migration": frozen})
        files.ensure_parent(workspace / "migration.json")
        if backup.exists():
            if not bound:
                raise CollectionError(f"存在未确认迁移暂存资产: {workspace}")
            for entry in [backup, *backup.rglob("*")]:
                safe_path(entry)
                source = old / entry.relative_to(backup)
                if (entry.is_dir() and not source.is_dir()
                        or not entry.is_dir() and (not source.is_file() or files.read(entry) != files.read(source)
                            or entry.stat().st_mode & 0o111 != source.stat().st_mode & 0o111)):
                    raise CollectionError("集合迁移暂存资产有外部修改")
        previous_backup_receipt = files.read(receipt_path(backup), private=True)
        wanted_backup_receipt = files.json_bytes({**record, "destination": backup.name, "target": str(backup)})
        if previous_backup_receipt not in {None, wanted_backup_receipt}:
            raise CollectionError("集合迁移暂存 receipt 冲突")
        shutil.copytree(old, backup, dirs_exist_ok=True)
        if digest(backup) != record["digest"] or _verified(old) != record:
            raise CollectionError("集合在迁移备份期间改变")
        files.replace(receipt_path(backup), wanted_backup_receipt, previous_backup_receipt)
        files.replace(workspace / "migration.json", files.json_bytes(frozen), None)
    if record["source"] != source_identity(component):
        raise CollectionError("恢复必须使用迁移原锁定提交")
    backup = workspace / target.name
    after = {**record, "target": str(target)}
    before_receipt = files.read(receipt_path(old), private=True)
    if before_receipt is not None and read_receipt(old) != record:
        raise CollectionError("迁移旧 receipt 发生外部修改")
    new_raw = files.read(receipt_path(target), private=True)
    if new_raw is not None and read_receipt(target) != after:
        raise CollectionError("迁移目标 receipt 冲突")
    old_links = links(record["manifest"], old)
    new_links = links(record["manifest"], target)
    for link in old_links:
        if _link_value(link) not in {None, old_links[link], new_links[link]}:
            raise CollectionError("迁移命令归属发生外部修改")
    # A crash may leave a partial tree. Only exact subsets of the private snapshot are replayable.
    for tree in (old, target):
        safe_path(tree)
        if tree.exists():
            for entry in tree.rglob("*"):
                safe_path(entry)
                expected = backup / entry.relative_to(tree)
                if entry.is_dir():
                    if not expected.is_dir():
                        raise CollectionError("迁移树中出现未知目录")
                elif not expected.is_file() or files.read(entry) != files.read(expected) or entry.stat().st_mode & 0o111 != expected.stat().st_mode & 0o111:
                    raise CollectionError("迁移树内容发生外部修改")
    # Copy/delete works across filesystems; the journal and private snapshot guard the intermediate state.
    if old.exists():
        for entry in sorted(old.rglob("*"), key=lambda p: len(p.parts), reverse=True):
            safe_path(entry)
            if entry.is_dir():
                entry.rmdir()
            else:
                if files.read(entry) != files.read(backup / entry.relative_to(old)):
                    raise CollectionError("退役期间旧集合发生外部修改")
                entry.unlink()
        old.rmdir()
    files.replace(receipt_path(old), None, before_receipt)
    shutil.copytree(backup, target, dirs_exist_ok=True)
    if digest(target) != record["digest"]:
        raise CollectionError("迁移目标摘要不符")
    files.replace(receipt_path(target), files.json_bytes(after), new_raw)
    for link, want in new_links.items():
        before = _link_value(link)
        if before != want:
            if before is not None:
                _set_link(link, None, before)
            _set_link(link, want, None)
    if _verified(target) != after:
        raise CollectionError("迁移后核验失败")
    shutil.rmtree(workspace)
    return "changed; migrated locked collection to shared user root"


def source_identity(component: dict) -> dict:
    source = component["collection_contract"]["source"]
    target = component.get("_candidate_target") or component.get("_lock_target")
    ref = target.get("ref") if isinstance(target, dict) else source.get("ref")
    if not ref and component.get("_receipt_ref"):
        ref = component["_receipt_ref"]
    if (set(source) not in ({"repo", "manifest"}, {"repo", "ref", "manifest"})
            or not REPO.fullmatch(source["repo"]) or not SHA.fullmatch(ref or "")):
        raise CollectionError("集合来源必须由锁固定到完整提交及自身 manifest")
    relative(source["manifest"])
    return {"repo": source["repo"], "ref": ref, "manifest": source["manifest"]}


def validate_manifest(value: dict, name: str) -> None:
    if (not isinstance(value, dict) or set(value) != {"schema", "name", "skills", "commands", "materialized"}
            or type(value["schema"]) is not int or value["schema"] != 1 or value["name"] != name
            or not isinstance(value["skills"], dict) or not value["skills"]
            or not isinstance(value["commands"], dict) or not isinstance(value["materialized"], dict)):
        raise CollectionError("集合 manifest 格式无效")
    paths = set()
    for member, entry in value["skills"].items():
        if not NAME.fullmatch(member) or set(entry) != {"path", "license"}:
            raise CollectionError("集合成员格式无效")
        path = relative(entry["path"])
        if Path(path).name != member or path in paths:
            raise CollectionError("集合成员路径重复或身份不一致")
        paths.add(path)
        if entry["license"] is not None:
            relative(entry["license"])
    for command, target in value["commands"].items():
        parts = PurePosixPath(relative(target)).parts
        if not NAME.fullmatch(command) or len(parts) < 2 or parts[0] not in value["skills"]:
            raise CollectionError("集合命令格式无效")
    for member, material in value["materialized"].items():
        if (member not in value["skills"] or not isinstance(material, dict)
                or not REPO.fullmatch(material.get("repo", "")) or not SHA.fullmatch(material.get("commit", ""))
                or material.get("ref") != material["commit"] or material.get("name") != member
                or material.get("snapshot") not in {"archive", "npm-pack"}
                or material.get("post_install", []) != []):
            raise CollectionError("物化来源未固定或动作不受支持")


def validate_members(path: Path, manifest: dict) -> None:
    if not path.is_dir() or {item.name for item in path.iterdir()} != set(manifest["skills"]):
        raise CollectionError("集合成员集合不一致")
    digest(path)
    for name, entry in manifest["skills"].items():
        skill = path / name / "SKILL.md"
        raw = files.read(skill)
        if raw is None:
            raise CollectionError(f"缺少 SKILL.md: {name}")
        text = raw.decode("utf-8")
        header = re.match(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|$)", text, re.S)
        try:
            metadata = yaml.load(header[1], Loader=UniqueYaml) if header else None
        except yaml.YAMLError as error:
            raise CollectionError(f"Skill YAML 无效: {name}") from error
        if (not isinstance(metadata, dict) or metadata.get("name") != name
                or not isinstance(metadata.get("description"), str) or not metadata["description"].strip()):
            raise CollectionError(f"Skill 身份或描述无效: {name}")
        if entry["license"] is not None and not files.read(path / name / entry["license"]):
            raise CollectionError(f"集合许可文件缺失: {name}")
    for target in manifest["commands"].values():
        if not (path / target).is_file() or not os.access(path / target, os.X_OK):
            raise CollectionError("集合命令缺失或不可执行")


def receipt_path(path: Path) -> Path:
    return path.parent / f".{path.name}.receipt.json"


def read_receipt(path: Path) -> dict | None:
    value = files.read_json(receipt_path(path))
    if value is None:
        return None
    if (not isinstance(value, dict) or set(value) - {"target"} != {"schema", "destination", "digest", "source", "manifest"}
            or type(value["schema"]) is not int or value["schema"] != 1 or value["destination"] != path.name
            or not re.fullmatch(r"[0-9a-f]{64}", value.get("digest", ""))):
        raise CollectionError("集合 receipt 格式不受支持")
    if "target" in value and value["target"] != str(path):
        raise CollectionError("集合 receipt 属于其他目标路径")
    source_identity({"collection_contract": {"source": value["source"]}})
    validate_manifest(value["manifest"], path.name)
    return value


def links(manifest: dict, path: Path) -> dict[Path, str]:
    parent = Path.home() / ".local/bin"
    safe_path(parent)
    return {parent / name: str(path / target) for name, target in manifest["commands"].items()}


def _link_value(path: Path) -> str | None:
    safe_path(path.parent)
    if path.is_symlink():
        return os.readlink(path)
    if path.exists():
        raise CollectionError(f"命令位置由其他资源占用: {path.name}")
    return None


def _set_link(path: Path, want: str | None, before: str | None) -> None:
    if _link_value(path) != before:
        raise CollectionError(f"命令链接在操作期间改变: {path.name}")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if want is None:
        path.unlink()
    elif before is None:
        path.symlink_to(want)
    elif before != want:
        raise CollectionError("受管命令目标不能跨集合接管")


def _verified(path: Path) -> dict:
    value = read_receipt(path)
    if value is None or value["digest"] != digest(path):
        raise CollectionError("集合缺少归属或内容已漂移")
    validate_members(path, value["manifest"])
    for link, target in links(value["manifest"], path).items():
        if _link_value(link) != target:
            raise CollectionError(f"集合命令归属已漂移: {link.name}")
    return value


def verified_command(component: dict, codex_home: Path, name: str, resolved: Path) -> str:
    path = _available_path(component, codex_home)
    record = _verified(path)
    source = source_identity({**component, "_receipt_ref": record["source"]["ref"]})
    entry = record["manifest"]["commands"].get(name)
    if record["source"] != source or entry is None or resolved.resolve(strict=True) != (path / entry):
        raise CollectionError("PATH 命令与受管集合的固定载荷不符")
    return str(path / entry)


def inspect(component: dict, codex_home: Path) -> tuple[str, str]:
    try:
        if _migration_receipt(component, codex_home) is not None:
            return "migration-required", "集合迁移中断；从原 repair 或 recover 继续"
        path = _available_path(component, codex_home)
        if not path.exists():
            return ("blocked", "孤立集合 receipt") if receipt_path(path).exists() else ("missing", str(path))
        if not component.get("_lock_target") and not component.get("_candidate_target") and path.exists():
            receipt = read_receipt(path)
            if receipt and receipt["source"].get("ref"):
                component = {**component, "_receipt_ref": receipt["source"]["ref"]}
        source = source_identity(component)
        value = _verified(path)
        if any(value["source"][key] != source[key] for key in ("repo", "manifest")):
            return "blocked", "集合来源归属不一致"
        if path != destination(component, codex_home):
            return "migration-required", f"旧集合 {path}；repair 保持锁定提交迁移到 {destination(component, codex_home)}"
        return ("match", str(path)) if value["source"] == source else ("upgrade-required", "固定来源提交已更新")
    except (CollectionError, OSError, ValueError, KeyError, TypeError) as error:
        return "drifted", str(error)


def owned(component: dict, codex_home: Path) -> bool:
    return inspect(component, codex_home)[0] in {"match", "upgrade-required", "migration-required"}


def receipt_owned(component: dict, codex_home: Path) -> str:
    """Check Lifecycle ownership without requiring the current catalog source."""
    try:
        if _migration_receipt(component, codex_home) is not None:
            return "owned"
        path = _available_path(component, codex_home)
        if not receipt_path(path).exists():
            return "missing"
        record = read_receipt(path)
        if not path.exists() and record.get("target") == str(path):
            for link, target in links(record["manifest"], path).items():
                if _link_value(link) not in {None, target}:
                    raise CollectionError("孤立集合命令已被其他 owner 替换")
        else:
            _verified(path)
    except (CollectionError, OSError, ValueError, KeyError, TypeError) as error:
        return f"blocked: {error}"
    return "owned"


def lock_migration(component: dict, codex_home: Path) -> dict | None:
    saved = _migration_receipt(component, codex_home)
    if saved is not None:
        return {"source": component["lock_source"], "ref": saved["source"]["ref"]}
    path = _available_path(component, codex_home)
    if not path.exists():
        return None
    receipt = _verified(path)
    expected = component["collection_contract"]["source"]
    source = receipt["source"]
    if (source.get("repo") != expected.get("repo") or source.get("manifest") != expected.get("manifest")
            or not SHA.fullmatch(source.get("ref", ""))):
        return None
    return {"source": component["lock_source"], "ref": source["ref"]}


def _stage(component: dict, workspace: Path, candidate: dict | None = None, *, environment: dict | None = None) -> tuple[Path, dict]:
    source = source_identity(component)
    if candidate and "restore_tree" in candidate:
        saved = Path(candidate["restore_tree"])
        files.safe_path(saved)
        record = candidate["record"]
        if record["source"] != source or digest(saved) != record["digest"]:
            raise CollectionError("上一代集合已改变或与恢复目标不符")
        staging = workspace / "collection"
        shutil.copytree(saved, staging)
        validate_members(staging, record["manifest"])
        return staging, record["manifest"]
    if candidate:
        archive = Path(candidate["path"])
        if candidate.get("repo") != source["repo"] or candidate.get("ref") != source["ref"]:
            raise CollectionError("集合候选来源或提交与锁不符")
        if hashlib.sha256(archive.read_bytes()).hexdigest() != candidate.get("sha256", candidate.get("archive_sha256")):
            raise CollectionError("集合候选摘要不符")
        checkout = Path(candidate["checkout"])
    else:
        archive = workspace / "source.tar.gz"
        files.download(f"https://codeload.github.com/{source['repo']}/tar.gz/{source['ref']}", archive)
        checkout = files.extract(archive, workspace / "source")
    import json
    manifest = json.loads((checkout / source["manifest"]).read_bytes(), object_pairs_hook=files.unique_pairs)
    contract = component["collection_contract"]
    validate_manifest(manifest, contract["directory"])
    if contract.get("documentation_only") and (manifest["commands"] or manifest["materialized"]):
        raise CollectionError("文档型集合不能包含命令或物化动作")
    staging = workspace / "collection"
    staging.mkdir(mode=0o700)
    for name, entry in manifest["skills"].items():
        shutil.copytree(checkout / entry["path"], staging / name)
    validate_members(staging, manifest)
    return staging, manifest


def recovery_path(component: dict) -> Path:
    return files.shared_root() / "collection-recovery" / component["collection_contract"]["directory"]


def save_previous(component: dict, path: Path, old: dict | None, current: dict) -> dict:
    base = recovery_path(component)
    if old:
        saved = base / old["source"]["ref"] / path.name
        files.ensure_parent(saved)
        if saved.exists():
            if digest(saved) != old["digest"]:
                raise CollectionError("已有上一代集合备份漂移")
        else:
            shutil.copytree(path, saved)
        if digest(saved) != old["digest"]:
            raise CollectionError("集合备份期间改变")
    return {"schema": 1, "current": current, "previous": old,
            "previous_lock": component.get("_lock_target") if old else None}


def previous_candidate(component: dict, codex_home: Path) -> tuple[dict, dict]:
    path = destination(component, codex_home)
    current = _verified(path)
    record = files.read_json(recovery_path(component) / "previous.json")
    if not record or record.get("schema") != 1 or record.get("current") != current:
        raise CollectionError("没有与当前集合配对的上一代恢复点")
    previous = record.get("previous")
    if previous is None:
        return record, {}
    saved = recovery_path(component) / previous["source"]["ref"] / path.name
    if digest(saved) != previous["digest"]:
        raise CollectionError("上一代恢复集合发生漂移")
    validate_members(saved, previous["manifest"])
    if "pennix-pptx" in previous["manifest"]["skills"]:
        status = presentation_runtime.inspect(saved)
        if status["state"] != "ready":
            raise CollectionError(f"上一代制作运行时不可恢复: {status.get('detail', '')}")
    return record, {"restore_tree": str(saved), "record": previous}


def operate(component: dict, codex_home: Path, operation: str, *, candidate: dict | None = None) -> str:
    legacy = legacy_destination(component, codex_home)
    if operation == "uninstall" and legacy.exists() and files.read(receipt_path(legacy)) is None:
        return "preserved"
    if _migration_receipt(component, codex_home) is not None or legacy_destination(component, codex_home).exists():
        if operation != "upgrade":
            raise CollectionError("旧集合须先通过 repair 迁移；共享卸载影响全部宿主配置")
        return migrate(component, codex_home)
    path = destination(component, codex_home)
    files.ensure_parent(path)
    receipt = receipt_path(path)
    if operation == "uninstall":
        if files.read(receipt) is None:
            return "preserved" if path.exists() else "no-op"
        if not path.exists() and receipt_owned(component, codex_home) == "owned":
            record = read_receipt(path)
            before = files.read(receipt, private=True)
            for link, target in links(record["manifest"], path).items():
                if _link_value(link) == target:
                    _set_link(link, None, target)
            files.replace(receipt, None, before)
            return "changed; removed proven orphan receipt and links"
        try:
            old = _verified(path)
        except (CollectionError, OSError, ValueError, KeyError, TypeError) as error:
            raise CollectionError(f"拒绝卸载漂移集合: {error}") from error
        state, reason = "match", str(path)
    else:
        state, reason = inspect(component, codex_home)
    if state not in {"missing", "match", "upgrade-required"}:
        raise CollectionError(f"拒绝操作 {state} 集合: {reason}")
    if state == "match" and operation != "uninstall" and candidate is None:
        return "no-op"
    old = old if operation == "uninstall" else (_verified(path) if path.exists() else None)
    old_raw = files.read(receipt, private=True)
    workspace = Path(tempfile.mkdtemp(prefix=f".{path.name}.stage-", dir=path.parent.parent))
    recoverable = False
    try:
        staging, manifest = _stage(component, workspace, candidate) if operation != "uninstall" else (None, None)
        if staging:
            try:
                if candidate and "restore_tree" in candidate:
                    status = presentation_runtime.inspect(staging)
                    if status["state"] not in {"ready", "not_applicable"}:
                        raise CollectionError("上一代制作运行时未通过恢复核验")
                else:
                    presentation_runtime.prepare(component, staging)
            except Exception as error:
                if ((path.exists() and _verified(path) or None) == old
                        and files.read(receipt, private=True) == old_raw):
                    error.effect = "none"
                raise
        old_links = links(old["manifest"], path) if old else {}
        new_links = links(manifest, path) if manifest else {}
        before_links = {link: _link_value(link) for link in old_links.keys() | new_links.keys()}
        for link, target in before_links.items():
            if target != old_links.get(link):
                raise CollectionError(f"拒绝接管已有命令: {link.name}")
        if old and _verified(path) != old or not old and path.exists() or files.read(receipt) != old_raw:
            raise CollectionError("集合在暂存期间改变")
        after_raw = files.json_bytes({"schema": 1, "destination": path.name, "target": str(path), "digest": digest(staging),
                                      "source": source_identity(component), "manifest": manifest}) if staging else None
        previous = None
        previous_path = recovery_path(component) / "previous.json"
        previous_raw = None
        if path.name == "pennix-skills" and staging and not (candidate and "restore_tree" in candidate):
            previous_raw = files.read(previous_path, private=True)
            previous = save_previous(component, path, old, __import__("json").loads(after_raw))
        backup = workspace / "previous"
        changed_links = []
        installed = False
        receipt_changed = False
        try:
            if old:
                os.replace(path, backup)
            if staging:
                os.replace(staging, path)
                installed = True
            files.replace(receipt, after_raw, old_raw)
            receipt_changed = True
            for link, before in before_links.items():
                want = new_links.get(link)
                if want != before:
                    _set_link(link, want, before)
                    changed_links.append(link)
            if staging and inspect(component, codex_home)[0] != "match":
                raise CollectionError("集合切换后核验失败")
            if previous is not None:
                files.ensure_parent(previous_path)
                files.replace(previous_path, files.json_bytes(previous), previous_raw)
        except BaseException as original:
            try:
                for link in reversed(changed_links):
                    _set_link(link, before_links[link], new_links.get(link))
                if installed:
                    if digest(path) != __import__('json').loads(after_raw)["digest"]:
                        raise CollectionError("切换后的集合发生外部改变")
                    os.replace(path, staging)
                if backup.exists():
                    os.replace(backup, path)
                if receipt_changed:
                    files.replace(receipt, old_raw, after_raw)
                if component["collection_contract"].get("documentation_only") or path.name == "pennix-skills":
                    # Recovery may only release a journal step after observing the original owner state.
                    if ((path.exists() and _verified(path) or None) != old
                            or files.read(receipt, private=True) != old_raw):
                        raise CollectionError("集合恢复后状态无法确认")
                    original.effect = "restored"
            except BaseException as rollback:
                recoverable = True
                raise CollectionError(f"集合恢复未完成，可恢复资产保留于 {workspace}") from rollback
            raise original
        return "changed"
    finally:
        if not recoverable:
            shutil.rmtree(workspace)
