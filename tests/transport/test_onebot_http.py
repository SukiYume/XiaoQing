"""OneBot 报文转换、HTTP 发送器和主动 WebSocket 客户端。"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import ClientSession, web
from aiohttp.test_utils import RawTestServer, TestServer

from core.channels.onebot import transport
from core.channels.onebot.codec import decode_event, encode_action
from core.channels.onebot.transport import (
    OneBotActionOutcomeUnknown,
    OneBotHttpSender,
    OneBotWsClient,
)
from core.sdk.message import scan_message
from tests.helpers.assertions import message_action
from tests.helpers.http import QueuedAiohttpSession, aiohttp_json_response
from tests.helpers.server_test_support import onebot_message_payload

IMAGE = {"type": "image", "data": {"file": "image.png"}}


# ──────────────────── 报文转换 ────────────────────


@pytest.mark.parametrize(
    ("message", "raw", "expected"),
    [
        pytest.param("你好", "", [{"type": "text", "data": {"text": "你好"}}], id="text"),
        pytest.param([IMAGE], "[CQ:image,file=image.png]", [IMAGE], id="segments"),
        pytest.param(None, "/help", [{"type": "text", "data": {"text": "/help"}}], id="raw-only"),
        pytest.param([], "/help", [{"type": "text", "data": {"text": "/help"}}], id="empty-list"),
        pytest.param("[1, 2]", "", [{"type": "text", "data": {"text": "[1, 2]"}}], id="brackets"),
        pytest.param([], "", [], id="nothing-readable"),
    ],
)
def test_message_and_raw_message_become_standard_segments(message, raw, expected):
    event = decode_event(onebot_message_payload(message=message, raw_message=raw), "qq")
    assert [segment.model_dump() for segment in event.segments] == expected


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
def test_malformed_segments_are_rejected(message):
    with pytest.raises(ValueError):
        decode_event(onebot_message_payload(message=message), "qq")


@pytest.mark.parametrize(
    ("message", "raw", "text"),
    [
        ([{"type": "text", "data": {"text": "看看 [CQ:at,qq=12345] 这个"}}], "", "看看 这个"),
        ([], "[CQ:at,qq=12345]", ""),
        ([{"type": "text", "data": {"text": "在吗"}}], "[CQ:at,qq=12345] 在吗", "在吗"),
        ([{"type": "at", "data": {"qq": "12345"}}], "", ""),
    ],
)
def test_mentions_are_decoded_from_segments_and_cq_codes(message, raw, text):
    event = decode_event(onebot_message_payload(message=message, raw_message=raw), "qq")
    scan = scan_message([segment.model_dump() for segment in event.segments], self_id="12345")
    assert scan.is_at_me
    assert " ".join(scan.text.split()) == text


def test_message_type_decides_where_the_reply_goes():
    """私聊报文里附带的来源群号不影响回复地址。"""

    private = decode_event(onebot_message_payload(group_id=67890), "qq")
    group = decode_event(onebot_message_payload(message_type="group", group_id=67890), "qq")
    assert (private.chat_type, private.group_id) == ("private", None)
    assert (group.chat_type, group.group_id) == ("group", "67890")


@pytest.mark.parametrize(
    ("segment", "wire"),
    [
        (
            {"type": "emoji", "data": {"file": "emoji.png"}},
            {"type": "image", "data": {"file": "emoji.png", "sub_type": "emoji"}},
        ),
        (
            {"type": "mention", "data": {"user_id": "42"}},
            {"type": "at", "data": {"qq": "42"}},
        ),
        (
            {"type": "mention", "data": {"user_id": "alice"}},
            {"type": "text", "data": {"text": "@alice"}},
        ),
        ({"type": "reply", "data": {"message_id": 7}}, {"type": "reply", "data": {"id": "7"}}),
    ],
)
def test_standard_segments_become_onebot_segments(segment, wire):
    name, params = encode_action(message_action([segment], group_id=5))
    assert (name, params) == ("send_group_msg", {"group_id": 5, "message": [wire]})


# ──────────────────── HTTP ────────────────────


@pytest.mark.parametrize(
    ("envelope", "delivered"),
    [
        ({"status": "ok", "retcode": 0, "data": {"message_id": 7}}, True),
        ({"status": "failed", "retcode": 100, "data": {}}, False),
        ([{"status": "ok"}], None),
    ],
)
async def test_http_sender_reports_the_business_outcome(envelope, delivered):
    calls = []

    async def receive(request):
        calls.append(
            (request.path, request.headers.get("Authorization"), (await request.json())["user_id"])
        )
        return web.json_response(envelope)

    action = message_action([IMAGE], user_id=1)
    async with RawTestServer(receive) as server, ClientSession() as session:
        sender = OneBotHttpSender(str(server.make_url("/")), "test_token", session)
        assert await sender.send_action(action) is delivered
    assert calls == [("/send_private_msg", "Bearer test_token", 1)]
    assert action.result_message_id == (7 if delivered else None)


async def test_http_sender_does_not_know_the_outcome_of_a_broken_request():
    session = Mock(request=Mock(side_effect=TimeoutError))
    sender = OneBotHttpSender("http://127.0.0.1:5700", "", session)
    assert await sender.send_action(message_action("hi", user_id=1)) is None


async def test_http_sender_bounds_the_response_and_accepts_a_missing_media_type():
    response = aiohttp_json_response(
        {"status": "ok", "retcode": 0, "data": {}}, url="http://127.0.0.1:5700/send_private_msg"
    )
    response.headers.pop("Content-Type")
    session = QueuedAiohttpSession(response)
    sender  = OneBotHttpSender("http://127.0.0.1:5700", "token", session)
    assert await sender.send_action(message_action("hi", user_id=1)) is True
    _method, url, options = session.requests[0]
    assert url == "http://127.0.0.1:5700/send_private_msg"
    assert options["allow_redirects"] is False and options["auto_decompress"] is False


# ──────────────────── 主动 WebSocket ────────────────────


async def test_reconnect_backoff_caps_and_resets_after_a_stable_connection(monkeypatch):
    durations = iter([0, None, 0, 0, 0, 0, 31, 0])
    clock     = 0.0
    delays    = []

    class Socket:
        def __aiter__(self):
            return self

        async def __anext__(self):
            raise StopAsyncIteration

    @asynccontextmanager
    async def connect(_uri, **_options):
        nonlocal clock
        duration = next(durations)
        if duration is None:
            raise ConnectionError("模拟握手失败")
        yield Socket()
        clock += duration

    async def wait(delay):
        delays.append(delay)
        if len(delays) == 8:
            raise asyncio.CancelledError

    # 网络和时钟是边界；断线、重连和间隔走客户端本身。
    monkeypatch.setattr(transport, "connect", connect)
    monkeypatch.setattr(transport.time, "monotonic", lambda: clock)
    monkeypatch.setattr(transport.asyncio, "sleep", wait)
    client = OneBotWsClient("ws://peer", "", on_event=Mock(), on_connect=AsyncMock())
    with pytest.raises(asyncio.CancelledError):
        await client.run()
    assert delays == [5, 10, 20, 40, 60, 60, 5, 10]


async def test_echoes_pair_out_of_order_and_the_client_recovers_after_disconnect(
    monkeypatch, caplog
):
    connections: asyncio.Queue[web.WebSocketResponse] = asyncio.Queue()
    received   : asyncio.Queue[dict]                  = asyncio.Queue()
    ready                                             = asyncio.Event()
    caplog.set_level("DEBUG", logger="core.channels.onebot.transport")
    monkeypatch.setattr(transport, "_WS_RECONNECT_INITIAL_SECONDS", 0.01)
    monkeypatch.setattr(transport, "_WS_ACTION_TIMEOUT_SECONDS", 0.5)

    async def accept(request):
        if request.headers.get("Authorization") != "Bearer local-token":
            raise web.HTTPUnauthorized()
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await connections.put(ws)
        pair = []
        async for msg in ws:
            action = msg.json()
            if action["action"] == "wrong":
                await ws.send_json({"echo": "unrelated", "status": "ok", "retcode": 0})
                continue
            pair.append(action)
            if len(pair) == 2 or action["action"] == "recovered":
                for item in reversed(pair):
                    await ws.send_json({"echo": item["echo"], "data": item["action"]})
                pair.clear()
        return ws

    async def connected():
        ready.set()

    app = web.Application()
    app.router.add_get("/upstream", accept)
    async with TestServer(app) as peer, asyncio.timeout(20):
        url    = str(peer.make_url("/upstream").with_scheme("ws"))
        client = OneBotWsClient(
            url, "local-token", on_event=received.put_nowait, on_connect=connected
        )
        listener = asyncio.create_task(client.run())
        try:
            await ready.wait()
            first   = await connections.get()
            results = await asyncio.gather(
                client.request("first", {}), client.request("second", {})
            )
            assert [result["data"] for result in results] == ["first", "second"]
            with pytest.raises(OneBotActionOutcomeUnknown):
                await client.request("wrong", {})
            ready.clear()
            await first.close()
            await ready.wait()
            assert (await client.request("recovered", {}))["data"] == "recovered"
            replacement = await connections.get()
            await replacement.send_str("not json")
            await replacement.send_json({"post_type": "meta_event"})
            assert await received.get() == {"post_type": "meta_event"}
        finally:
            listener.cancel()
            await asyncio.gather(listener, return_exceptions=True)
    assert not client.connected() and await client.request("late", {}) is None
    assert "local-token" not in caplog.text


async def test_lost_connection_leaves_the_outcome_unknown():
    async def accept(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await ws.receive()
        await ws.close()
        return ws

    app = web.Application()
    app.router.add_get("/", accept)
    ready = asyncio.Event()

    async def connected():
        ready.set()

    async with TestServer(app) as peer, asyncio.timeout(10):
        client = OneBotWsClient(
            str(peer.make_url("/").with_scheme("ws")), "", on_event=Mock(), on_connect=connected
        )
        listener = asyncio.create_task(client.run())
        await ready.wait()
        with pytest.raises(OneBotActionOutcomeUnknown):
            await client.send_action(message_action("hi", user_id=1))
        listener.cancel()
        await asyncio.gather(listener, return_exceptions=True)
