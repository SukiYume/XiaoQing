"""OneBot 反向连接：鉴权、HTTP 上报、WebSocket、广播和停机。"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import ClientError, ClientSession, WSMsgType, WSServerHandshakeError, web
from aiohttp.test_utils import TestServer

from core.channels.onebot.adapter import Adapter
from core.sdk.address import channel_context, channel_name
from core.sdk.delivery import ActionCancelledAfterCommit, DeliveryReceipt
from core.shared.constants import MAX_MESSAGE_TEXT_LENGTH
from core.shared.log import LogEvent, current_request_id
from tests.helpers.app_test_support import LoggedLines
from tests.helpers.assertions import message_action
from tests.helpers.asyncio_tools import wait_until
from tests.helpers.server_test_support import (
    auth_headers,
    echo,
    http_request,
    ignore,
    inbound_session,
    onebot_app,
    onebot_message_payload,
    post_event,
    recorded_receipt,
)

pytestmark = pytest.mark.integration
probe_log  = logging.getLogger("plugins.probe")


async def _assert_port_free(port: int) -> None:
    server = await asyncio.start_server(lambda _reader, writer: writer.close(), "127.0.0.1", port)
    server.close()
    await server.wait_closed()


@pytest.mark.parametrize("token", [None, "wrong_token"])
async def test_every_endpoint_requires_the_bearer_token(temp_app_root, unused_tcp_port, token):
    async with inbound_session(temp_app_root, unused_tcp_port, ignore) as session:
        for method, path in (("GET", "/health"), ("GET", "/metrics"), ("POST", "/event")):
            assert (await http_request(session, method, path, token=token)).status == 401
            accepted = await http_request(session, method, path, json=onebot_message_payload())
            assert accepted.status == 200
        with pytest.raises(WSServerHandshakeError) as refused:
            await session.ws_connect("/ws", headers=auth_headers(token))
        assert refused.value.status == 401


@pytest.mark.parametrize(
    ("body", "status"),
    [
        pytest.param({"data": "{bad json"}, 400, id="malformed-json"),
        pytest.param({"json": []}, 400, id="not-an-object"),
        pytest.param({"json": {"user_id": 1}}, 400, id="no-post-type"),
        pytest.param({"json": onebot_message_payload(user_id=None)}, 400, id="no-sender"),
        pytest.param(
            {"json": onebot_message_payload(message_type="group")}, 400, id="group-without-id"
        ),
        pytest.param(
            {"json": onebot_message_payload(message=None, raw_message="")}, 400, id="no-content"
        ),
        pytest.param(
            {"json": onebot_message_payload(message=[{"type": "text", "data": "x"}])},
            400,
            id="malformed-segment",
        ),
        pytest.param({"data": "{}", "type": "text/plain"}, 415, id="not-json"),
        pytest.param({"data": "{}", "type": ""}, 415, id="no-media-type"),
        pytest.param({"json": {"post_type": "meta_event"}}, 200, id="heartbeat"),
    ],
)
async def test_post_event_checks_the_body_before_processing(
    temp_app_root, unused_tcp_port, body, status
):
    body    = dict(body)
    headers = {"Content-Type": body.pop("type", "application/json")}
    process = AsyncMock(return_value=None)
    async with inbound_session(temp_app_root, unused_tcp_port, process) as session:
        response = await http_request(session, "POST", "/event", headers=headers, **body)
        assert response.status == status
    process.assert_not_awaited()


async def test_actions_mode_returns_the_split_reply_and_keeps_other_segments(
    temp_app_root, unused_tcp_port
):
    text  = "A" * (MAX_MESSAGE_TEXT_LENGTH + 17)
    image = {"type": "image", "data": {"file": "test.png"}}

    async def process(event):
        return message_action([{"type": "text", "data": {"text": text}}, image], user_id=10001)

    async with inbound_session(temp_app_root, unused_tcp_port, process) as session:
        response = await post_event(session, onebot_message_payload())
        actions  = (await response.json())["actions"]
    assert [action["action"] for action in actions] == ["send_private_msg"] * 2
    assert all(action["params"]["user_id"] == 10001 for action in actions)
    segments = [segment for action in actions for segment in action["params"]["message"]]
    assert segments.pop() == image
    assert [len(s["data"]["text"]) for s in segments] == [MAX_MESSAGE_TEXT_LENGTH, 17]


@pytest.mark.parametrize(
    ("broken", "outcome"), [(None, True), ("prepare", False), ("write_eof", None)]
)
async def test_actions_mode_settles_the_receipt_by_how_far_the_response_got(
    temp_app_root, unused_tcp_port, monkeypatch, logged_lines: LoggedLines, broken, outcome
):
    """响应写完才算送达；开始写之前失败算没送到，写到一半断开时结果未知。

    回执在请求处理之外结算，回调照样处在回复所在的通道里。
    """

    outcomes: list[tuple[bool | None, str]] = []
    receipt                                 = DeliveryReceipt(
        commit   = lambda: outcomes.append((True, channel_name())),
        rollback = lambda: outcomes.append((False, channel_name())),
        unknown  = lambda: outcomes.append((None, channel_name())),
    )
    original = web.Response.write_eof

    async def process(event):
        probe_log.info(LogEvent("probe.handled"))
        return message_action("reply", user_id=event.user_id, receipt=receipt)

    async def write_eof(self, *args, **kwargs):
        assert outcomes == []
        await original(self, *args, **kwargs)

    async def disconnect(self, *args, **kwargs):
        raise ConnectionResetError("client disconnected")

    monkeypatch.setattr(web.Response, broken or "write_eof", disconnect if broken else write_eof)
    # 应用和生产一样在任何通道之外启动，请求处理不会继承测试的通道。
    with channel_context(""):
        async with inbound_session(temp_app_root, unused_tcp_port, process) as session:
            try:
                response = await post_event(session, onebot_message_payload())
                assert broken is None and response.status == 200
            except ClientError:
                assert broken
            await wait_until(lambda: receipt.resolved)
            monkeypatch.undo()
    assert outcomes == [(outcome, "qq")]


@pytest.mark.parametrize(
    ("results", "status", "sent", "outcomes"),
    [([True, True], 200, 2, [True]), ([False], 500, 1, [False]), ([True, None], 500, 2, [None])],
)
async def test_standard_report_is_answered_after_the_reply_is_delivered(
    temp_app_root, unused_tcp_port, monkeypatch, results, status, sent, outcomes
):
    settled: list[bool | None] = []
    send = AsyncMock(side_effect=results)
    monkeypatch.setattr(Adapter, "send_action", send)

    async def process(event):
        text = "A" * (MAX_MESSAGE_TEXT_LENGTH + 17)
        return message_action(text, user_id=event.user_id, receipt=recorded_receipt(settled))

    async with inbound_session(temp_app_root, unused_tcp_port, process) as session:
        response = await post_event(session, onebot_message_payload(), mode="onebot")
        assert response.status == status
        if status == 200:
            assert await response.json() == {}
    assert send.await_count == sent
    assert settled == outcomes


async def test_websocket_skips_broken_frames_and_answers_on_the_same_socket(
    temp_app_root, unused_tcp_port, logged_lines: LoggedLines
):
    settled: list[bool | None] = []

    async def process(event):
        probe_log.info(LogEvent("probe.handled"))
        receipt = recorded_receipt(settled)
        return message_action(event.raw_text, user_id=event.user_id, receipt=receipt)

    async with inbound_session(temp_app_root, unused_tcp_port, process) as session:
        async with (
            session.ws_connect("/ws", headers=auth_headers()) as asking,
            session.ws_connect("/ws", headers=auth_headers()) as other,
            asyncio.timeout(5),
        ):
            await asking.send_str("{bad json")
            await asking.send_json({"post_type": "message"})
            assert "error" in await asking.receive_json()
            await asking.send_json(onebot_message_payload("pong"))
            reply = await asking.receive_json()
            assert reply["params"]["message"][0]["data"]["text"] == "pong"
            await wait_until(lambda: settled == [True])
            health = await (await http_request(session, "GET", "/health")).json()
            assert (health["request_count"], health["ws_connections"]) == (3, 2)
            with pytest.raises(TimeoutError):
                await other.receive(timeout=0.05)


_QUERY_CANARY   = "QUERY-CANARY-3f9a"
_AGENT_CANARY   = "AGENT-CANARY-3f9a"
_REFERER_CANARY = "REFERER-CANARY-3f9a"
_METHOD_CANARY  = "METHODCANARY"
_CANARY_HEADERS = {
    "User-Agent": _AGENT_CANARY,
    "Referer"   : f"https://example.invalid/?key={_REFERER_CANARY}",
}


async def _send_canary_request(session: ClientSession, port: int, kind: str) -> int:
    """发一次查询串、Referer 和 User-Agent 都带探针串的 ``kind`` 请求，返回响应状态码。"""

    query = f"?token={_QUERY_CANARY}"
    if kind == "websocket":
        ws = await session.ws_connect(f"/ws{query}", headers={**_CANARY_HEADERS, **auth_headers()})
        await ws.close()
        return 101
    if kind == "malformed-request-line":
        # 有一行请求头没有冒号：aiohttp 解析不了这个请求，不做路由直接回 400。
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(
            f"GET /event{query} HTTP/1.1\r\nHost: x\r\nUser-Agent: {_AGENT_CANARY}\r\n"
            "header-without-colon\r\n\r\n".encode()
        )
        await writer.drain()
        status_line = await reader.readline()
        writer.close()
        await writer.wait_closed()
        return int(status_line.split()[1])
    json_body = {"json": onebot_message_payload()}
    method, path, token, extra = {
        "event"         : ("POST", "/event", "test_token", json_body),
        "unauthorized"  : ("POST", "/event", None, json_body),
        "unknown-route" : ("POST", "/missing", "test_token", json_body),
        "malformed-body": (
            "POST",
            "/event",
            "test_token",
            {"data": "{bad json", "headers": {"Content-Type": "application/json"}},
        ),
        "unknown-method": (_METHOD_CANARY, "/health", "test_token", {}),
    }[kind]
    headers  = {**_CANARY_HEADERS, **extra.pop("headers", {})}
    response = await http_request(
        session, method, f"{path}{query}", token=token, headers=headers, **extra
    )
    return response.status


@pytest.mark.parametrize(
    ("kind", "expected_status", "method", "route", "same_request_event"),
    [
        pytest.param("event", 200, "POST", "/event", "probe.handled", id="success"),
        pytest.param("unauthorized", 401, "POST", "/event", None, id="rejected-auth"),
        pytest.param("unknown-route", 404, "POST", None, None, id="unknown-route"),
        pytest.param(
            "malformed-body",
            400,
            "POST",
            "/event",
            "inbound.http.invalid_event",
            id="malformed-body",
        ),
        pytest.param("websocket", 101, "GET", "/ws", None, id="websocket-handshake"),
        pytest.param("malformed-request-line", 400, None, None, None, id="malformed-request"),
        # 解析器认不认这个方法名因实现而异（回 400 或 405），两种都不能把它原样写进日志。
        pytest.param("unknown-method", None, None, None, None, id="unknown-method"),
    ],
)
async def test_access_log_records_only_method_status_route_and_time(
    temp_app_root,
    unused_tcp_port: int,
    logged_lines: LoggedLines,
    kind: str,
    expected_status: int | None,
    method: str | None,
    route: str | None,
    same_request_event: str | None,
):
    # 成功请求的访问记录在 DEBUG：只把 core.channels.onebot.server 放到 DEBUG，其余仍是默认的 INFO。
    logging.getLogger("core.channels.onebot.server").setLevel(logging.DEBUG)

    async def process(_event) -> None:
        probe_log.info(LogEvent("probe.handled"))

    async with inbound_session(temp_app_root, unused_tcp_port, process) as session:
        status = await _send_canary_request(session, unused_tcp_port, kind)

    if expected_status is None:
        assert status >= 400
    else:
        assert status == expected_status
    canaries = (_QUERY_CANARY, _AGENT_CANARY, _REFERER_CANARY, _METHOD_CANARY)
    assert [line for line in logged_lines.lines() if any(c in line for c in canaries)] == []

    access = logged_lines.line_with("inbound.http.access")
    fields = dict(part.split("=", 1) for part in access.group("message").split()[1:])
    assert fields.pop("status") == str(status)
    assert fields.pop("route", None) == route
    if method is not None:
        assert fields["method"] == method
    assert set(fields) == {"method", "elapsed_s"}
    assert access.group("level") == ("WARNING" if status >= 400 else "DEBUG")
    if same_request_event is not None:
        # 访问记录在处理器的作用域退出后才写，仍带这次请求的 id。
        assert access.group("request_id") == logged_lines.request_id_of(same_request_event)
        assert access.group("request_id") != "-"


async def test_broadcast_reaches_every_socket_and_survives_a_cancelled_one(
    temp_app_root, unused_tcp_port, monkeypatch
):
    listen = {"inbound_ws_uri": f"ws://127.0.0.1:{unused_tcp_port}/ws"}
    async with (
        onebot_app(temp_app_root, ignore, listen) as app,
        ClientSession(base_url=f"http://127.0.0.1:{unused_tcp_port}") as session,
        asyncio.timeout(5),
    ):
        inbound = app.channel_manager.adapters["qq"].inbound
        assert await inbound.broadcast(message_action("nobody", user_id=1)) is False
        async with (
            session.ws_connect("/ws", headers=auth_headers()) as first,
            session.ws_connect("/ws", headers=auth_headers()) as second,
        ):
            await wait_until(lambda: len(inbound.sockets) == 2)
            entered  = asyncio.Event()
            original = web.WebSocketResponse.send_str

            async def block(socket, data, *args, **kwargs):
                entered.set()
                await asyncio.Event().wait()

            monkeypatch.setattr(web.WebSocketResponse, "send_str", block)
            interrupted = asyncio.create_task(inbound.broadcast(message_action("first", user_id=1)))
            await entered.wait()
            interrupted.cancel()
            with pytest.raises(ActionCancelledAfterCommit):
                await interrupted
            monkeypatch.setattr(web.WebSocketResponse, "send_str", original)
            assert await inbound.broadcast(message_action("retry", user_id=1)) is True
            for socket in (first, second):
                frame = await socket.receive_json()
                assert frame["params"]["message"][0]["data"]["text"] == "retry"


async def test_second_listener_failure_releases_the_first(temp_app_root, unused_tcp_port_factory):
    http_port, ws_port = unused_tcp_port_factory(), unused_tcp_port_factory()
    occupier = await asyncio.start_server(lambda *_: None, "127.0.0.1", ws_port)
    listen   = {
        "inbound_http_base": f"http://127.0.0.1:{http_port}",
        "inbound_ws_uri"   : f"ws://127.0.0.1:{ws_port}/ws",
    }
    try:
        with pytest.raises(OSError):
            async with onebot_app(temp_app_root, ignore, listen):
                pass
        await _assert_port_free(http_port)
    finally:
        occupier.close()
        await occupier.wait_closed()


async def test_all_entrances_share_capacity_and_recover_after_overload(
    temp_app_root, unused_tcp_port_factory
):
    http_port, ws_port = unused_tcp_port_factory(), unused_tcp_port_factory()
    upstream_started, parallel, release = (asyncio.Event() for _ in range(3))
    order: list[str] = []

    async def process(event):
        label = event.raw_text
        order.append(label)
        if label == "upstream":
            upstream_started.set()
            await release.wait()
        elif label == "parallel":
            parallel.set()
            await release.wait()
        elif label == "failure":
            raise ValueError("合成处理器出错")
        return await echo(event)

    async def peer(request):
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        await socket.send_json(onebot_message_payload("upstream", user_id=1))
        async for frame in socket:
            await socket.send_json({"echo": frame.json()["echo"], "status": "ok", "retcode": 0})
        return socket

    wire = web.Application()
    wire.router.add_get("/", peer)
    async with TestServer(wire) as remote, asyncio.timeout(10):
        channel = {
            "inbound_http_base": f"http://127.0.0.1:{http_port}",
            "inbound_ws_uri"   : f"ws://127.0.0.1:{ws_port}/ws",
            "onebot_ws_uri"    : str(remote.make_url("/").with_scheme("ws")),
        }
        async with (
            onebot_app(
                temp_app_root, process, channel, inbound_workers=2, inbound_queue_size=1
            ) as app,
            ClientSession(base_url=f"http://127.0.0.1:{http_port}") as session,
        ):
            ws = await session.ws_connect(f"ws://127.0.0.1:{ws_port}/ws", headers=auth_headers())
            try:
                await upstream_started.wait()
                await ws.send_json(onebot_message_payload("queued", user_id=1))
                await wait_until(lambda: len(app.channel_manager.waiting) == 1)
                running = asyncio.create_task(
                    post_event(session, onebot_message_payload("parallel", user_id=2))
                )
                await parallel.wait()
                refused = await post_event(session, onebot_message_payload("excess", user_id=3))
                assert refused.status == 503 and order == ["upstream", "parallel"]
                await ws.send_json(onebot_message_payload("excess", user_id=3))
                assert "error" in await ws.receive_json()
                release.set()
                assert (await running).status == 200
                assert (await ws.receive_json())["params"]["user_id"] == 1
                assert order == ["upstream", "parallel", "queued"]
                failed = await post_event(session, onebot_message_payload("failure"))
                assert failed.status == 500
                recovered = await post_event(session, onebot_message_payload("recovered"))
                assert len((await recovered.json())["actions"]) == 1
            finally:
                release.set()
            stopping = asyncio.create_task(app.channel_manager.stop())
            assert (await ws.receive()).type is WSMsgType.CLOSE
            await ws.close()
            await stopping
    for port in (http_port, ws_port):
        await _assert_port_free(port)


async def test_stopping_cancels_stuck_work_and_refuses_new_events(
    temp_app_root, unused_tcp_port, monkeypatch
):
    monkeypatch.setattr("core.app._CHANNEL_STOP_TIMEOUT_SECONDS", 0.05)
    entered, interrupted = asyncio.Event(), asyncio.Event()
    request_ids: list[str] = []
    listen                 = {"inbound_http_base": f"http://127.0.0.1:{unused_tcp_port}"}

    async def process(event):
        request_ids.append(current_request_id())
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            interrupted.set()

    async with (
        onebot_app(temp_app_root, process, listen) as app,
        ClientSession(base_url=f"http://127.0.0.1:{unused_tcp_port}") as session,
        asyncio.timeout(5),
    ):
        pending = asyncio.create_task(post_event(session, onebot_message_payload()))
        await entered.wait()
        stopping = asyncio.create_task(app.channel_manager.stop())
        await asyncio.sleep(0)
        refused = await post_event(session, onebot_message_payload(user_id=2))
        assert refused.status == 503
        await interrupted.wait()
        await stopping
        await asyncio.gather(pending, return_exceptions=True)
    assert len(request_ids) == 1 and request_ids[0]


@pytest.mark.parametrize("token", [None, "  ", 7])
def test_listener_requires_an_inbound_token(token):
    runtime = SimpleNamespace(credentials_valid=True, http_session=None)
    config = {"inbound_http_base": "http://127.0.0.1:18000"}
    with pytest.raises(ValueError, match="inbound_token"):
        Adapter("qq", config, {"inbound_token": token}, runtime)
