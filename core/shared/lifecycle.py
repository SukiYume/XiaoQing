"""核心生命周期任务的取消与致命异常处理。

应用、入站服务器和部分插件都需要在调用方被取消后继续完成自己拥有的回滚任务。本模块提供
这组语义的共用部件。
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Hashable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, TypeVar, cast

T = TypeVar("T")


class LazyAsyncLock:
    """在首次异步操作时创建锁，供可在同步阶段构造的长期对象使用。"""

    __slots__ = ("_lock",)

    def __init__(self) -> None:
        self._lock: asyncio.Lock | None = None

    def get(self) -> asyncio.Lock:
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock


class ApplicationLifecycleFatalError(RuntimeError):
    """子任务中的致命异常由普通异常承载，便于等待资源收敛再传播。"""

    def __init__(self, original: BaseException) -> None:
        super().__init__(f"application lifecycle failed: {type(original).__name__}: {original}")
        self.original = original


async def run_background_operation(operation_factory: Callable[[], Awaitable[Any]]) -> Any:
    try:
        return await operation_factory()
    except (asyncio.CancelledError, Exception):
        # 普通异常和取消保持原样，只包装 KeyboardInterrupt 这类致命异常。
        raise
    except BaseException as exc:
        raise ApplicationLifecycleFatalError(exc) from None


class FatalErrorCarrier(Exception):
    """用普通 ``Exception`` 安全承载子任务抛出的任意 ``BaseException``。"""

    def __init__(self, original: BaseException) -> None:
        super().__init__(f"{type(original).__name__}: {original}")
        self.original = original


class OwnedTaskFatalError(FatalErrorCarrier):
    """把子任务中的 ``BaseException`` 安全带回拥有者任务。

    ``asyncio`` 会把未包装的致命异常视为任务级失败；先放进普通 ``Exception``，可让拥有者
    完成资源收敛后再按原类型处理。
    """


class DeferredCancellation:
    """记录调用方取消请求，等托管任务收敛后再重新抛出。"""

    def __init__(self) -> None:
        self.error: asyncio.CancelledError | None = None

    def capture(self, error: asyncio.CancelledError) -> None:
        if self.error is None:
            self.error = error

    def raise_if_requested(self, *, cause: BaseException | None = None) -> None:
        if self.error is not None:
            raise self.error from cause


async def run_owned_operation(operation_factory: Callable[[], Awaitable[Any]]) -> Any:
    """运行拥有者负责收尾的操作，并安全承载非普通异常。"""

    try:
        return await operation_factory()
    except Exception:
        # 普通异常保持原类型；后一个分支只负责 CancelledError 等 BaseException。
        raise
    except BaseException as exc:
        raise OwnedTaskFatalError(exc) from None


async def await_owned_task(task: asyncio.Future[Any], cancellation: DeferredCancellation) -> Any:
    """即使调用方反复取消，也等待其拥有的收尾任务完成。"""

    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as exc:
            cancellation.capture(exc)
            if task.done():
                break
            continue
    return task.result()


async def await_owned(awaitable: Awaitable[T]) -> T:
    """等收尾工作做完，再传播期间收到的取消。"""

    cancellation = DeferredCancellation()
    try:
        result = await await_owned_task(asyncio.ensure_future(awaitable), cancellation)
    except BaseException as exc:
        cancellation.raise_if_requested(cause=exc)
        raise
    cancellation.raise_if_requested()
    return cast(T, result)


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


# 按键互斥池：引用计数覆盖等待者和持有者，空闲锁按容量回收。


@dataclass
class _Entry:
    lock : asyncio.Lock
    users: int                      = 0
    owner: asyncio.Task[Any] | None = None
    depth: int                      = 0


class AsyncKeyedLockPool:
    def __init__(self, *, max_keys: int = 4096, max_key_length: int = 256) -> None:
        if max_keys <= 0 or max_key_length <= 0:
            raise ValueError("keyed lock limits must be positive")
        self.max_keys                         = max_keys
        self.max_key_length                   = max_key_length
        self._guard                           = threading.RLock()
        self._entries: dict[Hashable, _Entry] = {}

    @property
    def active_key_count(self) -> int:
        with self._guard:
            return len(self._entries)

    @asynccontextmanager
    async def hold(self, key: Hashable) -> AsyncIterator[None]:
        task = asyncio.current_task()
        if task is None:
            raise RuntimeError("keyed locks require an asyncio task")
        normalized = str(key)
        if not normalized or len(normalized) > self.max_key_length:
            raise ValueError("invalid keyed lock key length")
        try:
            hash(key)
        except TypeError as exc:
            raise ValueError("keyed lock keys must be hashable") from exc
        with self._guard:
            entry = self._entries.get(key)
            if entry is None:
                if len(self._entries) >= self.max_keys:
                    raise RuntimeError("keyed lock pool capacity exceeded")
                entry              = _Entry(asyncio.Lock())
                self._entries[key] = entry
            entry.users += 1
            reentrant = entry.owner is task
            if reentrant:
                entry.depth += 1
        acquired = reentrant
        try:
            if not reentrant:
                await entry.lock.acquire()
                with self._guard:
                    entry.owner = task
                    entry.depth = 1
                acquired = True
            yield
        finally:
            with self._guard:
                if acquired:
                    entry.depth -= 1
                    if entry.depth == 0:
                        entry.owner = None
                        entry.lock.release()
                entry.users -= 1
                if entry.users == 0:
                    del self._entries[key]
