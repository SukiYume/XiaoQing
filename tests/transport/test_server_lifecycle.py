"""地址解析、启动和停机。"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from aiohttp import ClientConnectionError, ClientSession, WSMsgType, web
from aiohttp.test_utils import TestServer

from core.delivery import DeliveryReceipt, attach_receipt
from core.log import current_request_id
from core.onebot import OneBotWsClient
from core.server import InboundAdmission, InboundManager
from tests.helpers.asyncio_tools import cancellation_resistant_callback
from tests.helpers.server_test_support import (
    StandaloneInboundServer,
    auth_headers,
    onebot_message_payload,
    post_event,
)


async def _occupy(port: int) -> asyncio.Server:
    """在 127.0.0.1 上占住一个端口（操作系统边界），用来制造真实的绑定失败。"""

    return await asyncio.start_server(lambda _reader, writer: writer.close(), "127.0.0.1", port)


async def _release(listener: asyncio.Server) -> None:
    listener.close()
    await listener.wait_closed()


async def _assert_port_free(port: int) -> None:
    await _release(await _occupy(port))


@pytest.mark.asyncio
@pytest.mark.integration
async def test_concurrent_starts_share_a_single_live_listener(mock_handler, unused_tcp_port):
    server = StandaloneInboundServer("127.0.0.1", unused_tcp_port, "test_token", mock_handler)
    try:
        await asyncio.gather(server.start(), server.start())
        async with (
            ClientSession() as session,
            session.get(
                f"http://127.0.0.1:{unused_tcp_port}/health",
                headers={"Authorization": "Bearer test_token"},
            ) as response,
        ):
            assert response.status == 200
    finally:
        await server.stop()
    await _assert_port_free(unused_tcp_port)


@pytest.mark.asyncio
@pytest.mark.unit
async def test_inbound_manager_stop_waits_for_concurrent_start(unused_tcp_port):
    manager = InboundManager(
        inbound_http_base = f"http://127.0.0.1:{unused_tcp_port}",
        inbound_ws_uri    = "",
        token             = "test_token",
        handler=AsyncMock(return_value=[]),
    )
    entered = asyncio.Event()
    release = asyncio.Event()

    class BlockedRunner(web.AppRunner):
        """aiohttp 的 AppRunner：`setup` 在这里等放行，制造“启动进行中”的时刻。"""

        async def setup(self) -> None:
            entered.set()
            await release.wait()
            await super().setup()

    with patch("core.server.web.AppRunner", BlockedRunner):
        start_task = asyncio.create_task(manager.start())
        await entered.wait()
        stop_task = asyncio.create_task(manager.stop())
        await asyncio.sleep(0)
        assert not stop_task.done()
        release.set()
        await asyncio.gather(start_task, stop_task)

    assert manager._running is False
    assert manager.http_server is None
    assert manager.ws_server is None
    # 启动完成后才执行停止：监听器已经关掉，端口空出来了。
    await _assert_port_free(unused_tcp_port)


@pytest.mark.asyncio
@pytest.mark.unit
@pytest.mark.parametrize("task_kind", ["close", "worker"])
async def test_inbound_server_stop_bounds_cancellation_resistant_tasks(
    mock_handler,
    task_kind: str,
):
    server = StandaloneInboundServer(
        host    = "127.0.0.1",
        port    = 8765,
        token   = "test_token",
        handler = mock_handler,
    )
    server._handler_drain_timeout_seconds = 0.01
    entered                               = asyncio.Event()
    cancelled                             = asyncio.Event()
    release                               = asyncio.Event()

    resist_cancellation = cancellation_resistant_callback(entered, cancelled, release)

    task = asyncio.create_task(resist_cancellation())
    if task_kind == "close":
        server._ws_close_tasks.add(task)
    else:
        server._ws_replies = {task}

    await entered.wait()
    try:
        with pytest.raises(RuntimeError, match="cleanup failed"):
            await asyncio.wait_for(server.stop(), timeout=0.5)
        assert cancelled.is_set()
        if task_kind == "close":
            assert not task.done()
            assert task in server._ws_close_tasks
        else:
            assert not task.done()
            assert task in server._ws_replies
        with pytest.raises(RuntimeError, match="incomplete previous start"):
            await server.start()
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=1)
        await server.stop()


@pytest.mark.asyncio
@pytest.mark.unit
async def test_inbound_manager_second_listener_failure_stops_first(unused_tcp_port_factory):
    http_port = unused_tcp_port_factory()
    ws_port   = unused_tcp_port_factory()
    manager   = InboundManager(
        inbound_http_base = f"http://127.0.0.1:{http_port}",
        inbound_ws_uri    = f"ws://127.0.0.1:{ws_port}/ws",
        token             = "test_token",
        handler=AsyncMock(return_value=[]),
    )
    occupier = await _occupy(ws_port)
    try:
        with pytest.raises(OSError):
            await manager.start()

        assert manager.http_server is None
        assert manager.ws_server is None
        assert manager._event_dispatcher is None
        assert manager._running is False
        # 第一个监听器已经被收回：它的端口空出来了。
        await _assert_port_free(http_port)
    finally:
        await _release(occupier)

    # 回滚没有留下半成品：端口空出来之后同一个管理器可以正常启动。
    await manager.start()
    await manager.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("separate_ports", [False, True])
async def test_http_and_websocket_share_capacity_and_recover_after_overload(
    unused_tcp_port_factory, separate_ports
):
    http_port = unused_tcp_port_factory()
    ws_port   = unused_tcp_port_factory() if separate_ports else http_port
    upstream_started, queued, parallel, release = (asyncio.Event() for _ in range(4))
    order = []

    def payload(label, user=1):
        return {**onebot_message_payload(), "user_id": user, "label": label}

    async def handle(event):
        label = event["label"]
        order.append(label)
        if label == "upstream":
            upstream_started.set()
            await release.wait()
        elif label == "parallel":
            parallel.set()
            await release.wait()
        elif label == "failure":
            raise SystemExit("合成处理器退出")
        return [{"label": label}]

    async def peer(request):
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        await socket.send_json(payload("upstream"))
        async for _frame in socket:
            pass
        return socket

    wire = web.Application()
    wire.router.add_get("/", peer)
    admission = InboundAdmission(2, 1)
    manager   = InboundManager(
        inbound_http_base = f"http://127.0.0.1:{http_port}",
        inbound_ws_uri    = f"ws://127.0.0.1:{ws_port}/ws",
        handler           = handle,
        token             = "test_token",
        admission         = admission,
        on_event_admitted = lambda event: queued.set() if event["label"] == "queued" else None,
    )
    async with (
        TestServer(wire) as remote,
        ClientSession(base_url=f"http://127.0.0.1:{http_port}") as session,
    ):
        client = OneBotWsClient(
            str(remote.make_url("/").with_scheme("ws")), "", admission=admission
        )
        await manager.start()
        listening = asyncio.create_task(client.connect_and_listen(handle))
        try:
            async with (
                asyncio.timeout(5),
                session.ws_connect(f"ws://127.0.0.1:{ws_port}/ws", headers=auth_headers()) as ws,
            ):
                await upstream_started.wait()
                await ws.send_json(payload("queued"))
                await queued.wait()
                running = asyncio.create_task(post_event(session, payload("parallel", 2)))
                await parallel.wait()
                refused = await post_event(session, payload("excess", 3))
                assert refused.status == 503 and order == ["upstream", "parallel"]
                release.set()
                assert (await running).status == 200
                assert await ws.receive_json() == {"label": "queued"}
                assert order == ["upstream", "parallel", "queued"]
                assert (await post_event(session, payload("failure"))).status == 500
                recovered = await post_event(session, payload("recovered"))
                assert await recovered.json() == {"actions": [{"label": "recovered"}]}
                await manager.stop()
                assert (await ws.receive()).type == WSMsgType.CLOSE
        finally:
            release.set()
            await client.stop()
            await asyncio.gather(listening, return_exceptions=True)
            await manager.stop()
    for port in {http_port, ws_port}:
        await _assert_port_free(port)


@pytest.mark.asyncio
async def test_stopping_listener_settles_only_accepted_work(unused_tcp_port):
    entered, interrupted, release = (asyncio.Event() for _ in range(3))
    received, settlements = [], []

    async def handle(event):
        received.append((event["user_id"], current_request_id()))
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            interrupted.set()
        await release.wait()
        receipt = DeliveryReceipt(
            expected_actions = 1,
            commit           = lambda: settlements.append(("sent", current_request_id())),
            rollback         = lambda: settlements.append(("failed", current_request_id())),
            unknown          = lambda: settlements.append(("unknown", current_request_id())),
        )
        return [attach_receipt({"action": "send_private_msg", "params": {}}, receipt)]

    server = StandaloneInboundServer("127.0.0.1", unused_tcp_port, "test_token", handle)
    server._handler_drain_timeout_seconds = 0.05
    await server.start()
    async with ClientSession(base_url=f"http://127.0.0.1:{unused_tcp_port}") as session:
        pending = asyncio.create_task(post_event(session, onebot_message_payload()))
        try:
            async with asyncio.timeout(5):
                await entered.wait()
                stopping = asyncio.create_task(server.stop())
                await interrupted.wait()
                try:
                    refused = await post_event(session, {**onebot_message_payload(), "user_id": 2})
                    assert refused.status == 503
                except ClientConnectionError:
                    pass
                finally:
                    release.set()
                await stopping
        finally:
            release.set()
            await asyncio.gather(pending, return_exceptions=True)
            await server.stop()
    assert len(received) == 1 and received[0][1]
    assert settlements == [("failed", received[0][1])]


@pytest.mark.parametrize(("token", "trusted"), [("local-token", False), ("", True)])
def test_public_listener_requires_both_proxy_acknowledgment_and_authentication(token, trusted):
    with pytest.raises(ValueError):
        InboundManager(
            inbound_http_base = "http://0.0.0.0:18000",
            inbound_ws_uri    = "",
            token             = token,
            handler           = AsyncMock(),
            trusted_tls_proxy = trusted,
        )
