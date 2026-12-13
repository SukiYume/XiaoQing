"""统一登记后台任务，并对各类持久化写入做防抖和收尾。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from core.sdk.public_errors import log_public_error
from core.shared.log import LogEvent

if TYPE_CHECKING:
    from .runtime_state import ChatRuntime

from .chat_runtime import configured_bot_name
from .memory.client import push_pending
from .runtime_state import get_state as _state

log = logging.getLogger(__name__)

_SINGLEFLIGHT_BG_TASK_KINDS = frozenset({"daily_life", "expression_learn", "media_refine"})


def spawn_bg_task(context: Any, coro: Any, *, name: str) -> asyncio.Task[Any] | None:
    """登记并启动一个后台任务；不再接受、满额或同类单飞任务还在跑时丢掉协程，返回 ``None``。"""

    state = _state()
    kind  = name.partition(":")[0]
    key   = name if kind in _SINGLEFLIGHT_BG_TASK_KINDS else None
    if not state.can_add_bg_task(key=key):
        coro.close()
        log.debug(LogEvent("task.dropped", kind=kind))
        return None
    task = asyncio.create_task(coro)
    state.add_bg_task(task, key=key)

    def _done(done: asyncio.Task[Any]) -> None:
        state.remove_bg_task(done)
        if not done.cancelled() and (exc := done.exception()) is not None:
            log_public_error(context, exc, component=f"xiaoqing_chat.bg_task.{name}")

    task.add_done_callback(_done)
    return task


def _schedule_debounced(
    context: Any, runtime: ChatRuntime, *, name: str, work: Callable[[], Awaitable[None]]
) -> None:
    """防抖执行一件落盘的事：同名还没跑完的旧任务先取消，等过防抖时间再执行。

    任务登记在 ``debounce_tasks[name]``，结束后自己摘掉。
    """

    delay    = runtime.cfg.io_persist_debounce_seconds
    registry = _state().debounce_tasks
    if (previous := registry.get(name)) is not None:
        previous.cancel()

    async def _run() -> None:
        if delay:
            await asyncio.sleep(delay)
        await work()

    task = spawn_bg_task(context, _run(), name=name)
    if task is None:
        return
    registry[name] = task
    task.add_done_callback(lambda done: registry.pop(name) if registry.get(name) is done else None)


def schedule_memory_persist(context: Any, runtime: ChatRuntime, *, chat_id: str) -> None:
    """防抖落盘这个会话的聊天记录，落盘后把还没推的消息推给统一记忆。"""

    async def work() -> None:
        await asyncio.to_thread(_state().memory_store.persist, chat_id)
        await push_pending(context, _state(), chat_id, bot_name=configured_bot_name(context))

    _schedule_debounced(context, runtime, name=f"persist:{chat_id}", work=work)


def schedule_media_registry_flush(context: Any, runtime: ChatRuntime) -> None:
    _schedule_debounced(
        context,
        runtime,
        name = "media_registry_flush",
        work = lambda: asyncio.to_thread(_state().media_store.flush),
    )


def schedule_proactive_state_flush(context: Any, runtime: ChatRuntime) -> None:
    """防抖落盘节奏记录里的节律：每来一条消息都加一，不必每条都写磁盘。"""

    _schedule_debounced(
        context,
        runtime,
        name = "proactive_state_flush",
        work = lambda: asyncio.to_thread(_state().proactive_state.flush),
    )
