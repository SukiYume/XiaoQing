"""按数据目录绑定、带防抖落盘的存储基类。"""

from __future__ import annotations

import math
import time
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Any

from core.sdk.plugin_base import load_json, write_json
from core.shared.atomic_store import AtomicJsonStore, atomic_write_text, keyed_path_lock


def coerce_int(value: Any, *, default: int, minimum: int | None = None) -> int:
    """读取 JSON 整数；布尔值和畸形值回退，必要时执行下界约束。"""

    if isinstance(value, bool):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, parsed) if minimum is not None else parsed


def coerce_finite_float(value: Any, *, default: float, minimum: float | None = None) -> float:
    """读取有限 JSON 浮点数；拒绝布尔值、非数和无穷值。"""

    if isinstance(value, bool):
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed) or (minimum is not None and parsed < minimum):
        return default
    return parsed


def coerce_json_bool(value: Any, *, default: bool) -> bool:
    """只接受真正的 JSON 布尔值，避免字符串 ``"false"`` 被当成真。"""

    return value if isinstance(value, bool) else default


class LockedDirtyStateMixin:
    """为带同步锁和 ``_dirty`` 标志的存储提供唯一的线程安全读取实现。"""

    _lock : AbstractContextManager[Any]
    _dirty: bool

    def is_dirty(self) -> bool:
        with self._lock:
            return bool(self._dirty)


def delete_json_artifacts(path: Path) -> None:
    """删除一个原子 JSON 存储的主文件和备份文件。

    重置会话属于数据清除操作；只删主文件会让旧内容继续留在 ``.bak`` 中，
    甚至可能在后续恢复流程中重新出现。两个文件都尝试删除后再报告首个错误，避免
    因主文件删除失败而跳过备份清理。
    """
    store                       = AtomicJsonStore(path)
    first_error: OSError | None = None
    with keyed_path_lock(path):
        for candidate in (store.path, store.backup_path):
            try:
                candidate.unlink()
            except FileNotFoundError:
                continue
            except OSError as exc:
                if first_error is None:
                    first_error = exc
    if first_error is not None:
        raise first_error


class StoreBase:
    """
    存储基类，提供通用的数据目录绑定和文件操作方法。

    按会话存 JSON 的存储继承它；``ActionHistoryStore`` 和向量库 ``MemoryDB`` 各有自己的落盘方式。
    """

    def __init__(self) -> None:
        self._data_dir: Path | None = None

    def bind(self, data_dir: Path) -> None:
        """
        绑定数据目录；目录变了就先让子类丢掉旧目录的内存缓存，重复绑定同一目录不动缓存。

        Args:
            data_dir: 数据目录路径
        """
        if data_dir != self._data_dir:
            self._drop_cache()
        self._data_dir = data_dir

    def _drop_cache(self) -> None:
        """数据目录变化时丢弃内存缓存；带缓存的子类覆盖它，默认没有缓存。"""

    def _resolve_path(self, *parts: str) -> Path | None:
        """
        解析路径，但不确保目录存在。

        Args:
            *parts: 路径的各个部分

        Returns:
            完整路径，如果未绑定则返回 None
        """
        if not self._data_dir:
            return None
        return self._data_dir.joinpath(*parts)

    def generation(self, chat_id: str) -> str:
        return get_profile_generation(self._data_dir, chat_id) if self._data_dir else ""

    @contextmanager
    def generation_guard(self, chat_id: str, expected: str) -> Iterator[bool]:
        """让后台写入与会话重置共享版本检查和互斥锁。"""
        if self._data_dir is None:
            yield True
            return
        with keyed_path_lock(profile_generation_path(self._data_dir, chat_id)):
            yield self.generation(chat_id) == expected

    def _load_json_from_path_parts(self, *parts: str, default: Any = None) -> Any:
        path = self._resolve_path(*parts)
        if not path:
            return default
        return load_json(path, default=default)

    def _load_shared(self, *parts: str) -> dict[str, Any]:
        path = self._resolve_path(*parts)
        return AtomicJsonStore(path).read_shared({}) if path else {}

    def _save_json(self, path: Path, data: Any, *, scrub_backup: bool = False) -> bool:
        """写入 JSON。重置时同步覆盖备份，并向调用方报告写入失败。"""
        try:
            if scrub_backup:
                AtomicJsonStore(path).write_with_backup(data)
            else:
                write_json(path, data)
            return True
        except OSError:
            if scrub_backup:
                raise
            return False

    def _save_json_to_path_parts(self, *parts: str, data: Any, scrub_backup: bool = False) -> bool:
        path = self._resolve_path(*parts)
        if not path:
            return False
        return self._save_json(path, data, scrub_backup=scrub_backup)


def _profile_dir(data_dir: Path, chat_id: str) -> Path:
    safe_chat_id = (chat_id or "").strip() or "default"
    return data_dir / "person_profiles" / safe_chat_id


def _resolved_path(path: Path) -> Path:
    """Windows 并发创建目录时，resolve 可给同一盘符或 UNC 路径返回长路径前缀。"""
    resolved = path.resolve()
    drive    = resolved.drive
    if drive.startswith("\\\\?\\UNC\\"):
        return Path("\\\\" + str(resolved)[8:])
    if drive.startswith("\\\\?\\") and len(drive) == 6 and drive[-1] == ":":
        return Path(str(resolved)[4:])
    return resolved


def profile_generation_path(data_dir: Path, chat_id: str) -> Path:
    """代际标记用于标识当前有效的会话。"""
    root   = _resolved_path(data_dir / "person_profiles")
    target = _resolved_path(_profile_dir(data_dir, chat_id) / ".generation")
    if not target.is_relative_to(root):
        raise ValueError("invalid profile chat_id")
    return target


def get_profile_generation(data_dir: Path, chat_id: str) -> str:
    try:
        return profile_generation_path(data_dir, chat_id).read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def session_is_current(data_dir: Path, chat_id: str, expected: str | None) -> bool:
    """会话自 ``expected`` 记下以来没有被重置；``expected`` 为 ``None`` 表示没记过代际，不核对。"""
    return expected is None or get_profile_generation(data_dir, chat_id) == expected


def reset_generation(data_dir: Path, chat_id: str) -> None:
    """生成新的会话标记，供在途任务核对。"""
    generation_path = profile_generation_path(data_dir, chat_id)
    with keyed_path_lock(generation_path):
        atomic_write_text(generation_path, str(time.time_ns()))
