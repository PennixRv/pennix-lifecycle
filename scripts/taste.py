"""Fixed Codex Taste assets and native plugin identity; never edit Codex caches."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile

import tomlkit
import apply_journal
from codex_hook_state import list_hooks, request
import owned_files as files


KEY = "gpt-with-taste"
PLUGIN = "gpt-with-taste@pennix-gpt-with-taste"
MARKET = "pennix-gpt-with-taste"
MARKET_ROOT = "gpt-with-taste/marketplace"
PLUGIN_ROOT = MARKET_ROOT + "/plugins/gpt-with-taste/"
MAIN = "prompts/gpt-with-taste/main.md"
SUB = "prompts/gpt-with-taste/sub.md"
PLUGIN_FILES = {".codex-plugin/plugin.json", "hooks/steer.mjs", "hooks/local-tools.mjs",
                "hooks/hooks.json", "prompts/user-steer.md", "prompts/sub-steer.md", "prompts/agent-steer.md"}
TARGETS = {MAIN, SUB, "gpt-with-taste/LICENSE", MARKET_ROOT + "/.agents/plugins/marketplace.json",
           *(PLUGIN_ROOT + name for name in PLUGIN_FILES)}
PAYLOAD = {"LICENSE", "package.json", "pennix-source.json", "SOURCE.json", "scripts/pennix-plan.mjs",
           "src/codex-plugin.mjs", "src/hooks-overlay.mjs", "hooks/steer.mjs", "hooks/local-tools.mjs",
           "plugin/plugin.json", "plugin/marketplace.json",
           *("prompts/" + name + ".md" for name in ("main", "sub", "user-steer", "sub-steer", "agent-steer"))}
EVENTS = {"userPromptSubmit": "user", "subagentStart": "sub", "postToolUse": "agent"}
WAIT_MATCHER = r"^(?:wait_agent|multi_agent_v1\.wait_agent|multi_agent_v1wait_agent|collaboration\.wait_agent|collaborationwait_agent)$"
HASH = re.compile(r"sha256:[0-9a-f]{64}")
CURRENT_HASH = re.compile(r"sha256:[0-9a-f]{64}/sha256:[0-9a-f]{64}")


class TasteError(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise TasteError(message)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def contract(component):
    value = component.get("taste_contract")
    require(isinstance(value, dict) and set(value) == {"repository", "commit", "release", "archive", "sha256"},
            "Taste 固定来源合同无效")
    require(value["repository"] == "PennixRv/gpt-with-taste"
            and isinstance(value["commit"], str) and re.fullmatch(r"[0-9a-f]{40}", value["commit"])
            and isinstance(value["release"], str) and re.fullmatch(r"\d+\.\d+\.\d+-pennix\.\d+", value["release"])
            and isinstance(value["sha256"], str) and re.fullmatch(r"[0-9a-f]{64}", value["sha256"]),
            "Taste 必须固定真实来源、下游发行与归档摘要")
    expected = (f"https://github.com/PennixRv/gpt-with-taste/releases/download/v{value['release']}/"
                f"gpt-with-taste-{value['release']}.tar.gz")
    require(value["archive"] == expected, "Taste 只接受固定正式 GitHub 发行路径")
    return value


def receipt_path():
    return files.state_root() / "taste" / "receipt.json"


def _document(home):
    raw = files.read(home / "config.toml")
    try:
        return tomlkit.parse(raw.decode() if raw else ""), raw
    except (ValueError, UnicodeError) as error:
        raise TasteError("Codex 配置无法读取") from error


def _get(document, parts):
    value = document
    for part in parts:
        require(isinstance(value, dict), "Taste 配置字段前缀不是 table")
        if part not in value:
            return None
        value = value[part]
    return value.unwrap() if hasattr(value, "unwrap") else value


def _set(document, parts, value):
    current = document
    parents = []
    for part in parts[:-1]:
        if part not in current:
            if value is None:
                return
            current[part] = tomlkit.table()
        require(isinstance(current[part], dict), "Taste 拒绝覆盖非 table 前缀")
        parents.append((current, part))
        current = current[part]
    if value is None:
        current.pop(parts[-1], None)
        for parent, key in reversed(parents):
            if not parent[key]:
                del parent[key]
    else:
        current[parts[-1]] = value


def _field_key(parts):
    return json.dumps(parts, ensure_ascii=False)


def _parts(key):
    parts = json.loads(key)
    require(isinstance(parts, list) and all(isinstance(p, str) for p in parts)
            and (parts == ["plugins", PLUGIN, "enabled"]
                 or len(parts) == 4 and parts[:2] == ["hooks", "state"]
                 and parts[2].startswith(PLUGIN + ":hooks/hooks.json:")
                 and parts[3] in {"trusted_hash", "trusted_content_hash"}),
            "Taste 归属包含外部配置字段")
    return parts


def _fields(home, keys):
    doc, _ = _document(home)
    return {key: _get(doc, _parts(key)) for key in keys}


def write_fields(home, before, after):
    require(set(before) == set(after), "Taste 配置写入字段集合不一致")
    doc, _ = _document(home)
    for key, value in before.items():
        require(type(_get(doc, _parts(key))) is type(value) and _get(doc, _parts(key)) == value,
                "Taste 字段并发改变，未覆盖")
    binary = shutil.which("codex")
    require(binary is not None, "Codex 原生配置接口不可用")
    state = request(binary, home, "config/read", {"includeLayers": True})
    layers = [layer for layer in state["layers"] if layer["name"].get("type") == "user"
              and layer["name"].get("file") == str(home / "config.toml")]
    require(len(layers) == 1 and layers[0]["config"] == doc.unwrap(),
            "Taste 配置在原生读取前发生变化")
    # Native writes normalize every composite approval, including foreign entries.
    trust = _get(doc, ["hooks", "state"]) or {}
    require(isinstance(trust, dict) and all(not isinstance(value, dict)
            or not isinstance(value.get("trusted_hash"), str)
            or "/" not in value["trusted_hash"] for value in trust.values()),
            "既有复合信任需其原生 owner 处理，未借 Taste 写入归一化")
    edits = [{"keyPath": ".".join(json.dumps(part) for part in _parts(key)),
              "value": value, "mergeStrategy": "replace"}
             for key, value in after.items() if before[key] != value]
    if not edits:
        return
    result = request(binary, home, "config/batchWrite", {
        "edits": edits, "filePath": str(home / "config.toml"),
        "expectedVersion": layers[0]["version"], "reloadUserConfig": True})
    require(result.get("status") == "ok" and _fields(home, after) == after,
            "Taste 原生配置提交未通过或被其他层覆盖，保留事务")
    actual, _ = _document(home)
    for key in after:
        _set(doc, _parts(key), None)
        _set(actual, _parts(key), None)
    require(actual.unwrap() == doc.unwrap(), "Taste 原生配置提交改变了归属外字段，保留事务")


def parse_plan(value, source, node):
    require(isinstance(value, dict) and set(value) == {"schemaVersion", "component", "source", "main", "sub", "plugin", "files"}
            and type(value["schemaVersion"]) is int and value["schemaVersion"] == 1
            and value["component"] == KEY and value["main"] == MAIN and value["sub"] == SUB,
            "Taste 只读计划结构无效")
    meta = value["source"]
    require(isinstance(meta, dict) and set(meta) == {"schemaVersion", "release", "upstreamRepository", "upstreamCommit"}
            and type(meta["schemaVersion"]) is int and meta["schemaVersion"] == 1
            and meta["release"] == source["release"] and meta["upstreamRepository"] == "NB-Corp/gpt-with-taste"
            and isinstance(meta["upstreamCommit"], str) and re.fullmatch(r"[0-9a-f]{40}", meta["upstreamCommit"]),
            "Taste 计划的来源与正式发行不符")
    plugin = value["plugin"]
    require(isinstance(plugin, dict) and set(plugin) == {"id", "marketplace", "root", "version"}
            and plugin["id"] == PLUGIN and plugin["marketplace"] == MARKET and plugin["root"] == MARKET_ROOT
            and isinstance(plugin["version"], str) and re.fullmatch(r"\d+\.\d+\.\d+", plugin["version"]),
            "Taste 原生插件身份无效")
    require(isinstance(value["files"], list) and len(value["files"]) == len(TARGETS), "Taste 完整资产数量不符")
    assets = {}
    for item in value["files"]:
        require(isinstance(item, dict) and set(item) == {"path", "content", "sha256"}
                and isinstance(item["path"], str) and item["path"] in TARGETS and item["path"] not in assets
                and isinstance(item["content"], str) and 0 < len(item["content"].encode()) <= 512 * 1024
                and item["sha256"] == digest(item["content"].encode()), "Taste 路径、正文或摘要无效")
        assets[item["path"]] = item["content"]
    require(set(assets) == TARGETS, "Taste 计划不完整")
    market = json.loads(assets[MARKET_ROOT + "/.agents/plugins/marketplace.json"], object_pairs_hook=files.unique_pairs)
    require(market == {"name": MARKET, "plugins": [{"name": KEY,
            "source": {"source": "local", "path": "./plugins/gpt-with-taste"},
            "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"}, "category": "Developer Tools"}]},
            "Taste marketplace 不符合固定原生合同")
    manifest = json.loads(assets[PLUGIN_ROOT + ".codex-plugin/plugin.json"], object_pairs_hook=files.unique_pairs)
    require(isinstance(manifest, dict) and manifest.get("name") == KEY and manifest.get("version") == plugin["version"]
            and manifest.get("hooks") == "./hooks/hooks.json" and set(manifest) == {"name", "version", "description", "license", "hooks"}
            and manifest["license"] == "MIT", "Taste plugin manifest 无效")
    hooks = json.loads(assets[PLUGIN_ROOT + "hooks/hooks.json"], object_pairs_hook=files.unique_pairs)
    require(isinstance(hooks, dict) and set(hooks) == {"hooks"} and isinstance(hooks["hooks"], dict)
            and set(hooks["hooks"]) == {"UserPromptSubmit", "SubagentStart", "PostToolUse"}, "Taste 三事件定义不完整")
    for event, route in (("UserPromptSubmit", "user"), ("SubagentStart", "sub"), ("PostToolUse", "agent")):
        groups = hooks["hooks"][event]
        expected = {"hooks": [{"type": "command",
            "command": "'" + node.replace("'", "'\\''") + "' \"${PLUGIN_ROOT}/hooks/steer.mjs\" --route " + route,
            "timeout": 15}]}
        if event == "PostToolUse":
            expected["matcher"] = WAIT_MATCHER
        require(groups == [expected],
            "Taste 命令、matcher 或超时不符，未执行计划内 argv")
    return {"source": source, "recipe": meta, "plugin_version": plugin["version"], "node": node, "files": assets}


def source_plan(component, archive=None):
    source = contract(component)
    node = shutil.which("node")
    require(node is not None, "Taste 需要受支持的 Node")
    node = str(Path(node).resolve(strict=True))
    with tempfile.TemporaryDirectory(prefix="pennix-taste-source-") as directory:
        temporary = Path(directory)
        incoming = temporary / "source.tar.gz"
        if archive is None:
            files.download(source["archive"], incoming, limit=8 * 1024 * 1024)
        else:
            shutil.copyfile(archive, incoming)
        require(incoming.stat().st_size <= 8 * 1024 * 1024 and digest(incoming.read_bytes()) == source["sha256"],
                "Taste 发行归档摘要不符")
        root = files.extract(incoming, temporary / "source")
        members = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
        require(members == PAYLOAD, "Taste 发行载荷缺失或包含未选运行时")
        proof = json.loads((root / "SOURCE.json").read_bytes(), object_pairs_hook=files.unique_pairs)
        meta = json.loads((root / "pennix-source.json").read_bytes(), object_pairs_hook=files.unique_pairs)
        require(proof == {**meta, "repository": source["repository"], "commit": source["commit"]}
                and meta["release"] == source["release"], "Taste 发行来源与固定提交不符")
        with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as error:
            result = subprocess.run([node, str(root / "scripts/pennix-plan.mjs")], cwd=root,
                                    stdout=output, stderr=error, timeout=30, check=False)
            require(result.returncode == 0 and output.tell() <= 1024 * 1024 and error.tell() <= 16384,
                    "Taste 只读原生计划未通过")
            output.seek(0)
            value = json.load(output, object_pairs_hook=files.unique_pairs)
        return parse_plan(value, source, node)


class Native:
    def __init__(self, home):
        self.home = home
        self.binary = shutil.which("codex")
        require(self.binary is not None, "Codex 原生插件接口不可用")

    def call(self, *args):
        result = subprocess.run([self.binary, "--no-daemon", "plugin", *args, "--json"],
                                cwd=self.home, env={**os.environ, "CODEX_HOME": str(self.home)},
                                capture_output=True, text=True, timeout=60, check=False)
        require(result.returncode == 0 and len(result.stdout) <= 4 * 1024 * 1024,
                "Codex 原生插件操作结果未核验；保留事务")
        return json.loads(result.stdout, object_pairs_hook=files.unique_pairs)

    def inventory(self):
        markets = [p for p in self.call("marketplace", "list")["marketplaces"] if p["name"] == MARKET]
        # The global CLI list fetches a remote catalog even for installed-only JSON.
        installed = request(self.binary, self.home, "plugin/installed", {"cwds": []})
        require(isinstance(installed, dict) and isinstance(installed.get("marketplaces"), list)
                and isinstance(installed.get("marketplaceLoadErrors"), list)
                and not installed["marketplaceLoadErrors"], "Codex 已安装插件清单未完整核验")
        conflicts = []
        for market in installed["marketplaces"]:
            require(isinstance(market, dict) and isinstance(market.get("plugins"), list),
                    "Codex 已安装插件 marketplace 结构无效")
            for plugin in market["plugins"]:
                require(isinstance(plugin, dict) and plugin.get("installed") is True
                        and isinstance(plugin.get("name"), str) and bool(plugin["name"])
                        and isinstance(plugin.get("id"), str) and bool(plugin["id"]),
                        "Codex 已安装插件身份无效")
                if plugin["name"] == KEY and plugin["id"] != PLUGIN:
                    conflicts.append(plugin["id"])
        require(len(markets) <= 1, "Taste marketplace 原生身份重复")
        plugins = [p for p in self.call("list", "--marketplace", MARKET)["installed"] if p["pluginId"] == PLUGIN] if markets else []
        require(len(plugins) <= 1, "Taste plugin 原生身份重复")
        if markets:
            require(markets[0]["root"] == str(self.home / MARKET_ROOT)
                    and markets[0].get("marketplaceSource") == {"sourceType": "local", "source": str(self.home / MARKET_ROOT)},
                    "Taste marketplace 指向其他来源")
        return {"market": bool(markets), "plugin": plugins[0] if plugins else None, "conflicts": conflicts}

    def cache(self, desired, inventory=None):
        inventory = inventory or self.inventory()
        plugin = inventory["plugin"]
        version = desired["plugin_version"]
        require(plugin and plugin["installed"] is True and plugin["version"] == version
                and plugin["source"] == {"source": "local", "path": str(self.home / PLUGIN_ROOT)}
                and plugin["marketplaceSource"] == {"sourceType": "local", "source": str(self.home / MARKET_ROOT)},
                "Taste 原生插件版本或来源不符")
        root = self.home / "plugins/cache" / MARKET / KEY / version
        files.safe_path(root)
        for entry in root.rglob("*"):
            require(not entry.is_symlink() and (entry.is_file() or entry.is_dir()), "Taste cache 含不安全资源")
            if entry.is_file():
                require(entry.relative_to(root).as_posix() in PLUGIN_FILES | {".codex-marketplace-install.json"},
                        "Taste cache 有未知文件，未接管")
        for name in PLUGIN_FILES:
            require(files.read(root / name) == desired["files"][PLUGIN_ROOT + name].encode(), "Taste cache 字节漂移")
        return root

    def hooks(self, desired, *, trusted=False):
        root = self.cache(desired)
        rows = list_hooks(self.binary, self.home, self.home)
        require(all(not row.get("errors") for row in rows), "原生 Hook 发现存在错误")
        hooks = [h for row in rows for h in row.get("hooks", []) if h.get("pluginId") == PLUGIN]
        require(len(hooks) == 3 and {h.get("eventName") for h in hooks} == set(EVENTS), "Taste 原生三事件未完整发现")
        result = {}
        for hook in hooks:
            event = hook["eventName"]
            require(hook["source"] == "plugin" and hook["sourcePath"] == str(root / "hooks/hooks.json")
                    and hook["handlerType"] == "command" and hook.get("async") is False
                    and hook["timeoutSec"] == 15 and hook["enabled"] is True
                    and shlex.split(hook["command"]) == [desired["node"], str(root / "hooks/steer.mjs"), "--route", EVENTS[event]]
                    and hook["matcher"] == (WAIT_MATCHER if event == "postToolUse" else None)
                    and isinstance(hook["key"], str) and hook["key"].startswith(PLUGIN + ":hooks/hooks.json:")
                    and isinstance(hook["currentHash"], str) and CURRENT_HASH.fullmatch(hook["currentHash"])
                    and (not trusted or hook["trustStatus"] == "trusted"),
                    "Taste 原生 Hook 来源、命令或不透明信任标识不符")
            # Codex persists both native approval segments, not the display composite.
            declaration, content = hook["currentHash"].split("/")
            for field, value in (("trusted_hash", declaration), ("trusted_content_hash", content)):
                key = _field_key(["hooks", "state", hook["key"], field])
                require(key not in result, "Taste 原生信任标识重复")
                result[key] = value
        return result


def validate_desired(value):
    require(isinstance(value, dict) and set(value) == {"source", "recipe", "plugin_version", "node", "files"},
            "Taste 受管资产记录无效")
    source = contract({"taste_contract": value["source"]})
    require(isinstance(value["files"], dict) and set(value["files"]) == TARGETS
            and isinstance(value["node"], str) and Path(value["node"]).is_absolute(), "Taste 资产或 Node 记录无效")
    rebuilt = {"schemaVersion": 1, "component": KEY, "source": value["recipe"], "main": MAIN, "sub": SUB,
        "plugin": {"id": PLUGIN, "marketplace": MARKET, "root": MARKET_ROOT, "version": value["plugin_version"]},
        "files": [{"path": key, "content": body, "sha256": digest(body.encode())}
                  for key, body in value["files"].items() if isinstance(body, str)]}
    require(parse_plan(rebuilt, source, value["node"]) == value, "Taste 资产记录与原生计划不符")
    return value


def read_receipt(home):
    record = files.read_json(receipt_path())
    if record is None:
        return None
    validate_receipt(record, home)
    require(files.read(receipt_path(), private=True) == files.json_bytes(record), "Taste 归属记录非原生规范格式，未覆盖")
    return record


def validate_receipt(record, home):
    require(isinstance(record, dict) and set(record) == {"schema", "home", "desired", "enabled", "baseline_files", "fields_before", "fields_after"}
            and type(record["schema"]) is int and record["schema"] == 1 and record["home"] == str(home)
            and type(record["enabled"]) is bool, "Taste 归属身份无效")
    validate_desired(record["desired"])
    require(isinstance(record["baseline_files"], dict) and set(record["baseline_files"]) == TARGETS
            and all(v is None or isinstance(v, str) for v in record["baseline_files"].values()),
            "Taste 首次文件基线无效")
    require(isinstance(record["fields_before"], dict) and isinstance(record["fields_after"], dict)
            and set(record["fields_before"]) == set(record["fields_after"]), "Taste 首次字段基线无效")
    enabled_key = _field_key(["plugins", PLUGIN, "enabled"])
    require(enabled_key in record["fields_after"] and record["fields_after"][enabled_key] is record["enabled"],
            "Taste 缺少所拥有的精确启用字段")
    for values in (record["fields_before"], record["fields_after"]):
        for key, value in values.items():
            parts = _parts(key)
            require(value is None or (type(value) is bool if parts[0] == "plugins"
                    else isinstance(value, str) and HASH.fullmatch(value)), "Taste 字段记录值无效")
    return record


def _asset_values(home):
    return {key: None if (raw := files.read(home / key)) is None else raw.decode()
            for key in TARGETS}


def _assert_record(home, record, *, check_hooks=True):
    require(_asset_values(home) == record["desired"]["files"], "Taste 受管文件漂移，未覆盖")
    require(_fields(home, record["fields_after"]) == record["fields_after"], "Taste 受管字段漂移，未覆盖")
    native = Native(home)
    inventory = native.inventory()
    require(not inventory["conflicts"], "Taste 存在其他同名插件；先由原 owner 撤回，未静默并装")
    native.cache(record["desired"], inventory)
    require(inventory["plugin"]["enabled"] is record["enabled"], "Taste 原生启用状态漂移")
    if record["enabled"] and check_hooks:
        wanted = native.hooks(record["desired"], trusted=True)
        require(all(record["fields_after"].get(key) == value for key, value in wanted.items()),
                "Taste 当前原生定义与记录的精确信任不符")


def inspect(component, home, *, enabled=True):
    record = read_receipt(home)
    if record is None:
        doc, _ = _document(home)
        present = any(files.read(home / key) is not None for key in TARGETS)
        trust = _get(doc, ["hooks", "state"]) or {}
        require(isinstance(trust, dict), "原生 Hook state 不是 table")
        present = present or _get(doc, ["plugins", PLUGIN, "enabled"]) is not None or any(
            key.startswith(PLUGIN + ":") for key in trust)
        if shutil.which("codex"):
            inventory = Native(home).inventory()
            present = present or inventory["market"] or bool(inventory["conflicts"])
        return {"state": "external" if present else "missing", "owned": False, "available": False,
                "detail": "未受管 Taste，不能按名称接管" if present else "未安装 Taste"}
    _assert_record(home, record, check_hooks=enabled)
    doc, _ = _document(home)
    main_matches = _get(doc, ["model_instructions_file"]) == str(home / MAIN)
    source_matches = record["desired"]["source"] == contract(component)
    node = shutil.which("node") if enabled else None
    node_matches = not enabled or (node is not None and str(Path(node).resolve()) == record["desired"]["node"])
    state = ("upgrade-required" if not source_matches else "configuration-required"
             if enabled != record["enabled"] else "match" if node_matches else "blocked")
    return {"state": state, "owned": True, "available": state == "match" and main_matches,
            "source": record["desired"]["source"], "mode": "full" if record["enabled"] else "main-only",
            "layers": {"files": "match", "plugin": "enabled" if record["enabled"] else "disabled",
                       "trust": "exact" if record["enabled"] else "not-required",
                       "main_reference": "match" if main_matches else "pending-codex-config",
                       "delivery": "not-proven-by-status"},
            "detail": "固定资产及原生注册已核验；Main 引用由 codex-config 独立管理"}


def _intent_path(journal, step, checkpoint):
    require(isinstance(checkpoint, str) and re.fullmatch(r"[0-9a-f]{64}", checkpoint), "Taste 意图摘要无效")
    return files.state_root() / "transactions" / journal["transaction"] / (
        "taste-" + digest(step["id"].encode()) + "-" + checkpoint + ".json")


def prepare_journal(journal, step_id):
    step = apply_journal.step(journal, step_id)
    return apply_journal.set_target(journal, step_id, {**step["target"], "taste_protocol": 1})


def _operation(home):
    journal = apply_journal.read()
    require(journal is not None and journal.get("schema") == 2
            and journal["identity"] == {"home": str(Path.home()), "codex_home": str(home), "state_root": str(files.state_root())},
            "Taste 缺少同目标原生事务")
    steps = [s for s in journal["steps"] if s["component"] == KEY and s["status"] == "started"]
    require(len(steps) == 1 and type(steps[0]["target"].get("taste_protocol")) is int
            and steps[0]["target"]["taste_protocol"] == 1, "Taste 缺少唯一已启动步骤")
    return journal, steps[0]


def _save_intent(journal, step, intent):
    output = files.json_bytes(intent)
    checkpoint = digest(output)
    path = _intent_path(journal, step, checkpoint)
    before = files.read(path, private=True)
    require(before is None or before == output, "Taste 不可变意图已改变")
    files.replace(path, output, before)
    # Never replace the previous checkpoint before its journal reference changes.
    current = apply_journal.read()
    target = apply_journal.step(current, step["id"])["target"]
    return apply_journal.set_target(current, step["id"], {**target, "taste_intent": checkpoint})


def _write_assets(home, before, after):
    require(set(before) == set(after) == TARGETS, "Taste 文件写入集合不一致")
    for name in sorted(TARGETS):
        files.replace(home / name, None if after[name] is None else after[name].encode(),
                      None if before[name] is None else before[name].encode())


def apply(component, home, *, enabled, upgrade=False, archive=None):
    require(type(enabled) is bool and type(upgrade) is bool, "Taste 模式和更新标识必须是布尔值")
    journal, step = _operation(home)
    require(step["target"].get("source") == contract(component), "Taste 固定来源与原事务不符")
    previous = read_receipt(home)
    if previous:
        _assert_record(home, previous, check_hooks=enabled)
        require(upgrade or previous["desired"]["source"] == contract(component),
                "普通 apply 不升级 Taste 固定来源；请显式 update")
    desired = (previous["desired"] if previous and not enabled and previous["desired"]["source"] == contract(component)
               else source_plan(component, archive))
    if previous and previous["desired"]["plugin_version"] == desired["plugin_version"]:
        require(all(previous["desired"]["files"][PLUGIN_ROOT + name] == desired["files"][PLUGIN_ROOT + name]
                    for name in PLUGIN_FILES), "Taste 插件内容改变但版本未递增，未替换同版缓存")
    doc, _ = _document(home)
    require(not enabled or _get(doc, ["features", "hooks"]) is True, "完整 Taste 模式要求既有 features.hooks=true；未覆盖禁用策略")
    native = Native(home)
    inventory = native.inventory()
    require(not inventory["conflicts"], "Taste 存在其他同名插件；先由原 owner 撤回，未静默并装")
    before = _asset_values(home)
    enabled_key = _field_key(["plugins", PLUGIN, "enabled"])
    keys = set(previous["fields_after"] if previous else {}) | {enabled_key}
    fields_before = _fields(home, keys)
    if previous is None:
        require(not inventory["market"] and not inventory["plugin"] and all(v is None for v in before.values())
                and fields_before[enabled_key] is None and _get(doc, ["model_instructions_file"]) not in {str(home / MAIN), str(home / SUB), MAIN, SUB},
                "Taste 既有文件、注册、引用或禁用字段没有可信归属")
        trust = _get(doc, ["hooks", "state"]) or {}
        require(isinstance(trust, dict) and not any(k.startswith(PLUGIN + ":") for k in trust),
                "Taste 存在未知信任，不接管")
    baseline = previous["fields_before"].copy() if previous else fields_before.copy()
    staged = {key: None for key in keys}
    staged[enabled_key] = False
    intent = {"schema": 1, "operation": "configure", "home": str(home), "transaction": journal["transaction"], "step": step["id"],
              "before": previous, "desired": desired, "enabled": enabled,
              "files_before": before, "files_after": desired["files"],
              "fields_before": fields_before, "fields_after": staged,
              "receipt_after": None}
    _save_intent(journal, step, intent)
    write_fields(home, fields_before, staged)
    _write_assets(home, before, desired["files"])
    if inventory["plugin"]:
        native.call("remove", PLUGIN)
    native.call("marketplace", "add", str(home / MARKET_ROOT))
    native.call("add", PLUGIN)
    native.cache(desired)
    trust = native.hooks(desired) if enabled else {}
    keys |= set(trust)
    fields_before.update({key: _get(doc, _parts(key)) for key in keys - set(fields_before)})
    for key in keys:
        baseline.setdefault(key, fields_before[key])
    fields_after = {key: None for key in keys}
    fields_after.update(trust)
    fields_after[enabled_key] = enabled
    # Do not overwrite a newly discovered trust value that has another owner.
    for key in trust:
        require(fields_before[key] is None or previous is not None and key in previous["fields_after"],
                "Taste 新定义已有外部信任字段，未覆盖")
    record = {"schema": 1, "home": str(home), "desired": desired, "enabled": enabled,
              "baseline_files": previous["baseline_files"] if previous else before,
              "fields_before": baseline, "fields_after": fields_after}
    intent.update(fields_before=fields_before, fields_after=fields_after, receipt_after=record)
    _save_intent(journal, step, intent)
    current = _fields(home, keys)
    allowed = {key: None for key in keys}
    allowed[enabled_key] = True
    require(current == allowed, "Taste 原生安装期间字段改变，保留事务")
    write_fields(home, current, fields_after)
    files.replace(receipt_path(), files.json_bytes(record), None if previous is None else files.json_bytes(previous))
    _assert_record(home, record)
    return "changed"


def _unused(home):
    doc, _ = _document(home)
    references = {str(home / MAIN), str(home / SUB), MAIN, SUB}
    pending = [doc]
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
        elif isinstance(value, str):
            require(value not in references, "Taste 文件仍有配置引用；先由配置 owner 撤回，再卸载")


def uninstall(home):
    journal, step = _operation(home)
    previous = read_receipt(home)
    if previous is None:
        return "no-op"
    _assert_record(home, previous, check_hooks=False)
    _unused(home)
    before = _asset_values(home)
    fields_before = _fields(home, previous["fields_after"])
    enabled_key = _field_key(["plugins", PLUGIN, "enabled"])
    intent = {"schema": 1, "operation": "uninstall", "home": str(home), "transaction": journal["transaction"],
              "step": step["id"], "before": previous, "desired": previous["desired"], "enabled": False,
              "files_before": before, "files_after": previous["baseline_files"],
              "fields_before": fields_before, "fields_after": previous["fields_before"], "receipt_after": None}
    _save_intent(journal, step, intent)
    write_fields(home, fields_before, {**fields_before, enabled_key: False})
    native = Native(home)
    native.call("remove", PLUGIN)
    native.call("marketplace", "remove", MARKET)
    current = _fields(home, fields_before)
    require(all(current[key] == value for key, value in fields_before.items() if key != enabled_key)
            and current[enabled_key] in (None, False), "Taste 原生卸载期间字段变化，保留事务")
    write_fields(home, current, intent["fields_after"])
    _unused(home)
    _write_assets(home, before, intent["files_after"])
    files.replace(receipt_path(), None, files.json_bytes(previous))
    require(not native.inventory()["market"] and _asset_values(home) == intent["files_after"],
            "Taste 卸载后置条件未通过")
    return "changed"


def recover(home, journal, step, resolution):
    require(resolution in {"completed", "restored", "not-started"}
            and journal["identity"] == {"home": str(Path.home()), "codex_home": str(home), "state_root": str(files.state_root())}
            and step["component"] == KEY and step["status"] in {"started", "unknown"}
            and type(step["target"].get("taste_protocol")) is int and step["target"]["taste_protocol"] == 1,
            "Taste 恢复缺少同事务、步骤或目标")
    expected = step["target"].get("taste_intent")
    if expected is None:
        require(resolution == "not-started", "Taste 没有已发布写入意图，只能证明 not-started")
        return {"resolution": resolution, "effect": "none", "desired_applied": False}
    raw = files.read(_intent_path(journal, step, expected), private=True)
    require(raw is not None and digest(raw) == expected, "Taste 恢复意图缺失或摘要不符")
    intent = json.loads(raw, object_pairs_hook=files.unique_pairs)
    require(isinstance(intent, dict) and set(intent) == {"schema", "operation", "home", "transaction", "step",
            "before", "desired", "enabled", "files_before", "files_after", "fields_before", "fields_after", "receipt_after"}
            and type(intent["schema"]) is int and intent["schema"] == 1
            and intent["operation"] in {"configure", "uninstall"} and intent["home"] == str(home)
            and intent["transaction"] == journal["transaction"] and intent["step"] == step["id"]
            and type(intent["enabled"]) is bool, "Taste 恢复意图身份无效")
    validate_desired(intent["desired"])
    previous = intent["before"]
    after = intent["receipt_after"]
    for record in (previous, after):
        if record is not None:
            validate_receipt(record, home)
    for values in (intent["files_before"], intent["files_after"]):
        require(isinstance(values, dict) and set(values) == TARGETS
                and all(v is None or isinstance(v, str) for v in values.values()), "Taste 恢复文件集合无效")
    require(isinstance(intent["fields_before"], dict) and isinstance(intent["fields_after"], dict)
            and set(intent["fields_before"]) == set(intent["fields_after"]), "Taste 恢复字段集合无效")
    for key in intent["fields_before"]:
        parts = _parts(key)
        for values in (intent["fields_before"], intent["fields_after"]):
            value = values[key]
            require(value is None or (type(value) is bool if parts[0] == "plugins"
                    else isinstance(value, str) and HASH.fullmatch(value)), "Taste 恢复字段值无效")
    require((intent["operation"] == "configure" and intent["files_after"] == intent["desired"]["files"]
             or intent["operation"] == "uninstall" and previous is not None and after is None
             and intent["files_after"] == previous["baseline_files"])
            and (previous is None or intent["files_before"] == previous["desired"]["files"]),
            "Taste 恢复前后集合与记录不符")
    before_raw = files.json_bytes(previous) if previous else None
    after_raw = files.json_bytes(after) if after else None
    observed_receipt = files.read(receipt_path(), private=True)
    require(observed_receipt in (before_raw, after_raw), "Taste receipt 有外部变化，未恢复")
    observed_files = _asset_values(home)
    require(all(value in (intent["files_before"][key], intent["files_after"][key])
                for key, value in observed_files.items()), "Taste 文件有外部变化，未恢复")
    current = _fields(home, intent["fields_before"])
    enabled_key = _field_key(["plugins", PLUGIN, "enabled"])
    require(all(value in (intent["fields_before"][key], intent["fields_after"][key])
                or key == enabled_key and (value is None or type(value) is bool)
                or _parts(key)[0] == "hooks" and value is None for key, value in current.items()),
            "Taste 配置有外部变化，未恢复")
    doc, _ = _document(home)
    trust = _get(doc, ["hooks", "state"]) or {}
    require(isinstance(trust, dict) and all(not key.startswith(PLUGIN + ":")
            or _field_key(["hooks", "state", key, "trusted_hash"]) in current for key in trust),
            "Taste 有未记录信任字段，未恢复")
    native = Native(home)
    inventory = native.inventory()
    require(not inventory["conflicts"], "Taste 恢复发现其他同名插件；先由原 owner 撤回")
    if inventory["plugin"]:
        candidates = [intent["desired"], *([previous["desired"]] if previous else [])]
        matching = []
        for candidate in candidates:
            try:
                native.cache(candidate, inventory)
                matching.append(candidate)
            except TasteError:
                pass
        require(bool(matching), "Taste 当前缓存不是已记录前后版本，未恢复")
    if resolution == "completed":
        require(observed_receipt == after_raw and observed_files == intent["files_after"]
                and current == intent["fields_after"]
                and (intent["operation"] != "configure" or after is not None), "Taste 完成证据不足")
        if after:
            _assert_record(home, after)
        else:
            require(not inventory["market"] and not inventory["plugin"], "Taste 卸载尚未完成")
            _unused(home)
        return {"resolution": resolution, "effect": "completed", "desired_applied": True}
    if resolution == "not-started":
        require(observed_receipt == before_raw and observed_files == intent["files_before"]
                and current == intent["fields_before"], "Taste 已有副作用，不能证明 not-started")
        if previous:
            _assert_record(home, previous)
        else:
            require(not inventory["market"] and not inventory["plugin"], "Taste 已有原生登记")
        return {"resolution": resolution, "effect": "none", "desired_applied": False}
    write_fields(home, current, {**current, enabled_key: False})
    if inventory["plugin"]:
        native.call("remove", PLUGIN)
    if previous is None:
        _unused(home)
    _write_assets(home, observed_files, intent["files_before"])
    if previous:
        native.call("marketplace", "add", str(home / MARKET_ROOT))
        native.call("add", PLUGIN)
        native.cache(previous["desired"])
    elif inventory["market"]:
        native.call("marketplace", "remove", MARKET)
    now = _fields(home, intent["fields_before"])
    require(all(now[key] == current[key] for key in current if key != enabled_key)
            and (now[enabled_key] is None or type(now[enabled_key]) is bool),
            "Taste 恢复期间发生新的字段变化")
    write_fields(home, now, intent["fields_before"])
    files.replace(receipt_path(), before_raw, observed_receipt)
    if previous:
        _assert_record(home, previous)
    else:
        require(_asset_values(home) == intent["files_before"] and not native.inventory()["market"], "Taste 首装恢复未完成")
    return {"resolution": resolution, "effect": "restored", "desired_applied": False}
