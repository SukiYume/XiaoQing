"""OneBot 应用层能力、回执日志和传输关停。"""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace
from typing import Any, ClassVar
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from aiohttp import ClientSession

from core.app import XiaoQingApp
from core.channels.onebot.codec import decode_event
from core.channels.onebot.transport import OneBotActionOutcomeUnknown, OneBotWsClient
from core.runtime.dispatcher import Dispatcher
from core.runtime.identity import AppIdentityService
from core.sdk.delivery import DeliveryReceipt
from core.sdk.interfaces import PluginPrincipal
from core.shared.log import LogEvent
from tests.helpers.app_test_support import (
    UNUSED_COMMAND_SOURCE,
    LoggedLines,
    attach_test_channel,
    command_declaration,
    load_test_plugin,
    plugin_context_for,
)
from tests.helpers.asyncio_tools import resist_cancellation_until_released, wait_until
from tests.helpers.plugin_manager_test_support import PROBE, CatalogFixture, load_production_catalog
from tests.helpers.server_test_support import (
    StandaloneInboundServer,
    auth_headers,
    make_server,
    onebot_message_payload,
    post_event,
    serving,
)


async def test_onebot_request_does_not_fallback_after_committed_ws_outcome_unknown(app):
    adapter           = attach_test_channel(app)
    adapter.ws_client = SimpleNamespace(
        credentials_trusted = True,
        connected           = lambda: True,
        request_action=AsyncMock(side_effect=OneBotActionOutcomeUnknown("get_msg")),
    )
    adapter.http_sender = SimpleNamespace(
        http_base           = "http://onebot",
        credentials_trusted = True,
        request_action=AsyncMock(return_value={"status": "ok", "retcode": 0}),
    )

    assert await adapter.request_raw("get_msg", {"message_id": 42}) is None

    adapter.ws_client.request_action.assert_awaited_once()
    adapter.http_sender.request_action.assert_not_awaited()


async def test_xiaoqing_media_capability_validates_and_crops_onebot_responses(app):
    adapter = attach_test_channel(app)
    # OneBot 连接是边界：Core 的 OneBot 请求经真实的 `_request_onebot_action` 到达它。
    request_action = AsyncMock(
        side_effect=[
            {"status": "ok", "retcode": 0, "data": {"message_id": 7, "raw": "ok"}},
            {"status": "ok", "retcode": 0, "data": {"file": "cached.png"}},
            {"status": "failed", "retcode": 100, "data": {"secret": "ignored"}},
        ]
    )
    adapter.ws_client = SimpleNamespace(
        credentials_trusted=True, connected=lambda: True, request_action=request_action
    )
    context = plugin_context_for(
        app, "xiaoqing_chat", user_id=42, manifest_capabilities=frozenset({"channel_media"})
    )
    media = context.capabilities.channel_media
    assert media is not None

    assert await media.get_message(7) == {"message_id": 7, "raw": "ok"}
    assert await media.get_image(file_id="abc") == {"file": "cached.png"}
    assert await media.get_image(file="bad") == {}
    assert request_action.await_args_list[0].args == (
        {"action": "get_msg", "params": {"message_id": 7}},
    )
    assert request_action.await_args_list[1].args == (
        {"action": "get_image", "params": {"file_id": "abc"}},
    )

    with pytest.raises(ValueError):
        await media.get_message(True)
    with pytest.raises(ValueError):
        await media.get_image()
    with pytest.raises(ValueError):
        await media.get_image(file_id="a", file="b")
    with pytest.raises(ValueError):
        await media.get_image(file_id=1)  # type: ignore[arg-type]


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
    request_action = AsyncMock(return_value=response)
    adapter.ws_client = SimpleNamespace(
        credentials_trusted=True, connected=lambda: True, request_action=request_action
    )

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
    assert request_action.await_args.args == ({"action": "get_group_list", "params": {}},)
    with pytest.raises(ValueError):
        await onebot("get group list")
    with pytest.raises(TypeError):
        await onebot("get_msg", [7])  # type: ignore[arg-type]

    # 撤掉 Bot 管理员后，已经拿到手的能力也不能再用。
    app.identity_service.load_admins({})
    with pytest.raises(PermissionError):
        await onebot("groups")
    assert request_action.await_count == 1


@pytest.mark.unit
async def test_app_stop_continues_after_cleanup_failures(app):
    """Independent cleanup continues while dependent resources wait for retries."""
    adapter         = attach_test_channel(app)
    calls           = []
    fail_once       = {"inbound", "ws", "http", "scheduler", "plugin:broken"}
    runtime_plugins = ["broken", "healthy"]
    stop_scheduler  = app.scheduler.shutdown_async

    def visit(stage):
        calls.append(stage)
        if stage in fail_once:
            fail_once.remove(stage)
            raise RuntimeError(stage)

    async def unload_plugin(name, **kwargs):
        visit(f"plugin:{name}")
        runtime_plugins.remove(name)

    async def shutdown_scheduler(**kwargs):
        visit("scheduler")
        await stop_scheduler(**kwargs)

    failed_inbound = SimpleNamespace(stop=AsyncMock(side_effect=lambda: visit("inbound")))
    failed_ws = SimpleNamespace(stop=AsyncMock(side_effect=lambda **kwargs: visit("ws")))
    failed_http = SimpleNamespace(close=AsyncMock(side_effect=lambda: visit("http")))
    adapter.inbound_manager      = failed_inbound
    adapter.ws_client            = failed_ws
    app.http_session             = failed_http
    app.scheduler.shutdown_async = shutdown_scheduler
    app.plugin_manager.list_runtime_plugins = Mock(side_effect=lambda: list(runtime_plugins))
    app.plugin_manager.unload_plugin = AsyncMock(side_effect=unload_plugin)
    await asyncio.sleep(0)

    for expected in (
        ["inbound", "ws"],
        ["inbound", "ws", "scheduler"],
        ["scheduler", "plugin:broken", "plugin:healthy"],
        ["scheduler", "plugin:broken", "http"],
    ):
        await asyncio.wait_for(app.stop(), timeout=1)
        assert calls == expected
        assert app.shutdown_errors and app.http_session is failed_http
        calls.clear()

    await asyncio.wait_for(app.stop(), timeout=1)
    assert calls == ["scheduler", "http"]
    assert adapter.inbound_manager is None
    assert adapter.ws_client is None
    assert app.http_session is None
    assert app.scheduler.scheduler is None
    assert not app.shutdown_errors


@pytest.mark.unit
async def test_app_ws_stop_starts_close_before_waiting_for_cancel_resistant_attempt(
    temp_app_root, monkeypatch
):
    from core.channels.onebot.transport import OneBotWsClient

    app                                       = XiaoQingApp(temp_app_root)
    app._background_task_stop_timeout_seconds = 0.1
    adapter                                   = attach_test_channel(app)
    client                                    = OneBotWsClient("ws://old/ws", "")
    client._shutdown_timeout_seconds          = 0.1
    attempt_entered                           = asyncio.Event()
    attempt_cancelled                         = asyncio.Event()
    release_attempt                           = asyncio.Event()

    class ReleasingSocket:
        closed     = False
        close_code = None

        async def close(self) -> None:
            await attempt_cancelled.wait()
            release_attempt.set()

    socket = ReleasingSocket()

    async def resistant_attempt(_handler):
        client._ws = socket
        await resist_cancellation_until_released(
            attempt_entered, attempt_cancelled, release_attempt
        )
        return

    monkeypatch.setattr(client, "_connect_once", resistant_attempt)
    listener = asyncio.create_task(client.connect_and_listen(AsyncMock()))
    await attempt_entered.wait()
    adapter.ws_client       = client
    adapter._ws_client_task = listener

    await asyncio.wait_for(adapter.stop(), timeout=0.5)

    assert attempt_cancelled.is_set()
    assert release_attempt.is_set()
    assert adapter.ws_client is None
    assert listener.done()
    app.scheduler.shutdown()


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
    adapter                               = attach_test_channel(app)
    adapter.ws_client                     = MagicMock()
    adapter.ws_client.credentials_trusted = True
    adapter.ws_client.connected = Mock(return_value=True)
    adapter.ws_client.send_action = AsyncMock(return_value=True)
    await load_test_plugin(
        app, "probe", source, commands=[command_declaration("probe")], concurrency=concurrency
    )

    # 上游 WebSocket 事件的 request id 由客户端收到事件时分配，所以从客户端进入。
    client = OneBotWsClient("ws://example.test/socket", "")
    await client._dispatch_event(
        lambda event: adapter._handle_upstream_event(event, source_client=adapter.ws_client),
        {
            "post_type"   : "message",
            "message_type": "group",
            "user_id"     : 12345,
            "group_id"    : 67890,
            "message"     : "/probe",
        },
    )
    await wait_until(lambda: adapter.ws_client.send_action.await_count == 1)
    await client.stop()

    (context_request_id,) = PROBE.log("request_ids")
    assert logged_lines.request_id_of("message.received") == context_request_id
    assert logged_lines.request_id_of("command.matched") == context_request_id
    assert logged_lines.request_id_of("probe.ran") == context_request_id
    assert logged_lines.request_id_of("send.start") == context_request_id
    adapter.ws_client.send_action.assert_awaited_once()
    assert context_request_id != "-"
    assert logged_lines.line_with("probe.ran").group("logger").startswith("plugins.probe")


@pytest.mark.parametrize("transport", ["websocket", "http-actions"])
async def test_an_inbound_event_and_its_reply_receipt_log_with_one_id(
    unused_tcp_port: int, logged_lines: LoggedLines, transport: str
):
    log       = logging.getLogger("plugins.probe")
    committed = asyncio.Event()

    async def commit() -> None:
        log.info(LogEvent("probe.committed"))
        committed.set()

    async def handler(event: dict[str, Any]) -> list[dict[str, Any]]:
        log.info(LogEvent("probe.handled"))
        receipt = DeliveryReceipt(
            expected_actions=1, commit=commit, rollback=commit, unknown=commit
        )
        return [{**{"action": "send_private_msg", "params": {}}, "_delivery_receipt": receipt}]

    async with serving(make_server(handler, unused_tcp_port)) as session:
        if transport == "websocket":
            ws = await session.ws_connect("/ws", headers=auth_headers())
            await ws.send_json(onebot_message_payload())
            await ws.receive_json(timeout=2)
        else:
            # actions 响应模式：动作列表写进响应正文，响应写完后才结算回执。
            assert (await post_event(session, onebot_message_payload())).status == 200
        await asyncio.wait_for(committed.wait(), timeout=2)

    handled_id = logged_lines.request_id_of("probe.handled")
    assert handled_id != "-"
    assert logged_lines.request_id_of("probe.committed") == handled_id


_EVENT_HEADERS = {
    "Authorization"           : "Bearer catalog-test-token",
    "X-XiaoQing-Response-Mode": "actions",
}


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


async def _start_event_server(
    fixture: CatalogFixture, *, port: int, is_admin: bool = True
) -> StandaloneInboundServer:
    """用生产分发器在空闲端口上真实启动入站服务器。"""

    def build_context(
        _plugin_name: str,
        _user_id: int | None,
        _group_id: int | None,
        _request_id: str,
        principal: PluginPrincipal,
    ) -> Any:
        return SimpleNamespace(principal=principal, command_invocation=None)

    identity_service = AppIdentityService()
    identity_service.load_admins({"admin_user_ids": ["qq:10001"] if is_admin else []})
    dispatcher = Dispatcher(
        router           = fixture.router,
        config_provider  = _ConfigProvider(),
        plugin_registry  = _PluginRegistry(),
        identity_service = identity_service,
        build_context    = build_context,
        semaphore        = asyncio.Semaphore(10),
    )
    server = StandaloneInboundServer(
        host           = "127.0.0.1",
        port           = port,
        token          = "catalog-test-token",
        handler        = lambda event: dispatcher.handle_event(decode_event(event, "qq")),
        enable_http    = True,
        enable_ws      = False,
        ws_max_workers = 1,
        ws_queue_size  = 1,
    )
    await server.start()
    return server


async def _post_event(
    session: ClientSession, port: int, payload: dict[str, Any]
) -> tuple[int, str]:
    async with session.post(
        f"http://127.0.0.1:{port}/event", json=payload, headers=_EVENT_HEADERS
    ) as response:
        return response.status, await response.text()


def _onebot_payload(
    text: str, contexts: tuple[str, ...], *, scope: str | None = None, group_role: str = "owner"
) -> dict[str, Any]:
    """按最终目录节点允许的场景构造真实 OneBot 消息事件。"""

    group_mode = (
        scope == "group"
        if scope is not None
        else ("private" not in contexts and "group" in contexts)
    )
    payload: dict[str, Any] = {
        "post_type"   : "message",
        "message_type": "group" if group_mode else "private",
        "user_id"     : 10001,
        "self_id"     : 90001,
        "raw_message" : text,
        "message"     : [{"type": "text", "data": {"text": text}}],
    }
    if group_mode:
        payload["group_id"] = 20001
        payload["sender"]   = {"user_id": 10001, "role": group_role}
    return payload


@pytest.mark.integration
async def test_catalog_permissions_and_contexts_fail_closed_before_handlers(
    unused_tcp_port_factory,
):
    """目录声明的权限和场景必须由 Core 统一拦截，不能依赖各插件自觉检查。"""

    fixture    = load_production_catalog()
    admin_port = unused_tcp_port_factory()
    user_port  = unused_tcp_port_factory()
    admin_server = await _start_event_server(fixture, port=admin_port, is_admin=True)
    user_server = None
    try:
        user_server = await _start_event_server(fixture, port=user_port, is_admin=False)
        async with ClientSession() as session:
            for root in fixture.roots:
                for node in root.walk():
                    example = node.examples[0]
                    if node.permission != "public":
                        before = len(fixture.invocations)
                        scope  = "private" if "private" in node.contexts else "group"
                        status, text = await _post_event(
                            session,
                            user_port,
                            _onebot_payload(
                                example, node.contexts, scope=scope, group_role="member"
                            ),
                        )
                        body = json.dumps(json.loads(text), ensure_ascii=False)
                        expected = "管理员" if node.permission == "group_admin" else "权限不足"
                        assert status == 200
                        assert expected in body, f"{node.code} 未按目录权限拒绝: {body}"
                        assert len(fixture.invocations) == before

                    for denied_scope in {"private", "group"} - set(node.contexts):
                        before = len(fixture.invocations)
                        status, text = await _post_event(
                            session,
                            admin_port,
                            _onebot_payload(example, node.contexts, scope=denied_scope),
                        )
                        body = json.dumps(json.loads(text), ensure_ascii=False)
                        assert status == 200
                        assert "当前会话类型不支持此命令" in body, (
                            f"{node.code} 未按目录场景拒绝: {body}"
                        )
                        assert len(fixture.invocations) == before
    finally:
        await admin_server.stop()
        if user_server is not None:
            await user_server.stop()
