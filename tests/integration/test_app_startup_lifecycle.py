"""应用启动、资源回滚和停止生命周期。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiohttp import ClientConnectorError, ClientSession, web
from aiohttp.test_utils import TestServer

from core.app import XiaoQingApp
from tests.helpers.app_test_support import (
    load_test_plugin,
    plugin_context_for,
    update_settings_file,
)
from tests.helpers.assertions import message_action
from tests.helpers.asyncio_tools import wait_until
from tests.helpers.plugin_manager_test_support import PROBE, write_plugin

_INBOUND_TOKEN = "token"

# 带关闭钩子的插件：钩子执行时在记录里留下插件名（模块名是 ``plugins.<插件名>.main``）。
SHUTDOWN_SOURCE = """
from tests.helpers.plugin_manager_test_support import PROBE

async def shutdown(context):
    PROBE.log("shutdowns").append(__name__.split(".")[1])
"""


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


async def test_stop_after_a_failed_start_releases_everything(
    temp_app_root, unused_tcp_port_factory
):
    """入站端口被占用时启动失败；停机收回已经建好的资源，换上空闲端口就能启动。"""

    port = unused_tcp_port_factory()
    _enable_inbound_listener(temp_app_root, port)
    blocker = await asyncio.start_server(lambda *_: None, "127.0.0.1", port)
    failed  = XiaoQingApp(temp_app_root)
    try:
        with pytest.raises(OSError):
            await failed.start()
        await failed.stop()
    finally:
        blocker.close()
        await blocker.wait_closed()
    assert failed.http_session.closed and failed.scheduler.scheduler is None
    assert not failed.channel_manager.adapters and not failed.shutdown_errors

    app = XiaoQingApp(temp_app_root)
    await app.start()
    assert (await _health(port))[0] == 200
    await app.stop()
    assert app.http_session.closed
    with pytest.raises(ClientConnectorError):
        await _health(port)


async def test_stop_finishes_the_other_steps_when_one_fails(app):
    failing = SimpleNamespace(stop=AsyncMock(side_effect=RuntimeError("stuck")))
    await load_test_plugin(app, "healthy", SHUTDOWN_SOURCE)
    await app.start()
    app.channel_manager.adapters["qq"] = failing

    await app.stop()

    assert len(app.shutdown_errors) == 1 and app.shutdown_errors[0].startswith("channels")
    assert PROBE.log("shutdowns") == ["healthy"]
    assert app.scheduler.scheduler is None and app.http_session.closed


async def test_unreadable_credentials_neither_connect_nor_send(temp_app_root, monkeypatch):
    reached = []

    async def upstream(request):
        reached.append((request.path, request.headers.get("Authorization")))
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
        update_settings_file(secrets, {"channels": {"qq": {"onebot_token": "token"}}})
        with monkeypatch.context() as permission:
            permission.setattr(Path, "open", open_without_secrets)
            denied = XiaoQingApp(temp_app_root)
        # 密钥读不出时管理员名单一并作废。
        assert denied.identity_service.is_admin(12345) is False
        await denied.start()
        try:
            adapter = denied.channel_manager.adapters["qq"]
            assert await adapter.request_admin("groups", {}) is None
            assert await adapter.send_action(message_action("probe", user_id=42)) is False
        finally:
            await denied.stop()
        assert reached == []

        # 密钥能读时，同一份配置就会连接并发送。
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
        other = app.identity_service.issue_user_principal(
            {}, user_id="789", group_id=None, is_private=True, channel_id="tg"
        )
        link = plugin_context_for(
            app,
            "bot_core",
            principal             = other,
            manifest_capabilities = frozenset({"identity_link"}),
        ).capabilities.identity_link
        with pytest.raises(ValueError, match="notes"):
            await link("link", "x" * 43)
    finally:
        await app.stop()
