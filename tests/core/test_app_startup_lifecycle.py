"""应用启动、资源回滚和停止生命周期。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from aiohttp import ClientConnectorError, ClientSession

from core.app import ApplicationLifecycleFatalError, XiaoQingApp
from core.constants import DEFAULT_HTTP_KEEPALIVE_SECONDS
from tests.helpers.app_test_support import update_settings_file
from tests.helpers.assertions import logged_events
from tests.helpers.asyncio_tools import wait_until
from tests.helpers.plugin_manager_test_support import write_plugin

_INBOUND_TOKEN = "token"


def _enable_inbound_listener(root: Path, port: int) -> None:
    update_settings_file(
        root / "config" / "config.json",
        {
            "enable_inbound_server": True,
            "inbound_http_base"    : f"http://127.0.0.1:{port}",
            "inbound_ws_uri"       : "",
        },
    )
    update_settings_file(root / "config" / "secrets.json", {"inbound_token": _INBOUND_TOKEN})


async def _health(port: int) -> tuple[int, dict[str, Any]]:
    async with (
        ClientSession() as session,
        session.get(
            f"http://127.0.0.1:{port}/health",
            headers={"Authorization": f"Bearer {_INBOUND_TOKEN}"},
        ) as response,
    ):
        return response.status, await response.json()


async def _occupy_port(port: int) -> asyncio.AbstractServer:
    """在 127.0.0.1 上先占住端口（OS 边界），让入站监听绑定失败。"""

    return await asyncio.start_server(lambda *_: None, "127.0.0.1", port)


@pytest.mark.asyncio
@pytest.mark.integration
async def test_start_publishes_configured_transport_and_each_plugin_schedule_once(
    temp_app_root: Path,
):
    update_settings_file(
        temp_app_root / "config" / "config.json", {"onebot_http_base": "http://127.0.0.1:5700"}
    )
    app = XiaoQingApp(temp_app_root)
    for name in ("startup_first", "startup_second"):
        write_plugin(
            app.plugin_manager,
            name,
            "async def scheduled(context):\n    return []",
            schedule=[{"id": "work", "handler": "scheduled", "cron": {"hour": "1"}}],
        )
    await app.start()
    try:
        assert app.http_sender is not None
        assert app.ws_client is None
        assert app.http_session.timeout.total == 30
        assert app.http_session.timeout.connect == 10
        assert app.http_session.connector._keepalive_timeout == DEFAULT_HTTP_KEEPALIVE_SECONDS
        assert sorted(
            job.id for job in app.scheduler.scheduler.get_jobs() if job.id.startswith("plugin.")
        ) == ["plugin.startup_first.work", "plugin.startup_second.work"]
    finally:
        await app.stop()


@pytest.mark.asyncio
@pytest.mark.unit
async def test_startup_factory_reentrant_security_update_revokes_provisional_candidate(
    temp_app_root: Path,
):
    from core.config import ConfigSnapshot

    app        = XiaoQingApp(temp_app_root)
    old_config = {
        **app.config,
        "onebot_http_base"     : "",
        "enable_ws_client"     : False,
        "onebot_ws_uri"        : "",
        "enable_inbound_server": True,
        "inbound_http_base"    : "http://127.0.0.1:12000",
        "inbound_ws_uri"       : "",
    }
    new_config = {
        **old_config,
        "enable_inbound_server": False,
        "inbound_http_base"    : "",
    }
    old_snapshot = ConfigSnapshot(
        config   = old_config,
        secrets  = {**app.secrets, "inbound_token": "rev1-old"},
        revision = 1,
    )
    new_snapshot = ConfigSnapshot(
        config   = new_config,
        secrets  = {**app.secrets, "inbound_token": "rev2-new"},
        revision = 2,
    )
    candidate = MagicMock(
        config_key = ("http://127.0.0.1:12000", "", 8, 200, 5.0, False),
        start      = AsyncMock(),
        stop       = AsyncMock(),
    )
    factory_calls = 0

    def build_candidate(*, config, token, handler, on_event_admitted):
        nonlocal factory_calls
        factory_calls += 1
        assert handler == app._handle_inbound_event
        assert on_event_admitted == app.inbound_backlog.arrived
        if factory_calls == 1:
            assert token == "rev1-old"
            app._apply_security_snapshot(new_snapshot)
            return candidate
        assert config["enable_inbound_server"] is False
        assert token == "rev2-new"
        return None

    session = MagicMock(close=AsyncMock())
    with (
        patch.object(app.config_manager, "snapshot", return_value=old_snapshot),
        patch("core.app_lifecycle.aiohttp.ClientSession", return_value=session),
        patch("core.app_delivery.InboundManager.from_config", side_effect=build_candidate),
    ):
        await app.start()

        assert app.inbound_manager is None
        assert factory_calls == 2
        candidate.update_token.assert_called_with("")
        candidate.start.assert_not_awaited()
        assert app._active_inbound_candidates() == ()

        await app.stop()

    session.close.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.unit
@pytest.mark.parametrize(
    ("max_attempts", "timeout_seconds", "expected_attempts"),
    [(3, 60.0, 3), (100, 0.0, 1)],
    ids=["attempt-limit", "deadline"],
)
async def test_startup_ownership_retry_is_bounded_and_rolls_back(
    temp_app_root: Path,
    caplog,
    max_attempts: int,
    timeout_seconds: float,
    expected_attempts: int,
):
    app = XiaoQingApp(temp_app_root)
    app._claim_or_reuse_startup_owner = Mock(return_value=None)
    session = MagicMock(close=AsyncMock())
    caplog.set_level("ERROR", logger="core.app_lifecycle")

    with (
        patch("core.app_lifecycle.aiohttp.ClientSession", return_value=session),
        patch("core.app_lifecycle._STARTUP_OWNERSHIP_MAX_ATTEMPTS", max_attempts),
        patch("core.app_lifecycle._STARTUP_OWNERSHIP_TIMEOUT_SECONDS", timeout_seconds),
        patch("core.app_lifecycle._STARTUP_OWNERSHIP_RETRY_BASE_DELAY_SECONDS", 0.0),
    ):
        with pytest.raises(
            RuntimeError,
            match="startup authentication ownership did not stabilize",
        ):
            await app.start()

    assert app._claim_or_reuse_startup_owner.call_count == expected_attempts
    assert app._lifecycle_state.value == "new"
    assert app.http_session is None
    assert app.scheduler.scheduler is None
    (unstable,) = logged_events(caplog, "startup.ownership_unstable")
    assert unstable.fields["attempts"] == expected_attempts
    session.close.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.unit
async def test_app_start_failure_rolls_back_every_resource_and_allows_retry(
    temp_app_root: Path,
    unused_tcp_port_factory,
):
    port = unused_tcp_port_factory()
    _enable_inbound_listener(temp_app_root, port)
    app = XiaoQingApp(temp_app_root)
    first_session = MagicMock(close=AsyncMock())
    second_session = MagicMock(close=AsyncMock())
    blocker = await _occupy_port(port)

    try:
        with patch(
            "core.app_lifecycle.aiohttp.ClientSession", side_effect=[first_session, second_session]
        ):
            # 入站端口已被占用：启动失败，所有已经建好的资源回滚
            with pytest.raises(OSError):
                await app.start()

            first_session.close.assert_awaited_once()
            assert app.http_session is None
            assert app.inbound_manager is None
            assert app._session_cleanup_task is None
            assert app._config_watch_task is None
            assert app._plugin_watch_task is None
            assert app.scheduler.scheduler is None
            assert app._lifecycle_state.value == "new"
            assert app._stopping is False

            blocker.close()
            await blocker.wait_closed()
            await app.start()
            assert app._lifecycle_state.value == "running"
            assert app.http_session is second_session
            assert app.inbound_manager is not None
            assert (await _health(port))[0] == 200
            await app.stop()
    finally:
        blocker.close()

    second_session.close.assert_awaited_once()
    # 停机后入站端口已释放
    with pytest.raises(ClientConnectorError):
        await _health(port)


@pytest.mark.asyncio
@pytest.mark.unit
async def test_timezone_reload_after_clean_start_rollback_is_used_on_retry(
    temp_app_root: Path,
    unused_tcp_port_factory,
):
    from core.config import ConfigSnapshot

    port = unused_tcp_port_factory()
    _enable_inbound_listener(temp_app_root, port)
    app = XiaoQingApp(temp_app_root)
    first_session = MagicMock(close=AsyncMock())
    second_session = MagicMock(close=AsyncMock())
    blocker = await _occupy_port(port)

    try:
        with patch(
            "core.app_lifecycle.aiohttp.ClientSession", side_effect=[first_session, second_session]
        ):
            with pytest.raises(OSError):
                await app.start()

            assert app._lifecycle_state.value == "new"
            assert app.http_session is None
            assert app.scheduler.scheduler is None

            app._apply_config(
                ConfigSnapshot(
                    config   = {**app.config, "timezone": "UTC"},
                    secrets  = app.secrets,
                    revision = app.config_manager.revision + 1,
                )
            )
            config_task = app._config_apply_task
            assert config_task is not None
            await config_task
            await asyncio.sleep(0)

            assert app.scheduler.timezone == "UTC"
            assert app.scheduler.scheduler is not None
            assert str(app.scheduler.scheduler.timezone) == "UTC"

            blocker.close()
            await blocker.wait_closed()
            await app.start()
            assert app._lifecycle_state.value == "running"
            assert str(app.scheduler.scheduler.timezone) == "UTC"
            assert (await _health(port))[0] == 200
            await app.stop()
    finally:
        blocker.close()


@pytest.mark.asyncio
@pytest.mark.unit
async def test_start_rollback_cleanup_failure_retains_ownership_and_blocks_retry(
    temp_app_root: Path,
):
    app = XiaoQingApp(temp_app_root)
    session = MagicMock(close=AsyncMock())
    manager = MagicMock()
    manager.start = AsyncMock(side_effect=OSError("bind failed"))
    manager.stop = AsyncMock(side_effect=[RuntimeError("stop failed"), None])

    with (
        patch("core.app_lifecycle.aiohttp.ClientSession", return_value=session),
        patch("core.app_delivery.InboundManager.from_config", return_value=manager),
    ):
        with pytest.raises(OSError, match="bind failed"):
            await app.start()

        assert app._lifecycle_state.value == "failed"
        assert app._stopping is True
        assert app.inbound_manager is manager
        assert any("inbound server" in error for error in app._last_shutdown_errors)
        with pytest.raises(RuntimeError, match="failed"):
            await app.start()

        await app.stop()

    assert app._lifecycle_state.value == "stopped"
    assert app.inbound_manager is None
    assert manager.stop.await_count == 2
    session.close.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.unit
async def test_concurrent_and_repeated_start_calls_create_one_runtime(temp_app_root: Path):
    app     = XiaoQingApp(temp_app_root)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def load_all() -> None:
        entered.set()
        await release.wait()

    app.plugin_manager.load_all = AsyncMock(side_effect=load_all)
    session = MagicMock(close=AsyncMock())

    with (
        patch("core.app_lifecycle.aiohttp.ClientSession", return_value=session) as session_cls,
        patch("core.app_delivery.InboundManager.from_config", return_value=None),
    ):
        first = asyncio.create_task(app.start())
        await entered.wait()
        second = asyncio.create_task(app.start())
        await asyncio.sleep(0)
        release.set()
        await asyncio.gather(first, second)

        original_session = app.http_session
        await app.start()

        assert app.http_session is original_session
        session_cls.assert_called_once()
        app.plugin_manager.load_all.assert_awaited_once()
        await app.stop()

    session.close.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.unit
async def test_start_cancellation_finishes_rollback_before_propagating(temp_app_root: Path):
    app     = XiaoQingApp(temp_app_root)
    entered = asyncio.Event()
    blocker = asyncio.Event()

    async def load_all() -> None:
        entered.set()
        await blocker.wait()

    app.plugin_manager.load_all = AsyncMock(side_effect=load_all)
    first_session = MagicMock(close=AsyncMock())
    second_session = MagicMock(close=AsyncMock())

    with (
        patch(
            "core.app_lifecycle.aiohttp.ClientSession", side_effect=[first_session, second_session]
        ),
        patch("core.app_delivery.InboundManager.from_config", return_value=None),
    ):
        task = asyncio.create_task(app.start())
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        first_session.close.assert_awaited_once()
        assert app.http_session is None
        assert app._lifecycle_state.value == "new"
        assert app._stopping is False

        app.plugin_manager.load_all = AsyncMock()
        await app.start()
        assert app.http_session is second_session
        await app.stop()


@pytest.mark.asyncio
@pytest.mark.unit
async def test_start_fatal_is_task_safe_and_rolls_back(temp_app_root: Path):
    class StartupFatal(BaseException):
        pass

    app   = XiaoQingApp(temp_app_root)
    fatal = StartupFatal("plugin init fatal")
    app.plugin_manager.load_all = AsyncMock(side_effect=fatal)
    session = MagicMock(close=AsyncMock())

    with (
        patch("core.app_lifecycle.aiohttp.ClientSession", return_value=session),
        patch("core.app_delivery.InboundManager.from_config", return_value=None),
    ):
        task = asyncio.create_task(app.start())
        with pytest.raises(ApplicationLifecycleFatalError) as exc_info:
            await task

    assert exc_info.value.original is fatal
    session.close.assert_awaited_once()
    assert app.http_session is None
    assert app._lifecycle_state.value == "new"
    assert app._stopping is False


@pytest.mark.asyncio
@pytest.mark.unit
async def test_runtime_config_ws_fatal_is_task_safe(temp_app_root: Path):
    from core.config import ConfigSnapshot

    class WsStopFatal(BaseException):
        pass

    app              = XiaoQingApp(temp_app_root)
    fatal            = WsStopFatal("ws stop fatal")
    app.http_session = MagicMock()
    app.ws_client = MagicMock(stop=AsyncMock(side_effect=fatal))
    snapshot = ConfigSnapshot(
        config  = {"enable_ws_client": False, "onebot_ws_uri": ""},
        secrets = {},
    )

    task = asyncio.create_task(app._apply_runtime_config(snapshot))
    with pytest.raises(ApplicationLifecycleFatalError) as exc_info:
        await task

    assert exc_info.value.original is fatal
    assert app.ws_client is not None
    app.scheduler.shutdown()


@pytest.mark.asyncio
@pytest.mark.unit
async def test_start_after_terminal_stop_is_rejected_and_stop_is_idempotent(
    temp_app_root: Path,
):
    app = XiaoQingApp(temp_app_root)

    await app.start()
    session = app.http_session
    assert session is not None
    await asyncio.gather(app.stop(), app.stop())

    assert app._lifecycle_state.value == "stopped"
    assert session.closed is True
    with pytest.raises(RuntimeError, match="stopped"):
        await app.start()


@pytest.mark.asyncio
@pytest.mark.unit
@pytest.mark.parametrize(
    "failure_phase",
    [
        "client_session",
        "http_sender",
        "load_all",
        "scheduler",
        "reschedule",
        "ws_constructor",
        "inbound_factory",
        "inbound_start",
    ],
)
async def test_start_failure_at_each_phase_rolls_back_and_allows_retry(
    temp_app_root: Path,
    failure_phase: str,
):
    config_path = temp_app_root / "config" / "config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    if failure_phase == "http_sender":
        config["onebot_http_base"] = "http://127.0.0.1:11001"
    if failure_phase == "ws_constructor":
        config["enable_ws_client"] = True
        config["onebot_ws_uri"]    = "ws://127.0.0.1:11000/ws"
    if failure_phase in {"inbound_factory", "inbound_start"}:
        config["enable_inbound_server"] = True
        config["inbound_http_base"]     = "http://127.0.0.1:12000"
    config_path.write_text(json.dumps(config), encoding="utf-8")

    app                         = XiaoQingApp(temp_app_root)
    app.plugin_manager.load_all = AsyncMock(
        side_effect=[RuntimeError("load failed"), None] if failure_phase == "load_all" else None
    )

    if failure_phase == "scheduler":
        original_ensure_started = app.scheduler.ensure_started
        ensure_calls            = 0

        def fail_scheduler_once() -> None:
            nonlocal ensure_calls
            ensure_calls += 1
            if ensure_calls == 1:
                raise RuntimeError("scheduler failed")
            original_ensure_started()

        app.scheduler.ensure_started = Mock(side_effect=fail_scheduler_once)

    if failure_phase == "reschedule":
        original_reschedule = app._reschedule
        reschedule_calls    = 0

        def fail_reschedule_once(name: str) -> None:
            nonlocal reschedule_calls
            reschedule_calls += 1
            if reschedule_calls == 1:
                raise RuntimeError("reschedule failed")
            original_reschedule(name)

        app._reschedule = Mock(side_effect=fail_reschedule_once)

    first_session = MagicMock(close=AsyncMock())
    second_session = MagicMock(close=AsyncMock())
    session_side_effect: list[Any] = (
        [RuntimeError("session failed"), second_session]
        if failure_phase == "client_session"
        else [first_session, second_session]
    )
    healthy_sender                = MagicMock()
    sender_side_effect: list[Any] = (
        [RuntimeError("sender failed"), healthy_sender]
        if failure_phase == "http_sender"
        else [healthy_sender]
    )
    healthy_ws                    = MagicMock()
    healthy_ws.set_on_connect     = Mock()
    healthy_ws.connect_and_listen = AsyncMock()
    healthy_ws.stop               = AsyncMock()
    ws_side_effect: list[Any]     = (
        [RuntimeError("ws failed"), healthy_ws]
        if failure_phase == "ws_constructor"
        else [healthy_ws]
    )
    failed_inbound = MagicMock()
    failed_inbound.start = AsyncMock(side_effect=RuntimeError("inbound start failed"))
    failed_inbound.stop = AsyncMock()
    inbound_side_effect: list[Any]
    if failure_phase == "inbound_factory":
        inbound_side_effect = [RuntimeError("inbound factory failed"), None]
    elif failure_phase == "inbound_start":
        inbound_side_effect = [failed_inbound, None]
    else:
        inbound_side_effect = [None, None]

    with (
        patch("core.app_lifecycle.aiohttp.ClientSession", side_effect=session_side_effect),
        patch("core.app_lifecycle.OneBotHttpSender", side_effect=sender_side_effect),
        patch("core.app_delivery.OneBotWsClient", side_effect=ws_side_effect),
        patch("core.app_delivery.InboundManager.from_config", side_effect=inbound_side_effect),
    ):
        with pytest.raises(RuntimeError, match="failed"):
            await app.start()

        assert app._lifecycle_state.value == "new"
        assert app._stopping is False
        assert app.http_session is None
        assert app.http_sender is None
        assert app.ws_client is None
        assert app.inbound_manager is None
        assert app._session_cleanup_task is None
        assert app._config_watch_task is None
        assert app._plugin_watch_task is None
        assert app._ws_client_task is None
        assert app.scheduler.scheduler is None
        if failure_phase != "client_session":
            first_session.close.assert_awaited_once()

        await app.start()
        assert app._lifecycle_state.value == "running"
        assert app.http_session is second_session
        await app.stop()

    second_session.close.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_app_start_tracks_and_stops_background_tasks(temp_app_root: Path):
    """Test app start/stop manages WS and watch background tasks."""
    config_file = temp_app_root / "config" / "config.json"
    with open(config_file, encoding="utf-8") as f:
        config = json.load(f)
    config["enable_ws_client"]      = True
    config["onebot_ws_uri"]         = "ws://localhost:6700/ws"
    config["enable_plugin_watcher"] = True
    with open(config_file, "w", encoding="utf-8") as f:
        json.dump(config, f)

    app = XiaoQingApp(temp_app_root)

    ws_cancelled = asyncio.Event()

    async def ws_connect_and_listen(handler):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            ws_cancelled.set()
            raise

    mock_ws_client                = MagicMock()
    mock_ws_client.set_on_connect = Mock()
    mock_ws_client.stop           = AsyncMock()
    mock_ws_client.connect_and_listen = AsyncMock(side_effect=ws_connect_and_listen)

    # OneBot WebSocket 连接是边界；配置监听和插件监听用真实的后台任务
    with patch("core.app_delivery.OneBotWsClient", return_value=mock_ws_client):
        await app.start()
        await asyncio.sleep(0)

        config_watch = app._config_watch_task
        plugin_watch = app._plugin_watch_task
        ws_listener  = app._ws_client_task
        assert config_watch is not None
        assert plugin_watch is not None
        assert ws_listener is not None

        await app.stop()

    assert config_watch.done()
    assert plugin_watch.done()
    assert ws_listener.done()
    assert ws_cancelled.is_set()
    mock_ws_client.stop.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_reload_enables_and_stops_running_plugin_watcher(temp_app_root: Path):
    app  = XiaoQingApp(temp_app_root)
    path = temp_app_root / "config" / "config.json"
    await app.start()
    try:
        assert app._plugin_watch_task is None
        update_settings_file(path, {"enable_plugin_watcher": True})
        app.reload_config()
        await wait_until(lambda: app._plugin_watch_task is not None)
        watcher = app._plugin_watch_task
        update_settings_file(path, {"enable_plugin_watcher": False})
        app.reload_config()
        await wait_until(watcher.done)
        assert watcher.cancelled()
        assert app._plugin_watch_task is None
    finally:
        await app.stop()


@pytest.mark.asyncio
@pytest.mark.unit
async def test_app_start_binds_inbound_status_providers(
    temp_app_root: Path,
    unused_tcp_port_factory,
):
    """入站管理器在启动前绑定了状态提供者：健康检查返回插件数、会话数和待执行任务数。"""
    port = unused_tcp_port_factory()
    _enable_inbound_listener(temp_app_root, port)
    app = XiaoQingApp(temp_app_root)

    await app.start()
    try:
        status, body = await _health(port)
    finally:
        await app.stop()

    assert status == 200
    assert {"plugins_loaded", "active_sessions", "pending_jobs"} <= body.keys()
