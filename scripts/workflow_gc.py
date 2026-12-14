"""Report resource owners without traversing their private state."""
from pathlib import Path
import os
import shlex
import shutil
import subprocess

import owned_files as files
import scratch


def cache_inventory():
    path = files.xdg_home("XDG_CACHE_HOME", Path.home() / ".cache") / "pennix-lifecycle"
    files.safe_path(path)
    if path.exists() and (not path.is_dir() or path.stat().st_uid != os.getuid()):
        raise files.OwnershipError("生命周期缓存目录类型或归属不安全")
    entries = sorted(item.name for item in path.iterdir()) if path.is_dir() else []
    retained = {name: ("冻结审阅候选；原生审批仍可能使用"
                       if name == "model-catalog-candidates" else "没有登记为可弃缓存")
                for name in entries}
    return {"path": str(path), "entries": entries, "retained": retained}


def collect():
    directory = Path.cwd()
    project = next((path for path in (directory, *directory.parents)
                    if (path / ".trellis/scripts/task.py").is_file()), None)
    resources = [
        {"resource": "Pennix 审阅和工具缓存", "state": "observed", "owner": "Lifecycle",
         "inventory": cache_inventory(), "review": "pennix cache clean"},
        {"resource": "Agent 临时文件", "state": "observed", "owner": "Lifecycle",
         "inventory": [{k: v for k, v in entry.items() if k in {"id", "state"}}
                       for entry in scratch.entries()], "review": "pennix scratch list"},
    ]
    if project is not None:
        resources.append({"resource": "任务运行资产", "state": "owner-review", "owner": "Trellis",
                          "review": shlex.join(["python3", str(project / ".trellis/scripts/task.py"), "runtime"])})
    for resource, owner, binary, command in [
        ("团队执行记录", "Trellis Teamwork", "trellis", "trellis teamwork --help"),
        ("项目快照", "Trellis backup", "trellis", "trellis backup list"),
        ("正式交接包", "pennix-session-handoff", None, "按 Skill 用 handoff inspect 和 retention 预览"),
        ("共享索引与日志", "Context Mode", None, "ctx_stats；按项目或已知来源调用 owner 工具"),
        ("派生代码索引", "CodeGraph", "codegraph", "codegraph status"),
        ("安装与升级残留", "Lifecycle", None, "pennix recover --json"),
        ("会话与历史", "Codex / Paseo", None, "用宿主原生会话和归档界面核验"),
    ]:
        resources.append({"resource": resource, "owner": owner, "review": command,
                          "state": "unavailable" if binary and not shutil.which(binary) else "owner-review"})
    # The status command is read-only and does not create/restart a component.
    if project is not None and shutil.which("trellis"):
        try:
            result = subprocess.run(["trellis", "backup", "list"], cwd=project,
                                    capture_output=True, text=True, timeout=5, check=False)
            if not result.returncode:
                row = next(item for item in resources if item["owner"] == "Trellis backup")
                row.update(state="observed", result=result.stdout.strip()[:4000])
        except (OSError, subprocess.TimeoutExpired):
            pass
    return {"mode": "read-only", "project": str(project) if project else None, "resources": resources}
