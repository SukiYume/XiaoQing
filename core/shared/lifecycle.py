"""取消时仍要做完的收尾工作、后台任务登记和按键互斥锁。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Hashable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, TypeVar

T = TypeVar("T")


async def await_owned(awaitable: Awaitable[T]) -> T:
    """等收尾工作做完，再传播期间收到的取消；反复取消也等到它结束。"""

    task                                     = asyncio.ensure_future(awaitable)
    cancelled: asyncio.CancelledError | None = None
    while not task.done():
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError as exc:
            cancelled = cancelled or exc
    if cancelled is not None:
        raise cancelled from (None if task.cancelled() else task.exception())
    return task.result()


async def to_thread_owned(function: Callable[..., T], /, *args: Any, **kwargs: Any) -> T:
    """在线程中运行阻塞工作，调用方取消时仍等线程结束，再把取消传播出去。

    ``asyncio.to_thread`` 被取消只放弃等待，线程照常运行。持锁写盘、启动外部资源这类
    工作若在锁释放后才落地，会覆盖后来者的结果；这里让等待范围覆盖线程的真实生命周期。
    """

    return await await_owned(asyncio.to_thread(function, *args, **kwargs))


class BackgroundTasks:
    """登记一个对象启动的后台任务，关闭时一起取消并等它们结束。"""

    def __init__(self) -> None:
        self.closing                        = False
        self._tasks: set[asyncio.Task[Any]] = set()

    def spawn(self, coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any] | None:
        """登记一个后台任务；关闭中不再接新任务。"""

        if self.closing:
            coro.close()
            return None
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def close(self) -> None:
        self.closing = True
        pending      = tuple(self._tasks)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


@dataclass
class _Entry:
    lock : asyncio.Lock
    users: int = 0


class AsyncKeyedLockPool:
    """按键互斥：同一个键同时只有一个任务持有，等待者和持有者都算使用者，用完的键立即回收。"""

    def __init__(self) -> None:
        self._entries: dict[Hashable, _Entry] = {}

    @asynccontextmanager
    async def hold(self, key: Hashable) -> AsyncIterator[None]:
        entry = self._entries.get(key)
        if entry is None:
            entry = self._entries[key] = _Entry(asyncio.Lock())
        entry.users += 1
        try:
            async with entry.lock:
                yield
        finally:
            entry.users -= 1
            if entry.users == 0:
                del self._entries[key]
