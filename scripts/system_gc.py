"""Read-only Arch inventory and narrowly scoped, owner-backed cleanup."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time

import arch_policy
import owned_files as files


class CleanupError(RuntimeError):
    pass


CACHE = Path("/var/cache/pacman/pkg")
DB = Path("/var/lib/pacman")
PART = re.compile(r"[^/\s]+-[^-]+-[^-]+-[^-]+\.pkg\.tar\.(?:zst|xz|gz)\.part")
COMMANDS = {
    "uv": (["uv", "cache", "dir"], ["uv", "cache", "prune"], "uv|uvx"),
    "pip": (["python3", "-m", "pip", "cache", "dir"], ["python3", "-m", "pip", "cache", "purge"], "pip|pip3"),
    "go": (["go", "env", "GOCACHE"], ["go", "clean", "-cache"], "go|compile|link"),
}


def native(command, *, timeout=20, check=True, env=None):
    return subprocess.run(command, check=check, text=True, capture_output=True, timeout=timeout,
                          env={**os.environ, "LC_ALL": "C", "GOTOOLCHAIN": "local", **(env or {})})


def probe(command):
    try:
        result = native(command, check=False)
        output = result.stdout.strip()
        if result.returncode == 0:
            return {"state": "observed", "result": output}
        return {"state": "partial" if output else "unavailable", "result": output,
                "exit": result.returncode, "reason": result.stderr.strip()[:500]}
    except (OSError, subprocess.SubprocessError):
        return {"state": "unavailable"}


def reported_usage(path):
    result = probe(["du", "-sxB1", "--", str(path)])
    first = result.get("result", "").split("\t", 1)[0]
    return int(first) if first.isdecimal() else None


def user_plan(name):
    discover, action, _ = COMMANDS[name]
    result = probe(discover)
    if result["state"] != "observed":
        return {"state": "unavailable"}
    path = Path(result["result"])
    cache_home = files.xdg_home("XDG_CACHE_HOME", Path.home() / ".cache")
    expected = cache_home / {"go": "go-build", "pip": "pip", "uv": "uv"}[name]
    if path != expected:
        return {"state": "retained", "reason": "非默认归属路径", "path": str(path)}
    files.safe_path(path)
    if not path.exists():
        return {"state": "empty", "path": str(path)}
    metadata = path.stat()
    if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.getuid():
        return {"state": "retained", "reason": "路径类型或所有者不符", "path": str(path)}
    if cache_home != Path.home() / ".cache":
        return {"state": "retained", "reason": "自定义缓存根只盘点", "path": str(path),
                "allocated_bytes": reported_usage(path)}
    if name in {"uv", "go"}:
        marker = path / ("CACHEDIR.TAG" if name == "uv" else "README")
        signature = (b"Signature: 8a477f597d28d172789f06886806bc55" if name == "uv"
                     else b"This directory holds cached build artifacts from the Go build system.")
        content = files.read(marker, limit=4096)
        if content is None or not content.startswith(signature):
            return {"state": "retained", "reason": "未核实工具缓存标记", "path": str(path),
                    "allocated_bytes": reported_usage(path)}
    return {"state": "tool-policy", "path": str(path), "allocated_bytes": reported_usage(path), "command": action}


def apply_user(category):
    plan = user_plan(category)
    if plan["state"] == "empty":
        return plan
    if plan["state"] != "tool-policy":
        raise CleanupError(f"不能安全应用 {category}: {plan['state']}")
    _, command, busy = COMMANDS[category]
    if native(["pgrep", "-x", busy], check=False).returncode != 1:
        raise CleanupError(f"{category} 有运行中的作业或无法检查")
    path = Path(plan["path"])
    variable = {"uv": "UV_CACHE_DIR", "pip": "PIP_CACHE_DIR", "go": "GOCACHE"}[category]
    result = native(command, timeout=300, check=False, env={variable: str(path)})
    return {**plan, "state": "executed" if result.returncode == 0 else "failed",
            "exit": result.returncode, "after_allocated_bytes": reported_usage(path),
            "native_result": (result.stdout + result.stderr).strip()[-2000:]}


def pacman_plan():
    for key, expected in (("RootDir", Path("/")), ("DBPath", DB), ("CacheDir", CACHE)):
        result = native(["/usr/bin/pacman-conf", key])
        if [Path(item) for item in result.stdout.splitlines()] != [expected]:
            raise CleanupError(f"Pacman 的 {key} 不是已支持的默认位置")
    arch_policy.trusted_directory(DB)
    arch_policy.trusted_directory(CACHE)
    device = CACHE.stat().st_dev
    now = time.time()
    candidates = {}
    for path in sorted(CACHE.iterdir()):
        info = path.lstat()
        if info.st_dev != device or info.st_mode & 0o022:
            continue
        stamp = max(info.st_mtime, info.st_ctime)
        if (PART.fullmatch(path.name) and stat.S_ISREG(info.st_mode) and info.st_uid == 0
                and info.st_nlink == 1 and stamp < now - 30 * 86400):
            candidates[path.name] = pacman_identity(info)
        elif (re.fullmatch(r"download-[a-zA-Z0-9]+", path.name) and stat.S_ISDIR(info.st_mode)
              and stat.S_IMODE(info.st_mode) == 0o700 and stamp < now - 86400 and not any(path.iterdir())):
            candidates[path.name] = pacman_identity(info)
    return candidates


def pacman_identity(info):
    return [info.st_dev, info.st_ino, info.st_uid, info.st_mode, info.st_nlink,
            info.st_mtime_ns, info.st_ctime_ns, info.st_size, info.st_blocks * 512]


def pacman_review(candidates):
    return hashlib.sha256(files.json_bytes(candidates)).hexdigest()


@contextmanager
def pacman_lock():
    lib = ctypes.CDLL("/usr/lib/libalpm.so")
    lib.alpm_initialize.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.POINTER(ctypes.c_int)]
    lib.alpm_initialize.restype = ctypes.c_void_p
    lib.alpm_trans_init.argtypes = [ctypes.c_void_p, ctypes.c_int]
    for name in ("alpm_trans_release", "alpm_release"):
        getattr(lib, name).argtypes = [ctypes.c_void_p]
    error = ctypes.c_int()
    handle = lib.alpm_initialize(b"/", os.fsencode(DB), ctypes.byref(error))
    if not handle:
        raise CleanupError(f"无法打开 libalpm：{error.value}")
    try:
        if lib.alpm_trans_init(handle, 0) != 0:
            raise CleanupError("无法取得 libalpm 原生锁；不替换或清除现有锁")
        try:
            yield
        finally:
            if lib.alpm_trans_release(handle) != 0:
                raise CleanupError("libalpm 事务锁释放异常")
    finally:
        lib.alpm_release(handle)


def pacman_main(argv):
    if os.geteuid() != 0 or Path("/etc/os-release").read_text().splitlines().count("ID=arch") != 1:
        raise CleanupError("仅允许管理员在 Arch Linux 运行 Pacman 暂存入口")
    if not argv:
        candidates = pacman_plan()
        return {"state": "preview", "confirm": pacman_review(candidates),
                "candidates": {str(CACHE / name): info[-1] for name, info in candidates.items()}}
    if len(argv) != 1 or not re.fullmatch(r"[0-9a-f]{64}", argv[0]):
        raise CleanupError("需要原生 Pacman 预览的确认值")
    with pacman_lock():
        candidates = pacman_plan()
        if pacman_review(candidates) != argv[0]:
            raise CleanupError("Pacman 候选已改变，请重新预览")
        fd = os.open(CACHE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            removed, failed = {}, {}
            for name, before in candidates.items():
                try:
                    if pacman_identity(os.stat(name, dir_fd=fd, follow_symlinks=False)) != before:
                        raise CleanupError("对象发生变化")
                    if stat.S_ISDIR(before[3]):
                        os.rmdir(name, dir_fd=fd)
                    else:
                        os.unlink(name, dir_fd=fd)
                    removed[name] = before[-1]
                except (OSError, CleanupError) as error:
                    failed[name] = str(error)
                    break
        finally:
            os.close(fd)
        return {"state": "failed" if failed else "executed", "removed": removed, "failed": failed}


def scan():
    developer_caches = {}
    for name in COMMANDS:
        try:
            developer_caches[name] = user_plan(name)
        except (OSError, files.OwnershipError) as error:
            developer_caches[name] = {"state": "retained", "reason": str(error)}
    result = {"mode": "read-only", "developer_caches": developer_caches,
              "package_cache_allocated_bytes": reported_usage(CACHE)}
    for name, args in {
        "orphans": ["pacman", "-Qdtq"], "foreign": ["pacman", "-Qmq"],
        "configuration": ["find", "/etc", "-xdev", "-type", "f", "(", "-name", "*.pacnew",
                          "-o", "-name", "*.pacsave", "-o", "-name", "*.pacorig", ")"],
        "journal": ["journalctl", "--disk-usage", "--no-pager"],
        "docker": ["docker", "-H", "unix:///var/run/docker.sock", "system", "df"],
    }.items():
        result[name] = probe(args)
    result["temp_policy"] = probe(["systemd-tmpfiles", "--cat-config"])
    if result["temp_policy"]["state"] == "observed":
        result["temp_policy"]["result"] = "\n".join(
            line for line in result["temp_policy"]["result"].splitlines()
            if line and not line.lstrip().startswith("#") and
            len(fields := line.split(maxsplit=2)) >= 2 and
            any(fields[1] == prefix or fields[1].startswith(prefix + "/")
                for prefix in ("/tmp", "/var/tmp", "/var/lib/systemd/coredump")))
    executable = Path.home() / ".local/bin/pennix"
    result["download_staging"] = {"state": "owner-review", "command": f"sudo {executable} system-gc --pacman"}
    result["unowned_samples"] = {str(path): probe(["pacman", "-Qo", str(path)])
                                 for path in (Path("/usr/local/bin"), Path("/opt")) if path.is_dir()}
    return result


def main(argv):
    parser = argparse.ArgumentParser(prog="pennix system-gc")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--apply", choices=COMMANDS)
    actions.add_argument("--pacman", action="store_true")
    parser.add_argument("--confirm")
    args = parser.parse_args(argv)
    try:
        if args.pacman:
            result = pacman_main([args.confirm] if args.confirm else [])
        elif args.confirm:
            raise CleanupError("--confirm 只适用于 --pacman")
        elif os.geteuid() == 0:
            raise CleanupError("系统盘点和用户缓存操作必须由普通用户运行")
        else:
            result = apply_user(args.apply) if args.apply else scan()
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return int(result.get("state") == "failed")
    except (OSError, subprocess.SubprocessError, CleanupError, arch_policy.PolicyError, files.OwnershipError) as error:
        parser.exit(1, f"pennix system-gc: {error}\n")
