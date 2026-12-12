"""Private, hash-pinned tool dependencies; deliberately uses only the stdlib."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys

import owned_files

DIRECTORY = ".runtime"
MANIFEST = ".runtime.json"


class RuntimeError(ValueError):
    pass


def digest(root: Path) -> str:
    owned_files.safe_path(root)
    if not root.is_dir():
        raise RuntimeError("工具运行环境目录缺失")
    result = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if "__pycache__" in relative.parts or path.suffix == ".pyc":
            continue
        info = path.lstat()
        if info.st_uid != os.getuid() or (not path.is_symlink() and info.st_mode & 0o022):
            raise RuntimeError(f"工具运行环境归属或权限不安全: {relative} uid={info.st_uid} mode={stat.S_IMODE(info.st_mode):o}")
        if path.is_symlink():
            if not path.resolve(strict=True).is_relative_to(root):
                raise RuntimeError("工具运行环境包含外部链接")
            value = b"L" + os.fsencode(path.readlink())
        elif path.is_file():
            value = b"F" + str(stat.S_IMODE(info.st_mode)).encode() + hashlib.sha256(path.read_bytes()).digest()
        elif path.is_dir():
            value = b"D"
        else:
            raise RuntimeError("工具运行环境包含特殊文件")
        result.update(os.fsencode(relative) + b"\0" + value + b"\0")
    return result.hexdigest()


def verify(release: Path) -> str:
    record = owned_files.read_json(release / MANIFEST)
    expected_keys = {"schema", "digest", "requirements", "python"}
    if not isinstance(record, dict) or set(record) != expected_keys or record["schema"] != 1:
        raise RuntimeError("工具运行环境记录无效")
    requirements = release / "references/runtime-requirements.txt"
    actual = digest(release / DIRECTORY)
    if record["digest"] != actual or record["requirements"] != hashlib.sha256(requirements.read_bytes()).hexdigest():
        raise RuntimeError("工具运行环境或依赖锁已发生变化")
    return hashlib.sha256(owned_files.json_bytes(record)).hexdigest()


def rebuild_needed(release: Path) -> bool:
    requirements = release / "references/runtime-requirements.txt"
    if not requirements.is_file():
        return False
    environment = release / DIRECTORY
    manifest = release / MANIFEST
    if environment.exists() or manifest.exists():
        verify(release)
        return owned_files.read_json(manifest)["python"] != hashlib.sha256(Path("/usr/bin/python3").read_bytes()).hexdigest()
    return True


def prepare(release: Path, *, seal=None) -> None:
    if not rebuild_needed(release):
        return
    requirements = release / "references/runtime-requirements.txt"
    environment = release / DIRECTORY
    manifest = release / MANIFEST
    if environment.exists() or manifest.exists():
        raise RuntimeError("已有工具运行环境；须经发行恢复意图重建")
    python_digest = hashlib.sha256(Path("/usr/bin/python3").read_bytes()).hexdigest()
    env = {key: value for key, value in os.environ.items() if not key.startswith("UV_")}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    # A surviving writer must hold the same lock until it can no longer alter the final runtime path.
    run_options = {"check": True, "env": env, "stdout": sys.stderr, "pass_fds": owned_files.lock_fds()}
    try:
        # --copies avoids executable links outside the owned tree; uv installs locked dependencies.
        subprocess.run(["/usr/bin/python3", "-m", "venv", "--copies", "--without-pip", str(environment)], **run_options)
        subprocess.run(["/usr/bin/uv", "--no-config", "pip", "install", "--no-python-downloads",
                        "--python", str(environment / "bin/python"), "--default-index", "https://pypi.org/simple",
                        "--require-hashes", "--no-deps", "--only-binary", ":all:", "-r", str(requirements)], **run_options)
        # uv deliberately creates its venv lock as 0666, independently of umask.
        lock = environment / '.lock'
        if lock.exists() or lock.is_symlink():
            info = lock.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                raise RuntimeError("uv 环境锁的类型或归属不安全")
            lock.chmod(0o600)
        subprocess.run([str(environment / "bin/python"), "-I", "-B", "-c",
                        "import kconfiglib,menuconfig,tomlkit,yaml"], **run_options)
        record = {"schema": 1, "digest": digest(environment), "python": python_digest,
                  "requirements": hashlib.sha256(requirements.read_bytes()).hexdigest()}
        if seal is not None:
            seal(record)
        owned_files.replace(manifest, owned_files.json_bytes(record), None)
    except BaseException:
        if seal is None and environment.exists():
            shutil.rmtree(environment)
        raise
