"""Shared file verification and publishing for the local and remote addons directories."""

import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import time


def sha256(path, limit=None):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while limit is None or limit > 0:
            block = stream.read(1024 * 1024 if limit is None else min(limit, 1024 * 1024))
            if not block:
                break
            digest.update(block)
            if limit is not None:
                limit -= len(block)
    return digest.hexdigest()


def matches(path, size, digest):
    return (path.is_file() and not path.is_symlink()
            and path.stat().st_size == size and sha256(path) == digest)


def supports_zstd():
    if not shutil.which("rsync"):
        return False
    result = subprocess.run(["rsync", "--version"], capture_output=True)
    return result.returncode == 0 and b"zstd" in result.stdout.lower().split()


class Addons:
    def __init__(self, directory):
        self.directory = Path(directory).resolve(strict=True)
        if not self.directory.is_dir():
            raise NotADirectoryError(str(self.directory))
        self.stage = self.directory / ".l4d2-staging"
        if self.stage.is_symlink():
            raise ValueError(f"无效暂存目录 {self.stage}")
        self.stage.mkdir(mode=0o700, exist_ok=True)
        self.pending = {}

    def prepare(self, name, size, digest):
        if Path(name).name != name or not name.endswith(".vpk"):
            raise ValueError(f"无效文件名 {name}")
        target = self.directory / name
        if matches(target, size, digest):
            return None
        if target.is_symlink() or (target.exists() and not target.is_file()):
            raise ValueError(f"无效目标 {target}")
        # An interrupted transfer can only be resumed for this exact file and content.
        key = hashlib.sha256((name + digest).encode()).hexdigest()
        part = self.stage / (key + ".part")
        if part.is_symlink():
            raise ValueError(f"无效暂存文件 {part}")
        self.pending[name] = (part, size, digest)
        return part

    def verify(self):
        for name, (part, size, digest) in self.pending.items():
            if not matches(part, size, digest):
                raise ValueError(f"SHA-256 校验失败 {name}")

    def publish(self):
        if not self.pending:
            return []
        # Keep old versions until every rename succeeds, including on Windows.
        backup = Path(tempfile.mkdtemp(dir=self.stage))
        installed = []
        try:
            for name, (part, _, _) in self.pending.items():
                target = self.directory / name
                old = backup / name
                if target.exists():
                    os.replace(target, old)
                installed.append((target, part, old))
                os.replace(part, target)
        except BaseException:
            # If recovery itself fails, leave the backup for manual recovery.
            for target, part, old in reversed(installed):
                if target.exists():
                    os.replace(target, part)
                if old.exists():
                    os.replace(old, target)
            backup.rmdir()
            raise
        shutil.rmtree(backup)
        return list(self.pending)


def resolve_remote(directory):
    if directory != "auto":
        return Path(directory).expanduser()
    result = subprocess.run(
        ["find", "/", "-path", "*/left4dead2/addons", "-print", "-quit"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
    )
    if not result.stdout.strip():
        raise FileNotFoundError("找不到 left4dead2/addons，请指定 remote_addons_dir")
    return Path(result.stdout.strip())


def receive(part, offset, remaining):
    # Read exactly one file so the next line on the SSH stream is a command again.
    with part.open("ab" if offset else "wb") as stream:
        if stream.tell() != offset:
            raise ValueError("远端续传偏移已改变")
        while remaining:
            data = sys.stdin.buffer.read(min(remaining, 1024 * 1024))
            if not data:
                raise EOFError("上传中断，保留断点")
            stream.write(data)
            remaining -= len(data)


def srcds_pid(shell_pid):
    # Follow only the process tree of the selected tmux pane.
    process = Path("/proc") / shell_pid
    try:
        if (process / "comm").read_text().strip() == "srcds_linux":
            return shell_pid
        children = (process / "task" / shell_pid / "children").read_text().split()
    except FileNotFoundError:
        return None
    for child in children:
        pid = srcds_pid(child)
        if pid:
            return pid
    return None


def restart_server(addons):
    panes = subprocess.check_output([
        "tmux", "list-panes", "-t", "l4d2", "-F",
        "#{pane_id}|#{pane_pid}|#{pane_current_path}|#{pane_current_command}",
    ], text=True).splitlines()
    if len(panes) != 1:
        raise RuntimeError("请检查 l4d2 会话的活动窗口，需要唯一的服务窗格")
    pane, shell, cwd, command = panes[0].split("|", 3)
    directory = Path(cwd)
    scripts = [directory / "start.sh", directory.parent / "start.sh"]
    script = next((p for p in scripts if p.is_file() and os.access(p, os.X_OK)), None)
    if script is None:
        raise FileNotFoundError("当前目录或上级目录缺少可执行的 start.sh")
    live = directory / "left4dead2" / "addons"
    if live.exists() and live.resolve() != addons:
        raise RuntimeError("服务加载的 addons 与部署目录不一致")
    old = srcds_pid(shell)
    if old:
        subprocess.run(["tmux", "send-keys", "-t", pane, "C-c"], check=True)
        for _ in range(40):
            time.sleep(0.25)
            if not srcds_pid(shell):
                break
        else:
            raise RuntimeError("原服务未退出")
        time.sleep(1)
    elif command not in {"sh", "bash", "fish", "zsh", "dash"}:
        raise RuntimeError("窗格中有其他进程，请检查 l4d2 会话")
    launch = "cd " + shlex.quote(str(script.parent)) + " && ./start.sh"
    subprocess.run(["tmux", "send-keys", "-t", pane, "-l", "--", launch], check=True)
    subprocess.run(["tmux", "send-keys", "-t", pane, "Enter"], check=True)
    for _ in range(30):
        time.sleep(1)
        pid = srcds_pid(shell)
        if pid and pid != old:
            time.sleep(2)
            if srcds_pid(shell) == pid:
                return pid
    raise RuntimeError("未确认新 srcds_linux 进程，请检查 tmux 控制台")


def serve(directory):
    import fcntl  # The server runs Linux. Local clients need only the standard library.

    store = Addons(resolve_remote(directory))
    with (store.stage / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        print(json.dumps({"directory": str(store.directory), "zstd": supports_zstd()}), flush=True)
        for line in sys.stdin.buffer:
            command, *args = json.loads(line)
            if command == "prepare":
                part = store.prepare(*args)
                result = str(part) if part else None
            elif command == "offset":
                part, size, _ = store.pending[args[0]]
                offset = part.stat().st_size if part.exists() else 0
                result = [offset, sha256(part)] if 0 < offset <= size else [0, None]
            elif command == "receive":
                name, offset = args
                part, size, _ = store.pending[name]
                receive(part, offset, size - offset)
                result = True
            elif command == "verify":
                store.verify()
                result = True
            elif command == "publish":
                marker = store.stage / ".restart-pending"
                restart = args[0]
                if restart and store.pending:
                    marker.touch()
                changed = store.publish()
                pid = None
                if restart and marker.exists():
                    pid = restart_server(store.directory)
                    marker.unlink()
                result = {"remote_changed": changed, "restarted_pid": pid}
            else:
                raise ValueError(f"未知操作 {command}")
            print(json.dumps(result), flush=True)


if __name__ == "__main__":
    serve(sys.argv[1])
