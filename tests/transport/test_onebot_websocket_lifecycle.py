"""OneBot WebSocket 停止、轮换和重连退避生命周期。"""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from core.onebot import (
    OneBotActionOutcomeUnknown,
    OneBotWsClient,
)
from tests.helpers.asyncio_tools import cancellation_resistant_callback


class TestOneBotWebSocketLifecycle:
    """按单一传输职责组织的 OneBot WebSocket 测试。"""

    @pytest.mark.asyncio
    async def test_stop_bounds_and_retains_cancellation_resistant_queue_worker(self):
        client                           = OneBotWsClient("ws://localhost:3000", "")
        client._shutdown_timeout_seconds = 0.01
        entered                          = asyncio.Event()
        cancelled                        = asyncio.Event()
        release                          = asyncio.Event()

        resistant_worker = cancellation_resistant_callback(entered, cancelled, release)

        task = asyncio.create_task(resistant_worker())
        client._events.add(task)
        task.add_done_callback(client._events.discard)
        await asyncio.wait_for(entered.wait(), 5)

        with pytest.raises(RuntimeError, match="ignored cancellation"):
            await asyncio.wait_for(client.stop(), timeout=0.5)

        assert cancelled.is_set()
        assert task in client._events
        assert not task.done()

        release.set()
        await asyncio.wait_for(task, timeout=1)
        await client.stop()

        assert not client._events

    @pytest.mark.asyncio
    async def test_stop_isolates_websocket_close_fatal_and_allows_retry(self):
        class CloseFatal(BaseException):
            pass

        client = OneBotWsClient("ws://localhost:3000", "")
        socket = AsyncMock()
        socket.close = AsyncMock(side_effect=[CloseFatal("fatal close"), None])
        client._ws = socket

        with pytest.raises(RuntimeError, match="WebSocket close"):
            await client.stop()

        assert client._ws is socket
        await client.stop()
        assert client._ws is None
        assert socket.close.await_count == 2

    @pytest.mark.asyncio
    async def test_reconnect_backoff_caps_and_resets_after_a_stable_connection(self, monkeypatch):
        client    = OneBotWsClient("ws://localhost:3000", "")
        durations = iter([0, None, 0, 0, 0, 0, 31, 0])
        clock     = 0.0
        delays    = []

        @asynccontextmanager
        async def connect(_uri):
            nonlocal clock
            duration = next(durations)
            if duration is None:
                raise ConnectionError("模拟握手失败")
            yield AsyncMock()
            clock += duration

        async def reconnect_wait(delay):
            delays.append(delay)
            if len(delays) == 8:
                raise asyncio.CancelledError

        # 仅替换 OneBot 所见的时钟，连接管理、断线和回退走客户端本身。
        virtual_loop       = SimpleNamespace(**vars(asyncio))
        virtual_loop.sleep = reconnect_wait
        monkeypatch.setattr("core.onebot.asyncio", virtual_loop)
        monkeypatch.setattr(
            "core.onebot.time", SimpleNamespace(monotonic=lambda: clock, time=time.time)
        )
        monkeypatch.setattr("websockets.connect", connect)
        with pytest.raises(asyncio.CancelledError):
            await client.connect_and_listen(AsyncMock())
        await client.stop()
        assert delays == [5, 10, 20, 40, 60, 60, 5, 10]


@pytest.mark.asyncio
async def test_local_websocket_pairs_out_of_order_echoes_and_recovers_after_disconnect(
    monkeypatch, caplog
):
    connections = asyncio.Queue()
    received    = []
    arrived     = asyncio.Event()
    caplog.set_level("DEBUG", logger="core.onebot")

    async def accept(request):
        if request.headers.get("Authorization") != "Bearer local-token":
            raise web.HTTPUnauthorized()
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await connections.put(ws)
        pair = []
        async for msg in ws:
            action = msg.json()
            name   = action["action"]
            if name == "wrong":
                await ws.send_json({"echo": "unrelated", "status": "ok", "retcode": 0})
            else:
                pair.append(action)
                if len(pair) == 2 or name == "recovered":
                    for item in reversed(pair):
                        await ws.send_json(
                            {
                                "echo"   : item["echo"],
                                "status" : "ok",
                                "retcode": 0,
                                "data"   : item["action"],
                            }
                        )
                    pair.clear()
        return ws

    async def handle(event):
        received.append(event["message"])
        arrived.set()

    app = web.Application()
    app.router.add_get("/upstream", accept)
    monkeypatch.setattr("core.onebot._ONEBOT_WS_RECONNECT_INITIAL_SECONDS", 0.01)
    async with TestServer(app) as peer, asyncio.timeout(20):
        url = str(peer.make_url("/upstream").with_scheme("ws"))
        revoked = OneBotWsClient(url, "", credentials_trusted=False)
        with pytest.raises(RuntimeError, match="credential source"):
            await revoked.connect_and_listen(handle)
        assert connections.empty()
        client = OneBotWsClient(url, "local-token", action_response_timeout_seconds=1.0)
        ready = asyncio.Event()

        async def connected():
            ready.set()

        client.set_on_connect(connected)
        listener = asyncio.create_task(client.connect_and_listen(handle))
        try:
            await ready.wait()
            first   = await connections.get()
            results = await asyncio.gather(
                *(
                    client.request_action({"action": name, "params": {}})
                    for name in ("first", "second")
                )
            )
            assert [result["data"] for result in results] == ["first", "second"]
            with pytest.raises(OneBotActionOutcomeUnknown):
                await client.request_action({"action": "wrong", "params": {}})
            ready.clear()
            await first.close()
            await ready.wait()
            recovered = await client.request_action({"action": "recovered", "params": {}})
            assert recovered["data"] == "recovered"
            new_peer = await connections.get()
            await new_peer.send_json(
                {
                    "post_type"   : "message",
                    "message_type": "private",
                    "user_id"     : 3,
                    "message"     : "private-frame-canary",
                }
            )
            await arrived.wait()
            assert received == ["private-frame-canary"]
            logs = [row.getMessage() for row in caplog.records if row.name == "core.onebot"]
            assert logs and all(
                "private-frame-canary" not in line and "local-token" not in line for line in logs
            )
        finally:
            await client.stop()
            await asyncio.gather(listener, return_exceptions=True)
