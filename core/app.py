"""XiaoQing 主应用：组装配置、插件、调度、会话与 OneBot 收发链路。

生命周期、插件上下文、OneBot 收发与定时调度分别由四个模块承担。"""

import asyncio
import logging
from collections import OrderedDict
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

import aiohttp

from .app_delivery import AppDeliveryMixin
from .app_lifecycle import (
    ApplicationLifecycleFatalError,
    AppLifecycleMixin,
    _AppLifecycleState,
    _transport_token,
)
from .app_plugin_context import PluginContextFactory
from .app_scheduling import AppSchedulingMixin, ScheduledSettlements
from .capabilities import AppIdentityService
from .config import ConfigManager, ConfigSourceStatus
from .constants import DEFAULT_CONFIG_TIMEZONE, DEFAULT_MAX_CONCURRENCY, DEFAULT_SESSION_TIMEOUT_SEC
from .dispatcher import Dispatcher
from .exceptions import ConfigLoadError
from .lifecycle import LazyAsyncLock as _LazyAsyncLock
from .log import LoggingSettings, MetricsCollector, setup_logging
from .message import InboundBacklog
from .onebot import (
    OneBotHttpSender,
    OneBotWsClient,
)
from .plugin_manager import PluginManager
from .router import CommandRouter
from .scheduler import SchedulerManager
from .server import InboundManager
from .session import SessionManager
from .user_schedules import UserScheduleBook

logger = logging.getLogger(__name__)

__all__ = [
    "ApplicationLifecycleFatalError",
    "XiaoQingApp",
]


class XiaoQingApp(
    AppLifecycleMixin,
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
        initial_snapshot = self.config_manager.snapshot()
        config           = initial_snapshot.config
        config_status    = initial_snapshot.config_status
        if config_status is not ConfigSourceStatus.VALID:
            raise ConfigLoadError(f"config.json is {config_status.value}")
        self.plugin_context = PluginContextFactory(self)

        # 按配置换上日志出口；日志目录建不了时异常抛出，进程入口先装的控制台出口仍在
        setup_logging(
            LoggingSettings.model_validate(config.get("logging", {})),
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
        # data_root 写相对路径时从运行目录算起；写绝对路径时拼接结果就是它本身。
        data_root                          = root / config.get("data_root", "data")
        self.plugin_manager: PluginManager = PluginManager(
            self.plugins_dir,
            self.router,
            self.plugin_context.build,
            data_root=data_root,
        )
        self.plugin_manager.configure_execution(config.get("plugin_execution", {}))
        self.scheduler: SchedulerManager = SchedulerManager(
            str(config.get("timezone") or DEFAULT_CONFIG_TIMEZONE)
        )
        # 用户自己的定时任务：和插件数据放在同一个数据目录下，插件目录名不会和它重名。
        self.user_schedules = UserScheduleBook(
            self.plugin_manager.data_root / "user_schedules.json"
        )
        # 忘掉一个范围时待清表的读改写。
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
        self._ws_client_task: asyncio.Task[None] | None       = None
        (
            self._runtime_onebot_token,
            self._runtime_onebot_credentials_trusted,
        ) = _transport_token(initial_snapshot, "onebot_token")
        self._runtime_inbound_token, _ = _transport_token(initial_snapshot, "inbound_token")
        secrets = (
            initial_snapshot.secrets
            if initial_snapshot.secrets_status is ConfigSourceStatus.VALID
            else {}
        )
        self.identity_service.load_admins(secrets)
        self._shutdown_task: asyncio.Task[None] | None = None
        self._lifecycle_lock = _LazyAsyncLock()
        self._lifecycle_state = _AppLifecycleState.NEW
        self._stopping = False
        self._background_task_stop_timeout_seconds = 5.0
        self._last_shutdown_errors: tuple[str, ...] = ()
        self._last_connect_notification_ts: float = 0.0
        self._recent_event_ids: OrderedDict[tuple[tuple[str, str], ...], float] = OrderedDict()

        # 注册回调
        self.scheduled_settlements = ScheduledSettlements(self.plugin_manager.data_root)
        self.plugin_manager.after_publish = self._restore_settlements
        self.config_manager.on_secrets_committed = self.identity_service.load_admins

    # ============================================================
    # 属性代理（供 Dispatcher 使用）
    # ============================================================

    @property
    def config(self) -> Mapping[str, Any]:
        return cast(Mapping[str, Any], self.config_manager.config)

    @property
    def secrets(self) -> Mapping[str, Any]:
        return cast(Mapping[str, Any], self.config_manager.secrets)
