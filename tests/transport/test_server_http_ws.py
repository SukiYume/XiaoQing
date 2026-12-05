"""入站服务器鉴权、HTTP 和 WebSocket。"""

from __future__ import annotations

import asyncio
import json
import logging
import tomllib
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import ClientError, ClientSession, WSServerHandshakeError, web

from core.app import XiaoQingApp
from core.constants import MAX_MESSAGE_TEXT_LENGTH
from core.delivery import DeliveryReceipt, DeliverySegments, attach_receipt
from core.log import LogEvent
from core.server import BroadcastResult
from tests.helpers.app_test_support import LoggedLines, app_with_plugin_commands
from tests.helpers.asyncio_tools import wait_until
from tests.helpers.paths import REPOSITORY_ROOT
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
async def test_server_rejects_every_request_once_the_token_is_cleared(unused_tcp_port):
    """令牌被清空后服务器对一切请求闭锁，处理器不会被调用。"""

    handler = AsyncMock(return_value=[])
    server = make_server(handler, unused_tcp_port)
    async with serving(server) as session:
        server.update_token("")

        health = await http_request(session, "GET", "/health", token="anything")
        event = await post_event(session, onebot_message_payload(), token="anything")
        no_header_event = await post_event(session, onebot_message_payload(), token=None)
        with pytest.raises(WSServerHandshakeError) as exc_info:
            await session.ws_connect("/ws", headers=auth_headers("anything"))

    assert (health.status, event.status, no_header_event.status) == (401, 401, 401)
    assert exc_info.value.status == 401
    handler.assert_not_awaited()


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
async def test_server_health_authorized(sample_server):
    async with serving(sample_server) as session:
        response = await http_request(session, "GET", "/health")

    assert response.status == 200
    data = response.json()
    assert data["status"] == "ok"
    with (REPOSITORY_ROOT / "pyproject.toml").open("rb") as stream:
        assert data["version"] == tomllib.load(stream)["project"]["version"]
    assert data["uptime_seconds"] >= 0
    assert data["uptime_human"]


@pytest.mark.asyncio
@pytest.mark.integration
async def test_server_metrics_not_configured(sample_server):
    async with serving(sample_server) as session:
        response = await http_request(session, "GET", "/metrics")

    assert response.status == 501
    assert response.json() == {"error": "Metrics not configured"}


@pytest.mark.asyncio
@pytest.mark.integration
async def test_server_metrics_provider_error(sample_server):
    sample_server.set_status_providers(metrics=Mock(side_effect=Exception("Test error")))

    async with serving(sample_server) as session:
        response = await http_request(session, "GET", "/metrics")

    assert response.status == 500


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
@pytest.mark.parametrize(
    "content_type",
    ["application/json; charset=utf-8", "application/problem+json"],
)
async def test_server_post_event_accepts_json_media_types(sample_server, content_type):
    async with serving(sample_server) as session:
        response = await http_request(
            session,
            "POST",
            "/event",
            headers = {"Content-Type": content_type},
            data    = json.dumps(onebot_message_payload()),
        )

    assert response.status == 200


@pytest.mark.asyncio
@pytest.mark.integration
async def test_server_post_event_success(sample_server):
    async with serving(sample_server) as session:
        response = await post_event(session, onebot_message_payload())

    assert response.status == 200
    assert response.json() == {"actions": [{"action": "test", "params": {}}]}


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
    handler, receipt = _receipt_action_handler(events)
    real_write_eof = web.Response.write_eof

    # aiohttp 的写边界：只记录 write_eof 发生的时刻，然后照常写完。
    async def recording_write_eof(self, *args, **kwargs):
        events.append("write_eof")
        return await real_write_eof(self, *args, **kwargs)

    monkeypatch.setattr(web.Response, "write_eof", recording_write_eof)
    async with serving(make_server(handler, unused_tcp_port)) as session:
        response = await post_event(session, onebot_message_payload())

    assert response.status == 200
    assert response.json() == {
        "actions": [{"action": "send_private_msg", "params": {"user_id": 1, "message": []}}]
    }
    # aiohttp 在处理器返回后会再调一次 write_eof（已写完，不做事），所以只看前两项的先后。
    assert events[:2] == ["write_eof", "commit"]
    assert "rollback" not in events
    assert receipt.committed is True
    handled_id = logged_lines.request_id_of("probe.handled")
    assert logged_lines.request_id_of("probe.settled") == handled_id != "-"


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
    assert receipt.committed is False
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
async def test_server_post_event_rejects_non_object_payload(sample_server):
    async with serving(sample_server) as session:
        response = await post_event(session, ["not", "an", "object"])

    assert response.status == 400
    assert "Payload must be a JSON object" in response.text


@pytest.mark.asyncio
@pytest.mark.integration
async def test_server_post_event_rejects_missing_post_type(sample_server):
    async with serving(sample_server) as session:
        response = await post_event(session, {"message": "/help", "user_id": 10001})

    assert response.status == 400
    assert "post_type" in response.text


@pytest.mark.asyncio
@pytest.mark.integration
async def test_server_post_event_rejects_message_without_user_id(sample_server):
    payload = onebot_message_payload()
    payload.pop("user_id")
    async with serving(sample_server) as session:
        response = await post_event(session, payload)

    assert response.status == 400
    assert "user_id" in response.text


@pytest.mark.asyncio
@pytest.mark.integration
async def test_server_post_event_rejects_message_without_message_body(sample_server):
    payload = onebot_message_payload()
    payload.pop("message")
    payload.pop("raw_message")
    async with serving(sample_server) as session:
        response = await post_event(session, payload)

    assert response.status == 400
    assert "message" in response.text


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
    assert "Invalid message payload" in response.text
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
async def test_server_ws_handler_disabled(mock_handler, unused_tcp_port):
    """WebSocket 关闭时服务器不提供 /ws。"""
    server = make_server(mock_handler, unused_tcp_port, enable_ws=False)
    async with serving(server) as session:
        with pytest.raises(WSServerHandshakeError) as exc_info:
            await session.ws_connect("/ws", headers=auth_headers())

    assert exc_info.value.status == 404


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
        health = (await http_request(session, "GET", "/health")).json()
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


@pytest.mark.asyncio
@pytest.mark.unit
async def test_server_broadcast_no_sockets(sample_server):
    result = await sample_server.broadcast({"action": "test"})

    assert result == BroadcastResult()
    assert result.delivered is False
    assert bool(result) is False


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
async def test_http_standard_mode_exposes_delivery_failure(temp_app_root: Path):
    reply = [{"type": "text", "data": {"text": "hello"}}]
    app, sender = _http_reply_app(temp_app_root, reply, sent=False)

    with pytest.raises(RuntimeError, match="not acknowledged"):
        await app._handle_inbound_event(_standard_http_echo_event())

    sender.send_action.assert_awaited_once()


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
    assert receipt.committed is False
