"""启动与停止各通道，接纳入站事件并按来源通道回发。"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from core.channels import builtin_adapter
from core.channels.base import (
    ChannelAdapter,
    ChannelRuntime,
    InboundEventOverloaded,
    InboundEventUnavailable,
)
from core.sdk.address import channel_context
from core.sdk.delivery import ActionCollector, current_action_sink, settle_receipts
from core.sdk.message import InboundBacklog
from core.sdk.types import CanonicalAction, CanonicalEvent
from core.shared.constants import INBOUND_EVENT_DEDUP_TTL_SECONDS, MAX_INBOUND_EVENT_DEDUP_KEYS
from core.shared.lifecycle import AsyncKeyedLockPool
from core.shared.log import LogEvent, current_request_id, log_scope, new_request_id

logger = logging.getLogger(__name__)

ChannelFactory = Callable[
    [str, Mapping[str, Any], Mapping[str, Any], ChannelRuntime], ChannelAdapter
]


@dataclass(frozen=True)
class ChannelRegistration:
    config_model: type[BaseModel]
    factory     : ChannelFactory


@dataclass
class InboundResult:
    """一条消息的处理结果；期限内重复上报时据此判断要不要重来。"""

    expires  : float                        = 0.0
    completed: bool                         = False
    retry    : list[CanonicalAction] | None = None  # 已被明确拒收、可以原样重发的动作


@dataclass(frozen=True)
class WaitingEvent:
    """已接纳、还没开始处理的事件。"""

    session: tuple[Any, ...]
    payload: dict[str, Any]


class ChannelManager:
    """所有通道共用执行名额和排队上限；同一会话里同一个人的消息先到先处理。"""

    def __init__(
        self,
        *,
        workers: int,
        queued: int,
        process: Callable[[CanonicalEvent], Awaitable[CanonicalAction | None]],
        send: Callable[[CanonicalAction], Awaitable[bool | None]],
        backlog: InboundBacklog,
        shutdown_timeout: float,
        extensions: Mapping[str, ChannelRegistration] | None = None,
    ) -> None:
        self.process = process
        self.send = send
        self.backlog = backlog
        self.shutdown_timeout = shutdown_timeout
        self.factories = {name: spec.factory for name, spec in (extensions or {}).items()}
        self.accepting = False
        self.capacity = workers + queued
        self.slots = asyncio.Semaphore(workers)
        self.sessions = AsyncKeyedLockPool()
        self.adapters: dict[str, ChannelAdapter] = {}
        self.tasks: set[asyncio.Task[Any]] = set()
        self.waiting: dict[asyncio.Task[Any], WaitingEvent] = {}
        self.recent: OrderedDict[tuple[Any, ...], InboundResult] = OrderedDict()

    async def start(
        self, channels: Mapping[str, Any], secrets: Mapping[str, Any], runtime: ChannelRuntime
    ) -> None:
        if not channels:
            raise ValueError("channels must be a non-empty object")
        self.accepting = True
        for channel_id, settings in channels.items():
            kind = settings["type"]
            factory = self.factories.get(kind) or builtin_adapter(kind)
            adapter = factory(channel_id, settings, secrets.get(channel_id, {}), runtime)
            self.adapters[channel_id] = adapter
            await adapter.start()

    def receive(
        self,
        event: CanonicalEvent,
        *,
        inline: bool              = False,
        require_ack: bool         = False,
        waiting_limit: int | None = None,
    ) -> asyncio.Task[list[CanonicalAction]]:
        """接纳一条事件并排队处理，不等处理结束；返回的任务在处理和回发结束后完成。

        ``inline`` 把回复动作交还调用方执行；``require_ack`` 要求每条回复都得到送达确认，否则任务
        以异常结束。``waiting_limit`` 限制这个会话里排队的条数，满了移除最早的一条。
        """

        if not self.accepting:
            raise InboundEventUnavailable("channels are stopping")
        session = (event.channel_id, event.group_id, event.user_id)
        waiting = [task for task, entry in self.waiting.items() if entry.session == session]
        if waiting_limit is not None and len(waiting) >= waiting_limit:
            self._discard(waiting[0])
        elif len(self.tasks) >= self.capacity:
            raise InboundEventOverloaded("inbound queue is full")
        payload = event.plugin_event()

        async def run() -> list[CanonicalAction]:
            async with self.sessions.hold(session), self.slots:
                del self.waiting[task]
                self.backlog.started(payload)
                return await self._process_once(event, inline, require_ack)

        with channel_context(event.channel_id), log_scope(current_request_id() or new_request_id()):
            self.backlog.arrived(payload)
            task = asyncio.create_task(run())
            task.add_done_callback(self._finished)
        self.waiting[task] = WaitingEvent(session, payload)
        self.tasks.add(task)
        return task

    def _discard(self, task: asyncio.Task[Any]) -> None:
        entry = self.waiting.pop(task)
        self.tasks.remove(task)
        task.cancel()
        self.backlog.started(entry.payload)
        logger.warning(LogEvent("inbound.queue.full", channel=entry.payload["channel_id"]))

    def _finished(self, task: asyncio.Task[Any]) -> None:
        self.tasks.discard(task)
        self.waiting.pop(task, None)
        if not task.cancelled() and (error := task.exception()):
            logger.error(LogEvent("inbound.handler.failed", error=error))

    async def _process_once(
        self, event: CanonicalEvent, inline: bool, require_ack: bool
    ) -> list[CanonicalAction]:
        """期限内重复上报的消息不再处理；只有被明确拒收的回复会重发。"""

        if event.message_id is None:
            return await self._dispatch(event, InboundResult(), inline, require_ack)
        key = (
            event.channel_id,
            event.self_id,
            event.group_id,
            event.user_id,
            str(event.message_id),
        )
        now = time.monotonic()
        while self.recent and next(iter(self.recent.values())).expires <= now:
            self.recent.popitem(last=False)
        result = self.recent.get(key)
        if result is None:
            result = InboundResult()
        elif result.completed:
            return []
        elif not (result.retry and require_ack):
            raise RuntimeError("previous processing or delivery was not confirmed")
        try:
            return await self._dispatch(event, result, inline, require_ack)
        finally:
            result.expires   = time.monotonic() + INBOUND_EVENT_DEDUP_TTL_SECONDS
            self.recent[key] = result
            self.recent.move_to_end(key)
            if len(self.recent) > MAX_INBOUND_EVENT_DEDUP_KEYS:
                self.recent.popitem(last=False)

    async def _dispatch(
        self, event: CanonicalEvent, result: InboundResult, inline: bool, require_ack: bool
    ) -> list[CanonicalAction]:
        if result.retry:
            actions, result.retry = result.retry, None
        else:
            actions = await self._collect_actions(
                event.model_copy(update={"direct_replies": not inline and not require_ack})
            )
        if inline:
            result.completed = True
            return actions
        acknowledged = True
        for index, action in enumerate(actions):
            try:
                delivered    = await self.send(action)
                acknowledged = acknowledged and delivered is True
                if delivered is not True and require_ack:
                    # 仅重发已明确拒收且无回执副作用的普通消息。未知结果保留失败状态。
                    unsent = actions[index:]
                    if delivered is False and all(
                        a.kind == "send_message" and not a.sensitive and not a.receipt
                        for a in unsent
                    ):
                        result.retry = unsent
                    raise RuntimeError("channel delivery was not acknowledged")
            except BaseException:
                await settle_receipts(actions[index + 1 :], False)
                raise
        result.completed = acknowledged
        return []

    async def _collect_actions(self, event: CanonicalEvent) -> list[CanonicalAction]:
        """运行处理器，按顺序收下它主动发出的动作和最后的回复。"""

        collector = ActionCollector(event.channel_id)
        token     = current_action_sink.set(collector)
        try:
            reply = await self.process(event)
        except BaseException:
            await settle_receipts(collector.actions, False)
            raise
        finally:
            collector.active = False
            current_action_sink.reset(token)
        return [*collector.actions, reply] if reply else collector.actions

    async def stop(self) -> None:
        self.accepting = False
        # 先让已接纳的处理器使用仍然在线的发送端完成回执。
        pending = set(self.tasks)
        if pending:
            _, pending = await asyncio.wait(pending, timeout=self.shutdown_timeout)
        if pending:
            for task in pending:
                task.cancel()
            _, pending = await asyncio.wait(pending, timeout=self.shutdown_timeout)
            if pending:
                raise RuntimeError("channel ingress is still draining")
        errors: list[Exception] = []
        for name in reversed(tuple(self.adapters)):
            try:
                async with asyncio.timeout(self.shutdown_timeout):
                    await self.adapters[name].stop()
            except Exception as exc:
                errors.append(exc)
            else:
                del self.adapters[name]
        if errors:
            raise ExceptionGroup("channel shutdown", errors)
