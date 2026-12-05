# 插件回调共享有界线程池，超时和取消后仍跟踪实际工作。
from __future__ import annotations

import asyncio
import contextvars
import functools
import logging
import threading
import time
from collections.abc import Awaitable, Callable, Mapping
from concurrent.futures import Future as ConcurrentFuture
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import Any, Literal, TypeVar

from pydantic import ValidationError

from .config import PluginExecutionSettings

PluginConcurrency = Literal["parallel", "sequential"]
T                 = TypeVar("T")
logger            = logging.getLogger(__name__)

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
class PluginExecutionPolicy:
    timeout_seconds      : float | None = 60.0
    parallel_limit       : int          = 4
    admission_queue_limit: int          = 64
    drain_timeout_seconds: float        = DEFAULT_DRAIN_TIMEOUT_SECONDS

    @classmethod
    def from_mapping(
        cls,
        values: Mapping[str, Any] | None,
        *,
        fallback: PluginExecutionPolicy | None = None,
    ) -> PluginExecutionPolicy:
        base     = fallback or cls()
        settings = {
            k: v for k, v in (values or {}).items() if k in PluginExecutionSettings.model_fields
        }
        try:
            validated = PluginExecutionSettings.model_validate(settings).model_dump(
                exclude_unset=True
            )
        except ValidationError:
            return base
        if validated.get("timeout_seconds") == 0:
            validated["timeout_seconds"] = None
        return replace(base, **validated)


@dataclass(frozen=True)
class PluginDrainResult:
    pending_callbacks: int

    @property
    def drained(self) -> bool:
        return self.pending_callbacks == 0


@dataclass(eq=False)
class _PluginExecutionScope:
    gate        : PluginExecutionGate
    allow_closed: bool
    # 这次回调必须在什么时刻之前返回（事件循环时钟）；不限时为 None
    deadline: float | None
    active  : bool = True


_CURRENT_EXECUTION_SCOPE: ContextVar[_PluginExecutionScope | None] = ContextVar(
    "xiaoqing_current_plugin_execution_scope",
    default=None,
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
        self._lock                                                             = threading.RLock()
        self._slots: dict[ConcurrentFuture[Any], _PluginExecutionScope | None] = {}
        self.closed                                                            = False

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

    def end_scope(self, scope: _PluginExecutionScope) -> tuple[ConcurrentFuture[Any], ...]:
        with self._lock:
            scope.active = False
            jobs         = [future for future, owner in self._slots.items() if owner is scope]
            for future in jobs:
                future.cancel()
            return tuple(future for future in jobs if not future.done())

    def submit(
        self, callback: Callable[[], Any], scope: _PluginExecutionScope | None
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


_FALLBACK_SYNC_BROKER = PluginSyncBroker()


class PluginExecutionGate:
    """同一任务覆盖排队和执行。限时返回后仍持有未退出任务及线程的记录。"""

    def __init__(
        self,
        mode: PluginConcurrency,
        *,
        plugin_name: str                     = "<unknown>",
        policy: PluginExecutionPolicy | None = None,
        sync_broker: PluginSyncBroker | None = None,
    ) -> None:
        if mode not in {"parallel", "sequential"}:
            raise ValueError(f"unsupported plugin concurrency mode: {mode}")
        self.mode = mode
        self.plugin_name = plugin_name
        self.policy = policy or PluginExecutionPolicy()
        self.sync_broker = sync_broker or _FALLBACK_SYNC_BROKER
        capacity = 1 if mode == "sequential" else self.policy.parallel_limit
        self._semaphore = asyncio.Semaphore(capacity)
        self._limit = capacity + self.policy.admission_queue_limit
        self.closed = False
        self._tasks: dict[asyncio.Task[Any], asyncio.Task[Any]] = {}
        self._detached: set[asyncio.Task[Any]] = set()
        self._capacity = capacity
        self._held: dict[_PluginExecutionScope, tuple[ConcurrentFuture[Any], ...]] = {}

    @property
    def pending_sync_callbacks(self) -> int:
        with self.sync_broker._lock:
            return sum(
                scope is not None and scope.gate is self and not future.done()
                for future, scope in self.sync_broker._slots.items()
            )

    @property
    def admitted_operations(self) -> int:
        return len(self._tasks)

    @property
    def drained(self) -> bool:
        return not self._tasks and not self.pending_sync_callbacks

    def close_admission(self) -> None:
        with self.sync_broker._lock:
            self.closed = True
            self.sync_broker.close_gate_admission(self)

    def _check_access(self, allow_closed: bool) -> None:
        if allow_closed:
            return
        if self.closed:
            raise PluginExecutionClosed("plugin is unloading")
        detached = sum(not task.done() for task in self._detached)
        held     = sum(any(not future.done() for future in jobs) for jobs in self._held.values())
        if detached + held >= self._capacity:
            raise PluginExecutionUnavailable("previous plugin callback is still running")

    def _release_slot(self, scope: _PluginExecutionScope, _done: asyncio.Future[Any]) -> None:
        del self._held[scope]
        self._semaphore.release()

    def _finished(self, task: asyncio.Task[Any]) -> None:
        self._tasks.pop(task, None)
        self._detached.discard(task)
        if not task.cancelled():
            task.exception()

    async def _invoke(
        self, operation: Callable[[], Awaitable[T]], scope: _PluginExecutionScope
    ) -> T:
        await self._semaphore.acquire()
        token = _CURRENT_EXECUTION_SCOPE.set(scope)
        try:
            if self.closed and not scope.allow_closed:
                raise PluginExecutionClosed("plugin is unloading")
            return await operation()
        except (Exception, asyncio.CancelledError):
            raise
        except BaseException as exc:
            raise PluginCallbackFatalError(exc) from None
        finally:
            _CURRENT_EXECUTION_SCOPE.reset(token)
            jobs = self.sync_broker.end_scope(scope)
            if jobs:
                # 父回调退出后，子任务发起的同步工作仍占用本次调用的一个插件名额。
                self._held[scope] = jobs
                settled           = asyncio.gather(
                    *(asyncio.wrap_future(f) for f in jobs), return_exceptions=True
                )
                settled.add_done_callback(functools.partial(self._release_slot, scope))
            else:
                self._semaphore.release()

    async def run(self, operation: Callable[[], Awaitable[T]], *, allow_closed: bool = False) -> T:
        self._check_access(allow_closed)
        if len(self._tasks) >= self._limit:
            raise PluginExecutionOverloaded(
                f"plugin admission queue is full: plugin={self.plugin_name}"
            )
        caller = asyncio.current_task()
        assert caller is not None
        timeout           = self.policy.timeout_seconds
        deadline          = None if timeout is None else asyncio.get_running_loop().time() + timeout
        scope             = _PluginExecutionScope(self, allow_closed, deadline)
        task              = asyncio.create_task(self._invoke(operation, scope))
        self._tasks[task] = caller
        task.add_done_callback(self._finished)
        try:
            async with asyncio.timeout_at(deadline):
                return await asyncio.shield(task)
        except (TimeoutError, asyncio.CancelledError) as exc:
            if not task.done():
                self.sync_broker.end_scope(scope)
                self._detached.add(task)
                task.cancel()
                await asyncio.sleep(0)
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise PluginExecutionTimeout("plugin callback timed out") from exc

    async def close(self, *, timeout_seconds: float | None = None) -> PluginDrainResult:
        self.close_admission()
        start    = time.monotonic()
        timeout  = self.policy.drain_timeout_seconds if timeout_seconds is None else timeout_seconds
        deadline = start + max(0, timeout)
        current  = asyncio.current_task()
        for task in set(self._tasks) | set(self._tasks.values()):
            if task is not current and not task.done():
                task.cancel()
        while True:
            pending   = sum(not task.done() and task is not current for task in self._tasks)
            threads   = self.pending_sync_callbacks
            remaining = deadline - time.monotonic()
            if not (threads or pending) or remaining <= 0:
                return PluginDrainResult(threads + pending)
            await asyncio.sleep(min(remaining, 0.01))


async def invoke_loaded_plugin(
    plugin: Any, operation: Callable[[], Awaitable[T]], *, allow_closed: bool = False
) -> T:
    gate = getattr(plugin, "execution_gate", None)
    if isinstance(gate, PluginExecutionGate):
        return await gate.run(operation, allow_closed=allow_closed)
    return await operation()


def current_callback_deadline() -> float | None:
    scope = _CURRENT_EXECUTION_SCOPE.get()
    return scope.deadline if scope is not None and scope.active else None


async def offload_plugin_sync(callback: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    scope = _CURRENT_EXECUTION_SCOPE.get()
    if scope is not None and not scope.active:
        raise PluginExecutionClosed("plugin execution scope is no longer active")
    gate   = scope.gate if scope else None
    broker = gate.sync_broker if gate else _FALLBACK_SYNC_BROKER
    run    = functools.partial(
        contextvars.copy_context().run, functools.partial(callback, *args, **kwargs)
    )
    future = broker.submit(run, scope)
    return await asyncio.wrap_future(future)
