"""应用停机与资源回收。"""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from core.app import XiaoQingApp
from tests.helpers.app_test_support import load_test_plugin
from tests.helpers.asyncio_tools import (
    cancellation_resistant_callback,
    resist_cancellation_until_released,
)
from tests.helpers.plugin_manager_test_support import (
    _isolate_process_global_plugin_import_state as _isolate_process_global_plugin_import_state,
)
from tests.helpers.plugin_probe import PROBE

# 带关闭钩子的插件：钩子执行时在记录里留下插件名（模块名是 ``plugins.<插件名>.main``）。
SHUTDOWN_SOURCE = """
from tests.helpers.plugin_probe import PROBE

async def shutdown(context):
    PROBE.log("shutdowns").append(__name__.split(".")[1])
"""

SCHEDULED_SOURCE = """
async def scheduled(context):
    return None
"""


async def _register_plugin_with_shutdown_log(
    app: XiaoQingApp,
    name: str,
    *,
    scheduled = False,
    schedule  = (),
) -> list[str]:
    """经真实的插件目录加载一个带关闭钩子的插件；返回的列表记录关闭钩子被执行的次数。"""

    await load_test_plugin(
        app,
        name,
        SHUTDOWN_SOURCE + (SCHEDULED_SOURCE if scheduled else ""),
        schedule=list(schedule),
    )
    return PROBE.log("shutdowns")


@pytest.mark.asyncio
async def test_app_retains_http_until_sync_broker_drain_retry_succeeds(
    temp_app_root: Path,
):
    app = XiaoQingApp(temp_app_root)
    app.plugin_manager.configure_execution({"drain_timeout_seconds": 1})
    started, release = threading.Event(), threading.Event()
    session = MagicMock(close=AsyncMock())
    app.http_session = session

    def worker():
        started.set()
        return release.wait(timeout=5)

    future = app.plugin_manager._sync_broker.submit(worker, None)
    try:
        assert await asyncio.to_thread(started.wait, 2)
        await app.stop()
        assert app.http_session is session
        assert any("plugin sync broker" in error for error in app._last_shutdown_errors)
        session.close.assert_not_awaited()
    finally:
        release.set()
        assert await asyncio.wrap_future(future)
        await app.stop()
    assert app.http_session is None
    session.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_plugin_batch_shutdown_uses_one_absolute_budget(temp_app_root: Path):
    app = XiaoQingApp(temp_app_root)

    class SlowPluginManager:
        execution_drain_timeout_seconds = 0.04

        def __init__(self) -> None:
            self.runtime                                      = ["first", "second"]
            self.unload_calls: list[tuple[str, float | None]] = []
            self.broker_close_calls                           = 0

        def list_runtime_plugins(self) -> list[str]:
            return list(self.runtime)

        async def unload_plugin(
            self,
            name: str,
            *,
            drain_timeout_seconds: float | None = None,
        ) -> None:
            self.unload_calls.append((name, drain_timeout_seconds))
            await asyncio.sleep(10)

        async def close(self, *, timeout_seconds: float):
            self.broker_close_calls += 1
            return SimpleNamespace(drained=True)

    manager            = SlowPluginManager()
    app.plugin_manager = manager  # type: ignore[assignment]
    errors: list[str]  = []
    started            = time.monotonic()

    completed = await asyncio.wait_for(
        app._unload_plugins_for_shutdown(errors),
        timeout=0.2,
    )

    elapsed = time.monotonic() - started
    assert completed is False
    assert elapsed < 0.15
    assert len(manager.unload_calls) == 1
    assert manager.unload_calls[0][0] == "first"
    assert 0 < (manager.unload_calls[0][1] or 0) <= 0.040001
    assert manager.broker_close_calls == 0
    assert any("plugin first" in error for error in errors)
    assert any("budget exhausted" in error for error in errors)

    app.scheduler.shutdown()


@pytest.mark.asyncio
@pytest.mark.unit
async def test_app_stop_continues_after_cleanup_failures(temp_app_root: Path):
    """Independent cleanup continues while dependent resources wait for retries."""
    app             = XiaoQingApp(temp_app_root)
    calls           = []
    fail_once       = {"inbound", "ws", "http", "scheduler", "plugin:broken"}
    runtime_plugins = ["broken", "healthy"]
    stop_scheduler  = app.scheduler.shutdown_async

    def visit(stage):
        calls.append(stage)
        if stage in fail_once:
            fail_once.remove(stage)
            raise RuntimeError(stage)

    async def unload_plugin(name, **kwargs):
        visit(f"plugin:{name}")
        runtime_plugins.remove(name)

    async def shutdown_scheduler(**kwargs):
        visit("scheduler")
        await stop_scheduler(**kwargs)

    failed_inbound = SimpleNamespace(stop=AsyncMock(side_effect=lambda: visit("inbound")))
    failed_ws = SimpleNamespace(stop=AsyncMock(side_effect=lambda **kwargs: visit("ws")))
    failed_http = SimpleNamespace(close=AsyncMock(side_effect=lambda: visit("http")))
    app.inbound_manager          = failed_inbound
    app.ws_client                = failed_ws
    app.http_session             = failed_http
    app.scheduler.shutdown_async = shutdown_scheduler
    app.plugin_manager.list_runtime_plugins = Mock(side_effect=lambda: list(runtime_plugins))
    app.plugin_manager.unload_plugin = AsyncMock(side_effect=unload_plugin)
    await asyncio.sleep(0)

    await asyncio.wait_for(app.stop(), timeout=1)

    assert calls == ["inbound", "ws"]
    calls.clear()
    assert app.inbound_manager is failed_inbound
    assert app.ws_client is failed_ws
    assert app.http_session is failed_http
    assert any("inbound server" in error for error in app._last_shutdown_errors)
    assert any("cleanup deferred" in error for error in app._last_shutdown_errors)
    assert app._lifecycle_state.value == "failed"

    await asyncio.wait_for(app.stop(), timeout=1)

    assert calls == ["inbound", "ws", "scheduler"]
    calls.clear()
    assert app.inbound_manager is None
    assert app.ws_client is None
    assert app.http_session is failed_http
    assert app.scheduler.scheduler is not None
    assert any("scheduler" in error for error in app._last_shutdown_errors)
    assert any("cleanup deferred" in error for error in app._last_shutdown_errors)
    assert app._lifecycle_state.value == "failed"

    await asyncio.wait_for(app.stop(), timeout=1)

    assert calls == ["scheduler", "plugin:broken", "plugin:healthy"]
    calls.clear()
    assert app.http_session is failed_http
    assert app.scheduler.scheduler is None
    assert any("plugin broken" in error for error in app._last_shutdown_errors)
    assert any("HTTP cleanup deferred" in error for error in app._last_shutdown_errors)
    assert app._lifecycle_state.value == "failed"

    await asyncio.wait_for(app.stop(), timeout=1)

    assert calls == ["scheduler", "plugin:broken", "http"]
    calls.clear()
    assert app.http_session is failed_http
    assert any("HTTP session" in error for error in app._last_shutdown_errors)
    assert app._lifecycle_state.value == "failed"

    await asyncio.wait_for(app.stop(), timeout=1)

    assert calls == ["scheduler", "http"]
    assert app.inbound_manager is None
    assert app.ws_client is None
    assert app.http_session is None
    assert app.scheduler.scheduler is None
    assert app._lifecycle_state.value == "stopped"
    assert app._last_shutdown_errors == ()


@pytest.mark.asyncio
@pytest.mark.unit
async def test_app_retains_plugins_and_http_until_scheduler_jobs_stop(
    temp_app_root: Path,
):
    app                                     = XiaoQingApp(temp_app_root)
    app.scheduler._shutdown_timeout_seconds = 0.01
    scheduler                               = app.scheduler.scheduler
    assert scheduler is not None
    started           = asyncio.Event()
    cancellation_seen = asyncio.Event()
    release           = asyncio.Event()
    shutdowns         = await _register_plugin_with_shutdown_log(app, "scheduled_plugin")

    resistant_job = cancellation_resistant_callback(started, cancellation_seen, release)

    app.scheduler.add_date_job("resistant", resistant_job, 0)
    await asyncio.wait_for(started.wait(), timeout=1)
    (job_task,) = app.scheduler._jobs
    session = MagicMock(close=AsyncMock())
    app.http_session = session

    try:
        await app.stop()

        assert app._lifecycle_state.value == "failed"
        assert cancellation_seen.is_set()
        assert job_task.done() is False
        assert app.scheduler.scheduler is scheduler
        assert app.plugin_manager.list_runtime_plugins() == ["scheduled_plugin"]
        assert shutdowns == []
        session.close.assert_not_awaited()
        assert app.http_session is session

        release.set()
        await job_task
        await app.stop()

        assert app._lifecycle_state.value == "stopped"
        assert app.scheduler.scheduler is None
        assert app.plugin_manager.list_runtime_plugins() == []
        assert shutdowns == ["scheduled_plugin"]
        session.close.assert_awaited_once()
        assert app.http_session is None
    finally:
        release.set()
        if not job_task.done():
            job_task.cancel()
        await asyncio.gather(job_task, return_exceptions=True)
        if app._lifecycle_state.value != "stopped":
            app.scheduler._shutdown_timeout_seconds = 0.5
            await app.stop()


@pytest.mark.asyncio
@pytest.mark.unit
async def test_app_ws_stop_starts_close_before_waiting_for_cancel_resistant_attempt(
    temp_app_root: Path,
    monkeypatch,
):
    from core.onebot import OneBotWsClient

    app                                       = XiaoQingApp(temp_app_root)
    app._background_task_stop_timeout_seconds = 0.1
    client                                    = OneBotWsClient("ws://old/ws", "")
    client._shutdown_timeout_seconds          = 0.1
    attempt_entered                           = asyncio.Event()
    attempt_cancelled                         = asyncio.Event()
    release_attempt                           = asyncio.Event()

    class ReleasingSocket:
        closed     = False
        close_code = None

        async def close(self) -> None:
            await attempt_cancelled.wait()
            release_attempt.set()

    socket = ReleasingSocket()

    async def resistant_attempt(_handler):
        client._ws = socket
        await resist_cancellation_until_released(
            attempt_entered,
            attempt_cancelled,
            release_attempt,
        )
        return

    monkeypatch.setattr(client, "_connect_once", resistant_attempt)
    listener = asyncio.create_task(client.connect_and_listen(AsyncMock()))
    await attempt_entered.wait()
    app.ws_client       = client
    app._ws_client_task = listener

    await asyncio.wait_for(app._stop_ws_client(), timeout=0.5)

    assert attempt_cancelled.is_set()
    assert release_attempt.is_set()
    assert app.ws_client is None
    assert listener.done()
    await app._cancel_task("_ws_client_task")
    app.scheduler.shutdown()
