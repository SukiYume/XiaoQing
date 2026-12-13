"""Core 与插件共用的崩溃安全本地持久化原语。"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

T                            = TypeVar("T")
_ATOMIC_REPLACE_RETRY_DELAYS = (0.01, 0.02, 0.04, 0.08)


@dataclass
class _LockEntry:
    lock : threading.RLock
    users: int = 0


_POOL_GUARD                         = threading.RLock()
_PATH_LOCKS: dict[Path, _LockEntry] = {}


@contextmanager
def keyed_path_lock(path: Path) -> Iterator[None]:
    """锁定规范化路径，并在最后一个使用者退出后回收锁条目。"""

    key = path.expanduser().resolve(strict=False)
    with _POOL_GUARD:
        entry = _PATH_LOCKS.get(key)
        if entry is None:
            entry            = _LockEntry(threading.RLock())
            _PATH_LOCKS[key] = entry
        entry.users += 1
    try:
        with entry.lock:
            yield
    finally:
        with _POOL_GUARD:
            entry.users -= 1
            if entry.users == 0:
                _PATH_LOCKS.pop(key, None)


def atomic_write_bytes(path: Path, payload: bytes) -> None:
    """通过同目录临时文件、fsync 和原子替换写入字节。"""

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        # Windows 的杀毒软件或索引器可能短暂占用刚关闭的目标文件。只对
        # PermissionError 做有限退避；其他写盘错误仍立即暴露给调用方。
        for delay in _ATOMIC_REPLACE_RETRY_DELAYS:
            try:
                os.replace(temp_name, path)
                break
            except PermissionError:
                time.sleep(delay)
        else:
            os.replace(temp_name, path)
        # POSIX 下还需 fsync 目录，保证重命名本身也已落盘。
        if os.name != "nt":
            directory_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    except BaseException:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass
        raise


def atomic_write_text(path: Path, payload: str) -> None:
    atomic_write_bytes(path, payload.encode("utf-8"))


def load_json(path: Path, default: T) -> T:
    """读取 JSON 文件；文件不存在时返回 ``default``，内容损坏时照常抛错。

    读和写共用一把按路径的锁：Windows 上替换一个正被打开的文件会失败。
    """

    with keyed_path_lock(path):
        try:
            value: T = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return default
    return value


def write_json(path: Path, value: Any) -> None:
    """原子写入 JSON 文件：中途失败时旧文件保持原样。"""

    payload = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)
    with keyed_path_lock(path):
        atomic_write_text(path, payload)


def protect_directory(directory: Path) -> None:
    """收紧目录权限：POSIX 0700；Windows 去掉继承、只给当前用户完全控制。"""

    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name == "nt":
        identity = subprocess.check_output(["whoami"], text=True).strip()  # noqa: S607
        subprocess.run(  # noqa: S603
            ["icacls", str(directory), "/inheritance:r", "/grant:r", f"{identity}:(OI)(CI)F"],  # noqa: S607
            check  = True,
            stdout = subprocess.DEVNULL,
            stderr = subprocess.DEVNULL,
        )
    else:
        directory.chmod(0o700)


def write_private_json(path: Path, value: dict[str, Any]) -> None:
    """把凭据 JSON 原子写到目标文件。

    写入走 ``atomic_write_bytes``：同目录临时文件由 ``mkstemp`` 以 0600 创建，落盘后原子替换，
    替换完的目标文件也是 0600。
    """

    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    atomic_write_bytes(path, json.dumps(value, ensure_ascii=False).encode("utf-8"))


# 有界文件缓存：原子落盘配合过期时间、最近访问顺序和字节容量。


_SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")


@dataclass(frozen=True, slots=True)
class FileCacheLimits:
    max_entries: int
    max_bytes  : int
    ttl_seconds: float


class BoundedFileCache:
    """每次操作持有进程内路径锁并扫描专属目录，确保跨实例的 TTL、LRU 和字节预算以磁盘为准。条目很多时可主动调用 prune。"""

    def __init__(self, directory: Path, limits: FileCacheLimits) -> None:
        self.directory  = Path(directory)
        self.limits     = limits
        self._lock_path = self.directory / ".budget.lock"

    @staticmethod
    def _validate_name(name: str) -> str:
        if _SAFE_NAME.fullmatch(name) is None:
            raise ValueError("unsafe cache filename")
        return name

    def _entries_unlocked(self) -> list[tuple[Path, os.stat_result]]:
        """列出缓存目录中的普通文件，跳过隐藏文件（锁文件）和符号链接。"""

        entries: list[tuple[Path, os.stat_result]] = []
        try:
            children = list(self.directory.iterdir())
        except FileNotFoundError:
            return entries
        for path in children:
            if path.name.startswith("."):
                continue
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISREG(info.st_mode):
                entries.append((path, info))
        return entries

    def _prune_unlocked(self, *, now: float, protect: Path | None = None) -> None:
        """先删过期条目，再按最旧优先淘汰到条目数和字节数都达标；protect 永不淘汰。"""

        retained: list[tuple[Path, os.stat_result]] = []
        for path, info in self._entries_unlocked():
            if path != protect and now - info.st_mtime > self.limits.ttl_seconds:
                path.unlink(missing_ok=True)
            else:
                retained.append((path, info))

        total_bytes = sum(info.st_size for _, info in retained)
        count       = len(retained)
        for path, info in sorted(retained, key=lambda item: (item[1].st_mtime_ns, item[0].name)):
            if count <= self.limits.max_entries and total_bytes <= self.limits.max_bytes:
                break
            if path != protect:
                path.unlink(missing_ok=True)
                total_bytes -= info.st_size
                count -= 1

    def get_any(self, names: tuple[str, ...]) -> Path | None:
        validated = tuple(self._validate_name(name) for name in names)
        self.directory.mkdir(parents=True, exist_ok=True)
        with keyed_path_lock(self._lock_path):
            now = time.time()
            self._prune_unlocked(now=now)
            for name in validated:
                path = self.directory / name
                if path.is_symlink() or not path.is_file():
                    continue
                os.utime(path, (now, now))
                return path
        return None

    def _prepare(self, name: str, payload: bytes) -> Path | None:
        """校验文件名并确保目录存在；超过总容量的单条内容直接拒绝缓存。"""

        validated = self._validate_name(name)
        if len(payload) > self.limits.max_bytes:
            return None
        self.directory.mkdir(parents=True, exist_ok=True)
        return self.directory / validated

    def _store_unlocked(self, path: Path, payload: bytes, now: float) -> Path:
        """写入并刷新访问时间，随后按容量淘汰其他条目。"""

        atomic_write_bytes(path, payload)
        os.utime(path, (now, now))
        self._prune_unlocked(now=now, protect=path)
        return path

    def put(self, name: str, payload: bytes) -> Path | None:
        path = self._prepare(name, payload)
        if path is None:
            return None
        with keyed_path_lock(self._lock_path):
            return self._store_unlocked(path, payload, time.time())

    def put_if_absent(self, name: str, payload: bytes) -> tuple[Path | None, bool]:
        """原子写入按内容寻址的缓存条目，返回本次是否新增。"""

        path = self._prepare(name, payload)
        if path is None:
            return None, False
        with keyed_path_lock(self._lock_path):
            now = time.time()
            # 已存在的内容寻址条目只刷新访问时间，不重写文件。
            if not path.is_symlink() and path.is_file():
                os.utime(path, (now, now))
                self._prune_unlocked(now=now, protect=path)
                return path, False
            return self._store_unlocked(path, payload, now), True

    def prune(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        with keyed_path_lock(self._lock_path):
            self._prune_unlocked(now=time.time())
