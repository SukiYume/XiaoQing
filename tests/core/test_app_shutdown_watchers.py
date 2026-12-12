"""应用停机与资源回收。"""

from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.app import XiaoQingApp
from tests.helpers.app_test_support import load_test_plugin
from tests.helpers.asyncio_tools import cancellation_resistant_callback
from tests.helpers.plugin_manager_test_support import PROBE

# 带关闭钩子的插件：钩子执行时在记录里留下插件名（模块名是 ``plugins.<插件名>.main``）。
SHUTDOWN_SOURCE = """
from tests.helpers.plugin_manager_test_support import PROBE

async def shutdown(context):
    PROBE.log("shutdowns").append(__name__.split(".")[1])
"""

SCHEDULED_SOURCE = """
async def scheduled(context):
    return None
"""


async def _register_plugin_with_shutdown_log(
    app: XiaoQingApp, name: str, *, scheduled=False, schedule=()
) -> list[str]:
    """经真实的插件目录加载一个带关闭钩子的插件；返回的列表记录关闭钩子被执行的次数。"""

    await load_test_plugin(
        app,
        name,
        SHUTDOWN_SOURCE + (SCHEDULED_SOURCE if scheduled else ""),
        schedule=list(schedule),
    )
    return PROBE.log("shutdowns")


async def test_app_retains_http_until_sync_broker_drain_retry_succeeds(app):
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
        assert app.shutdown_errors
        session.close.assert_not_awaited()
    finally:
        release.set()
        assert await asyncio.wrap_future(future)
        await app.stop()
    assert app.http_session is None
    session.close.assert_awaited_once()


async def test_plugin_batch_shutdown_uses_one_absolute_budget(app):

    class SlowPluginManager:
        execution_drain_timeout_seconds = 0.04

        def __init__(self) -> None:
            self.runtime                                      = ["first", "second"]
            self.unload_calls: list[tuple[str, float | None]] = []
            self.broker_close_calls                           = 0

        def list_runtime_plugins(self) -> list[str]:
            return list(self.runtime)

        async def unload_plugin(
            self, name: str, *, drain_timeout_seconds: float | None = None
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

    completed = await asyncio.wait_for(app._unload_plugins_for_shutdown(errors), timeout=0.2)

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


@pytest.mark.unit
async def test_app_retains_plugins_and_http_until_scheduler_jobs_stop(app):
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
