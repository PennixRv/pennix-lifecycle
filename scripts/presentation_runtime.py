"""The single, version-paired PPT Master runtime owned by Lifecycle."""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sysconfig
import tempfile
import zipfile
from xml.etree import ElementTree
from xml.sax.saxutils import escape

import owned_files as files
import runtime_environment

Error = files.OwnershipError
FIELDS = ("contract_version", "bundle_id", "engine_version", "python_abi")


def location(descriptor: dict) -> Path:
    if (not isinstance(descriptor, dict) or type(descriptor.get("contract_version")) is not int
            or descriptor["contract_version"] != 1
            or any(not isinstance(descriptor.get(key), str) or not descriptor[key]
                   for key in ("engine_version", "python_abi"))):
        raise Error("制作运行接口版本或身份描述不受支持")
    name = descriptor.get("bundle_id")
    if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]+", name):
        raise Error("制作载荷身份无效")
    root = files.shared_root() / "presentation-runtimes" / name
    files.safe_path(root)
    return root


def paths(root: Path) -> dict:
    return {"root": str(root), "python": str(root / "venv/bin/python"),
            "engine": str(root / "payload/engine"), "fonts": str(root / "fonts"),
            "fontconfig": str(root / "fonts.conf")}


def verify(root: Path, descriptor: dict) -> dict:
    saved = files.read_json(root / "receipt.json")
    if (not isinstance(saved, dict) or saved.get("descriptor") != descriptor
            or saved.get("schema") != 1 or saved.get("probe") != "passed"):
        raise Error("制作运行时回执缺失或不配对")
    if (descriptor["python_abi"] != sysconfig.get_config_var("SOABI")
            or saved.get("python") != hashlib.sha256(Path("/usr/bin/python3").read_bytes()).hexdigest()):
        raise Error("Python ABI 或解释器已改变；须由 Lifecycle 重新准备配对候选")
    for name in ("venv", "payload", "fonts"):
        if runtime_environment.digest(root / name) != saved["digests"][name]:
            raise Error(f"制作运行时发生漂移: {name}")
    if files.read(root / "fonts.conf") != saved["fontconfig"].encode():
        raise Error("制作字体配置已改变")
    return saved


def inspect(collection: Path) -> dict:
    raw = files.read(collection / "pennix-pptx/backend.json")
    if raw is None:
        return {"contract_version": 1, "state": "not_applicable", "detail": "该集合不含制作后端"}
    try:
        descriptor = json.loads(raw, object_pairs_hook=files.unique_pairs)
        root = location(descriptor)
        value = {key: descriptor[key] for key in FIELDS}
        if not root.exists():
            return {**value, "state": "missing", "detail": "配对制作运行时缺失；使用 pennix 原生安装或恢复"}
        verify(root, descriptor)
        return {**value, "state": "ready", "detail": "固定载荷、解释器和字体已核验", "paths": paths(root)}
    except (OSError, ValueError, KeyError, TypeError, Error) as error:
        return {"contract_version": 1, "state": "incompatible", "detail": str(error)}


def checked_download(spec: dict, target: Path) -> None:
    files.download(spec["url"], target)
    if hashlib.sha256(target.read_bytes()).hexdigest() != spec["sha256"]:
        raise Error(f"制作材料与固定来源不符: {spec['name']}")


def font_files(source: zipfile.ZipFile) -> dict[str, bytes]:
    """Keep official desktop faces, not duplicate OTF/TTF, VF or web-font formats."""
    selected = {}
    for item in source.infolist():
        name = Path(item.filename)
        if item.is_dir() or "__MACOSX" in name.parts or name.name.startswith("."):
            continue
        if (name.suffix.lower() not in {".ttf", ".otf"} or "vf" in name.stem.lower()
                or "variable" in name.parts or "[" in name.name):
            continue
        stem = name.stem.casefold()
        if stem not in selected or name.suffix.lower() == ".ttf":
            selected[stem] = (name.name, source.read(item))
    return dict(selected.values())


def install_fonts(root: Path, specs: list[dict], cache: Path) -> None:
    fonts = root / "fonts"
    fonts.mkdir(mode=0o700)
    notices = root / "payload/font-licenses"
    notices.mkdir(mode=0o700)
    for number, spec in enumerate(specs):
        archive = root / "payload/font-archives" / spec["name"]
        if not spec["redistribute"]:
            archive = cache / spec["name"]
            checked_download(spec, archive)
        if hashlib.sha256(archive.read_bytes()).hexdigest() != spec["sha256"]:
            raise Error("字体材料摘要不符")
        if archive.suffix == ".pdf":
            shutil.copyfile(archive, notices / archive.name)
            continue
        with zipfile.ZipFile(archive) as package:
            batches = [font_files(package)]
            # The official Global archive contains one ZIP per language family.
            for item in package.infolist():
                if not item.filename.startswith("__MACOSX/") and item.filename.endswith(".zip"):
                    with zipfile.ZipFile(io.BytesIO(package.read(item))) as nested:
                        batches.append(font_files(nested))
            for batch in batches:
                for name, raw in batch.items():
                    target = fonts / f"{number}-{name}"
                    with target.open("xb") as output:
                        output.write(raw)
            for item in package.infolist():
                if not item.filename.startswith("__MACOSX/") and "license" in Path(item.filename).name.lower():
                    (notices / f"{number}-{Path(item.filename).name}").write_bytes(package.read(item))
    if not list(fonts.glob("*")):
        raise Error("官方档案未提供桌面字体")


def sandbox(root: Path, work: Path, command: list[str]) -> list[str]:
    return [
        "/usr/bin/bwrap", "--unshare-net", "--unshare-ipc", "--unshare-pid",
        "--die-with-parent", "--new-session", "--clearenv",
        "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin",
        "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib", "/lib64",
        "--ro-bind-try", "/etc/fonts", "/etc/fonts",
        "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp",
        "--ro-bind", str(root), str(root), "--bind", str(work), "/work",
        "--chdir", "/work", "--setenv", "HOME", "/work",
        "--setenv", "PATH", "/usr/bin", "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
        "--setenv", "FONTCONFIG_FILE", str(root / "fonts.conf"),
        "--setenv", "XDG_CACHE_HOME", "/work/.cache",
        "--setenv", "SAL_USE_VCLPLUGIN", "svp",
        *command,
    ]


def probe(root: Path, work: Path) -> None:
    """Real offline import, native-object export and render before collection activation."""
    python = str(root / "venv/bin/python")
    scripts = root / "payload/engine/scripts"

    def run(command, **kwargs):
        result = subprocess.run(sandbox(root, work, command), text=True, capture_output=True,
                                timeout=180, check=False, **kwargs)
        if result.returncode:
            raise Error(f"制作探针失败: {Path(command[0]).name}: {result.stderr[-1600:]}")
        return result.stdout

    for family in ("MiSans", "MiSans Latin", "Source Han Serif SC", "JetBrains Mono"):
        actual = run(["/usr/bin/fc-match", "-f", "%{family[0]}", family])
        if actual != family:
            raise Error(f"隔离区字体不匹配: {family} -> {actual}")
    run([python, "-B", "-c", "import pptx,lxml,PIL,xlsxwriter"])
    run([python, "-B", str(scripts / "attribution_guard.py")])
    (work / "deck/svg_output").mkdir(parents=True)
    (work / "deck/notes").mkdir()
    specs = [
        {"type": "column_chart", "key": "probe-chart", "frame": [90, 210, 1000, 400],
         "categories": ["旧版", "新版"], "series": [{"name": "P95 延迟", "values": [84, 61]}],
         "value_title": "P95 延迟（ms）"},
        {"type": "comparison_matrix", "key": "probe-table", "frame": [90, 210, 1000, 300],
         "headers": ["选项", "限制"], "rows": [["先试点", "未测线上峰值"], ["先补测", "缺生产反馈"]]},
    ]
    for number, spec in enumerate(specs, 1):
        spec.update({"theme": {"font_family": "MiSans Latin, MiSans", "surface": "#F7F8F4"},
                     "font_size": 28})
        visual = run([python, "-B", str(scripts / "data_visual_svg.py"), "render", "--input", "-"],
                     input=json.dumps(spec, ensure_ascii=False))
        svg = (
            '<svg xmlns="http://www.w3.org/2000/svg" lang="zh-CN" width="1280" height="720" '
            'viewBox="0 0 1280 720" font-family="MiSans Latin, MiSans" data-pptx-page-role="content">'
            '<rect id="page-bg" data-pptx-role="background" width="1280" height="720" fill="#F7F8F4"/>'
            '<g id="title" data-pptx-bounds="80 50 1120 110">'
            '<text x="90" y="120" font-size="42" fill="#162A39">安装探针：预发不代表线上</text></g>'
            + visual + '</svg>')
        (work / f"deck/svg_output/{number:02d}-probe.svg").write_text(svg)
        (work / f"deck/notes/{number:02d}-probe.md").write_text(f"第 {number} 页安装验证。不能据预发结果承诺线上收益。")
    run([python, "-B", str(scripts / "svg_quality_checker.py"), "/work/deck",
         "--quick-generate", "--canonical-authoring", "--stage", "final", "--receipt", "json"])
    run([python, "-B", str(scripts / "svg_to_pptx.py"), "/work/deck",
         "--quick-generate", "--native-charts-and-tables", "--no-animations", "--with-notes",
         "-o", "/work/probe.pptx"])
    report = json.loads((work / "deck/validation/probe.report.json").read_text())
    if (report.get("schema") != "ppt-master.pptx-postflight-report.v1"
            or report.get("status") not in {"passed", "passed-with-warnings"}
            or report.get("checks", {}).get("quality_gate") != "passed"
            or report.get("quality", {}).get("source_match") != "passed"):
        raise Error("制作探针最终报告、质量门或源对应关系未通过")
    with zipfile.ZipFile(work / "probe.pptx") as output:
        names = output.namelist()
        if (not any(n.startswith("ppt/charts/chart") and n.endswith(".xml") for n in names)
                or not any(n.startswith("ppt/embeddings/") for n in names)
                or not any(ElementTree.fromstring(output.read(n)).find(
                    ".//{http://schemas.openxmlformats.org/drawingml/2006/main}tbl") is not None
                    for n in names if n.startswith("ppt/slides/slide") and n.endswith(".xml"))):
            raise Error("制作探针未保留原生图表、表格或工作簿")
    run(["/usr/bin/soffice", "-env:UserInstallation=file:///work/profile",
         "--headless", "--convert-to", "pdf", "--outdir", "/work", "/work/probe.pptx"])
    if not (work / "probe.pdf").is_file():
        raise Error("制作探针没有实际渲染")


def prepare(component: dict, collection: Path) -> None:
    raw = files.read(collection / "pennix-pptx/backend.json")
    if raw is None:
        return
    descriptor = json.loads(raw, object_pairs_hook=files.unique_pairs)
    root = location(descriptor)
    spec = component.get("presentation_runtime", {})
    if root.exists():
        saved = verify(root, descriptor)
        if spec.get("sha256") != saved.get("payload_sha256"):
            raise Error("同名运行时与本次载荷身份不同；保留已用版本，不覆盖")
        return
    if spec.get("bundle_id") != descriptor["bundle_id"]:
        raise Error("Lifecycle 未固定该集合的制作载荷")
    if descriptor["python_abi"] != sysconfig.get_config_var("SOABI"):
        raise Error("首发制作载荷不支持当前 Python ABI")
    for tool in ("uv", "bwrap", "soffice", "pdftoppm", "fc-match"):
        if shutil.which(tool) is None:
            raise Error(f"制作前置缺失: {tool}；由 owner 定向准备，未激活新集合")
    files.ensure_parent(root)
    root.mkdir(mode=0o700)
    try:
        with tempfile.TemporaryDirectory(prefix="pennix-pptx-prepare-") as directory:
            work = Path(directory)
            archive = work / "bundle.tar.gz"
            checked_download({**spec, "name": "制作载荷"}, archive)
            extracted = files.extract(archive, work / "extracted")
            if json.loads((extracted / "backend.json").read_text()) != descriptor:
                raise Error("载荷与集合身份不匹配")
            shutil.move(extracted, root / "payload")
            sources = json.loads((root / "payload/sources.json").read_text())
            install_fonts(root, sources["fonts"], work)
            fontconfig = (
                '<?xml version="1.0"?><!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">'
                '<fontconfig><include ignore_missing="yes">/etc/fonts/fonts.conf</include>'
                f'<dir>{escape(str(root / "fonts"))}</dir>'
                '<cachedir>/work/.cache/fontconfig</cachedir></fontconfig>')
            (root / "fonts.conf").write_text(fontconfig)
            options = {"check": True, "stdout": subprocess.DEVNULL, "timeout": 180,
                       "pass_fds": files.lock_fds()}
            subprocess.run(["/usr/bin/python3", "-m", "venv", "--copies", "--without-pip", str(root / "venv")], **options)
            subprocess.run(["/usr/bin/uv", "--no-config", "pip", "install", "--offline", "--no-index",
                            "--no-python-downloads", "--python", str(root / "venv/bin/python"),
                            "--require-hashes", "--no-deps", "--find-links", str(root / "payload/wheels"),
                            "-r", str(root / "payload/requirements.txt")], **options)
            lock = root / "venv/.lock"
            if lock.exists():
                lock.chmod(0o600)
            probe(root, work)
            record = {"schema": 1, "descriptor": descriptor, "probe": "passed",
                      "payload_sha256": spec["sha256"],
                      "python": hashlib.sha256(Path("/usr/bin/python3").read_bytes()).hexdigest(),
                      "fontconfig": fontconfig,
                      "digests": {n: runtime_environment.digest(root / n) for n in ("venv", "payload", "fonts")}}
            files.replace(root / "receipt.json", files.json_bytes(record), None)
    except BaseException as error:
        # Only this synchronous preparation owns the new, never-activated directory.
        shutil.rmtree(root)
        if isinstance(error, (OSError, ValueError, KeyError, ElementTree.ParseError, subprocess.SubprocessError)):
            raise Error(f"制作运行时准备失败，集合未激活: {error}") from error
        raise
