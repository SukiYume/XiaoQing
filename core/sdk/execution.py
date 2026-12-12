# 同步插件任务的配额、队列和回调作用域。
from __future__ import annotations

import asyncio
import contextvars
import functools
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future as ConcurrentFuture
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeVar

if TYPE_CHECKING:
    from core.runtime.plugin_execution import PluginExecutionGate

T = TypeVar("T")
# 同步舱壁与执行策略的默认值和上限：broker 构造、manager 配置落地和策略夹取共用。
# 同步线程实际退出后执行器才运行下一项。
DEFAULT_SYNC_WORKERS            = 4
DEFAULT_GLOBAL_SYNC_QUEUE_LIMIT = 256
MAX_GLOBAL_SYNC_QUEUE_LIMIT     = 100000
DEFAULT_DRAIN_TIMEOUT_SECONDS   = 5.0


class PluginCallbackFatalError(Exception):
    def __init__(self, original: BaseException):
        super().__init__(f"plugin callback raised {type(original).__name__}")
        self.original = original


class PluginExecutionClosed(RuntimeError):
    pass


class PluginExecutionUnavailable(RuntimeError):
    pass


class PluginExecutionOverloaded(PluginExecutionUnavailable):
    pass


class PluginExecutionTimeout(TimeoutError):
    pass


@dataclass(frozen=True)
class PluginDrainResult:
    pending_callbacks: int

    @property
    def drained(self) -> bool:
        return self.pending_callbacks == 0


@dataclass(eq=False)
class ExecutionScope:
    gate        : PluginExecutionGate
    allow_closed: bool
    # 这次回调必须在什么时刻之前返回（事件循环时钟）；不限时为 None
    deadline: float | None
    active  : bool = True


current_scope: ContextVar[ExecutionScope | None] = ContextVar(
    "xiaoqing_current_plugin_execution_scope", default=None
)


class PluginSyncBroker:
    # 所有插件共用一个先进先出队列，线程真正结束才允许下一项进入线程池。
    def __init__(
        self,
        *,
        max_workers: int        = DEFAULT_SYNC_WORKERS,
        global_queue_limit: int = DEFAULT_GLOBAL_SYNC_QUEUE_LIMIT,
        thread_name_prefix: str = "xiaoqing-plugin",
    ):
        if (
            type(max_workers) is not int
            or max_workers < 1
            or type(global_queue_limit) is not int
            or global_queue_limit < 1
        ):
            raise ValueError("worker and queue limits must be positive integers")
        self._workers  = max_workers
        self._limit    = global_queue_limit
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers, thread_name_prefix=thread_name_prefix
        )
        self._lock                                                      = threading.RLock()
        self._slots: dict[ConcurrentFuture[Any], ExecutionScope | None] = {}
        self.closed                                                     = False

    @property
    def drained(self) -> bool:
        with self._lock:
            return not self._slots

    @property
    def running_callbacks(self) -> int:
        with self._lock:
            return sum(job.running() for job in self._slots)

    @property
    def queued_callbacks(self) -> int:
        with self._lock:
            return sum(not job.running() and not job.done() for job in self._slots)

    def configure(self, *, global_queue_limit: int) -> None:
        with self._lock:
            self._limit = global_queue_limit

    def close_gate_admission(self, gate: PluginExecutionGate) -> None:
        with self._lock:
            for future, owner in self._slots.items():
                if owner is not None and owner.gate is gate:
                    future.cancel()

    def end_scope(self, scope: ExecutionScope) -> tuple[ConcurrentFuture[Any], ...]:
        with self._lock:
            scope.active = False
            jobs         = [future for future, owner in self._slots.items() if owner is scope]
            for future in jobs:
                future.cancel()
            return tuple(future for future in jobs if not future.done())

    def submit(
        self, callback: Callable[[], Any], scope: ExecutionScope | None
    ) -> ConcurrentFuture[Any]:
        with self._lock:
            if self.closed or (
                scope and (not scope.active or scope.gate.closed and not scope.allow_closed)
            ):
                raise PluginExecutionClosed("plugin execution is closed")
            if len(self._slots) >= self._workers + self._limit:
                raise PluginExecutionOverloaded("plugin sync queue is full")
            future: ConcurrentFuture[Any] = ConcurrentFuture()
            self._slots[future]           = scope
            try:
                self._executor.submit(self._execute, future, callback)
            except BaseException:
                del self._slots[future]
                raise
            return future

    def _execute(self, future: ConcurrentFuture[Any], callback: Callable[[], Any]) -> None:
        try:
            if future.set_running_or_notify_cancel():
                try:
                    future.set_result(callback())
                except BaseException as exc:
                    future.set_exception(
                        exc if isinstance(exc, Exception) else PluginCallbackFatalError(exc)
                    )
        finally:
            # 包括已取消的排队项，线程从执行器队列实际取走它后才归还容量。
            with self._lock:
                del self._slots[future]

    async def close(self, *, timeout_seconds: float | None = None) -> PluginDrainResult:
        start   = time.monotonic()
        timeout = DEFAULT_DRAIN_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
        with self._lock:
            self.closed = True
            for future in self._slots:
                future.cancel()
            self._executor.shutdown(wait=False)
        while not self.drained and time.monotonic() - start < timeout:
            await asyncio.sleep(0.01)
        with self._lock:
            return PluginDrainResult(len(self._slots))


default_sync_broker = PluginSyncBroker()


def current_callback_deadline() -> float | None:
    scope = current_scope.get()
    return scope.deadline if scope is not None and scope.active else None


async def offload_plugin_sync(callback: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    scope  = current_scope.get()
    broker = scope.gate.sync_broker if scope else default_sync_broker
    run    = functools.partial(
        contextvars.copy_context().run, functools.partial(callback, *args, **kwargs)
    )
    future = broker.submit(run, scope)
    return await asyncio.wrap_future(future)
