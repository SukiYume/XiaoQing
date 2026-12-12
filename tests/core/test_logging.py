"""日志系统：初始化与级别、进程级异常出口、request id 关联、输出格式、出口写不出去、事件脱敏、
配置校验，以及请求、定时任务和事件循环里的记录。"""

from __future__ import annotations

import asyncio
import gc
import io
import logging
import re
import sys
import threading
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from core.app import XiaoQingApp
from core.shared.log import (
    ExecutionStats,
    LogEvent,
    LoggingSettings,
    MetricsCollector,
    bootstrap_logging,
    current_request_id,
    log_scope,
    setup_logging,
)
from tests.helpers import private_scope
from tests.helpers.app_test_support import (
    LoggedLines,
    console_lines,
    event_fields,
    load_test_plugin,
    update_settings_file,
)
from tests.helpers.assertions import logged_events
from tests.helpers.asyncio_tools import wait_until
from tests.helpers.plugin_manager_test_support import PROBE

try:
    import numpy
except ImportError:  # numpy 是可选依赖
    numpy = None

log = logging.getLogger("plugins.demo")

_MASKED = re.compile(r"<\d+(?:ch|B) #[0-9a-f]{8}>")
_needs_numpy = pytest.mark.skipif(numpy is None, reason="numpy 未安装")


def _setup(tmp_path: Path, **settings: Any) -> LoggedLines:
    settings.setdefault("console", False)
    log_dir = tmp_path / "logs"
    setup_logging(LoggingSettings(**settings), log_dir)
    return LoggedLines(log_dir)


def _file_handlers() -> list[TimedRotatingFileHandler]:
    return [
        handler
        for handler in logging.getLogger().handlers
        if isinstance(handler, TimedRotatingFileHandler)
    ]


# setup_logging


@pytest.mark.usefixtures("restore_logging")
class TestSetup:
    def test_file_rotates_daily_and_keeps_the_configured_number_of_copies(self, tmp_path):
        _setup(tmp_path, keep_days=7)

        (handler,) = _file_handlers()

        assert handler.when == "MIDNIGHT"
        assert handler.backupCount == 7

    def test_console_and_file_switch_independently(self, tmp_path, capsys):
        console_only = _setup(tmp_path, console=True, file=False)
        log.info("console-only")
        assert "console-only" in capsys.readouterr().out
        assert not console_only.path.parent.exists()

        file_only = _setup(tmp_path, console=False, file=True)
        log.info("file-only")
        assert capsys.readouterr().out == ""
        assert "file-only" in "\n".join(file_only.lines())

        _setup(tmp_path / "off", console=False, file=False)
        log.error("nowhere")
        captured = capsys.readouterr()
        assert (captured.out, captured.err) == ("", "")

    def test_level_covers_the_project_loggers_and_other_loggers_stay_at_warning(self, tmp_path):
        logged = _setup(tmp_path, level="DEBUG")
        project = ("core.app", "plugins.demo", "scripts.chat_eval", "main", "__main__")

        for name in project:
            logging.getLogger(name).debug(f"debug-from-{name}")
        # 第三方库在 DEBUG、INFO 写请求头、原始帧和带查询串的 URL，这些记录不经过字段脱敏。
        logging.getLogger("websockets.client").debug("> Authorization: Bearer WS-CANARY")
        logging.getLogger("urllib3.connectionpool").info("GET /x?token=URL-CANARY")
        logging.getLogger("websockets.client").warning("ws-warning")

        text = "\n".join(logged.lines())
        assert all(f"debug-from-{name}" in text for name in project)
        assert "WS-CANARY" not in text and "URL-CANARY" not in text
        assert "ws-warning" in text

    def test_levels_lower_or_raise_single_loggers_and_a_stricter_level_applies_to_all(
        self, tmp_path
    ):
        logged = _setup(
            tmp_path,
            level  = "WARNING",
            levels = {"plugins.demo": "DEBUG", "websockets": "DEBUG", "core": "ERROR"},
        )

        logging.getLogger("plugins.demo").debug("demo-debug")
        logging.getLogger("websockets.client").debug("ws-debug")
        logging.getLogger("core.app").warning("core-warning")
        logging.getLogger("other.noisy").info("other-info")
        logging.getLogger("other.noisy").warning("other-warning")

        text = "\n".join(logged.lines())
        assert "demo-debug" in text and "ws-debug" in text and "other-warning" in text
        assert "core-warning" not in text and "other-info" not in text

        strict = _setup(tmp_path / "strict", level="ERROR")
        logging.getLogger("other.noisy").warning("strict-other-warning")
        logging.getLogger("plugins.demo").warning("strict-demo-warning")
        logging.getLogger("other.noisy").error("strict-other-error")

        text = "\n".join(strict.lines())
        assert "strict-other-error" in text
        assert "strict-other-warning" not in text and "strict-demo-warning" not in text

    def test_bootstrap_writes_to_the_console_until_the_configured_setup_replaces_it(
        self, tmp_path, capsys
    ):
        bootstrap_logging()
        log.info("before-config")
        logging.getLogger("websockets.client").info("bootstrap-ws-info")

        assert [line["message"] for line in console_lines(capsys.readouterr().out)] == [
            "before-config"
        ]

        logged = _setup(tmp_path)
        log.info("after-config")

        assert capsys.readouterr().out == ""
        assert logged.line_with("after-config")["level"] == "INFO"

    def test_a_log_directory_that_cannot_be_created_leaves_the_previous_outputs_in_place(
        self, tmp_path, capsys
    ):
        bootstrap_logging()
        (tmp_path / "logs").write_text("", encoding="utf-8")  # 同名文件占着，目录建不了

        with pytest.raises(OSError):
            setup_logging(LoggingSettings(console=False), tmp_path / "logs")
        log.error("still-on-console")

        assert [line["message"] for line in console_lines(capsys.readouterr().out)] == [
            "still-on-console"
        ]

    def test_bootstrap_logs_uncaught_exceptions_as_events_without_their_messages(self, capsys):
        canary = "Authorization: Bearer UNCAUGHT-CANARY"
        bootstrap_logging()

        try:
            raise ValueError(canary)
        except ValueError as exc:
            sys.excepthook(type(exc), exc, exc.__traceback__)

        def fail_in_thread() -> None:
            raise KeyError(canary)

        worker = threading.Thread(target=fail_in_thread, name="worker-1")
        worker.start()
        worker.join()

        class Leaky:
            def __del__(self) -> None:
                raise OSError(canary)

        Leaky()
        gc.collect()

        output = capsys.readouterr()
        events = dict(event_fields(line["message"]) for line in console_lines(output.out))
        assert events["process.uncaught"]["error"] == "ValueError"
        assert events["thread.uncaught"]["error"] == "KeyError"
        assert events["process.unraisable"]["error"] == "OSError"
        assert "UNCAUGHT-CANARY" not in output.out + output.err
        # 异常发生位置指向当前测试文件。
        assert "tests/core/test_logging.py:" in output.out


# request id：scope 与 filter


@pytest.mark.usefixtures("restore_logging")
class TestRequestId:
    def test_nested_scopes_restore_the_outer_id_on_exit_even_after_an_error(self, tmp_path):
        logged = _setup(tmp_path)

        with log_scope("outer"):
            with pytest.raises(RuntimeError):
                with log_scope("inner"):
                    log.info("in-inner")
                    raise RuntimeError("boom")
            log.info("back-in-outer")

        assert logged.request_id_of("in-inner") == "inner"
        assert logged.request_id_of("back-in-outer") == "outer"
        assert current_request_id() is None

    async def test_tasks_and_threads_started_in_a_scope_keep_its_id(self, tmp_path):
        logged = _setup(tmp_path)

        async def work() -> None:
            log.info("from-task")

        with log_scope("req-9"):
            await asyncio.create_task(work())
            await asyncio.to_thread(log.info, "from-thread")

        assert logged.request_id_of("from-task") == "req-9"
        assert logged.request_id_of("from-thread") == "req-9"


# 输出格式


@pytest.mark.usefixtures("restore_logging")
class TestFormat:
    def test_line_breaks_and_control_characters_cannot_forge_log_lines(self, tmp_path):
        logged = _setup(tmp_path)

        log.info("a\nb\r\x00c\x7f\x1bd\tz")

        message = logged.line_with("b").group("message")
        assert message == "a\\nb\\r\\x00c\\x7f\\x1bd\tz"
        assert len(logged.lines()) == 2  # 初始化那一行 + 这一行

    def test_overlong_messages_are_truncated_with_the_dropped_count(self, tmp_path):
        logged = _setup(tmp_path)

        log.info("x" * 5000)

        assert logged.line_with("xxxx").group("message") == "x" * 4000 + "…(+1000 chars)"

    def test_cached_traceback_keeps_exception_body_private(self, tmp_path):
        _setup(tmp_path)
        canary = "Authorization: Bearer TRACEBACK-CANARY"
        # 别的 handler 先用标准格式缓存在记录上的原始回溯，也不会被带进日志。
        (handler,) = _file_handlers()
        try:
            raise ValueError(canary)
        except ValueError as exc:
            record = logging.LogRecord(
                "t", logging.ERROR, __file__, 1, "cached", None, (ValueError, exc, None)
            )
        record.request_id = "-"
        logging.Formatter().format(record)
        assert "TRACEBACK-CANARY" in (record.exc_text or "")
        assert "TRACEBACK-CANARY" not in handler.format(record)

    def test_library_arguments_stay_private(self, tmp_path):
        logged = _setup(tmp_path, levels={"websockets": "DEBUG"})
        logging.getLogger("websockets.client").debug(
            "> %s: %s", "Authorization", "Bearer test-secret"
        )
        message = logged.line_with("<redacted>")["message"]
        assert "test-secret" not in message
        assert "<redacted>" in message


@pytest.mark.usefixtures("restore_logging")
def test_failed_console_write_keeps_private_record_out_of_stderr(tmp_path, monkeypatch, capsys):
    stream = io.StringIO()
    monkeypatch.setattr(sys, "stdout", stream)
    _setup(tmp_path, console=True, file=False)
    stream.close()
    log.error("private %s", "HANDLER-RECORD-CANARY")
    assert capsys.readouterr().err == ""


# LogEvent()


def test_event_keeps_plugin_and_error_type_and_masks_private_values():
    event = LogEvent(
        "probe",
        plugin          = "demo",
        timeout_seconds = 0.275,
        is_private      = True,
        user_id         = 12345678,
        route           = "reasoning",
        model           = "provider/model-3.2",
        scope           = private_scope(12345678),
        payload         = {"nested": "secret-canary"},
        token           = 12345678,
        error           = ValueError("secret-canary"),
    )
    assert event.fields["plugin"] == "demo"
    assert event.fields["error"] == "ValueError"
    assert event.fields["timeout_seconds"] == 0.275 and event.fields["is_private"] is True
    assert event.fields["route"] == "reasoning"
    assert event.fields["model"] == "provider/model-3.2"
    assert "secret-canary" not in str(event)
    assert "12345678" not in str(event)


class TestLoggingSettings:
    @pytest.mark.parametrize(
        "raw",
        [
            {"level": "TRACE"},
            {"level": "info"},
            {"colour": True},
            {"console": "yes"},
            {"file": 1},
            {"keep_days": 0},
            {"keep_days": 366},
            {"keep_days": "many"},
            {"levels": {"plugins.demo": "LOUD"}},
            {"levels": {"plugins.demo": 10}},
            {"levels": ["plugins.demo"]},
        ],
    )
    def test_invalid_blocks_are_rejected(self, raw: dict[str, Any]):
        with pytest.raises(ValidationError):
            LoggingSettings.model_validate(raw)

    @pytest.mark.usefixtures("restore_logging")
    def test_application_applies_configured_log_levels_and_retention(
        self, temp_app_root, monkeypatch, capsys
    ):
        update_settings_file(
            temp_app_root / "config" / "config.json",
            {
                "logging": {
                    "level"    : "DEBUG",
                    "levels"   : {"plugins.demo": "INFO"},
                    "console"  : False,
                    "keep_days": 2,
                }
            },
        )
        monkeypatch.setattr("core.app.setup_logging", setup_logging)
        XiaoQingApp(temp_app_root)
        logging.getLogger("core.app").debug("configured-core")
        log.debug("filtered-demo")
        log.info("configured-demo")
        lines = "\n".join(LoggedLines(temp_app_root / "logs").lines())
        assert "configured-core" in lines and "configured-demo" in lines
        assert "filtered-demo" not in lines
        assert "configured-demo" not in capsys.readouterr().out
        (handler,) = _file_handlers()
        assert handler.backupCount == 2


# 入站消息、定时任务、生命周期钩子里的 request id


_SCHEDULED_SOURCE = """
import logging

from core.shared.log import LogEvent
from tests.helpers.plugin_manager_test_support import PROBE

log = logging.getLogger(__name__)


async def scheduled(context):
    PROBE.log("request_ids").append(context.request_id)
    log.info(LogEvent("scheduled.ran"))
    return None
"""

_HOOKS_SOURCE = """
import asyncio
import logging

from core.shared.log import LogEvent
from tests.helpers.plugin_manager_test_support import PROBE

log = logging.getLogger(__name__)


async def _background(label):
    await asyncio.sleep(0)
    log.info(LogEvent("background.tick", stage=label))


async def init(context):
    PROBE.log("tasks").append(asyncio.create_task(_background("started_by_init")))


async def shutdown(context):
    PROBE.log("tasks").append(asyncio.create_task(_background("started_by_shutdown")))
"""


async def test_a_scheduled_run_gets_its_own_id_shared_by_the_context_and_the_log(
    app, logged_lines: LoggedLines
):
    try:
        await load_test_plugin(
            app,
            "probe",
            _SCHEDULED_SOURCE,
            schedule=[{"id": "poll", "handler": "scheduled", "cron": {"minute": "*"}}],
        )
        app._reschedule()
        assert app.scheduler.scheduler is not None
        (job,) = app.scheduler.scheduler.get_jobs()

        await job.func()
        await job.func()
    finally:
        app.scheduler.shutdown()

    first, second = PROBE.log("request_ids")
    assert first != second
    assert re.fullmatch(r"[0-9a-f]{8}", first)
    assert logged_lines.request_ids_of("scheduled.ran") == [first, second]
    assert current_request_id() is None


async def test_background_work_started_from_a_command_does_not_inherit_its_id(
    app, logged_lines: LoggedLines
):

    with log_scope("command-17"):
        await load_test_plugin(app, "hooks", _HOOKS_SOURCE)
        await app.plugin_manager.unload_plugin("hooks")
    await asyncio.gather(*PROBE.log("tasks"))

    assert logged_lines.request_id_of("started_by_init") == "-"
    assert logged_lines.request_id_of("started_by_shutdown") == "-"


# 事件循环上没人处理的异常

_ASYNCIO_CANARY = "Authorization: Bearer ASYNCIO-CANARY"


def _raise_asyncio_canary() -> None:
    raise ValueError(_ASYNCIO_CANARY)


async def _unretrieved_task_exception() -> None:
    async def fail() -> None:
        _raise_asyncio_canary()

    task = asyncio.create_task(fail(), name="probe-task")
    await wait_until(task.done)
    del task
    gc.collect()


async def test_loop_errors_nobody_handled_are_logged_as_events_once_the_app_runs(
    app, logged_lines: LoggedLines
):
    await app.start()
    try:
        await _unretrieved_task_exception()
    finally:
        await app.stop()

    line = logged_lines.line_with("asyncio.unhandled")
    name, fields = event_fields(line["message"])
    assert (line["level"], line["logger"], name) == ("ERROR", "asyncio", "asyncio.unhandled")
    assert fields["error"] == "ValueError"
    assert "ASYNCIO-CANARY" not in "\n".join(logged_lines.lines())


@pytest.mark.unit
def test_execution_stats_record_and_rates():
    stats = ExecutionStats()
    assert stats.avg_time == 0.0 and stats.success_rate == 1.0
    assert stats.to_dict()["min_time"] == 0

    stats.record(1.0)
    stats.record(6.0, slow_threshold=5.0)
    stats.record(2.0, is_error=True)
    stats.record(3.0, is_error=True, is_cancelled=True)

    assert stats.to_dict() == {
        "total_calls" : 4,
        "total_time"  : 12.0,
        "avg_time"    : 3.0,
        "min_time"    : 1.0,
        "max_time"    : 6.0,
        "slow_calls"  : 1,
        "errors"      : 1,
        "cancelled"   : 1,
        "success_rate": 0.5,
    }


@pytest.mark.unit
async def test_collector_summary_counts_plugins_commands_and_slowest():
    collector = MetricsCollector()
    await collector.record_plugin_execution("fast", "cmd", 0.1)
    await collector.record_plugin_execution("slow", "cmd", 3.0)
    await collector.record_plugin_execution("slow", "other", 1.0, is_error=True)

    summary = await collector.get_summary()
    assert summary == collector.summary_snapshot() | {"uptime_seconds": summary["uptime_seconds"]}
    assert summary["plugins_count"] == 2
    assert summary["commands_count"] == 3
    assert summary["global"]["total_calls"] == 3
    assert summary["global"]["errors"] == 1
    assert [item["plugin"] for item in summary["top_slow_plugins"]] == ["slow", "fast"]


@pytest.mark.unit
async def test_collector_logs_slow_calls(caplog):
    collector = MetricsCollector(slow_threshold=0.5)
    with caplog.at_level(logging.WARNING, logger="core.shared.log"):
        await collector.record_plugin_execution("plugin", "cmd", 1.0)
    (slow,) = logged_events(caplog, "plugin.slow")
    assert slow.fields["plugin"] == "plugin"
    assert slow.fields["command_name"] == "cmd"


@pytest.mark.unit
async def test_collector_concurrent_records_are_all_counted():
    collector = MetricsCollector()

    async def record_many():
        for index in range(10):
            await collector.record_plugin_execution(f"plugin_{index % 3}", f"cmd_{index % 2}", 0.1)

    await asyncio.gather(*(record_many() for _ in range(5)))
    assert collector.summary_snapshot()["global"]["total_calls"] == 50
