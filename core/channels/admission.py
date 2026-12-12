"""通道共享的入站容量与会话排队。"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from core.sdk.address import channel_name, peer_text
from core.shared.lifecycle import AsyncKeyedLockPool
from core.shared.log import LogEvent

logger = logging.getLogger(__name__)


class InboundEventUnavailable(RuntimeError):
    pass


class InboundEventOverloaded(InboundEventUnavailable):
    pass


_Result = TypeVar("_Result")


class InboundAdmission:
    """所有传输入口共用执行槽和排队预算，同一用户会话保持先到先执行。"""

    def __init__(self, workers: int, queued: int):
        self.accepting = True
        self.capacity  = max(1, workers) + max(1, queued)
        self.sessions = AsyncKeyedLockPool(max_keys=self.capacity)
        self.slots                                    = asyncio.Semaphore(max(1, workers))
        self.pending: dict[asyncio.Task[Any], object] = {}

    def submit(
        self,
        event: dict[str, Any],
        run: Callable[[], Awaitable[_Result]],
        on_admit: Callable[[dict[str, Any]], None] | None = None,
    ) -> asyncio.Task[_Result]:
        if not self.accepting:
            raise InboundEventUnavailable("channels are stopping")
        if len(self.pending) >= self.capacity:
            raise InboundEventOverloaded("inbound queue is full")
        # 同一通道的等价会话地址共用一个执行锁。
        try:
            user = peer_text(event["user_id"])
            group = peer_text(event["group_id"]) if event.get("group_id") is not None else None
            key: object = (channel_name(), group, user)
        except (KeyError, TypeError, ValueError, OverflowError):
            key = object()

        async def execute() -> _Result:
            async with self.sessions.hold(key), self.slots:
                return await run()

        task               = asyncio.create_task(execute())
        self.pending[task] = key
        task.add_done_callback(self.pending.pop)
        if on_admit:
            try:
                on_admit(event)
            except Exception:
                logger.exception(LogEvent("inbound.observer.failed"))
        return task
