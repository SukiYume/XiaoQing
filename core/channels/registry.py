"""有序启动、回滚与排空通道，按来源通道处理入站和回发。"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from core.sdk.address import channel_context
from core.sdk.delivery import ActionCollector, current_action_sink
from core.sdk.types import CanonicalAction, CanonicalEvent
from core.shared.constants import INBOUND_EVENT_DEDUP_TTL_SECONDS, MAX_INBOUND_EVENT_DEDUP_KEYS

from . import builtin_adapter
from .admission import InboundAdmission, InboundEventUnavailable
from .base import ChannelAdapter, ChannelRuntime

ChannelFactory = Callable[
    [str, Mapping[str, Any], Mapping[str, Any], ChannelRuntime], ChannelAdapter
]


@dataclass(frozen=True)
class ChannelRegistration:
    config_model: type[BaseModel]
    factory     : ChannelFactory


EventKey = tuple[str, ...]


@dataclass
class InboundResult:
    expires  : float                        = 0.0
    completed: bool                         = False
    retry    : list[CanonicalAction] | None = None


class ChannelManager:
    def __init__(
        self,
        *,
        workers: int,
        queued: int,
        process: Callable[[CanonicalEvent], Awaitable[CanonicalAction | None]],
        send: Callable[[CanonicalAction], Awaitable[bool | None]],
        arrived: Callable[[dict[str, Any]], None],
        started: Callable[[dict[str, Any]], None],
        shutdown_timeout: float,
        extensions: Mapping[str, ChannelRegistration] | None = None,
    ) -> None:
        self.process = process
        self.send = send
        self.arrived = arrived
        self.started = started
        self.shutdown_timeout = shutdown_timeout
        self.recent: OrderedDict[EventKey, InboundResult] = OrderedDict()
        self.processing: set[EventKey] = set()
        self.factories = {name: spec.factory for name, spec in (extensions or {}).items()}
        self.accepting = False
        self.adapters: dict[str, ChannelAdapter] = {}
        self.admission = InboundAdmission(workers, queued)

    async def start(
        self, channels: Mapping[str, Any], secrets: Mapping[str, Any], runtime: ChannelRuntime
    ) -> None:
        if not isinstance(channels, Mapping) or not channels:
            raise ValueError("channels must be a non-empty object")
        self.accepting           = True
        self.admission.accepting = True
        for channel_id, settings in channels.items():
            kind    = settings["type"]
            factory = self.factories.get(kind) or builtin_adapter(kind)
            adapter = factory(channel_id, settings, secrets.get(channel_id, {}), runtime)
            if adapter.channel_id != channel_id or adapter.platform != kind:
                raise ValueError(f"channel registration mismatch for {channel_id}")
            self.adapters[channel_id] = adapter
            await adapter.start()

    async def receive(self, event: CanonicalEvent) -> None:
        if not self.accepting:
            raise InboundEventUnavailable("channels are stopping")
        with channel_context(event.channel_id):
            payload = event.plugin_event()

            async def process() -> None:
                await self.dispatch_admitted(event)

            await asyncio.shield(self.admission.submit(payload, process, self.arrived))

    async def dispatch_admitted(
        self, event: CanonicalEvent, *, inline: bool = False, require_ack: bool = False
    ) -> list[CanonicalAction]:
        with channel_context(event.channel_id):
            payload = event.plugin_event()
            self.started(payload)
            if event.message_id is None:
                return await self._dispatch(event, InboundResult(), inline, require_ack)
            key = (
                event.channel_id,
                str(event.self_id or ""),
                event.chat_type,
                str(event.group_id or ""),
                str(event.user_id),
                str(event.message_id),
            )
            now = time.monotonic()
            while self.recent and next(iter(self.recent.values())).expires <= now:
                self.recent.popitem(last=False)
            if key in self.processing:
                raise InboundEventUnavailable("message is being processed")
            result = self.recent.get(key)
            if result is not None and result.completed:
                return []
            if result is not None and not (result.retry and require_ack):
                raise RuntimeError("previous processing or delivery was not confirmed")
            if result is None:
                result = InboundResult()
            self.processing.add(key)
            try:
                return await self._dispatch(event, result, inline, require_ack)
            finally:
                self.processing.remove(key)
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
            collector = ActionCollector(event.channel_id)
            actions   = collector.actions
            token     = current_action_sink.set(collector)
            event = event.model_copy(update={"direct_replies": not inline and not require_ack})
            try:
                reply = await self.process(event)
                if reply:
                    actions.append(reply)
            except BaseException:
                for action in actions:
                    if action.receipt:
                        await asyncio.shield(action.receipt.record(False))
                raise
            finally:
                collector.active = False
                current_action_sink.reset(token)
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
                for pending in actions[index + 1 :]:
                    if pending.receipt:
                        await asyncio.shield(pending.receipt.record(False))
                raise
        result.completed = acknowledged
        return []

    async def stop(self) -> None:
        self.accepting           = False
        self.admission.accepting = False
        # 先让已接纳的处理器使用仍然在线的发送端完成回执。
        pending = set(self.admission.pending)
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
            adapter = self.adapters[name]
            try:
                async with asyncio.timeout(self.shutdown_timeout):
                    await adapter.stop()
            except Exception as exc:
                errors.append(exc)
            else:
                del self.adapters[name]
        if errors:
            raise ExceptionGroup("channel shutdown", errors)

    def health_snapshot(self) -> dict[str, Any]:
        return {name: adapter.health_snapshot() for name, adapter in self.adapters.items()}
