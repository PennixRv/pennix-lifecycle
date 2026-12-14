"""Own explicitly disposable, user-local scratch directories."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import uuid

import owned_files as files


class ScratchError(RuntimeError):
    pass


def root():
    return Path.home() / ".local/state/pennix-scratch"


def session(value):
    return value if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", value) else None


def task_identity(path, *, completed):
    directory = Path(path).absolute()
    files.safe_path(directory)
    status = directory.parent.parent if completed else directory.parent
    if ((completed and not re.fullmatch(r"\d{4}-\d{2}", directory.parent.name))
            or status.name not in ({"completed"} if completed else {"planning", "in_progress"})
            or status.parent.name != "tasks" or status.parent.parent.name != ".trellis"):
        raise ScratchError("不是当前布局中相应状态的 Trellis 任务目录")
    data = files.read_json(directory / "task.json")
    expected = {"completed"} if completed else {"planning", "in_progress"}
    if not isinstance(data, dict) or data.get("status") not in expected or not isinstance(data.get("id"), str):
        raise ScratchError("Trellis 任务记录无法核验")
    if completed:
        meta = data.get("meta")
        workflow = meta.get("task_workflow") if isinstance(meta, dict) else None
        if not isinstance(workflow, dict) or workflow.get("closeout_disposition") != "delivery_ready":
            raise ScratchError("Trellis 任务没有成功交付")
    info = directory.stat()
    if info.st_uid != os.getuid():
        raise ScratchError("Trellis 任务目录不属于当前用户")
    return [str(status.parent), directory.name, data["id"], info.st_dev, info.st_ino]


def location(key):
    if not re.fullmatch(r"[0-9a-f]{32}", key):
        raise ScratchError("临时范围编号无效")
    return root() / key


def directory_info(info):
    return stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077


def make(task):
    base = root()
    files.ensure_parent(base / "entry")
    if not directory_info(base.lstat()):
        raise ScratchError("临时根目录权限不安全")
    key = uuid.uuid4().hex
    path = location(key)
    path.mkdir(mode=0o700)
    payload = path / "files"
    payload.mkdir(mode=0o700)
    info = payload.stat()
    record = {"schema": 1, "id": key, "task": task, "state": "open",
              "session": session(os.environ.get("CODEX_THREAD_ID")),
              "payload": [info.st_dev, info.st_ino]}
    files.replace(path / "record.json", files.json_bytes(record), None)
    (path / "lease").touch(mode=0o600, exist_ok=False)
    return key, str(payload)


def read_record(path):
    data = files.read_json(path / "record.json")
    if (not isinstance(data, dict) or set(data) != {"schema", "id", "task", "state", "session", "payload"}
            or data["schema"] != 1 or data["id"] != path.name or data["state"] not in {"open", "ready"}
            or not isinstance(data["payload"], list) or len(data["payload"]) != 2):
        raise ScratchError("临时范围记录不完整；保留")
    return data


@contextmanager
def lease(path, *, exclusive):
    files.safe_path(path)
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    with open_directory(path, flags) as fd:
        if not directory_info(os.fstat(fd)):
            raise ScratchError("临时范围目录权限不安全")
        lock = os.open("lease", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        try:
            info = os.fstat(lock)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
                raise ScratchError("临时范围锁归属不安全")
            try:
                fcntl.flock(lock, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise ScratchError("临时范围仍有使用者；保留") from error
            yield fd, lock
        finally:
            os.close(lock)


@contextmanager
def open_directory(path, flags, *, dir_fd=None):
    fd = os.open(path, flags, dir_fd=dir_fd)
    try:
        yield fd
    finally:
        os.close(fd)


def identity(info):
    return (info.st_dev, info.st_ino, info.st_uid, info.st_mode, info.st_nlink, info.st_ctime_ns)


def mount_id(fd):
    with open(f"/proc/self/fdinfo/{fd}") as stream:
        for line in stream:
            if line.startswith("mnt_id:"):
                return line.split()[1]
    raise ScratchError("无法核验目录挂载归属；保留")


def inventory(fd, dev, mount):
    result = {}
    for name in sorted(os.listdir(fd)):
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
        if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
            raise ScratchError("包含链接或特殊对象；保留")
        if info.st_dev != dev or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise ScratchError("包含跨设备、外部或可被他人改写的对象；保留")
        children = None
        if stat.S_ISDIR(info.st_mode):
            with open_directory(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=fd) as child:
                if identity(info) != identity(os.fstat(child)) or mount_id(child) != mount:
                    raise ScratchError("临时目录身份改变；保留")
                children = inventory(child, dev, mount)
        else:
            if info.st_nlink != 1:
                raise ScratchError("包含链接或特殊对象；保留")
            with open_directory(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=fd) as child:
                if identity(info) != identity(os.fstat(child)) or mount_id(child) != mount:
                    raise ScratchError("临时文件身份或挂载改变；保留")
        result[name] = (identity(info), children)
    return result


def retire(fd, tree, mount):
    for name, (before, children) in tree.items():
        if identity(os.stat(name, dir_fd=fd, follow_symlinks=False)) != before:
            raise ScratchError("临时对象在回收时发生变化；保留剩余对象")
        if children is None:
            os.unlink(name, dir_fd=fd)
        else:
            with open_directory(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=fd) as child:
                if identity(os.fstat(child)) != before or mount_id(child) != mount:
                    raise ScratchError("临时目录身份改变；保留")
                retire(child, children, mount)
            os.rmdir(name, dir_fd=fd)


def finish(key, task=None, *, archive=None):
    path = location(key)
    if not os.path.lexists(path):
        return "absent"
    with lease(path, exclusive=True) as (fd, _):
        record = read_record(path)
        if record["task"] != task:
            raise ScratchError("本入口不能收尾该 Trellis 临时范围")
        if set(os.listdir(fd)) != {"files", "record.json", "lease"}:
            raise ScratchError("临时范围含未知管理项；保留")
        if identity(path.lstat()) != identity(os.fstat(fd)):
            raise ScratchError("临时范围路径身份改变；保留")
        with open_directory("files", os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=fd) as sub:
            info = os.fstat(sub)
            mount = mount_id(fd)
            if not directory_info(info) or [info.st_dev, info.st_ino] != record["payload"] or mount_id(sub) != mount:
                raise ScratchError("临时内容目录身份改变；保留")
            tree = inventory(sub, info.st_dev, mount)
            if archive is not None and task_identity(archive, completed=True) != task:
                raise ScratchError("Trellis 归档身份改变；保留")
            if record["state"] != "ready":
                prior = files.json_bytes(record)
                record["state"] = "ready"
                files.replace(path / "record.json", files.json_bytes(record), prior)
            retire(sub, tree, mount)
        os.rmdir("files", dir_fd=fd)
        os.unlink("record.json", dir_fd=fd)
        os.unlink("lease", dir_fd=fd)
        path.rmdir()
    return "removed"


def entries():
    base = root()
    files.safe_path(base)
    if not base.exists():
        return
    if not directory_info(base.lstat()):
        raise ScratchError("临时根目录权限不安全")
    for path in sorted(base.iterdir()):
        try:
            if not re.fullmatch(r"[0-9a-f]{32}", path.name):
                raise ScratchError("未知对象")
            yield read_record(path)
        except (ScratchError, OSError, files.OwnershipError):
            yield {"id": path.name, "state": "unknown"}


def completed(path):
    task = task_identity(path, completed=True)
    results = {}
    for record in entries():
        if record.get("task") != task:
            continue
        try:
            results[record["id"]] = finish(record["id"], task, archive=path)
        except (OSError, ScratchError, files.OwnershipError) as error:
            results[record["id"]] = f"retained: {error}"
    return results


def hook(event):
    if not isinstance(event, dict) or event.get("hook_event_name") != "Stop" or event.get("stop_hook_active"):
        return {}
    current = session(event.get("session_id"))
    if current and any(r.get("session") == current and r["state"] == "open" for r in entries()):
        return {"systemMessage": "当前会话仍有已登记的临时产物。只有任务真正交付、正式成果已另存时才收尾；续跑或交接则保留。"}
    return {}


def run(key, command):
    if not command:
        raise ScratchError("请提供要运行的命令")
    path = location(key)
    with lease(path, exclusive=False) as (fd, lock):
        record = read_record(path)
        if record["state"] != "open":
            raise ScratchError("该临时范围已结束；不能再次写入")
        info = os.stat("files", dir_fd=fd, follow_symlinks=False)
        if not directory_info(info) or list((info.st_dev, info.st_ino)) != record["payload"]:
            raise ScratchError("临时目录身份改变")
        return subprocess.run(command, env={**os.environ, "TMPDIR": str(path / "files"),
                                           "PENNIX_SCRATCH": str(path / "files")},
                              pass_fds=(lock,), check=False).returncode


def main(argv):
    parser = argparse.ArgumentParser(prog="pennix scratch")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("list")
    create = sub.add_parser("open")
    create.add_argument("--task", type=Path)
    explicit = sub.add_parser("finish")
    explicit.add_argument("id")
    terminal = sub.add_parser("trellis-complete")
    terminal.add_argument("task", type=Path)
    automatic = sub.add_parser("run")
    automatic.add_argument("command", nargs=argparse.REMAINDER)
    using = sub.add_parser("use")
    using.add_argument("id")
    using.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if os.geteuid() == 0:
        raise ScratchError("临时文件入口必须由普通用户运行")
    if args.action == "list":
        print(json.dumps(list(entries()), ensure_ascii=False))
    elif args.action == "open":
        key, path = make(task_identity(args.task, completed=False) if args.task else None)
        print(json.dumps({"id": key, "path": path}))
    elif args.action == "finish":
        print(json.dumps({"id": args.id, "status": finish(args.id)}))
    elif args.action == "trellis-complete":
        result = completed(args.task)
        print(json.dumps(result, ensure_ascii=False))
        return int(any(status.startswith("retained") for status in result.values()))
    else:
        command = args.command[1:] if args.command and args.command[0] == "--" else args.command
        if not command:
            raise ScratchError("请提供要运行的命令")
        if args.action == "use":
            return run(args.id, command)
        key, path = make(None)
        print(f"scratch {key}: {path}", file=sys.stderr, flush=True)
        code = run(key, command)
        if not code:
            finish(key)
        return code if code >= 0 else 128 - code
    return 0


if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["hook"]:
        try:
            raw = sys.stdin.buffer.read(1024 * 1024 + 1)
            print(json.dumps(hook(json.loads(raw)) if len(raw) <= 1024 * 1024 else {}, ensure_ascii=False))
        except (ValueError, RecursionError, OSError, ScratchError, files.OwnershipError):
            print("{}")
    else:
        try:
            sys.exit(main(args))
        except (OSError, ScratchError, files.OwnershipError) as error:
            print(f"pennix scratch: {error}", file=sys.stderr)
            sys.exit(1)
