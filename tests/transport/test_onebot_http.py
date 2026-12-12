"""OneBot HTTP 发送器。"""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import ClientSession, web
from aiohttp.test_utils import RawTestServer, TestServer
from pydantic import ValidationError

from core.channels.onebot.codec import OneBotEvent
from core.channels.onebot.transport import (
    OneBotActionOutcomeUnknown,
    OneBotHttpSender,
    OneBotWsClient,
)
from tests.helpers.asyncio_tools import cancellation_resistant_callback
from tests.helpers.http import QueuedAiohttpSession, aiohttp_json_response


class TestOneBotHttpSender:
    """OneBotHttpSender 测试"""

    @pytest.fixture
    def sender(self):
        return OneBotHttpSender("http://localhost:3000", "test_token", MagicMock())

    async def test_revoked_credentials_never_start_an_anonymous_http_request(
        self, sender: OneBotHttpSender, monkeypatch
    ):
        request = AsyncMock()
        monkeypatch.setattr("core.channels.onebot.transport.aiohttp_request_bounded", request)

        sender = OneBotHttpSender(sender.http_base, "", sender.session, credentials_trusted=False)

        assert sender.credentials_trusted is False
        assert await sender.request_action({"action": "get_status", "params": {}}) is None
        request.assert_not_awaited()

    @pytest.mark.parametrize(
        "envelope",
        [
            {"status": "ok", "retcode": 0, "data": {"message_id": 7}},
            {"status": "failed", "retcode": 100, "data": {}},
            [{"status": "ok"}],
        ],
    )
    async def test_request_envelope_and_transmitted_credentials(self, envelope):
        calls = []

        async def receive(request):
            calls.append(
                (
                    request.method,
                    request.path,
                    request.headers.get("Authorization"),
                    await request.json(),
                )
            )
            return web.json_response(envelope)

        async with RawTestServer(receive) as server, ClientSession() as session:
            sender   = OneBotHttpSender(str(server.make_url("/")), "test_token", session)
            action   = {"action": "get_msg", "params": {"message_id": 7}}
            response = await sender.request_action(action)
        assert calls == [("POST", "/get_msg", "Bearer test_token", {"message_id": 7})]
        assert response == (envelope if isinstance(envelope, dict) else None)
        assert action == {"action": "get_msg", "params": {"message_id": 7}}

    @pytest.mark.parametrize(
        ("segment", "normalized"),
        [
            ({"type": "text", "data": {"text": 123}}, {"type": "text", "data": {"text": "123"}}),
            (
                {"type": "emoji", "data": {"file": "emoji.png", "summary": "无语"}},
                {
                    "type": "image",
                    "data": {"file": "emoji.png", "summary": "无语", "sub_type": "emoji"},
                },
            ),
        ],
    )
    async def test_send_action_normalizes_message_before_http_commit(
        self, sender, monkeypatch, segment, normalized
    ):
        request = AsyncMock(return_value=b'{"status":"ok","retcode":0}')
        monkeypatch.setattr("core.channels.onebot.transport.aiohttp_request_bounded", request)
        action = {"action": "send_group_msg", "params": {"group_id": 12345, "message": [segment]}}
        assert await sender.send_action(action) is True
        assert request.await_args.args[1:] == ("POST", "http://localhost:3000/send_group_msg")
        kwargs = request.await_args.kwargs["request_kwargs"]
        assert kwargs["json"] == {"group_id": 12345, "message": [normalized]}
        assert kwargs["timeout"].total == 15.0

    async def test_send_action_rejects_bad_segment_data_before_http_commit(
        self, sender: OneBotHttpSender, monkeypatch
    ):
        request = AsyncMock()
        monkeypatch.setattr("core.channels.onebot.transport.aiohttp_request_bounded", request)
        action = {
            "action": "send_group_msg",
            "params": {"group_id": 12345, "message": [{"type": "text", "data": "bad"}]},
        }

        with pytest.raises(TypeError, match="segment data"):
            await sender.send_action(action)
        request.assert_not_awaited()

    async def test_send_action_with_empty_base(self, monkeypatch):
        request = AsyncMock()
        monkeypatch.setattr("core.channels.onebot.transport.aiohttp_request_bounded", request)
        assert (
            await OneBotHttpSender("", "", MagicMock()).send_action(
                {"action": "test", "params": {}}
            )
            is False
        )
        request.assert_not_awaited()

    async def test_send_action_rejects_nonzero_onebot_retcode(self, sender, monkeypatch):
        request = AsyncMock(return_value=b'{"status":"failed","retcode":100}')
        monkeypatch.setattr("core.channels.onebot.transport.aiohttp_request_bounded", request)
        assert await sender.send_action({"action": "send_group_msg", "params": {}}) is False

    async def test_send_action_preserves_unknown_http_outcome(self, sender, monkeypatch):
        monkeypatch.setattr(
            "core.channels.onebot.transport.aiohttp_request_bounded",
            AsyncMock(side_effect=asyncio.TimeoutError),
        )

        assert await sender.send_action({"action": "send_group_msg", "params": {}}) is None


def _assert_transport_guards(call: tuple[str, str, dict]) -> None:
    kwargs = call[2]
    assert kwargs["allow_redirects"] is False
    assert kwargs["auto_decompress"] is False
    assert kwargs["headers"]["Accept-Encoding"] == "gzip, deflate"


async def test_onebot_private_provider_is_supported_and_bounded():
    response = aiohttp_json_response(
        {"status": "ok", "retcode": 0, "data": {"message_id": 9}},
        url="http://127.0.0.1:5700/send_private_msg",
    )
    response.headers.pop("Content-Type")
    session = QueuedAiohttpSession(response)
    sender  = OneBotHttpSender("http://127.0.0.1:5700", "token", session)

    result = await sender.request_action(
        {"action": "send_private_msg", "params": {"user_id": 1, "message": []}}
    )

    assert result == {"status": "ok", "retcode": 0, "data": {"message_id": 9}}
    assert session.requests[0][1] == "http://127.0.0.1:5700/send_private_msg"
    _assert_transport_guards(session.requests[0])


class TestOneBotEvent:
    """OneBotEvent 模型测试"""

    @pytest.mark.parametrize(
        ("payload", "expected"),
        [
            ("你好", [{"type": "text", "data": {"text": "你好"}}]),
            ('[{"type":"text","data":{"text":"hi"}}]', [{"type": "text", "data": {"text": "hi"}}]),
            (
                [{"type": "image", "data": {"file": "test.png"}}],
                [{"type": "image", "data": {"file": "test.png"}}],
            ),
            ("[1, 2]", [{"type": "text", "data": {"text": "[1, 2]"}}]),
            ("", ""),
        ],
    )
    def test_messages_normalize_text_and_preserve_segments(self, payload, expected):
        assert OneBotEvent(message=payload).message == expected

    def test_raw_message_fills_missing_or_empty_message(self):
        """raw_message-only events use the standard text-segment contract."""
        for message in (None, "", []):
            event = OneBotEvent(message=message, raw_message="/help")
            assert event.message == [{"type": "text", "data": {"text": "/help"}}]

    def test_raw_message_does_not_replace_nonempty_segment_payload(self):
        message = [{"type": "image", "data": {"file": "image.png"}}]
        event = OneBotEvent(message=message, raw_message="[CQ:image,file=image.png]")
        assert event.message == message

    @pytest.mark.parametrize(
        "message",
        [
            [{"type": "text", "data": "truthy"}],
            [{"type": "text", "data": None}],
            [{"type": "", "data": {}}],
            [{"data": {"text": "missing type"}}],
            ["not a segment"],
            123,
        ],
    )
    def test_rejects_malformed_structured_message(self, message):
        with pytest.raises(ValidationError):
            OneBotEvent(message=message)

    def test_rejects_malformed_json_segment_array(self):
        with pytest.raises(ValidationError):
            OneBotEvent(message='[{"type":"text","data":"truthy"}]')


def test_wire_mentions_are_decoded_before_dispatch():
    from core.channels.onebot.codec import decode_segments
    from core.sdk.message import scan_message

    for message, raw in (
        ([{"type": "text", "data": {"text": "帮我看看 [CQ:at,qq=12345] 这个"}}], ""),
        ([], "[CQ:at,qq=12345]"),
    ):
        segments = decode_segments(message, raw)
        result = scan_message([s.model_dump() for s in segments], self_id="12345")
        assert result.is_at_me
        assert " ".join(result.text.split()) == ("帮我看看 这个" if message else "")


class TestOneBotWebSocketLifecycle:
    """按单一传输职责组织的 OneBot WebSocket 测试。"""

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
        assert not task.done()

        release.set()
        await asyncio.wait_for(task, timeout=1)
        await client.stop()

    async def test_stop_isolates_websocket_close_fatal_and_allows_retry(self):
        class CloseFatal(BaseException):
            pass

        client = OneBotWsClient("ws://localhost:3000", "")
        socket = AsyncMock()
        socket.close = AsyncMock(side_effect=[CloseFatal("fatal close"), None])
        client._ws = socket

        with pytest.raises(RuntimeError, match="WebSocket close"):
            await client.stop()

        await client.stop()
        assert socket.close.await_count == 2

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
        monkeypatch.setattr("core.channels.onebot.transport.asyncio", virtual_loop)
        monkeypatch.setattr(
            "core.channels.onebot.transport.time",
            SimpleNamespace(monotonic=lambda: clock, time=time.time),
        )
        monkeypatch.setattr("websockets.connect", connect)
        with pytest.raises(asyncio.CancelledError):
            await client.connect_and_listen(AsyncMock())
        await client.stop()
        assert delays == [5, 10, 20, 40, 60, 60, 5, 10]


async def test_local_websocket_pairs_out_of_order_echoes_and_recovers_after_disconnect(
    monkeypatch, caplog
):
    connections = asyncio.Queue()
    received    = []
    arrived     = asyncio.Event()
    caplog.set_level("DEBUG", logger="core.channels.onebot.transport")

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
    monkeypatch.setattr("core.channels.onebot.transport._ONEBOT_WS_RECONNECT_INITIAL_SECONDS", 0.01)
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
            logs = [
                row.getMessage()
                for row in caplog.records
                if row.name == "core.channels.onebot.transport"
            ]
            assert logs and all(
                "private-frame-canary" not in line and "local-token" not in line for line in logs
            )
        finally:
            await client.stop()
            await asyncio.gather(listener, return_exceptions=True)
