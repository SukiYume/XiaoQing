"""集中拥有插件级存储、会话状态、后台任务和生成配额。"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any, NamedTuple

from .config.config import XiaoQingChatConfig
from .expression.bw_expression_store import ExpressionStore
from .expression.bw_jargon_store import JargonStore
from .expression.bw_message_recorder import MessageRecorder
from .generation_limiter import GenerationLimiter
from .life.daily_life import DailyLifeStore
from .life.proactive_state import ProactiveStateStore
from .life.push_log import PushLogStore
from .media_registry import current_media_store
from .memory.memory import MemoryStore, StoredMessage


@dataclass
class ChatRuntime:
    cfg               : XiaoQingChatConfig
    compiled_ban_regex: list[re.Pattern[str]]


class CachedRuntime(NamedTuple):
    runtime : ChatRuntime
    mtime   : tuple[int, int]
    revision: int


@dataclass
class _PerChatState:
    reply_timestamps         : dict[str, list[float]] = field(default_factory=dict)
    last_reply_ts            : dict[str, float] = field(default_factory=dict)
    continuous_reply_count   : dict[str, int] = field(default_factory=dict)
    continuous_cooldown_until: dict[str, float] = field(default_factory=dict)
    stats                    : dict[str, dict[str, int]] = field(default_factory=dict)
    next_local_id            : dict[str, int] = field(default_factory=dict)
    # chat_id -> 这一轮的 ``ReplyGateDecision``（要不要回、为什么）
    reply_gate_decision: dict[str, Any] = field(default_factory=dict)
    # chat_id -> 最近一次取到的私聊对象排着的定时任务（``chat_runtime.scheduled_lines`` 的行）
    scheduled_lines: dict[str, list[str]] = field(default_factory=dict)


_MAX_BACKGROUND_TASKS = 64


class ChatRuntimeState:
    __slots__ = (
        "memory_store",
        "media_store",
        "bw_expr_store",
        "bw_recorder",
        "bw_jargon_store",
        "proactive_state",
        "daily_life",
        "push_log",
        "runtime_cache",
        "chat_locks",
        "debounce_tasks",
        "global_active_provider",
        "generation_limiter",
        "accepting_background_tasks",
        "mood",
        "_per_chat",
        "_bg_tasks",
        "_active_provider_by_chat",
    )

    def __init__(self) -> None:
        self.memory_store    = MemoryStore()
        self.media_store     = current_media_store()
        self.bw_expr_store   = ExpressionStore()
        self.bw_recorder     = MessageRecorder()
        self.bw_jargon_store = JargonStore()
        self.proactive_state = ProactiveStateStore()
        self.daily_life      = DailyLifeStore()
        self.push_log        = PushLogStore()

        # 插件目录 -> 已加载的运行配置
        self.runtime_cache: dict[str, CachedRuntime] = {}
        # chat_id -> 会话锁
        self.chat_locks: dict[str, asyncio.Lock] = {}
        # 正在等防抖的落盘任务，键是 ``task_scheduler`` 里的任务名
        self.debounce_tasks: dict[str, asyncio.Task[Any]] = {}

        self._per_chat                                      = _PerChatState()
        self._bg_tasks: dict[asyncio.Task[Any], str | None] = {}
        self.global_active_provider: str | None             = None
        self._active_provider_by_chat: dict[str, str]       = {}
        self.generation_limiter                             = GenerationLimiter()
        self.accepting_background_tasks                     = True
        # 心境属于角色本人，不属于某个会话：同一时刻她在各个群和私聊里是同一种心情。
        # 保存（心境文本，过期时间戳）。
        self.mood: tuple[str, float] = ("", 0.0)

    def get_reply_timestamps(self, chat_id: str) -> list[float]:
        return self._per_chat.reply_timestamps.get(chat_id, [])

    def set_reply_timestamps(self, chat_id: str, timestamps: list[float]) -> None:
        self._per_chat.reply_timestamps[chat_id] = timestamps

    def get_last_reply_ts(self, chat_id: str) -> float:
        return self._per_chat.last_reply_ts.get(chat_id, 0.0)

    def set_last_reply_ts(self, chat_id: str, ts: float) -> None:
        self._per_chat.last_reply_ts[chat_id] = ts

    def get_continuous_reply_count(self, chat_id: str) -> int:
        return self._per_chat.continuous_reply_count.get(chat_id, 0)

    def set_continuous_reply_count(self, chat_id: str, count: int) -> None:
        self._per_chat.continuous_reply_count[chat_id] = count

    def get_continuous_cooldown_until(self, chat_id: str) -> float:
        return self._per_chat.continuous_cooldown_until.get(chat_id, 0.0)

    def set_continuous_cooldown_until(self, chat_id: str, ts: float) -> None:
        self._per_chat.continuous_cooldown_until[chat_id] = ts

    def get_scheduled_lines(self, chat_id: str) -> list[str]:
        return self._per_chat.scheduled_lines.get(chat_id, [])

    def set_scheduled_lines(self, chat_id: str, lines: list[str]) -> None:
        self._per_chat.scheduled_lines[chat_id] = lines

    def get_stats(self, chat_id: str) -> dict[str, int]:
        return self._per_chat.stats.get(chat_id, {})

    def inc_stats(self, chat_id: str, key: str) -> None:
        stats      = self._per_chat.stats.setdefault(chat_id, {})
        stats[key] = stats.get(key, 0) + 1

    def clear_transient_chat_state(self, chat_id: str) -> None:
        """移除一次会话重置后不应继续生效的纯内存状态；心境属于角色本人，照留。"""
        pc = self._per_chat
        for values in (
            pc.reply_timestamps,
            pc.last_reply_ts,
            pc.continuous_reply_count,
            pc.continuous_cooldown_until,
            pc.next_local_id,
            pc.reply_gate_decision,
            pc.scheduled_lines,
        ):
            values.pop(chat_id, None)

    def can_add_bg_task(self, *, key: str | None = None) -> bool:
        """还在接受后台任务、没到上限；带 ``key`` 的单飞任务还要求同名的没在跑。"""
        return (
            self.accepting_background_tasks
            and len(self._bg_tasks) < _MAX_BACKGROUND_TASKS
            and (key is None or key not in self._bg_tasks.values())
        )

    def add_bg_task(self, task: asyncio.Task[Any], *, key: str | None = None) -> None:
        self._bg_tasks[task] = key

    def remove_bg_task(self, task: asyncio.Task[Any]) -> None:
        self._bg_tasks.pop(task, None)

    def background_tasks(self) -> set[asyncio.Task[Any]]:
        """后台任务快照，关闭流程据此取消和等待。"""
        return set(self._bg_tasks)

    def fetch_and_increment_local_id(self, chat_id: str) -> int:
        """原子读取并递增 local_id，返回递增前的值。"""
        n = self._per_chat.next_local_id.get(chat_id)
        if n is None:
            # 重启与闲置清理均保留历史，从已有编号继续可避免冷加载去重丢消息。
            numbers = [
                int(message.local_id[1:])
                for message in self.memory_store.get(chat_id)
                if re.fullmatch(r"m\d+", message.local_id or "")
            ]
            n = max(numbers, default=0) + 1
        self._per_chat.next_local_id[chat_id] = n + 1
        return n

    def set_reply_gate_decision(self, chat_id: str, decision: Any) -> None:
        self._per_chat.reply_gate_decision[chat_id] = decision

    def get_reply_gate_decision(self, chat_id: str) -> Any:
        return self._per_chat.reply_gate_decision.get(chat_id)

    def get_chat_provider(self, chat_id: str) -> str | None:
        return self._active_provider_by_chat.get(chat_id)

    def set_chat_provider(self, chat_id: str, name: str | None) -> None:
        if name is None:
            self._active_provider_by_chat.pop(chat_id, None)
        else:
            self._active_provider_by_chat[chat_id] = name

    def resolve_provider_name(
        self, chat_id: str | None, provider_names: list[str] | tuple[str, ...], default_name: str
    ) -> str:
        """按会话、全局、配置默认值的顺序解析服务商，并清理过期覆盖项。"""

        ordered_names = tuple(dict.fromkeys(str(name) for name in provider_names if name))
        valid_names   = set(ordered_names)
        if self.global_active_provider not in valid_names:
            self.global_active_provider = None
        for scoped_chat_id, provider_name in tuple(self._active_provider_by_chat.items()):
            if provider_name not in valid_names:
                del self._active_provider_by_chat[scoped_chat_id]

        scoped = self._active_provider_by_chat.get(chat_id) if chat_id is not None else None
        if scoped is not None:
            return scoped
        if self.global_active_provider is not None:
            return self.global_active_provider
        if default_name in valid_names:
            return default_name
        return ordered_names[0] if ordered_names else ""


@cache
def get_state() -> ChatRuntimeState:
    """本进程共用的运行时状态，第一次用到时创建。"""
    return ChatRuntimeState()


def bind_all_stores(state: ChatRuntimeState, data_dir: Path) -> None:
    """绑定所有存储模块到数据目录"""
    state.memory_store.bind_data_dir(data_dir)
    state.media_store.bind(data_dir)
    state.bw_expr_store.bind(data_dir)
    state.bw_recorder.bind(data_dir)
    state.bw_jargon_store.bind(data_dir)
    state.proactive_state.bind(data_dir)
    state.daily_life.bind(data_dir)
    state.push_log.bind(data_dir)


def bound_state(context) -> ChatRuntimeState:
    """返回运行时状态，并确保全部存储已绑定到当前插件数据目录。"""
    state = get_state()
    bind_all_stores(state, context.data_dir)
    return state


def allocate_local_id(chat_id: str) -> str:
    n = get_state().fetch_and_increment_local_id(chat_id)
    return f"m{n}"


# 回复离要接的那句有多远（按群里能看到的条数，含小青自己和其他插件的发言）。要接的那句还在
# 最近 5 条里就直接回；再往上就引用原消息，大家知道她在接哪句；超出最近 15 条才算太远，不再接。
DIRECT_REPLY_RECENT_MESSAGES = 5
MAX_REPLY_RECENT_MESSAGES    = 15


def split_history_at(
    chat_id: str, local_id: str
) -> tuple[list[StoredMessage], list[StoredMessage]] | None:
    """近期历史在 ``local_id`` 处分成两段：到这条为止（含）和它之后；已不在近期历史里时返回 None。"""

    history = get_state().memory_store.get(chat_id)
    for index in range(len(history) - 1, -1, -1):
        if history[index].local_id == local_id:
            return history[: index + 1], history[index + 1 :]
    return None


def stale_reason(after: Sequence[StoredMessage]) -> str:
    """按保留条数判断回复目标是否仍在当前会话窗口内。"""

    if len(after) >= MAX_REPLY_RECENT_MESSAGES:
        return "too_far"
    return ""


def reply_is_stale(chat_id: str, local_id: str) -> bool:
    """要接的那句已经找不到，或之后的消息让这轮回复作废（见 :func:`stale_reason`）。"""

    split = split_history_at(chat_id, local_id)
    return split is None or bool(stale_reason(split[1]))
