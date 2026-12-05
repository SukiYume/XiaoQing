"""会话的重置代际标记：重置时更新，后台任务在远程调用前记下、提交前核对，旧结果不会写回。

标记保存在 ``person_profiles/<会话>/.generation``，后台任务在写入前核对它。``clear_legacy_files`` 删掉
会话在停用功能的旧文件里留下的内容，这些文件没有别的代码读写。
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

from core.atomic_store import AtomicJsonStore, atomic_write_text, keyed_path_lock

from ..store_base import delete_json_artifacts
from .memory_db import MemoryDB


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
    """代际标记与旧人物资料共用会话路径锁。"""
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


def historical_review_note(data_dir: Path, chat_id: str) -> str:
    """沿用管理员已写入的策略备注；只读主文件及其备份。"""
    policy = AtomicJsonStore(data_dir / "review_sessions" / "policies" / f"{chat_id}.json")
    with keyed_path_lock(policy.path):
        for candidate in (policy.path, policy.backup_path):
            try:
                value = json.loads(candidate.read_text(encoding="utf-8"))
            except (FileNotFoundError, UnicodeError, ValueError):
                continue
            if isinstance(value, dict) and isinstance(note := value.get("strategy_note", ""), str):
                return f"运营/反思策略：\n- 策略备注：{note.strip()}\n" if note.strip() else ""
    return ""


def _clear_historical_reviews(data_dir: Path, chat_id: str) -> None:
    sessions = AtomicJsonStore(data_dir / "review_sessions" / "sessions.json")
    with keyed_path_lock(sessions.path):
        if not (sessions.path.exists() or sessions.backup_path.exists()):
            return
        state: dict[str, Any] = sessions.read_shared({})
        active, closed = state.get("active", {}), state.get("last_closed", {})
        if not isinstance(active, dict) or not isinstance(closed, dict):
            raise ValueError("审查会话文件结构无效")
        state["active"] = {
            key: value
            for key, value in active.items()
            if not isinstance(value, dict) or value.get("chat_id") != chat_id
        }
        state["last_closed"] = {
            key: value for key, value in closed.items() if not key.startswith(f"{chat_id}:")
        }
        sessions.write_with_backup(state)


def clear_legacy_files(data_dir: Path, chat_id: str) -> None:
    """删掉这个会话的旧人物资料、话题摘要、回想记录、规划和回复日志、事实抽取水位、未完话头和自我陈述，
    连同备份。

    人物资料目录里只留代际标记。``life/self_timeline.json`` 由各会话共用，按产生它的会话（``chat_id``）
    去掉条目，别的会话能看到的也去掉；主文件和备份都读不出时抛出 ``ValueError``，放在最后处理，
    不耽误前面的删除。
    """

    generation_path = profile_generation_path(data_dir, chat_id)
    with keyed_path_lock(generation_path):
        for path in generation_path.parent.iterdir():
            if path != generation_path and path.is_file():
                path.unlink()
    # 事实抽取水位的文件名是会话 ID 的摘要
    digest = hashlib.sha256(chat_id.encode("utf-8")).hexdigest()
    for path in (
        data_dir / "review_sessions" / "policies" / f"{chat_id}.json",
        data_dir / "action_history" / f"{chat_id}.json",
        data_dir / "pfc_state" / f"{chat_id}.json",
        data_dir / "goal_state" / f"{chat_id}.json",
        data_dir / "heartflow" / f"{chat_id}.json",
        data_dir / "hippo_memorizer" / f"{chat_id}.json",
        data_dir / "thinking_back" / f"{chat_id}.jsonl",
        data_dir / "plan_reply_log" / f"{chat_id}.jsonl",
        data_dir / "fact_extraction" / f"{digest}.json",
        data_dir / "life" / "open_loops" / f"{chat_id}.json",
    ):
        delete_json_artifacts(path)
    _clear_historical_reviews(data_dir, chat_id)
    timeline = AtomicJsonStore(data_dir / "life" / "self_timeline.json")
    if timeline.path.exists() or timeline.backup_path.exists():
        entries: list[Any] = timeline.read_shared([])
        timeline.write_with_backup(
            [
                entry
                for entry in entries
                if not isinstance(entry, dict) or entry.get("chat_id") != chat_id
            ]
        )
