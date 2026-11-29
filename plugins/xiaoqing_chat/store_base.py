"""按数据目录绑定、带防抖落盘的存储基类。"""

from __future__ import annotations

import asyncio
import math
from abc import ABC, abstractmethod
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Any, Generic, TypeVar

from core.atomic_store import AtomicJsonStore, keyed_path_lock
from core.plugin_base import load_json, write_json

T = TypeVar("T")


def coerce_int(value: Any, *, default: int, minimum: int | None = None) -> int:
    """读取 JSON 整数；布尔值和畸形值回退，必要时执行下界约束。"""

    if isinstance(value, bool):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, parsed) if minimum is not None else parsed


def coerce_optional_int(value: Any) -> int | None:
    """读取可空 JSON 整数；``null``、布尔值和畸形值均返回空。"""

    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def coerce_finite_float(
    value: Any,
    *,
    default: float,
    minimum: float | None = None,
) -> float:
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

    @staticmethod
    def _load_json(path: Path, default: Any = None) -> Any:
        """通过 core 原子存储协议读取 JSON，主文件损坏时恢复备份。"""
        return load_json(path, default)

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
        from .memory.person_profile import get_profile_generation

        return get_profile_generation(self._data_dir, chat_id) if self._data_dir else ""

    @contextmanager
    def generation_guard(self, chat_id: str, expected: str) -> Iterator[bool]:
        """让后台写入与会话重置共享版本检查和互斥锁。"""
        from .memory.person_profile import profile_generation_path

        if self._data_dir is None:
            yield True
            return
        with keyed_path_lock(profile_generation_path(self._data_dir, chat_id)):
            yield self.generation(chat_id) == expected

    def _load_json_from_path_parts(self, *parts: str, default: Any = None) -> Any:
        path = self._resolve_path(*parts)
        if not path:
            return default
        return self._load_json(path, default=default)

    def _load_shared(self, *parts: str) -> dict[str, Any]:
        path = self._resolve_path(*parts)
        return AtomicJsonStore(path).read_shared({}) if path else {}

    def _save_json(
        self, path: Path, data: Any, ensure_parent: bool = True, *, scrub_backup: bool = False
    ) -> bool:
        """
        安全地保存 JSON 文件。

        Args:
            path: 文件路径
            data: 要保存的数据
            ensure_parent: 是否确保父目录存在
            scrub_backup: 备份也写成这一份。几个会话共用的文件在重置一个会话时这样写，
                删掉的内容不留在上一代的 ``.bak`` 里；这种写入写不成时抛出 ``OSError``，重置不能报成功

        Returns:
            是否保存成功
        """
        try:
            if ensure_parent:
                path.parent.mkdir(parents=True, exist_ok=True)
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
        return self._save_json(path, data, ensure_parent=True, scrub_backup=scrub_backup)


class AsyncKeyedStore(StoreBase, Generic[T], ABC):
    """统一把按会话键读写的同步存储桥接到异步调用方。"""

    @abstractmethod
    def get(self, event_chat_id: str) -> T:
        """同步读取一个会话状态。"""

    @abstractmethod
    def clear(self, event_chat_id: str) -> None:
        """同步清除一个会话状态。"""

    async def get_async(self, chat_id: str) -> T:
        return await asyncio.to_thread(self.get, chat_id)
