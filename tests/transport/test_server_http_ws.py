"""入站服务器鉴权、HTTP 和 WebSocket。"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import ClientError, ClientSession, WSServerHandshakeError, web

from core.app import XiaoQingApp
from core.constants import MAX_MESSAGE_TEXT_LENGTH
from core.delivery import (
    DeliveryReceipt,
    DeliverySegments,
    OneBotActionCancelledAfterCommit,
    attach_receipt,
)
from core.log import LogEvent
from tests.helpers.app_test_support import LoggedLines, app_with_plugin_commands
from tests.helpers.asyncio_tools import wait_until
from tests.helpers.server_test_support import (
    auth_headers,
    http_request,
    make_server,
    onebot_message_payload,
    post_event,
    serving,
)

probe_log = logging.getLogger("plugins.probe")


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize(
    ("token", "expected_status"),
    [
        pytest.param("test_token", 200, id="valid-token"),
        pytest.param("wrong_token", 401, id="wrong-token"),
        pytest.param(None, 401, id="missing-header"),
    ],
)
async def test_server_http_checks_bearer_token(sample_server, token, expected_status):
    async with serving(sample_server) as session:
        response = await http_request(session, "GET", "/health", token=token)

    assert response.status == expected_status


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize(
    ("method", "path"),
    [
        pytest.param("GET", "/health", id="health"),
        pytest.param("GET", "/metrics", id="metrics"),
        pytest.param("POST", "/event", id="event"),
    ],
)
async def test_server_http_endpoints_return_401_without_auth(sample_server, method, path):
    async with serving(sample_server) as session:
        response = await http_request(session, method, path, token=None)

    assert response.status == 401


@pytest.mark.asyncio
@pytest.mark.integration
async def test_server_post_event_invalid_json(sample_server):
    async with serving(sample_server) as session:
        response = await http_request(
            session,
            "POST",
            "/event",
            headers = {"Content-Type": "application/json"},
            data    = "{bad json",
        )

    assert response.status == 400


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize("content_type", ["text/plain", "", "multipart/form-data"])
async def test_server_post_event_rejects_non_json_content_type(unused_tcp_port, content_type):
    handler = AsyncMock(return_value=[])
    server = make_server(handler, unused_tcp_port)
    async with serving(server) as session:
        response = await http_request(
            session,
            "POST",
            "/event",
            headers = {"Content-Type": content_type},
            data    = json.dumps(onebot_message_payload()),
        )

    assert response.status == 415
    handler.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_server_post_event_success(sample_server):
    async with serving(sample_server) as session:
        response = await post_event(session, onebot_message_payload())

    assert response.status == 200
    assert await response.json() == {"actions": [{"action": "test", "params": {}}]}


def _receipt_action_handler(events: list[str]):
    """返回一个动作带投递回执的处理器；回执的三个回调把各自的名字记进 ``events``。

    处理器记一行 ``probe.handled``，回执结算时记一行 ``probe.settled``。
    """

    def settle(outcome: str):
        def record() -> None:
            events.append(outcome)
            probe_log.info(LogEvent("probe.settled", outcome=outcome))

        return record

    receipt = DeliveryReceipt(
        expected_actions = 1,
        commit           = settle("commit"),
        rollback         = settle("rollback"),
        unknown          = settle("unknown"),
    )

    async def handler(_event: dict[str, Any]) -> list[dict[str, Any]]:
        probe_log.info(LogEvent("probe.handled"))
        return [
            attach_receipt(
                {"action": "send_private_msg", "params": {"user_id": 1, "message": []}},
                receipt,
            )
        ]

    return handler, receipt


@pytest.mark.asyncio
@pytest.mark.integration
async def test_http_action_receipt_commits_only_after_response_write_eof(
    unused_tcp_port,
    monkeypatch,
    logged_lines: LoggedLines,
):
    events: list[str] = []
    handler, _ = _receipt_action_handler(events)
    real_write_eof = web.Response.write_eof

    # aiohttp 的写边界：只记录 write_eof 发生的时刻，然后照常写完。
    async def recording_write_eof(self, *args, **kwargs):
        events.append("write_eof")
        return await real_write_eof(self, *args, **kwargs)

    monkeypatch.setattr(web.Response, "write_eof", recording_write_eof)
    async with serving(make_server(handler, unused_tcp_port)) as session:
        response = await post_event(session, onebot_message_payload())

    assert response.status == 200
    assert await response.json() == {
        "actions": [{"action": "send_private_msg", "params": {"user_id": 1, "message": []}}]
    }
    # aiohttp 在处理器返回后会再调一次 write_eof（已写完，不做事），所以只看前两项的先后。
    assert events[:2] == ["write_eof", "commit"]
    assert "rollback" not in events

    handled_id = logged_lines.request_id_of("probe.handled")
    assert logged_lines.request_id_of("probe.settled") == handled_id != "-"


@pytest.mark.asyncio
@pytest.mark.parametrize(("stage", "expected"), [("prepare", "failed"), ("write_eof", "unknown")])
async def test_cancel_inbound_http_reply_at_body_handoff(monkeypatch, stage, expected):
    from core.server import _finalize_http_action_response

    started = asyncio.Event()
    results = []

    async def pause(*args):
        started.set()
        await asyncio.Event().wait()

    response = AsyncMock()
    getattr(response, stage).side_effect = pause
    monkeypatch.setattr(web, "json_response", lambda *args, **kwargs: response)
    receipt = DeliveryReceipt(
        expected_actions = 1,
        commit           = lambda: results.append("confirmed"),
        rollback         = lambda: results.append("failed"),
        unknown          = lambda: results.append("unknown"),
    )
    task = asyncio.create_task(
        _finalize_http_action_response(Mock(), [attach_receipt({}, receipt)])
    )
    await asyncio.wait_for(started.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert results == [expected]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_http_action_receipt_rolls_back_when_response_write_fails(
    unused_tcp_port,
    monkeypatch,
    logged_lines: LoggedLines,
):
    events: list[str] = []
    handler, receipt = _receipt_action_handler(events)

    # 客户端在响应写完前断开：aiohttp 的 write_eof 抛出连接重置。
    async def broken_write_eof(self, *args, **kwargs):
        events.append("write_eof")
        raise ConnectionResetError("client disconnected")

    monkeypatch.setattr(web.Response, "write_eof", broken_write_eof)
    async with serving(make_server(handler, unused_tcp_port)) as session:
        with pytest.raises(ClientError):
            await post_event(session, onebot_message_payload())
        await wait_until(lambda: receipt.resolved)

    # aiohttp 处理写失败时还会再写一次错误响应（同样失败），所以只看前两项的先后。
    assert events[:2] == ["write_eof", "rollback"]
    assert "commit" not in events

    handled_id = logged_lines.request_id_of("probe.handled")
    assert logged_lines.request_id_of("probe.settled") == handled_id != "-"


@pytest.mark.asyncio
@pytest.mark.integration
async def test_server_post_event_normalizes_raw_message_only_payload(unused_tcp_port):
    """HTTP raw_message-only events reach handlers as text segments."""
    received: list[dict[str, Any]] = []

    async def handler(payload: dict[str, Any]) -> list[dict[str, Any]]:
        received.append(payload)
        return []

    payload = onebot_message_payload("/help")
    payload.pop("message")
    async with serving(make_server(handler, unused_tcp_port)) as session:
        response = await post_event(session, payload)

    assert response.status == 200
    assert received[0]["_source"] == "inbound_http"
    assert received[0]["message"] == [{"type": "text", "data": {"text": "/help"}}]


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize(
    "message",
    [
        [{"type": "text", "data": "truthy"}],
        '[{"type":"text","data":"truthy"}]',
    ],
)
async def test_server_post_event_rejects_malformed_message_segments_before_dispatch(
    unused_tcp_port,
    message,
):
    handler = AsyncMock(return_value=[])
    payload            = onebot_message_payload()
    payload["message"] = message
    async with serving(make_server(handler, unused_tcp_port)) as session:
        response = await post_event(session, payload)

    assert response.status == 400
    assert "Invalid message payload" in await response.text()
    handler.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.integration
async def test_server_ws_handler_unauthorized(sample_server):
    async with serving(sample_server) as session:
        with pytest.raises(WSServerHandshakeError) as exc_info:
            await session.ws_connect("/ws")

    assert exc_info.value.status == 401


@pytest.mark.asyncio
@pytest.mark.integration
async def test_server_ws_handler_counts_invalid_json_frame(sample_server):
    async with serving(sample_server) as session:
        ws = await session.ws_connect("/ws", headers=auth_headers())
        await wait_until(lambda: sample_server.active_ws_connections() == 1)
        await ws.send_str("{bad json")
        await ws.close()
        # 服务器按顺序处理完这个连接上的帧，连接计数回到 0 时坏帧一定已经处理过。
        await wait_until(lambda: sample_server.active_ws_connections() == 0)
        response = await http_request(session, "GET", "/health")
        health   = await response.json()
    assert health["ws_connections"] == 0
    assert health["request_count"] == 1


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


@pytest.mark.asyncio
@pytest.mark.integration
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
            "inbound.http.invalid_json",
            id="malformed-body",
        ),
        pytest.param("websocket", 101, "GET", "/ws", None, id="websocket-handshake"),
        pytest.param("malformed-request-line", 400, None, None, None, id="malformed-request"),
        # 解析器认不认这个方法名因实现而异（回 400 或 405），两种都不能把它原样写进日志。
        pytest.param("unknown-method", None, None, None, None, id="unknown-method"),
    ],
)
async def test_access_log_records_only_method_status_route_and_time(
    unused_tcp_port: int,
    logged_lines: LoggedLines,
    kind: str,
    expected_status: int | None,
    method: str | None,
    route: str | None,
    same_request_event: str | None,
):
    # 成功请求的访问记录在 DEBUG：只把 core.server 放到 DEBUG，其余仍是默认的 INFO。
    logging.getLogger("core.server").setLevel(logging.DEBUG)

    async def handler(_event: dict[str, Any]) -> list[dict[str, Any]]:
        probe_log.info(LogEvent("probe.handled"))
        return []

    async with serving(make_server(handler, unused_tcp_port)) as session:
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


def _http_reply_app(temp_app_root: Path, reply, sent: bool) -> tuple[XiaoQingApp, SimpleNamespace]:
    """真实的应用：命令 `/echo` 回 `reply`；OneBot HTTP 发送器（边界）对每个动作返回 `sent`。"""

    async def echo(request, context):
        return reply

    app    = app_with_plugin_commands(temp_app_root, "echo", echo)
    sender = SimpleNamespace(
        http_base           = "http://127.0.0.1:1",
        credentials_trusted = True,
        send_action=AsyncMock(return_value=sent),
    )
    app.http_sender = sender
    return app, sender


def _standard_http_echo_event() -> dict[str, Any]:
    return {
        "post_type"            : "message",
        "message_type"         : "private",
        "user_id"              : 12345,
        "message"              : "/echo",
        "_source"              : "inbound_http",
        "_http_action_delivery": True,
    }


@pytest.mark.asyncio
async def test_http_standard_mode_executes_actions_before_returning(temp_app_root: Path):
    image = {"type": "image", "data": {"file": "review.png"}}
    reply = [{"type": "text", "data": {"text": "A" * (MAX_MESSAGE_TEXT_LENGTH + 17)}}, image]
    app, sender = _http_reply_app(temp_app_root, reply, sent=True)

    result = await app._handle_inbound_event(_standard_http_echo_event())

    assert result == []
    assert sender.send_action.await_count == 2
    posted = [call.args[0]["params"]["message"] for call in sender.send_action.await_args_list]
    assert posted[-1][-1] == image


@pytest.mark.asyncio
async def test_http_failure_rolls_back_unattempted_reply_receipts(temp_app_root: Path):
    """前一段回复投递失败后，后面还没发的片段不再发送，这条回复的业务预留回滚。"""
    callbacks = []
    receipt   = DeliveryReceipt(
        expected_actions = 1,
        commit           = lambda: callbacks.append("commit"),
        rollback         = lambda: callbacks.append("rollback"),
        unknown          = lambda: callbacks.append("unknown"),
    )
    reply = DeliverySegments(
        [{"type": "text", "data": {"text": "A" * (MAX_MESSAGE_TEXT_LENGTH + 17)}}],
        receipt,
    )
    app, sender = _http_reply_app(temp_app_root, reply, sent=False)

    with pytest.raises(RuntimeError, match="not acknowledged"):
        await app._handle_inbound_event(_standard_http_echo_event())

    assert sender.send_action.await_count == 1
    assert callbacks == ["rollback"]
    assert receipt.resolved is True


@pytest.mark.asyncio
async def test_live_broadcast_cancellation_after_handoff_can_be_retried(sample_server, monkeypatch):
    async with serving(sample_server) as session, asyncio.timeout(5):
        async with session.ws_connect("/ws", headers=auth_headers()) as receiver:
            await wait_until(lambda: sample_server.active_ws_connections() == 1)
            entered  = asyncio.Event()
            original = web.WebSocketResponse.send_str

            async def block_first(socket, data, *args, **kwargs):
                if not entered.is_set():
                    entered.set()
                    await asyncio.Future()
                await original(socket, data, *args, **kwargs)

            monkeypatch.setattr(web.WebSocketResponse, "send_str", block_first)
            interrupted = asyncio.create_task(sample_server.broadcast({"action": "first"}))
            await entered.wait()
            interrupted.cancel()
            with pytest.raises(OneBotActionCancelledAfterCommit) as error:
                await interrupted
            assert error.value.delivered is None
            retried = await sample_server.broadcast({"action": "retry"})
            assert retried.delivered and (await receiver.receive_json())["action"] == "retry"
