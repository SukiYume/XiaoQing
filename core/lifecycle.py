"""核心生命周期任务的取消与致命异常处理。

应用、入站服务器和部分插件都需要在调用方被取消后继续完成自己拥有的回滚任务。本模块提供
这组语义的共用部件。需要让 ``CancelledError`` 原样通过的 OneBot WS 子任务在 ``onebot.py``
里有自己的包装，插件加载与重载的致命异常则由 ``exceptions.PluginLifecycleFatalError``
承载（带插件名）。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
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


def unwrap_owned_failure(error: BaseException) -> BaseException:
    """从任务安全包装中取回原始异常。"""

    if isinstance(error, OwnedTaskFatalError):
        return error.original
    return error


async def await_owned_task(
    task: asyncio.Future[Any],
    cancellation: DeferredCancellation,
) -> Any:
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


async def to_thread_owned(function: Callable[..., T], /, *args: Any, **kwargs: Any) -> T:
    """在线程中运行阻塞工作，调用方取消时仍等线程结束，再把取消传播出去。

    ``asyncio.to_thread`` 被取消只放弃等待，线程照常运行。持锁写盘、启动外部资源这类
    工作若在锁释放后才落地，会覆盖后来者的结果；这里让等待范围覆盖线程的真实生命周期。
    """

    task         = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    cancellation = DeferredCancellation()
    try:
        result = await await_owned_task(task, cancellation)
    except BaseException as exc:
        cancellation.raise_if_requested(cause=exc)
        raise
    cancellation.raise_if_requested()
    return cast(T, result)
