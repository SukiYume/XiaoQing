"""XiaoQing 主应用：组装配置、插件、调度、会话与 OneBot 收发链路。

生命周期、插件上下文、OneBot 收发与定时调度分别由四个模块承担。"""

import asyncio
import logging
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

import aiohttp

from .app_delivery import AppDeliveryMixin
from .app_lifecycle import (
    _PLUGIN_WATCH_RESTART_BASE_DELAY_SECONDS,
    _PLUGIN_WATCH_RESTART_MAX_DELAY_SECONDS,
    _PLUGIN_WATCH_STABLE_RESET_SECONDS,
    ApplicationLifecycleFatalError,
    AppLifecycleMixin,
    InboundReconcileError,
    _AppLifecycleState,
    _ConfigApplyOwner,
    _inbound_credentials,
    _onebot_credentials,
    _run_background_operation,
    _runtime_max_concurrency,
    _runtime_plugin_poll_interval,
    _runtime_session_timeout,
    _runtime_timezone,
    _trusted_secrets,
)
from .app_plugin_context import AppPluginContextMixin
from .app_scheduling import AppSchedulingMixin
from .capabilities import AppIdentityService
from .config import ConfigManager, ConfigSnapshot, ConfigSourceStatus
from .constants import DEFAULT_PLUGIN_POLL_INTERVAL_SECONDS
from .dispatcher import AdjustableSemaphore, Dispatcher
from .exceptions import ConfigLoadError
from .inbound_backlog import InboundBacklog
from .interfaces import (
    PluginSettingsSnapshot,
)
from .lifecycle import LazyAsyncLock as _LazyAsyncLock
from .log import LogEvent, LoggingSettings, setup_logging
from .metrics import MetricsCollector
from .onebot import (
    OneBotHttpSender,
    OneBotWsClient,
)
from .plugin_manager import PluginManager
from .router import CommandRouter
from .scheduled_settlements import ScheduledSettlements
from .scheduler import SchedulerManager
from .server import InboundManager
from .session import SessionManager
from .user_schedules import UserScheduleBook

logger = logging.getLogger(__name__)

__all__ = [
    "ApplicationLifecycleFatalError",
    "InboundReconcileError",
    "XiaoQingApp",
]


class XiaoQingApp(
    AppLifecycleMixin,
    AppPluginContextMixin,
    AppDeliveryMixin,
    AppSchedulingMixin,
):
    """XiaoQing 主应用类"""

    def __init__(
        self,
        root: Path,
        plugins_dir: Path | None = None,
    ) -> None:
        # root 是运行目录（config/、data/、logs/）；插件代码默认在它下面的 plugins/，
        # 装成 wheel 后由入口传入安装位置。
        self.root: Path = root

        # 加载配置。首次读取没有可沿用的有效配置：缺失、损坏、读不了都不启动，
        # 具体原因（校验失败时是字段路径和错误类型）ConfigManager 已经记进日志。
        self.config_manager: ConfigManager = ConfigManager(
            root / "config" / "config.json",
            root / "config" / "secrets.json",
        )
        config_status = self.config_manager.snapshot().config_status
        if config_status is not ConfigSourceStatus.VALID:
            raise ConfigLoadError(f"config.json is {config_status.value}")
        self._plugin_settings_cache: dict[tuple[str, int], PluginSettingsSnapshot] = {}
        self._plugin_settings_cache_revision: int | None                           = None

        # 按配置换上日志出口；日志目录建不了时异常抛出，进程入口先装的控制台出口仍在
        setup_logging(
            LoggingSettings.model_validate(self.config_manager.config.get("logging", {})),
            root / "logs",
        )

        # HTTP 会话（共享）
        self.http_session: aiohttp.ClientSession | None = None

        # OneBot 通信
        self.http_sender: OneBotHttpSender | None   = None
        self.ws_client: OneBotWsClient | None       = None
        self.inbound_manager: InboundManager | None = None
        # 已到达、还没开始处理的消息：两个入站通道登记，聊天插件据此判断对方是不是还在接着说。
        self.inbound_backlog  = InboundBacklog()
        self.identity_service = AppIdentityService()

        # 核心组件
        self.router: CommandRouter = CommandRouter()
        self.plugins_dir: Path     = plugins_dir or root / "plugins"
        poll_interval              = _runtime_plugin_poll_interval(self.config_manager.config)
        # data_root 写相对路径时从运行目录算起；写绝对路径时拼接结果就是它本身。
        data_root = root / self.config_manager.config.get("data_root", "data")
        self.plugin_manager: PluginManager = PluginManager(
            self.plugins_dir,
            self.router,
            self._build_plugin_context,
            poll_interval = poll_interval,
            data_root     = data_root,
        )
        self.plugin_manager.configure_execution(
            self.config_manager.config.get("plugin_execution", {})
        )
        self.scheduler: SchedulerManager = SchedulerManager(
            _runtime_timezone(self.config_manager.config)
        )
        # 用户自己的定时任务：和插件数据放在同一个数据目录下，插件目录名不会和它重名。
        self.user_schedules = UserScheduleBook(
            self.plugin_manager.data_root / "user_schedules.json"
        )
        # 忘掉一个范围时待清表的读改写。
        self._forget_lock              = _LazyAsyncLock()
        self.metrics: MetricsCollector = MetricsCollector()

        # 会话管理器（用于多轮对话）
        session_timeout = _runtime_session_timeout(self.config_manager.config)
        self.session_manager: SessionManager = SessionManager(default_timeout=session_timeout)

        # 消息分发器
        concurrency                  = _runtime_max_concurrency(self.config_manager.config)
        self._dispatcher_concurrency = concurrency
        semaphore                    = AdjustableSemaphore(concurrency)

        self.dispatcher: Dispatcher = Dispatcher(
            self.router,
            self,
            self.plugin_manager,
            self.identity_service,
            self.plugin_manager.build_context,
            semaphore,
            self.session_manager,
            self.metrics,
        )

        self._session_cleanup_task: asyncio.Task[None] | None = None
        self._reload_lock = _LazyAsyncLock()
        self._reload_task: asyncio.Task[bool] | None = None
        self._ws_client_task: asyncio.Task[None] | None = None
        self._ws_client_stop_task: asyncio.Task[Any] | None = None
        self._config_watch_task: asyncio.Task[None] | None = None
        self._plugin_watch_task: asyncio.Task[None] | None = None
        self._plugin_watch_tasks: set[asyncio.Task[None]] = set()
        self._plugin_watch_restart_task: asyncio.Task[None] | None = None
        self._plugin_watch_desired = False
        self._plugin_watch_restart_pending = False
        self._plugin_watch_restart_failures = 0
        self._plugin_watch_restart_base_delay_seconds = _PLUGIN_WATCH_RESTART_BASE_DELAY_SECONDS
        self._plugin_watch_restart_max_delay_seconds = _PLUGIN_WATCH_RESTART_MAX_DELAY_SECONDS
        self._plugin_watch_stable_reset_seconds = _PLUGIN_WATCH_STABLE_RESET_SECONDS
        self._config_apply_task: asyncio.Task[None] | None = None
        self._config_apply_tasks: set[asyncio.Task[None]] = set()
        self._config_apply_generation = 0
        self._config_apply_revision = -1
        self._config_apply_owner: _ConfigApplyOwner | None = None
        self._security_generation = 0
        self._security_revision = -1
        self._security_snapshot: ConfigSnapshot | None = None
        self._security_conflict_revision: int | None = None
        initial_snapshot = self.config_manager.snapshot()
        (
            self._runtime_onebot_token,
            self._runtime_onebot_credentials_trusted,
        ) = _onebot_credentials(initial_snapshot)
        self._runtime_inbound_token = _inbound_credentials(initial_snapshot)
        self.identity_service.load_admins(_trusted_secrets(initial_snapshot))
        self._runtime_inbound_key: tuple[Any, ...] | None          = None
        self._onebot_auth_generation                               = 0
        self._ws_client_auth_generation                            = 0
        self._ws_client_auth_quarantine: OneBotWsClient | None     = None
        self._shutdown_task: asyncio.Task[None] | None             = None
        self._lifecycle_lock                                       = _LazyAsyncLock()
        self._inbound_reconcile_lock                               = _LazyAsyncLock()
        self._inbound_cleanup_pending: list[InboundManager]        = []
        self._inbound_cleanup_quarantine: dict[int, BaseException] = {}
        # 新声明的监听器起不来时，顶替它继续收消息的旧监听器，以及它顶替的监听配置。
        self._inbound_stand_in: tuple[InboundManager, tuple[Any, ...]] | None = None
        self._runtime_auth_lock = threading.RLock()
        self._inbound_candidates_active: set[InboundManager] = set()
        self._inbound_candidates_lock = threading.RLock()
        self._lifecycle_state = _AppLifecycleState.NEW
        self._stopping = False
        self._defer_plugin_schedule_updates = False
        self._background_task_stop_timeout_seconds = 5.0
        self._last_shutdown_errors: tuple[str, ...] = ()
        self._last_connect_notification_ts: float = 0.0
        self._recent_event_ids: dict[tuple[tuple[str, str], ...], float] = {}
        self._event_dedupe_expirations: list[tuple[float, int, tuple[tuple[str, str], ...]]] = []
        self._event_dedupe_sequence = 0
        self._event_dedupe_lock = _LazyAsyncLock()

        # 注册回调
        self.scheduled_settlements        = ScheduledSettlements(self.plugin_manager.data_root)
        self.plugin_manager.after_publish = self._restore_settlements
        self.plugin_manager.on_change(self._reschedule)
        self.config_manager.on_security_update(self._apply_security_snapshot)
        self.config_manager.on_pending_secrets_change(self._notify_pending_secrets_change)
        self.config_manager.on_reload(self._apply_config)

    def _active_inbound_candidates(self) -> tuple[InboundManager, ...]:
        with self._inbound_candidates_lock:
            return tuple(self._inbound_candidates_active)

    # ============================================================
    # 属性代理（供 Dispatcher 使用）
    # ============================================================

    @property
    def config(self) -> Mapping[str, Any]:
        return cast(Mapping[str, Any], self.config_manager.config)

    @property
    def secrets(self) -> Mapping[str, Any]:
        return cast(Mapping[str, Any], self.config_manager.secrets)

    # ============================================================
    # 插件重载
    # ============================================================

    def _reload_plugins(self) -> asyncio.Task[bool] | None:
        """
        重载所有插件（非阻塞，创建后台任务）

        注意：此方法立即返回，实际重载在后台进行。
        如需等待重载完成，请检查 _reload_task 或监听日志。
        """
        if self._stopping:
            logger.debug(LogEvent("plugin.reload.skip.stopping"))
            return None
        if not self.plugin_manager.hot_reload_supported:
            logger.error(LogEvent("plugin.reload.unavailable"))
            return None
        if self._reload_task and not self._reload_task.done():
            logger.info(LogEvent("plugin.reload.in_progress"))
            return self._reload_task
        self._reload_task = asyncio.create_task(
            _run_background_operation(self._reload_plugins_async_with_logging)
        )
        return self._reload_task

    async def _reload_plugins_async_with_logging(self) -> bool:
        """执行插件重载并返回可供管理命令通知用户的最终结果。"""
        try:
            async with self._reload_lock.get():
                if self._stopping:
                    return False
                logger.info(LogEvent("plugin.reload.start"))
                completed = await self.plugin_manager.reload_all_plugins(
                    before_reload=self.session_manager.clear_plugin_sessions,
                )
                if not completed:
                    logger.error(LogEvent("plugin.reload.stopped_quarantined"))
                    return False
                logger.info(LogEvent("plugin.reload.done"))
                return True
        except Exception:
            logger.exception(LogEvent("plugin.reload.failed"))
            return False

    def _plugin_watch_enabled(self, config: Mapping[str, Any] | None = None) -> bool:
        source = config if config is not None else self.config
        return (
            bool(source.get("enable_plugin_watcher", False))
            and self.plugin_manager.hot_reload_supported
        )

    def _plugin_watch_poll_interval(self, config: Mapping[str, Any] | None = None) -> float:
        source = config if config is not None else self.config
        try:
            return _runtime_plugin_poll_interval(source)
        except ValueError:
            return DEFAULT_PLUGIN_POLL_INTERVAL_SECONDS

    def _watch_runtime_active(self) -> bool:
        # The plugin watcher is an application-owned control-plane service.
        # Its liveness must not depend on the unrelated config watcher task:
        # one background service failing must not permanently disable the
        # other's supervisor.
        return not self._stopping and self._lifecycle_state in {
            _AppLifecycleState.STARTING,
            _AppLifecycleState.RUNNING,
        }

    def _plugin_watch_can_restart(self) -> bool:
        return (
            self._plugin_watch_desired
            and self._watch_runtime_active()
            and not any(not item.done() for item in self._plugin_watch_tasks)
        )

    def _schedule_plugin_watch_restart(self, *, immediate: bool = False) -> None:
        existing = self._plugin_watch_restart_task
        if existing is not None and not existing.done():
            return
        if not self._plugin_watch_can_restart():
            return

        if immediate:
            delay = 0.0
        else:
            exponent = min(self._plugin_watch_restart_failures, 30)
            delay    = min(
                self._plugin_watch_restart_max_delay_seconds,
                self._plugin_watch_restart_base_delay_seconds * (2**exponent),
            )
            self._plugin_watch_restart_failures += 1

        async def restart_after_delay() -> None:
            if delay > 0:
                await asyncio.sleep(delay)
            current = asyncio.current_task()
            if self._plugin_watch_restart_task is current:
                self._plugin_watch_restart_task = None
            if self._plugin_watch_can_restart():
                self._start_plugin_watch_generation()

        restart_task                    = asyncio.create_task(restart_after_delay())
        self._plugin_watch_restart_task = restart_task

        def restart_done(done: asyncio.Task[None]) -> None:
            if self._plugin_watch_restart_task is done:
                self._plugin_watch_restart_task = None
            cancelled = False
            try:
                done.result()
            except asyncio.CancelledError:
                cancelled = True
            except BaseException as exc:
                logger.error(
                    LogEvent("plugin.watch.restart_supervisor_failed"),
                    exc_info=(type(exc), exc, exc.__traceback__),
                )
            if (
                cancelled
                and self._plugin_watch_restart_pending
                and self._plugin_watch_can_restart()
            ):
                self._plugin_watch_restart_pending = False
                self._schedule_plugin_watch_restart(immediate=True)

        restart_task.add_done_callback(restart_done)

    def _start_plugin_watch_generation(self) -> None:
        if not self._plugin_watch_can_restart():
            return
        started_at = asyncio.get_running_loop().time()
        task       = asyncio.create_task(_run_background_operation(self.plugin_manager.watch))
        self._plugin_watch_tasks.add(task)
        self._plugin_watch_task = task

        def plugin_watch_done(done: asyncio.Task[None]) -> None:
            ran_for = max(0.0, asyncio.get_running_loop().time() - started_at)
            self._plugin_watch_tasks.discard(done)
            is_current_generation = self._plugin_watch_task is done
            if is_current_generation:
                self._plugin_watch_task = None
            try:
                done.result()
            except asyncio.CancelledError:
                pass
            except BaseException as exc:
                logger.error(
                    LogEvent("plugin.watch.task_failed"),
                    exc_info=(type(exc), exc, exc.__traceback__),
                )
            else:
                if is_current_generation and self._plugin_watch_desired and not self._stopping:
                    logger.warning(LogEvent("plugin.watch.exited_unexpectedly"))

            # A done callback can be queued while configuration already starts
            # a newer generation.  It may consume/log its own outcome, but it
            # must not mutate the newer generation's restart ownership.
            if not is_current_generation:
                return
            was_restart_pending                = self._plugin_watch_restart_pending
            self._plugin_watch_restart_pending = False
            if ran_for >= self._plugin_watch_stable_reset_seconds:
                self._plugin_watch_restart_failures = 0

            if self._plugin_watch_can_restart():
                # A disable->enable transition deliberately cancelled the old
                # generation and can restart immediately once it is terminal.
                # Unexpected return/failure uses backoff to prevent a broken
                # watch implementation from creating a hot task loop.
                self._schedule_plugin_watch_restart(immediate=was_restart_pending)

        task.add_done_callback(plugin_watch_done)

    def _configure_plugin_watch(
        self,
        config: Mapping[str, Any] | None = None,
        *,
        poll_interval: float | None = None,
    ) -> None:
        if self._stopping:
            logger.debug(LogEvent("plugin.watch.config.skip.stopping"))
            return
        self.plugin_manager.update_poll_interval(
            self._plugin_watch_poll_interval(config) if poll_interval is None else poll_interval
        )
        enabled                    = self._plugin_watch_enabled(config)
        self._plugin_watch_desired = enabled
        if not self._watch_runtime_active():
            return

        live_tasks = [task for task in self._plugin_watch_tasks if not task.done()]
        current    = self._plugin_watch_task
        if current is not None and not current.done() and current not in live_tasks:
            self._plugin_watch_tasks.add(current)
            live_tasks.append(current)

        if enabled:
            if live_tasks:
                self._plugin_watch_restart_pending = any(
                    task.cancelling() > 0 for task in live_tasks
                )
            elif (
                self._plugin_watch_restart_task is not None
                and not self._plugin_watch_restart_task.done()
            ):
                # A failed generation already owns the delayed restart.
                self._plugin_watch_restart_pending = (
                    self._plugin_watch_restart_task.cancelling() > 0
                )
                return
            else:
                self._plugin_watch_restart_pending = False
                self._start_plugin_watch_generation()
            return

        self._plugin_watch_restart_pending  = False
        self._plugin_watch_restart_failures = 0
        restart_task                        = self._plugin_watch_restart_task
        if restart_task is not None and not restart_task.done():
            restart_task.cancel()
        for task in live_tasks:
            task.cancel()
