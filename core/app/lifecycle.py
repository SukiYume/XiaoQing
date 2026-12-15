"""按依赖顺序启动和停止应用。"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING

import aiohttp

from core.shared.constants import (
    DEFAULT_HTTP_CONNECT_TIMEOUT_SECONDS,
    DEFAULT_HTTP_KEEPALIVE_SECONDS,
    DEFAULT_HTTP_TIMEOUT_SECONDS,
)
from core.shared.log import LogEvent, asyncio_exception_handler

if TYPE_CHECKING:
    from core.app.config import ConfigManager
    from core.app.plugin_context import PluginContextFactory
    from core.app.web import WebHost
    from core.channels.base import ChannelRuntime
    from core.channels.registry import ChannelManager
    from core.runtime.plugin_manager import PluginManager
    from core.runtime.scheduler import SchedulerManager
    from core.sdk.session import SessionManager

logger = logging.getLogger(__name__)


class AppLifecycleMixin:
    # 由组合类实际提供的成员；这里只为类型检查声明，运行时不存在。
    if TYPE_CHECKING:
        channel_manager      : ChannelManager
        config_manager       : ConfigManager
        plugin_context       : PluginContextFactory
        plugin_manager       : PluginManager
        scheduler            : SchedulerManager
        session_manager      : SessionManager
        web                  : WebHost
        http_session         : aiohttp.ClientSession | None
        shutdown_errors      : list[str]  # 停止时没有收尾的步骤，供进程入口决定退出码
        _session_cleanup_task: asyncio.Task[None] | None
        _stopping            : bool

        def channel_runtime(self, session: aiohttp.ClientSession) -> ChannelRuntime: ...
        def _reschedule(self) -> None: ...

    async def start(self) -> None:
        """启动一次。中途失败时抛出原因，已经建好的资源由 ``stop`` 回收。"""

        # 这个事件循环上没人取的任务异常、回调异常和未关闭的资源交给日志系统记录：
        # asyncio 自带的处理器会把异常消息拼进日志。
        asyncio.get_running_loop().set_exception_handler(asyncio_exception_handler)
        self.http_session = aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(keepalive_timeout=DEFAULT_HTTP_KEEPALIVE_SECONDS),
            timeout=aiohttp.ClientTimeout(
                total=DEFAULT_HTTP_TIMEOUT_SECONDS, connect=DEFAULT_HTTP_CONNECT_TIMEOUT_SECONDS
            ),
        )
        await self.plugin_manager.load_all()
        await self.plugin_context.check_static_links()
        await self.web.start()
        self.scheduler.ensure_started()
        self._reschedule()
        self._session_cleanup_task = asyncio.create_task(self._cleanup_sessions_loop())
        await self.channel_manager.start(
            self.config_manager.config.get("channels", {}),
            self.config_manager.channel_credentials,
            self.channel_runtime(self.http_session),
        )

    async def stop(self) -> None:
        """先停入口，再停被它们用到的部分；某一步失败时记下来，继续收尾其余部分。"""

        self._stopping = True
        logger.info(LogEvent("shutdown.start"))
        for name, step in (
            ("sessions", self._stop_session_cleanup),
            ("web", self.web.stop),
            ("channels", self.channel_manager.stop),
            ("scheduler", self.scheduler.shutdown_async),
            ("plugins", self._stop_plugins),
            ("http_session", self._close_http_session),
        ):
            try:
                await step()
            except Exception as exc:
                self.shutdown_errors.append(f"{name}: {type(exc).__name__}: {exc}")
                logger.exception(LogEvent("shutdown.step.failed", step=name))
        if self.shutdown_errors:
            logger.error(LogEvent("shutdown.incomplete", errors=len(self.shutdown_errors)))
        else:
            logger.info(LogEvent("shutdown.done"))

    async def _stop_plugins(self) -> None:
        """所有插件共用一个排空期限；一个插件停不下来，不影响其他插件收尾。"""

        manager  = self.plugin_manager
        deadline = time.monotonic() + manager.execution_drain_timeout_seconds
        for name in manager.list_plugins():
            try:
                await manager.unload_plugin(
                    name, drain_timeout_seconds=max(0.0, deadline - time.monotonic())
                )
            except Exception as exc:
                self.shutdown_errors.append(f"plugin {name}: {type(exc).__name__}: {exc}")
                logger.exception(LogEvent("shutdown.plugin.failed", plugin=name))
        if pending := manager.list_plugins():
            raise RuntimeError(f"plugin drain incomplete: {', '.join(pending)}")
        result = await manager.close(timeout_seconds=max(0.0, deadline - time.monotonic()))
        if not result.drained:
            raise RuntimeError(f"sync broker drain incomplete; pending={result.pending_callbacks}")

    async def _close_http_session(self) -> None:
        if self.http_session is not None:
            await self.http_session.close()

    async def _stop_session_cleanup(self) -> None:
        if self._session_cleanup_task is not None:
            self._session_cleanup_task.cancel()
            await asyncio.wait({self._session_cleanup_task})

    async def _cleanup_sessions_loop(self) -> None:
        while True:
            try:
                await self.session_manager.cleanup_expired()
            except Exception as exc:
                logger.warning(LogEvent("sessions.cleanup.failed", error=exc))
            await asyncio.sleep(60)
