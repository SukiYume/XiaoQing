"""按依赖顺序启动和停止应用，并保留尚未收尾的资源。"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from enum import Enum
from typing import TYPE_CHECKING, Any

import aiohttp

from .config import ConfigManager, ConfigSnapshot, ConfigSourceStatus
from .constants import (
    DEFAULT_HTTP_CONNECT_TIMEOUT_SECONDS,
    DEFAULT_HTTP_KEEPALIVE_SECONDS,
    DEFAULT_HTTP_TIMEOUT_SECONDS,
)
from .lifecycle import DeferredCancellation as _DeferredCancellation
from .lifecycle import await_owned_task as _await_owned_task
from .lifecycle import run_owned_operation as _run_owned_operation
from .log import LogEvent, asyncio_exception_handler
from .onebot import OneBotHttpSender
from .server import InboundManager

if TYPE_CHECKING:
    from .onebot import OneBotWsClient
    from .plugin_manager import PluginManager
    from .scheduler import SchedulerManager
    from .session import SessionManager

logger = logging.getLogger(__name__)


def _transport_token(snapshot: ConfigSnapshot, key: str) -> tuple[str, bool]:
    if snapshot.secrets_status is not ConfigSourceStatus.VALID:
        return "", False
    token = snapshot.secrets.get(key, "")
    if type(token) is not str:
        logger.error(
            LogEvent("secrets.token.invalid_type", field=key, value_type=type(token).__name__)
        )
        return "", False
    return token, True


class _AppLifecycleState(Enum):
    NEW      = "new"
    STARTING = "starting"
    RUNNING  = "running"
    STOPPING = "stopping"
    STOPPED  = "stopped"
    FAILED   = "failed"


class ApplicationLifecycleFatalError(RuntimeError):
    """子任务中的致命异常由普通异常承载，便于等待资源收敛再传播。"""

    def __init__(self, original: BaseException) -> None:
        super().__init__(f"application lifecycle failed: {type(original).__name__}: {original}")
        self.original = original


async def _run_background_operation(operation_factory: Callable[[], Awaitable[Any]]) -> Any:
    try:
        return await operation_factory()
    except (asyncio.CancelledError, Exception):
        # 普通异常和取消保持原样，只包装 KeyboardInterrupt 这类致命异常。
        raise
    except BaseException as exc:
        raise ApplicationLifecycleFatalError(exc) from None


class AppLifecycleMixin:
    """串行管理启动所有权、控制面任务和逆序资源回收。"""

    if TYPE_CHECKING:
        _lifecycle_lock: Any

        async def _start_transports(self, config: Mapping[str, Any]) -> None:
            raise NotImplementedError

        def _reschedule(self) -> None:
            raise NotImplementedError

    _background_task_stop_timeout_seconds: float
    _last_shutdown_errors                : tuple[str, ...]
    _lifecycle_state                     : _AppLifecycleState
    _session_cleanup_task                : asyncio.Task[None] | None
    _shutdown_task                       : asyncio.Task[None] | None
    _stopping                            : bool
    http_sender                          : OneBotHttpSender | None
    http_session                         : aiohttp.ClientSession | None
    inbound_manager                      : InboundManager | None
    config_manager                       : ConfigManager
    plugin_manager                       : PluginManager
    ws_client                            : OneBotWsClient | None
    scheduler                            : SchedulerManager
    session_manager                      : SessionManager
    _ws_client_task                      : asyncio.Task[None] | None
    _runtime_onebot_token                : str
    _runtime_onebot_credentials_trusted  : bool

    @property
    def shutdown_errors(self) -> tuple[str, ...]:
        """返回最近一次关闭的失败快照，供进程入口判断退出状态。"""
        return self._last_shutdown_errors

    async def start(self) -> None:
        # 这个事件循环上没人取的任务异常、回调异常和未关闭的资源交给日志系统记录：
        # asyncio 自带的处理器会把异常消息拼进日志。
        asyncio.get_running_loop().set_exception_handler(asyncio_exception_handler)
        async with self._lifecycle_lock.get():
            if not self._stopping and self._lifecycle_state is _AppLifecycleState.RUNNING:
                return
            if self._stopping or self._lifecycle_state is not _AppLifecycleState.NEW:
                raise RuntimeError(
                    f"Cannot start application in lifecycle state {self._lifecycle_state.value}"
                )

            self._lifecycle_state      = _AppLifecycleState.STARTING
            self._last_shutdown_errors = ()
            try:
                await self._start_runtime()
            except BaseException as start_error:
                self._stopping             = True
                rollback_errors: list[str] = []
                deferred_cancellation      = _DeferredCancellation()
                cleanup_task               = asyncio.create_task(
                    _run_owned_operation(lambda: self._cleanup_runtime(rollback_errors))
                )
                try:
                    await _await_owned_task(cleanup_task, deferred_cancellation)
                except BaseException as cleanup_exc:
                    rollback_errors.append(
                        f"rollback task: {type(cleanup_exc).__name__}: {cleanup_exc}"
                    )
                    logger.exception(LogEvent("startup.rollback.failed"), exc_info=cleanup_exc)
                self._last_shutdown_errors = tuple(rollback_errors)
                if rollback_errors:
                    self._lifecycle_state = _AppLifecycleState.FAILED
                    logger.error(
                        LogEvent("startup.rollback.incomplete", errors=len(rollback_errors))
                    )
                else:
                    self._lifecycle_state = _AppLifecycleState.NEW
                    self._stopping        = self._shutdown_task is not None
                if isinstance(start_error, asyncio.CancelledError):
                    raise
                deferred_cancellation.raise_if_requested(cause=start_error)
                if isinstance(start_error, Exception):
                    raise
                raise ApplicationLifecycleFatalError(start_error) from None

            self._lifecycle_state = _AppLifecycleState.RUNNING

    async def _start_runtime(self) -> None:
        config            = self.config_manager.config
        self.http_session = aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(keepalive_timeout=DEFAULT_HTTP_KEEPALIVE_SECONDS),
            timeout=aiohttp.ClientTimeout(
                total   = DEFAULT_HTTP_TIMEOUT_SECONDS,
                connect = DEFAULT_HTTP_CONNECT_TIMEOUT_SECONDS,
            ),
        )

        await self.plugin_manager.load_all()
        self.scheduler.ensure_started()
        self._reschedule()

        self._session_cleanup_task = asyncio.create_task(
            _run_background_operation(self._cleanup_sessions_loop)
        )

        http_base = str(config.get("onebot_http_base") or "").strip()
        if http_base:
            self.http_sender = OneBotHttpSender(
                http_base,
                self._runtime_onebot_token,
                self.http_session,
                credentials_trusted=self._runtime_onebot_credentials_trusted,
            )
        await self._start_transports(config)

    async def stop(self) -> None:
        """优雅停止应用，并让并发调用共享同一次关停。"""
        task = self._shutdown_task
        if task is None or (
            task.done() and self._lifecycle_state is not _AppLifecycleState.STOPPED
        ):
            # 先冻结所有会重建运行时组件的入口，再异步执行逐阶段清理。
            self._stopping      = True
            task                = asyncio.create_task(_run_owned_operation(self._stop_async))
            self._shutdown_task = task

        if task is asyncio.current_task():
            return
        try:
            await asyncio.shield(task)
        finally:
            if (
                task.done()
                and self._shutdown_task is task
                and self._lifecycle_state is not _AppLifecycleState.STOPPED
            ):
                self._shutdown_task = None

    async def _stop_async(self) -> None:
        async with self._lifecycle_lock.get():
            if self._lifecycle_state is _AppLifecycleState.STOPPED:
                return
            self._lifecycle_state = _AppLifecycleState.STOPPING
            logger.info(LogEvent("shutdown.start"))
            errors: list[str] = []
            await self._cleanup_runtime(errors)

            self._last_shutdown_errors = tuple(errors)
            if errors:
                self._lifecycle_state = _AppLifecycleState.FAILED
                logger.error(LogEvent("shutdown.incomplete", errors=len(errors)))
            else:
                self._lifecycle_state = _AppLifecycleState.STOPPED
                logger.info(LogEvent("shutdown.done"))

    async def _cleanup_runtime(self, errors: list[str]) -> None:
        """按依赖顺序释放资源，保留下游尚在使用的所有者以便重试。"""
        if not await self._run_shutdown_step(
            "session maintenance", lambda: self._cancel_task("_session_cleanup_task"), errors
        ):
            return

        # 两个入口都停止接纳并排空后，才能释放回调依赖的调度器、插件与共享连接。
        inbound = await self._run_shutdown_step(
            "inbound server", self._stop_inbound_manager, errors
        )
        ws = await self._run_shutdown_step("WebSocket client", self._stop_ws_client, errors)
        if not (inbound and ws):
            errors.append("cleanup deferred until ingress shutdown converges")
            return
        if not await self._run_shutdown_step("scheduler", self._stop_scheduler, errors):
            errors.append("cleanup deferred until scheduler shutdown converges")
            return
        if not await self._unload_plugins_for_shutdown(errors):
            errors.append("HTTP cleanup deferred until plugin shutdown converges")
            return
        await self._run_shutdown_step("HTTP session", self._close_http_session, errors)

    async def _run_shutdown_step(
        self,
        name: str,
        operation: Callable[[], Awaitable[None]],
        errors: list[str],
    ) -> bool:
        """执行关停阶段，失败时记录原因并保留资源。"""
        try:
            await operation()
        except BaseException as exc:
            errors.append(f"{name}: {type(exc).__name__}: {exc}")
            logger.exception(LogEvent("shutdown.step.failed", step=name.replace(" ", "_")))
            return False
        return True

    async def _stop_inbound_manager(self) -> None:
        if self.inbound_manager is not None:
            await self.inbound_manager.stop()
            self.inbound_manager = None
            logger.info(LogEvent("inbound.stopped"))

    async def _stop_ws_client(self) -> None:
        # 客户端持有在途处理和套接字关闭任务，并用应用的剩余预算等待它们退出。
        if self.ws_client is not None:
            await self.ws_client.stop(timeout_seconds=self._background_task_stop_timeout_seconds)
            self.ws_client = None
        # 监听任务可能刚刚创建，尚未进入客户端的连接循环。
        await self._cancel_task("_ws_client_task")

    async def _stop_scheduler(self) -> None:
        await self.scheduler.shutdown_async(wait=True)
        logger.info(LogEvent("scheduler.stopped"))

    async def _unload_plugins_for_shutdown(self, errors: list[str]) -> bool:
        manager  = self.plugin_manager
        deadline = time.monotonic() + manager.execution_drain_timeout_seconds
        stage    = "plugin list"
        try:
            for name in manager.list_runtime_plugins():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RuntimeError("plugin shutdown budget exhausted")
                try:
                    await asyncio.wait_for(
                        manager.unload_plugin(name, drain_timeout_seconds=remaining), remaining
                    )
                except BaseException as exc:
                    errors.append(f"plugin {name}: {type(exc).__name__}: {exc}")
                    logger.exception(LogEvent("shutdown.plugin.failed", plugin=name))
            pending = manager.list_runtime_plugins()
            if pending:
                raise RuntimeError(f"plugin drain incomplete: {', '.join(pending)}")
            stage     = "plugin sync broker"
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("plugin shutdown budget exhausted")
            result = await asyncio.wait_for(manager.close(timeout_seconds=remaining), remaining)
            if not result.drained:
                raise RuntimeError(
                    f"sync broker drain incomplete; pending={result.pending_callbacks}"
                )
        except BaseException as exc:
            errors.append(f"{stage}: {type(exc).__name__}: {exc}")
            logger.exception(LogEvent("shutdown.plugins.drain_failed"))
            return False
        return True

    async def _close_http_session(self) -> None:
        if self.http_session is not None:
            await self.http_session.close()
            self.http_session = None
            logger.info(LogEvent("http_session.closed"))
        self.http_sender = None

    async def _cancel_task(self, attr_name: str) -> None:
        task = getattr(self, attr_name, None)
        if not task:
            return
        if task is asyncio.current_task():
            logger.warning(LogEvent("shutdown.task.skip_current", task=attr_name))
            raise RuntimeError(f"cannot synchronously stop current task {attr_name}")
        task.cancel()
        _done, pending = await asyncio.wait(
            {task},
            timeout=self._background_task_stop_timeout_seconds,
        )
        if pending:
            raise RuntimeError(
                f"task {attr_name} did not finish after cancellation within "
                f"{self._background_task_stop_timeout_seconds:.3f}s"
            )
        try:
            task.result()
        except asyncio.CancelledError:
            pass
        finally:
            if getattr(self, attr_name, None) is task:
                setattr(self, attr_name, None)

    async def _cleanup_sessions_loop(self) -> None:
        while True:
            try:
                await self.session_manager.cleanup_expired()
            except Exception as exc:
                logger.warning(LogEvent("sessions.cleanup.failed", error=exc))
            await asyncio.sleep(60)
