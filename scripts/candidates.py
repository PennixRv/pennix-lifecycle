"""Resolve verified, immutable delivery candidates before owner operations."""
from __future__ import annotations

import base64
import hashlib
import json
import platform
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile
import urllib.error
import urllib.parse
import urllib.request

import owned_files
import progress
import npm_closure


class CandidateError(ValueError):
    pass


class SourceQueryError(CandidateError):
    """The registered source could not provide a candidate."""


SHA = re.compile(r"^[0-9a-f]{40}$")
STABLE_VERSION = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)")


def _filename(value: object, *, arch_package: bool = False) -> str:
    pattern = r"[A-Za-z0-9][A-Za-z0-9._+:-]*" if arch_package else r"[A-Za-z0-9][A-Za-z0-9._+-]*"
    if (not isinstance(value, str) or not re.fullmatch(pattern, value)
            or value in {".", ".."}):
        raise CandidateError("candidate filename is invalid")
    return value


def _json(url: str) -> dict:
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "pennix-lifecycle"})
    with urllib.request.urlopen(request, timeout=30) as response:
        if urllib.parse.urlsplit(response.url).scheme != "https":
            raise CandidateError("metadata redirect must use HTTPS")
        raw = response.read(8 * 1024 * 1024 + 1)
        if len(raw) > 8 * 1024 * 1024:
            raise CandidateError("candidate metadata exceeds size limit")
        value = json.loads(raw)
    if not isinstance(value, dict):
        raise CandidateError("candidate metadata is invalid")
    return value


def _run(command: list[str], *, timeout: int = 60) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise CandidateError(f"candidate command failed: {command[0]}") from error


def _digest(path: Path) -> str:
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def _check_target(candidate: dict, target: dict | None) -> dict:
    if target:
        for field in ("version", "ref", "sha256", "npm_closure"):
            actual = candidate.get(field)
            if field == "sha256" and actual is None:
                actual = candidate.get("archive_sha256")
            if field in target and actual != target[field]:
                raise CandidateError(f"locked candidate {field} changed")
    return candidate


def matches(actual: dict, constraints: dict) -> bool:
    return all(actual.get(field) == value for field, value in constraints.items())


def resolve_npm(component: dict, workspace: Path, target: dict | None = None, *, freeze: bool = True,
                local_archive: Path | None = None) -> dict:
    package = component["package"]
    name = package["name"]
    registry = package.get("registry", "https://registry.npmjs.org/").rstrip("/")
    encoded = urllib.parse.quote(name, safe="")
    selector = urllib.parse.quote(target["version"] if target else package.get("tag", "latest"), safe="")
    metadata = _json(f"{registry}/{encoded}/{selector}")
    dist = metadata.get("dist")
    if (metadata.get("name") != name or not isinstance(metadata.get("version"), str)
            or target and metadata["version"] != target.get("version") or not isinstance(dist, dict)
            or not isinstance(dist.get("tarball"), str) or not isinstance(dist.get("integrity"), str)):
        raise CandidateError(f"npm candidate metadata is incomplete: {name}")
    match = re.search(r"(?:^|\s)sha512-([A-Za-z0-9+/=]+)(?:\s|$)", dist["integrity"])
    if not match:
        raise CandidateError(f"npm candidate has no SHA-512 integrity: {name}")
    artifact = workspace / "package.tgz"
    if urllib.parse.urlsplit(dist["tarball"]).hostname != urllib.parse.urlsplit(registry).hostname:
        raise CandidateError("npm archive host differs from registered registry")
    if local_archive is None:
        owned_files.download(dist["tarball"], artifact)
        raw = artifact.read_bytes()
    else:
        if local_archive.is_symlink() or not local_archive.is_file():
            raise CandidateError(f"missing regular npm candidate archive: {local_archive.name}")
        limit = 512 * 1024 * 1024
        with local_archive.open("rb") as source:
            raw = source.read(limit + 1)
        if len(raw) > limit:
            raise CandidateError("npm candidate archive exceeds size limit")
    sha256 = hashlib.sha256(raw).hexdigest()
    if base64.b64encode(hashlib.sha512(raw).digest()).decode() != match[1]:
        raise CandidateError(f"npm candidate integrity mismatch: {name}")
    if local_archive is not None:
        with artifact.open("xb") as destination:
            destination.write(raw)
    candidate = _check_target({"source": component["lock_source"], "version": metadata["version"],
                               "sha256": sha256, "path": str(artifact),
                               "impact": f"npm package {name}@{metadata['version']}"},
                              {key: val for key, val in (target or {}).items() if key != "npm_closure"})
    if freeze and component.get("id") in npm_closure.COMPONENTS:
        expected = (target or {}).get("npm_closure")
        # Existing exact archive-only locks remain readable for adoption and recovery.
        if expected or not (target and target.get("sha256")):
            with progress.stage("准备 npm 固定传递依赖"):
                try:
                    candidate.update(npm_closure.resolve(component, metadata["version"], f"sha512-{match[1]}",
                                                          workspace / "closure", expected))
                except npm_closure.ClosureError as error:
                    raise CandidateError(str(error)) from error
            candidate["impact"] += f"; npm closure {candidate['npm_closure']}"
    return _check_target(candidate, target)


def resolve_codegraph(component: dict, workspace: Path, target: dict | None = None) -> dict:
    if platform.system() != "Linux" or platform.machine() not in {"x86_64", "amd64"}:
        raise CandidateError("CodeGraph managed bundle supports Linux x64 only")
    main_dir, platform_dir = workspace / "main", workspace / "platform"
    main_dir.mkdir()
    platform_dir.mkdir()
    artifacts = component.get("_codegraph_artifacts")
    version = target["version"] if target else None
    main_input = {"local_archive": artifacts / f"pennixrv-codegraph-{version}.tgz"} if artifacts else {}
    platform_input = {"local_archive": artifacts / f"pennixrv-codegraph-linux-x64-{version}.tgz"} if artifacts else {}
    with progress.stage("准备 CodeGraph 固定主包"):
        primary = resolve_npm(component, main_dir, {"version": version} if target else None, **main_input)
    name = "@pennixrv/codegraph-linux-x64"
    platform_component = {**component, "package": {**component["package"], "name": name}}
    with progress.stage("准备 CodeGraph 固定 Linux x64 平台包"):
        bundle = resolve_npm(platform_component, platform_dir, {"version": primary["version"]}, **platform_input)
    main = _archive_json(Path(primary["path"]), "package/package.json")
    metadata = _archive_json(Path(bundle["path"]), "package/package.json")
    if (main.get("name") != component["package"]["name"] or main.get("version") != primary["version"]
            or not isinstance(main.get("optionalDependencies"), dict)
            or main["optionalDependencies"].get(name) != primary["version"]
            or metadata.get("name") != name or metadata.get("version") != primary["version"]
            or metadata.get("os") != ["linux"] or metadata.get("cpu") != ["x64"]):
        raise CandidateError("CodeGraph shim/platform package identity differs")
    identity = {"main": primary["sha256"], "platform": bundle["sha256"], "platform_name": name}
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return _check_target({**primary, "sha256": digest, "platform_path": bundle["path"],
                          "platform_sha256": bundle["sha256"], "main_sha256": primary["sha256"],
                          "impact": primary["impact"] + "; exact Linux x64 platform bundle and both registry integrities"}, target)


def codegraph_previous_main(component: dict, workspace: Path, entry: dict) -> dict:
    """Prove the old shim without executing a missing bundle's cache fallback."""
    previous = resolve_npm(component, workspace, {"version": entry["version"]})
    if previous["sha256"] != entry["sha256"]:
        bundle_dir = workspace / "bundle"
        bundle_dir.mkdir()
        bundle = resolve_codegraph(component, bundle_dir, entry)
        if bundle["main_sha256"] != previous["sha256"]:
            raise CandidateError("CodeGraph previous main differs from its combined lock")
    return {**previous, "previous_lock_sha256": entry["sha256"]}


def resolve_pypi(component: dict, workspace: Path, target: dict | None = None) -> dict:
    name = component["package"]["name"]
    metadata = _json(f"https://pypi.org/pypi/{urllib.parse.quote(name, safe='')}/json")
    version = target.get("version") if target else metadata.get("info", {}).get("version")
    files = metadata.get("releases", {}).get(version, []) if target else metadata.get("urls", [])
    wheels = [item for item in files if item.get("packagetype") == "bdist_wheel"]
    selected = next((item for item in wheels if item.get("filename", "").endswith("py3-none-any.whl")), None)
    if selected is None and len(wheels) == 1:
        selected = wheels[0]
    if (not isinstance(version, str) or not isinstance(selected, dict)
            or not isinstance(selected.get("url"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", selected.get("digests", {}).get("sha256", ""))):
        raise CandidateError(f"PyPI has no fixed compatible wheel for {name} {version}")
    artifact = workspace / _filename(selected.get("filename"))
    if urllib.parse.urlsplit(selected["url"]).hostname != "files.pythonhosted.org":
        raise CandidateError("PyPI archive host is not registered")
    owned_files.download(selected["url"], artifact)
    sha256 = _digest(artifact)
    if sha256 != selected["digests"]["sha256"]:
        raise CandidateError(f"PyPI candidate digest mismatch: {name}")
    return _check_target({"source": component["lock_source"], "version": version, "sha256": sha256,
                          "path": str(artifact), "impact": f"uv tool {name}=={version}"
                          + (f" extras={','.join(component['package']['extras'])}" if component['package'].get('extras') else "")
                          + (f" with={','.join(component['package']['with'])}" if component['package'].get('with') else "")}, target)


def _gh_release(repo: str, tag: str | None) -> dict:
    command = ["gh", "release", "view"]
    if tag:
        command.append(tag)
    command += ["--repo", repo, "--json", "tagName,assets"]
    try:
        result = _run(command)
    except CandidateError as error:
        raise SourceQueryError(f"GitHub Release metadata unavailable: {repo}") from error
    if result.returncode:
        raise SourceQueryError(f"GitHub Release metadata unavailable: {repo}; verify gh authentication")
    try:
        value = json.loads(result.stdout)
    except (ValueError, TypeError) as error:
        raise CandidateError(f"GitHub Release metadata invalid: {repo}") from error
    if not isinstance(value, dict) or not isinstance(value.get("tagName"), str):
        raise CandidateError(f"GitHub Release metadata invalid: {repo}")
    return value


def _archive_json(archive: Path, suffix: str, *, git_commit: str | None = None) -> dict:
    try:
        with tarfile.open(archive, "r:*") as source:
            matches = []
            total = 0
            for count, item in enumerate(source, 1):
                if count == 1 and git_commit is not None and source.pax_headers.get("comment") != git_commit:
                    raise CandidateError("Git 归档不证明目标提交")
                total += item.size
                if count > 100000 or total > 1024 * 1024 * 1024:
                    raise CandidateError("archive member budget exceeded")
                name = PurePosixPath(item.name)
                if name.is_absolute() or ".." in name.parts:
                    raise CandidateError("archive path is unsafe")
                if item.isfile() and (name.as_posix() == suffix or name.as_posix().endswith("/" + suffix)):
                    matches.append(item)
            if len(matches) != 1 or matches[0].size > 1024 * 1024:
                raise CandidateError(f"archive identity file is missing or ambiguous: {suffix}")
            stream = source.extractfile(matches[0])
            value = json.load(stream)
    except (OSError, tarfile.TarError, ValueError, TypeError) as error:
        if isinstance(error, CandidateError):
            raise
        raise CandidateError(f"invalid source archive: {archive.name}") from error
    if not isinstance(value, dict):
        raise CandidateError(f"archive identity is invalid: {suffix}")
    return value


def _git_head(repo: str, *, aur: bool = False) -> str:
    url = f"https://aur.archlinux.org/{repo}.git" if aur else f"https://github.com/{repo}.git"
    try:
        result = _run(["git", "ls-remote", url, "HEAD"], timeout=45)
    except CandidateError as error:
        raise SourceQueryError(f"cannot query default branch: {repo}") from error
    head = result.stdout.split()
    if result.returncode or not head:
        raise SourceQueryError(f"cannot resolve default branch HEAD: {repo}")
    if not SHA.fullmatch(head[0]):
        raise CandidateError(f"default branch HEAD is invalid: {repo}")
    return head[0]


def _download_archive(repo: str, ref: str, workspace: Path, name: str) -> tuple[Path, str]:
    if not SHA.fullmatch(ref):
        raise CandidateError("Git candidate ref must be a complete commit")
    path = workspace / name
    owned_files.download(f"https://codeload.github.com/{repo}/tar.gz/{ref}", path)
    return path, _digest(path)


def _checkout_aur(name: str, ref: str, workspace: Path) -> Path:
    checkout = workspace / "aur-source"
    url = f"https://aur.archlinux.org/{name}.git"
    result = _run(["git", "clone", "--filter=blob:none", "--no-checkout", url, str(checkout)], timeout=120)
    if result.returncode:
        raise CandidateError(f"cannot stage exact AUR source: {name}")
    result = _run(["git", "-C", str(checkout), "checkout", "--detach", ref], timeout=60)
    head = _run(["git", "-C", str(checkout), "rev-parse", "HEAD"])
    if result.returncode or head.returncode or head.stdout.strip() != ref:
        raise CandidateError(f"AUR source commit mismatch: {name}")
    return checkout


def aur_metadata(name: str) -> dict:
    info = _json(f"https://aur.archlinux.org/rpc/v5/info/{urllib.parse.quote(name, safe='')}")
    rows = info.get("results")
    if (not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict) or rows[0].get("Name") != name
            or not isinstance(rows[0].get("Version"), str) or not rows[0]["Version"].strip()):
        raise CandidateError(f"AUR metadata unavailable: {name}")
    row = rows[0]
    if (row.get("Maintainer") is not None and not isinstance(row["Maintainer"], str)
            or row.get("OutOfDate") is not None and type(row["OutOfDate"]) is not int):
        raise CandidateError(f"AUR metadata unavailable: {name}")
    return {**row, "maintenance": {
        "maintainer": row.get("Maintainer", "unknown"),
        "orphaned": not row["Maintainer"] if "Maintainer" in row else "unknown",
        "out_of_date": row.get("OutOfDate", "unknown"),
        "evidence": "source-query-only; not a built or installed package"}}


def resolve_aur(component: dict, workspace: Path, target: dict | None = None) -> dict:
    name = component["package"]["name"]
    maintenance = {"maintainer": "unknown", "orphaned": "unknown", "out_of_date": "unknown"}
    if target:
        version = target.get("version")
        ref = target.get("ref")
        maintenance = target.get("maintenance", maintenance)
    else:
        info = aur_metadata(name)
        version = info["Version"]
        maintenance = info["maintenance"]
        ref = _git_head(name, aur=True)
    if not isinstance(version, str) or not isinstance(ref, str) or not SHA.fullmatch(ref):
        raise CandidateError(f"AUR candidate identity is incomplete: {name}")
    checkout = _checkout_aur(name, ref, workspace)
    metadata = checkout / ".SRCINFO"
    if metadata.is_symlink() or not metadata.is_file() or metadata.stat().st_size > 128 * 1024:
        raise CandidateError(f"AUR metadata is not a bounded regular file: {name}")
    srcinfo = metadata.read_text(encoding="utf-8")
    fields = {}
    package_names = set()
    source_fields = {}
    for line in srcinfo.splitlines():
        if "=" not in line:
            continue
        key, value = (part.strip() for part in line.split("=", 1))
        if key == "pkgname":
            package_names.add(value)
        elif key in {"pkgver", "pkgrel", "epoch"} and key not in fields:
            fields[key] = value
        elif name == "agent-of-empires-bin" and key in {"source_x86_64", "sha256sums_x86_64"}:
            source_fields.setdefault(key, []).append(value)
    resolved_version = f"{fields.get('epoch') + ':' if fields.get('epoch') not in {None, '0'} else ''}{fields.get('pkgver', '')}-{fields.get('pkgrel', '')}"
    if name not in package_names or resolved_version != version:
        raise CandidateError(f"AUR RPC and fixed .SRCINFO differ: {name}")
    if name == "agent-of-empires-bin":
        expected = ("https://github.com/agent-of-empires/agent-of-empires/releases/download/"
                    f"v{fields['pkgver']}/aoe-linux-amd64.tar.gz")
        urls = [value.split("::", 1)[-1] for value in source_fields.get("source_x86_64", [])]
        hashes = source_fields.get("sha256sums_x86_64", [])
        if urls != [expected] or len(hashes) != 1 or not re.fullmatch(r"[0-9a-f]{64}", hashes[0]):
            raise CandidateError("AoE AUR x86_64 candidate does not pin the matching official release asset")
    candidate = {"source": component["lock_source"], "version": version, "ref": ref,
                 "path": str(checkout), "maintenance": maintenance,
                 "impact": f"AUR source {name} {version} at {ref}; maintenance={json.dumps(maintenance, sort_keys=True)}; makepkg runs after confirmation"}
    return _check_target(candidate, target)


def freeze_aur_sources(checkout: Path) -> dict:
    """Bind base VCS sources before confirmation; makepkg never reselects their HEAD."""
    sources = {}
    for line in (checkout / ".SRCINFO").read_text().splitlines():
        if "=" not in line:
            continue
        key, value = (part.strip() for part in line.split("=", 1))
        if key == "source" or key.startswith("source_"):
            sources.setdefault(key, []).append(value)
    frozen = {}
    for key, values in sources.items():
        frozen[key] = []
        for value in values:
            alias, separator, uri = value.rpartition("::")
            if not separator:
                uri, alias = value, ""
            if uri.startswith("git+"):
                url, _, fragment = uri[4:].partition("#")
                if not url.startswith("https://"):
                    raise CandidateError("base AUR VCS source requires HTTPS")
                if fragment.startswith("commit=") and SHA.fullmatch(fragment[7:]):
                    commit = fragment[7:]
                else:
                    if fragment and not fragment.startswith(("branch=", "tag=")):
                        raise CandidateError("unsupported AUR VCS source selector")
                    ref = "HEAD" if not fragment else ("refs/heads/" if fragment.startswith("branch=") else "refs/tags/") + fragment.split("=", 1)[1]
                    result = _run(["git", "ls-remote", url, ref, ref + "^{}"])
                    refs = dict((parts[1], parts[0]) for row in result.stdout.splitlines() if len(parts := row.split()) == 2)
                    commit = refs.get(ref + "^{}", refs.get(ref, ""))
                    if result.returncode or not SHA.fullmatch(commit):
                        raise CandidateError("cannot freeze AUR VCS source")
                uri = "git+" + url + "#commit=" + commit
            elif uri.startswith(("git://", "hg+", "svn+", "bzr+", "fossil+")):
                raise CandidateError("base AUR VCS source type cannot be frozen safely")
            frozen[key].append((alias + "::" if separator else "") + uri)
    return frozen


def _arch_pkginfo(path: Path) -> tuple[dict, list[str], list[str]]:
    result = _run(["bsdtar", "-xOf", str(path), ".PKGINFO"])
    if result.returncode:
        raise CandidateError("cannot inspect official package metadata")
    fields = {}
    dependencies = []
    replacements = []
    for line in result.stdout.splitlines():
        if " = " not in line:
            continue
        key, value = line.split(" = ", 1)
        if key == "depend":
            dependencies.append(value)
        elif key == "replaces":
            replacements.append(value)
        else:
            fields.setdefault(key, value)
    return fields, dependencies, replacements


def _verify_arch_package(component: dict, workspace: Path, filename: str, version: str,
                         url: str, target: dict | None) -> dict:
    filename = _filename(filename, arch_package=True)
    path = workspace / filename
    signature = workspace / f"{filename}.sig"
    owned_files.download(url, path)
    owned_files.download(url + ".sig", signature)
    verified = _run(["pacman-key", "--verify", str(signature), str(path)], timeout=60)
    if verified.returncode:
        raise CandidateError("official package signature verification failed")
    sha256 = _digest(path)
    info, dependencies, _ = _arch_pkginfo(path)
    name = component["package"]["name"]
    # .PKGINFO pkgver already includes epoch and pkgrel.
    if info.get("pkgname") != name or info.get("pkgver") != version:
        raise CandidateError("official package metadata identity mismatch")
    missing = []
    for dependency in dependencies:
        result = _run(["pacman", "-T", dependency], timeout=30)
        if result.returncode in {1, 127}:
            missing.append(dependency)
        elif result.returncode != 0:
            raise CandidateError("cannot safely check official package dependencies")
    if missing and not component["package"].get("resolve_dependencies"):
        raise CandidateError(f"official package requires uninstalled dependencies: {', '.join(missing)}")
    preview = _run(["pacman", "-U", "--print", "--print-format", "%n %v %l", str(path)], timeout=30)
    if preview.returncode or not preview.stdout.strip():
        raise CandidateError("pacman cannot preview the exact local package")
    candidate = {"source": component["lock_source"], "version": version, "sha256": sha256,
                 "path": str(path), "impact": f"pacman installs {name} {version} from a signed local package"
                 + (f"; native dependency preview:\n{preview.stdout.strip()}" if missing else "")}
    return _check_target(candidate, target)


def resolve_arch(component: dict, workspace: Path, target: dict | None = None) -> dict:
    if platform.machine() != "x86_64":
        raise CandidateError("Arch candidate resolver currently supports x86_64 only")
    name = component["package"]["name"]
    repo = component["lock_source"].split(":", 1)[1].split("/", 1)[0]
    architecture = component["package"].get("architecture", "x86_64")
    if target:
        version = target.get("version", "")
        filename = f"{name}-{version}-{architecture}.pkg.tar.zst"
        url = f"https://archive.archlinux.org/packages/{name[0]}/{name}/{filename}"
        return _verify_arch_package(component, workspace, filename, version, url, target)
    metadata = _json(f"https://archlinux.org/packages/{repo}/{architecture}/{name}/json/")
    pkgver, pkgrel, filename = metadata.get("pkgver"), metadata.get("pkgrel"), metadata.get("filename")
    if not all(isinstance(value, str) and value for value in (pkgver, pkgrel, filename)):
        raise CandidateError(f"official package metadata unavailable: {name}")
    epoch = metadata.get("epoch", 0)
    if not re.fullmatch(r"[0-9]+", str(epoch)):
        raise CandidateError("official package epoch is invalid")
    version = f"{str(epoch) + ':' if int(epoch) else ''}{pkgver}-{pkgrel}"
    url = f"https://geo.mirror.pkgbuild.com/{repo}/os/x86_64/{filename}"
    return _verify_arch_package(component, workspace, filename, version, url, target)


def plugin_release(component: dict, target: dict | None = None) -> dict:
    url = component["plugin"]["marketplace"]["source"]
    match = re.fullmatch(r"https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)\.git", url)
    if not match:
        raise CandidateError("插件正式发行必须来自已登记的 GitHub 仓库")
    version = (target or {}).get("version")
    if target and (not isinstance(version, str) or not STABLE_VERSION.fullmatch(version)):
        raise CandidateError("插件锁定目标缺少正式版本")
    endpoint = f"tags/v{version}" if version else "latest"
    api_path = f"repos/{match[1]}/releases/{endpoint}"
    try:
        release = _json(f"https://api.github.com/{api_path}")
    except urllib.error.HTTPError as error:
        if error.code not in {403, 429}:
            raise
        error.close()
        # GitHub's anonymous quota may be exhausted on shared WSL egress.
        response = _run(["gh", "api", api_path])
        if response.returncode:
            raise CandidateError("GitHub 正式发行查询受限；未选择候选") from error
        try:
            release = json.loads(response.stdout)
        except ValueError as malformed:
            raise CandidateError("GitHub 正式发行响应无效") from malformed
        if not isinstance(release, dict):
            raise CandidateError("GitHub 正式发行响应无效")
        visibility = _run(["gh", "api", f"repos/{match[1]}", "--jq", ".visibility"])
        if visibility.returncode or visibility.stdout.strip() != "public":
            raise CandidateError("插件发行仓库不再公开；未选择候选")
    tag = release.get("tag_name")
    if (not isinstance(tag, str) or not tag.startswith("v") or not STABLE_VERSION.fullmatch(tag[1:])
            or (version and tag != f"v{version}") or release.get("draft") is not False
            or release.get("prerelease") is not False or not release.get("published_at")):
        raise CandidateError("没有可核验的插件正式发行")
    full_tag = f"refs/tags/{tag}"
    result = _run(["git", "ls-remote", "--exit-code", url, full_tag, full_tag + "^{}"], timeout=45)
    refs = {}
    for line in result.stdout.splitlines():
        fields = line.split("\t")
        if (len(fields) != 2 or not SHA.fullmatch(fields[0])
                or fields[1] not in {full_tag, full_tag + "^{}"} or fields[1] in refs):
            raise CandidateError("正式发行 Git 引用无效或不唯一")
        refs[fields[1]] = fields[0]
    if result.returncode or full_tag not in refs:
        raise CandidateError("正式发行标签无法解析")
    identity = {"source": component["lock_source"], "version": tag[1:],
                "ref": refs.get(full_tag + "^{}", refs[full_tag])}
    return _check_target(identity, {k: v for k, v in (target or {}).items() if k != "sha256"})


def resolve_plugin(component: dict, workspace: Path, target: dict | None = None) -> dict:
    release = plugin_release(component, target)
    plugin = component["plugin"]
    repo = urllib.parse.urlparse(plugin["marketplace"]["source"]).path.strip("/").removesuffix(".git")
    archive, sha256 = _download_archive(repo, release["ref"], workspace, "plugin.tar.gz")
    manifest = _archive_json(archive, ".codex-plugin/plugin.json", git_commit=release["ref"])
    name = plugin["id"].split("@", 1)[0]
    if manifest.get("name") != name or manifest.get("version") != release["version"]:
        raise CandidateError("正式发行标签与插件清单的名称或版本不一致")
    candidate = {**release, "sha256": sha256, "path": str(archive), "tag": f"v{release['version']}",
                 "impact": f"Codex 原生安装 {plugin['id']} 的正式提交 {release['ref']}"}
    return _check_target(candidate, target)


def verify_plugin_upgrade(previous: dict | None, candidate: dict) -> None:
    if previous and "sha256" in previous:
        if not all(isinstance(item.get("version"), str) and STABLE_VERSION.fullmatch(item["version"])
                   for item in (previous, candidate)):
            raise CandidateError("正式锁或候选版本无效")
        old = tuple(map(int, previous["version"].split(".")))
        new = tuple(map(int, candidate["version"].split(".")))
        if new < old or (new == old and not matches(previous, candidate)):
            raise CandidateError("正式发行降级或同名标签／归档改变；未选择候选")


def resolve_client(component: dict, workspace: Path, target: dict | None = None) -> dict:
    source = component["client"]["source"]
    repo = source["repo"]
    ref = target.get("ref") if target else _git_head(repo)
    if source.get("archive"):
        archive, sha256 = _download_archive(repo, ref, workspace, "client.tar.gz")
        checkout = owned_files.extract(archive, workspace / "client-source")
        path = archive
        version_path = next((checkout / item for item in ("VERSION", "version" ) if (checkout / item).is_file()), None)
        version = version_path.read_text(encoding="utf-8").strip() if version_path else None
    else:
        if not SHA.fullmatch(ref):
            raise CandidateError("client ref is not a complete commit")
        url = f"https://raw.githubusercontent.com/{repo}/{ref}/{source['path']}"
        path = workspace / Path(source["path"]).name
        owned_files.download(url, path)
        sha256 = _digest(path)
        checkout = None
        version = None
    candidate = {"source": component["lock_source"], "repo": repo, "ref": ref, "sha256": sha256,
                 "path": str(path), "impact": f"Git client {repo} at {ref}"}
    if version:
        candidate["version"] = version
        candidate["impact"] += f" (version {version})"
    if checkout:
        candidate["checkout"] = str(checkout)
    return _check_target(candidate, target)


def resolve_collection(component: dict, workspace: Path, target: dict | None = None) -> dict:
    contract = component["collection_contract"]
    source = contract["source"]
    ref = target.get("ref") if target else source.get("ref") or _git_head(source["repo"])
    archive, sha256 = _download_archive(source["repo"], ref, workspace, "collection.tar.gz")
    if ref == source.get("ref") and "archive_sha256" in contract and sha256 != contract["archive_sha256"]:
        raise CandidateError("collection archive digest differs from its catalog pin")
    checkout = owned_files.extract(archive, workspace / "collection-source")
    manifest = json.loads((checkout / source["manifest"]).read_bytes(), object_pairs_hook=owned_files.unique_pairs)
    expected = component["collection_contract"]["directory"]
    if manifest.get("schema") != 1 or manifest.get("name") != expected:
        raise CandidateError("Skill collection manifest identity mismatch")
    if contract.get("documentation_only") and (manifest.get("commands") != {} or manifest.get("materialized") != {}):
        raise CandidateError("文档型集合不能包含命令或物化动作")
    candidate = {"source": component["lock_source"], "repo": source["repo"], "ref": ref, "sha256": sha256,
                 "path": str(archive), "checkout": str(checkout),
                 "impact": f"Skill collection {source['repo']} at {ref}"}
    return _check_target(candidate, target)


def _resolve_aur(component: dict, workspace: Path, target: dict | None = None) -> dict:
    return resolve_aur(component, workspace, target)


RESOLVERS = {
    "codex-cli": _resolve_aur,
    "copilot-cli": _resolve_aur,
    "trellis-cli": resolve_npm,
    "trellis-paseo-adapter": resolve_npm,
    "pnpm": resolve_arch,
    "context-mode": resolve_npm,
    "codegraph-cli": resolve_codegraph,
    "paseo-cli": resolve_npm,
    "ponytail-plugin": resolve_plugin,
    "tmux": resolve_arch,
    "aoe": _resolve_aur,
    "uv": resolve_arch,
    "yazi": resolve_arch,
    "glab": resolve_arch,
    "markitdown": resolve_pypi,
    "pandoc": resolve_arch,
    "libreoffice": resolve_arch,
    "poppler": resolve_arch,
    "tesseract": resolve_arch,
    "tesseract-eng": resolve_arch,
    "tesseract-chi-sim": resolve_arch,
    "noto-fonts-cjk": resolve_arch,
    "pennix-skills": resolve_collection,
    "pennix-skills-extra": resolve_collection,
    "pennix-system-devel-skills": resolve_collection,
}


def validate_catalog(catalog: dict) -> None:
    dynamic = {key for key, component in catalog["components"].items()
               if component.get("delivery") in {"package", "plugin", "client", "collection"}}
    if dynamic != set(RESOLVERS):
        raise CandidateError(f"candidate resolver coverage differs: missing={sorted(dynamic-set(RESOLVERS))}, extra={sorted(set(RESOLVERS)-dynamic)}")


def resolve(component: dict, workspace: Path, target: dict | None = None) -> dict:
    key = component.get("id")
    resolver = RESOLVERS.get(key)
    if resolver is None:
        raise CandidateError(f"no candidate resolver for component: {key}")
    with progress.stage(f"准备固定候选 {key}"):
        return resolver(component, workspace, target)


def lock_entry(candidate: dict) -> dict:
    entry = {key: candidate[key] for key in ("source", "version", "ref", "sha256", "npm_closure") if key in candidate}
    if "sha256" not in entry and "archive_sha256" in candidate:
        entry["sha256"] = candidate["archive_sha256"]
    return entry
