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
MISSING_ETAG                 = "missing"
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


def quarantine_corrupt_file(path: Path, *, suffix: str | None = None) -> Path | None:
    """把读不懂的文件改名留底，返回留底后的路径；文件此时已不存在则返回 ``None``。

    留底名是原文件名加 ``suffix``，默认 ``.corrupt-<纳秒时间戳>``，每次都不重名；传入固定后缀时
    同名的旧留底文件会被覆盖。改名本身失败（权限等）的错误原样抛出，由调用方决定怎么处理。
    """

    target = path.with_name(
        path.name + (f".corrupt-{time.time_ns()}" if suffix is None else suffix)
    )
    try:
        os.replace(path, target)
    except FileNotFoundError:
        return None
    return target


class AtomicJsonStore:
    """带有效备份恢复的原子 JSON 读写器。

    备份文件 ``<name>.bak`` 的含义取决于写入方用哪个方法：``write`` 留下的是上一代内容，
    ``write_with_backup`` 留下的是和主文件同一代的内容。主文件损坏时 ``read`` 一律退回备份，
    退回到哪一代由写入方选的方法决定。
    """

    def __init__(self, path: Path) -> None:
        self.path        = Path(path)
        self.backup_path = self.path.with_name(f"{self.path.name}.bak")

    @staticmethod
    def _decode(payload: bytes) -> Any:
        return json.loads(payload.decode("utf-8"))

    @staticmethod
    def _encode(value: Any) -> bytes:
        return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")

    def _read_payload_unlocked(self) -> bytes | None:
        try:
            return self.path.read_bytes()
        except FileNotFoundError:
            return None

    def read(self, default: T, *, raise_on_error: bool = False) -> T | Any:
        """读取 JSON；主文件损坏时用备份恢复（备份是哪一代见类说明），严格模式下直接抛错。"""

        with keyed_path_lock(self.path):
            payload = self._read_payload_unlocked()
            if payload is None:
                return default
            try:
                return self._decode(payload)
            except (UnicodeDecodeError, json.JSONDecodeError) as primary_error:
                if raise_on_error:
                    # Security-sensitive callers use strict reads so a stale backup
                    # cannot silently roll back a newer authorization decision.
                    raise primary_error from None
                try:
                    backup_payload = self.backup_path.read_bytes()
                    recovered      = self._decode(backup_payload)
                except (FileNotFoundError, UnicodeDecodeError, json.JSONDecodeError):
                    return default
                atomic_write_bytes(self.path, backup_payload)
                return recovered

    def read_shared(self, default: T) -> T:
        """写回共享集合前先读取主文件或其备份，保留其他所有者的数据。"""

        with keyed_path_lock(self.path):
            failure: ValueError | None = None
            for path in (self.path, self.backup_path):
                try:
                    payload = path.read_bytes()
                    value   = self._decode(payload)
                    if not isinstance(value, type(default)):
                        raise ValueError(f"invalid collection in {path.name}")
                except FileNotFoundError:
                    continue
                except ValueError as exc:
                    failure = exc
                    continue
                if path == self.backup_path:
                    atomic_write_bytes(self.path, payload)
                return value
            if failure is not None:
                raise failure
            return default

    def write(self, value: Any) -> None:
        """写入新值前，把仍可解析的旧内容保存为备份，备份因此是上一代。"""

        payload = self._encode(value)
        with keyed_path_lock(self.path):
            current = self._read_payload_unlocked()
            if current is not None:
                try:
                    self._decode(current)
                except (UnicodeDecodeError, json.JSONDecodeError):
                    pass
                else:
                    atomic_write_bytes(self.backup_path, current)
            atomic_write_bytes(self.path, payload)

    def write_with_backup(self, value: Any) -> None:
        """原子写入新值，并让备份成为它的同代副本；备份写入失败时回滚主文件。"""

        payload = self._encode(value)
        with keyed_path_lock(self.path):
            previous_primary = self._read_payload_unlocked()
            atomic_write_bytes(self.path, payload)
            try:
                atomic_write_bytes(self.backup_path, payload)
            except BaseException:
                try:
                    if previous_primary is None:
                        self.path.unlink(missing_ok=True)
                    else:
                        atomic_write_bytes(self.path, previous_primary)
                except OSError:
                    pass
                raise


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

    def __post_init__(self) -> None:
        if self.max_entries <= 0 or self.max_bytes <= 0 or self.ttl_seconds <= 0:
            raise ValueError("file cache limits must be positive")


class BoundedFileCache:
    """每次操作持有进程内路径锁并扫描专属目录，确保跨实例的 TTL、LRU 和字节预算以磁盘为准。条目很多时可主动调用 prune。"""

    def __init__(self, directory: Path, limits: FileCacheLimits) -> None:
        self.directory  = Path(directory)
        self.limits     = limits
        self._lock_path = self.directory / ".budget.lock"

    @staticmethod
    def _validate_name(name: str) -> str:
        if not isinstance(name, str) or _SAFE_NAME.fullmatch(name) is None:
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

    def _store_unlocked(self, path: Path, payload: bytes, now: float) -> Path | None:
        """写入并刷新访问时间，随后按容量淘汰；被淘汰时返回 None。"""

        atomic_write_bytes(path, payload)
        os.utime(path, (now, now))
        self._prune_unlocked(now=now, protect=path)
        return path if path.is_file() else None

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
            stored = self._store_unlocked(path, payload, now)
        return stored, stored is not None

    def prune(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        with keyed_path_lock(self._lock_path):
            self._prune_unlocked(now=time.time())
