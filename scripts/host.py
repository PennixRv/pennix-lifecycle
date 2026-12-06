"""Detect the supported Arch Linux host and its package installers."""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable


WSL_PATTERN = re.compile(r"(?:microsoft|wsl)", re.IGNORECASE)
WSL2_PATTERN = re.compile(r"(?:wsl2|microsoft-standard-wsl2)", re.IGNORECASE)
PACKAGE_MANAGERS = ("pacman", "paru", "yay", "npm", "uv")
PACKAGE_NAME = re.compile(r"^[A-Za-z0-9@=._+:/-]+$")
PACKAGE_TAG = re.compile(r"^[A-Za-z0-9._-]+$")


def expand_path(value: str) -> str:
    return os.path.expanduser(os.path.expandvars(value))


def read_os_release(path: Path = Path("/etc/os-release")) -> dict[str, str]:
    """Read the small KEY=VALUE format used by os-release."""
    values: dict[str, str] = {}
    try:
        content = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return values
    for line in content.splitlines():
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key] = value.strip().strip('"')
    return values


def read_kernel_markers(
    osrelease_path: Path = Path("/proc/sys/kernel/osrelease"),
    version_path: Path = Path("/proc/version"),
) -> str:
    markers: list[str] = []
    for path in (osrelease_path, version_path):
        try:
            markers.append(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            continue
    return "\n".join(markers)


def detect_environment(markers: str) -> tuple[str, str | None]:
    if not markers.strip():
        return "unknown", None
    if not WSL_PATTERN.search(markers):
        return "native", None
    if WSL2_PATTERN.search(markers):
        return "wsl", "2"
    return "wsl", "unknown"


def package_managers(which: Callable[[str], str | None] = shutil.which) -> dict[str, bool]:
    return {name: which(name) is not None for name in PACKAGE_MANAGERS}


def select_installer(source: str, available: dict[str, bool]) -> str | None:
    if source == "official":
        for installer in ("yay", "paru", "pacman"):
            if available.get(installer, False):
                return installer
        return None
    if source == "aur":
        for helper in ("yay", "paru"):
            if available.get(helper, False):
                return helper
        return None
    if source == "npm":
        return "npm" if available.get("npm", False) else None
    if source == "uv":
        return "uv" if available.get("uv", False) else None
    return None


def package_info_command(
    installer: str,
    package: str,
    registry: str | None = None,
    tag: str | None = None,
) -> list[str]:
    if installer not in PACKAGE_MANAGERS or not PACKAGE_NAME.fullmatch(package):
        raise ValueError("invalid package installer or package name")
    if installer == "uv":
        raise ValueError("uv packages require a fixed catalog version")
    if installer == "npm":
        if tag is not None and not PACKAGE_TAG.fullmatch(tag):
            raise ValueError("invalid npm package tag")
        package_ref = f"{package}@{tag}" if tag else package
        command = [installer, "view", package_ref, "version", "--json", "--loglevel", "error"]
        return command + (["--registry", registry] if registry else [])
    return [installer, "-Si", package]


def package_install_command(
    installer: str,
    package: str,
    registry: str | None = None,
    prefix: str | None = None,
    allow_scripts: list[str] | None = None,
    extras: list[str] | None = None,
    requirements: list[str] | None = None,
) -> list[str]:
    if installer not in PACKAGE_MANAGERS or not PACKAGE_NAME.fullmatch(package):
        raise ValueError("invalid package installer or package name")
    if installer == "uv":
        if (any(not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", item) for item in extras or [])
                or any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*==[A-Za-z0-9][A-Za-z0-9.+_-]*", item)
                       for item in requirements or [])):
            raise ValueError("uv extras and additional requirements must be fixed names and versions")
        requirement = package + (f"[{','.join(extras)}]" if extras else "")
        # Extras precede the version for a named requirement, but follow a wheel path.
        if extras and "==" in package:
            name, version = package.split("==", 1)
            requirement = f"{name}[{','.join(extras)}]=={version}"
        command = ["uv", "tool", "install", "--force", "--python", "/usr/bin/python3",
                   "--no-python-downloads", requirement]
        for item in requirements or []:
            command += ["--with", item]
        return command
    if installer == "npm":
        script_option = (
            f"--allow-scripts={','.join(allow_scripts)}"
            if allow_scripts
            else "--ignore-scripts"
        )
        command = [installer, "install", "--global", script_option, "--include=optional"]
        if prefix is not None:
            command += ["--prefix", expand_path(prefix)]
        return command + (["--registry", registry] if registry else []) + [package]
    if installer == "pacman":
        return ["sudo", installer, "-S", "--needed", "--noconfirm", package]
    return [installer, "-S", "--needed", "--noconfirm", package]


def package_remove_command(installer: str, package: str, prefix: str | None = None) -> list[str]:
    if installer not in PACKAGE_MANAGERS or not PACKAGE_NAME.fullmatch(package):
        raise ValueError("invalid package installer or package name")
    if installer == "uv":
        return ["uv", "tool", "uninstall", package]
    if installer == "npm":
        command = [installer, "uninstall", "--global"]
        if prefix is not None:
            command += ["--prefix", expand_path(prefix)]
        return command + [package]
    if installer == "pacman":
        return ["sudo", installer, "-R", "--noconfirm", package]
    return [installer, "-R", "--noconfirm", package]


def aur_helper_preflight() -> None:
    if select_installer("aur", package_managers()):
        return
    if os.getuid() == 0:
        raise RuntimeError("AUR helper 必须由普通目标用户构建")
    if any(shutil.which(name) is None for name in ("pacman", "git", "makepkg")):
        raise RuntimeError("AUR helper 缺少 pacman/git/makepkg；先准备构建环境")
    dependencies = subprocess.run(["pacman", "-T", "base-devel", "git"], capture_output=True, check=False)
    if dependencies.returncode:
        raise RuntimeError("AUR helper 需要 base-devel/git；请先应用 development profile，或经完整系统升级显式准备依赖，不进行局部依赖升级")


def ensure_aur_helper(spec: dict[str, str]) -> str:
    aur_helper_preflight()
    if select_installer("aur", package_managers()):
        return "no-op"
    if (spec.get("repo") != "https://aur.archlinux.org/yay-bin.git"
            or not re.fullmatch(r"[0-9a-f]{40}", spec.get("ref", ""))):
        raise RuntimeError("AUR helper 固定来源无效")
    commands = []
    with tempfile.TemporaryDirectory(prefix="pennix-aur-helper-") as directory:
        commands += [["git", "init", directory],
                     ["git", "-C", directory, "fetch", "--depth=1", spec["repo"], spec["ref"]],
                     ["git", "-C", directory, "checkout", "--detach", "FETCH_HEAD"],
                     ["makepkg", "--syncdeps", "--install", "--noconfirm"]]
        for command in commands:
            result = subprocess.run(command, cwd=directory, check=False, stdout=sys.stderr)
            if result.returncode:
                raise RuntimeError("固定 AUR helper 构建或安装失败，未继续部署")
    if not select_installer("aur", package_managers()):
        raise RuntimeError("AUR helper 安装后不可用")
    return "changed"


def detect_host(
    os_release_path: Path = Path("/etc/os-release"),
    osrelease_path: Path = Path("/proc/sys/kernel/osrelease"),
    version_path: Path = Path("/proc/version"),
    which: Callable[[str], str | None] = shutil.which,
) -> dict[str, object]:
    release = read_os_release(os_release_path)
    environment, wsl_version = detect_environment(read_kernel_markers(osrelease_path, version_path))
    available = package_managers(which)
    supported = platform.machine() == "x86_64" and release.get("ID") == "arch" and (
        environment == "native" or environment == "wsl" and wsl_version == "2"
    )
    if platform.machine() != "x86_64":
        reason = "lifecycle currently supports x86_64 only"
    elif release.get("ID") != "arch":
        reason = "lifecycle currently supports Arch Linux only"
    elif environment == "wsl" and wsl_version != "2":
        reason = "Arch Linux on WSL requires WSL2"
    elif environment == "unknown":
        reason = "kernel environment cannot be identified; native/WSL2 support is unknown"
    else:
        reason = None
    return {
        "supported": supported,
        "reason": reason,
        "os": {"id": release.get("ID"), "version_id": release.get("VERSION_ID")},
        "environment": environment,
        "wsl_version": wsl_version,
        "package_managers": available,
        "installers": {
            "official": select_installer("official", available),
            "aur": select_installer("aur", available),
            "npm": select_installer("npm", available),
            "uv": select_installer("uv", available),
        },
    }
