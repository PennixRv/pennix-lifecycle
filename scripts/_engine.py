"""Owner operations for the versioned lifecycle tool."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import tomllib
import urllib.request
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path
import sys
from typing import Any

import host
import skill_collections
import owned_files
import local_clients
import npm_closure
import ponytail


SCRIPT_ROOT = Path(__file__).resolve().parent
ROOT = SCRIPT_ROOT.parent
TEMPLATE_ROOT = ROOT / "templates"
VERSION_RE = re.compile(r"(?<![A-Za-z0-9])v?(\d+(?:\.\d+)+(?:[-+][A-Za-z0-9.-]+|[A-Za-z][A-Za-z0-9.-]*)?)")
PACKAGE_NAME = re.compile(r"^[A-Za-z0-9@._+:/-]+$")
BEGIN_AGENTS = "# pennix-lifecycle:managed-agents:begin"
END_AGENTS = "# pennix-lifecycle:managed-agents:end"
BEGIN_TMUX = "# pennix-lifecycle:managed-tmux:begin"
END_TMUX = "# pennix-lifecycle:managed-tmux:end"
LEGACY_TMUX = ('set -g default-terminal "xterm-256color"\n'
               'set-option -ga terminal-overrides ",xterm-256color:Tc"\n'
               'set -g window-style "fg=#F5F5F5,bg=#1E1E1E"\n'
               'set -g window-active-style "fg=#F5F5F5,bg=#1E1E1E"')
_plan_queries = ContextVar("plan_queries", default=None)


@contextmanager
def plan_queries():
    """Reuse successful identity reads only within one read-only plan."""
    token = _plan_queries.set({})
    try:
        yield
    finally:
        _plan_queries.reset(token)


class BootstrapError(RuntimeError):
    """An owner operation cannot safely continue."""


def load_catalog(path: Path) -> dict[str, Any]:
    def pairs(items):
        value: dict[str, Any] = {}
        for key, item in items:
            if key in value:
                raise BootstrapError(f"catalog contains duplicate key: {key}")
            value[key] = item
        return value

    try:
        value = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=pairs)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise BootstrapError(f"cannot read catalog: {path}") from error
    if (not isinstance(value, dict) or value.get("schema") != 3
            or not isinstance(value.get("components"), dict)
            or not isinstance(value.get("configuration_targets"), dict)):
        raise BootstrapError("catalog schema 3 is required")
    for target, spec in value["configuration_targets"].items():
        if (not isinstance(target, str) or not isinstance(spec, dict)
                or not isinstance(spec.get("select"), str)
                or not isinstance(spec.get("owner"), str)
                or not isinstance(spec.get("component"), str)
                or not isinstance(spec.get("command"), list)
                or not isinstance(spec.get("values"), dict)
                or not isinstance(spec.get("secrets"), dict)):
            raise BootstrapError(f"configuration target contract is invalid: {target}")
        if any(not isinstance(item, str) or not item for item in spec["command"]):
            raise BootstrapError(f"configuration target command is invalid: {target}")
        if any(not isinstance(item, str) or not item for item in [*spec["values"].values(), *spec["secrets"].values()]):
            raise BootstrapError(f"configuration target field mapping is invalid: {target}")
    for key, component in value["components"].items():
        if not isinstance(key, str) or not isinstance(component, dict):
            raise BootstrapError("catalog component is invalid")
        component["id"] = key
        if component.get("delivery") not in {"package", "plugin", "client", "static", "collection", "state"}:
            raise BootstrapError(f"catalog delivery is invalid: {key}")
        actions = component.get("actions")
        if (not isinstance(actions, dict) or not actions
                or not set(actions) <= {"install", "configure", "upgrade", "uninstall", "verify", "reconcile"}
                or any(not isinstance(value, str) or value not in {"managed", "native-owner", "not-applicable"} for value in actions.values())
                or component.get("delivery") == "state" and any(value != "not-applicable" for value in actions.values())):
            raise BootstrapError(f"catalog actions are invalid: {key}")
        marketplace = component.get("plugin", {}).get("marketplace", {})
        if "branch" in marketplace:
            raise BootstrapError(f"catalog marketplace branch is unsupported: {key}")
        if (component.get("delivery") in {"package", "plugin", "client", "collection"}
                and (not isinstance(component.get("lock_source"), str) or not component["lock_source"])):
            raise BootstrapError(f"catalog lock source is missing: {key}")
        if "lock_source_aliases" in component:
            aliases = component["lock_source_aliases"]
            if (component.get("delivery") not in {"package", "plugin", "client", "collection"}
                    or not isinstance(aliases, list) or not aliases
                    or any(not isinstance(alias, str) or not alias for alias in aliases)
                    or len(aliases) != len(set(aliases))
                    or component["lock_source"] in aliases):
                raise BootstrapError(f"catalog lock source aliases are invalid: {key}")
        if component.get("delivery") == "collection":
            contract = component.get("collection_contract")
            if not isinstance(contract, dict) or set(contract) not in (
                    {"directory", "source"}, {"directory", "source", "archive_sha256"},
                    {"directory", "source", "documentation_only", "archive_sha256"}):
                raise BootstrapError(f"collection manifest contract is invalid: {key}")
            source = contract["source"]
            if "archive_sha256" in contract and not re.fullmatch(r"[0-9a-f]{64}", str(contract["archive_sha256"])):
                raise BootstrapError(f"collection archive pin is invalid: {key}")
            if not isinstance(source, dict) or set(source) not in ({"repo", "manifest"}, {"repo", "ref", "manifest"}):
                raise BootstrapError(f"collection source contract is invalid: {key}")
            if ("documentation_only" in contract
                    and (contract["documentation_only"] is not True or contract["directory"] != key
                         or not re.fullmatch(r"[0-9a-f]{40}", str(source.get("ref", "")))
                         or not re.fullmatch(r"[0-9a-f]{64}", str(contract["archive_sha256"])))):
                raise BootstrapError(f"documentation collection requires an exact source and archive pin: {key}")
        presentation = component.get("presentation_runtime")
        if presentation is not None and (
                key != "pennix-skills" or component.get("delivery") != "collection"
                or not isinstance(presentation, dict)
                or set(presentation) != {"bundle_id", "url", "sha256"}
                or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]+", str(presentation["bundle_id"]))
                or not str(presentation["url"]).startswith(
                    "https://github.com/PennixRv/pennix-lifecycle/releases/download/v")
                or not re.fullmatch(r"[0-9a-f]{64}", str(presentation["sha256"]))):
            raise BootstrapError(f"presentation runtime contract is invalid: {key}")
        package = component.get("package", {})
        if not isinstance(package, dict):
            raise BootstrapError(f"catalog package is invalid: {key}")
        for flag in ("identity_only", "external_satisfies", "resolve_dependencies"):
            if flag in package and (package[flag] is not True or package.get("source") != "official"
                                    or component.get("native_config")):
                raise BootstrapError(f"catalog package policy is invalid: {key}")
        if package.get("identity_only") and "probe" in component:
            raise BootstrapError(f"identity-only package must not declare an executable: {key}")
        if "architecture" in package and (package.get("source") != "official"
                                          or package["architecture"] not in {"any", "x86_64"}):
            raise BootstrapError(f"official package architecture is invalid: {key}")
        if any(field in package for field in ("extras", "with", "imports")):
            if (package.get("source") != "uv"
                    or any(not isinstance(package.get(field, []), list) for field in ("extras", "with"))
                    or not isinstance(package.get("imports", {}), dict)
                    or any(not isinstance(k, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", k)
                           or not isinstance(v, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", v)
                           for k, v in package.get("imports", {}).items())):
                raise BootstrapError(f"catalog uv runtime is invalid: {key}")
            try:
                host.package_install_command("uv", package["name"], extras=package.get("extras"),
                                             requirements=package.get("with"))
            except (KeyError, TypeError, ValueError) as error:
                raise BootstrapError(f"catalog uv requirements are invalid: {key}") from error
    return value


def normalize_version(raw: str) -> str | None:
    matches = VERSION_RE.findall(raw.replace("_", ""))
    return matches[0] if matches else None


def _prefix(component: dict[str, Any]) -> Path | None:
    package = component.get("package")
    if not isinstance(package, dict) or package.get("source") != "npm":
        return None
    value = package.get("prefix")
    if not isinstance(value, str):
        raise BootstrapError("npm prefix is missing")
    expanded = Path(os.path.expandvars(os.path.expanduser(value)))
    if not expanded.is_absolute():
        raise BootstrapError("npm prefix must be absolute")
    return expanded


def _command(component: dict[str, Any]) -> str | None:
    probe = component.get("probe")
    if not isinstance(probe, str) or not PACKAGE_NAME.fullmatch(probe):
        return None
    prefix = _prefix(component)
    if prefix is not None:
        candidate = prefix / "bin" / probe
        return str(candidate) if candidate.is_file() else None
    if probe == "pnpm" and component.get("package", {}).get("source") == "official":
        return "/usr/bin/pnpm" if Path("/usr/bin/pnpm").is_file() else None
    return shutil.which(probe)


def _version(component: dict[str, Any], command: str, *, legacy: bool = False) -> str | None:
    queries = _plan_queries.get()
    key = ("version", id(component), command, legacy)
    if queries is not None and key in queries:
        return queries[key][1]
    value = _query_version(component, command, legacy=legacy)
    if queries is not None and value is not None:
        queries[key] = (component, value)
    return value


def _query_version(component: dict[str, Any], command: str, *, legacy: bool = False) -> str | None:
    if component.get("package", {}).get("identity_only"):
        return package_identity(component)["version"]
    try:
        if component.get("package", {}).get("name") == "@pennixrv/codegraph":
            root = _prefix(component) / "lib/node_modules/@pennixrv/codegraph"
            _codegraph_platform(root, json.loads((root / "package.json").read_text())["version"])
        environment = {**os.environ, "CODEGRAPH_MANAGED": "1"} if component.get("package", {}).get("name") == "@pennixrv/codegraph" else None
        result = subprocess.run(
            [command, *[str(item) for item in component.get("version_args", [])]],
            capture_output=True, text=True, timeout=10, check=False, env=environment,
        )
    except (OSError, subprocess.TimeoutExpired, BootstrapError, ValueError, KeyError):
        return None
    if result.returncode:
        return None
    raw = (result.stdout or result.stderr).strip()
    if legacy:
        matches = VERSION_RE.findall(raw.replace('_', ''))
        return matches[-1] if matches else None
    return normalize_version(raw)


def _target_version(component: dict[str, Any]) -> str | None:
    target = component.get("_candidate_target") or component.get("_lock_target")
    value = target.get("version") if isinstance(target, dict) else None
    return value if isinstance(value, str) else None


def _static_target(component_id: str, codex_home: Path) -> Path:
    if component_id == "codex-agents":
        return codex_home / "AGENTS.md"
    if component_id == "tmux-config":
        return Path.home() / ".tmux.conf"
    raise BootstrapError(f"unsupported static component: {component_id}")


def _template(component: dict[str, Any]) -> str:
    name = component.get("template", {}).get("name") if isinstance(component.get("template"), dict) else None
    if not isinstance(name, str) or Path(name).name != name:
        raise BootstrapError("static template is invalid")
    path = TEMPLATE_ROOT / name
    try:
        value = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise BootstrapError(f"static template is unavailable: {name}") from error
    if not value.strip():
        raise BootstrapError(f"static template is empty: {name}")
    return value


def _read(path: Path) -> str:
    if not path.exists():
        return ""
    if path.is_symlink() or not path.is_file():
        raise BootstrapError(f"unsafe static target: {path}")
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise BootstrapError(f"cannot read static target: {path}") from error


def _write(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise BootstrapError(f"unsafe static target: {path}")
    descriptor, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(value)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _agents_block(template: str) -> str:
    return f"{BEGIN_AGENTS}\n{template.rstrip()}\n{END_AGENTS}"


def _agents_receipt(path: Path) -> Path:
    return owned_files.state_root() / "static" / (hashlib.sha256(str(path).encode()).hexdigest() + ".json")


def _agents_record(path: Path, content: bytes) -> dict:
    return {"schema": 1, "path": str(path), "digest": hashlib.sha256(content).hexdigest()}


def _static_state(component_id: str, codex_home: Path, component: dict[str, Any]) -> str:
    path = _static_target(component_id, codex_home)
    before = owned_files.read(path)
    current = before.decode("utf-8") if before is not None else ""
    if component_id == "codex-agents":
        if not current:
            return "missing"
        receipt = owned_files.read_json(_agents_receipt(path))
        raw = owned_files.read(path)
        if raw is not None and receipt == _agents_record(path, raw):
            return "current" if current == _template(component) else "outdated"
        return "drifted"
    block = f"{BEGIN_TMUX}\n{_template(component).rstrip()}\n{END_TMUX}"
    if not current:
        return "missing"
    if BEGIN_TMUX not in current and END_TMUX not in current:
        return "missing"
    if current.count(BEGIN_TMUX) != 1 or current.count(END_TMUX) != 1:
        return "drifted"
    start = current.index(BEGIN_TMUX)
    finish = current.index(END_TMUX, start) + len(END_TMUX)
    if current[start:finish] == block:
        return "current"
    return "outdated" if current[start:finish] == f"{BEGIN_TMUX}\n{LEGACY_TMUX}\n{END_TMUX}" else "drifted"


def _operate_static(component_id: str, codex_home: Path, component: dict[str, Any], operation: str,
                    expected_sha256: str | None = None, before_write=None) -> str:
    path = _static_target(component_id, codex_home)
    state = _static_state(component_id, codex_home, component)
    if component_id == "codex-agents":
        before = owned_files.read(path)
        receipt_path = _agents_receipt(path)
        before_receipt = owned_files.read(receipt_path, private=True)
        if expected_sha256 is not None:
            if (operation != "upgrade" or not re.fullmatch(r"[0-9a-f]{64}", expected_sha256)
                    or before is None or hashlib.sha256(before).hexdigest() != expected_sha256):
                raise BootstrapError("AGENTS.md 与已审阅的 SHA-256 不符；未执行修改")
            state = "outdated"
        if operation == "uninstall":
            if state == "missing":
                record = owned_files.read_json(receipt_path)
                if record is not None:
                    if record.get("schema") != 1 or record.get("path") != str(path) or not re.fullmatch(r"[0-9a-f]{64}", record.get("digest", "")):
                        raise BootstrapError("孤立 AGENTS receipt 无法证明目标")
                    if before_write:
                        before_write([(receipt_path, before_receipt, None)])
                    owned_files.replace(receipt_path, None, before_receipt)
                elif before_write:
                    before_write([(path, before, before), (receipt_path, before_receipt, before_receipt)])
                return "no-op"
            if state not in {"current", "outdated"}:
                raise BootstrapError(f"refusing {state} AGENTS.md")
            if before_write:
                before_write([(path, before, None), (receipt_path, before_receipt, None)])
            owned_files.replace(path, None, before)
            owned_files.replace(receipt_path, None, before_receipt)
            return "changed"
        if state == "current":
            receipt = owned_files.json_bytes(_agents_record(path, before))
            if before_write:
                before_write([(path, before, before), (receipt_path, before_receipt, receipt)])
            owned_files.replace(receipt_path, receipt, before_receipt)
            return "no-op"
        if state != "missing" and not (state == "outdated" and operation == "upgrade"):
            raise BootstrapError(f"refusing {state} AGENTS.md")
        output = _template(component).encode()
        if before_write:
            before_write([(path, before, output),
                          (receipt_path, before_receipt, owned_files.json_bytes(_agents_record(path, output)))])
        owned_files.replace(path, output, before)
        try:
            owned_files.replace(receipt_path, owned_files.json_bytes(_agents_record(path, output)), before_receipt)
        except BaseException:
            owned_files.replace(path, before, output)
            raise
        return "changed"

    before = owned_files.read(path)
    current = before.decode("utf-8") if before is not None else ""
    block = f"{BEGIN_TMUX}\n{_template(component).rstrip()}\n{END_TMUX}"
    if operation == "uninstall":
        if state == "missing":
            if before_write:
                before_write([(path, before, before)])
            return "no-op"
        if state != "current":
            raise BootstrapError(f"refusing {state} tmux config")
        start = current.index(BEGIN_TMUX)
        finish = current.index(END_TMUX, start) + len(END_TMUX)
        if before_write:
            before_write([(path, before, (current[:start] + current[finish:]).encode())])
        owned_files.replace(path, (current[:start] + current[finish:]).encode(), before)
        return "changed"
    if state == "current":
        if before_write:
            before_write([(path, before, before)])
        return "no-op"
    if state == "outdated":
        start = current.index(BEGIN_TMUX)
        finish = current.index(END_TMUX, start) + len(END_TMUX)
        output = current[:start] + block + current[finish:]
        legacy = ("# >>> pennix-workflow-lifecycle:tmux-config:v1 >>>\n"
                  "# template-revision: sha256:41715d030309cdb256a592ffebbae456a478c89ab101bc7c69db27ac4a137cd8\n"
                  "# block-digest: sha256:755d66771bdd45fc0d39d776b4fe76f6bfdb93786e54ee29c77c5436c1b22425\n"
                  + LEGACY_TMUX + "\n# <<< pennix-workflow-lifecycle:tmux-config:v1 <<<\n")
        output = output.replace(legacy, "")
        if before_write:
            before_write([(path, before, output.encode())])
        owned_files.replace(path, output.encode(), before)
        return "changed"
    if state != "missing":
        raise BootstrapError(f"refusing {state} tmux config")
    output = (current + ("\n" if current and not current.endswith("\n") else "") + block + "\n").encode()
    if before_write:
        before_write([(path, before, output)])
    owned_files.replace(path, output, before)
    return "changed"


def _collection_destination(component: dict[str, Any], codex_home: Path) -> Path:
    return skill_collections.destination(component, codex_home)


def collection_owned(component: dict[str, Any], codex_home: Path) -> bool:
    return skill_collections.owned(component, codex_home)


def _collection_state(component: dict[str, Any], codex_home: Path) -> str:
    return skill_collections.inspect(component, codex_home)[0]


def _operate_collection(component: dict[str, Any], codex_home: Path, operation: str, *, candidate: dict | None = None) -> str:
    try:
        return skill_collections.operate(component, codex_home, operation, candidate=candidate)
    except (skill_collections.CollectionError, OSError, subprocess.TimeoutExpired) as error:
        raise BootstrapError(str(error)) from error


def _marketplace_installed(codex: str, home: Path, marketplace: str) -> list[dict]:
    try:
        result = subprocess.run([codex, "plugin", "list", "--marketplace", marketplace, "--json"],
                                capture_output=True, text=True, check=False,
                                env={**os.environ, "CODEX_HOME": str(home)}, timeout=30)
        if result.returncode:
            raise BootstrapError(f"Codex 无法查询指定 Marketplace：{marketplace}")
        entries = json.loads(result.stdout)["installed"]
    except subprocess.TimeoutExpired as error:
        raise BootstrapError(f"Codex 查询指定 Marketplace 超时：{marketplace}") from error
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise BootstrapError(f"Codex 未返回可核验的 Marketplace 清单：{marketplace}") from error
    if not isinstance(entries, list) or any(
            not isinstance(item, dict) or not isinstance(item.get("pluginId"), str)
            or not item["pluginId"].endswith("@" + marketplace) for item in entries):
        raise BootstrapError(f"Codex 返回的插件清单超出指定 Marketplace：{marketplace}")
    return entries


def _plugin_snapshot(component: dict[str, Any], codex_home: Path, *, installed_only: bool = False) -> dict[str, str] | None:
    plugin = component.get("plugin")
    if not isinstance(plugin, dict):
        return None
    codex = shutil.which("codex")
    if not codex:
        return None
    entries = _marketplace_installed(codex, codex_home, plugin["marketplace"]["name"])
    try:
        installed = [item for item in entries if item["pluginId"] == plugin["id"]]
        if len(installed) != 1:
            return None
        item = installed[0]
        market_result = subprocess.run([codex, "plugin", "marketplace", "list", "--json"], capture_output=True,
                                       text=True, check=False,
                                       env={**os.environ, "CODEX_HOME": str(codex_home)}, timeout=30)
        if market_result.returncode:
            return None
        marketplaces = [market for market in json.loads(market_result.stdout).get("marketplaces", [])
                        if isinstance(market, dict) and market.get("name") == plugin["marketplace"]["name"]]
        if len(marketplaces) != 1 or item.get("enabled") is not True:
            return None
        market = marketplaces[0]
        if (market.get("marketplaceSource", {}).get("source") != plugin["marketplace"]["source"]
                or item.get("source", {}).get("url") != plugin["marketplace"]["source"]):
            return None
        root = Path(market.get("root", ""))
        if installed_only:
            # Marketplace replacement may affect every plugin registered from that source.
            if (not _plugin_tree_clean(root) or any(other["pluginId"] != plugin["id"] for other in entries)):
                return None
            name, marketplace = plugin["id"].split("@")
            version = item.get("version")
            if any(not isinstance(part, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", part)
                   for part in (name, marketplace, version)):
                return None
            root = codex_home / "plugins/cache" / marketplace / name / version
            owned_files.safe_path(root)
            if root.is_symlink() or not root.is_dir():
                return None
        head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True,
                              timeout=15, check=False)
        clean = _plugin_tree_clean(root)
        try:
            manifest = json.loads((root / ".codex-plugin/plugin.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        version = item.get("version")
        name = plugin["id"].split("@", 1)[0]
        if (head.returncode or not clean
                or not re.fullmatch(r"[0-9a-f]{40}", head.stdout.strip())
                or not isinstance(version, str) or manifest.get("name") != name
                or manifest.get("version") != version):
            return None
        snapshot = {"source": component["lock_source"], "version": version, "ref": head.stdout.strip()}
        selected_plugin = {**plugin, "marketplace": {**plugin["marketplace"], "ref": snapshot["ref"]}}
        if not installed_only and not _plugin_refs(codex, codex_home, selected_plugin, version):
            return None
        return snapshot
    except (json.JSONDecodeError, TypeError, KeyError, OSError, subprocess.TimeoutExpired):
        return None


def _plugin_receipt_path(component_id: str) -> Path:
    if not PACKAGE_NAME.fullmatch(component_id):
        raise BootstrapError("plugin identity is invalid")
    return owned_files.state_root() / "plugins" / f"{component_id}.json"


def _plugin_receipt(component_id: str, component: dict[str, Any]) -> dict[str, str] | None:
    if ponytail.selected(component):
        return ponytail.receipt_entry(ponytail.receipt(component)[0])
    value = owned_files.read_json(_plugin_receipt_path(component_id))
    if value is None:
        return None
    plugin = component["plugin"]
    if (not isinstance(value, dict) or set(value) - {"target"} != {"schema", "component", "id", "source", "version", "ref"}
            or type(value["schema"]) is not int or value["schema"] != 1 or value["component"] != component_id
            or value["id"] != plugin["id"] or value["source"] != component["lock_source"]
            or not isinstance(value["version"], str) or not re.fullmatch(r"[0-9a-f]{40}", value["ref"])):
        raise BootstrapError(f"plugin ownership receipt is invalid: {component_id}")
    if "target" in value and value["target"] != owned_files.target_identity():
        raise BootstrapError("plugin receipt belongs to another Lifecycle target")
    return {key: value[key] for key in ("source", "version", "ref")}


def plugin_lock_migration(component_id: str, component: dict[str, Any], codex_home: Path) -> dict[str, str] | None:
    if ponytail.selected(component):
        return (_plugin_receipt(component_id, component)
                if ponytail.owned(component, codex_home) else None)
    snapshot = _plugin_snapshot(component, codex_home)
    if snapshot is None:
        return None
    receipt = _plugin_receipt(component_id, component)
    if receipt is not None and receipt != snapshot:
        return None
    return snapshot


def _plugin_owned(component_id: str, component: dict[str, Any], codex_home: Path) -> bool:
    if ponytail.selected(component):
        return ponytail.owned(component, codex_home)
    receipt = _plugin_receipt(component_id, component)
    return receipt is not None and receipt == _plugin_snapshot(component, codex_home)


def plugin_absent(component_id: str, component: dict, codex_home: Path) -> bool:
    if ponytail.selected(component):
        return ponytail.status(component, codex_home)[0] == "missing"
    record = owned_files.read_json(_plugin_receipt_path(component_id))
    if not record or record.get("target") != owned_files.target_identity():
        return False
    codex = shutil.which("codex")
    if not codex:
        return False
    try:
        plugin = component["plugin"]
        entries = _marketplace_installed(codex, codex_home, plugin["marketplace"]["name"])
        return all(item["pluginId"] != plugin["id"] for item in entries)
    except BootstrapError:
        return False


def _write_plugin_receipt(component_id: str, component: dict[str, Any], snapshot: dict[str, str]) -> None:
    path = _plugin_receipt_path(component_id)
    before = owned_files.read(path, private=True)
    record = {"schema": 1, "component": component_id, "id": component["plugin"]["id"], "target": owned_files.target_identity(),
              **snapshot}
    owned_files.replace(path, owned_files.json_bytes(record), before)


def _remove_plugin_receipt(component_id: str) -> None:
    path = _plugin_receipt_path(component_id)
    before = owned_files.read(path, private=True)
    if before is not None:
        owned_files.replace(path, None, before)


def _plugin_status(component: dict[str, Any], codex_home: Path) -> tuple[str, str | None]:
    if ponytail.selected(component):
        return ponytail.status(component, codex_home)
    plugin = component.get("plugin")
    if not isinstance(plugin, dict):
        return "blocked", None
    snapshot = _plugin_snapshot(component, codex_home)
    if snapshot is None:
        try:
            owned_files.safe_path(codex_home)
        except owned_files.OwnershipError:
            return "blocked", None
        if not codex_home.exists():
            return "missing", None
        codex = shutil.which("codex")
        if not codex:
            return "missing", None
        entries = _marketplace_installed(codex, codex_home, plugin["marketplace"]["name"])
        installed = [item for item in entries if item["pluginId"] == plugin["id"]]
        return ("blocked", str(installed[0].get("version", ""))) if installed else ("missing", None)
    target = component.get("_candidate_target") or component.get("_lock_target")
    if not isinstance(target, dict):
        return "outdated", snapshot["version"]
    matches = all(snapshot.get(key) == target.get(key) for key in ("source", "version", "ref") if key in target)
    return ("match" if matches else "outdated"), snapshot["version"]


def _plugin_refs(codex: str, home: Path, plugin: dict, version: str) -> bool:
    result = subprocess.run([codex, "plugin", "marketplace", "list", "--json"], capture_output=True, text=True,
                            env={**os.environ, "CODEX_HOME": str(home)}, timeout=30, check=False)
    try:
        market = next(item for item in json.loads(result.stdout)["marketplaces"] if item["name"] == plugin["marketplace"]["name"])
        name, marketplace = plugin["id"].split("@")
        if any(not re.fullmatch(r"[A-Za-z0-9_.-]+", value) for value in (name, marketplace, version)):
            return False
        roots = [Path(market["root"]), home / "plugins/cache" / marketplace / name / version]
        for root in roots:
            head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=15, check=False)
            if head.returncode or not _plugin_tree_clean(root) or head.stdout.strip() != plugin["marketplace"]["ref"]:
                return False
        return result.returncode == 0
    except (ValueError, KeyError, TypeError, StopIteration):
        return False


def _plugin_tree_clean(root: Path) -> bool:
    result = subprocess.run(["git", "-C", str(root), "-c", "core.fsmonitor=false", "status", "--porcelain",
                             "--untracked-files=all"], capture_output=True, text=True, timeout=15, check=False)
    # Codex writes this marketplace ownership marker beside otherwise immutable source files.
    return result.returncode == 0 and all(line == "?? .codex-marketplace-install.json"
                                          for line in result.stdout.splitlines())


def _prepare_plugin_marketplace(codex: str, home: Path, marketplace: dict[str, Any]) -> None:
    """Refresh a same-source marketplace so its pinned ref can change safely."""
    env = {**os.environ, "CODEX_HOME": str(home)}
    result = subprocess.run([codex, "plugin", "marketplace", "list", "--json"],
                            capture_output=True, text=True, check=False, env=env)
    if result.returncode:
        raise BootstrapError("Codex marketplace listing failed")
    try:
        configured = next(
            item for item in json.loads(result.stdout).get("marketplaces", [])
            if item.get("name") == marketplace["name"]
        )
    except (TypeError, ValueError, StopIteration):
        configured = None
    if configured is not None:
        source = configured.get("marketplaceSource", {}).get("source")
        if source != marketplace["source"]:
            raise BootstrapError(f"Codex marketplace {marketplace['name']} has a different source")
        root = Path(configured.get("root", ""))
        if not root.is_absolute() or not _plugin_tree_clean(root):
            raise BootstrapError("refusing dirty or unknown Marketplace checkout")
        plugins = _marketplace_installed(codex, home, marketplace["name"])
        if any(item["pluginId"] != marketplace.get("managed_plugin") for item in plugins):
            raise BootstrapError("Marketplace 包含其他插件；禁止移除共享登记")
        result = subprocess.run([codex, "plugin", "marketplace", "remove", marketplace["name"], "--json"],
                                check=False, env=env, stdout=sys.stderr)
        if result.returncode:
            raise BootstrapError("Codex marketplace removal failed")


def probe_component(component: dict[str, Any], codex_home: Path | None = None, destination: str | None = None, home_directory: Path | None = None) -> tuple[str, str | None]:
    codex_home = codex_home or Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
    delivery = component.get("delivery")
    adapter = component.get("adapter")
    if delivery == "client":
        return local_clients.inspect(component["id"], component)
    if adapter in {"codex-agents", "tmux-config"}:
        state = _static_state(adapter, codex_home, component)
        return {"missing": "missing", "current": "match", "outdated": "migration-required"}.get(state, "blocked" if state == "blocked" else "drifted"), state
    if delivery == "collection":
        return skill_collections.inspect(component, codex_home)
    if isinstance(component.get("plugin"), dict):
        return _plugin_status(component, codex_home)
    if delivery == "state":
        return "unknown", None
    package = component.get("package", {})
    if package.get("identity_only"):
        if package_absent(component):
            return "missing", None
        try:
            observed = package_identity(component)["version"]
        except BootstrapError as error:
            return "blocked", str(error)
        expected = _target_version(component)
        return ("match" if expected is None or observed == expected else "outdated"), observed
    command = _command(component)
    if command is None:
        if isinstance(component.get("package"), dict) and component["package"].get("source") == "npm":
            root = _prefix(component) / "lib/node_modules" / component["package"]["name"]
            if root.exists() or root.is_symlink():
                return "blocked", "npm package exists but its executable is unavailable"
        return "missing", None
    if component.get("package", {}).get("name") == "pnpm" and component["package"].get("source") == "official":
        try:
            observed = package_identity(component)["version"]
        except BootstrapError as error:
            return "blocked", str(error)
        expected = _target_version(component)
        return ("match" if expected is None or observed == expected else "outdated"), observed
    observed = _version(component, command)
    if observed is None:
        return "blocked", command
    package = component.get("package") or {}
    if isinstance(package, dict) and package.get("source") in {"official", "aur"}:
        try:
            observed = package_identity(component)["version"]
        except BootstrapError:
            return "blocked", command
    if package.get("source") == "uv":
        try:
            observed = package_identity(component)["version"]
        except BootstrapError as error:
            return "blocked", str(error)
    expected = _target_version(component)
    state = "match" if expected is None or observed == expected else "outdated"
    return state, observed


def package_identity(component: dict[str, Any]) -> dict[str, str]:
    """Verify the package manager and the executable before claiming ownership."""
    queries = _plan_queries.get()
    key = ("identity", id(component))
    if queries is not None and key in queries:
        return queries[key][1]
    value = _query_package_identity(component)
    if queries is not None:
        queries[key] = (component, value)
    return value


def _query_package_identity(component: dict[str, Any]) -> dict[str, str]:
    package = component["package"]
    command = _command(component)
    if not command and not package.get("identity_only"):
        raise BootstrapError("package executable is missing")
    if package["source"] == "uv":
        directory = subprocess.run(["uv", "tool", "dir"], capture_output=True, text=True, timeout=15, check=False)
        tool_root = Path(directory.stdout.strip()) / package["name"]
        try:
            record = tomllib.loads((tool_root / "uv-receipt.toml").read_text())
            entries = record["tool"]["entrypoints"]
            if (directory.returncode or not tool_root.is_absolute()
                    or Path(command).resolve(strict=True) != (tool_root / "bin" / component["probe"]).resolve(strict=True)
                    or not any(entry["name"] == component["probe"] and entry["from"] == package["name"]
                               and entry["install-path"] == command for entry in entries)):
                raise ValueError("uv executable owner mismatch")
            version = _version(component, command)
            if version is None:
                raise ValueError("uv version unavailable")
            requirements = record["tool"].get("requirements", [])
            if package.get("extras"):
                primary = next(item for item in requirements if item.get("name") == package["name"])
                if set(primary.get("extras", [])) != set(package["extras"]):
                    raise ValueError("uv extras differ from catalog")
            for requirement in package.get("with", []):
                name, pinned = requirement.split("==")
                normalize = lambda value: re.sub(r"[-_.]+", "-", value).lower()
                if not any(normalize(item.get("name", "")) == normalize(name)
                           and item.get("specifier") == "==" + pinned for item in requirements):
                    raise ValueError("uv additional requirements differ from catalog")
            if package.get("imports"):
                pins = dict(item.split("==") for item in package.get("with", []))
                check = subprocess.run(
                    [str(tool_root / "bin/python"), "-I", "-c",
                     "import importlib,importlib.metadata as m,json,sys; "
                     "[importlib.import_module(k) for k in json.loads(sys.argv[1])]; "
                     "assert all(m.version(k)==v for k,v in json.loads(sys.argv[2]).items())",
                     json.dumps(package["imports"]), json.dumps(pins)],
                    capture_output=True, text=True, timeout=30, check=False,
                )
                if check.returncode:
                    raise ValueError("uv runtime imports or pinned versions differ")
        except (OSError, ValueError, KeyError, TypeError, StopIteration, subprocess.TimeoutExpired) as error:
            raise BootstrapError("cannot verify uv tool owner") from error
        return {"manager": "uv", "name": package["name"], "version": version, "command": str(Path(command).resolve())}
    if package["source"] == "npm":
        prefix = _prefix(component)
        root = prefix / "lib/node_modules" / package["name"]
        try:
            metadata = json.loads((root / "package.json").read_text())
            bins = metadata.get("bin", {})
            relative = bins if isinstance(bins, str) else bins.get(component["probe"])
            if (metadata["name"] != package["name"] or not relative
                    or Path(command).resolve(strict=True) != (root / relative).resolve(strict=True)):
                raise ValueError("wrong executable owner")
            result = subprocess.run(["npm", "list", "--global", "--prefix", str(prefix), "--depth=0", "--json", package["name"]],
                                    capture_output=True, text=True, timeout=30, check=False)
            actual = json.loads(result.stdout)["dependencies"][package["name"]]["version"]
            if result.returncode or actual != metadata["version"]:
                raise ValueError("npm package identity differs")
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise BootstrapError(f"cannot verify npm package owner: {package['name']}") from error
        if package["name"] == "@pennixrv/codegraph":
            _codegraph_platform(root, actual)
        return {"manager": "npm", "name": metadata["name"], "version": actual, "command": str(Path(command).resolve())}
    pacman = "/usr/bin/pacman" if package["name"] == "pnpm" and package["source"] == "official" else "pacman"
    result = subprocess.run([pacman, "-Q", package["name"]], capture_output=True, text=True, timeout=30, check=False)
    parts = result.stdout.strip().split()
    if result.returncode or len(parts) != 2 or parts[0] != package["name"]:
        raise BootstrapError(f"cannot verify pacman package identity: {package['name']}")
    if command:
        owner = subprocess.run([pacman, "-Qoq", str(Path(command).resolve())], capture_output=True, text=True, timeout=30, check=False)
        if owner.returncode or owner.stdout.strip() != package["name"]:
            raise BootstrapError(f"cannot verify pacman executable owner: {package['name']}")
    elif not package.get("identity_only"):
        raise BootstrapError(f"cannot verify pacman executable owner: {package['name']}")
    origin = subprocess.run([pacman, "-Qn" if package["source"] == "official" else "-Qm", package["name"]],
                            capture_output=True, text=True, timeout=30, check=False)
    if origin.returncode:
        raise BootstrapError(f"pacman package origin differs from catalog: {package['name']}")
    return {"manager": "pacman", "name": parts[0], "version": parts[1], "command": str(Path(command).resolve()) if command else ""}


@lru_cache(maxsize=32)
def _candidate(source: str, name: str) -> str:
    installer = host.detect_host()["installers"].get(source)
    if not installer:
        if source != "aur":
            raise BootstrapError(f"no package candidate owner for {name}")
        try:
            with urllib.request.urlopen(f"https://aur.archlinux.org/rpc/v5/info/{name}", timeout=30) as response:
                value = json.load(response)
            result = value["results"]
            if len(result) != 1 or result[0]["Name"] != name or not isinstance(result[0]["Version"], str):
                raise ValueError()
            return result[0]["Version"]
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise BootstrapError(f"cannot query AUR candidate: {name}") from error
    result = subprocess.run(host.package_info_command(installer, name), capture_output=True, text=True,
                            env={**os.environ, "LC_ALL": "C"}, timeout=60, check=False)
    version = re.search(r"^Version\s*:\s*(\S+)", result.stdout, re.MULTILINE)
    if result.returncode or not version:
        raise BootstrapError(f"cannot query package candidate: {name}")
    return version[1]


def package_candidate(component: dict[str, Any]) -> str:
    package = component["package"]
    return _candidate(package["source"], package["name"])


def _package_receipt_path(component_id: str) -> Path:
    if not PACKAGE_NAME.fullmatch(component_id):
        raise BootstrapError("package identity is invalid")
    return owned_files.state_root() / "packages" / f"{component_id}.json"


def _package_receipt(component_id: str, component: dict[str, Any]) -> dict[str, Any] | None:
    raw = owned_files.read_json(_package_receipt_path(component_id))
    if raw is None:
        return None
    package = component.get("package")
    if (not isinstance(raw, dict) or set(raw) - {"target"} != {"schema", "component", "source", "name", "version"}
            or raw.get("schema") != 1 or raw.get("component") != component_id
            or not isinstance(package, dict) or raw.get("source") != package.get("source")
            or raw.get("name") != package.get("name") or not isinstance(raw.get("version"), str)):
        raise BootstrapError(f"package ownership receipt is invalid: {component_id}")
    if "target" in raw and raw["target"] != owned_files.target_identity():
        raise BootstrapError("package receipt belongs to another Lifecycle target")
    return raw


def package_owned(
    component_id: str,
    component: dict[str, Any],
    observed: str | None = None,
    codex_home: Path | None = None,
) -> bool:
    if component.get("delivery") == "client":
        return local_clients.receipt(component_id, component) is not None and local_clients.inspect(component_id, component)[0] in {"match", "outdated"}
    receipt = _package_receipt(component_id, component)
    if receipt is None:
        return False
    if _command(component) is None and not component.get("package", {}).get("identity_only"):
        return False
    try:
        identity = package_identity(component)
    except BootstrapError:
        if component.get("package", {}).get("name") == "@pennixrv/codegraph":
            return False
        raise
    if observed is None:
        observed = probe_component(component, codex_home)[1]
    if observed is not None and receipt["version"] == observed:
        target = component.get("_lock_target") or {}
        if target.get("npm_closure") and target["version"] == identity["version"]:
            try:
                candidate = npm_closure.persisted(component, target)
                root = _prefix(component) / "lib/node_modules" / component["package"]["name"]
                npm_closure.verify_link(root, candidate)
            except (npm_closure.ClosureError, owned_files.OwnershipError, OSError, ValueError):
                return False
        return True
    package = component["package"]
    if package["source"] == "official" and package["name"] == "pnpm":
        return receipt["version"] == identity["version"]
    return (package.get("source") in {"official", "aur"}
            and _version(component, identity["command"]) == receipt["version"])


def package_lock_migration(component_id: str, component: dict[str, Any]) -> dict[str, str] | None:
    """Map only receipts whose owner source also identifies the catalog delivery."""
    package = component.get("package")
    receipt = _package_receipt(component_id, component)
    if not isinstance(package, dict) or receipt is None:
        return None
    source = package.get("source")
    lock_source = component.get("lock_source")
    manager = {"npm": "npm", "uv": "uv", "official": "pacman", "aur": "pacman"}.get(source)
    npm_lock_source_valid = (isinstance(lock_source, str)
                             and lock_source.startswith(f"npm:{package['name']}:"))
    if (manager is None or receipt["source"] != source or receipt["name"] != package.get("name")
            or not isinstance(lock_source, str)
            or source == "npm" and not npm_lock_source_valid
            or source == "uv" and lock_source != f"pypi:{package['name']}"
            or source == "official" and not lock_source.startswith("arch:")
            or source == "aur" and lock_source != f"aur:{package['name']}"):
        return None
    try:
        identity = package_identity(component)
    except BootstrapError:
        return None
    command_version = (identity["version"] if source == "official" and package["name"] == "pnpm" else
                       _version(component, identity["command"]))
    if (identity["manager"] != manager or identity["name"] != package["name"]
            or receipt["version"] not in {identity["version"], command_version}):
        return None
    return {"source": lock_source, "version": identity["version"]}


def _write_package_receipt(component_id: str, component: dict[str, Any], observed: str) -> None:
    package_identity(component)
    package = component["package"]
    path = _package_receipt_path(component_id)
    before = owned_files.read(path, private=True)
    content = owned_files.json_bytes({
        "schema": 1,
        "component": component_id,
        "source": package["source"],
        "name": package["name"],
        "version": observed,
        "target": owned_files.target_identity(),
    })
    owned_files.replace(path, content, before)


def package_preflight(component: dict[str, Any], *, native_arch: bool = False) -> None:
    """Check the package writer's prerequisites before creating its journal."""
    current = host.detect_host()
    if not current["supported"]:
        raise BootstrapError(str(current["reason"]))
    source = component["package"]["source"]
    if native_arch and source in {"official", "aur"}:
        return  # The fixed executor admits its own signed artifacts, not an AUR helper.
    if source == "aur":
        host.aur_helper_preflight()
    elif not current["installers"].get(source):
        raise BootstrapError(f"{source} installer is unavailable; prepare it before apply")


def verify_package_adoption(component: dict[str, Any], candidate: dict) -> dict[str, str]:
    identity = package_identity(component)
    package = component["package"]
    if (package["source"] not in {"npm", "official"} or identity["version"] != candidate.get("version")
            or candidate.get("source") != component["lock_source"]):
        raise BootstrapError("现有包缺少同版本、同来源的接管证明；AUR recipe 不证明已装二进制来源")
    if package["source"] == "npm":
        verify_npm_candidate(component, candidate)
    return identity


def _codegraph_platform(root: Path, version: str) -> Path:
    name = "@pennixrv/codegraph-linux-x64"
    # Match Node resolution: package-local dependencies precede global siblings.
    options = [root / "node_modules" / name, root.parent.parent / name]
    bundle = next((path for path in options if path.exists() or path.is_symlink()), None)
    try:
        if bundle is None or bundle.is_symlink() or bundle.resolve() != bundle.absolute():
            raise ValueError("missing or redirected platform package")
        meta = json.loads((bundle / "package.json").read_text())
        if meta.get("name") != name or meta.get("version") != version or meta.get("os") != ["linux"] or meta.get("cpu") != ["x64"]:
            raise ValueError("wrong platform identity")
        for file in [bundle / "bin/codegraph", bundle / "node", bundle / "lib/dist/bin/codegraph.js"]:
            if not file.is_file() or file.is_symlink() or file.resolve() != file.absolute() or not os.access(file, os.X_OK) and file.name != "codegraph.js":
                raise ValueError("missing or unsafe platform runtime")
    except (OSError, ValueError, TypeError) as error:
        raise BootstrapError("CodeGraph managed platform package is missing, redirected or has the wrong identity; repair through Lifecycle") from error
    return bundle


def codegraph_main_owned(component_id: str, component: dict) -> bool:
    if component.get("package", {}).get("name") != "@pennixrv/codegraph":
        return False
    record = _package_receipt(component_id, component)
    root = _prefix(component) / "lib/node_modules/@pennixrv/codegraph"
    try:
        metadata = json.loads((root / "package.json").read_text())
        command = _command(component)
        return bool(record and metadata.get("name") == record["name"]
                    and metadata.get("version") == record["version"] == component.get("_lock_target", {}).get("version")
                    and metadata.get("bin", {}).get("codegraph") == "npm-shim.js"
                    and command and Path(command).resolve(strict=True) == root / "npm-shim.js"
                    and root.resolve() == root.absolute() and not (root / "npm-shim.js").is_symlink())
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def verify_npm_archive(root: Path, archive: Path) -> None:
    """Compare executable package contents with the already verified registry artifact."""
    seen = set()
    with tarfile.open(archive, "r:gz") as bundle:
        for member in bundle:
            if member.isdir():
                continue
            parts = Path(member.name).parts
            if (not member.isfile() or len(parts) < 2 or parts[0] != "package"
                    or ".." in parts or member.name in seen):
                raise BootstrapError("npm recovery archive has an unsafe or duplicate entry")
            seen.add(member.name)
            installed = root.joinpath(*parts[1:])
            if (not installed.is_file() or installed.is_symlink()
                    or installed.resolve() != installed.absolute()):
                raise BootstrapError("npm recovery installed file is missing or redirected")
            source = bundle.extractfile(member)
            with installed.open("rb") as actual:
                if source is None or hashlib.file_digest(source, "sha256").digest() != hashlib.file_digest(actual, "sha256").digest():
                    raise BootstrapError("npm recovery installed files differ from the fixed archive")
    if "package/package.json" not in seen:
        raise BootstrapError("npm recovery archive has no package identity")


def verify_npm_candidate(component: dict, candidate: dict) -> None:
    root = _prefix(component) / "lib/node_modules" / component["package"]["name"]
    if "npm_closure" in candidate:
        try:
            root = npm_closure.verify_link(root, candidate)
        except (npm_closure.ClosureError, owned_files.OwnershipError) as error:
            raise BootstrapError(str(error)) from error
    verify_npm_archive(root, Path(candidate["path"]))
    if component["package"]["name"] == "@pennixrv/codegraph":
        if not candidate.get("platform_path"):
            raise BootstrapError("CodeGraph recovery requires the fixed platform archive")
        verify_npm_archive(_codegraph_platform(root, candidate["version"]), Path(candidate["platform_path"]))


def recover_npm_receipt(component_id: str, component: dict[str, Any], old: dict, archive: Path, *,
                        platform_archive: Path | None = None, candidate: dict | None = None,
                        new_install: bool = False) -> None:
    """Recover a recorded npm upgrade only after verifying the fixed archive on disk."""
    receipt = _package_receipt(component_id, component)
    if (component.get("package", {}).get("source") != "npm"
            or not (new_install and not old and receipt is None and candidate and candidate.get("npm_closure"))
            and (receipt is None or old.get("source") != component.get("lock_source")
                 or receipt["version"] != old.get("version"))):
        raise BootstrapError("npm recovery requires the trusted previous lock and receipt")
    identity = package_identity(component)
    expected = _target_version(component)
    if identity["version"] != expected or probe_component(component)[0] != "match":
        raise BootstrapError("npm recovery installed identity differs from the recorded target")
    verify_npm_candidate(component, candidate or {"path": archive, "platform_path": platform_archive, "version": expected})
    _write_package_receipt(component_id, component, expected)


def paseo_npm_reconcile(component_id: str, component: dict[str, Any]) -> bool:
    package = component.get("package", {})
    return (component_id == "paseo-cli" and component.get("delivery") == "package"
            and package.get("source") == "npm" and package.get("name") == "@getpaseo/cli")


def paseo_reconcile_identity(component: dict[str, Any], candidate: dict) -> dict:
    if "npm_closure" not in candidate:
        owned_files.safe_path(_prefix(component) / "lib/node_modules" / component["package"]["name"])
    identity = verify_package_adoption(component, candidate)
    owned_files.safe_path(Path(identity["command"]))
    observed = _version(component, identity["command"])
    if observed != identity["version"]:
        raise BootstrapError("Paseo npm package and executable versions differ")
    return {**identity, "probe_version": observed}


def arch_reconcile_identity(component: dict[str, Any]) -> dict[str, str]:
    package = component["package"]
    identity = package_identity(component)
    if identity["manager"] != "pacman" or identity["name"] != package["name"]:
        raise BootstrapError("package reconcile executable owner differs")
    observed = (identity["version"] if package["source"] == "official" and package["name"] == "pnpm"
                else _version(component, identity["command"]))
    if not observed:
        raise BootstrapError("package reconcile version probe failed")
    return {**identity, "probe_version": observed}


def reconcile_candidate(component_id: str, component: dict[str, Any], codex_home: Path, old: dict,
                        *, npm_candidate: dict | None = None) -> tuple[dict, dict, dict]:
    """Observe an exact installed identity without accepting drift or installing anything."""
    if old.get("source") != component.get("lock_source"):
        raise BootstrapError("reconcile requires an existing same-source lock")
    if component.get("delivery") == "plugin":
        receipt = _plugin_receipt(component_id, component)
        snapshot = _plugin_snapshot(component, codex_home, installed_only=True)
        if receipt != old or snapshot is None:
            raise BootstrapError("plugin reconcile requires a trusted old receipt and a clean same-source installed plugin")
        return snapshot, snapshot, receipt
    package = component.get("package", {})
    if paseo_npm_reconcile(component_id, component):
        receipt = _package_receipt(component_id, component)
        if (receipt is None or receipt.get("target") != owned_files.target_identity()
                or not old.get("sha256") or receipt["version"] != old.get("version")
                or npm_candidate is None or npm_candidate["version"] == receipt["version"]):
            raise BootstrapError("Paseo reconcile requires a same-target previous receipt and exact old lock, with a different verified installed release")
        identity = paseo_reconcile_identity(component, npm_candidate)
        target = {key: npm_candidate[key] for key in ("source", "version", "sha256", "npm_closure") if key in npm_candidate}
        return target, identity, receipt
    if component.get("delivery") != "package" or package.get("source") not in {"official", "aur"}:
        raise BootstrapError("reconcile supports only Arch/AUR packages, the Paseo CLI npm package and Codex plugins")
    receipt = _package_receipt(component_id, component)
    if receipt is None:
        raise BootstrapError("reconcile requires an existing managed package receipt")
    old_version = old.get("version", "")
    if (package["source"] == "aur" and old["source"] != f"aur:{package['name']}"
            or package["source"] == "official" and old["source"].split("/")[-1] != package["name"]):
        raise BootstrapError("package reconcile source contract differs")
    identity = arch_reconcile_identity(component)
    observed = identity["probe_version"]
    old_base = old_version.split(':', 1)[-1].rsplit('-', 1)[0]
    if receipt['version'] not in {old_version, old_base}:
        legacy_pandoc = (component_id == 'pandoc' and package['source'] == 'official' and package['name'] == 'pandoc-cli'
                and observed == old_base == identity['version'].split(':', 1)[-1].rsplit('-', 1)[0]
                and receipt['version'] == _version(component, identity['command'], legacy=True))
        libreoffice_build = (component_id == "libreoffice" and package["source"] == "official"
                and package["name"] == "libreoffice-fresh" and receipt["version"] == observed
                and old_base == identity["version"].split(":", 1)[-1].rsplit("-", 1)[0]
                and re.fullmatch(re.escape(old_base) + r"\.\d+", observed) is not None)
        if libreoffice_build:
            checked = subprocess.run(["/usr/bin/pacman", "-Qkk", "--", package["name"]],
                                     capture_output=True, text=True, timeout=30)
            if checked.returncode or checked.stderr:
                raise BootstrapError("LibreOffice native package files differ; cannot reconcile the build-number receipt")
        if not (legacy_pandoc or libreoffice_build):
            raise BootstrapError('package reconcile old receipt and lock disagree')
    target = {"source": old["source"], "version": identity["version"]}
    return target, identity, receipt


def align_plugin(component: dict[str, Any], codex_home: Path, target: dict) -> None:
    """Align only the previously confirmed installed plugin using Codex's native API."""
    if _plugin_snapshot(component, codex_home) == target:
        return
    if _plugin_snapshot(component, codex_home, installed_only=True) != target:
        raise BootstrapError("plugin reconcile candidate changed")
    codex = shutil.which("codex")
    plugin = component["plugin"]
    marketplace = {**plugin["marketplace"], "ref": target["ref"]}
    _prepare_plugin_marketplace(codex, codex_home, {**marketplace, "managed_plugin": plugin["id"]})
    for command in ([codex, "plugin", "marketplace", "add", marketplace["source"], "--ref", target["ref"], "--json"],
                    [codex, "plugin", "add", plugin["id"], "--json"]):
        result = subprocess.run(command, check=False, capture_output=True, text=True,
                                env={**os.environ, "CODEX_HOME": str(codex_home)}, timeout=120)
        if result.returncode:
            raise BootstrapError("native Codex plugin reconcile failed; journal retained")
    if _plugin_snapshot(component, codex_home) != target:
        raise BootstrapError("plugin reconcile exact postcondition failed")


def _remove_package_receipt(component_id: str) -> None:
    path = _package_receipt_path(component_id)
    before = owned_files.read(path, private=True)
    if before is not None:
        owned_files.replace(path, None, before)


def _ensure_npm_prefix(metadata: dict[str, Any]) -> None:
    if metadata.get("source") != "npm":
        return
    npm = shutil.which("npm")
    if not npm:
        raise BootstrapError("npm is unavailable")
    prefix = str(_prefix({"package": metadata}) or "")
    result = subprocess.run([npm, "config", "get", "prefix", "--location=user"], capture_output=True, text=True, check=False)
    if result.returncode:
        raise BootstrapError("cannot read npm user prefix")
    if result.stdout.strip() != prefix:
        result = subprocess.run([npm, "config", "set", "prefix", prefix, "--location=user"], check=False, stdout=sys.stderr)
        if result.returncode:
            raise BootstrapError("cannot set npm user prefix")
        result = subprocess.run([npm, "config", "get", "prefix", "--location=user"], capture_output=True, text=True, check=False)
        if result.returncode or result.stdout.strip() != prefix:
            raise BootstrapError("npm user prefix verification failed")


def _plugin_operation(component_id: str, component: dict[str, Any], codex_home: Path, operation: str) -> str:
    plugin = component["plugin"]
    codex = shutil.which("codex")
    if not codex:
        raise BootstrapError("Codex CLI is unavailable")
    env = {**os.environ, "CODEX_HOME": str(codex_home)}
    state, _ = _plugin_status(component, codex_home)
    if operation == "uninstall":
        if state == "missing":
            if _plugin_receipt(component_id, component) is not None:
                if not plugin_absent(component_id, component, codex_home):
                    raise BootstrapError("孤立 plugin receipt 无法证明目标已缺失")
                _remove_plugin_receipt(component_id)
            return "no-op"
        if not _plugin_owned(component_id, component, codex_home):
            raise BootstrapError("refusing external or drifted Codex plugin uninstall")
        result = subprocess.run([codex, "plugin", "remove", plugin["id"], "--json"], check=False, env=env, stdout=sys.stderr)
        if result.returncode:
            raise BootstrapError("Codex plugin removal failed")
        if _plugin_status(component, codex_home)[0] != "missing":
            raise BootstrapError("Codex plugin removal postcondition failed")
        _remove_plugin_receipt(component_id)
        return "changed"
    if state == "match" and operation != "upgrade":
        if _plugin_owned(component_id, component, codex_home):
            return "no-op"
        raise BootstrapError("Codex plugin must pass the dedicated adoption gate")
    if state != "missing" and not _plugin_owned(component_id, component, codex_home):
        raise BootstrapError("refusing external or drifted Codex plugin update")
    target = component.get("_candidate_target") or component.get("_lock_target")
    marketplace = ({**plugin["marketplace"], "ref": target.get("ref")}
                   if isinstance(target, dict) else plugin["marketplace"])
    if not isinstance(marketplace.get("ref"), str):
        raise BootstrapError("Codex plugin requires a locked marketplace commit")
    if state == "missing":
        owned_files.ensure_parent(codex_home / "config.toml")
    _prepare_plugin_marketplace(codex, codex_home, {**marketplace, "managed_plugin": plugin["id"]})
    result = subprocess.run([codex, "plugin", "marketplace", "add", marketplace["source"], "--ref", marketplace["ref"], "--json"], check=False, env=env, stdout=sys.stderr)
    if result.returncode:
        raise BootstrapError("Codex marketplace registration failed")
    result = subprocess.run([codex, "plugin", "add", plugin["id"], "--json"], check=False, env=env, stdout=sys.stderr)
    if result.returncode:
        raise BootstrapError("Codex plugin installation failed")
    if _plugin_status(component, codex_home)[0] != "match":
        raise BootstrapError("Codex plugin version/source postcondition failed")
    snapshot = _plugin_snapshot(component, codex_home)
    if snapshot is None or snapshot["version"] != (target or {}).get("version") or snapshot["ref"] != (target or {}).get("ref"):
        raise BootstrapError("Codex plugin exact target verification failed")
    _write_plugin_receipt(component_id, component, snapshot)
    return "changed"


def build_aur_package(key: str, name: str, expected: str, source_tree: Path, *,
                      syncdeps: bool = False, environment=None) -> Path:
    command = ["makepkg", "--cleanbuild", "--force", "--noconfirm"]
    if syncdeps:
        command.append("--syncdeps")
    build = subprocess.run(command, cwd=source_tree,
        env={**(os.environ if environment is None else environment), "BUILDDIR": str(source_tree), "PKGDEST": str(source_tree),
             "SRCDEST": str(source_tree / "sources")},
        capture_output=True, text=True, timeout=1800, check=False)
    if build.returncode:
        raise BootstrapError(f"fixed AUR candidate build failed: {key} (makepkg exit {build.returncode})")
    artifacts = []
    for artifact in sorted(source_tree.glob(f"{name}-*.pkg.tar.*")):
        if artifact.is_symlink() or not artifact.is_file() or artifact.name.endswith('.sig'):
            continue
        identity = subprocess.run(["pacman", "-Qp", str(artifact)], capture_output=True, text=True, timeout=30, check=False)
        if identity.returncode == 0 and identity.stdout.split() == [name, expected]:
            artifacts.append(artifact)
    if len(artifacts) != 1:
        raise BootstrapError(f"fixed AUR candidate did not produce one matching package identity: {key}")
    return artifacts[0]


def component_operation(args: Any, catalog: dict[str, Any], key: str, component: dict[str, Any], operation: str) -> str:
    codex_home = args.codex_home
    candidate = getattr(args, "candidate", None)
    if component.get("delivery") == "client":
        return local_clients.operate(key, component, operation,
            adopt=bool(getattr(args, "kconf", None) and args.kconf.syms["PENNIX_ADOPT_EXISTING_PACKAGES"].tri_value),
            expected_sha256=getattr(args, "expected_sha256", None), candidate=candidate)
    if isinstance(component.get("plugin"), dict):
        if ponytail.selected(component):
            return ponytail.operate(component, codex_home, operation, candidate)
        return _plugin_operation(key, component, codex_home, operation)
    if component.get("delivery") == "collection":
        return _operate_collection(component, codex_home, operation, candidate=candidate)
    metadata = component.get("package")
    if not isinstance(metadata, dict):
        raise BootstrapError(f"{key} has no package owner")
    current_host = host.detect_host()
    if not current_host["supported"]:
        raise BootstrapError(str(current_host["reason"]))
    previous_main = candidate.get("previous_main") if candidate else None
    repair_bundle = bool(candidate and codegraph_main_owned(key, component)
                         and (getattr(args, "repair", False) or previous_main))
    if repair_bundle:
        if previous_main and any(previous_main.get(field) != component["_lock_target"].get(target)
                                 for field, target in [("version", "version"), ("source", "source"), ("previous_lock_sha256", "sha256")]):
            raise BootstrapError("CodeGraph previous main proof differs from the installed lock")
        verify_npm_archive(_prefix(component) / "lib/node_modules/@pennixrv/codegraph", Path((previous_main or candidate)["path"]))
    state, observed = probe_component(component, codex_home)
    owned = repair_bundle or package_owned(key, component, observed, codex_home)
    if operation == "uninstall":
        if state == "missing":
            receipt = _package_receipt(key, component)
            if receipt is not None:
                if not package_absent(component):
                    raise BootstrapError("包命令缺失但无法证明包不存在；保留 receipt")
                _remove_package_receipt(key)
            return "no-op"
        if state not in {"match", "outdated"} or not owned:
            raise BootstrapError(f"refusing external or drifted package uninstall: {key}")
        installer = current_host["installers"].get(metadata.get("source"))
        if not isinstance(installer, str):
            raise BootstrapError(f"no installer for {key}")
        result = subprocess.run(host.package_remove_command(installer, metadata["name"], metadata.get("prefix")), check=False, stdout=sys.stderr)
        if result.returncode:
            raise BootstrapError(f"package uninstall failed: {key}")
        _remove_package_receipt(key)
        return "changed"
    if metadata.get("resolve_dependencies"):
        kconf = getattr(args, "kconf", None)
        if not (kconf and kconf.syms.get("PENNIX_SYSTEM_UPGRADE")
                and kconf.syms["PENNIX_SYSTEM_UPGRADE"].tri_value):
            raise BootstrapError("official dependency resolution requires the confirmed full system upgrade")
    if state != "missing":
        if not repair_bundle:
            package_identity(component)
        if not owned:
            kconf = getattr(args, "kconf", None)
            adopted = bool(kconf and kconf.syms.get("PENNIX_ADOPT_EXISTING_PACKAGES")
                          and kconf.syms["PENNIX_ADOPT_EXISTING_PACKAGES"].tri_value)
            if not adopted:
                raise BootstrapError(f"package is external; enable explicit adoption first: {key}")
            if not getattr(args, "explicit_update", False):
                if candidate is None:
                    raise BootstrapError("接管需要先审阅同来源的精确候选")
                verify_package_adoption(component, candidate)
            _write_package_receipt(key, component, observed or "")
            owned = True
            adopted_now = True
        else:
            adopted_now = False
        kconf = getattr(args, "kconf", None)
        if state == "match" and not getattr(args, "explicit_update", False):
            return "adopted" if adopted_now else "no-op"
        if not getattr(args, "explicit_update", False):
            raise BootstrapError(f"package updates require pennix update: {key}")
    _ensure_npm_prefix(metadata)
    installer = current_host["installers"].get(metadata.get("source"))
    if not isinstance(installer, str):
        raise BootstrapError(f"no installer for {key}")
    package_name = metadata["name"]
    expected = _target_version(component)
    install_name = f"{package_name}@{expected}" if metadata.get("source") == "npm" and expected else package_name
    if metadata.get("source") == "uv" and expected:
        install_name = f"{package_name}=={expected}"
    candidate = getattr(args, "candidate", None)
    package_file = None
    if candidate:
        install_name = candidate["path"]
        if metadata.get("source") == "official":
            installer = "pacman"
            package_file = Path(candidate["path"])
        elif metadata.get("source") == "aur":
            installer = "pacman"
            package_file = build_aur_package(key, metadata["name"], expected, Path(candidate["path"]),
                                             syncdeps=getattr(args, 'arch_dependencies_allowed', False))
    install_command = (["sudo", "pacman", "-U", "--needed", "--noconfirm", str(package_file)]
                       if package_file is not None else
                       host.package_install_command(installer, install_name, metadata.get("registry"),
                                                    metadata.get("prefix"), metadata.get("allow_scripts"),
                                                    metadata.get("extras"), metadata.get("with")))
    if metadata.get("name") == "@pennixrv/codegraph":
        if not candidate or not candidate.get("platform_path"):
            raise BootstrapError("CodeGraph requires the verified main and platform candidate")
        install_command = [arg for arg in install_command if arg != "--include=optional"]
        install_command += ["--omit=optional"]
    if candidate and "npm_closure" in candidate:
        try:
            npm_closure.install(_prefix(component), candidate)
            verify_npm_candidate(component, candidate)
        except (npm_closure.ClosureError, owned_files.OwnershipError) as error:
            raise BootstrapError(str(error)) from error
    else:
        before_aur_install = getattr(args, "before_aur_install", None)
        if before_aur_install is not None:
            before_aur_install()
        result = subprocess.run(install_command, check=False, stdout=sys.stderr)
        if result.returncode:
            raise BootstrapError(f"package install failed: {key}")
    if metadata.get("name") == "@pennixrv/codegraph":
        root = _prefix(component) / "lib/node_modules" / metadata["name"]
        # Keep the verified bundle under its owning main package, so npm uninstall
        # also removes it and never claims an unrelated global platform package.
        result = subprocess.run(["npm", "install", "--prefix", str(root), "--ignore-scripts",
            "--no-save", "--package-lock=false", "--include=optional", candidate["platform_path"]], check=False, stdout=sys.stderr)
        if result.returncode:
            raise BootstrapError("fixed CodeGraph platform installation failed; preserve the transaction")
        bundle = _codegraph_platform(root, expected)
        verify_npm_archive(root, Path(candidate["path"]))
        verify_npm_archive(bundle, Path(candidate["platform_path"]))
    new_state, _ = probe_component(component, codex_home)
    if new_state != "match":
        raise BootstrapError(f"package postcondition failed: {key}")
    _, new_observed = probe_component(component, codex_home)
    if new_observed is None:
        raise BootstrapError(f"package version cannot be recorded: {key}")
    _write_package_receipt(key, component, new_observed)
    return "changed"


def package_absent(component: dict) -> bool:
    package = component["package"]
    if package["source"] == "npm":
        root = _prefix(component) / "lib/node_modules" / package["name"]
        return not root.exists() and not root.is_symlink() and _command(component) is None
    if package["source"] in {"official", "aur"}:
        result = subprocess.run(["pacman", "-Qq"], capture_output=True, text=True, timeout=30, check=False)
        return result.returncode == 0 and package["name"] not in result.stdout.splitlines()
    if package["source"] == "uv":
        result = subprocess.run(["uv", "tool", "dir"], capture_output=True, text=True, timeout=15, check=False)
        root = Path(result.stdout.strip())
        return result.returncode == 0 and root.is_absolute() and not (root / package["name"]).exists()
    return False


def recover_static(component_id: str, codex_home: Path, step: dict, resolution: str) -> dict:
    """Verify the original static write intent; never repeat its filesystem mutation."""
    target = step.get("target", {})
    verified_before = (step.get("status") == "pending" and resolution in {"restored", "not-started"}
                       and (step.get("observed") or {}).get("effect") ==
                       ("restored" if resolution == "restored" else "none"))
    if (component_id not in {"codex-agents", "tmux-config"} or target.get("static_protocol") != 1
            or step.get("status") not in {"started", "unknown"} and not verified_before
            or step.get("action") not in {"install", "upgrade", "uninstall"}):
        raise BootstrapError("静态恢复缺少同一步骤及原写入协议")
    files = target.get("static_files")
    if files is None and resolution == "not-started":
        return {"effect": "none", "desired_applied": False}
    pathname = _static_target(component_id, codex_home)
    allowed = {str(pathname)}
    if component_id == "codex-agents":
        allowed.add(str(_agents_receipt(pathname)))
    if (not isinstance(files, list) or not files or len(files) > len(allowed)
            or any(not isinstance(item, dict) or set(item) != {"path", "before", "after"}
                   or item["path"] not in allowed
                   or any(item[key] is not None and (not isinstance(item[key], str)
                          or not re.fullmatch(r"[0-9a-f]{64}", item[key])) for key in ("before", "after"))
                   for item in files)
            or len({item["path"] for item in files}) != len(files)):
        raise BootstrapError("静态恢复意图路径或摘要无效；保留事务")
    expected = "after" if resolution == "completed" else "before"
    if resolution not in {"completed", "restored", "not-started"}:
        raise BootstrapError("静态恢复结果无效")
    for item in files:
        raw = owned_files.read(Path(item["path"]))
        digest = hashlib.sha256(raw).hexdigest() if raw is not None else None
        if digest != item[expected]:
            raise BootstrapError("静态目标不是原写入的完整前值或后值；保留 unknown")
    return {"effect": "completed" if resolution == "completed" else
            "none" if resolution == "not-started" else "restored",
            "desired_applied": resolution == "completed", "recovered": True}


def static_operation(args: Any, key: str, component: dict[str, Any], operation: str, catalog: dict[str, Any] | None = None) -> str:
    if key == "codex-config":
        raise BootstrapError("codex-config is owned by the TOML writer")
    if component.get("delivery") == "collection":
        return _operate_collection(component, args.codex_home, operation, candidate=getattr(args, "candidate", None))
    return _operate_static(key, args.codex_home, component, operation, getattr(args, "expected_sha256", None),
                           getattr(args, "before_static_write", None))
