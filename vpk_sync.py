"""Upload complete VPKs while the next Workshop item downloads."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import shlex
import shutil
import subprocess

from vpk_store import Addons, matches, sha256, supports_zstd


def local_path(value):
    path = Path(os.path.expandvars(value)).expanduser()
    if path.is_absolute():
        return path
    windows = PureWindowsPath(value)
    if windows.is_absolute() and windows.drive.endswith(":"):
        return Path("/mnt", windows.drive[0].lower(), *windows.parts[1:])
    raise ValueError(f"请输入本地 addons 的绝对路径 {value}")


class Remote:
    def __init__(self, server):
        self.target = f"{server.get('username', 'root')}@{server['host']}"
        key = os.path.expandvars(server.get("ssh_key_path", "~/.ssh/id_ed25519"))
        self.ssh = [
            "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=12",
            "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3",
            "-p", str(server.get("port", 22)), "-i", str(Path(key).expanduser()),
        ]
        # Only the small standalone file store runs on the server.
        script = Path(__file__).with_name("vpk_store.py").read_text(encoding="utf-8")
        command = shlex.join(["python3", "-u", "-c", script, server["remote_addons_dir"]])
        self.process = subprocess.Popen(
            [*self.ssh, "-C", self.target, command], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        )
        try:
            info = self.reply()
            self.directory = info["directory"]
            self.rsync = info["zstd"] and supports_zstd()
        except BaseException:
            self.close()
            raise

    def close(self):
        try:
            self.process.stdin.close()
        except BrokenPipeError:
            pass
        self.process.stdout.close()
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()

    def reply(self):
        line = self.process.stdout.readline()
        if not line:
            raise ConnectionError("SSH 传输中断，请检查上方远端错误后重试")
        return json.loads(line)

    def request(self, *args, source=None, remaining=0):
        stream = self.process.stdin
        stream.write((json.dumps(args) + "\n").encode())
        while remaining:
            data = source.read(min(remaining, 1024 * 1024))
            if not data:
                self.process.stdin.close()
                raise OSError("本地文件在上传时被截断")
            stream.write(data)
            remaining -= len(data)
        stream.flush()
        return self.reply()

    def put(self, source, name, size, digest):
        part = self.request("prepare", name, size, digest)
        if part is None:
            print(f"  [远端已是最新] {name}", flush=True)
            return
        if self.rsync:
            print(f"  [rsync + Zstd 3] {name}", flush=True)
            # A relative source also works with drive-letter paths on Windows.
            subprocess.run([
                "rsync", "--protect-args", "--checksum", "--partial-dir=.partial",
                "--compress", "--compress-choice=zstd", "--compress-level=3",
                "--timeout=90", "-e", shlex.join(self.ssh), "--",
                "./" + source.name, self.target + ":" + part,
            ], cwd=source.parent, check=True)
        else:
            offset, prefix = self.request("offset", name)
            if offset and sha256(source, offset) != prefix:
                offset = 0
            print(f"  [SSH 压缩] {name}，从 {offset} 字节续传", flush=True)
            with source.open("rb") as stream:
                stream.seek(offset)
                self.request("receive", name, offset, source=stream, remaining=size - offset)


class Deployment:
    def __init__(self, args, lock_file):
        cfg = json.loads(args.config.read_text(encoding="utf-8-sig"))
        mode = args.mode or cfg.get("deploy_mode")
        if mode not in ("both", "local_only"):
            raise ValueError("请指定 --mode both 或 --mode local_only")
        self.local = Addons(local_path(cfg["local"]["local_addons_dir"]))
        self.cache = args.output_dir / ".versions"
        self.cache.mkdir(exist_ok=True)
        self.restart = args.restart
        self.lock = (self.local.stage / ".lock").open("a")
        try:
            lock_file(self.lock)
            self.remote = Remote(cfg["server"]) if mode == "both" else None
        except BaseException:
            self.lock.close()
            raise
        self.uploads = ThreadPoolExecutor(max_workers=1)
        self.jobs = []
        self.downloads = []

    def close(self):
        try:
            self.uploads.shutdown(wait=True)
            if self.remote:
                self.remote.close()
        finally:
            self.lock.close()

    def prepare(self, name, wid, detail, download):
        size = int(detail["file_size"])
        version = [wid, size, detail.get("time_updated"), detail.get("hcontent_file") or detail["file_url"]]
        key = hashlib.sha256(json.dumps(version).encode()).hexdigest()
        source = self.cache / (key + ".vpk")
        record = self.cache / (key + ".sha256")
        digest = record.read_text(encoding="ascii").strip() if record.exists() else None
        target = self.local.directory / name
        if digest and matches(target, size, digest):
            print(f"  [本地已是最新] {name}", flush=True)
            source = target
        else:
            if source.exists() and (not digest or not matches(source, size, digest)):
                source.unlink()
            if not source.exists():
                if not download(source):
                    return False
                digest = sha256(source)
                record.write_text(digest, encoding="ascii")
            self.downloads.append(source)
            part = self.local.prepare(name, size, digest)
            if part:
                shutil.copyfile(source, part)
        if self.remote:
            self.jobs.append(self.uploads.submit(self.remote.put, source, name, size, digest))
        return True

    def publish(self):
        for job in self.jobs:
            job.result()
        self.local.verify()
        if self.remote:
            self.remote.request("verify")
        local_changes = self.local.publish()
        remote = self.remote.request("publish", self.restart) if self.remote else {}
        if remote.get("restarted_pid"):
            print(f"  [服务已重启] PID {remote['restarted_pid']}", flush=True)
        for source in self.downloads:
            source.unlink(missing_ok=True)
        return {
            "local_dir": str(self.local.directory), "local_changed": local_changes,
            "remote_dir": self.remote.directory if self.remote else None,
            "remote_changed": remote.get("remote_changed", []),
            "restarted_pid": remote.get("restarted_pid"),
        }
