"""会话的重置代际标记：重置时更新，后台任务在远程调用前记下、提交前核对，旧结果不会写回。

标记保存在 ``person_profiles/<会话>/.generation``，后台任务在写入前核对它。
"""

from __future__ import annotations

import time
from pathlib import Path

from core.atomic_store import atomic_write_text, keyed_path_lock

from .memory_db import MemoryDB


def _profile_dir(data_dir: Path, chat_id: str) -> Path:
    safe_chat_id = (chat_id or "").strip() or "default"
    return data_dir / "person_profiles" / safe_chat_id


def profile_generation_path(data_dir: Path, chat_id: str) -> Path:
    """代际标记与旧人物资料共用会话路径锁。"""
    root   = (data_dir / "person_profiles").resolve()
    target = (_profile_dir(data_dir, chat_id) / ".generation").resolve()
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


def clear_profiles_and_memory(data_dir: Path, chat_id: str, memory_db: MemoryDB | None) -> None:
    """更新会话代际并清除属于它的向量文档；主备两份都完成才返回。"""
    generation_path = profile_generation_path(data_dir, chat_id)
    with keyed_path_lock(generation_path):
        atomic_write_text(generation_path, str(time.time_ns()))
        if memory_db is not None:
            removed = memory_db.delete_chat(chat_id)
            docs    = data_dir / "vdb" / "memory.docs.json"
            if (
                removed
                or memory_db.is_dirty()
                or docs.is_file()
                or docs.with_suffix(".json.bak").is_file()
            ):
                memory_db.save(scrub_backup=True)
