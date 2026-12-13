"""事件处理和消息投递。"""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer

from core.app import XiaoQingApp
from core.app.delivery import AppDeliveryMixin
from core.channels.generic.adapter import Adapter as BridgeAdapter
from core.channels.onebot.adapter import Adapter
from core.channels.onebot.codec import decode_event
from core.channels.onebot.transport import OneBotActionOutcomeUnknown, OneBotHttpSender
from core.sdk.delivery import (
    ActionCollector,
    DeliveryReceipt,
    current_action_sink,
    send_with_receipt,
)
from core.sdk.plugin_base import send_sensitive_private
from core.shared.constants import MAX_MESSAGE_TEXT_LENGTH
from tests.helpers.app_test_support import (
    attach_test_channel,
    command_declaration,
    load_test_plugin,
    load_text_command_plugin,
)
from tests.helpers.assertions import logged_events, message_action, message_event
from tests.helpers.asyncio_tools import wait_until
from tests.helpers.plugin_manager_test_support import PROBE
from tests.helpers.server_test_support import make_ws_client

# 命令回一段超长文字加一张图；和测试里的 ``original_text``、``image_segment`` 逐字相同。
LONG_REPLY_SOURCE = """
from core.shared.constants import MAX_MESSAGE_TEXT_LENGTH

async def handle(request, _context):
    return [
        {"type": "text", "data": {"text": "A" * (MAX_MESSAGE_TEXT_LENGTH + 17)}},
        {"type": "image", "data": {"file": "test.png"}},
    ]
"""

# 聊天插件的闲聊入口：回一条超长文字，回执的提交回调记下它收到的每条消息 ID。
SMALLTALK_SOURCE = """
from core.shared.constants import MAX_MESSAGE_TEXT_LENGTH
from core.sdk.delivery import DeliveryReceipt, DeliverySegments
from tests.helpers.plugin_manager_test_support import PROBE

async def handle_smalltalk(request, _context):
    committed = PROBE.log("committed")

    def commit() -> None:
        committed.append(receipt.message_ids)

    receipt = DeliveryReceipt(
        expected_actions = 1,
        commit           = commit,
        rollback         = lambda: committed.append("rollback"),
        unknown          = lambda: committed.append("unknown"),
    )
    long_text = "长" * (MAX_MESSAGE_TEXT_LENGTH + 10)
    return DeliverySegments([{"type": "text", "data": {"text": long_text}}], receipt)
"""


def _echo_event(**overrides: Any) -> dict[str, Any]:
    """一条会触发 ``/echo`` 的私聊消息事件。"""

    return {
        "post_type"   : "message",
        "message_type": "private",
        "user_id"     : 12345,
        "message"     : "/echo",
        **overrides,
    }


@pytest.mark.unit
async def test_inbound_event_uses_same_long_message_splitter_as_active_delivery(app):
    adapter       = attach_test_channel(app)
    image_segment = {"type": "image", "data": {"file": "test.png"}}
    original_text = "A" * (MAX_MESSAGE_TEXT_LENGTH + 17)
    await load_test_plugin(app, "echo", LONG_REPLY_SOURCE, commands=[command_declaration("echo")])

    actions = await adapter._handle_inbound_event(_echo_event())

    assert len(actions) == 2
    messages = [action["params"]["message"] for action in actions]
    assert all(
        sum(len(seg["data"]["text"]) for seg in message if seg.get("type") == "text")
        <= MAX_MESSAGE_TEXT_LENGTH
        for message in messages
    )
    flattened = [segment for message in messages for segment in message]
    assert (
        "".join(segment["data"]["text"] for segment in flattened if segment.get("type") == "text")
        == original_text
    )
    assert [segment for segment in flattened if segment.get("type") == "image"] == [image_segment]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("kind", "sent", "recipient"),
    [
        ("group", "send_group_msg", {"group_id": 67890}),
        ("private", "send_private_msg", {"user_id": 12345}),
    ],
)
async def test_app_handle_upstream_event(app, kind, sent, recipient):
    """回复去向按 message_type 定，私聊报文里附带的群号不影响。"""

    adapter = attach_test_channel(app)

    # Mock ws_client
    adapter.ws_client = MagicMock()
    adapter.ws_client.connected = Mock(return_value=True)
    adapter.ws_client.send_action = AsyncMock()
    await load_text_command_plugin(app)

    event = {
        "post_type"   : "message",
        "message_type": kind,
        "user_id"     : 12345,
        "group_id"    : 67890,
        "message"     : "/echo",
    }

    await app.channel_manager.dispatch_admitted(decode_event(event, "qq"))
    adapter.ws_client.send_action.assert_awaited_once()
    action = adapter.ws_client.send_action.await_args.args[0]
    assert action["action"] == sent
    assert {k: v for k, v in action["params"].items() if k != "message"} == recipient


@pytest.mark.parametrize("first", [True, False, None])
async def test_retry_does_not_run_command_twice(app, first):
    attach_test_channel(app)
    received = await load_text_command_plugin(app)
    send = app.channel_manager.send = AsyncMock(side_effect=[first, True])

    async def submit(identifier):
        event = message_event(_echo_event(self_id=10000, message_id=identifier))
        return await app.channel_manager.dispatch_admitted(event, require_ack=True)

    if first is True:
        await submit(99)
    else:
        with pytest.raises(RuntimeError):
            await submit(99)
    if first is None:
        with pytest.raises(RuntimeError):
            await submit("99")
    else:
        await submit("99")
    assert len(received) == 1
    assert send.await_count == (2 if first is False else 1)


@pytest.mark.unit
async def test_app_dedupe_key_includes_group_and_user_scope(app):
    adapter  = attach_test_channel(app)
    received = await load_text_command_plugin(app)
    base     = {
        "post_type"   : "message",
        "message_type": "group",
        "self_id"     : 10000,
        "user_id"     : 1,
        "group_id"    : 10,
        "message_id"  : 99,
        "message"     : "/echo",
    }

    await adapter._handle_inbound_event(base)
    await adapter._handle_inbound_event({**base, "group_id": 20})
    await adapter._handle_inbound_event({**base, "user_id": 2})
    await adapter._handle_inbound_event(dict(base))

    assert len(received) == 3


async def test_dedupe_capacity_releases_oldest_event(temp_app_root, monkeypatch):
    monkeypatch.setattr("core.channels.registry.MAX_INBOUND_EVENT_DEDUP_KEYS", 2)
    app = XiaoQingApp(temp_app_root)
    attach_test_channel(app)
    app.channel_manager.send = AsyncMock(return_value=True)
    received = await load_text_command_plugin(app)
    for message_id, count in [(1, 1), (2, 2), (3, 3), (3, 3), (1, 4)]:
        await app.channel_manager.dispatch_admitted(
            message_event(_echo_event(message_id=message_id))
        )
        assert len(received) == count


@pytest.mark.parametrize(
    ("clients", "result", "http_available", "use_http", "expected"),
    [
        pytest.param(False, False, True, True, True, id="no-clients"),
        pytest.param(True, False, True, True, True, id="none-delivered"),
        pytest.param(True, True, True, False, True, id="delivered"),
        pytest.param(True, None, True, False, None, id="unknown"),
        pytest.param(
            True, ConnectionError("broadcast failed"), True, True, True, id="transport-error"
        ),
        pytest.param(True, False, False, False, False, id="no-fallback"),
    ],
)
async def test_broadcast_outcome_controls_http_fallback(
    app, clients, result, http_available, use_http, expected
):
    adapter   = attach_test_channel(app)
    broadcast = (
        AsyncMock(side_effect=result)
        if isinstance(result, Exception)
        else AsyncMock(return_value=result)
    )
    send = AsyncMock(return_value=True)
    adapter.inbound_manager = SimpleNamespace(
        has_active_ws_clients=lambda: clients, broadcast=broadcast
    )
    adapter.http_sender = SimpleNamespace(send_action=send) if http_available else None
    action = {"action": "send_group_msg", "params": {"group_id": 1, "message": []}}
    assert await adapter.send_action(message_action([], group_id=1)) is expected
    assert broadcast.await_count == int(clients)
    assert send.await_count == int(use_http)
    if use_http:
        send.assert_awaited_once_with(action)


@pytest.mark.unit
@pytest.mark.parametrize("operation", ["send", "request"])
async def test_committed_ws_action_with_unknown_outcome_never_reaches_other_transports(
    app, operation
):
    adapter = attach_test_channel(app)
    ws = AsyncMock(side_effect=OneBotActionOutcomeUnknown("send_group_msg"))
    http = AsyncMock(return_value={"status": "ok", "retcode": 0})
    adapter.ws_client = SimpleNamespace(connected=lambda: True, send_action=ws, request_action=ws)
    adapter.inbound_manager = SimpleNamespace(
        has_active_ws_clients=lambda: True, broadcast=AsyncMock()
    )
    adapter.http_sender = SimpleNamespace(send_action=http, request_action=http)
    action = {"action": "send_group_msg", "params": {"group_id": 1, "message": []}}

    if operation == "send":
        assert await adapter.send_action(message_action([], group_id=1)) is None
    else:
        assert await adapter.request_raw(action["action"], action["params"]) is None

    ws.assert_awaited_once_with(action)
    adapter.inbound_manager.broadcast.assert_not_awaited()
    http.assert_not_awaited()


@pytest.mark.unit
async def test_app_wait_ws_follows_a_client_rotation(app):
    adapter = attach_test_channel(app)
    old_send = AsyncMock(return_value=True)
    new_send = AsyncMock(return_value=True)
    adapter.ws_client = SimpleNamespace(connected=lambda: False, send_action=old_send)
    action = {"action": "send_group_msg", "params": {"group_id": 1, "message": []}}

    sending = asyncio.create_task(adapter._send_onebot_wire(action, wait_ws_seconds=0.3))
    await asyncio.sleep(0.03)
    adapter.ws_client = SimpleNamespace(connected=lambda: True, send_action=new_send)

    assert await sending is True
    old_send.assert_not_awaited()
    new_send.assert_awaited_once_with(action)


@pytest.mark.unit
async def test_app_send_action_propagates_onebot_business_rejection(app, temp_app_root):
    """Plugin callers can distinguish an acknowledged send from a OneBot rejection."""
    adapter = attach_test_channel(app)
    adapter.http_sender = SimpleNamespace(send_action=AsyncMock(return_value=False))

    action = message_action([], group_id=1)
    context = app.plugin_context.build("test", temp_app_root, temp_app_root, {})
    assert await context.send_action(action) is False
    assert adapter.http_sender.send_action.await_count == 1
    sent = adapter.http_sender.send_action.await_args.args[0]
    assert sent["action"] == "send_group_msg"
    assert sent["params"]["group_id"] == 1


async def test_captured_receipt_waits_for_transport_failure():
    callbacks = []
    sink      = ActionCollector("qq")

    receipt = DeliveryReceipt(
        expected_actions = 1,
        commit           = lambda: callbacks.append("commit"),
        rollback         = lambda: callbacks.append("rollback"),
        unknown          = lambda: callbacks.append("unknown"),
    )
    token = current_action_sink.set(sink)
    try:
        await send_with_receipt(
            AppDeliveryMixin()._send_action, message_action("review", user_id=1), receipt
        )
    finally:
        current_action_sink.reset(token)
    assert len(sink.actions) == 1
    assert callbacks == []
    await receipt.record(False)
    assert callbacks == ["rollback"]


async def test_receipt_helper_does_not_count_core_partial_success_twice(temp_app_root):
    callbacks = []
    app       = XiaoQingApp(temp_app_root)
    adapter   = attach_test_channel(app)
    adapter.http_sender = SimpleNamespace(send_action=AsyncMock(return_value=True))
    receipt = DeliveryReceipt(
        expected_actions = 2,
        commit           = lambda: callbacks.append("commit"),
        rollback         = lambda: None,
        unknown          = lambda: None,
    )
    action = message_action("review", user_id=1)
    await send_with_receipt(app._send_action, action, receipt)
    assert callbacks == []
    await send_with_receipt(app._send_action, action, receipt)
    assert callbacks == ["commit"]


@pytest.mark.unit
async def test_reply_commit_sees_every_message_id_of_a_split_reply(temp_app_root):
    """长回复被拆成几条发出：提交回调拿到每一条的消息 ID，插件据此把记录和真实消息对上。

    走真实的分发、拆分与发送链路，只把 OneBot 连接换成会回传消息 ID 的假连接；不依赖来源
    标记，命令入口（如 ``/xc <内容>``）返回的回复同样适用。
    """
    import json

    from core.channels.onebot.codec import ACTION_RESULT_MESSAGE_ID_KEY

    config_path = temp_app_root / "config" / "config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["plugins"] = {"smalltalk_provider": "xiaoqing_chat"}
    config_path.write_text(json.dumps(config), encoding="utf-8")
    app       = XiaoQingApp(temp_app_root)
    adapter   = attach_test_channel(app)
    committed = PROBE.log("committed")
    await load_test_plugin(app, "xiaoqing_chat", SMALLTALK_SOURCE)
    next_id = iter((4242, 4243))

    async def send(action):
        action[ACTION_RESULT_MESSAGE_ID_KEY] = next(next_id)
        return True

    adapter.ws_client = MagicMock()
    adapter.ws_client.connected = Mock(return_value=True)
    adapter.ws_client.send_action = AsyncMock(side_effect=send)

    await app.channel_manager.dispatch_admitted(
        message_event(
            {
                "post_type"   : "message",
                "message_type": "private",
                "sub_type"    : "friend",
                "user_id"     : 12345,
                "self_id"     : 11111,
                "message_id"  : 7,
                "message"     : "在吗",
                "raw_message" : "在吗",
            }
        )
    )

    assert adapter.ws_client.send_action.await_count == 2
    assert committed == [(4242, 4243)]


@pytest.mark.parametrize(
    ("results", "sent", "outcome"),
    [
        ([False], 1, False),
        ([None, True, True], 3, None),
        ([True, False, True], 3, None),
    ],
)
async def test_split_reply_keeps_going_unless_its_first_chunk_is_rejected(
    app, monkeypatch, results, sent, outcome
):
    adapter = attach_test_channel(app)
    deliver = AsyncMock(side_effect=results)
    monkeypatch.setattr(adapter, "send_action", deliver)
    settled: list[bool | None] = []
    long_text                  = "x" * (2 * MAX_MESSAGE_TEXT_LENGTH + 17)
    action = message_action([{"type": "text", "data": {"text": long_text}}], group_id=1)
    action.receipt = DeliveryReceipt(
        expected_actions = 1,
        commit           = lambda: settled.append(True),
        rollback         = lambda: settled.append(False),
        unknown          = lambda: settled.append(None),
    )

    assert await app._send_action(action) is outcome
    assert deliver.await_count == sent
    assert settled == [outcome]


async def test_cancel_after_a_delivered_chunk_settles_the_split_reply_as_unknown(app, monkeypatch):
    """首段已送达、在下一段之前的间隔里取消：整份回执记为未知，不能回滚业务预留。"""

    adapter              = attach_test_channel(app)
    callbacks: list[str] = []
    receipt              = DeliveryReceipt(
        expected_actions = 1,
        commit           = lambda: callbacks.append("commit"),
        rollback         = lambda: callbacks.append("rollback"),
        unknown          = lambda: callbacks.append("unknown"),
    )
    first_sent = asyncio.Event()

    async def deliver(_action, wait_ws_seconds: float = 0.0):
        first_sent.set()
        return True

    monkeypatch.setattr(adapter, "send_action", deliver)
    # 拆分间隔拉长，取消正好落在第一段确认之后、第二段发送之前。
    monkeypatch.setattr("core.app.delivery.MESSAGE_SPLIT_DELAY", 30.0)
    action = message_action([{"type": "text", "data": {"text": "x" * 10000}}], group_id=1)
    action.receipt = receipt
    sending        = asyncio.create_task(app._send_action(action))
    await asyncio.wait_for(first_sent.wait(), 5)
    await asyncio.sleep(0)
    sending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(sending, 5)

    assert callbacks == ["unknown"]


@pytest.mark.parametrize(
    ("transport", "expected"),
    [
        ("http", "unknown"),
        ("ws", "unknown"),
        ("ws_ok", "confirmed"),
        ("ws_reject", "failed"),
        ("broadcast", "unknown"),
        ("broadcast_partial", "confirmed"),
    ],
)
async def test_cancelled_action_settles_known_transport_result(
    temp_app_root, monkeypatch, sample_server, transport, expected
):
    started  = asyncio.Event()
    outcomes = []

    async def blocked(*args, **kwargs):
        started.set()
        await asyncio.Event().wait()

    app     = XiaoQingApp(temp_app_root)
    adapter = attach_test_channel(app)
    if transport == "http":
        monkeypatch.setattr("core.channels.onebot.transport.aiohttp_request_bounded", blocked)
        adapter.http_sender = OneBotHttpSender("http://example.invalid", "", MagicMock())
    elif transport.startswith("ws"):
        client = make_ws_client()
        socket = AsyncMock()

        async def send(frame):
            if transport != "ws":
                accepted = transport == "ws_ok"
                client._resolve_action_response(
                    {
                        "echo"   : json.loads(frame)["echo"],
                        "status" : "ok" if accepted else "failed",
                        "retcode": 0 if accepted else 1,
                        "data"   : {"message_id": 9},
                    },
                    ws=socket,
                )
            await blocked()

        socket.send.side_effect = send
        client._ws              = socket
        adapter.ws_client       = client
    else:
        peer                      = AsyncMock()
        peer.send_str.side_effect = blocked
        sample_server._active_sockets.add(peer)
        if transport == "broadcast_partial":
            sample_server._active_sockets.add(AsyncMock())
        adapter.inbound_manager = SimpleNamespace(
            has_active_ws_clients=lambda: True, broadcast=sample_server.broadcast
        )
    receipt = DeliveryReceipt(
        expected_actions = 1,
        commit           = lambda: outcomes.append("confirmed"),
        rollback         = lambda: outcomes.append("failed"),
        unknown          = lambda: outcomes.append("unknown"),
    )
    action = message_action("sample", user_id=5, receipt=receipt)
    task = asyncio.create_task(app._send_action(action))
    try:
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert outcomes == [expected]
        if transport == "ws_ok":
            assert [str(value) for value in receipt.message_ids] == ["9"]
    finally:
        adapter.inbound_manager = None
        await app.stop()


_CODE = "XQ-LOGIN-7F3K9Q"


def _adapter() -> Adapter:
    return Adapter("qq", {}, {}, SimpleNamespace(credentials_valid=True))


def _message() -> list[dict[str, Any]]:
    return [{"type": "text", "data": {"text": f"登录 Code：{_CODE}"}}]


def _assert_sent_without_the_code(caplog: pytest.LogCaptureFixture) -> None:
    """传输层记了发送成功，只带正文长度；登录 Code 不在任何日志里。"""

    (done,) = logged_events(caplog, "send.done")
    assert done.fields["message_length"] == len(_message()[0]["data"]["text"])
    assert _CODE not in "\n".join(record.getMessage() for record in caplog.records)


async def test_http_delivery_keeps_the_code_out_of_logs(caplog):
    received: list[dict[str, Any]] = []

    async def action_api(request: web.Request) -> web.Response:
        received.append(await request.json())
        return web.json_response({"status": "ok", "retcode": 0, "data": {"message_id": 7}})

    api_app = web.Application()
    api_app.router.add_post("/send_private_msg", action_api)
    async with TestServer(api_app) as upstream, ClientSession() as session:
        adapter             = _adapter()
        adapter.http_sender = OneBotHttpSender(str(upstream.make_url("")), "", session)
        with caplog.at_level(logging.DEBUG):
            result = await send_sensitive_private(adapter, 123, _message())

    assert result is True
    assert received[0]["message"][0]["data"]["text"].endswith(_CODE)
    assert "_sensitive_action" not in received[0]
    _assert_sent_without_the_code(caplog)


async def test_ws_delivery_keeps_the_code_out_of_logs_and_off_the_wire(caplog):
    client            = make_ws_client()
    client._ws        = AsyncMock()
    adapter           = _adapter()
    adapter.ws_client = client
    client.connected  = lambda: True  # type: ignore[method-assign]

    with caplog.at_level(logging.DEBUG):
        pending = asyncio.create_task(send_sensitive_private(adapter, 123, _message()))
        await wait_until(lambda: client._ws.send.await_count > 0)
        frame = json.loads(client._ws.send.await_args.args[0])
        client._resolve_action_response(
            {"echo": frame["echo"], "status": "ok", "retcode": 0, "data": {}}, ws=client._ws
        )
        assert await asyncio.wait_for(pending, 1) is True

    assert "_sensitive_action" not in frame
    assert frame["params"]["message"][0]["data"]["text"].endswith(_CODE)
    _assert_sent_without_the_code(caplog)


async def test_inbound_broadcast_receives_the_action_without_the_marker():
    broadcast: list[dict[str, Any]] = []

    class _Inbound:
        def has_active_ws_clients(self) -> bool:
            return True

        async def broadcast(self, action: dict[str, Any]) -> bool:
            broadcast.append(json.loads(json.dumps(action, ensure_ascii=False)))
            return True

    adapter                 = _adapter()
    adapter.inbound_manager = _Inbound()

    assert await send_sensitive_private(adapter, 123, _message()) is True
    assert broadcast and "_sensitive_action" not in broadcast[0]


async def test_bridge_http_receipt_is_unknown_after_the_configured_wait():
    release = asyncio.Event()

    async def silent(_request):
        await release.wait()
        return web.json_response({})

    bridge = web.Application()
    bridge.router.add_post("/action", silent)
    async with TestServer(bridge) as remote, ClientSession() as session:
        adapter = BridgeAdapter(
            "bridge",
            {"action_url": str(remote.make_url("/action")), "ack_timeout_seconds": 0.05},
            {"inbound_token": "in", "outbound_token": "out"},
            Mock(http_session=session),
        )
        action = message_action("hi", user_id="abc", channel_id="bridge")
        assert await asyncio.wait_for(adapter.send_action(action), 5) is None
        release.set()
