"""负责应用启动、停止以及配置与凭据热更新。"""

from __future__ import annotations

import asyncio
import functools
import logging
import math
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Any, Literal, cast, overload

import aiohttp

from .clock import DEFAULT_CONFIG_TIMEZONE
from .config import ConfigManager, ConfigSnapshot, ConfigSourceStatus, PendingSecretsChange
from .constants import (
    DEFAULT_HTTP_CONNECT_TIMEOUT_SECONDS,
    DEFAULT_HTTP_KEEPALIVE_SECONDS,
    DEFAULT_HTTP_TIMEOUT_SECONDS,
    DEFAULT_MAX_CONCURRENCY,
    DEFAULT_PLUGIN_POLL_INTERVAL_SECONDS,
    DEFAULT_SESSION_TIMEOUT_SEC,
)
from .interfaces import ACTION_BYPASS_SINK_KEY
from .lifecycle import DeferredCancellation as _DeferredCancellation
from .lifecycle import OwnedTaskFatalError as _OwnedTaskFatalError
from .lifecycle import await_owned_task as _await_owned_task
from .lifecycle import run_owned_operation as _run_owned_operation
from .log import LogEvent, asyncio_exception_handler
from .onebot import OneBotHttpSender
from .plugin_base import text
from .server import InboundManager

if TYPE_CHECKING:
    from collections.abc import Mapping

    from .dispatcher import Dispatcher
    from .onebot import OneBotWsClient
    from .plugin_manager import PluginManager
    from .scheduler import SchedulerManager
    from .session import SessionManager

if TYPE_CHECKING:
    from collections.abc import Mapping

    import aiohttp

    from .capabilities import AppIdentityService
    from .config import ConfigManager
    from .dispatcher import Dispatcher
    from .onebot import OneBotWsClient
    from .plugin_manager import PluginManager
    from .scheduler import SchedulerManager
    from .session import SessionManager

logger = logging.getLogger(__name__)


# 运行时数值配置的取值范围：启动、热更新和插件监视共用同一份。
_PLUGIN_POLL_INTERVAL_RANGE_SECONDS = (0.01, 86400.0)
_SESSION_TIMEOUT_RANGE_SECONDS      = (0.001, 604800.0)
_MAX_CONCURRENCY_RANGE              = (1, 1024)

_PLUGIN_WATCH_RESTART_BASE_DELAY_SECONDS    = 0.1
_PLUGIN_WATCH_RESTART_MAX_DELAY_SECONDS     = 30.0
_PLUGIN_WATCH_STABLE_RESET_SECONDS          = 30.0
_STARTUP_OWNERSHIP_MAX_ATTEMPTS             = 64
_STARTUP_OWNERSHIP_TIMEOUT_SECONDS          = 5.0
_STARTUP_OWNERSHIP_RETRY_BASE_DELAY_SECONDS = 0.001
_STARTUP_OWNERSHIP_RETRY_MAX_DELAY_SECONDS  = 0.05


@overload
def _coerce_runtime_number(
    raw_value: Any,
    *,
    key: str,
    default: int | float,
    integer: Literal[True],
    minimum: int | float,
    maximum: int | float,
) -> int: ...


@overload
def _coerce_runtime_number(
    raw_value: Any,
    *,
    key: str,
    default: int | float,
    integer: Literal[False],
    minimum: int | float,
    maximum: int | float,
) -> float: ...


def _coerce_runtime_number(
    raw_value: Any,
    *,
    key: str,
    default: int | float,
    integer: bool,
    minimum: int | float,
    maximum: int | float,
) -> int | float:
    value = default if raw_value is None else raw_value
    if isinstance(value, bool):
        raise ValueError(f"configuration field {key!r} must be numeric, not bool")
    try:
        if integer:
            if isinstance(value, float) and not value.is_integer():
                raise ValueError
            parsed: int | float = int(value, 10) if isinstance(value, str) else int(value)
            if isinstance(value, float) and parsed != value:
                raise ValueError
        else:
            parsed = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"invalid numeric configuration field {key!r}: {value!r}") from exc
    if not math.isfinite(float(parsed)) or parsed < minimum or parsed > maximum:
        raise ValueError(f"configuration field {key!r} must be between {minimum} and {maximum}")
    return parsed


def _runtime_session_timeout(config: Mapping[str, Any]) -> float:
    key = "session_timeout"
    return _coerce_runtime_number(
        config.get(key, DEFAULT_SESSION_TIMEOUT_SEC),
        key     = key,
        default = DEFAULT_SESSION_TIMEOUT_SEC,
        integer = False,
        minimum = _SESSION_TIMEOUT_RANGE_SECONDS[0],
        maximum = _SESSION_TIMEOUT_RANGE_SECONDS[1],
    )


def _runtime_max_concurrency(config: Mapping[str, Any]) -> int:
    key = "max_concurrency"
    return _coerce_runtime_number(
        config.get(key, DEFAULT_MAX_CONCURRENCY),
        key     = key,
        default = DEFAULT_MAX_CONCURRENCY,
        integer = True,
        minimum = _MAX_CONCURRENCY_RANGE[0],
        maximum = _MAX_CONCURRENCY_RANGE[1],
    )


def _runtime_plugin_poll_interval(config: Mapping[str, Any]) -> float:
    key = "plugin_poll_interval"
    return _coerce_runtime_number(
        config.get(key, DEFAULT_PLUGIN_POLL_INTERVAL_SECONDS),
        key     = key,
        default = DEFAULT_PLUGIN_POLL_INTERVAL_SECONDS,
        integer = False,
        minimum = _PLUGIN_POLL_INTERVAL_RANGE_SECONDS[0],
        maximum = _PLUGIN_POLL_INTERVAL_RANGE_SECONDS[1],
    )


def _runtime_timezone(config: Mapping[str, Any]) -> str:
    """配置里的时区名；缺省或为空时用默认时区。"""

    return str(config.get("timezone", DEFAULT_CONFIG_TIMEZONE) or DEFAULT_CONFIG_TIMEZONE)


def _trusted_secrets(snapshot: ConfigSnapshot) -> Mapping[str, Any]:
    """密钥来源读取成功后才向运行时发布其内容。"""

    if snapshot.secrets_status is ConfigSourceStatus.VALID:
        return cast(Mapping[str, Any], snapshot.secrets)
    return {}


def _onebot_credentials(snapshot: ConfigSnapshot) -> tuple[str, bool]:
    """有效密钥文件中的缺省或空令牌允许匿名访问；来源故障或错误类型会撤销访问。"""

    if snapshot.secrets_status is not ConfigSourceStatus.VALID:
        return "", False
    raw_token = snapshot.secrets.get("onebot_token", "")
    if type(raw_token) is not str:
        logger.error(
            LogEvent(
                "secrets.token.invalid_type", value_type=type(raw_token).__name__, field="onebot"
            )
        )
        return "", False
    return raw_token, True


def _inbound_token_from_secrets(secrets: Mapping[str, Any]) -> str:
    raw_token = secrets.get("inbound_token", "")
    if type(raw_token) is not str:
        logger.error(
            LogEvent(
                "secrets.token.invalid_type", value_type=type(raw_token).__name__, field="inbound"
            )
        )
        return ""
    return raw_token


def _inbound_credentials(snapshot: ConfigSnapshot) -> str:
    return _inbound_token_from_secrets(_trusted_secrets(snapshot))


def _require_onebot_holder_credentials(
    holder: Any,
    *,
    endpoint_attribute: str,
    expected_endpoint: str,
    expected_token: str,
    expected_trust: bool,
) -> None:
    """同时核验端点、令牌和信任状态，确认持有者已应用授权变更。"""

    actual_token    = getattr(holder, "auth_token", None)
    actual_trust    = getattr(holder, "credentials_trusted", None)
    actual_endpoint = getattr(holder, endpoint_attribute, None)
    if (
        actual_endpoint != expected_endpoint
        or actual_token != expected_token
        or actual_trust is not expected_trust
    ):
        raise RuntimeError("OneBot holder did not apply the requested credential state")


class _AppLifecycleState(Enum):
    NEW      = "new"
    STARTING = "starting"
    RUNNING  = "running"
    STOPPING = "stopping"
    STOPPED  = "stopped"
    FAILED   = "failed"


@dataclass(frozen=True, slots=True)
class _ConfigApplyOwner:
    """只有持有当前代次的任务可以提交配置副作用。"""

    generation         : int
    revision           : int
    security_generation: int


class InboundReconcileError(RuntimeError):
    """候选监听器启动失败，原监听器也恢复失败。"""

    def __init__(self, candidate_error: BaseException, restore_error: BaseException) -> None:
        super().__init__(
            "inbound candidate failed and the previous listener could not be restored: "
            f"candidate={type(candidate_error).__name__}: {candidate_error}; "
            f"restore={type(restore_error).__name__}: {restore_error}"
        )
        self.candidate_error = candidate_error
        self.restore_error   = restore_error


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


def _format_pending_secrets_notice(change: PendingSecretsChange) -> str:
    """生成只含字段路径、不含任何凭据值的管理员通知。"""

    lines = [
        "🔐 检测到 secrets.json 外部修改",
        "✅ 文件完整且格式有效",
        "",
        "待确认变更：",
    ]
    labels = (
        ("新增", change.added_paths),
        ("删除", change.removed_paths),
        ("修改", change.changed_paths),
    )
    if change.added_count + change.removed_count + change.changed_count == 0:
        lines.append("• 字段内容相同，文件版本已更新")
    else:
        for label, paths in labels:
            lines.extend(f"• {label} {path}" for path in paths)
        if change.omitted_count:
            lines.append(f"• 另有 {change.omitted_count} 个字段变更")
    lines.extend(
        (
            "",
            "当前运行继续使用已确认的旧凭据。",
            "发送 /reload 确认并应用。",
        )
    )
    return "\n".join(lines)


class AppLifecycleMixin:
    """串行管理启动所有权、控制面任务和逆序资源回收。"""

    if TYPE_CHECKING:

        def _configure_plugin_watch(
            self,
            config: Mapping[str, Any] | None = None,
            *,
            poll_interval: float | None = None,
        ) -> None:
            raise NotImplementedError

        _inbound_cleanup_quarantine: dict[int, BaseException]
        _inbound_reconcile_lock    : Any
        _lifecycle_lock            : Any

        def _parse_ws_queue_size(self, config: Mapping[str, Any]) -> int:
            raise NotImplementedError

        async def _reconcile_inbound_manager(
            self,
            config: Mapping[str, Any],
            secrets: Mapping[str, Any],
            *,
            owner: _ConfigApplyOwner | None = None,
        ) -> None:
            raise NotImplementedError

        async def _reconcile_ws_client(
            self,
            *,
            enable_ws: bool,
            ws_uri: str,
            token: str,
            queue_size: int,
            credentials_trusted: bool       = True,
            owner: _ConfigApplyOwner | None = None,
        ) -> None:
            raise NotImplementedError

        def _reschedule(self, plugin_name: str) -> None:
            raise NotImplementedError

        _runtime_auth_lock: Any

        def _active_inbound_candidates(self) -> tuple[InboundManager, ...]:
            raise NotImplementedError

        @staticmethod
        def _inbound_manager_key(manager: InboundManager | None) -> tuple[Any, ...] | None:
            raise NotImplementedError

        async def _send_action(
            self,
            action: dict[str, Any],
            wait_ws_seconds: float = 0.0,
        ) -> bool | None:
            raise NotImplementedError

        identity_service: AppIdentityService

    _background_task_stop_timeout_seconds: float
    _config_apply_owner                  : _ConfigApplyOwner | None
    _config_apply_generation             : int
    _config_apply_revision               : int
    _config_apply_task                   : asyncio.Task[None] | None
    _config_apply_tasks                  : set[asyncio.Task[None]]
    _config_watch_task                   : asyncio.Task[None] | None
    _defer_plugin_schedule_updates       : bool
    _inbound_cleanup_pending             : list[InboundManager]
    _last_shutdown_errors                : tuple[str, ...]
    _lifecycle_state                     : _AppLifecycleState
    _plugin_watch_desired                : bool
    _plugin_watch_restart_failures       : int
    _plugin_watch_restart_pending        : bool
    _plugin_watch_restart_task           : asyncio.Task[None] | None
    _plugin_watch_task                   : asyncio.Task[None] | None
    _plugin_watch_tasks                  : set[asyncio.Task[None]]
    _session_cleanup_task                : asyncio.Task[None] | None
    _security_generation                 : int
    _security_snapshot                   : ConfigSnapshot | None
    _shutdown_task                       : asyncio.Task[None] | None
    _stopping                            : bool
    _ws_client_auth_quarantine           : OneBotWsClient | None
    _ws_client_stop_task                 : asyncio.Task[Any] | None
    http_sender                          : OneBotHttpSender | None
    http_session                         : aiohttp.ClientSession | None
    inbound_manager                      : InboundManager | None
    config_manager                       : ConfigManager
    plugin_manager                       : PluginManager
    ws_client                            : OneBotWsClient | None
    dispatcher                           : Dispatcher
    scheduler                            : SchedulerManager
    session_manager                      : SessionManager
    _ws_client_task                      : asyncio.Task[None] | None
    _security_conflict_revision          : int | None
    _security_revision                   : int
    _runtime_onebot_token                : str
    _runtime_onebot_credentials_trusted  : bool
    _runtime_inbound_token               : str
    _runtime_inbound_key                 : tuple[Any, ...] | None
    _onebot_auth_generation              : int
    _dispatcher_concurrency              : int
    _inbound_stand_in                    : tuple[InboundManager, tuple[Any, ...]] | None

    @property
    def shutdown_errors(self) -> tuple[str, ...]:
        """返回最近一次关闭的失败快照，供进程入口判断退出状态。"""
        return self._last_shutdown_errors

    def _latest_startup_snapshot(self) -> ConfigSnapshot:
        """成对取得最新的安全配置快照和版本。"""

        manager_snapshot = self.config_manager.snapshot()
        with self._runtime_auth_lock:
            security_snapshot = self._security_snapshot
            if security_snapshot is None or manager_snapshot.revision > security_snapshot.revision:
                self._apply_security_snapshot_locked(manager_snapshot)
                return manager_snapshot
            return security_snapshot

    def _claim_or_reuse_startup_owner(
        self,
        snapshot: ConfigSnapshot,
    ) -> _ConfigApplyOwner | None:
        owner = self._claim_config_apply_owner(snapshot)
        if owner is not None:
            return owner
        with self._runtime_auth_lock:
            owner = self._config_apply_owner
            if (
                owner is not None
                and not self._stopping
                and owner.revision == snapshot.revision
                and owner.security_generation == self._security_generation
                and owner.generation == self._config_apply_generation
            ):
                return owner
        return None

    async def _wait_for_startup_ownership_retry(
        self,
        *,
        attempt: int,
        started_at: float,
        reason: str,
    ) -> None:
        elapsed = max(0.0, time.monotonic() - started_at)
        if (
            attempt >= _STARTUP_OWNERSHIP_MAX_ATTEMPTS
            or elapsed >= _STARTUP_OWNERSHIP_TIMEOUT_SECONDS
        ):
            logger.error(
                LogEvent(
                    "startup.ownership_unstable",
                    attempts    = attempt,
                    elapsed_s   = round(elapsed, 3),
                    reason_code = reason,
                )
            )
            raise RuntimeError("startup authentication ownership did not stabilize")

        exponent = min(max(0, attempt - 1), 16)
        delay    = min(
            _STARTUP_OWNERSHIP_RETRY_MAX_DELAY_SECONDS,
            _STARTUP_OWNERSHIP_RETRY_BASE_DELAY_SECONDS * (2**exponent),
        )
        await asyncio.sleep(max(0.0, delay))

    async def start(self) -> None:
        # 这个事件循环上没人取的任务异常、回调异常和未关闭的资源交给日志系统记录：
        # asyncio 自带的处理器会把异常消息拼进日志。
        asyncio.get_running_loop().set_exception_handler(asyncio_exception_handler)
        async with self._lifecycle_lock.get():
            if self._stopping:
                raise RuntimeError(
                    f"Cannot start application in lifecycle state {self._lifecycle_state.value}"
                )
            if self._lifecycle_state is _AppLifecycleState.RUNNING:
                return
            if self._lifecycle_state in {
                _AppLifecycleState.STOPPING,
                _AppLifecycleState.STOPPED,
                _AppLifecycleState.FAILED,
            }:
                raise RuntimeError(
                    f"Cannot start application in lifecycle state {self._lifecycle_state.value}"
                )
            if self._lifecycle_state is not _AppLifecycleState.NEW:
                raise RuntimeError("Application start is already in progress")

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
                    # A clean rollback owns no runtime side effects.  Release
                    # its startup-only revision claim so a same-revision
                    # pre-start apply/retry can run, while keeping generation
                    # counters and the fail-closed security revision monotonic.
                    with self._runtime_auth_lock:
                        self._config_apply_owner    = None
                        self._config_apply_revision = -1
                if isinstance(start_error, asyncio.CancelledError):
                    raise
                deferred_cancellation.raise_if_requested(cause=start_error)
                if isinstance(start_error, Exception):
                    raise
                raise ApplicationLifecycleFatalError(start_error) from None

            self._lifecycle_state = _AppLifecycleState.RUNNING

    async def _start_runtime(self) -> None:
        startup_snapshot = self._latest_startup_snapshot()
        startup_config   = startup_snapshot.config

        concurrency     = _runtime_max_concurrency(startup_config)
        session_timeout = _runtime_session_timeout(startup_config)
        self._apply_dispatcher_concurrency(concurrency)
        self.session_manager.set_default_timeout(session_timeout)

        self.http_session = aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(keepalive_timeout=DEFAULT_HTTP_KEEPALIVE_SECONDS),
            timeout=aiohttp.ClientTimeout(
                total   = DEFAULT_HTTP_TIMEOUT_SECONDS,
                connect = DEFAULT_HTTP_CONNECT_TIMEOUT_SECONDS,
            ),
        )

        self._defer_plugin_schedule_updates = True
        try:
            await self.plugin_manager.load_all()
        finally:
            self._defer_plugin_schedule_updates = False
        self.scheduler.ensure_started()
        self._reschedule("startup")

        self._session_cleanup_task = asyncio.create_task(
            _run_background_operation(self._cleanup_sessions_loop)
        )

        # Build every authentication holder from one immutable snapshot.
        # Another thread can publish security state during this operation.
        # Retry until one owner remains current across each await and publication.
        ownership_started_at = time.monotonic()
        ownership_attempt    = 0
        while not self._stopping:
            ownership_attempt += 1
            startup_snapshot = self._latest_startup_snapshot()
            owner            = self._claim_or_reuse_startup_owner(startup_snapshot)
            if owner is None:
                await self._wait_for_startup_ownership_retry(
                    attempt    = ownership_attempt,
                    started_at = ownership_started_at,
                    reason     = "claim_rejected",
                )
                continue
            config  = startup_snapshot.config
            secrets = _trusted_secrets(startup_snapshot)
            onebot_token, onebot_credentials_trusted = _onebot_credentials(startup_snapshot)
            http_base = str(config.get("onebot_http_base", "") or "").strip()

            ownership_lost_reason = ""
            with self._runtime_auth_lock:
                if not self._owns_config_apply_locked(owner):
                    ownership_lost_reason = "before_http_publish"
                elif http_base:
                    sender = OneBotHttpSender(
                        http_base,
                        onebot_token,
                        self.http_session,
                        credentials_trusted=onebot_credentials_trusted,
                    )
                    if not self._owns_config_apply_locked(owner):
                        sender.update(http_base, "", credentials_trusted=False)
                        ownership_lost_reason = "during_http_publish"
                    else:
                        self.http_sender = sender
                else:
                    self.http_sender      = None
                    ownership_lost_reason = ""

            if ownership_lost_reason:
                await self._wait_for_startup_ownership_retry(
                    attempt    = ownership_attempt,
                    started_at = ownership_started_at,
                    reason     = ownership_lost_reason,
                )
                continue

            await self._reconcile_ws_client(
                enable_ws           = bool(config.get("enable_ws_client", True)),
                ws_uri              = str(config.get("onebot_ws_uri", "") or "").strip(),
                token               = onebot_token,
                credentials_trusted = onebot_credentials_trusted,
                queue_size          = self._parse_ws_queue_size(config),
                owner               = owner,
            )
            if not self._owns_config_apply(owner):
                await self._wait_for_startup_ownership_retry(
                    attempt    = ownership_attempt,
                    started_at = ownership_started_at,
                    reason     = "after_ws_reconcile",
                )
                continue
            await self._reconcile_inbound_manager(config, secrets, owner=owner)
            if self._owns_config_apply(owner):
                break
            await self._wait_for_startup_ownership_retry(
                attempt    = ownership_attempt,
                started_at = ownership_started_at,
                reason     = "after_inbound_reconcile",
            )

        if self._stopping:
            return

        # Start the watcher only after all startup auth holders are safely
        # published. It can no longer overtake provisional startup objects.
        self._config_watch_task = asyncio.create_task(
            _run_background_operation(self.config_manager.watch)
        )
        self._configure_plugin_watch(
            startup_snapshot.config,
            poll_interval=_runtime_plugin_poll_interval(startup_snapshot.config),
        )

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
        # 1. Freeze and converge every control-plane task before touching the
        # runtime objects it may still reconcile, reload or reschedule.
        await self._run_shutdown_step(
            "background config apply tasks",
            self._cancel_config_apply_tasks,
            errors,
        )
        await self._run_shutdown_step(
            "background plugin watch tasks",
            self._cancel_plugin_watch_tasks,
            errors,
        )
        for attr_name in (
            "_config_watch_task",
            "_reload_task",
            "_session_cleanup_task",
        ):
            await self._run_shutdown_step(
                f"background task {attr_name}",
                functools.partial(self._cancel_task, attr_name),
                errors,
            )

        live_control_tasks = self._live_control_plane_tasks()
        if live_control_tasks:
            message = (
                "runtime cleanup deferred while control-plane tasks are still running: "
                + ", ".join(live_control_tasks)
            )
            errors.append(message)
            logger.warning(
                LogEvent(
                    "shutdown.deferred",
                    stage = "control_plane",
                    tasks = "+".join(label.replace(" ", "_") for label in live_control_tasks),
                )
            )
            return

        # 2. Stop every ingress path and its in-flight work before removing
        # scheduler/plugin dependencies used by event callbacks.
        inbound_stopped = await self._run_shutdown_step(
            "inbound server",
            self._stop_inbound_manager,
            errors,
        )
        ws_client_stopped = await self._run_shutdown_step(
            "WebSocket client",
            self._stop_ws_client,
            errors,
        )
        ws_listener_stopped = await self._run_shutdown_step(
            "WebSocket listener task",
            lambda: self._cancel_task("_ws_client_task"),
            errors,
        )
        if not all((inbound_stopped, ws_client_stopped, ws_listener_stopped)):
            message = "scheduler, plugin and HTTP cleanup deferred until ingress shutdown converges"
            errors.append(message)
            logger.warning(LogEvent("shutdown.deferred", stage="ingress"))
            return

        # 3. 先停止调度，之后再卸载可能被任务引用的插件。若旧任务仍在
        # 收敛，必须保留插件和共享连接供它完成清理，下一次 stop 再继续。
        scheduler_stopped = await self._run_shutdown_step(
            "scheduler",
            self._stop_scheduler,
            errors,
        )
        if not scheduler_stopped:
            message = "plugin and HTTP cleanup deferred until scheduler shutdown converges"
            errors.append(message)
            logger.warning(LogEvent("shutdown.deferred", stage="scheduler"))
            return

        plugins_unloaded = await self._unload_plugins_for_shutdown(errors)
        if not plugins_unloaded:
            message = "HTTP cleanup deferred until plugin shutdown converges"
            errors.append(message)
            logger.warning(LogEvent("shutdown.deferred", stage="plugins"))
            return

        # 4. 最后释放共享连接。引用先清空，防止并发回调继续复用半关闭对象。
        await self._run_shutdown_step("HTTP session", self._close_http_session, errors)

    def _live_control_plane_tasks(self) -> tuple[str, ...]:
        live: list[str] = []
        config_tasks    = set(self._config_apply_tasks)
        if self._config_apply_task is not None:
            config_tasks.add(self._config_apply_task)
        if any(not task.done() for task in config_tasks):
            live.append("config apply")

        plugin_watch_tasks = set(self._plugin_watch_tasks)
        if self._plugin_watch_task is not None:
            plugin_watch_tasks.add(self._plugin_watch_task)
        if any(not task.done() for task in plugin_watch_tasks):
            live.append("plugin watcher")
        restart_task = self._plugin_watch_restart_task
        if restart_task is not None and not restart_task.done():
            live.append("plugin watcher restart")

        for attr_name, label in (
            ("_config_watch_task", "config watcher"),
            ("_reload_task", "plugin reload"),
            ("_session_cleanup_task", "session maintenance"),
        ):
            task = getattr(self, attr_name, None)
            if task is not None and not task.done():
                live.append(label)
        return tuple(live)

    async def _run_shutdown_step(
        self,
        name: str,
        operation: Callable[[], Awaitable[None]],
        errors: list[str],
    ) -> bool:
        """运行一个关停阶段，并把错误记入汇总而不是中断关停。"""
        try:
            await operation()
        except BaseException as exc:
            errors.append(f"{name}: {type(exc).__name__}: {exc}")
            logger.exception(LogEvent("shutdown.step.failed", step=name.replace(" ", "_")))
            return False
        return True

    async def _stop_inbound_manager(self) -> None:
        lock = self._inbound_reconcile_lock.get()
        try:
            await asyncio.wait_for(
                lock.acquire(),
                timeout=self._background_task_stop_timeout_seconds,
            )
        except TimeoutError as exc:
            raise RuntimeError("timed out waiting for inbound reconciliation to finish") from exc
        try:
            current                        = self.inbound_manager
            managers: list[InboundManager] = []
            for manager in (current, *self._inbound_cleanup_pending):
                if manager is not None and all(manager is not item for item in managers):
                    managers.append(manager)
            failed: list[tuple[InboundManager, BaseException]] = []
            for manager in managers:
                quarantined_error = self._inbound_cleanup_quarantine.pop(
                    id(manager),
                    None,
                )
                if quarantined_error is not None:
                    # The candidate already failed one cleanup attempt in the
                    # operation that triggered this rollback.  Preserve that
                    # failure and ownership. A later explicit stop retries it.
                    failed.append((manager, quarantined_error))
                    continue
                try:
                    await manager.stop()
                except BaseException as exc:
                    failed.append((manager, exc))
                else:
                    self._inbound_cleanup_quarantine.pop(id(manager), None)
            failed_managers               = [manager for manager, _ in failed]
            self._inbound_cleanup_pending = [
                manager for manager in failed_managers if current is None or manager is not current
            ]
            if current is not None and any(current is manager for manager in failed_managers):
                self.inbound_manager = current
            else:
                self.inbound_manager = None
            if failed:
                summary = "; ".join(f"{type(exc).__name__}: {exc}" for _, exc in failed)
                raise RuntimeError(f"inbound cleanup failed: {summary}") from failed[0][1]
            if managers:
                logger.info(LogEvent("inbound.stopped"))
        finally:
            lock.release()

    def _forget_stopped_ws_client(self, client: OneBotWsClient) -> None:
        """WS 客户端确认停止后清除对它的全部引用。"""

        self._ws_client_stop_task = None
        if self.ws_client is client:
            self.ws_client = None
        if self._ws_client_auth_quarantine is client:
            self._ws_client_auth_quarantine = None
        logger.info(LogEvent("ws.client.stopped"))

    async def _stop_ws_client(self, *, owner: _ConfigApplyOwner | None = None) -> None:
        if not self._owns_config_apply(owner):
            return
        client = self.ws_client
        if client is None:
            if self._owns_config_apply(owner):
                self._ws_client_stop_task = None
            return

        stop_task = self._ws_client_stop_task
        if stop_task is not None and stop_task.done():
            try:
                stop_task.result()
            except asyncio.CancelledError:
                pass
            except _OwnedTaskFatalError as exc:
                self._ws_client_stop_task = None
                self.ws_client            = client
                raise ApplicationLifecycleFatalError(exc.original) from None
            except BaseException as exc:
                logger.warning(LogEvent("ws.client.stop_failed", error=exc))
            else:
                if not self._owns_config_apply(owner):
                    return
                self._forget_stopped_ws_client(client)
                return
            self._ws_client_stop_task = None
            stop_task                 = None

        if stop_task is None:
            if not self._owns_config_apply(owner):
                return
            stop_task                 = asyncio.create_task(_run_owned_operation(client.stop))
            self._ws_client_stop_task = stop_task
        stop_timeout   = self._background_task_stop_timeout_seconds
        client_timeout = getattr(client, "_shutdown_timeout_seconds", None)
        if isinstance(client_timeout, (int, float)) and not isinstance(client_timeout, bool):
            # The client owns one absolute internal deadline.  Give its
            # bounded cleanup a small scheduling margin rather than cancelling
            # it at the exact instant it is about to report convergence.
            stop_timeout = max(stop_timeout, max(0.0, float(client_timeout)) + 0.25)
        _done, pending = await asyncio.wait(
            {stop_task},
            timeout=stop_timeout,
        )
        with self._runtime_auth_lock:
            if not self._owns_config_apply_locked(owner):
                return
            if pending:
                stop_task.cancel()
                self.ws_client = client
                raise RuntimeError(f"WebSocket client stop exceeded {stop_timeout:.3f}s")
            try:
                stop_task.result()
            except _OwnedTaskFatalError as exc:
                self._ws_client_stop_task = None
                self.ws_client            = client
                raise ApplicationLifecycleFatalError(exc.original) from None
            except BaseException:
                self._ws_client_stop_task = None
                self.ws_client            = client
                raise
            else:
                self._forget_stopped_ws_client(client)

    async def _stop_scheduler(self) -> None:
        await self.scheduler.shutdown_async(wait=True)
        logger.info(LogEvent("scheduler.stopped"))

    async def _unload_plugins_for_shutdown(self, errors: list[str]) -> bool:
        budget   = self.plugin_manager.execution_drain_timeout_seconds
        deadline = time.monotonic() + budget
        try:
            plugin_names = self.plugin_manager.list_runtime_plugins()
        except BaseException as exc:
            errors.append(f"plugin list: {type(exc).__name__}: {exc}")
            logger.exception(LogEvent("shutdown.plugins.list_failed"))
            return False

        for index, name in enumerate(plugin_names):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                message = (
                    f"plugin shutdown budget exhausted after {budget:.3f}s; "
                    f"remaining plugins: {', '.join(plugin_names[index:])}"
                )
                errors.append(message)
                logger.warning(
                    LogEvent(
                        "shutdown.plugins.budget_exhausted",
                        budget_s  = round(budget, 3),
                        remaining = len(plugin_names) - index,
                    )
                )
                break
            await self._run_shutdown_step(
                f"plugin {name}",
                functools.partial(
                    self._unload_plugin_with_budget,
                    name,
                    remaining,
                ),
                errors,
            )
        try:
            remaining_plugins = self.plugin_manager.list_runtime_plugins()
        except BaseException as exc:
            errors.append(f"plugin post-drain list: {type(exc).__name__}: {exc}")
            logger.exception(LogEvent("shutdown.plugins.recheck_failed"))
            return False
        if remaining_plugins:
            message = "plugin drain incomplete; quarantined callbacks still running: " + ", ".join(
                remaining_plugins
            )
            errors.append(message)
            logger.warning(
                LogEvent(
                    "shutdown.plugins.drain_incomplete",
                    remaining="+".join(remaining_plugins),
                )
            )
            return False

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            message = f"plugin sync broker close exceeded shared {budget:.3f}s budget"
            errors.append(message)
            logger.warning(
                LogEvent("shutdown.plugins.broker_budget_exceeded", budget_s=round(budget, 3))
            )
            return False
        broker_closed = await self._run_shutdown_step(
            "plugin sync broker",
            lambda: self._close_plugin_execution_broker(remaining),
            errors,
        )
        if not broker_closed:
            return False
        logger.info(LogEvent("shutdown.plugins.done", total=len(plugin_names)))
        return True

    async def _unload_plugin_with_budget(self, name: str, remaining: float) -> None:
        await asyncio.wait_for(
            self.plugin_manager.unload_plugin(name, drain_timeout_seconds=remaining),
            timeout=remaining,
        )

    async def _close_plugin_execution_broker(self, remaining: float) -> None:
        result = await asyncio.wait_for(
            self.plugin_manager.close(timeout_seconds=remaining), timeout=remaining
        )
        if not result.drained:
            raise RuntimeError(f"sync broker drain incomplete; pending={result.pending_callbacks}")

    async def _close_http_session(self) -> None:
        if self.http_session is not None:
            await self.http_session.close()
            self.http_session = None
            logger.info(LogEvent("http_session.closed"))
        self.http_sender = None

    async def _cancel_config_apply_tasks(self) -> None:
        tasks   = set(self._config_apply_tasks)
        current = self._config_apply_task
        if current is not None:
            tasks.add(current)
        if not tasks:
            self._config_apply_task = None
            return

        pending, failures = await self._cancel_and_collect(tasks)

        self._config_apply_tasks = {task for task in self._config_apply_tasks if not task.done()}
        self._config_apply_tasks.update(pending)
        if pending:
            if self._config_apply_task not in pending:
                self._config_apply_task = next(iter(pending))
            details = ""
            if failures:
                details = "; completed failures: " + "; ".join(
                    f"{type(exc).__name__}: {exc}" for exc in failures
                )
            raise RuntimeError(
                f"{len(pending)} runtime configuration task(s) ignored cancellation within "
                f"{self._background_task_stop_timeout_seconds:.3f}s{details}"
            )

        self._config_apply_tasks.clear()
        if self._config_apply_task in tasks:
            self._config_apply_task = None
        if failures:
            summary = "; ".join(f"{type(exc).__name__}: {exc}" for exc in failures)
            raise RuntimeError(f"runtime configuration task(s) failed: {summary}") from failures[0]

    async def _cancel_and_collect(
        self,
        tasks: set[asyncio.Task[Any]],
    ) -> tuple[set[asyncio.Task[Any]], list[BaseException]]:
        """取消一组任务并在超时内等待；返回仍未结束的任务和已结束任务中的异常。"""

        for task in tasks:
            if not task.done():
                task.cancel()
        done, pending = await asyncio.wait(
            tasks, timeout=self._background_task_stop_timeout_seconds
        )
        failures: list[BaseException] = []
        for task in done:
            try:
                task.result()
            except asyncio.CancelledError:
                pass
            except BaseException as exc:
                failures.append(exc)
        return pending, failures

    async def _cancel_plugin_watch_tasks(self) -> None:
        self._plugin_watch_desired          = False
        self._plugin_watch_restart_pending  = False
        self._plugin_watch_restart_failures = 0
        tasks                               = set(self._plugin_watch_tasks)
        current                             = self._plugin_watch_task
        if current is not None:
            tasks.add(current)
        restart_task = self._plugin_watch_restart_task
        if restart_task is not None:
            tasks.add(restart_task)
        if not tasks:
            self._plugin_watch_task         = None
            self._plugin_watch_restart_task = None
            return

        pending, failures = await self._cancel_and_collect(tasks)

        pending_watchers         = pending - ({restart_task} if restart_task is not None else set())
        self._plugin_watch_tasks = {task for task in self._plugin_watch_tasks if not task.done()}
        self._plugin_watch_tasks.update(pending_watchers)
        if pending:
            if pending_watchers and self._plugin_watch_task not in pending_watchers:
                self._plugin_watch_task = next(iter(pending_watchers))
            if restart_task in pending:
                self._plugin_watch_restart_task = restart_task
            raise RuntimeError(
                f"{len(pending)} plugin watcher task(s) ignored cancellation within "
                f"{self._background_task_stop_timeout_seconds:.3f}s"
            )

        self._plugin_watch_tasks.clear()
        if self._plugin_watch_task in tasks:
            self._plugin_watch_task = None
        if self._plugin_watch_restart_task in tasks:
            self._plugin_watch_restart_task = None
        if failures:
            summary = "; ".join(f"{type(exc).__name__}: {exc}" for exc in failures)
            raise RuntimeError(f"plugin watcher task(s) failed: {summary}") from failures[0]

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

    async def _notify_pending_secrets_change(self, change: PendingSecretsChange) -> None:
        """使用当前可信 OneBot 通道把外部候选摘要私聊给管理员。"""

        admin_ids = tuple(sorted(self.identity_service.admin_ids))
        if not admin_ids:
            logger.warning(LogEvent("secrets.pending.no_admin"))
            return
        message = [text(_format_pending_secrets_notice(change))]
        for admin_id in admin_ids:
            action = {
                "action"              : "send_private_msg",
                "params"              : {"user_id": admin_id, "message": message},
                ACTION_BYPASS_SINK_KEY: True,
            }
            try:
                sent = await self._send_action(action)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(
                    LogEvent("secrets.pending.notify_failed", admin_id=admin_id, error=exc)
                )
                continue
            if sent is not True:
                logger.warning(LogEvent("secrets.pending.unconfirmed", admin_id=admin_id))

    def _apply_security_snapshot(self, snapshot: ConfigSnapshot) -> None:
        with self._runtime_auth_lock:
            self._apply_security_snapshot_locked(snapshot)

    def _apply_security_snapshot_locked(self, snapshot: ConfigSnapshot) -> None:
        """密钥发布时同步撤销或轮换所有已发布凭据。此处先于普通配置回调执行，新版本同时使旧的运行时协调任务失效。"""

        if snapshot.revision < self._security_revision:
            logger.debug(
                LogEvent(
                    "config.security.stale",
                    revision = snapshot.revision,
                    latest   = self._security_revision,
                )
            )
            return

        new_security_generation = True
        if snapshot.revision == self._security_revision:
            accepted = self._security_snapshot
            if accepted is not None and snapshot == accepted:
                # ConfigManager.snapshot() may materialize another immutable
                # object for the same revision.  Equality is the publication
                # identity here. Treating object identity as a new generation
                # can cancel the only task that is able to converge revocation.
                snapshot                = accepted
                new_security_generation = False
            elif self._security_conflict_revision == snapshot.revision:
                logger.error(
                    LogEvent("config.security.conflict_ignored", revision=snapshot.revision)
                )
                if accepted is None:
                    return
                snapshot                = accepted
                new_security_generation = False
            else:
                logger.critical(
                    LogEvent("config.security.conflict_revoked", revision=snapshot.revision)
                )
                baseline = accepted or snapshot
                snapshot = ConfigSnapshot(
                    config         = baseline.config,
                    secrets        = {},
                    revision       = snapshot.revision,
                    config_status  = baseline.config_status,
                    secrets_status = ConfigSourceStatus.INCONSISTENT,
                )
                self._security_conflict_revision = snapshot.revision
        else:
            self._security_conflict_revision = None

        if new_security_generation:
            self._security_generation += 1
            self._security_snapshot = snapshot
        self._security_revision = snapshot.revision

        trusted_secrets = _trusted_secrets(snapshot)
        onebot_token, onebot_credentials_trusted = _onebot_credentials(snapshot)
        inbound_token = _inbound_credentials(snapshot)
        if (onebot_token, onebot_credentials_trusted) != (
            self._runtime_onebot_token,
            self._runtime_onebot_credentials_trusted,
        ):
            self._onebot_auth_generation += 1
        self._runtime_onebot_token               = onebot_token
        self._runtime_onebot_credentials_trusted = onebot_credentials_trusted
        self._runtime_inbound_token              = inbound_token
        self.identity_service.load_admins(trusted_secrets)

        desired_http_base = str(snapshot.config.get("onebot_http_base", "") or "").strip()
        desired_http_base = desired_http_base.rstrip("/")
        sender            = self.http_sender
        if sender is not None:
            try:
                holder_endpoint = sender.http_base
                holder_matches  = bool(desired_http_base and holder_endpoint == desired_http_base)
                holder_trusted  = holder_matches and onebot_credentials_trusted
                holder_token    = onebot_token if holder_trusted else ""
                sender.update(
                    holder_endpoint,
                    holder_token,
                    credentials_trusted=holder_trusted,
                )
                _require_onebot_holder_credentials(
                    sender,
                    endpoint_attribute = "http_base",
                    expected_endpoint  = holder_endpoint,
                    expected_token     = holder_token,
                    expected_trust     = holder_trusted,
                )
            except BaseException as exc:
                logger.exception(LogEvent("auth.rotate.failed", transport="http"), exc_info=exc)
                # HTTP senders own no background resource.  Detaching the
                # uncertain holder is the only safe publication after its
                # update failed to apply the revocation.
                if self.http_sender is sender:
                    self.http_sender = None

        desired_ws_uri     = str(snapshot.config.get("onebot_ws_uri", "") or "").strip()
        desired_ws_enabled = bool(snapshot.config.get("enable_ws_client", True))
        ws_client          = self.ws_client
        if ws_client is not None:
            try:
                holder_endpoint = ws_client.ws_uri
                holder_matches  = bool(
                    desired_ws_enabled and desired_ws_uri and holder_endpoint == desired_ws_uri
                )
                holder_trusted = holder_matches and onebot_credentials_trusted
                holder_token   = onebot_token if holder_trusted else ""
                ws_client.update(
                    holder_endpoint,
                    holder_token,
                    credentials_trusted=holder_trusted,
                )
                _require_onebot_holder_credentials(
                    ws_client,
                    endpoint_attribute = "ws_uri",
                    expected_endpoint  = holder_endpoint,
                    expected_token     = holder_token,
                    expected_trust     = holder_trusted,
                )
            except BaseException as exc:
                logger.exception(LogEvent("auth.rotate.failed", transport="ws"), exc_info=exc)
                # Retain ownership so asynchronous reconciliation can stop the
                # socket, but remove it from every send/receive trust boundary
                # immediately.  Cancelling the listener is best-effort and is
                # thread-safe when the security callback runs off-loop.
                self._ws_client_auth_quarantine = ws_client
                ws_task                         = self._ws_client_task
                if ws_task is not None and not ws_task.done():
                    try:
                        ws_task.get_loop().call_soon_threadsafe(ws_task.cancel)
                    except BaseException as schedule_error:
                        try:
                            ws_task.cancel()
                        except BaseException as cancel_error:
                            logger.error(
                                LogEvent(
                                    "auth.ws_cancel.failed",
                                    schedule_error = schedule_error,
                                    cancel_error   = cancel_error,
                                )
                            )
            else:
                if self._ws_client_auth_quarantine is ws_client:
                    self._ws_client_auth_quarantine = None

        desired_inbound_key: tuple[Any, ...] | None = None
        try:
            desired_inbound_key = InboundManager.config_key_from_config(
                config = snapshot.config,
                token  = inbound_token,
            )
        except BaseException as exc:
            logger.warning(LogEvent("config.inbound.invalid", error=exc))
        self._runtime_inbound_key = desired_inbound_key
        stand_in                  = self._inbound_stand_in
        if stand_in is not None and stand_in[1] != desired_inbound_key:
            # 监听配置又变了：旧监听器不再顶替任何已发布的监听器，按未声明的收回凭据。
            self._inbound_stand_in = None
        inbound_holders: list[InboundManager] = []
        for manager in (
            self.inbound_manager,
            *self._active_inbound_candidates(),
            *tuple(self._inbound_cleanup_pending),
        ):
            if manager is not None and all(manager is not item for item in inbound_holders):
                inbound_holders.append(manager)
        for manager in inbound_holders:
            try:
                manager.update_token(
                    self._inbound_token_for_locked(manager, desired_inbound_key, inbound_token)
                )
            except BaseException as exc:
                logger.exception(LogEvent("auth.rotate.failed", transport="inbound"), exc_info=exc)

    def _claim_config_apply_owner(
        self,
        snapshot: ConfigSnapshot,
    ) -> _ConfigApplyOwner | None:
        with self._runtime_auth_lock:
            if snapshot.revision <= self._config_apply_revision:
                logger.debug(
                    LogEvent(
                        "config.apply.stale",
                        revision = snapshot.revision,
                        latest   = self._config_apply_revision,
                    )
                )
                return None
            if snapshot.revision < self._security_revision:
                logger.debug(
                    LogEvent(
                        "config.apply.behind_security",
                        revision          = snapshot.revision,
                        security_revision = self._security_revision,
                    )
                )
                return None

            self._config_apply_generation += 1
            self._config_apply_revision = snapshot.revision
            owner                       = _ConfigApplyOwner(
                generation          = self._config_apply_generation,
                revision            = snapshot.revision,
                security_generation = self._security_generation,
            )
            self._config_apply_owner = owner
            return owner

    def _owns_config_apply(self, owner: _ConfigApplyOwner | None) -> bool:
        with self._runtime_auth_lock:
            return self._owns_config_apply_locked(owner)

    def _owns_config_apply_locked(self, owner: _ConfigApplyOwner | None) -> bool:
        return owner is None or (
            not self._stopping
            and owner == self._config_apply_owner
            and owner.security_generation == self._security_generation
            and owner.revision == self._config_apply_revision
        )

    def _latest_safe_inbound_token(self, manager: InboundManager) -> str:
        with self._runtime_auth_lock:
            return self._inbound_token_for_locked(
                manager,
                self._runtime_inbound_key,
                self._runtime_inbound_token,
            )

    def _inbound_token_for_locked(
        self,
        manager: InboundManager,
        desired_key: tuple[Any, ...] | None,
        token: str,
    ) -> str:
        """``manager`` 此刻能持有的入站凭据，只会是当前发布的 ``token`` 或空。

        它就是已发布配置声明的监听器时给凭据；它在顶替已发布配置声明、却没能启动的那个监听器时
        也给，好让入站不断；其余一律为空。旧监听器从不拿回它原来的凭据。
        """

        if desired_key is None or not token:
            return ""
        if self._inbound_manager_key(manager) == desired_key:
            return token
        stand_in = self._inbound_stand_in
        if stand_in is not None and stand_in[0] is manager and stand_in[1] == desired_key:
            return token
        return ""

    def _apply_dispatcher_concurrency(self, concurrency: int) -> None:
        """把分发器的并发上限调成 ``concurrency``。"""

        self.dispatcher.semaphore.resize(concurrency)
        self._dispatcher_concurrency = concurrency

    def _apply_config(self, snapshot: ConfigSnapshot) -> None:
        """应用配置变更"""
        try:
            self._apply_config_impl(snapshot)
        except Exception:
            raise
        except BaseException as exc:
            raise ApplicationLifecycleFatalError(exc) from None

    def _apply_config_impl(self, snapshot: ConfigSnapshot) -> None:
        self._apply_security_snapshot(snapshot)
        with self._runtime_auth_lock:
            if (
                snapshot.revision != self._security_revision
                or self._security_snapshot is None
                or snapshot != self._security_snapshot
            ):
                logger.error(LogEvent("config.apply.security_rejected", revision=snapshot.revision))
                return
        owner = self._claim_config_apply_owner(snapshot)
        if owner is None:
            return
        if not self._owns_config_apply(owner):
            return
        if self._stopping:
            logger.debug(LogEvent("config.apply.skip.stopping"))
            return
        config = snapshot.config

        # Validate every scalar before changing any runtime-owned component.
        session_timeout = _runtime_session_timeout(config)
        concurrency     = _runtime_max_concurrency(config)
        poll_interval   = _runtime_plugin_poll_interval(config)

        self.dispatcher.refresh_prefix_cache()
        self.plugin_manager.configure_execution(config.get("plugin_execution", {}))
        self._configure_plugin_watch(config, poll_interval=poll_interval)
        self.session_manager.set_default_timeout(session_timeout)

        if concurrency != self._dispatcher_concurrency:
            self._apply_dispatcher_concurrency(concurrency)

        timezone = _runtime_timezone(config)
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            scheduler = self.scheduler.scheduler
            if scheduler is None or not bool(getattr(scheduler, "running", False)):
                # A pre-start synchronous reload can safely update the lazy
                # factory input. The next start will create the right zone.
                self.scheduler.timezone = timezone
                return
            if timezone != self.scheduler.timezone:
                raise RuntimeError(
                    "cannot change a running scheduler timezone without an event loop"
                ) from None
            return

        # Timezone reconciliation is required even before the HTTP session
        # exists (for example after a clean startup rollback).  The runtime
        # method itself gates only the network components that need a session.
        for current_task in tuple(self._config_apply_tasks):
            if not current_task.done():
                current_task.cancel()
        task = asyncio.create_task(self._apply_runtime_config(snapshot, owner=owner))
        self._config_apply_tasks.add(task)
        self._config_apply_task = task

        def config_apply_done(done: asyncio.Task[None]) -> None:
            self._config_apply_tasks.discard(done)
            if self._config_apply_task is done:
                self._config_apply_task = None
            try:
                done.result()
            except asyncio.CancelledError:
                pass
            except BaseException as exc:
                logger.exception(LogEvent("config.apply.failed"), exc_info=exc)

        task.add_done_callback(config_apply_done)

    def reload_config(self) -> None:
        """重新加载配置并应用变更"""
        if self._stopping:
            logger.debug(LogEvent("config.reload.skip.stopping"))
            return
        try:
            self.config_manager.reload(notify=True)
        except Exception:
            # Invalid config keeps the last-known-good public config but may
            # revoke secrets.  Apply that fail-closed snapshot before callers
            # observe the original reload error.
            snapshot = self.config_manager.snapshot()
            try:
                self._apply_config(snapshot)
            except BaseException as apply_error:
                logger.exception(LogEvent("config.fail_closed.apply_failed"), exc_info=apply_error)
            raise

    async def _apply_runtime_config(
        self,
        snapshot: ConfigSnapshot,
        *,
        owner: _ConfigApplyOwner | None = None,
    ) -> None:
        await _run_background_operation(
            lambda: self._apply_runtime_config_impl(snapshot, owner=owner)
        )

    async def _apply_runtime_config_impl(
        self,
        snapshot: ConfigSnapshot,
        *,
        owner: _ConfigApplyOwner | None = None,
    ) -> None:
        config  = snapshot.config
        secrets = _trusted_secrets(snapshot)
        if not self._owns_config_apply(owner):
            return

        timezone = _runtime_timezone(config)
        if timezone != self.scheduler.timezone:
            if not self._owns_config_apply(owner):
                return
            await self.scheduler.reset_async(timezone)
            if not self._owns_config_apply(owner):
                return
            self._reschedule("startup")

        if not self._owns_config_apply(owner):
            return
        if not self.http_session:
            return

        http_base = str(config.get("onebot_http_base", "") or "").strip()
        onebot_token, onebot_credentials_trusted = _onebot_credentials(snapshot)
        with self._runtime_auth_lock:
            if not self._owns_config_apply_locked(owner):
                return
            if http_base:
                if not self.http_sender:
                    self.http_sender = OneBotHttpSender(
                        http_base,
                        onebot_token,
                        self.http_session,
                        credentials_trusted=onebot_credentials_trusted,
                    )
                else:
                    self.http_sender.update(
                        http_base,
                        onebot_token,
                        credentials_trusted=onebot_credentials_trusted,
                    )
            else:
                self.http_sender = None

        enable_ws     = bool(config.get("enable_ws_client", True))
        ws_uri        = str(config.get("onebot_ws_uri", "") or "").strip()
        ws_queue_size = self._parse_ws_queue_size(config)
        await self._reconcile_ws_client(
            enable_ws           = enable_ws,
            ws_uri              = ws_uri,
            token               = onebot_token,
            credentials_trusted = onebot_credentials_trusted,
            queue_size          = ws_queue_size,
            owner               = owner,
        )

        if not self._owns_config_apply(owner):
            return
        await self._reconcile_inbound_manager(config, secrets, owner=owner)
