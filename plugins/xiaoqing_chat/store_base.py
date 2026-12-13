"""按数据目录绑定、带防抖落盘的存储基类。"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from core.sdk.plugin_base import load_json, write_json
from core.shared.atomic_store import atomic_write_text, keyed_path_lock


class StoreBase:
    """
    存储基类，提供通用的数据目录绑定和文件操作方法。

    按会话存 JSON 的存储继承它。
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

    def _load_json_from_path_parts(self, *parts: str, default: Any) -> Any:
        path = self._resolve_path(*parts)
        return load_json(path, default) if path else default

    def _save_json(self, path: Path, data: Any) -> bool:
        """写入 JSON，成功返回 True；写盘失败返回 False，由调用方决定怎么办。"""
        try:
            write_json(path, data)
        except OSError:
            return False
        return True

    def _write_json_parts(self, *parts: str, data: Any) -> None:
        """写入数据目录下的 JSON；写盘失败时抛出。没绑定数据目录时什么也不写。"""

        path = self._resolve_path(*parts)
        if path:
            write_json(path, data)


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
    safe_chat_id = (chat_id or "").strip() or "default"
    root         = _resolved_path(data_dir / "person_profiles")
    target       = _resolved_path(data_dir / "person_profiles" / safe_chat_id / ".generation")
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
