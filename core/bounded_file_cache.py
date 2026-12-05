# 有界文件缓存：原子落盘配合过期时间、最近访问顺序和字节容量。
from __future__ import annotations

import os
import re
import stat
import time
from dataclasses import dataclass
from pathlib import Path

from .atomic_store import atomic_write_bytes, keyed_path_lock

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
