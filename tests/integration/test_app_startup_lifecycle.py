"""应用启动、资源回滚和停止生命周期。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from aiohttp import ClientConnectorError, ClientSession, web
from aiohttp.test_utils import TestServer

from core.app import XiaoQingApp
from tests.helpers.app_test_support import update_settings_file
from tests.helpers.assertions import message_action
from tests.helpers.asyncio_tools import wait_until
from tests.helpers.plugin_manager_test_support import write_plugin

_INBOUND_TOKEN = "token"


def _enable_inbound_listener(root: Path, port: int) -> None:
    update_settings_file(
        root / "config" / "config.json",
        {
            "channels": {
                "qq": {
                    "type"                 : "onebot",
                    "enable_inbound_server": True,
                    "inbound_http_base"    : f"http://127.0.0.1:{port}",
                }
            }
        },
    )
    update_settings_file(
        root / "config" / "secrets.json", {"channels": {"qq": {"inbound_token": _INBOUND_TOKEN}}}
    )


async def _health(port: int) -> tuple[int, dict[str, Any]]:
    async with (
        ClientSession() as session,
        session.get(
            f"http://127.0.0.1:{port}/health", headers={"Authorization": f"Bearer {_INBOUND_TOKEN}"}
        ) as response,
    ):
        return response.status, await response.json()


async def _occupy_port(port: int) -> asyncio.AbstractServer:
    """在 127.0.0.1 上先占住端口（OS 边界），让入站监听绑定失败。"""

    return await asyncio.start_server(lambda *_: None, "127.0.0.1", port)


@pytest.mark.integration
async def test_start_publishes_configured_transport_and_each_plugin_schedule_once(temp_app_root):
    update_settings_file(
        temp_app_root / "config" / "config.json",
        {
            "channels": {
                "qq": {
                    "type"                 : "onebot",
                    "enable_inbound_server": False,
                    "onebot_http_base"     : "http://127.0.0.1:5700",
                }
            }
        },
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
        assert app.channel_manager.adapters["qq"].http_sender is not None
        assert app.channel_manager.adapters["qq"].ws_client is None
        assert app.http_session.timeout.total == 30
        assert app.http_session.timeout.connect == 10
        assert sorted(
            job.id for job in app.scheduler.scheduler.get_jobs() if job.id.startswith("plugin.")
        ) == ["plugin.startup_first.work", "plugin.startup_second.work"]
    finally:
        await app.stop()


@pytest.mark.unit
async def test_app_start_failure_rolls_back_every_resource_and_allows_retry(
    temp_app_root, unused_tcp_port_factory
):
    port = unused_tcp_port_factory()
    _enable_inbound_listener(temp_app_root, port)
    app = XiaoQingApp(temp_app_root)
    first_session = MagicMock(close=AsyncMock())
    second_session = MagicMock(close=AsyncMock())
    blocker = await _occupy_port(port)

    try:
        with patch(
            "core.app.lifecycle.aiohttp.ClientSession", side_effect=[first_session, second_session]
        ):
            # 入站端口已被占用：启动失败，所有已经建好的资源回滚
            with pytest.raises(OSError):
                await app.start()

            first_session.close.assert_awaited_once()
            assert app.http_session is None
            assert not app.channel_manager.adapters
            assert app.scheduler.scheduler is None

            blocker.close()
            await blocker.wait_closed()
            await app.start()
            assert app.http_session is second_session
            assert app.channel_manager.adapters["qq"].inbound_manager is not None
            assert (await _health(port))[0] == 200
            await app.stop()
    finally:
        blocker.close()

    second_session.close.assert_awaited_once()
    # 停机后入站端口已释放
    with pytest.raises(ClientConnectorError):
        await _health(port)


@pytest.mark.unit
async def test_start_rollback_cleanup_failure_retains_ownership_and_blocks_retry(temp_app_root):
    app = XiaoQingApp(temp_app_root)
    session = MagicMock(close=AsyncMock())
    manager = MagicMock()
    manager.start = AsyncMock(side_effect=OSError("bind failed"))
    manager.stop = AsyncMock(side_effect=[RuntimeError("stop failed"), None])

    with (
        patch("core.app.lifecycle.aiohttp.ClientSession", return_value=session),
        patch("core.channels.onebot.adapter.InboundManager.from_config", return_value=manager),
    ):
        with pytest.raises(OSError, match="bind failed"):
            await app.start()

        assert app.channel_manager.adapters["qq"].inbound_manager is manager
        assert app.shutdown_errors
        with pytest.raises(RuntimeError, match="failed"):
            await app.start()

        await app.stop()

    assert not app.channel_manager.adapters
    assert manager.stop.await_count == 2
    session.close.assert_awaited_once()


@pytest.mark.unit
async def test_concurrent_and_repeated_start_calls_create_one_runtime(temp_app_root):
    app     = XiaoQingApp(temp_app_root)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def load_all() -> None:
        entered.set()
        await release.wait()

    app.plugin_manager.load_all = AsyncMock(side_effect=load_all)
    session = MagicMock(close=AsyncMock())

    with (
        patch("core.app.lifecycle.aiohttp.ClientSession", return_value=session) as session_cls,
        patch("core.channels.onebot.adapter.InboundManager.from_config", return_value=None),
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


@pytest.mark.unit
async def test_start_cancellation_finishes_rollback_before_propagating(temp_app_root):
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
            "core.app.lifecycle.aiohttp.ClientSession", side_effect=[first_session, second_session]
        ),
        patch("core.channels.onebot.adapter.InboundManager.from_config", return_value=None),
    ):
        task = asyncio.create_task(app.start())
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        first_session.close.assert_awaited_once()
        assert app.http_session is None

        app.plugin_manager.load_all = AsyncMock()
        await app.start()
        assert app.http_session is second_session
        await app.stop()


@pytest.mark.unit
async def test_start_after_terminal_stop_is_rejected_and_stop_is_idempotent(temp_app_root):
    app = XiaoQingApp(temp_app_root)

    await app.start()
    session = app.http_session
    assert session is not None
    await asyncio.gather(app.stop(), app.stop())

    assert session.closed is True
    with pytest.raises(RuntimeError, match="stopped"):
        await app.start()


@pytest.mark.integration
async def test_app_start_tracks_and_stops_background_tasks(temp_app_root):
    config_file = temp_app_root / "config" / "config.json"
    with open(config_file, encoding="utf-8") as f:
        config = json.load(f)
    config["channels"]["qq"]["enable_ws_client"] = True
    config["channels"]["qq"]["onebot_ws_uri"]    = "ws://localhost:6700/ws"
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

    with patch("core.channels.onebot.adapter.OneBotWsClient", return_value=mock_ws_client):
        await app.start()
        await asyncio.sleep(0)

        ws_listener = app.channel_manager.adapters["qq"]._ws_client_task
        assert ws_listener is not None

        await app.stop()

    assert ws_listener.done()
    assert ws_cancelled.is_set()
    mock_ws_client.stop.assert_awaited_once()


@pytest.mark.parametrize("problem", ["unreadable", "malformed-token"])
async def test_unusable_credentials_neither_connect_nor_send(temp_app_root, monkeypatch, problem):
    reached = []

    async def upstream(request):
        reached.append((request.path, request.headers.get("Authorization")))
        if request.path != "/ws":
            return web.json_response({"status": "ok", "retcode": 0, "data": {}})
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        async for frame in socket:
            await socket.send_json({"echo": frame.json()["echo"], "status": "ok", "retcode": 0})
        return socket

    server = web.Application()
    server.router.add_route("*", "/{path:.*}", upstream)
    secrets       = temp_app_root / "config" / "secrets.json"
    original_open = Path.open

    def open_without_secrets(path, *args, **kwargs):
        if path == secrets:
            raise PermissionError("测试进程无读取权限")
        return original_open(path, *args, **kwargs)

    async with TestServer(server) as remote:
        settings = {
            "type"            : "onebot",
            "onebot_http_base": str(remote.make_url("")),
            "onebot_ws_uri"   : str(remote.make_url("/ws").with_scheme("ws")),
        }
        update_settings_file(
            temp_app_root / "config" / "config.json", {"channels": {"qq": settings}}
        )
        update_settings_file(secrets, {"channels": {"qq": {"onebot_token": 7}}})
        with monkeypatch.context() as permission:
            if problem == "unreadable":
                permission.setattr(Path, "open", open_without_secrets)
            denied = XiaoQingApp(temp_app_root)
        # 密钥读不出时管理员名单一并作废。
        assert denied.identity_service.is_admin(12345) is (problem != "unreadable")
        await denied.start()
        try:
            adapter = denied.channel_manager.adapters["qq"]
            assert adapter.ws_client is None and adapter.http_sender is None
            assert await adapter.request_raw("get_status", {}) is None
            assert await adapter.send_action(message_action("probe", user_id=42)) is False
        finally:
            await denied.stop()
        assert reached == []

        # 换上可用的令牌，同一份配置就会连接并发送。
        update_settings_file(secrets, {"channels": {"qq": {"onebot_token": "token"}}})
        restored = XiaoQingApp(temp_app_root)
        await restored.start()
        try:
            adapter = restored.channel_manager.adapters["qq"]
            await wait_until(lambda: adapter.ws_client.connected())
            assert await adapter.send_action(message_action("probe", user_id=42)) is True
        finally:
            await restored.stop()
        assert reached == [("/ws", "Bearer token")]


def test_saved_admin_list_takes_effect_at_once(temp_app_root):
    app = XiaoQingApp(temp_app_root)
    app.config_manager.update_secret("admin_user_ids", ["qq:42"])
    assert app.identity_service.is_admin(42)
    assert not app.identity_service.is_admin(12345)


@pytest.mark.parametrize("installed", [True, False])
async def test_static_link_refuses_owned_data_but_not_a_missing_plugin(
    temp_app_root, unused_tcp_port, installed
):
    """副账号已有数据时拒绝启动。插件没有加载、数据核对不了时照常启动，绑定仍然生效。"""

    _enable_inbound_listener(temp_app_root, unused_tcp_port)
    update_settings_file(
        temp_app_root / "config" / "config.json", {"identity_links": {"tg:456": "qq:123"}}
    )
    app = XiaoQingApp(temp_app_root)
    if installed:
        write_plugin(
            app.plugin_manager,
            "notes",
            "async def handle(request, context):\n    return []\n\n"
            "def migrate_owner(migration, *, context):\n    return 1\n",
            owner_data="migrate_owner",
        )
    data = app.plugin_manager.data_root / "notes"
    data.mkdir(parents=True, exist_ok=True)
    (data / "notes.json").write_text("{}", encoding="utf-8")
    if installed:
        with pytest.raises(ValueError, match="notes"):
            await app.start()
        return
    await app.start()
    try:
        assert app.identity_service.resolve("tg:456") == "qq:123"
        with pytest.raises(ValueError, match="notes"):
            await app.plugin_context._link_account(
                app.identity_service.issue_user_principal(
                    {}, user_id="789", group_id=None, is_private=True, channel_id="tg"
                ),
                "link",
                "x" * 43,
            )
    finally:
        await app.stop()
