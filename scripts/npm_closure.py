"""Freeze npm's project lock and expose only the verified tree through npm."""

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

import owned_files


COMPONENTS = {"trellis-cli", "trellis-paseo-adapter", "paseo-cli"}
SHA256 = re.compile(r"[a-f0-9]{64}")
INTEGRITY = re.compile(r"sha512-[A-Za-z0-9+/]{86}==")
NODE_PATH = re.compile(r"(?:node_modules/(?:@[\w.-]+/)?[\w.-]+)(?:/node_modules/(?:@[\w.-]+/)?[\w.-]+)*")


class ClosureError(ValueError):
    pass


def _project(component, version):
    package = component["package"]
    return {"name": "pennix-npm-closure", "version": "0.0.0", "private": True,
            "dependencies": {package["name"]: version},
            "allowScripts": dict.fromkeys(package.get("allow_scripts", []), True)}


def _registry(component):
    return component["package"].get("registry", "https://registry.npmjs.org/")


def _digest(lock, project, registry):
    return hashlib.sha256(owned_files.json_bytes({
        "lock": lock, "project": project, "registry": registry, "platform": _platform(),
    })).hexdigest()


def _npm(args, registry, *, cwd=None, env=None):
    # Ambient npm overrides can change the tree or allow additional scripts.
    env = {key: value for key, value in (os.environ if env is None else env).items()
           if not key.lower().startswith("npm_config_")}
    try:
        with tempfile.TemporaryDirectory(prefix="pennix-npm-config-") as directory:
            subprocess.run(["npm", *args, "--registry", registry,
                            "--userconfig=/dev/null", f"--globalconfig={directory}/npmrc",
                            "--no-audit", "--no-fund", "--include=optional",
                            "--install-strategy=hoisted", "--ignore-extension"],
                           check=True, timeout=600, stdout=sys.stderr, cwd=cwd or directory, env=env)
    except (OSError, subprocess.SubprocessError) as error:
        raise ClosureError("npm 固定依赖操作未完成；保留原事务") from error


def _path(digest):
    if not isinstance(digest, str) or not SHA256.fullmatch(digest):
        raise ClosureError("npm 依赖锁标识无效")
    return owned_files.state_root() / "npm-closures" / digest


def _entries(document, project, registry, integrity=None):
    if not isinstance(document, dict) or document.get("lockfileVersion") != 3:
        raise ClosureError("npm 依赖锁须使用原生 v3 格式")
    packages = document.get("packages")
    if not isinstance(packages, dict) or not isinstance(packages.get(""), dict):
        raise ClosureError("npm 依赖锁缺少 package 表")
    name, version = next(iter(project["dependencies"].items()))
    primary = packages.get(f"node_modules/{name}", {})
    if (not isinstance(primary, dict) or packages[""].get("dependencies") != project["dependencies"]
            or primary.get("version") != version or integrity and primary.get("integrity") != integrity):
        raise ClosureError("npm 依赖锁与已核验的顶层归档不同")
    allowed = urlsplit(registry).netloc
    for key, item in packages.items():
        if not key:
            continue
        if (not NODE_PATH.fullmatch(key) or {".", ".."} & set(PurePosixPath(key).parts)
                or not isinstance(item, dict) or item.get("link") or item.get("inBundle")
                or not isinstance(item.get("version"), str) or not isinstance(item.get("resolved"), str)
                or not isinstance(item.get("integrity"), str) or not INTEGRITY.fullmatch(item["integrity"])):
            raise ClosureError(f"未经固定的 npm 依赖：{key}")
        url = urlsplit(item["resolved"])
        if url.scheme != "https" or url.netloc != allowed or url.query or url.fragment:
            raise ClosureError(f"npm 依赖不在登记 Registry：{key}")
    return packages


def resolve(component, version, integrity, workspace, expected=None):
    project = _project(component, version)
    registry = _registry(component)
    saved = owned_files.read(_path(expected) / "lock.json", private=True) if expected else None
    if saved is None:
        # Do not write persistent state during plan. An unmaterialized approval
        # can only be admitted if a fresh resolution has exactly the same digest.
        workspace.mkdir()
        (workspace / "package.json").write_bytes(owned_files.json_bytes(project))
        _npm(["install", "--package-lock-only", "--ignore-scripts", "--prefer-online"],
             registry, cwd=workspace)
        saved = (workspace / "package-lock.json").read_bytes()
    document = json.loads(saved, object_pairs_hook=owned_files.unique_pairs)
    _entries(document, project, registry, integrity)
    lock = owned_files.json_bytes(document)
    digest = _digest(document, project, registry)
    if expected and expected != digest:
        raise ClosureError("npm 依赖锁已漂移，必须重新审阅；未安装")
    return {"npm_closure": digest, "npm_lock": lock, "npm_project": project, "npm_registry": registry}


def persisted(component, target):
    registry = _registry(component)
    project = _project(component, target["version"])
    digest = target["npm_closure"]
    raw = owned_files.read(_path(digest) / "lock.json", private=True)
    if raw is None:
        raise ClosureError("Lifecycle 固定 npm 依赖锁丢失")
    lock = json.loads(raw, object_pairs_hook=owned_files.unique_pairs)
    if _digest(lock, project, registry) != digest:
        raise ClosureError("Lifecycle 固定 npm 依赖锁已改变")
    return {"npm_closure": digest, "npm_lock": raw, "npm_project": project, "npm_registry": registry}


def _platform():
    machine = {"x86_64": "x64", "aarch64": "arm64"}.get(platform.machine(), platform.machine())
    libc = "glibc" if os.confstr("CS_GNU_LIBC_VERSION") else "musl"
    return {"os": sys.platform, "cpu": machine, "libc": libc}


def _compatible(item, target):
    for field, value in target.items():
        choices = item.get(field, [])
        if f"!{value}" in choices or (any(not x.startswith("!") for x in choices) and value not in choices):
            return False
    return True


def _installed_packages(node_modules, root):
    actual = set()
    owned_files.safe_path(node_modules)
    for item in node_modules.iterdir():
        if item.name.startswith("."):
            continue
        if item.name.startswith("@"):
            owned_files.safe_path(item)
            entries = list(item.iterdir())
        else:
            entries = [item]
        for package in entries:
            owned_files.safe_path(package)
            actual.add(package.relative_to(root).as_posix())
            nested = package / "node_modules"
            if nested.exists() or nested.is_symlink():
                actual.update(_installed_packages(nested, root))
    return actual


def _verify_tree(root, candidate):
    packages = _entries(json.loads(candidate["npm_lock"]), candidate["npm_project"], candidate["npm_registry"])
    packages = {key: item for key, item in packages.items() if key}
    path = root / "node_modules/.package-lock.json"
    raw = owned_files.read(path)
    if raw is None:
        raise ClosureError("npm 未留下实装依赖锁")
    installed = json.loads(raw, object_pairs_hook=owned_files.unique_pairs).get("packages", {})
    target = _platform()
    required = {key for key, item in packages.items() if not item.get("optional") or _compatible(item, target)}
    if required != set(installed) or required != _installed_packages(root / "node_modules", root):
        raise ClosureError("实装 npm 包集合不同于当前平台的固定依赖锁")
    for key, item in installed.items():
        if any(item.get(field) != packages[key].get(field) for field in ("version", "resolved", "integrity")):
            raise ClosureError(f"实装 npm 包不同于固定依赖锁：{key}")
        raw = owned_files.read(root / key / "package.json")
        if raw is None or json.loads(raw).get("version") != item["version"]:
            raise ClosureError(f"实装 npm 包缺失或版本不同：{key}")


def stage(root, candidate, *, probe_only=False, env=None):
    root.mkdir(exist_ok=True)
    (root / "package.json").write_bytes(owned_files.json_bytes(candidate["npm_project"]))
    (root / "package-lock.json").write_bytes(candidate["npm_lock"])
    scripts = ("--ignore-scripts" if probe_only or not candidate["npm_project"]["allowScripts"]
               else "--strict-allow-scripts")
    _npm(["ci", scripts, "--no-global"], candidate["npm_registry"], cwd=root, env=env)
    _verify_tree(root, candidate)


def install(prefix, candidate):
    release = _path(candidate["npm_closure"])
    lock = release / "lock.json"
    before = owned_files.read(lock, private=True)
    if before is not None and before != candidate["npm_lock"]:
        raise ClosureError("Lifecycle npm 锁记录与已批准内容不同")
    owned_files.replace(lock, candidate["npm_lock"], before)
    tree = release / "tree"
    owned_files.safe_path(tree)
    if not tree.exists():
        with tempfile.TemporaryDirectory(prefix=".pending-", dir=release) as directory:
            staging = Path(directory) / "tree"
            stage(staging, candidate)
            staging.rename(tree)
            owned_files.sync_directory(release)
    _verify_tree(tree, candidate)
    name = next(iter(candidate["npm_project"]["dependencies"]))
    _npm(["install", "--global", "--prefix", str(prefix), "--ignore-scripts", "--offline",
          "--allow-directory=root", str(tree / "node_modules" / name)], candidate["npm_registry"])


def verify_link(root, candidate):
    tree = _path(candidate["npm_closure"]) / "tree"
    name = next(iter(candidate["npm_project"]["dependencies"]))
    expected = tree / "node_modules" / name
    owned_files.safe_path(expected)
    if not root.is_symlink() or root.resolve() != expected:
        raise ClosureError("npm 入口未指向已核对的 Lifecycle 固定依赖树")
    _verify_tree(tree, candidate)
    return expected
