"""应用停机与资源回收。"""

from __future__ import annotations

import asyncio
import threading
from unittest.mock import AsyncMock, MagicMock

import pytest

from tests.helpers.app_test_support import load_test_plugin
from tests.helpers.asyncio_tools import cancellation_resistant_callback
from tests.helpers.plugin_manager_test_support import PROBE

# 带关闭钩子的插件：钩子执行时在记录里留下插件名（模块名是 ``plugins.<插件名>.main``）。
SHUTDOWN_SOURCE = """
from tests.helpers.plugin_manager_test_support import PROBE

async def shutdown(context):
    PROBE.log("shutdowns").append(__name__.split(".")[1])
"""

STUCK_SHUTDOWN_SOURCE = SHUTDOWN_SOURCE + '    await PROBE.slots["release"].wait()\n'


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


async def test_plugins_share_one_shutdown_budget(app):
    """第一个插件耗尽全局期限后，其余插件留到下一次关闭。"""

    app.plugin_manager.configure_execution({"drain_timeout_seconds": 0.1})
    release = PROBE.slots["release"] = asyncio.Event()
    for name in ("first", "second"):
        await load_test_plugin(app, name, STUCK_SHUTDOWN_SOURCE)

    await app.stop()

    assert PROBE.log("shutdowns") == ["first"]
    assert app.shutdown_errors
    assert app.plugin_manager.list_runtime_plugins() == ["first", "second"]

    release.set()
    app.plugin_manager.configure_execution({"drain_timeout_seconds": 5})
    await app.stop()
    assert PROBE.log("shutdowns") == ["first", "first", "second"]
    assert not app.shutdown_errors


@pytest.mark.unit
async def test_app_retains_plugins_and_http_until_scheduler_jobs_stop(app):
    app.scheduler._shutdown_timeout_seconds = 0.01
    scheduler                               = app.scheduler.scheduler
    assert scheduler is not None
    started           = asyncio.Event()
    cancellation_seen = asyncio.Event()
    release           = asyncio.Event()
    shutdowns         = PROBE.log("shutdowns")
    await load_test_plugin(app, "scheduled_plugin", SHUTDOWN_SOURCE)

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
