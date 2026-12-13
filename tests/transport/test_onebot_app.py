"""OneBot 的媒体与管理能力、请求编号，以及命令目录的权限和场景。"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from typing import Any, ClassVar
from unittest.mock import AsyncMock

import pytest

from core.runtime.dispatcher import Dispatcher
from core.sdk.delivery import DeliveryReceipt
from core.sdk.plugin_base import text
from core.sdk.session import SessionManager
from core.shared.log import LogEvent, MetricsCollector
from tests.helpers.app_test_support import (
    UNUSED_COMMAND_SOURCE,
    LoggedLines,
    attach_test_channel,
    command_declaration,
    identity_service,
    load_test_plugin,
    plugin_context_for,
)
from tests.helpers.assertions import message_action, message_event, text_segments_text
from tests.helpers.asyncio_tools import wait_until
from tests.helpers.plugin_manager_test_support import PROBE, CatalogFixture, load_production_catalog
from tests.helpers.server_test_support import (
    auth_headers,
    inbound_session,
    onebot_message_payload,
    post_event,
)


async def test_media_capability_returns_onebot_data_or_nothing(app):
    adapter = attach_test_channel(app)
    request = AsyncMock(
        side_effect=[
            {"status": "ok", "retcode": 0, "data": {"message_id": 7, "raw_message": "ok"}},
            {"status": "ok", "retcode": 0, "data": {"file": "cached.png"}},
            {"status": "failed", "retcode": 100, "data": {"secret": "ignored"}},
        ]
    )
    adapter.ws_client = SimpleNamespace(request=request)
    media = plugin_context_for(
        app, "xiaoqing_chat", user_id=42, manifest_capabilities=frozenset({"channel_media"})
    ).capabilities.channel_media

    message = await media.get_message(7)
    assert (message["message_id"], message["message"]) == (7, [text("ok")])
    assert await media.get_image(file_id="abc") == {"file": "cached.png"}
    assert await media.get_image(file="bad") == {}
    assert [call.args for call in request.await_args_list] == [
        ("get_msg", {"message_id": 7}),
        ("get_image", {"file_id": "abc"}),
        ("get_image", {"file": "bad"}),
    ]


async def test_channel_actions_follow_the_channel_command_and_are_rechecked_on_each_call(app):
    adapter = attach_test_channel(app)
    # /channel 只给 Bot 管理员、仅私聊；OneBot 操作能力按它授权。
    await load_test_plugin(
        app,
        "xiaoqing_chat",
        UNUSED_COMMAND_SOURCE,
        commands=[command_declaration("channel", permission="bot_admin", contexts=("private",))],
    )
    response = {"status": "ok", "retcode": 0, "data": [{"group_id": 42}]}
    request = AsyncMock(return_value=response)
    adapter.ws_client = SimpleNamespace(request=request)

    def granted(user_id: int, group_id: int | None = None):
        principal = app.identity_service.issue_user_principal(
            {"user_id": user_id}, user_id=user_id, group_id=group_id, is_private=group_id is None
        )
        context = plugin_context_for(
            app,
            "xiaoqing_chat",
            principal             = principal,
            manifest_capabilities = frozenset({"channel_actions"}),
        )
        return context.capabilities.channel_actions

    assert granted(99999) is None
    assert granted(12345, group_id=42) is None
    onebot = granted(12345)
    assert onebot is not None

    assert await onebot("groups") == {"data": response["data"]}
    assert request.await_args.args == ("get_group_list", {})
    with pytest.raises(ValueError):
        await onebot("get group list")
    with pytest.raises(TypeError):
        await onebot("get_msg", [7])  # type: ignore[arg-type]

    # 撤掉 Bot 管理员后，已经拿到手的能力也不能再用。
    app.identity_service.load_admins({})
    with pytest.raises(PermissionError):
        await onebot("groups")
    assert request.await_count == 1


_PROBE_COMMAND_SOURCE = """
import logging

from core.shared.log import LogEvent
from tests.helpers.plugin_manager_test_support import PROBE

log = logging.getLogger(__name__)


async def handle(request, context):
    PROBE.log("request_ids").append(context.request_id)
    log.info(LogEvent("probe.ran"))
    return [{"type": "text", "data": {"text": "ok"}}]
"""


@pytest.mark.parametrize(
    ("source", "concurrency"),
    [
        pytest.param(_PROBE_COMMAND_SOURCE, "parallel", id="async-parallel"),
        pytest.param(_PROBE_COMMAND_SOURCE, "sequential", id="async-sequential"),
        pytest.param(
            _PROBE_COMMAND_SOURCE.replace("async def handle", "def handle"),
            "sequential",
            id="sync-sequential",
        ),
    ],
)
async def test_an_inbound_message_logs_with_one_id_in_the_dispatcher_and_the_plugin(
    app, logged_lines: LoggedLines, source: str, concurrency: str
):
    adapter = attach_test_channel(app)
    send_action = AsyncMock(return_value=True)
    adapter.ws_client = SimpleNamespace(connected=lambda: True, send_action=send_action)
    await load_test_plugin(
        app, "probe", source, commands=[command_declaration("probe")], concurrency=concurrency
    )

    adapter._ws_event(onebot_message_payload("/probe", user_id=12345))
    await wait_until(lambda: send_action.await_count == 1)

    (context_request_id,) = PROBE.log("request_ids")
    assert logged_lines.request_id_of("message.received") == context_request_id
    assert logged_lines.request_id_of("command.matched") == context_request_id
    assert logged_lines.request_id_of("probe.ran") == context_request_id
    assert logged_lines.request_id_of("send.start") == context_request_id
    send_action.assert_awaited_once()
    assert context_request_id != "-"
    assert logged_lines.line_with("probe.ran").group("logger").startswith("plugins.probe")


@pytest.mark.parametrize("transport", ["websocket", "http-actions"])
async def test_an_inbound_event_and_its_reply_receipt_log_with_one_id(
    temp_app_root, unused_tcp_port: int, logged_lines: LoggedLines, transport: str
):
    log       = logging.getLogger("plugins.probe")
    committed = asyncio.Event()

    def commit() -> None:
        log.info(LogEvent("probe.committed"))
        committed.set()

    async def process(event):
        log.info(LogEvent("probe.handled"))
        receipt = DeliveryReceipt(commit=commit, rollback=commit, unknown=commit)
        return message_action("ok", user_id=event.user_id, receipt=receipt)

    async with inbound_session(temp_app_root, unused_tcp_port, process) as session:
        if transport == "websocket":
            ws = await session.ws_connect("/ws", headers=auth_headers())
            await ws.send_json(onebot_message_payload())
            await ws.receive_json(timeout=2)
        else:
            assert (await post_event(session, onebot_message_payload())).status == 200
        await asyncio.wait_for(committed.wait(), timeout=2)

    handled_id = logged_lines.request_id_of("probe.handled")
    assert handled_id != "-"
    assert logged_lines.request_id_of("probe.committed") == handled_id


class _ConfigProvider:
    config: ClassVar[dict[str, Any]] = {
        "bot_name"                 : "TestBot",
        "command_prefixes"         : ["/"],
        "require_bot_name_in_group": False,
    }


class _PluginRegistry:
    def provider(self, _role: str) -> str:
        return ""

    def get(self, _name: str) -> None:
        return None


def _dispatcher(fixture: CatalogFixture, *, is_admin: bool) -> Dispatcher:
    """生产分发器，配上发行目录和指定身份。"""

    def build_context(_plugin, _user_id, _group_id, _request_id, principal) -> Any:
        return SimpleNamespace(principal=principal, command_invocation=None)

    return Dispatcher(
        router           = fixture.router,
        config_provider  = _ConfigProvider(),
        plugin_registry  = _PluginRegistry(),
        identity_service = identity_service(*["qq:10001"] * is_admin),
        build_context    = build_context,
        semaphore        = asyncio.Semaphore(10),
        session_manager  = SessionManager(),
        metrics          = MetricsCollector(),
    )


async def test_catalog_permissions_and_contexts_fail_closed_before_handlers():
    """目录声明的权限和场景必须由 Core 统一拦截，不能依赖各插件自觉检查。"""

    fixture = load_production_catalog()
    admin, member = (_dispatcher(fixture, is_admin=flag) for flag in (True, False))

    async def refused(dispatcher: Dispatcher, example: str, scope: str, role: str) -> str:
        before = len(fixture.invocations)
        event  = message_event(
            {
                "user_id": "10001",
                "self_id": "90001",
                "message": example,
                "sender" : {"user_id": "10001", "role": role},
                **({"group_id": "20001"} if scope == "group" else {}),
            }
        )
        reply = text_segments_text(await dispatcher.handle_event(event))
        assert len(fixture.invocations) == before, example
        return reply

    for root in fixture.roots:
        for node in root.walk():
            example = node.examples[0]
            if node.permission != "public":
                scope    = "private" if "private" in node.contexts else "group"
                expected = "管理员" if node.permission == "group_admin" else "权限不足"
                assert expected in await refused(member, example, scope, "member"), node.code
            for scope in {"private", "group"} - set(node.contexts):
                reply = await refused(admin, example, scope, "owner")
                assert "当前会话类型不支持此命令" in reply, node.code
