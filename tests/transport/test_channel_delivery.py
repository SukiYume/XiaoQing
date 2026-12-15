"""事件处理和消息投递。"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer

from core.app import XiaoQingApp
from core.app.delivery import AppDeliveryMixin
from core.channels.generic.adapter import Adapter as BridgeAdapter
from core.channels.onebot.transport import (
    OneBotActionOutcomeUnknown,
    OneBotHttpSender,
    OneBotWsClient,
)
from core.sdk.delivery import ActionCollector, current_action_sink, send_with_receipt
from core.sdk.plugin_base import send_sensitive_private
from core.shared.constants import MAX_MESSAGE_TEXT_LENGTH
from tests.helpers.app_test_support import (
    attach_test_channel,
    command_declaration,
    load_test_plugin,
    load_text_command_plugin,
    update_settings_file,
)
from tests.helpers.assertions import logged_events, message_action, message_event
from tests.helpers.plugin_manager_test_support import PROBE
from tests.helpers.server_test_support import recorded_receipt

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
        commit           = commit,
        rollback         = lambda: committed.append("rollback"),
        unknown          = lambda: committed.append("unknown"),
    )
    long_text = "长" * (MAX_MESSAGE_TEXT_LENGTH + 10)
    return DeliverySegments([{"type": "text", "data": {"text": long_text}}], receipt)
"""

# 命令和网址入口都回一段带回执的空消息，回执的三种结算记进 ``settled``。
EMPTY_REPLY_SOURCE = """
from core.sdk.delivery import DeliveryReceipt, DeliverySegments
from tests.helpers.plugin_manager_test_support import PROBE

async def handle(_request, _context):
    settled = PROBE.log("settled")
    receipt = DeliveryReceipt(
        commit   = lambda: settled.append(True),
        rollback = lambda: settled.append(False),
        unknown  = lambda: settled.append(None),
    )
    return DeliverySegments([], receipt)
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


@pytest.mark.parametrize("first", [True, False, None])
async def test_retry_does_not_run_command_twice(app, first):
    attach_test_channel(app)
    received = await load_text_command_plugin(app)
    send = app.channel_manager.send = AsyncMock(side_effect=[first, True])

    async def submit(identifier):
        event = message_event(_echo_event(self_id=10000, message_id=identifier))
        return await app.channel_manager.receive(event, require_ack=True)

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


async def test_dedupe_key_includes_group_and_user(app):
    attach_test_channel(app)
    app.channel_manager.send = AsyncMock(return_value=True)
    received = await load_text_command_plugin(app)
    base     = {"user_id": 1, "group_id": 10, "message_id": 99, "message": "/echo"}
    for change in ({}, {"group_id": 20}, {"user_id": 2}, {}):
        await app.channel_manager.receive(message_event({**base, **change}))
    assert len(received) == 3


async def test_dedupe_capacity_releases_oldest_event(temp_app_root, monkeypatch):
    monkeypatch.setattr("core.channels.registry.MAX_INBOUND_EVENT_DEDUP_KEYS", 2)
    app = XiaoQingApp(temp_app_root)
    attach_test_channel(app)
    app.channel_manager.send = AsyncMock(return_value=True)
    received = await load_text_command_plugin(app)
    for message_id, count in [(1, 1), (2, 2), (3, 3), (3, 3), (1, 4)]:
        await app.channel_manager.receive(message_event(_echo_event(message_id=message_id)))
        assert len(received) == count


@pytest.mark.parametrize("message", ["/quiet", "https://example.com/page"], ids=["command", "url"])
async def test_an_empty_reply_settles_its_receipt_as_not_sent(app, message):
    """插件回了空消息：没有东西可发，回执按没发出结算一次，不会一直悬着。"""

    attach_test_channel(app)
    send = app.channel_manager.send = AsyncMock(return_value=True)
    await load_test_plugin(
        app,
        "quiet",
        EMPTY_REPLY_SOURCE,
        commands      = [command_declaration("quiet")],
        message_roles = ["url"],
    )

    await app.channel_manager.receive(message_event({"user_id": 12345, "message": message}))

    assert PROBE.log("settled") == [False]
    send.assert_not_awaited()


_UNKNOWN = OneBotActionOutcomeUnknown("send_group_msg")


@pytest.mark.parametrize(
    ("ws", "broadcast", "http", "expected", "used"),
    [
        pytest.param(True, False, True, True, ["ws"], id="first-transport"),
        pytest.param(False, True, True, True, ["ws", "broadcast"], id="rejected-then-broadcast"),
        pytest.param(False, False, True, True, ["ws", "broadcast", "http"], id="last-resort"),
        pytest.param(False, False, None, None, ["ws", "broadcast", "http"], id="http-unknown"),
        pytest.param(False, None, True, None, ["ws", "broadcast"], id="broadcast-unknown"),
        pytest.param(_UNKNOWN, True, True, None, ["ws"], id="ws-unknown"),
    ],
)
async def test_next_transport_is_tried_only_after_a_definite_failure(
    app, ws, broadcast, http, expected, used
):
    adapter = attach_test_channel(app)
    calls   = []

    def transport(name: str, outcome: Any) -> AsyncMock:
        async def send(_action):
            calls.append(name)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        return AsyncMock(side_effect=send)

    adapter.ws_client = SimpleNamespace(connected=lambda: True, send_action=transport("ws", ws))
    adapter.inbound = SimpleNamespace(sockets=(), broadcast=transport("broadcast", broadcast))
    adapter.http_sender = SimpleNamespace(send_action=transport("http", http))
    assert await adapter.send_action(message_action("hi", group_id=1)) is expected
    assert calls == used


async def test_plugin_message_waits_for_the_connection_to_come_back(app):
    adapter   = attach_test_channel(app)
    connected = [False]

    async def send(_action):
        return connected[0]

    adapter.ws_client = SimpleNamespace(connected=lambda: connected[0], send_action=send)
    action = message_action("hi", group_id=1)
    action.source_plugin = "probe"
    sending              = asyncio.create_task(adapter.send_action(action))
    await asyncio.sleep(0.03)
    connected[0] = True
    assert await sending is True


async def test_captured_receipt_waits_for_transport_failure():
    outcomes: list[bool | None] = []
    sink                        = ActionCollector("qq")
    receipt                     = recorded_receipt(outcomes)
    token                       = current_action_sink.set(sink)
    try:
        await send_with_receipt(
            AppDeliveryMixin().send_action, message_action("review", user_id=1), receipt
        )
    finally:
        current_action_sink.reset(token)
    assert len(sink.actions) == 1
    assert outcomes == []
    await receipt.record(False)
    assert outcomes == [False]


async def test_receipt_helper_does_not_count_core_partial_success_twice(temp_app_root):
    outcomes: list[bool | None] = []
    app                         = XiaoQingApp(temp_app_root)
    adapter                     = attach_test_channel(app)
    adapter.http_sender = SimpleNamespace(send_action=AsyncMock(return_value=True))
    receipt = recorded_receipt(outcomes)
    receipt.add_expected_actions(1)
    action = message_action("review", user_id=1)
    await send_with_receipt(app.send_action, action, receipt)
    assert outcomes == []
    await send_with_receipt(app.send_action, action, receipt)
    assert outcomes == [True]


@pytest.mark.unit
async def test_reply_commit_sees_every_message_id_of_a_split_reply(temp_app_root):
    """长回复被拆成几条发出：提交回调拿到每一条的消息 ID，插件据此把记录和真实消息对上。

    走真实的分发、拆分与发送链路，只把 OneBot 连接换成会回传消息 ID 的假连接。
    """

    update_settings_file(
        temp_app_root / "config/config.json", {"plugins": {"smalltalk_provider": "xiaoqing_chat"}}
    )
    app       = XiaoQingApp(temp_app_root)
    adapter   = attach_test_channel(app)
    committed = PROBE.log("committed")
    await load_test_plugin(app, "xiaoqing_chat", SMALLTALK_SOURCE)
    next_id = iter((4242, 4243))

    async def send(action):
        action.record_message_id(next(next_id))
        return True

    adapter.ws_client = SimpleNamespace(
        connected=lambda: True, send_action=AsyncMock(side_effect=send)
    )
    await app.channel_manager.receive(
        message_event({"user_id": 12345, "message_id": 7, "message": "在吗"})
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
    action.receipt = recorded_receipt(settled)

    assert await app.send_action(action) is outcome
    assert deliver.await_count == sent
    assert settled == [outcome]


async def test_cancel_after_a_delivered_chunk_settles_the_split_reply_as_unknown(app, monkeypatch):
    """首段已送达、在下一段之前的间隔里取消：整份回执记为未知，不能回滚业务预留。"""

    adapter                     = attach_test_channel(app)
    outcomes: list[bool | None] = []
    first_sent                  = asyncio.Event()

    async def deliver(_action):
        first_sent.set()
        return True

    monkeypatch.setattr(adapter, "send_action", deliver)
    # 拆分间隔拉长，取消正好落在第一段确认之后、第二段发送之前。
    monkeypatch.setattr("core.app.delivery.MESSAGE_SPLIT_DELAY", 30.0)
    action = message_action([{"type": "text", "data": {"text": "x" * 10000}}], group_id=1)
    action.receipt = recorded_receipt(outcomes)
    sending        = asyncio.create_task(app.send_action(action))
    await asyncio.wait_for(first_sent.wait(), 5)
    await asyncio.sleep(0)
    sending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(sending, 5)

    assert outcomes == [None]


@pytest.mark.parametrize("transport", ["http", "ws"])
async def test_cancelled_action_is_settled_as_unknown(app, transport):
    """取消时对方已经收到动作，只是还没应答。"""

    received  = asyncio.Event()
    connected = asyncio.Event()
    outcomes  = []

    async def action_api(_request: web.Request) -> web.Response:
        received.set()
        await asyncio.Event().wait()

    async def socket(request: web.Request) -> web.WebSocketResponse:
        peer = web.WebSocketResponse()
        await peer.prepare(request)
        async for _message in peer:
            received.set()
        return peer

    async def on_connect() -> None:
        connected.set()

    peer_app = web.Application()
    peer_app.add_routes([web.post("/send_private_msg", action_api), web.get("/ws", socket)])
    adapter = attach_test_channel(app)
    async with TestServer(peer_app) as peer, ClientSession() as session:
        running = None
        if transport == "http":
            adapter.http_sender = OneBotHttpSender(str(peer.make_url("")), "", session)
        else:
            uri = str(peer.make_url("/ws").with_scheme("ws"))
            adapter.ws_client = OneBotWsClient(uri, "", on_event=Mock(), on_connect=on_connect)
            running = asyncio.create_task(adapter.ws_client.run())
            await asyncio.wait_for(connected.wait(), 5)
        action = message_action("sample", user_id=5, receipt=recorded_receipt(outcomes))
        sending = asyncio.create_task(app.send_action(action))
        await asyncio.wait_for(received.wait(), 5)
        sending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await sending
        if running:
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)
    assert outcomes == [None]


async def test_onebot_client_reconnects_after_an_event_it_cannot_handle(monkeypatch):
    """一条事件处理时出错，只断开这一次；重新连上后的事件照常收到。"""

    monkeypatch.setattr("core.channels.onebot.transport._WS_RECONNECT_INITIAL_SECONDS", 0.01)
    received = []
    handled  = asyncio.Event()

    async def onebot(request: web.Request) -> web.WebSocketResponse:
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        await socket.send_json({"connection": len(received) + 1})
        await socket.receive()
        return socket

    def on_event(frame: dict[str, Any]) -> None:
        received.append(frame["connection"])
        if len(received) == 1:
            raise RuntimeError("broken event")
        handled.set()

    server_app = web.Application()
    server_app.router.add_get("/ws", onebot)
    async with TestServer(server_app) as server:
        uri = str(server.make_url("/ws").with_scheme("ws"))
        client = OneBotWsClient(uri, "", on_event=on_event, on_connect=AsyncMock())
        running = asyncio.create_task(client.run())
        await asyncio.wait_for(handled.wait(), 5)
        running.cancel()
        await asyncio.gather(running, return_exceptions=True)
    assert received == [1, 2]


async def test_sensitive_reply_stays_out_of_the_logs(app, caplog):
    """传输层记了发送成功，只带正文长度；登录 Code 不在任何日志里。"""

    code                           = "XQ-LOGIN-7F3K9Q"
    message                        = [{"type": "text", "data": {"text": f"登录 Code：{code}"}}]
    received: list[dict[str, Any]] = []

    async def action_api(request: web.Request) -> web.Response:
        received.append(await request.json())
        return web.json_response({"status": "ok", "retcode": 0, "data": {"message_id": 7}})

    api_app = web.Application()
    api_app.router.add_post("/send_private_msg", action_api)
    adapter = attach_test_channel(app)
    async with TestServer(api_app) as upstream, ClientSession() as session:
        adapter.http_sender = OneBotHttpSender(str(upstream.make_url("")), "", session)
        context = SimpleNamespace(current_channel_id="qq", send_action=app.send_action)
        with caplog.at_level(logging.DEBUG):
            assert await send_sensitive_private(context, 123, message) is True
    assert received[0]["message"][0]["data"]["text"].endswith(code)
    (done,) = logged_events(caplog, "send.done")
    assert done.fields["message_length"] == len(message[0]["data"]["text"])
    assert code not in caplog.text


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
