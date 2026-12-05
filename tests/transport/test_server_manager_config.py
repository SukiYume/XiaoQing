"""入站管理器配置和广播。"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from aiohttp import ClientSession

from core.server import BroadcastResult, InboundManager
from tests.helpers.server_test_support import StandaloneInboundServer, onebot_message_payload


@pytest.mark.unit
@pytest.mark.parametrize(
    "config",
    [
        pytest.param({"enable_inbound_server": False}, id="disabled"),
        pytest.param(
            {
                "enable_inbound_server": True,
                "inbound_http_base"    : "",
                "inbound_ws_uri"       : "",
            },
            id="no-urls",
        ),
    ],
)
def test_inbound_manager_from_config_returns_none_without_listener(config):
    async def handler(event):
        return []

    manager = InboundManager.from_config(
        config  = config,
        token   = "test_token",
        handler = handler,
    )

    assert manager is None


@pytest.mark.unit
@pytest.mark.parametrize(
    ("http_base", "ws_uri"),
    [
        ("http://127.0.0.1:8080", ""),
        ("", "ws://127.0.0.1:8080/ws"),
    ],
)
def test_configured_loopback_listener_requires_non_empty_token(http_base, ws_uri):
    with pytest.raises(ValueError, match="require a non-empty inbound token"):
        InboundManager.from_config(
            config={
                "enable_inbound_server": True,
                "inbound_http_base"    : http_base,
                "inbound_ws_uri"       : ws_uri,
            },
            token="",
            handler=AsyncMock(return_value=[]),
        )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("http_base", "ws_uri"),
    [
        ("http://127.0.0.1:8080", ""),
        ("", "ws://localhost:8080"),
        ("", "ws://localhost:8080/custom"),
    ],
)
def test_frozen_config_with_single_listener_exposes_expected_port(http_base, ws_uri):
    from core.config import ConfigSnapshot

    config = ConfigSnapshot(
        config={"inbound_http_base": http_base, "inbound_ws_uri": ws_uri}, secrets={}
    ).config
    manager = InboundManager.from_config(config=config, token="test_token", handler=AsyncMock())
    assert manager is not None
    assert manager.binding_ports == {8080}


@pytest.mark.unit
@pytest.mark.parametrize(
    ("workers", "expected"), [(5, 5), (1, 1), (0, 1), (-5, 1), ("invalid", 10), (None, 10)]
)
def test_listener_config_applies_worker_and_broadcast_limits(workers, expected):
    manager = InboundManager.from_config(
        config={
            "inbound_ws_uri"                      : "ws://localhost:8080/ws",
            "inbound_ws_broadcast_timeout_seconds": 2.25,
            "inbound_ws_max_workers"              : workers,
            "ws_queue_size"                       : workers,
        },
        token                  = "test_token",
        handler                = AsyncMock(),
        default_ws_max_workers = 10,
        default_ws_queue_size  = 10,
    )
    assert manager is not None
    assert manager.config_key[2:4] == (expected, expected)
    assert manager.config_key[-2] == 2.25


@pytest.mark.unit
@pytest.mark.parametrize(
    ("key", "address"),
    [
        ("inbound_http_base", "https://127.0.0.1:8443"),
        ("inbound_http_base", "invalid"),
        ("inbound_http_base", "ftp://localhost:8080"),
        ("inbound_http_base", "http://localhost"),
        ("inbound_http_base", "http://localhost:8080/extra"),
        ("inbound_http_base", "http://user@localhost:8080"),
        ("inbound_http_base", "http://localhost:8080?x=1"),
        ("inbound_http_base", "http://localhost:invalid"),
        ("inbound_ws_uri", "wss://127.0.0.1:8443/ws"),
        ("inbound_ws_uri", "invalid"),
        ("inbound_ws_uri", "http://localhost:8080"),
        ("inbound_ws_uri", "ws://localhost"),
        ("inbound_ws_uri", "ws://user@localhost:8080/ws"),
        ("inbound_ws_uri", "ws://localhost:8080/ws?x=1"),
    ],
)
def test_listener_config_rejects_invalid_addresses(key: str, address: str) -> None:
    with pytest.raises(ValueError):
        InboundManager.from_config(config={key: address}, token="test_token", handler=AsyncMock())


@pytest.mark.unit
def test_inbound_manager_accepts_non_loopback_with_trusted_tls_proxy_acknowledgement():
    manager = InboundManager.from_config(
        config={
            "enable_inbound_server"    : True,
            "inbound_http_base"        : "http://0.0.0.0:8080",
            "inbound_ws_uri"           : "ws://0.0.0.0:8080/ws",
            "inbound_trusted_tls_proxy": True,
        },
        token="test_token",
        handler=AsyncMock(return_value=[]),
    )

    assert manager is not None
    assert manager.config_key[-1] is True


@pytest.mark.unit
def test_inbound_manager_requires_token_for_non_loopback_proxy_listener():
    with pytest.raises(ValueError, match="require a non-empty inbound token"):
        InboundManager(
            inbound_http_base = "http://0.0.0.0:8080",
            inbound_ws_uri    = "",
            token             = "",
            handler=AsyncMock(return_value=[]),
            trusted_tls_proxy=True,
        )


@pytest.mark.unit
@pytest.mark.parametrize("invalid_flag", ["true", "false", "yes", 1, 0, None])
def test_inbound_runtime_rejects_non_boolean_proxy_flags(invalid_flag):
    with pytest.raises(TypeError, match="must be a boolean"):
        InboundManager(
            inbound_http_base = "http://127.0.0.1:8080",
            inbound_ws_uri    = "",
            token             = "test_token",
            handler=AsyncMock(return_value=[]),
            trusted_tls_proxy=invalid_flag,
        )
    with pytest.raises(TypeError, match="must be a boolean"):
        StandaloneInboundServer(
            "127.0.0.1",
            8080,
            "test_token",
            AsyncMock(return_value=[]),
            trusted_tls_proxy=invalid_flag,
        )
    with pytest.raises(ValueError, match="must be a boolean"):
        InboundManager.from_config(
            config={
                "enable_inbound_server"    : True,
                "inbound_http_base"        : "http://127.0.0.1:8080",
                "inbound_trusted_tls_proxy": invalid_flag,
            },
            token="test_token",
            handler=AsyncMock(return_value=[]),
        )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("http_base", "ws_uri"),
    [
        ("http://0.0.0.0:8080", ""),
        ("http://[::]:8080", ""),
        ("http://192.168.1.20:8080", ""),
        ("http://bot.internal:8080", ""),
        ("", "ws://0.0.0.0:8080/ws"),
        ("http://127.0.0.1:8080", "ws://192.168.1.20:8081/ws"),
    ],
)
def test_inbound_manager_rejects_all_non_loopback_plaintext_without_proxy(
    http_base,
    ws_uri,
):
    with pytest.raises(ValueError, match="non-loopback.*plaintext"):
        InboundManager(
            inbound_http_base = http_base,
            inbound_ws_uri    = ws_uri,
            token             = "test_token",
            handler=AsyncMock(return_value=[]),
        )


@pytest.mark.asyncio
@pytest.mark.unit
async def test_direct_inbound_server_rejects_non_loopback_before_runner_setup():
    server = StandaloneInboundServer(
        "0.0.0.0",
        8080,
        "test_token",
        AsyncMock(return_value=[]),
    )

    with pytest.raises(ValueError, match="non-loopback.*plaintext"):
        await server.start()

    assert server._runner is None
    assert server._site is None


@pytest.mark.asyncio
@pytest.mark.unit
async def test_direct_inbound_server_rejects_empty_token_before_runner_setup():
    server = StandaloneInboundServer(
        "127.0.0.1",
        8080,
        "",
        AsyncMock(return_value=[]),
    )

    with pytest.raises(ValueError, match="non-empty inbound token"):
        await server.start()

    assert server._runner is None
    assert server._site is None


@pytest.mark.asyncio
@pytest.mark.unit
async def test_inbound_manager_rejects_empty_token_before_starting_servers(unused_tcp_port):
    manager = InboundManager(
        inbound_http_base = f"http://127.0.0.1:{unused_tcp_port}",
        inbound_ws_uri    = "",
        token             = "",
        handler=AsyncMock(return_value=[]),
    )

    with pytest.raises(ValueError, match="non-empty inbound token"):
        await manager.start()

    # 没有建任何监听器和分发器，端口也没有被绑定。
    assert manager.http_server is None
    assert manager.ws_server is None
    assert manager._event_dispatcher is None
    listener = await asyncio.start_server(
        lambda _reader, writer: writer.close(), "127.0.0.1", unused_tcp_port
    )
    listener.close()
    await listener.wait_closed()


@pytest.mark.asyncio
@pytest.mark.unit
async def test_direct_proxy_server_enters_explicit_plaintext_tcpsite():
    server = StandaloneInboundServer(
        "0.0.0.0",
        8080,
        "test_token",
        AsyncMock(return_value=[]),
        trusted_tls_proxy=True,
    )
    runner       = MagicMock()
    runner.setup = AsyncMock()
    site         = MagicMock()
    site.start   = AsyncMock()

    with (
        patch("core.server.web.AppRunner", return_value=runner),
        patch("core.server.web.TCPSite", return_value=site) as tcp_site,
    ):
        await server.start()

    runner.setup.assert_awaited_once()
    tcp_site.assert_called_once_with(runner, "0.0.0.0", 8080, ssl_context=None)
    site.start.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.unit
@pytest.mark.parametrize(
    ("http_base", "ws_uri", "expected_servers"),
    [
        ("http://0.0.0.0:8080", "ws://0.0.0.0:8080/ws", 1),
        ("http://0.0.0.0:8080", "", 1),
        ("", "ws://0.0.0.0:8080/ws", 1),
        ("http://0.0.0.0:8080", "ws://0.0.0.0:8081/ws", 2),
    ],
)
async def test_inbound_manager_propagates_proxy_acknowledgement_to_every_server(
    http_base,
    ws_uri,
    expected_servers,
):
    manager = InboundManager(
        inbound_http_base = http_base,
        inbound_ws_uri    = ws_uri,
        token             = "test_token",
        handler=AsyncMock(return_value=[]),
        ws_broadcast_timeout_seconds = 2.5,
        trusted_tls_proxy            = True,
    )
    # 不真的在所有网卡上监听：aiohttp 的 runner / site 是边界，换成不绑定端口的替身，
    # 管理器建出来的 InboundServer 是真实对象。
    runner = MagicMock(setup=AsyncMock(), cleanup=AsyncMock())
    site = MagicMock(start=AsyncMock(), stop=AsyncMock())
    with (
        patch("core.server.web.AppRunner", return_value=runner),
        patch("core.server.web.TCPSite", return_value=site),
    ):
        await manager.start()
        servers = (manager.http_server, manager.ws_server)
        created = {id(server): server for server in servers if server is not None}
        await manager.stop()

    assert len(created) == expected_servers
    assert all(server.trusted_tls_proxy is True for server in created.values())
    assert all(server._ws_broadcast_timeout_seconds == 2.5 for server in created.values())


@pytest.mark.asyncio
@pytest.mark.unit
async def test_inbound_manager_broadcast():

    async def handler(event):
        return []

    manager = InboundManager(
        inbound_http_base = "",
        inbound_ws_uri    = "",
        token             = "test_token",
        handler           = handler,
    )

    manager.http_server                                    = MagicMock()
    manager.http_server.active_ws_connections.return_value = 2
    manager.http_server.broadcast                          = AsyncMock(
        return_value=BroadcastResult(target_count=2, success_count=1, failure_count=1)
    )

    manager.ws_server                                    = MagicMock()
    manager.ws_server.active_ws_connections.return_value = 1
    manager.ws_server.broadcast                          = AsyncMock(
        return_value=BroadcastResult(target_count=1, timeout_count=1)
    )

    result = await manager.broadcast({"action": "test"})

    manager.http_server.broadcast.assert_called_once()
    manager.ws_server.broadcast.assert_called_once()
    assert result == BroadcastResult(
        target_count  = 3,
        success_count = 1,
        failure_count = 1,
        timeout_count = 1,
    )


@pytest.mark.asyncio
@pytest.mark.unit
async def test_inbound_manager_broadcast_same_server():

    async def handler(event):
        return []

    manager = InboundManager(
        inbound_http_base = "",
        inbound_ws_uri    = "",
        token             = "test_token",
        handler           = handler,
    )

    mock_server                                    = MagicMock()
    mock_server.active_ws_connections.return_value = 1
    mock_server.broadcast = AsyncMock(return_value=BroadcastResult(target_count=1, success_count=1))
    manager.http_server = mock_server
    manager.ws_server   = mock_server

    result = await manager.broadcast({"action": "test"})

    mock_server.broadcast.assert_called_once()
    assert result == BroadcastResult(target_count=1, success_count=1)


@pytest.mark.asyncio
@pytest.mark.unit
async def test_inbound_manager_broadcast_without_servers_returns_zero_result():
    manager = InboundManager(
        inbound_http_base = "",
        inbound_ws_uri    = "",
        token             = "test_token",
        handler=AsyncMock(return_value=[]),
    )

    assert await manager.broadcast({"action": "test"}) == BroadcastResult()


@pytest.mark.asyncio
@pytest.mark.unit
async def test_inbound_manager_broadcast_isolates_one_server_failure():
    manager = InboundManager(
        inbound_http_base = "",
        inbound_ws_uri    = "",
        token             = "test_token",
        handler=AsyncMock(return_value=[]),
    )
    failed                                    = MagicMock()
    failed.active_ws_connections.return_value = 2
    failed.broadcast = AsyncMock(side_effect=ConnectionError("server failed"))
    healthy                                    = MagicMock()
    healthy.active_ws_connections.return_value = 1
    healthy.broadcast = AsyncMock(return_value=BroadcastResult(target_count=1, success_count=1))
    manager.http_server = failed
    manager.ws_server   = healthy

    result = await manager.broadcast({"action": "test"})

    assert result == BroadcastResult(target_count=3, success_count=1, failure_count=2)
    failed.broadcast.assert_awaited_once()
    healthy.broadcast.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.unit
@pytest.mark.parametrize("fatal_kind", ["cancelled", "fatal"])
async def test_inbound_manager_child_fatal_cancels_and_drains_sibling(fatal_kind: str):
    class ChildFatal(BaseException):
        pass

    manager = InboundManager(
        inbound_http_base = "",
        inbound_ws_uri    = "",
        token             = "test_token",
        handler=AsyncMock(return_value=[]),
    )
    sibling_entered   = asyncio.Event()
    sibling_cancelled = asyncio.Event()
    blocker           = asyncio.Event()

    async def slow_broadcast(_action: dict[str, Any]) -> BroadcastResult:
        sibling_entered.set()
        try:
            await blocker.wait()
        finally:
            sibling_cancelled.set()
        return BroadcastResult(target_count=1, success_count=1)

    async def fatal_broadcast(_action: dict[str, Any]) -> BroadcastResult:
        await sibling_entered.wait()
        if fatal_kind == "cancelled":
            raise asyncio.CancelledError
        raise ChildFatal("fatal server")

    slow_server                                     = MagicMock()
    slow_server.active_ws_connections.return_value  = 1
    slow_server.broadcast                           = slow_broadcast
    fatal_server                                    = MagicMock()
    fatal_server.active_ws_connections.return_value = 1
    fatal_server.broadcast                          = fatal_broadcast
    manager.http_server                             = slow_server
    manager.ws_server                               = fatal_server

    expected = asyncio.CancelledError if fatal_kind == "cancelled" else ChildFatal
    with pytest.raises(expected):
        await manager.broadcast({"action": "test"})

    assert sibling_cancelled.is_set()


@pytest.mark.asyncio
@pytest.mark.unit
async def test_inbound_manager_factory_reentrant_rotation_cannot_publish_old_token():
    async def handler(event):
        return []

    manager = InboundManager(
        inbound_http_base = "http://127.0.0.1:8765",
        inbound_ws_uri    = "",
        token             = "old-token",
        handler           = handler,
    )
    server = MagicMock(start=AsyncMock())

    def build_server(_host, _port, token, _handler, **_kwargs):
        assert token == "old-token"
        manager.update_token("new-token")
        return server

    with patch("core.server.InboundServer", side_effect=build_server):
        await manager._start_servers()

    assert manager._token == "new-token"
    assert manager.http_server is server
    server.update_token.assert_called_once_with("new-token")
    server.start.assert_awaited_once()


async def _get_json(session: ClientSession, url: str, token: str) -> dict[str, Any]:
    async with session.get(url, headers={"Authorization": f"Bearer {token}"}) as response:
        assert response.status == 200
        return await response.json()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_inbound_manager_set_status_providers_updates_existing_servers(
    unused_tcp_port_factory,
):
    """Test InboundManager forwards status providers to active servers."""

    async def handler(event):
        return []

    http_port = unused_tcp_port_factory()
    manager   = InboundManager(
        inbound_http_base = f"http://127.0.0.1:{http_port}",
        inbound_ws_uri    = f"ws://127.0.0.1:{unused_tcp_port_factory()}/ws",
        token             = "test_token",
        handler           = handler,
    )
    plugins_count = Mock(return_value=5)
    await manager.start()
    try:
        manager.set_status_providers(
            plugins_count=plugins_count,
            sessions_count=Mock(return_value=2),
            pending_jobs=Mock(return_value=1),
            metrics=Mock(return_value={"ok": True}),
        )

        async with ClientSession() as session:
            base    = f"http://127.0.0.1:{http_port}"
            health  = await _get_json(session, f"{base}/health", "test_token")
            metrics = await _get_json(session, f"{base}/metrics", "test_token")
    finally:
        await manager.stop()

    assert health["plugins_loaded"] == 5
    assert health["active_sessions"] == 2
    assert health["pending_jobs"] == 1
    assert metrics == {"ok": True}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_inbound_manager_applies_status_providers_when_servers_start(unused_tcp_port):
    """Test providers bound before start are applied to created servers."""

    async def handler(event):
        return [{"action": "ack"}]

    manager = InboundManager(
        inbound_http_base = f"http://127.0.0.1:{unused_tcp_port}",
        inbound_ws_uri    = "",
        token             = "test_token",
        handler           = handler,
    )
    manager.set_status_providers(plugins_count=lambda: 5)

    await manager.start()
    try:
        async with ClientSession() as session:
            base   = f"http://127.0.0.1:{unused_tcp_port}"
            health = await _get_json(session, f"{base}/health", "test_token")
            # 启动完成后事件准入已经开放：事件被接收并交给处理器。
            async with session.post(
                f"{base}/event",
                headers={
                    "Authorization"           : "Bearer test_token",
                    "X-XiaoQing-Response-Mode": "actions",
                },
                json=onebot_message_payload("hello"),
            ) as response:
                posted_status = response.status
                posted_body   = await response.json()
    finally:
        await manager.stop()

    assert health["plugins_loaded"] == 5
    assert "active_sessions" not in health
    assert "pending_jobs" not in health
    assert posted_status == 200
    assert posted_body["actions"] == [{"action": "ack"}]
