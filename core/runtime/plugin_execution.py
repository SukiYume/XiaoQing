# 插件回调共享有界线程池，超时和取消后仍跟踪实际工作。
from __future__ import annotations

import asyncio
import functools
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from concurrent.futures import Future as ConcurrentFuture
from dataclasses import dataclass, replace
from typing import Any, Literal, TypeVar

from pydantic import ValidationError

from core.runtime.config import PluginExecutionSettings
from core.sdk.execution import (
    DEFAULT_DRAIN_TIMEOUT_SECONDS,
    ExecutionScope,
    PluginCallbackFatalError,
    PluginDrainResult,
    PluginExecutionClosed,
    PluginExecutionOverloaded,
    PluginExecutionTimeout,
    PluginExecutionUnavailable,
    PluginSyncBroker,
    current_scope,
    default_sync_broker,
)

PluginConcurrency = Literal["parallel", "sequential"]
T                 = TypeVar("T")
logger            = logging.getLogger(__name__)


@dataclass(frozen=True)
class PluginExecutionPolicy:
    timeout_seconds      : float | None = 60.0
    parallel_limit       : int          = 4
    admission_queue_limit: int          = 64
    drain_timeout_seconds: float        = DEFAULT_DRAIN_TIMEOUT_SECONDS

    @classmethod
    def from_mapping(
        cls, values: Mapping[str, Any] | None, *, fallback: PluginExecutionPolicy | None = None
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
        self.sync_broker = sync_broker or default_sync_broker
        capacity = 1 if mode == "sequential" else self.policy.parallel_limit
        self._semaphore = asyncio.Semaphore(capacity)
        self._limit = capacity + self.policy.admission_queue_limit
        self.closed = False
        self._tasks: dict[asyncio.Task[Any], asyncio.Task[Any]] = {}
        self._detached: set[asyncio.Task[Any]] = set()
        self._capacity = capacity
        self._held: dict[ExecutionScope, tuple[ConcurrentFuture[Any], ...]] = {}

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

    def _release_slot(self, scope: ExecutionScope, _done: asyncio.Future[Any]) -> None:
        del self._held[scope]
        self._semaphore.release()

    def _finished(self, task: asyncio.Task[Any]) -> None:
        self._tasks.pop(task, None)
        self._detached.discard(task)
        if not task.cancelled():
            task.exception()

    async def _invoke(self, operation: Callable[[], Awaitable[T]], scope: ExecutionScope) -> T:
        await self._semaphore.acquire()
        token = current_scope.set(scope)
        try:
            if self.closed and not scope.allow_closed:
                raise PluginExecutionClosed("plugin is unloading")
            return await operation()
        except (Exception, asyncio.CancelledError):
            raise
        except BaseException as exc:
            raise PluginCallbackFatalError(exc) from None
        finally:
            current_scope.reset(token)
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
        scope             = ExecutionScope(self, allow_closed, deadline)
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
