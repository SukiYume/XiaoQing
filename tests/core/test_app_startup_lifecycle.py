"""应用启动、资源回滚和停止生命周期。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from aiohttp import ClientConnectorError, ClientSession

from core.app import XiaoQingApp
from core.config import ConfigSourceStatus
from core.constants import DEFAULT_HTTP_KEEPALIVE_SECONDS
from tests.helpers.app_test_support import update_settings_file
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
@pytest.mark.integration
async def test_app_start_tracks_and_stops_background_tasks(temp_app_root: Path):
    """Test app start/stop manages WS and watch background tasks."""
    config_file = temp_app_root / "config" / "config.json"
    with open(config_file, encoding="utf-8") as f:
        config = json.load(f)
    config["enable_ws_client"] = True
    config["onebot_ws_uri"]    = "ws://localhost:6700/ws"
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

    with patch("core.app_delivery.OneBotWsClient", return_value=mock_ws_client):
        await app.start()
        await asyncio.sleep(0)

        ws_listener = app._ws_client_task
        assert ws_listener is not None

        await app.stop()

    assert ws_listener.done()
    assert ws_cancelled.is_set()
    mock_ws_client.stop.assert_awaited_once()


@pytest.mark.asyncio
async def test_unreadable_credentials_revoke_admin_and_transport_access(temp_app_root, monkeypatch):
    secrets       = temp_app_root / "config" / "secrets.json"
    original_open = Path.open

    def open_without_secrets(path, *args, **kwargs):
        if path == secrets:
            raise PermissionError("测试进程无读取权限")
        return original_open(path, *args, **kwargs)

    with monkeypatch.context() as permission:
        permission.setattr(Path, "open", open_without_secrets)
        denied = XiaoQingApp(temp_app_root)
    assert denied.config_manager.snapshot().secrets_status is ConfigSourceStatus.UNAVAILABLE
    transport          = AsyncMock()
    denied.http_sender = SimpleNamespace(
        credentials_trusted = True,
        request_action      = transport,
        send_action         = transport,
        http_base           = "http://127.0.0.1",
    )
    try:
        assert not denied.identity_service.is_admin(12345)
        assert await denied._request_onebot_action("get_status", {}) is None
        assert not await denied._send_single_action({"action": "get_status", "params": {}})
        transport.assert_not_awaited()
    finally:
        denied.http_sender = None
        await denied.stop()

    restored = XiaoQingApp(temp_app_root)
    try:
        restored.config_manager.update_secret("admin_user_ids", [42])
        assert restored.identity_service.is_admin(42)
        assert not restored.identity_service.is_admin(12345)
        restored.http_sender = SimpleNamespace(
            request_action=transport, send_action=transport, http_base="http://127.0.0.1"
        )
        assert await restored._request_onebot_action("get_status", {}) is None
        assert not await restored._send_single_action({"action": "get_status", "params": {}})
        transport.assert_not_awaited()
    finally:
        restored.http_sender = None
        await restored.stop()
