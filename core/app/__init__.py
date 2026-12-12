"""XiaoQing 主应用：组装配置、插件、调度、会话与通道收发链路。

生命周期、插件上下文、通道收发与定时调度分别由四个模块承担。"""

import asyncio
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

import aiohttp

from core.app.config import ConfigManager
from core.channels.base import ChannelRuntime
from core.runtime.dispatcher import Dispatcher
from core.runtime.identity import AppIdentityService
from core.runtime.plugin_manager import PluginManager
from core.runtime.scheduler import SchedulerManager
from core.runtime.user_schedules import UserScheduleBook
from core.sdk.message import InboundBacklog
from core.sdk.plugin_base import resolve_bot_name
from core.sdk.router import CommandRouter
from core.sdk.session import SessionManager
from core.shared.config import ConfigSourceStatus
from core.shared.constants import (
    DEFAULT_CONFIG_TIMEZONE,
    DEFAULT_MAX_CONCURRENCY,
    DEFAULT_SESSION_TIMEOUT_SEC,
)
from core.shared.exceptions import ConfigLoadError
from core.shared.lifecycle import ApplicationLifecycleFatalError
from core.shared.lifecycle import LazyAsyncLock as _LazyAsyncLock
from core.shared.log import LoggingSettings, MetricsCollector, setup_logging

from ..channels.registry import ChannelManager, ChannelRegistration
from ..runtime.identity import IdentityRegistry
from .delivery import AppDeliveryMixin
from .lifecycle import AppLifecycleMixin, _AppLifecycleState
from .plugin_context import PluginContextFactory
from .scheduling import AppSchedulingMixin, ScheduledSettlements

logger = logging.getLogger(__name__)

__all__ = ["ApplicationLifecycleFatalError", "XiaoQingApp"]


class XiaoQingApp(AppLifecycleMixin, AppDeliveryMixin, AppSchedulingMixin):
    """XiaoQing 主应用类"""

    def __init__(
        self,
        root: Path,
        plugins_dir: Path | None = None,
        *,
        channel_types: Mapping[str, ChannelRegistration] | None = None,
    ) -> None:
        # root 是运行目录（config/、data/、logs/）；插件代码默认在它下面的 plugins/，
        # 装成 wheel 后由入口传入安装位置。
        self.root: Path = root
        if (root / ".address-migration.lock").exists():
            raise ConfigLoadError("address migration is in progress")

        # 加载配置。首次读取没有可沿用的有效配置：缺失、损坏、读不了都不启动，
        # 具体原因（校验失败时是字段路径和错误类型）ConfigManager 已经记进日志。
        self.config_manager: ConfigManager = ConfigManager(
            root / "config" / "config.json",
            root / "config" / "secrets.json",
            channel_schemas={
                name: spec.config_model for name, spec in (channel_types or {}).items()
            },
        )
        initial_snapshot = self.config_manager.snapshot()
        config           = initial_snapshot.config
        config_status    = initial_snapshot.config_status
        if config_status is not ConfigSourceStatus.VALID:
            raise ConfigLoadError(f"config.json is {config_status.value}")
        data_root = root / config.get("data_root", "data")
        data_root.mkdir(parents=True, exist_ok=True)
        marker = data_root / ".address-format"
        if not any(data_root.iterdir()):
            marker.write_text("1\n", encoding="utf-8")
        if not marker.is_file() or marker.read_text(encoding="utf-8").strip() != "1":
            raise ConfigLoadError(
                "unsupported data address format, run scripts/migrate_addresses.py offline"
            )
        self.plugin_context = PluginContextFactory(self)

        # 按配置换上日志出口；日志目录建不了时异常抛出，进程入口先装的控制台出口仍在
        setup_logging(LoggingSettings.model_validate(config.get("logging", {})), root / "logs")

        # HTTP 会话（共享）
        self.http_session: aiohttp.ClientSession | None = None

        # 已到达、还没开始处理的消息：入站通道统一登记，聊天插件据此判断对方是不是还在接着说。
        self.inbound_backlog  = InboundBacklog()
        self.identity_service = AppIdentityService()

        # 核心组件
        self.router: CommandRouter         = CommandRouter()
        self.plugins_dir: Path             = plugins_dir or root / "plugins"
        self.plugin_manager: PluginManager = PluginManager(
            self.plugins_dir, self.router, self.plugin_context.build, data_root=data_root
        )
        self.plugin_manager.configure_execution(config.get("plugin_execution", {}))
        self.scheduler: SchedulerManager = SchedulerManager(
            str(config.get("timezone") or DEFAULT_CONFIG_TIMEZONE)
        )
        # 用户自己的定时任务：和插件数据放在同一个数据目录下，插件目录名不会和它重名。
        self.user_schedules = UserScheduleBook(
            self.plugin_manager.data_root / "user_schedules.json"
        )
        self.metrics: MetricsCollector = MetricsCollector()

        # 会话管理器（用于多轮对话）
        session_timeout = float(config.get("session_timeout", DEFAULT_SESSION_TIMEOUT_SEC))
        if session_timeout < 0.001:
            raise ValueError("session_timeout must be at least 0.001")
        self.session_manager: SessionManager = SessionManager(default_timeout=session_timeout)

        # 消息分发器
        concurrency = int(config.get("max_concurrency", DEFAULT_MAX_CONCURRENCY))
        semaphore   = asyncio.Semaphore(concurrency)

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
        secrets                                               = (
            initial_snapshot.secrets
            if initial_snapshot.secrets_status is ConfigSourceStatus.VALID
            else {}
        )
        self.identity_service.load_links(config.get("identity_links", {}))
        self.identity_service.registry = IdentityRegistry(
            data_root / "identity.sqlite3", self.identity_service.links
        )
        for alias in self.identity_service.links:
            if self.user_schedules.entries(alias):
                raise ConfigLoadError(
                    "identity_links 副账号已有日程，请先移除映射并用 /link 合并。"
                )
        self.identity_service.load_admins(secrets)
        self._shutdown_task: asyncio.Task[None] | None = None
        self._lifecycle_lock                           = _LazyAsyncLock()
        self._lifecycle_state                          = _AppLifecycleState.NEW
        self._stopping                                 = False
        self._background_task_stop_timeout_seconds     = 5.0
        self._last_shutdown_errors: tuple[str, ...]    = ()

        # 注册回调
        self.scheduled_settlements        = ScheduledSettlements(self.plugin_manager.data_root)
        self.plugin_manager.after_publish = self._restore_settlements
        self.channel_manager              = ChannelManager(
            workers          = config.get("inbound_workers", 8),
            queued           = config.get("inbound_queue_size", 200),
            process          = self._process_event,
            send             = self._send_action,
            arrived          = self.inbound_backlog.arrived,
            started          = self.inbound_backlog.started,
            shutdown_timeout = self._background_task_stop_timeout_seconds,
            extensions       = channel_types,
        )
        self.config_manager.on_secrets_committed = self.identity_service.load_admins

    # ============================================================
    # 通道运行资源与配置视图
    # ============================================================

    def channel_runtime(self, session: aiohttp.ClientSession) -> ChannelRuntime:
        return ChannelRuntime(
            http_session      = session,
            receive           = self.channel_manager.receive,
            send              = self._send_action,
            prepare           = self._prepare_action_delivery,
            admission         = self.channel_manager.admission,
            queued            = lambda event: self.inbound_backlog.arrived(event.plugin_event()),
            discarded         = lambda event: self.inbound_backlog.started(event.plugin_event()),
            dispatch_admitted = self.channel_manager.dispatch_admitted,
            status            = {
                "plugins_count" : lambda: len(self.plugin_manager.list_plugins()),
                "sessions_count": lambda: self.session_manager.active_count,
                "pending_jobs"  : lambda: (
                    len(self.scheduler.scheduler.get_jobs()) if self.scheduler.scheduler else 0
                ),
                "metrics": self.metrics.summary_snapshot,
            },
            bot_name          = resolve_bot_name(self.config.get("bot_name")),
            credentials_valid = self.config_manager.snapshot().secrets_status
            is ConfigSourceStatus.VALID,
            shutdown_timeout=self._background_task_stop_timeout_seconds,
        )

    @property
    def config(self) -> Mapping[str, Any]:
        return cast(Mapping[str, Any], self.config_manager.config)

    @property
    def secrets(self) -> Mapping[str, Any]:
        return cast(Mapping[str, Any], self.config_manager.secrets)
