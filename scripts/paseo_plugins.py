"""Scoped lifecycle ownership for Paseo's managed Git plugins."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from copy import deepcopy
from pathlib import Path

import apply_journal
import component_lock
import config_model
import owned_files


class PluginError(ValueError):
    pass


COMMIT = re.compile(r"[0-9a-f]{40}")
COMPOSER_DEFAULTS = {"mentions": "on", "stash": "on", "fileRefs": "on", "fileLinks": "on",
                     "uiTracking": 0, "codeTracking": 0}


def exact_ref(ref):
    return isinstance(ref, str) and COMMIT.fullmatch(ref) is not None


def sources(catalog):
    return {key: f"paseo-git:{spec['url']}" for key, spec in catalog.get("paseo_plugins", {}).items()}


def valid_values(value, shape):
    if isinstance(shape, dict):
        return (isinstance(value, dict) and value.keys() == shape.keys()
                and all(valid_values(value[key], field) for key, field in shape.items()))
    if shape == "strings":
        return isinstance(value, list) and all(isinstance(item, str) for item in value)
    if shape == "on-off":
        return value in ("on", "off")
    if shape == "tracking":
        return type(value) in (int, float) and -5 <= value <= 10
    if shape == "hex-or-empty":
        return isinstance(value, str) and (value == "" or re.fullmatch(r"#[0-9a-fA-F]{6}", value) is not None)
    return type(value) is (bool if shape == "bool" else str)


def upgraded_refs(spec):
    migration = spec.get("user_markdown_migration", {})
    return {migration["to"], *migration.get("compatible_to", [])} if migration else set()


def composer_releases(spec):
    migration = spec.get("composer_migration")
    releases = {migration["to"]: migration, **migration.get("compatible_to", {})} if migration else {}
    if bubble := spec.get("bubble_migration"):
        releases[bubble["to"]] = bubble
        releases.update(dict.fromkeys(bubble.get("compatible_to", []), bubble))
    return releases


def registry_matches(spec, plugin):
    return (plugin["registry"] == spec.get("adopt_registry")
            and (plugin["ref"] == spec.get("adopt_ref")
                 or plugin["ref"] in spec.get("composer_migration", {}).get("compatible_to", {})))


def settings_shape(spec, ref):
    if ref in composer_releases(spec):
        fields = {key: "on-off" if isinstance(value, str) else "tracking"
                  for key, value in COMPOSER_DEFAULTS.items()}
        shape = {**spec["settings"], "timeline": {**spec["settings"]["timeline"],
                                                   "userMarkdown": "on-off", **fields}}
        bubble = spec.get("bubble_migration", {})
        if ref in {bubble.get("to"), *bubble.get("compatible_to", [])}:
            shape["theme"] = {**shape["theme"], "bubble": "hex-or-empty"}
        return shape
    if ref in upgraded_refs(spec):
        return {**spec["settings"], "timeline": {**spec["settings"]["timeline"], "userMarkdown": "on-off"}}
    return spec["settings"]


def migration_direction(spec, source_ref, target_ref):
    bubble = spec.get("bubble_migration")
    bubble_refs = {bubble["to"], *bubble.get("compatible_to", [])} if bubble else set()
    if bubble and source_ref != target_ref and bubble_refs.intersection((source_ref, target_ref)):
        if source_ref in bubble_refs and target_ref in bubble_refs:
            return None
        if (source_ref, target_ref) == (bubble["from"], bubble["to"]):
            return "introduce-bubble"
        if (source_ref, target_ref) == (bubble["to"], bubble["from"]):
            return "remove-bubble"
        raise PluginError("Chat Polish 设置迁移不支持这一对提交；未更改插件")
    composer = spec.get("composer_migration")
    releases = composer_releases(spec)
    if source_ref != target_ref and releases.keys() & {source_ref, target_ref}:
        if composer["to"] in (source_ref, target_ref) and {source_ref, target_ref} <= releases.keys():
            return None
        if (source_ref, target_ref) == (composer["from"], composer["to"]):
            return "introduce-composer"
        if (source_ref, target_ref) == (composer["to"], composer["from"]):
            return "remove-composer"
        raise PluginError("Chat Polish 设置迁移不支持这一对提交；未更改插件")
    migration = spec.get("user_markdown_migration", {})
    upgraded = upgraded_refs(spec)
    if (not migration or source_ref == target_ref
            or source_ref in upgraded and target_ref in upgraded
            or not upgraded.intersection((source_ref, target_ref))):
        return None
    if source_ref == migration["from"] and target_ref in upgraded:
        return "introduce-user-markdown"
    if source_ref in upgraded and target_ref == migration["from"]:
        return "remove-user-markdown"
    raise PluginError("Chat Polish 设置迁移不支持这一对提交；未更改插件")


def migrated_settings(settings, direction, *, new_value="on"):
    if direction is None:
        return settings
    result = deepcopy(settings)
    timeline = result["timeline"]
    if direction == "introduce-user-markdown":
        timeline["userMarkdown"] = new_value
    elif direction == "remove-user-markdown":
        del timeline["userMarkdown"]
    elif direction == "introduce-composer":
        timeline.update(COMPOSER_DEFAULTS)
    elif direction == "remove-composer":
        for key in COMPOSER_DEFAULTS:
            del timeline[key]
    elif direction == "introduce-bubble":
        result["theme"]["bubble"] = ""
    elif direction == "remove-bubble":
        del result["theme"]["bubble"]
    else:
        raise PluginError("未知的 Chat Polish 设置迁移")
    return result


def assert_initial_settings(key, spec, desired):
    defaults = deepcopy(spec.get("initial_settings", {} if not spec["settings"] else None))
    if defaults is not None and spec.get("user_markdown_migration"):
        ref = desired["ref"]
        if ref in upgraded_refs(spec) or ref in composer_releases(spec):
            defaults = migrated_settings(defaults, "introduce-user-markdown")
        if ref in composer_releases(spec):
            defaults = migrated_settings(defaults, "introduce-composer")
        bubble = spec.get("bubble_migration", {})
        if ref in {bubble.get("to"), *bubble.get("compatible_to", [])}:
            defaults = migrated_settings(defaults, "introduce-bubble")
    if not desired["enabled"] or defaults is None or desired["settings"] != defaults:
        raise PluginError(f"{key} 原生首装接口会立即加载插件，不能预设停用或非默认设置；未安装，先由宿主提供首次加载前配置能力")


def load_profile(path, catalog):
    raw = owned_files.read(path, limit=256 * 1024)
    try:
        profile = json.loads(raw, object_pairs_hook=owned_files.unique_pairs) if raw is not None else None
    except (ValueError, UnicodeError) as error:
        raise PluginError("Paseo 插件声明 JSON 无效") from error
    if (not isinstance(profile, dict) or set(profile) != {"schema", "plugins"}
            or type(profile["schema"]) is not int or profile["schema"] != 1
            or not isinstance(profile["plugins"], dict)
            or not profile["plugins"].keys() <= catalog.keys()):
        raise PluginError("Paseo 插件声明结构无效")
    for key, desired in profile["plugins"].items():
        spec = catalog[key]
        if (not isinstance(desired, dict) or set(desired) != {"ref", "enabled", "settings"}
                or not exact_ref(desired["ref"]) or type(desired["enabled"]) is not bool
                or not valid_values(desired["settings"], settings_shape(spec, desired["ref"]))):
            raise PluginError(f"{key} 须指定完整 Git 提交及受管设置")
    return raw, profile["plugins"]


class Native:
    def __init__(self, home, catalog):
        self.home = home
        self.catalog = catalog

    def __call__(self, key, action="inspect", before=None, **data):
        executable = shutil.which("paseo")
        node = shutil.which("node")
        if not executable or not node:
            raise PluginError("缺少 Paseo 或 Node 原生入口")
        spec = self.catalog[key]
        request = {"id": key, "action": action, "url": spec["url"],
                   "settingsContract": spec["settings_contract"], "blocks": list(spec["settings"]), **data}
        if spec.get("settings_contract_by_ref"):
            request["settingsContractsByRef"] = spec["settings_contract_by_ref"]
        migration = spec.get("user_markdown_migration")
        if migration:
            request["settingsUpgrade"] = {"ref": migration["to"], "refs": sorted(upgraded_refs(spec)),
                                          "contract": migration["settings_contract"]}
        if releases := composer_releases(spec):
            request["composerReleases"] = {
                ref: {"minDaemon": release["min_daemon"], "contract": release["settings_contract"]}
                for ref, release in releases.items()
            }
        if before is not None:
            request.update(before=before, server=before["server"])
        try:
            result = subprocess.run(
                [node, str(Path(__file__).with_name("paseo-skills.mjs")), "plugins", executable, str(self.home)],
                input=json.dumps(request), capture_output=True, text=True, timeout=240, check=True)
            state = json.loads(result.stdout)
        except (subprocess.SubprocessError, ValueError) as error:
            raise PluginError(f"{key} 原生 {action} 未核验，检查 daemon、Git 身份或设置状态") from error
        if required := state.get("requiresDaemonVersion"):
            raise PluginError(f"{key} 需要运行中的 Paseo daemon >= {required}，实际为 "
                              f"{state['daemonVersion'] or '未知'}；未更改插件")
        if "warning" in state and (not isinstance(state["warning"], str) or not state["warning"].strip()):
            raise PluginError(f"{key} 原生警告格式不可核验，保留事务")
        plugin = state["plugin"]
        if plugin:
            if plugin["registry"] is not None and not registry_matches(spec, plugin):
                raise PluginError(f"{key} 原生注册表身份与已审核来源不符")
            shape = settings_shape(spec, plugin["ref"])
            if any(field["values"] is not None and not valid_values(field["values"], shape[block])
                   for block, field in plugin["settings"].items()):
                raise PluginError(f"{key} 出现未知设置字段")
        return state


def values(plugin):
    return {key: state["values"] for key, state in plugin["settings"].items()}


def changed_fields(actual, expected, prefix=""):
    if isinstance(actual, dict) and isinstance(expected, dict):
        return [path for name, value in expected.items()
                for path in changed_fields(actual.get(name), value, f"{prefix}{name}.")]
    return [prefix.removesuffix(".")] if actual != expected else []


def matches(plugin, desired):
    return bool(plugin and plugin["registry"] is None and plugin["ref"] == desired["ref"]
                and plugin["enabled"] == desired["enabled"]
                and plugin["status"] == ("running" if desired["enabled"] else "disabled")
                and values(plugin) == desired["settings"])


def latest_release(spec):
    url = spec["url"]
    repo = url.removesuffix(".git")
    release = subprocess.run(["curl", "--disable", "--proto", "=https", "--proto-redir", "=https",
                              "--connect-timeout", "8", "--max-time", "20", "-fsSIL",
                              "-o", "/dev/null", "-w", "%{url_effective}", f"{repo}/releases/latest"],
                             check=True, capture_output=True, text=True, timeout=24).stdout.strip()
    tag = release.removeprefix(f"{repo}/releases/tag/")
    if not re.fullmatch(r"v?[0-9]+\.[0-9]+\.[0-9]+", tag):
        raise PluginError("登记的 GitHub Release 缺少稳定版本")
    ref = f"refs/tags/{tag}"
    result = subprocess.run(["git", "ls-remote", "--exit-code", url, ref, f"{ref}^{{}}"],
                            check=True, capture_output=True, text=True, timeout=20)
    records = {name: sha for sha, name in (line.split() for line in result.stdout.splitlines())}
    commit = records.get(f"{ref}^{{}}", records.get(ref))
    if not exact_ref(commit):
        raise PluginError("发行 tag 缺少精确 Git 提交")
    return {"ref": commit, "tag": tag}


def preflight_install(key, spec, ref):
    if not shutil.which("git") or ("adopt_registry" in spec and not shutil.which("npm")):
        raise PluginError("安装前缺少 Git 或 Chat Polish 所需的 npm")
    with tempfile.TemporaryDirectory(prefix="pennix-paseo-candidate-") as directory:
        def git(*args):
            return subprocess.run(["git", "-C", directory, *args], check=True,
                                  capture_output=True, text=True, timeout=90).stdout.strip()
        try:
            git("init", "--quiet")
            git("fetch", "--quiet", "--depth=1", "--no-tags", spec["url"], ref)
            if git("rev-parse", "FETCH_HEAD") != ref:
                raise PluginError("Git 候选提交不匹配")
            manifest = json.loads(git("show", "FETCH_HEAD:paseo-plugin.json"))
            if not isinstance(manifest, dict) or manifest.get("id") != key:
                raise PluginError("候选的 Paseo 插件 ID 与登记不符")
            composer = composer_releases(spec).get(ref)
            contract = spec.get("settings_contract_by_ref", {}).get(ref, spec["settings_contract"])
            if composer:
                requirements = manifest.get("requirements")
                if not isinstance(requirements, dict) or requirements.get("paseo") != f">={composer['min_daemon']}":
                    raise PluginError(f"{key} 候选的最低 Paseo daemon 版本与登记不符")
                contract = composer["settings_contract"]
            elif ref in upgraded_refs(spec):
                contract = spec["user_markdown_migration"]["settings_contract"]
            files = list(contract)
            blobs = git("rev-parse", *(f"FETCH_HEAD:{name}" for name in files)).splitlines()
            if blobs != list(contract.values()):
                raise PluginError(f"{key} 候选改变了受管设置实现，需要重新验证迁移和回退")
            if "adopt_registry" in spec:
                git("cat-file", "-e", "FETCH_HEAD:package-lock.json")
        except (subprocess.SubprocessError, json.JSONDecodeError) as error:
            raise PluginError("固定 Git 候选或必需文件不可用，保留现有安装") from error


def _receipt_path(key):
    return owned_files.state_root() / "paseo-plugins" / f"{key}.json"


def _receipt(desired, server, home):
    return {"schema": 1, "server": server, "home": str(home), "accepted": desired}


def _lock_entry(args, key, desired):
    return {"source": args.component_lock_sources[key], "ref": desired["ref"]} if desired else None


def _set_lock(args, key, lock):
    return (component_lock.set_entry(args.component_lock, key, lock, args.component_lock_sources)
            if lock else component_lock.remove_entry(args.component_lock, key))


def recover_lock(args, active, step):
    key, target = step["component"], step["target"]
    expected = _lock_entry(args, key, target["desired"])
    if (not target.get("confirmed") or target.get("pending")
            or args.component_lock["components"].get(key) != expected
            or profile_digest(owned_files.json_bytes(_set_lock(args, key, target["previous_lock"]))) != active["lock_digest"]):
        raise PluginError("插件锁与未完成事务的检查点不符")
    apply_journal.checkpoint_lock(apply_journal.digest(args.component_lock_path))


def inspect(key, desired, state, receipt, lock, spec, home):
    plugin = state["plugin"]
    if not plugin and state.get("residue"):
        raise PluginError(f"{key} 插件缺失但设置仍存在，保留现场")
    if receipt is not None and (
            not isinstance(receipt, dict)
            or set(receipt) != {"schema", "server", "home", "accepted"}
            or receipt["schema"] != 1 or receipt["server"] != state["server"]
            or receipt["home"] != str(home)
            or not isinstance(receipt["accepted"], dict)
            or set(receipt["accepted"]) != {"ref", "enabled", "settings"}
            or not exact_ref(receipt["accepted"]["ref"])
            or type(receipt["accepted"]["enabled"]) is not bool
            or not valid_values(receipt["accepted"]["settings"], settings_shape(spec, receipt["accepted"]["ref"]))
            or lock != {"source": f"paseo-git:{spec['url']}", "ref": receipt["accepted"]["ref"]}):
        raise PluginError(f"{key} 本机归属与锁记录不一致")
    if receipt is None and lock is not None:
        raise PluginError(f"{key} 缺少本机归属记录")
    if desired is None:
        return "detach-required" if receipt else "unselected"
    if plugin is None:
        return "missing" if receipt else "install"
    if receipt is None:
        return "adopt"
    if plugin["registry"] or plugin["ref"] not in {receipt["accepted"]["ref"], desired["ref"]}:
        return "foreign"
    if matches(plugin, desired) and receipt["accepted"] == desired:
        return "current"
    if receipt["accepted"]["ref"] != desired["ref"]:
        return "update"
    accepted = receipt["accepted"]
    actual = values(plugin)
    if (plugin["enabled"] not in {accepted["enabled"], desired["enabled"]}
            or any(actual[block] != accepted["settings"][block] and actual[block] != expected
                   for block, expected in desired["settings"].items())):
        return "drift"
    return "configure"


def _satisfies(action, state, data, previous):
    plugin = state["plugin"]
    old = previous["plugin"]
    if action == "remove":
        return plugin is None and not state.get("residue")
    if not plugin or plugin["registry"]:
        return False
    if action in {"install", "update"}:
        if plugin["ref"] != data["ref"] or plugin["status"] not in {"running", "disabled"}:
            return False
        if action == "install":
            return True
        if plugin["enabled"] != old["enabled"]:
            return False
        direction = data.get("migration")
        observed = values(plugin)
        if observed == migrated_settings(values(old), direction):
            return True
        if direction == "introduce-composer":
            # Rollback can leave the new fields in native storage; check old fields before applying defaults.
            return migrated_settings(observed, "remove-composer") == values(old)
        # The old version may leave an unsupported field on disk on rollback;
        # re-upgrade can reveal it, but only the now-approved value is accepted.
        return (direction == "introduce-user-markdown" and data.get("intro_value") in {"on", "off"}
                and observed == migrated_settings(values(old), direction, new_value=data["intro_value"]))
    if plugin["path"] != old["path"] or plugin["ref"] != old["ref"]:
        return False
    if action in {"enable", "disable"}:
        expected = action == "enable"
        return (plugin["enabled"] == expected and plugin["status"] == ("running" if expected else "disabled")
                and all(value is None or value == values(plugin)[key] for key, value in values(old).items()))
    expected_values = {**values(old), data["block"]: data["values"]}
    return (values(plugin) == expected_values and plugin["enabled"] == old["enabled"]
            and plugin["status"] == old["status"])


def execute(args, key, action, target, native, verify, write_lock, start, *, requires_version=False):
    step_id = f"{key}:paseo-plugins"
    active = apply_journal.read()
    if active is None:
        if requires_version:
            before = target["before"]
            if native(key, server=before["server"], requireVersion=target["desired"]["ref"]) != before:
                raise PluginError(f"{key} 实际状态自计划后发生变化")
        active = start(args, "paseo-plugins", key, [
            {"id": step_id, "component": key, "action": action, "target": target}])
    step = apply_journal.step(active, step_id)
    target = deepcopy(step["target"])
    if target["fingerprint"] != args.plugin_profile_digest or step["action"] != action:
        raise PluginError("共享声明与未完成事务不同")
    desired = target["desired"]
    before = target["before"]
    state = native(key, server=before["server"])

    def checkpoint():
        nonlocal active
        active = apply_journal.set_target(active, step_id, target)

    def mutate(operation, **data):
        nonlocal state
        verify(args)
        target["pending"] = {"operation": operation, "data": data, "before": state}
        checkpoint()
        result = native(key, operation, state, **data)
        if warning := result.pop("warning", None):
            target.setdefault("warnings", []).append({"operation": operation, "message": warning})
            checkpoint()
        if not _satisfies(operation, result, data, state):
            raise PluginError(f"{key} 原生 {operation} 后置条件未满足")
        state = result
        target["confirmed"] = state
        target["pending"] = None
        checkpoint()

    pending = target.get("pending")
    if pending:
        if pending["operation"] in {"install", "update", "enable", "disable"}:
            raise PluginError(f"{key} 原生运行代操作回执丢失；清单相同不证明未执行或已回退，保留 unknown；由原生 owner 核验运行代")
        if state == pending["before"]:
            mutate(pending["operation"], **pending["data"])
        elif _satisfies(pending["operation"], state, pending["data"], pending["before"]):
            target.update(pending=None, confirmed=state)
            checkpoint()
        else:
            raise PluginError(f"{key} 中断现场与操作前后状态均不符，保留事务")
    elif state != target.get("confirmed", before):
        raise PluginError(f"{key} 实际状态自计划后发生变化")

    active = apply_journal.started(active, step_id)
    plugin = state["plugin"]
    if action == "uninstall" and plugin:
        mutate("remove")
    elif action not in {"detach", "uninstall", "reconcile"}:
        if plugin and plugin["registry"]:
            mutate("remove", preserveKnownSettings=True)
            plugin = None
        if plugin is None:
            mutate("install", ref=desired["ref"])
        elif plugin["ref"] != desired["ref"]:
            migration = target.get("migration")
            transition = {"migration": migration} if migration else {}
            if migration == "introduce-user-markdown":
                transition["intro_value"] = desired["settings"]["timeline"]["userMarkdown"]
            mutate("update", ref=desired["ref"], **transition)
        plugin = state["plugin"]
        for block, expected in desired["settings"].items():
            current = state["plugin"]["settings"][block]
            if (current["values"] != expected
                    or (not plugin["enabled"] and current["revision"] == "missing")):
                mutate("settings", block=block, values=expected)
        if not plugin["enabled"] and desired["enabled"]:
            mutate("enable")
        if not desired["enabled"] and state["plugin"]["enabled"]:
            mutate("disable")
    _settle(args, active, step_id, key, action, target, native, state, verify, write_lock)
    return target.get("warnings", [])


def _settle(args, active, step_id, key, action, target, native, state, verify, write_lock):
    desired = target["desired"]
    if action in {"detach", "uninstall"}:
        if action == "uninstall" and state["plugin"] is not None:
            raise PluginError(f"{key} 卸载尚未核验")
        receipt, lock = None, None
    else:
        if not matches(state["plugin"], desired):
            raise PluginError(f"{key} 最终状态和共享声明不同")
        receipt = _receipt(desired, state["server"], native.home)
        lock = _lock_entry(args, key, desired)
    verify(args)
    target["confirmed"] = state
    active = apply_journal.set_target(active, step_id, target)
    receipt_path = _receipt_path(key)
    previous = owned_files.read(receipt_path, private=True)
    output = owned_files.json_bytes(receipt) if receipt else None
    if previous != output:
        if profile_digest(previous) != target["previous_receipt"]:
            raise PluginError(f"{key} 的接管回执被外部修改")
        owned_files.replace(receipt_path, output, previous)
    old_lock = args.component_lock["components"].get(key)
    if old_lock != lock:
        args.component_lock = _set_lock(args, key, lock)
        write_lock(args)
    active = apply_journal.read()
    apply_journal.verified(active, step_id, {"state": "verified",
        **({"warnings": target["warnings"]} if target.get("warnings") else {})})
    apply_journal.clear()


def profile_digest(raw):
    return hashlib.sha256(raw).hexdigest() if raw is not None else None


def profile_path(kconf):
    configured = config_model.config_value(kconf, "PENNIX_PASEO_PLUGIN_PROFILE")
    if not configured:
        return None
    path = Path(configured).expanduser()
    if not path.is_absolute():
        raise PluginError("PENNIX_PASEO_PLUGIN_PROFILE 须指向共享声明的绝对路径")
    return path


def inventory(kconf, catalog, locks):
    registered = catalog["paseo_plugins"]
    try:
        path = profile_path(kconf)
        if path is None:
            return {}
        _, profile = load_profile(path, registered)
    except (OSError, ValueError, owned_files.OwnershipError) as error:
        return {"profile": {"state": "blocked", "detail": str(error),
                            "next": "核验共享声明后运行 pennix paseo-plugins plan"}}
    home = Path(config_model.config_value(kconf, "PENNIX_PASEO_HOME"))
    native = Native(home, registered)
    result = {}
    for key, desired in profile.items():
        item = {"selected_ref": desired["ref"], "locked": locks.get(key),
                "execution": f"pennix update {key}", "daemon": "paseo-cli"}
        try:
            available = latest_release(registered[key])
            item["available"] = available
            before = native(key)
            installed = before["plugin"]
            item["installed_ref"] = installed["ref"] if installed else None
            item["profile_state"] = inspect(key, desired, before, owned_files.read_json(_receipt_path(key)),
                                            locks.get(key), registered[key], home)
            item["state"] = "update_available" if available["ref"] != item["installed_ref"] else "current"
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            item.update(state="unknown", detail=str(error) if isinstance(error, PluginError)
                        else "登记的 GitHub 候选或本机状态不可核验")
        result[key] = item
    return result


READ_ACTIONS = {"plan", "status", "check", "capture"}
MUTATION_STATES = {
    "apply": {"install", "configure"},
    "adopt": {"adopt"},
    "update": {"update"},
    "repair": {"missing", "drift", "configure"},
    "reconcile": {"update"},
    "detach": {"detach-required"},
    "uninstall": {"detach-required"},
}


def add_parser(subcommands, handler):
    plugins = subcommands.add_parser("paseo-plugins", help="限定范围管理 Paseo 的受管 Git 插件")
    commands = plugins.add_subparsers(dest="plugin_action", required=True)
    for action in sorted(READ_ACTIONS | MUTATION_STATES.keys() | {"recover", "release-recover", "retain-previous"}):
        child = commands.add_parser(action)
        child.add_argument("--config")
        child.add_argument("--json", action="store_true")
        if action in MUTATION_STATES and action != "apply":
            child.add_argument("component")
        if action not in READ_ACTIONS:
            child.add_argument("--confirm", help="预览返回的摘要，或 recover 的事务 ID")
        child.set_defaults(function=handler)


def command(args, load, verify, write_lock, start, emit):
    kconf, _, catalog = load(args)
    registered = catalog["paseo_plugins"]
    action = args.plugin_action
    component = getattr(args, "component", None)
    if component is not None and component not in registered:
        raise PluginError(f"未登记的 Paseo Git 插件: {component}")
    home = Path(config_model.config_value(kconf, "PENNIX_PASEO_HOME"))
    native = Native(home, registered)
    if action == "capture":
        profile = {}
        for key in registered:
            plugin = native(key)["plugin"]
            if not plugin and not registered[key].get("capture_required", True):
                continue
            if not plugin or plugin["status"] != "running":
                raise PluginError(f"{key} 未运行，无法提取基线")
            profile[key] = {"ref": plugin["ref"], "enabled": plugin["enabled"], "settings": values(plugin)}
        emit({"schema": 1, "plugins": profile}, True)
        return 0

    path = profile_path(kconf)
    if path is None:
        raise PluginError("请在 workflow.config 指定 Paseo 插件共享声明")
    raw, profile = load_profile(path, registered)
    args.plugin_profile_path = path
    args.plugin_profile_digest = profile_digest(raw)
    active = apply_journal.read()
    if action in {"recover", "release-recover", "retain-previous"}:
        if not active or active["command"] != "paseo-plugins" or active["transaction"] != args.confirm:
            raise PluginError("恢复须用 --confirm 指定当前 Paseo 插件事务 ID")
        if active["config_digest"] != apply_journal.digest(args.config_path):
            raise PluginError("workflow.config 与待恢复事务不同")
        key = active["component"]
        step = apply_journal.step(active, f"{key}:paseo-plugins")
        if step["target"]["fingerprint"] != args.plugin_profile_digest:
            raise PluginError("共享声明与待恢复事务不同")
        if action in {"release-recover", "retain-previous"}:
            target = step["target"]
            before = target["before"]
            desired = profile.get(key)
            if (apply_journal.plan_ids(active) != (step["id"],)
                    or step["action"] != "update" or step["status"] not in {"started", "unknown", "verified"}
                    or desired is None or target["desired"] != desired or key not in registered
                    or not before.get("plugin") or not before.get("server")):
                raise PluginError("发行恢复入口只处理同一笔已开始的受管插件更新；保留原事务")
            if (active["lock_digest"] != apply_journal.digest(args.component_lock_path)
                    or args.component_lock["components"].get(key) != target["previous_lock"]
                    or apply_journal.digest(_receipt_path(key)) != target["previous_receipt"]):
                raise PluginError("发行恢复所需原锁或归属回执已改变；保留原事务")
            if action == "retain-previous":
                old = before["plugin"]
                receipt = owned_files.read_json(_receipt_path(key))
                if (step["status"] not in {"started", "unknown"} or target.get("confirmed")
                        or target.get("pending") != {"operation": "update", "data": {"ref": desired["ref"]}, "before": before}
                        or old["ref"] != target["previous_lock"].get("ref") or old["ref"] == desired["ref"]):
                    raise PluginError("没有可保留的精确旧安装和原更新意图；未触碰事务")
                accepted = {"ref": old["ref"], "enabled": True, "settings": values(old)}
                if receipt != _receipt(accepted, before["server"], home) or not matches(old, accepted):
                    raise PluginError("原归属回执与此前运行的 Git 插件不同；保留原事务")
                state = native(key, "prove-retained", server=before["server"])
                if state != before or apply_journal.digest(_receipt_path(key)) != target["previous_receipt"]:
                    raise PluginError("原生检查未证明同一旧安装和设置；保留原事务")
                verify(args)
                apply_journal.verified(active, step["id"], {"outcome": "retained-previous",
                    "installed_ref": old["ref"], "update_completion": "unproven", "server": before["server"]})
                apply_journal.clear()
                emit({"operation": action, "transaction": active["transaction"],
                      "component": key, "state": "retained-previous", "installed_ref": old["ref"]}, args.json)
                return 0
            state = native(key, "inspect-recovery", server=before["server"])
            if (target.get("pending") or not target.get("confirmed")
                    or state != target["confirmed"] or state["server"] != before["server"]
                    or desired["ref"] == before["plugin"]["ref"] or not matches(state["plugin"], desired)):
                emit({"operation": action, "transaction": active["transaction"], "component": key,
                      "state": "unknown", "installed_ref": (state["plugin"] or {}).get("ref"),
                      "target_ref": desired["ref"],
                      "reason": "缺少同一 daemon 的原运行代回执；保留原事务，不重放"}, args.json)
                return 2
            _settle(args, active, step["id"], key, "update", target, native, state, verify, write_lock)
            emit({"operation": action, "component": key, "state": "verified",
                  **({"warnings": target["warnings"]} if target.get("warnings") else {})}, args.json)
            return 0
        if active["lock_digest"] != apply_journal.digest(args.component_lock_path):
            recover_lock(args, active, step)
        warnings = execute(args, key, step["action"], step["target"], native, verify, write_lock, start)
        emit({"operation": action, "component": key, "state": "verified",
              **({"warnings": warnings} if warnings else {})}, args.json)
        return 0

    targets = {}
    preview = {}
    for key in [component] if component else registered:
        lock = args.component_lock["components"].get(key)
        desired = profile.get(key)
        receipt_path = _receipt_path(key)
        receipt_digest = apply_journal.digest(receipt_path)
        receipt = owned_files.read_json(receipt_path)
        if receipt is None and lock is None and desired is None:
            preview[key] = {"state": "unselected"}
            continue
        releases = composer_releases(registered[key])
        requires_version = (desired and desired["ref"] in releases
                            and action in {"plan", "apply", "update", "repair", "adopt"})
        before = native(key, requireVersion=desired["ref"]) if requires_version else native(key)
        state = inspect(key, desired, before, receipt, lock, registered[key], home)
        plugin = before["plugin"]
        targets[key] = {"fingerprint": args.plugin_profile_digest, "desired": desired, "before": before,
                        "previous_lock": lock, "previous_receipt": receipt_digest}
        if state == "update" and plugin and desired and not (action == "reconcile" and matches(plugin, desired)):
            migration = migration_direction(registered[key], plugin["ref"], desired["ref"])
            if migration:
                expected = migrated_settings(values(plugin), migration,
                    new_value=desired["settings"]["timeline"].get("userMarkdown"))
                if (not plugin["enabled"] or not desired["enabled"] or not matches(plugin, receipt["accepted"])
                        or expected != desired["settings"]):
                    raise PluginError("Chat Polish 迁移须保留已验收的旧设置和启用状态，不能同时更改普通设置")
                targets[key]["migration"] = migration
            elif plugin["ref"] in releases and desired["ref"] in releases:
                if (not matches(plugin, receipt["accepted"]) or plugin["enabled"] != desired["enabled"]
                        or values(plugin) != desired["settings"]):
                    raise PluginError("Chat Polish 版本切换须保留已验收的设置和启用状态")
        preview[key] = {
            "state": state, "installed_ref": plugin["ref"] if plugin else None,
            "home": str(home), "server": before["server"],
            "maintenance_scope": "同一 Paseo 实例的全部工作区共享该插件；替换或停用会中断该插件的在途调用和订阅，不表示停止全部 Agent。",
            "selected_ref": desired["ref"] if desired else None, "enabled": plugin["enabled"] if plugin else None,
            "target_enabled": desired["enabled"] if desired else None,
            "source_switch": bool(plugin and plugin["registry"] and state == "adopt"),
            "settings_drift": changed_fields(values(plugin), desired["settings"]) if desired and plugin else [],
            **({"settings_migration": targets[key]["migration"]} if "migration" in targets[key] else {}),
        }
    fingerprint = profile_digest(owned_files.json_bytes(
        {"action": action, "config": apply_journal.digest(args.config_path), "targets": targets}))
    if action in READ_ACTIONS or not args.confirm:
        approval = {}
        if action in MUTATION_STATES:
            pending = {key: item for key, item in preview.items() if not (
                item["state"] == "current" and action in {"apply", "update"}
                or item["state"] == "unselected" and action == "apply")}
            blocked = [key for key, item in pending.items() if item["state"] not in MUTATION_STATES[action]]
            approval = ({"status": "blocked", "blockers": blocked,
                         "next": "先在共享声明中选择插件或核验当前归属，再预览相应动作"} if blocked else
                        {"status": "review-required", "confirm": fingerprint} if pending else
                        {"status": "no-op"})
        emit({"operation": action, "plugins": preview, "profile_sha256": args.plugin_profile_digest,
              "transaction": active["transaction"] if active and active["command"] == "paseo-plugins" else None,
              **approval}, args.json)
        return int(action == "check" and (bool(active) or any(
            item["state"] not in {"current", "unselected"} for item in preview.values())))
    if active:
        raise PluginError("存在未完成事务，先核验 recover")
    if args.confirm != fingerprint:
        raise PluginError("插件操作确认摘要不同，重新预览")
    for key, item in preview.items():
        if (item["state"] in {"current", "unselected"} and action == "apply"
                or item["state"] == "current" and action == "update"):
            targets.pop(key, None)
            continue
        if item["state"] not in MUTATION_STATES[action]:
            raise PluginError(f"{key} 状态 {item['state']} 无法执行 {action}")
        target = targets[key]
        plugin, desired = target["before"]["plugin"], target["desired"]
        if action == "adopt" and (plugin["ref"] != desired["ref"] or plugin["status"] != "running"):
            raise PluginError(f"{key} 接管需从同一提交的运行中插件开始")
        if action == "adopt" and plugin["registry"] and (not desired["enabled"]
                or values(plugin) != desired["settings"]):
            raise PluginError(f"{key} 目录接管只切换来源，原启用状态和全部设置须与声明相同")
        if action == "reconcile" and not matches(plugin, desired):
            raise PluginError(f"{key} 外部状态尚未达到共享声明")
        if action == "uninstall" and plugin and (
                plugin["ref"] != target["previous_lock"]["ref"] or plugin["registry"]):
            raise PluginError(f"{key} 归属不明，停止卸载")
        if action not in {"detach", "uninstall", "reconcile"} and (
                not plugin or plugin["registry"] or plugin["ref"] != desired["ref"]):
            if not plugin or plugin["registry"]:
                assert_initial_settings(key, registered[key], desired)
            preflight_install(key, registered[key], desired["ref"])
            if plugin and plugin["ref"] != desired["ref"]:
                preflight_install(key, registered[key], plugin["ref"])
    warnings = {}
    for key, target in targets.items():
        requires_version = bool(target["desired"] and target["desired"]["ref"] in composer_releases(registered[key]))
        if messages := execute(args, key, action, target, native, verify, write_lock, start, requires_version=requires_version):
            warnings[key] = messages
    emit({"operation": action, "plugins": dict.fromkeys(targets, "verified"),
          "profile_sha256": args.plugin_profile_digest,
          **({"warnings": warnings} if warnings else {})}, args.json)
    return 0
