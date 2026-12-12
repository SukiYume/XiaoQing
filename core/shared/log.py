"""按请求编号记录脱敏事件，共用控制台、轮转文件和未捕获异常出口。"""

from __future__ import annotations

import asyncio
import contextvars
import copy
import logging
import re
import sys
import threading
import time
import uuid
from collections import defaultdict
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from types import MappingProxyType, TracebackType
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr

LevelName = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


_LOG_FILE_NAME  = "xiaoqing.log"
_DATE_FORMAT    = "%Y-%m-%d %H:%M:%S"
_CONSOLE_FORMAT = "%(asctime)s [%(levelname)s] [%(request_id)s] %(name)s: %(message)s"
_FILE_FORMAT    = (
    "%(asctime)s [%(levelname)s] [%(request_id)s] %(name)s (%(filename)s:%(lineno)d): %(message)s"
)
_MAX_MESSAGE_CHARS = 4000
_PROJECT_ROOT      = Path(__file__).resolve().parents[2]
# 项目自己的 logger（``__main__``、``main`` 是进程入口）：``logging.level`` 管它们，它们不用
# LogEvent 的记录照常格式化。其余都是第三方库：默认 WARNING，``level`` 更严时跟着更严，
# 记录的格式化参数按字段规则脱敏。
_PROJECT_LOGGERS    = ("core", "plugins", "scripts", "main", "__main__")
_OTHER_LOGGER_LEVEL = logging.WARNING
_TOKEN_RE           = re.compile(r"[a-zA-Z0-9_.:/@+-]{1,128}")
_PLAIN_NAME_RE      = re.compile(r"[a-zA-Z0-9_.-]{1,64}")
_CONTROL_RE         = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")
# 文本字段仅记录程序生成的操作标识，模型正文、凭据和其他自由文本统一屏蔽。
_LABEL_FIELDS = frozenset(
    "method message_kind post_type message_type plugin component category stage kind status transport source field error_type platform command_name command_kind action reason_code code role task sandbox handler mode operation result to_provider from_provider finish_reason_code config_status secrets_status model choice subject via state phase source_plugin".split()
)
_NUMBER_FIELDS = frozenset(
    "temperature top_p max_tokens max_retry message_len count total failures attempts options distinct code status new episodes received pending bytes size elapsed timeout revision added available batches candidates chats completion_tokens confirmed continued done dropped due enabled events forced history_items items kb_hits limit lines llm_calls messages model_calls newer_messages offers photos picked queued running sent steps superseded term_hits terms touched tries unfinished cached_tokens prompt_tokens used_profile used_summary_fallback semantic_attempt semantic_retry_limit animated approve brain_chat brain_chat_enabled counting direct_mentioned generation is_private mentioned n parsed_json prefer_emoji role_index self support transcoded unloaded weekly diary port".split()
)
_NUMBER_SUFFIXES = ("_count", "_chars", "_length", "_ms", "_seconds", "_bytes", "_s", "_tokens")


class LoggingSettings(BaseModel):
    """配置文件 ``logging`` 块的唯一定义。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    level    : LevelName = "INFO"
    levels   : dict[StrictStr, LevelName] = Field(default_factory=dict)
    console  : StrictBool = True
    file     : StrictBool = True
    keep_days: int = Field(default=5, ge=1, le=365)


# ============================================================
# request id 关联
# ============================================================

_request_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "xiaoqing_log_request_id", default=None
)


@contextmanager
def log_scope(request_id: str | None) -> Iterator[None]:
    """在块内让日志带上 ``request_id``；传 ``None`` 表示清空，退出时恢复进入前的值。"""

    token = _request_id.set(request_id)
    try:
        yield
    finally:
        _request_id.reset(token)


def new_request_id() -> str:
    """新的 8 位十六进制 request id：一条入站消息、一次定时任务运行各一个。"""

    return uuid.uuid4().hex[:8]


def current_request_id() -> str | None:
    """当前 :func:`log_scope` 设置的 request id；不在任何 scope 内时为 ``None``。"""

    return _request_id.get()


class _RequestIdFilter(logging.Filter):
    """记录上没有 request_id 时补当前 scope 的；显式 ``extra={"request_id": ...}`` 优先。"""

    def filter(self, record: logging.LogRecord) -> bool:
        if not getattr(record, "request_id", None):
            record.request_id = current_request_id() or "-"
        return True


# ============================================================
# 异常：类型、位置和状态码，不含异常消息
# ============================================================

_MAX_EXCEPTION_CHAIN = 8


def _attribute(value: object, name: str) -> Any:
    """读属性；属性可能是会抛异常的 property，读不到就当没有。"""

    try:
        return getattr(value, name, None)
    except BaseException:
        return None


def exception_location(exc: BaseException) -> str | None:
    """返回最深的出错帧，只公开仓库相对路径或文件名。"""
    frame = exc.__traceback__
    if frame is None:
        return None
    while frame.tb_next is not None:
        frame = frame.tb_next
    path = Path(frame.tb_frame.f_code.co_filename)
    name = (
        path.relative_to(_PROJECT_ROOT).as_posix()
        if path.is_relative_to(_PROJECT_ROOT)
        else path.name
    )
    return f"{name}:{frame.tb_lineno}"


def exception_chain(exc: BaseException) -> list[BaseException]:
    """``exc`` 和它的 ``__cause__`` / 未抑制的 ``__context__``，从外到里，最多 8 个。"""

    chain: list[BaseException] = [exc]
    while len(chain) < _MAX_EXCEPTION_CHAIN:
        current   = chain[-1]
        following = _attribute(current, "__cause__")
        if not isinstance(following, BaseException):
            if _attribute(current, "__suppress_context__"):
                break
            following = _attribute(current, "__context__")
        if not isinstance(following, BaseException) or any(following is seen for seen in chain):
            break
        chain.append(following)
    return chain


def _safe_value(value: object, key: str | None = None) -> object:
    if value is None:
        return None
    if (
        key is not None
        and (key in _NUMBER_FIELDS or key.endswith(_NUMBER_SUFFIXES))
        and type(value) in (int, float, bool)
    ):
        return value
    if (
        key == "scope"
        and type(value) is str
        and value in ("group", "private", "global", "user", "system")
    ):
        return value
    if (
        key == "route"
        and type(value) is str
        and (value in ("/event", "/ws", "/health", "/metrics") or _PLAIN_NAME_RE.fullmatch(value))
    ):
        return value
    if key in _LABEL_FIELDS and type(value) is str and _TOKEN_RE.fullmatch(value):
        return value
    return "<redacted>"


class LogEvent:
    """事件保存安全字段，正文、凭据和复杂对象只记录固定标记。"""

    __slots__ = ("_text", "fields", "name")

    def __init__(self, name: str, /, **fields: object) -> None:
        safe: dict[str, object] = {}
        for key, value in fields.items():
            if value is None or not _PLAIN_NAME_RE.fullmatch(key):
                continue
            if isinstance(value, BaseException):
                safe[key] = type(value).__name__
                if location := exception_location(value):
                    safe[f"{key}.at"] = location
            else:
                safe[key] = _safe_value(value, key)
        self.name = name
        self.fields: Mapping[str, object] = MappingProxyType(safe)
        self._text = " ".join([name, *(f"{key}={value}" for key, value in safe.items())])

    def __str__(self) -> str:
        return self._text

    def __repr__(self) -> str:
        return str(self)


# ============================================================
# 格式与出口
# ============================================================


def _single_line(message: str) -> str:
    """转义换行和控制字符，超长截断；日志注入和刷屏都在这里挡住。"""

    message = _CONTROL_RE.sub(lambda m: m[0].encode("unicode_escape").decode("ascii"), message)
    if len(message) > _MAX_MESSAGE_CHARS:
        extra   = len(message) - _MAX_MESSAGE_CHARS
        message = f"{message[:_MAX_MESSAGE_CHARS]}…(+{extra} chars)"
    return message


class _LogFormatter(logging.Formatter):
    """日志副本只保留安全的单行消息和异常类型。"""

    def format(self, record: logging.LogRecord) -> str:
        safe_record      = copy.copy(record)
        safe_record.args = None
        redact           = (
            record.args
            and not isinstance(record.msg, LogEvent)
            and record.name.partition(".")[0] not in _PROJECT_LOGGERS
        )
        safe_record.msg        = "<redacted>" if redact else _single_line(record.getMessage())
        safe_record.exc_text   = None
        safe_record.stack_info = None
        return super().format(safe_record)

    def formatException(self, ei: Any) -> str:  # noqa: N802 - logging.Formatter 的接口名
        exc = ei[1]
        if isinstance(exc, BaseException):
            return type(exc).__name__
        return getattr(ei[0], "__name__", "Exception")


_configured_loggers: set[str] = set()


def _build_handlers(settings: LoggingSettings, log_dir: Path | None) -> list[logging.Handler]:
    """按配置建好出口；日志目录建不了、文件打不开时在这里抛出，还没动根 logger。"""

    handlers: list[logging.Handler] = []
    if settings.console:
        console = logging.StreamHandler(sys.stdout)
        console.setFormatter(_LogFormatter(_CONSOLE_FORMAT, _DATE_FORMAT))
        handlers.append(console)
    if settings.file and log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = TimedRotatingFileHandler(
            log_dir / _LOG_FILE_NAME,
            when        = "midnight",
            backupCount = settings.keep_days,
            encoding    = "utf-8",
        )
        file_handler.setFormatter(_LogFormatter(_FILE_FORMAT, _DATE_FORMAT))
        handlers.append(file_handler)
    request_filter = _RequestIdFilter()
    for handler in handlers:
        handler.addFilter(request_filter)
    if not handlers:
        # 两个出口都关时明确丢弃，不让标准库的兜底 handler 把 WARNING 以上写到 stderr。
        handlers.append(logging.NullHandler())
    return handlers


def _install(handlers: list[logging.Handler], settings: LoggingSettings) -> None:
    """先挂上新出口再摘下、关闭旧的，根 logger 任何时刻都有出口；然后按配置设级别。"""

    # 标准库处理器写入失败时静默丢弃该条，避免向 stderr 打印原始参数和异常正文。
    logging.raiseExceptions = False
    root                    = logging.getLogger()
    previous                = list(root.handlers)
    for handler in handlers:
        root.addHandler(handler)
    for handler in previous:
        root.removeHandler(handler)
        for close_step in (handler.flush, handler.close):
            try:
                close_step()
            except Exception:
                pass

    level = logging.getLevelNamesMapping()[settings.level]
    root.setLevel(max(level, _OTHER_LOGGER_LEVEL))
    for name in _configured_loggers:
        logging.getLogger(name).setLevel(logging.NOTSET)
    named_levels = {**dict.fromkeys(_PROJECT_LOGGERS, settings.level), **settings.levels}
    for name, named_level in named_levels.items():
        logging.getLogger(name).setLevel(named_level)
    _configured_loggers.clear()
    _configured_loggers.update(named_levels)


def setup_logging(settings: LoggingSettings, log_dir: Path) -> None:
    """将控制台与轮转文件出口切换为配置值；新出口创建成功后替换旧出口。"""

    _install(_build_handlers(settings, log_dir), settings)
    # 全仓库唯一不用 LogEvent 的日志：运维靠这句中文确认重启。
    logging.getLogger(__name__).info(
        "日志系统初始化完成 level=%s dir=%s keep_days=%d",
        settings.level,
        log_dir if settings.file else "-",
        settings.keep_days,
    )


# ============================================================
# 进程级的异常出口
# ============================================================


def bootstrap_logging() -> None:
    """读配置前安装控制台日志和进程异常出口。"""

    defaults = LoggingSettings(file=False)
    _install(_build_handlers(defaults, None), defaults)
    sys.excepthook       = _log_uncaught_exception
    threading.excepthook = _log_uncaught_thread_exception
    sys.unraisablehook   = _log_unraisable_exception


def _log_uncaught_exception(
    exc_type: type[BaseException], exc: BaseException, traceback: TracebackType | None
) -> None:
    logger.critical(LogEvent("process.uncaught", error=exc))


def _log_uncaught_thread_exception(args: threading.ExceptHookArgs) -> None:
    if issubclass(args.exc_type, SystemExit):
        # 和标准库一样：线程里的 SystemExit 不算错误。
        return
    logger.error(LogEvent("thread.uncaught", error=args.exc_value))


def _log_unraisable_exception(unraisable: sys.UnraisableHookArgs) -> None:
    logger.error(LogEvent("process.unraisable", error=unraisable.exc_value))


def asyncio_exception_handler(loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
    """事件循环只记录异常类型，任务描述和异常正文可能含用户数据。"""
    error = context.get("exception")
    logging.getLogger("asyncio").error(
        LogEvent("asyncio.unhandled", error=error if isinstance(error, BaseException) else None)
    )


logger = logging.getLogger(__name__)


### 一组调用的累计统计
@dataclass
class ExecutionStats:
    """执行统计数据"""

    total_calls: int   = 0
    total_time : float = 0.0
    min_time   : float = float("inf")
    max_time   : float = 0.0
    slow_calls : int   = 0  # 超过阈值的调用次数
    errors     : int   = 0
    cancelled  : int   = 0

    def record(
        self,
        duration: float,
        slow_threshold: float = 5.0,
        is_error: bool        = False,
        is_cancelled: bool    = False,
    ) -> None:

        self.total_calls += 1
        self.total_time += duration
        self.min_time = min(self.min_time, duration)
        self.max_time = max(self.max_time, duration)
        if duration > slow_threshold:
            self.slow_calls += 1
        # 取消与普通错误分开计数
        if is_cancelled:
            self.cancelled += 1
        elif is_error:
            self.errors += 1

    @property
    def avg_time(self) -> float:
        return self.total_time / self.total_calls if self.total_calls else 0.0

    @property
    def success_rate(self) -> float:
        if self.total_calls == 0:
            return 1.0
        return (self.total_calls - self.errors - self.cancelled) / self.total_calls

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_calls" : self.total_calls,
            "total_time"  : round(self.total_time, 3),
            "avg_time"    : round(self.avg_time, 3),
            "min_time"    : round(self.min_time, 3) if self.min_time != float("inf") else 0,
            "max_time"    : round(self.max_time, 3),
            "slow_calls"  : self.slow_calls,
            "errors"      : self.errors,
            "cancelled"   : self.cancelled,
            "success_rate": round(self.success_rate, 4),
        }


### 性能指标收集器
class MetricsCollector:
    """
    公开方法保留 async 签名，因为 ``PluginContext.metrics`` 是插件接口，调用方都会 await。
    统计只做短小的内存操作，用线程锁保护，健康检查也能同步读取快照；持锁期间不得 await 或做 I/O。
    """

    def __init__(self, slow_threshold: float = 5.0):

        self._slow_threshold                          = slow_threshold  # 慢调用阈值（秒）
        self._plugin_stats: dict[str, ExecutionStats] = defaultdict(ExecutionStats)
        self._commands: set[tuple[str, str]]          = set()
        self._global_stats                            = ExecutionStats()
        self._start_time                              = time.time()
        self._lock                                    = threading.Lock()

    @property
    def uptime(self) -> float:
        return time.time() - self._start_time

    async def record_plugin_execution(
        self,
        plugin_name: str,
        command_name: str,
        duration: float,
        is_error: bool     = False,
        is_cancelled: bool = False,
    ) -> None:
        """按插件和全局统计执行情况，记录出现过的命令。"""

        with self._lock:
            self._commands.add((plugin_name, command_name))
            for stats in (self._plugin_stats[plugin_name], self._global_stats):
                stats.record(duration, self._slow_threshold, is_error, is_cancelled)
        if duration > self._slow_threshold:
            logger.warning(
                LogEvent(
                    "plugin.slow",
                    plugin       = plugin_name,
                    command_name = command_name,
                    duration_s   = round(duration, 2),
                )
            )

    def summary_snapshot(self) -> dict[str, Any]:
        """同步获取汇总快照，附带平均耗时最长的 5 个插件。"""

        with self._lock:
            slowest = sorted(
                self._plugin_stats.items(), key=lambda item: item[1].avg_time, reverse=True
            )[:5]
            return {
                "uptime_seconds"  : round(self.uptime, 1),
                "global"          : self._global_stats.to_dict(),
                "plugins_count"   : len(self._plugin_stats),
                "commands_count"  : len(self._commands),
                "top_slow_plugins": [
                    {"plugin": name, "avg_time": round(stats.avg_time, 3)}
                    for name, stats in slowest
                    if stats.total_calls > 0
                ],
            }

    async def get_summary(self) -> dict[str, Any]:
        return self.summary_snapshot()


__all__ = [
    "LogEvent",
    "LoggingSettings",
    "asyncio_exception_handler",
    "bootstrap_logging",
    "current_request_id",
    "exception_chain",
    "log_scope",
    "new_request_id",
    "setup_logging",
    "exception_location",
    "ExecutionStats",
    "MetricsCollector",
]
