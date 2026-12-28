"""One private checkpoint per installation. No prompts, patches or raw API data."""

import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path


class StorageError(Exception):
    pass


class Store:
    def __init__(self, root=None):
        self.root = root if root is not None else Path.home() / ".openreset"

    def _prepare(self):
        if self.root.is_symlink():
            raise StorageError("OpenReset 状态目录不能是符号链接。")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name != "nt" and self.root.stat().st_mode & 0o077:
            raise StorageError("请将 OpenReset 状态目录设为仅当前用户可访问。")
        ignore = self.root / ".gitignore"
        if not ignore.exists():
            ignore.write_text("*\n", encoding="utf-8")

    def read(self, name):
        path = self.root / name
        if self.root.is_symlink() or path.is_symlink():
            raise StorageError("请检查 OpenReset 状态文件的路径。")
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        try:
            if name == ".env":
                prefix, text = text.split("=", 1)
                if prefix != "OPENRESET_DEFAULTS":
                    raise ValueError
            value = json.loads(text)
            if not isinstance(value, dict):
                raise ValueError
            return value
        except (ValueError, RecursionError):
            raise StorageError("OpenReset 的本地记录无法读取，请检查后再继续。") from None

    def write(self, name, value):
        self._prepare()
        content = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        if name == ".env":
            content = "OPENRESET_DEFAULTS=" + content
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.root,
                                         delete=False) as stream:
            temp = Path(stream.name)
            stream.write(content + "\n")
        try:
            os.replace(temp, self.root / name)
        finally:
            temp.unlink(missing_ok=True)

    @contextmanager
    def exclusive(self):
        """Advisory lock released by the OS even after a local crash."""
        self._prepare()
        with (self.root / "dispatch.lock").open("a+b") as lock:
            try:
                if os.name == "nt":
                    import msvcrt
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise StorageError("已有批次运行中，请查看进度或暂停，避免重复消耗。") from None
            yield
