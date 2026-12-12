"""集中拥有插件级存储、会话状态、后台任务和生成配额。"""

from __future__ import annotations

import asyncio
import re
import time
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple
from weakref import WeakValueDictionary

from .config.config import XiaoQingChatConfig
from .expression.bw_expression_store import ExpressionStore
from .expression.bw_jargon_store import JargonStore
from .expression.bw_message_recorder import MessageRecorder
from .expression.bw_reflect_tracker import ReflectTrackerStore
from .generation_limiter import GenerationLimiter
from .life.daily_life import DailyLifeStore
from .life.proactive_state import ProactiveStateStore
from .life.push_log import PushLogStore
from .media_registry import MediaRegistryStore, current_media_store
from .memory.memory import MemoryStore, StoredMessage
from .memory.memory_db import MemoryDB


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
    locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    # 缓存淘汰后，调用者和等待任务仍可通过弱引用找到同一把锁。
    live_locks: WeakValueDictionary[str, asyncio.Lock] = field(default_factory=WeakValueDictionary)
    reply_timestamps: dict[str, list[float]] = field(default_factory=dict)
    last_reply_ts: dict[str, float] = field(default_factory=dict)
    last_observe_ts: dict[str, float] = field(default_factory=dict)
    continuous_reply_count: dict[str, int] = field(default_factory=dict)
    continuous_cooldown_until: dict[str, float] = field(default_factory=dict)
    stats: dict[str, dict[str, int]] = field(default_factory=dict)
    persist_tasks: dict[str, asyncio.Task[Any]] = field(default_factory=dict)
    next_local_id: dict[str, int] = field(default_factory=dict)
    # chat_id ->（情绪文本，过期时间戳）
    mood_state: dict[str, tuple[str, float]] = field(default_factory=dict)
    # chat_id -> 这一轮的 ``ReplyGateDecision``（要不要回、为什么）
    reply_gate_decision: dict[str, Any] = field(default_factory=dict)
    # chat_id -> 最近一次取到的私聊对象排着的定时任务（``chat_runtime.scheduled_lines`` 的行）
    scheduled_lines: dict[str, list[str]] = field(default_factory=dict)


# 心境属于角色本人，不属于某个会话：同一时刻她在各个群和私聊里是同一种心情。
SELF_MOOD_KEY = "__self__"


class ChatRuntimeState:
    __slots__ = (
        "memory_store",
        "memory_db",
        "media_store",
        "bw_expr_store",
        "bw_tracker_store",
        "bw_recorder",
        "bw_jargon_store",
        "proactive_state",
        "daily_life",
        "push_log",
        "_runtime_cache",
        "_per_chat",
        "_bg_tasks",
        "_bg_tasks_by_key",
        "_global_active_provider",
        "_active_provider_by_chat",
        "generation_limiter",
        "_accepting_background_tasks",
    )

    def __init__(self, media_store: MediaRegistryStore | None = None) -> None:
        self.memory_store     = MemoryStore()
        self.memory_db        = MemoryDB()
        self.media_store      = media_store or MediaRegistryStore()
        self.bw_expr_store    = ExpressionStore()
        self.bw_tracker_store = ReflectTrackerStore()
        self.bw_recorder      = MessageRecorder()
        self.bw_jargon_store  = JargonStore()
        self.proactive_state  = ProactiveStateStore()
        self.daily_life       = DailyLifeStore()
        self.push_log         = PushLogStore()

        self._runtime_cache: OrderedDict[str, CachedRuntime] = OrderedDict()

        self._per_chat                                       = _PerChatState()
        self._bg_tasks: set[asyncio.Task[Any]]               = set()
        self._bg_tasks_by_key: dict[str, asyncio.Task[Any]]  = {}
        self._global_active_provider: str | None             = None
        self._active_provider_by_chat: OrderedDict[str, str] = OrderedDict()
        self.generation_limiter                              = GenerationLimiter()
        self._accepting_background_tasks                     = True

    _MAX_RUNTIME_CACHES     = 32
    _MAX_PROVIDER_OVERRIDES = 500

    def get_runtime(self, config_key: str) -> CachedRuntime | None:
        cached = self._runtime_cache.get(config_key)
        if cached is not None:
            self._runtime_cache.move_to_end(config_key)
        return cached

    def set_runtime(
        self, config_key: str, runtime: ChatRuntime, mtime: tuple[int, int], revision: int
    ) -> None:
        self._runtime_cache[config_key] = CachedRuntime(runtime, mtime, revision)
        self._runtime_cache.move_to_end(config_key)
        if len(self._runtime_cache) > self._MAX_RUNTIME_CACHES:
            self._runtime_cache.popitem(last=False)

    _MAX_TRACKED_CHATS = 500

    def get_lock(self, chat_id: str) -> asyncio.Lock:
        lock = self._per_chat.live_locks.get(chat_id)
        if lock is None:
            lock                               = asyncio.Lock()
            self._per_chat.locks[chat_id]      = lock
            self._per_chat.live_locks[chat_id] = lock
        # 每新增 100 个会话才执行一次定期清理。
        if len(self._per_chat.locks) % 100 == 0:
            self.cleanup_stale_chats()
        return lock

    def cleanup_stale_chats(self) -> None:
        """淘汰超出上限的会话状态，优先保留近期活跃会话。"""
        pc                = self._per_chat
        all_ids: set[str] = set()
        for d in (
            pc.locks,
            pc.reply_timestamps,
            pc.last_reply_ts,
            pc.last_observe_ts,
            pc.continuous_reply_count,
            pc.continuous_cooldown_until,
            pc.stats,
            pc.persist_tasks,
            pc.next_local_id,
            pc.mood_state,
            pc.reply_gate_decision,
            pc.scheduled_lines,
            self._active_provider_by_chat,
        ):
            all_ids.update(d.keys())
        if len(all_ids) <= self._MAX_TRACKED_CHATS:
            return
        scored = []
        for cid in all_ids:
            ts = max(pc.last_reply_ts.get(cid, 0.0), pc.last_observe_ts.get(cid, 0.0))
            scored.append((ts, cid))
        scored.sort(reverse=True)
        keep = {cid for _, cid in scored[: self._MAX_TRACKED_CHATS]} | {SELF_MOOD_KEY}
        for cid, lock in pc.locks.items():
            if lock.locked():
                keep.add(cid)
        for cid, task in pc.persist_tasks.items():
            if not task.done():
                keep.add(cid)

        for d in (
            pc.reply_timestamps,
            pc.last_reply_ts,
            pc.last_observe_ts,
            pc.continuous_reply_count,
            pc.continuous_cooldown_until,
            pc.stats,
            pc.next_local_id,
            pc.mood_state,
            pc.reply_gate_decision,
            pc.scheduled_lines,
        ):
            for cid in list(d.keys()):
                if cid not in keep:
                    del d[cid]

        for cid in list(pc.persist_tasks.keys()):
            if cid in keep:
                continue
            task = pc.persist_tasks.pop(cid)
            if not task.done():
                task.cancel()

        for cid in list(self._active_provider_by_chat):
            if cid not in keep:
                self._active_provider_by_chat.pop(cid, None)
        for cid in list(pc.locks):
            if cid not in keep and not pc.locks[cid].locked():
                del pc.locks[cid]

    def get_reply_timestamps(self, chat_id: str) -> list[float]:
        return self._per_chat.reply_timestamps.get(chat_id, [])

    def set_reply_timestamps(self, chat_id: str, timestamps: list[float]) -> None:
        self._per_chat.reply_timestamps[chat_id] = timestamps

    def get_last_reply_ts(self, chat_id: str) -> float:
        return self._per_chat.last_reply_ts.get(chat_id, 0.0)

    def set_last_reply_ts(self, chat_id: str, ts: float) -> None:
        self._per_chat.last_reply_ts[chat_id] = ts

    def set_last_observe_ts(self, chat_id: str, ts: float) -> None:
        self._per_chat.last_observe_ts[chat_id] = ts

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
        return self._per_chat.stats.get(chat_id, {"replies": 0, "calls": 0})

    def inc_stats(self, chat_id: str, key: str) -> None:
        d      = self._per_chat.stats.setdefault(chat_id, {"replies": 0, "calls": 0})
        d[key] = int(d.get(key, 0)) + 1

    @property
    def persist_tasks(self) -> dict[str, asyncio.Task[Any]]:
        """每个会话正在等防抖的聊天记录落盘任务。"""
        return self._per_chat.persist_tasks

    def pop_persist_task(self, chat_id: str) -> asyncio.Task[Any] | None:
        return self._per_chat.persist_tasks.pop(chat_id, None)

    def clear_transient_chat_state(self, chat_id: str) -> None:
        """移除一次会话重置后不应继续生效的纯内存状态。"""
        pc = self._per_chat
        for values in (
            pc.reply_timestamps,
            pc.last_reply_ts,
            pc.last_observe_ts,
            pc.continuous_reply_count,
            pc.continuous_cooldown_until,
            pc.next_local_id,
            pc.mood_state,
            pc.reply_gate_decision,
            pc.scheduled_lines,
        ):
            values.pop(chat_id, None)

    def start_accepting_background_tasks(self) -> None:
        self._accepting_background_tasks = True

    def stop_accepting_background_tasks(self) -> None:
        self._accepting_background_tasks = False

    _MAX_BACKGROUND_TASKS = 64

    def _discard_finished_bg_tasks(self) -> None:
        for task in tuple(self._bg_tasks):
            if task.done():
                self.remove_bg_task(task)

    def can_add_bg_task(self, *, key: str | None = None) -> bool:
        self._discard_finished_bg_tasks()
        if not self._accepting_background_tasks:
            return False
        if len(self._bg_tasks) >= self._MAX_BACKGROUND_TASKS:
            return False
        normalized_key = str(key or "").strip()
        if normalized_key:
            current = self._bg_tasks_by_key.get(normalized_key)
            if current is not None and not current.done():
                return False
        return True

    def add_bg_task(self, task: asyncio.Task[Any], *, key: str | None = None) -> bool:
        normalized_key = str(key or "").strip()
        if not self.can_add_bg_task(key=normalized_key or None):
            return False
        self._bg_tasks.add(task)
        if normalized_key:
            self._bg_tasks_by_key[normalized_key] = task
        return True

    def remove_bg_task(self, task: asyncio.Task[Any]) -> None:
        self._bg_tasks.discard(task)
        for key, current in tuple(self._bg_tasks_by_key.items()):
            if current is task:
                self._bg_tasks_by_key.pop(key, None)

    def background_tasks(self) -> set[asyncio.Task[Any]]:
        """返回后台任务快照，避免生命周期代码直接访问内部集合。"""

        self._discard_finished_bg_tasks()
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

    def get_mood_state(self, chat_id: str) -> str:
        """返回仍有效的情绪文本；过期时返回空字符串。"""
        entry = self._per_chat.mood_state.get(chat_id)
        if not entry:
            return ""
        mood_text, expires_at = entry
        if time.time() > expires_at:
            del self._per_chat.mood_state[chat_id]
            return ""
        return mood_text

    def set_mood_state(
        self, chat_id: str, mood_text: str, duration_seconds: float = 1800.0
    ) -> None:
        """在指定时长内保存当前会话的情绪状态。"""
        self._per_chat.mood_state[chat_id] = (mood_text, time.time() + duration_seconds)

    def set_reply_gate_decision(self, chat_id: str, decision: Any) -> None:
        self._per_chat.reply_gate_decision[chat_id] = decision

    def get_reply_gate_decision(self, chat_id: str) -> Any:
        return self._per_chat.reply_gate_decision.get(chat_id)

    @property
    def global_active_provider(self) -> str | None:
        return self._global_active_provider

    def set_global_provider(self, name: str | None) -> None:
        self._global_active_provider = name

    def get_chat_provider(self, chat_id: str) -> str | None:
        normalized_chat_id = str(chat_id)
        provider           = self._active_provider_by_chat.get(normalized_chat_id)
        if provider is not None:
            self._active_provider_by_chat.move_to_end(normalized_chat_id)
        return provider

    def set_chat_provider(self, chat_id: str, name: str | None) -> None:
        normalized_chat_id = str(chat_id)
        if name is None:
            self._active_provider_by_chat.pop(normalized_chat_id, None)
            return
        self._active_provider_by_chat[normalized_chat_id] = str(name)
        self._active_provider_by_chat.move_to_end(normalized_chat_id)
        while len(self._active_provider_by_chat) > self._MAX_PROVIDER_OVERRIDES:
            self._active_provider_by_chat.popitem(last=False)

    def resolve_provider_name(
        self, chat_id: str | None, provider_names: list[str] | tuple[str, ...], default_name: str
    ) -> str:
        """按会话、全局、配置默认值的顺序解析服务商，并清理过期覆盖项。"""

        ordered_names = tuple(dict.fromkeys(str(name) for name in provider_names if name))
        valid_names   = set(ordered_names)
        if self._global_active_provider not in valid_names:
            self._global_active_provider = None
        for scoped_chat_id, provider_name in tuple(self._active_provider_by_chat.items()):
            if provider_name not in valid_names:
                self._active_provider_by_chat.pop(scoped_chat_id, None)

        if chat_id is not None:
            scoped_chat_id = str(chat_id)
            scoped         = self._active_provider_by_chat.get(scoped_chat_id)
            if scoped in valid_names:
                self._active_provider_by_chat.move_to_end(scoped_chat_id)
                return scoped
        if self._global_active_provider in valid_names:
            return self._global_active_provider
        if default_name in valid_names:
            return default_name
        return ordered_names[0] if ordered_names else ""


_global_state: ChatRuntimeState | None = None


def get_state() -> ChatRuntimeState:
    global _global_state
    if _global_state is None:
        _global_state = ChatRuntimeState(current_media_store())
    return _global_state


def bind_all_stores(state: ChatRuntimeState, data_dir: Path) -> None:
    """绑定所有存储模块到数据目录"""
    state.memory_store.bind_data_dir(data_dir)
    state.media_store.bind(data_dir)
    state.bw_expr_store.bind(data_dir)
    state.bw_tracker_store.bind(data_dir)
    state.bw_recorder.bind(data_dir)
    state.bw_jargon_store.bind(data_dir)
    state.memory_db.bind(data_dir)
    state.proactive_state.bind(data_dir)
    state.daily_life.bind(data_dir)
    state.push_log.bind(data_dir)


def bound_state(context) -> ChatRuntimeState:
    """返回运行时状态，并确保全部存储已绑定到当前插件数据目录。"""
    state = get_state()
    bind_all_stores(state, context.data_dir)
    return state


def reset_global_state() -> None:
    global _global_state
    _global_state = None
    current_media_store.cache_clear()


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

    history = list(get_state().memory_store.get(chat_id))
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
