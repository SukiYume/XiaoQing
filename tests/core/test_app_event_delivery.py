"""事件处理和消息投递。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from core.app import XiaoQingApp
from core.app_delivery import AppDeliveryMixin
from core.constants import (
    MAX_INBOUND_EVENT_DEDUP_KEYS,
    MAX_MESSAGE_TEXT_LENGTH,
)
from core.delivery import DeliveryReceipt, attach_receipt, current_action_sink, send_with_receipt
from core.onebot import OneBotActionOutcomeUnknown
from core.server import BroadcastResult
from tests.helpers.app_test_support import (
    command_declaration,
    load_test_plugin,
    load_text_command_plugin,
)
from tests.helpers.plugin_manager_test_support import (
    _isolate_process_global_plugin_import_state as _isolate_process_global_plugin_import_state,
)
from tests.helpers.plugin_probe import PROBE

# 命令回一段超长文字加一张图；和测试里的 ``original_text``、``image_segment`` 逐字相同。
LONG_REPLY_SOURCE = """
from core.constants import MAX_MESSAGE_TEXT_LENGTH

async def handle(request, _context):
    return [
        {"type": "text", "data": {"text": "A" * (MAX_MESSAGE_TEXT_LENGTH + 17)}},
        {"type": "image", "data": {"file": "test.png"}},
    ]
"""

# 聊天插件的闲聊入口：回一条超长文字，回执的提交回调记下它收到的每条消息 ID。
SMALLTALK_SOURCE = """
from core.constants import MAX_MESSAGE_TEXT_LENGTH
from core.delivery import DeliveryReceipt, DeliverySegments
from tests.helpers.plugin_probe import PROBE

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


@pytest.mark.asyncio
@pytest.mark.unit
async def test_inbound_event_uses_same_long_message_splitter_as_active_delivery(
    temp_app_root: Path,
):
    app           = XiaoQingApp(temp_app_root)
    image_segment = {"type": "image", "data": {"file": "test.png"}}
    original_text = "A" * (MAX_MESSAGE_TEXT_LENGTH + 17)
    await load_test_plugin(app, "echo", LONG_REPLY_SOURCE, commands=[command_declaration("echo")])

    actions = await app._handle_inbound_event(_echo_event())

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


@pytest.mark.asyncio
@pytest.mark.unit
async def test_app_handle_upstream_event(temp_app_root: Path):
    """Test _handle_upstream_event"""
    app = XiaoQingApp(temp_app_root)

    # Mock ws_client
    app.ws_client                     = MagicMock()
    app.ws_client.credentials_trusted = True
    app.ws_client.connected = Mock(return_value=True)
    app.ws_client.send_action = AsyncMock()
    await load_text_command_plugin(app)

    event = {
        "post_type"   : "message",
        "message_type": "group",
        "user_id"     : 12345,
        "group_id"    : 67890,
        "message"     : "/echo",
    }

    await app._handle_upstream_event(event)
    app.ws_client.send_action.assert_awaited_once()
    action = app.ws_client.send_action.await_args.args[0]
    assert action["action"] == "send_group_msg" and action["params"]["group_id"] == 67890


@pytest.mark.asyncio
@pytest.mark.unit
async def test_app_deduplicates_message_id_across_inbound_transports(temp_app_root: Path):
    app      = XiaoQingApp(temp_app_root)
    received = await load_text_command_plugin(app)
    event = _echo_event(self_id=10000, message_id=99)

    await app._handle_upstream_event(event)
    await app._handle_inbound_event(event)

    assert len(received) == 1


@pytest.mark.asyncio
@pytest.mark.unit
async def test_app_dedupe_key_includes_group_and_user_scope(temp_app_root: Path):
    app      = XiaoQingApp(temp_app_root)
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

    await app._handle_inbound_event(base)
    await app._handle_inbound_event({**base, "group_id": 20})
    await app._handle_inbound_event({**base, "user_id": 2})
    await app._handle_inbound_event(dict(base))

    assert len(received) == 3


@pytest.mark.asyncio
async def test_dedupe_capacity_releases_oldest_event(temp_app_root: Path):
    app = XiaoQingApp(temp_app_root)
    for message_id in range(MAX_INBOUND_EVENT_DEDUP_KEYS + 1):
        assert app._claim_inbound_event(_echo_event(message_id=message_id))
    assert not app._claim_inbound_event(_echo_event(message_id=MAX_INBOUND_EVENT_DEDUP_KEYS))
    assert app._claim_inbound_event(_echo_event(message_id=0))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("clients", "result", "http_available", "use_http", "expected"),
    [
        pytest.param(False, BroadcastResult(), True, True, True, id="no-clients"),
        pytest.param(True, BroadcastResult(), True, True, True, id="no-target"),
        pytest.param(
            True,
            BroadcastResult(target_count=2, failure_count=2),
            True,
            True,
            True,
            id="all-failed",
        ),
        pytest.param(
            True,
            BroadcastResult(target_count=3, success_count=1, failure_count=1, timeout_count=1),
            True,
            False,
            True,
            id="one-delivered",
        ),
        pytest.param(
            True, BroadcastResult(target_count=2, timeout_count=2), True, False, None, id="unknown"
        ),
        pytest.param(
            True, ConnectionError("broadcast failed"), True, True, True, id="transport-error"
        ),
        pytest.param(True, BroadcastResult(), False, False, False, id="no-fallback"),
    ],
)
async def test_broadcast_outcome_controls_http_fallback(
    temp_app_root, clients, result, http_available, use_http, expected
):
    app       = XiaoQingApp(temp_app_root)
    broadcast = (
        AsyncMock(side_effect=result)
        if isinstance(result, Exception)
        else AsyncMock(return_value=result)
    )
    send = AsyncMock(return_value=True)
    app.inbound_manager = SimpleNamespace(
        has_active_ws_clients=lambda: clients, broadcast=broadcast
    )
    app.http_sender = (
        SimpleNamespace(http_base="http://onebot", credentials_trusted=True, send_action=send)
        if http_available
        else None
    )
    action = {"action": "send_group_msg", "params": {"group_id": 1, "message": []}}
    assert await app._send_single_action(action) is expected
    assert broadcast.await_count == int(clients)
    assert send.await_count == int(use_http)
    if use_http:
        send.assert_awaited_once_with(action)


@pytest.mark.asyncio
@pytest.mark.unit
async def test_app_send_does_not_fallback_after_committed_ws_outcome_unknown(
    temp_app_root: Path,
):
    app           = XiaoQingApp(temp_app_root)
    app.ws_client = SimpleNamespace(
        credentials_trusted = True,
        connected           = lambda: True,
        send_action=AsyncMock(side_effect=OneBotActionOutcomeUnknown("send_group_msg")),
    )
    app.inbound_manager = SimpleNamespace(
        has_active_ws_clients = lambda: True,
        broadcast             = AsyncMock(),
    )
    app.http_sender = SimpleNamespace(
        http_base="http://onebot",
        send_action=AsyncMock(return_value=True),
    )
    action = {"action": "send_group_msg", "params": {"group_id": 1, "message": []}}

    assert await app._send_single_action(action) is None

    app.ws_client.send_action.assert_awaited_once_with(action)
    app.inbound_manager.broadcast.assert_not_awaited()
    app.http_sender.send_action.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.unit
async def test_app_wait_ws_follows_a_trusted_client_rotation(temp_app_root: Path):
    app = XiaoQingApp(temp_app_root)
    old_send = AsyncMock(return_value=True)
    new_send = AsyncMock(return_value=True)
    old_client = SimpleNamespace(
        credentials_trusted = True,
        connected           = lambda: False,
        send_action         = old_send,
    )
    new_client = SimpleNamespace(
        credentials_trusted = True,
        connected           = lambda: True,
        send_action         = new_send,
    )
    app.ws_client = old_client
    action        = {"action": "send_group_msg", "params": {"group_id": 1, "message": []}}

    sending = asyncio.create_task(app._send_single_action(action, wait_ws_seconds=0.3))
    await asyncio.sleep(0.03)
    app.ws_client = new_client

    assert await sending is True
    old_send.assert_not_awaited()
    new_send.assert_awaited_once_with(action)


@pytest.mark.asyncio
@pytest.mark.unit
async def test_http_fallback_does_not_dereference_or_use_a_holder_detached_during_gate(
    temp_app_root: Path,
):
    app = XiaoQingApp(temp_app_root)
    send = AsyncMock(return_value=True)

    class DetachingHttpHolder:
        http_base   = "http://onebot"
        send_action = send

        @property
        def credentials_trusted(self) -> bool:
            app.http_sender = None
            return True

    app.http_sender = DetachingHttpHolder()  # type: ignore[assignment]
    action          = {"action": "send_group_msg", "params": {"group_id": 1, "message": []}}

    assert await app._send_single_action(action) is False
    send.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.unit
async def test_app_send_action_propagates_onebot_business_rejection(temp_app_root: Path):
    """Plugin callers can distinguish an acknowledged send from a OneBot rejection."""
    app                       = XiaoQingApp(temp_app_root)
    app.http_sender           = MagicMock()
    app.http_sender.http_base = "http://localhost:5700"
    # 符合发送契约的可信发送器：否则会在无发送器分支提前返回 False，业务拒绝路径根本没被执行。
    app.http_sender.credentials_trusted     = True
    app._runtime_onebot_credentials_trusted = True
    app.http_sender.send_action = AsyncMock(return_value=False)

    action = {"action": "send_group_msg", "params": {"group_id": 1, "message": []}}
    assert await app._send_action(action) is False
    assert app.http_sender.send_action.await_count == 1
    sent = app.http_sender.send_action.await_args.args[0]
    assert sent["action"] == "send_group_msg"
    assert sent["params"]["group_id"] == 1

    context = app.plugin_context.build("test", Path("/test"), Path("/test"), {})
    assert await context.send_action(action) is False
    assert app.http_sender.send_action.await_count == 2


@pytest.mark.asyncio
async def test_captured_receipt_waits_for_transport_failure():
    callbacks = []
    captured  = []

    async def sink(action):
        captured.append(action)

    receipt = DeliveryReceipt(
        expected_actions = 1,
        commit           = lambda: callbacks.append("commit"),
        rollback         = lambda: callbacks.append("rollback"),
        unknown          = lambda: callbacks.append("unknown"),
    )
    token = current_action_sink.set(sink)
    try:
        await send_with_receipt(
            AppDeliveryMixin()._send_action,
            {"action": "send_private_msg", "params": {"user_id": 1, "message": "review"}},
            receipt,
        )
    finally:
        current_action_sink.reset(token)
    assert len(captured) == 1
    assert callbacks == []
    await receipt.record(False)
    assert callbacks == ["rollback"]


@pytest.mark.asyncio
async def test_receipt_helper_does_not_count_core_partial_success_twice(temp_app_root: Path):
    callbacks       = []
    app             = XiaoQingApp(temp_app_root)
    app.http_sender = SimpleNamespace(
        http_base           = "http://onebot",
        credentials_trusted = True,
        send_action=AsyncMock(return_value=True),
    )
    receipt = DeliveryReceipt(
        expected_actions = 2,
        commit           = lambda: callbacks.append("commit"),
        rollback         = lambda: None,
        unknown          = lambda: None,
    )
    action = {"action": "send_private_msg", "params": {"user_id": 1, "message": "review"}}
    await send_with_receipt(app._send_action, action, receipt)
    assert callbacks == []
    await send_with_receipt(app._send_action, action, receipt)
    assert callbacks == ["commit"]


@pytest.mark.asyncio
@pytest.mark.unit
async def test_reply_commit_sees_every_message_id_of_a_split_reply(temp_app_root: Path):
    """长回复被拆成几条发出：提交回调拿到每一条的消息 ID，插件据此把记录和真实消息对上。

    走真实的分发、拆分与发送链路，只把 OneBot 连接换成会回传消息 ID 的假连接；不依赖来源
    标记，命令入口（如 ``/xc <内容>``）返回的回复同样适用。
    """
    import json

    from core.interfaces import ACTION_RESULT_MESSAGE_ID_KEY

    config_path = temp_app_root / "config" / "config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["plugins"] = {"smalltalk_provider": "xiaoqing_chat"}
    config_path.write_text(json.dumps(config), encoding="utf-8")
    app       = XiaoQingApp(temp_app_root)
    committed = PROBE.log("committed")
    await load_test_plugin(app, "xiaoqing_chat", SMALLTALK_SOURCE)
    next_id = iter((4242, 4243))

    async def send(action):
        action[ACTION_RESULT_MESSAGE_ID_KEY] = next(next_id)
        return True

    app.ws_client                     = MagicMock()
    app.ws_client.credentials_trusted = True
    app.ws_client.connected = Mock(return_value=True)
    app.ws_client.send_action = AsyncMock(side_effect=send)

    await app._handle_upstream_event(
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

    assert app.ws_client.send_action.await_count == 2
    assert committed == [(4242, 4243)]


@pytest.mark.asyncio
async def test_cancel_after_a_delivered_chunk_settles_the_split_reply_as_unknown(
    temp_app_root: Path, monkeypatch: pytest.MonkeyPatch
):
    """首段已送达、在下一段之前的间隔里取消：整份回执记为未知，不能回滚业务预留。"""

    app                  = XiaoQingApp(temp_app_root)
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

    monkeypatch.setattr(app, "_send_single_action", deliver)
    # 拆分间隔拉长，取消正好落在第一段确认之后、第二段发送之前。
    monkeypatch.setattr("core.app_delivery.MESSAGE_SPLIT_DELAY", 30.0)
    action = {
        "action": "send_group_msg",
        "params": {"group_id": 1, "message": [{"type": "text", "data": {"text": "x" * 10_000}}]},
    }
    action  = attach_receipt(action, receipt)
    sending = asyncio.create_task(app._send_action(action))
    await asyncio.wait_for(first_sent.wait(), 5)
    await asyncio.sleep(0)
    sending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(sending, 5)

    assert callbacks == ["unknown"]


@pytest.mark.asyncio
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
    from core.onebot import OneBotHttpSender, OneBotWsClient

    started  = asyncio.Event()
    outcomes = []

    async def blocked(*args, **kwargs):
        started.set()
        await asyncio.Event().wait()

    app                                     = XiaoQingApp(temp_app_root)
    app._runtime_onebot_credentials_trusted = True
    if transport == "http":
        monkeypatch.setattr("core.onebot.aiohttp_request_bounded", blocked)
        app.http_sender = OneBotHttpSender("http://example.invalid", "", MagicMock())
    elif transport.startswith("ws"):
        client = OneBotWsClient("ws://example.invalid", "")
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
        app.ws_client           = client
    else:
        peer                      = AsyncMock()
        peer.send_str.side_effect = blocked
        sample_server._active_sockets.add(peer)
        if transport == "broadcast_partial":
            sample_server._active_sockets.add(AsyncMock())
        app.inbound_manager = SimpleNamespace(
            has_active_ws_clients=lambda: True, broadcast=sample_server.broadcast
        )
    receipt = DeliveryReceipt(
        expected_actions = 1,
        commit           = lambda: outcomes.append("confirmed"),
        rollback         = lambda: outcomes.append("failed"),
        unknown          = lambda: outcomes.append("unknown"),
    )
    action = attach_receipt(
        {"action": "send_private_msg", "params": {"user_id": 5, "message": "sample"}}, receipt
    )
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
        app.inbound_manager = None
        await app.stop()
