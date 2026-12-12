"""End-to-end message flow tests"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer

from core.app import XiaoQingApp
from core.channels.onebot.codec import decode_event
from core.channels.onebot.transport import OneBotHttpSender
from core.runtime.dispatcher import Dispatcher
from core.runtime.plugin_execution import PluginExecutionGate
from core.sdk.delivery import DeliveryReceipt
from core.sdk.router import CommandRouter
from core.sdk.session import SessionManager
from core.shared.log import MetricsCollector
from tests.helpers.app_test_support import attach_test_channel, identity_service
from tests.helpers.assertions import message_action, message_event
from tests.helpers.server_test_support import StandaloneInboundServer


class TestMessageFlow:
    """Test complete message processing flow"""

    @pytest.fixture
    def test_dispatcher(self, tmp_path):
        """Create a test dispatcher with minimal setup"""
        from core.app.config import ConfigManager
        from plugins.echo.main import handle
        from tests.helpers.plugin_manager_test_support import shipped_commands

        config_file  = tmp_path / "config.json"
        secrets_file = tmp_path / "secrets.json"
        config_file.write_text(
            json.dumps(
                {
                    "bot_name"                 : "TestBot",
                    "command_prefixes"         : ["/"],
                    "require_bot_name_in_group": True,
                }
            ),
            encoding="utf-8",
        )
        secrets_file.write_text(json.dumps({"admin_user_ids": ["qq:12345"]}), encoding="utf-8")
        config_manager  = ConfigManager(config_file, secrets_file)
        session_manager = SessionManager()
        router          = CommandRouter()
        router.replace_plugin("echo", shipped_commands("echo", handle))

        identity   = identity_service(*config_manager.secrets["admin_user_ids"])
        dispatcher = Dispatcher(
            router          = router,
            config_provider = config_manager,
            plugin_registry = SimpleNamespace(
                get=Mock(return_value=None),
                provider={
                    "default_chat": "smalltalk",
                    "ambient_chat": "xiaoqing_chat",
                    "url"         : "url_parser",
                }.get,
            ),
            identity_service = identity,
            build_context    = lambda *args, **kwargs: MagicMock(),
            semaphore        = asyncio.Semaphore(10),
            session_manager  = session_manager,
            metrics          = MetricsCollector(),
        )

        return dispatcher, session_manager

    @pytest.mark.integration
    @pytest.mark.parametrize(
        ("command", "reply"),
        [
            ("/回显 hello", "hello"),
            ("/你好", "你好，12345"),
            ("/echo " + "a" * 3001, "3000"),
            ("/echo a\x00b", "控制字符"),
        ],
        ids=["alias", "identity", "length", "control"],
    )
    async def test_simple_command_flow(self, test_dispatcher, command, reply):
        """同一分发入口处理别名、身份和清单声明的参数边界。"""
        dispatcher, _ = test_dispatcher

        event = {
            "post_type"   : "message",
            "message_type": "private",
            "user_id"     : "0012345",
            "message"     : [{"type": "text", "data": {"text": command}}],
            "raw_message" : command,
            "self_id"     : 11111,
        }

        responses = await dispatcher.handle_event(decode_event(event, "qq"))
        assert len(responses) > 0
        assert reply in str(responses[0])

    @pytest.mark.integration
    async def test_unknown_command_handling(self, test_dispatcher):
        dispatcher, _ = test_dispatcher

        event = {
            "post_type"   : "message",
            "message_type": "private",
            "user_id"     : 12345,
            "message"     : [{"type": "text", "data": {"text": "/unknown_cmd"}}],
            "raw_message" : "/unknown_cmd",
            "self_id"     : 11111,
        }

        responses = await dispatcher.handle_event(message_event(event))
        assert responses
        assert "未知命令" in str(responses)

    @pytest.mark.integration
    async def test_group_message_with_bot_mention(self, test_dispatcher):
        dispatcher, _ = test_dispatcher

        event = {
            "post_type"   : "message",
            "message_type": "group",
            "user_id"     : 12345,
            "group_id"    : 50001,
            "self_id"     : 11111,
            "message"     : [
                {"type": "mention", "data": {"user_id": "11111"}},
                {"type": "text", "data": {"text": " echo hello"}},
            ],
            "raw_message": "[@11111] echo hello",
        }

        unaddressed = {**event, "message": "echo hello", "raw_message": "echo hello"}
        assert await dispatcher.handle_event(message_event(unaddressed)) == []
        responses = await dispatcher.handle_event(message_event(event))
        assert responses
        assert "hello" in str(responses)

    @pytest.mark.integration
    async def test_ignore_self_message(self, test_dispatcher):
        dispatcher, _ = test_dispatcher

        event = {
            "post_type"   : "message",
            "message_type": "group",
            "user_id"     : 11111,  # Same as self_id
            "group_id"    : 50001,
            "self_id"     : 11111,
            "message"     : [{"type": "text", "data": {"text": "/echo hello"}}],
            "raw_message" : "/echo hello",
        }

        baseline = await dispatcher.handle_event(message_event({**event, "user_id": 12345}))
        assert baseline and "hello" in str(baseline)
        responses = await dispatcher.handle_event(message_event(event))
        assert len(responses) == 0

    @pytest.mark.integration
    async def test_non_message_event_ignored(self, test_dispatcher):
        dispatcher, _ = test_dispatcher

        event = {
            "post_type"  : "notice",
            "notice_type": "group_increase",
            "user_id"    : 12345,
            "group_id"   : 50001,
        }

        responses = await dispatcher.handle_event(message_event(event))
        assert len(responses) == 0

    @pytest.mark.integration
    @pytest.mark.parametrize("exit_word", ["退出", "取消", "exit", " QUIT ", "q"])
    async def test_dispatcher_with_session(self, test_dispatcher, exit_word):
        dispatcher, session_manager = test_dispatcher

        # Create an active session
        await session_manager.create(
            user_id=12345, group_id=50001, plugin_name="test", initial_data={"step": 1}
        )

        # Verify session exists
        assert await session_manager.exists(12345, 50001)

        handler = AsyncMock(
            return_value=[{"type": "text", "data": {"text": "session acknowledged"}}]
        )
        dispatcher.plugin_registry.get.side_effect = lambda name: (
            SimpleNamespace(module=SimpleNamespace(handle_session=handler))
            if name == "test"
            else None
        )
        # 活动会话交给其所属插件。
        event = {
            "post_type"   : "message",
            "message_type": "group",
            "user_id"     : 12345,
            "group_id"    : 50001,
            "message"     : [{"type": "text", "data": {"text": "continue"}}],
            "raw_message" : "continue",
            "self_id"     : 11111,
        }

        responses = await dispatcher.handle_event(message_event(event))
        assert responses and "session acknowledged" in str(responses)
        handler.assert_awaited_once()

        event["message"]     = [{"type": "text", "data": {"text": exit_word}}]
        event["raw_message"] = exit_word
        await dispatcher.handle_event(message_event(event))
        assert not await session_manager.exists(12345, 50001)
        handler.assert_awaited_once()

    @pytest.mark.integration
    async def test_dispatcher_serializes_same_session_handler_transactions(self, test_dispatcher):
        """Two inbound events cannot lose a same-session update across an await."""
        dispatcher, session_manager = test_dispatcher
        await session_manager.create(
            user_id=12345, group_id=50001, plugin_name="stateful", initial_data={"counter": 0}
        )

        async def handle_session(request, _context):
            session = request.session
            counter = session.get("counter", 0)
            await asyncio.sleep(0)
            session.set("counter", counter + 1)
            return []

        loaded = SimpleNamespace(module=SimpleNamespace(handle_session=handle_session))
        dispatcher.plugin_registry.get.side_effect = lambda name: (
            loaded if name == "stateful" else None
        )
        event = {
            "post_type"   : "message",
            "message_type": "group",
            "user_id"     : 12345,
            "group_id"    : 50001,
            "message"     : [{"type": "text", "data": {"text": "continue"}}],
            "raw_message" : "continue",
            "self_id"     : 11111,
        }

        await asyncio.gather(
            dispatcher.handle_event(message_event(event)),
            dispatcher.handle_event(message_event(event)),
        )

        session = await session_manager.peek(12345, 50001)
        assert session is not None
        assert session.get("counter") == 2

    @pytest.mark.integration
    async def test_failed_continuation_rolls_back_before_closing_original_session(
        self, test_dispatcher
    ):
        """The close hook and cleanup never observe a handler's partial writes."""

        dispatcher, session_manager = test_dispatcher
        original_data = {"step": "ready", "nested": {"items": ["kept"]}}
        await session_manager.create(
            user_id=12345, group_id=50001, plugin_name="stateful", initial_data=original_data
        )
        close_snapshots: list[dict[str, object]] = []

        async def handle_session(request, _context):
            session = request.session
            session.set("step", "partial")
            session.get("nested")["items"].append("must-rollback")
            raise RuntimeError("continuation failed")

        async def close_session(request, _context):
            session = request.session
            close_snapshots.append(
                {"step": session.get("step"), "items": list(session.get("nested")["items"])}
            )

        loaded = SimpleNamespace(
            module=SimpleNamespace(handle_session=handle_session, close_session=close_session),
            execution_gate=None,
        )
        dispatcher.plugin_registry.get.side_effect = lambda name: (
            loaded if name == "stateful" else None
        )
        event = {
            "post_type"   : "message",
            "message_type": "group",
            "user_id"     : 12345,
            "group_id"    : 50001,
            "message"     : [{"type": "text", "data": {"text": "continue"}}],
            "raw_message" : "continue",
            "self_id"     : 11111,
        }

        response = await dispatcher.handle_event(message_event(event))

        assert response
        assert close_snapshots == [{"step": "ready", "items": ["kept"]}]
        assert await session_manager.peek(12345, 50001) is None
        assert original_data == {"step": "ready", "nested": {"items": ["kept"]}}

    @pytest.mark.integration
    async def test_failed_continuation_cleanup_does_not_delete_replacement_generation(
        self, test_dispatcher
    ):
        """A replacement committed after failure wins over conditional cleanup."""

        dispatcher, session_manager = test_dispatcher
        original        = await session_manager.create(12345, 50001, "stateful", {"step": "old"})
        cleanup_waiting = asyncio.Event()
        allow_cleanup   = asyncio.Event()
        real_update     = session_manager.update
        update_calls    = 0

        async def delay_cleanup_update(user_id, group_id, callback):
            nonlocal update_calls
            update_calls += 1
            if update_calls == 2:
                cleanup_waiting.set()
                await allow_cleanup.wait()
            return await real_update(user_id, group_id, callback)

        session_manager.update = delay_cleanup_update

        async def handle_session(request, _context):
            session = request.session
            session.set("step", "partial")
            raise RuntimeError("continuation failed")

        close_session = MagicMock()
        loaded        = SimpleNamespace(
            module=SimpleNamespace(handle_session=handle_session, close_session=close_session),
            execution_gate=None,
        )
        dispatcher.plugin_registry.get.side_effect = lambda name: (
            loaded if name == "stateful" else None
        )
        event = {
            "post_type"   : "message",
            "message_type": "group",
            "user_id"     : 12345,
            "group_id"    : 50001,
            "message"     : "continue",
        }

        dispatch_task = asyncio.create_task(dispatcher.handle_event(message_event(event)))
        await cleanup_waiting.wait()
        replacement = await session_manager.create(
            12345, 50001, "stateful", {"step": "replacement"}
        )
        allow_cleanup.set()
        response = await dispatch_task

        current = await session_manager.peek(12345, 50001)
        assert response
        assert current is not None
        assert current.session_id == replacement.session_id
        assert current.session_id != original.session_id
        assert current.get("step") == "replacement"
        close_session.assert_not_called()

    @pytest.mark.integration
    async def test_plugin_gate_precedes_session_lock_to_avoid_abba_deadlock(self, test_dispatcher):
        dispatcher, session_manager = test_dispatcher
        await session_manager.create(12345, 50001, "stateful")
        gate = PluginExecutionGate("sequential", plugin_name="stateful")
        loaded = SimpleNamespace(
            module=SimpleNamespace(handle_session=MagicMock()), execution_gate=gate
        )
        dispatcher.plugin_registry.get.side_effect = lambda name: (
            loaded if name == "stateful" else None
        )
        command_holds_gate   = asyncio.Event()
        allow_command_delete = asyncio.Event()

        async def command_operation() -> bool:
            command_holds_gate.set()
            await allow_command_delete.wait()
            return await session_manager.delete(12345, 50001)

        command_task = asyncio.create_task(gate.run(command_operation))
        await command_holds_gate.wait()
        event = {
            "post_type"   : "message",
            "message_type": "group",
            "user_id"     : 12345,
            "group_id"    : 50001,
            "message"     : "continue",
        }
        session_task = asyncio.create_task(dispatcher.handle_event(message_event(event)))
        await asyncio.sleep(0)

        allow_command_delete.set()
        command_result, session_result = await asyncio.wait_for(
            asyncio.gather(command_task, session_task), timeout=1
        )

        assert command_result is True
        assert session_result == []
        assert await session_manager.peek(12345, 50001) is None


@pytest.mark.parametrize("retcode, expected_status", [(0, 200), (100, 500)])
async def test_standard_http_event_reaches_real_action_api(
    retcode, expected_status, unused_tcp_port, temp_app_root
):
    """本机双服务贯通上报、Action POST 和收据，验证协议边界。"""
    received  = []
    callbacks = []

    async def action_api(request):
        received.append(await request.json())
        assert request.headers["Authorization"] == "Bearer outgoing"
        return web.json_response(
            {
                "status" : "ok" if retcode == 0 else "failed",
                "retcode": retcode,
                "data"   : {"message_id": 42},
            }
        )

    api_app = web.Application()
    api_app.router.add_post("/send_private_msg", action_api)
    async with TestServer(api_app) as upstream, ClientSession() as session:
        app                 = XiaoQingApp(temp_app_root)
        adapter             = attach_test_channel(app)
        adapter.http_sender = OneBotHttpSender(str(upstream.make_url("")), "outgoing", session)
        receipt             = DeliveryReceipt(
            expected_actions = 1,
            commit           = lambda: callbacks.append("commit"),
            rollback         = lambda: callbacks.append("rollback"),
            unknown          = lambda: callbacks.append("unknown"),
        )
        app.channel_manager.process = AsyncMock(
            return_value=message_action("review", user_id=123, receipt=receipt)
        )
        inbound = StandaloneInboundServer(
            "127.0.0.1", unused_tcp_port, "incoming", adapter._handle_inbound_event
        )
        await inbound.start()
        try:
            async with session.post(
                f"http://127.0.0.1:{unused_tcp_port}/event",
                headers = {"Authorization": "Bearer incoming"},
                json    = {
                    "post_type"   : "message",
                    "message_type": "private",
                    "user_id"     : 123,
                    "message"     : "/echo review",
                    "message_id"  : 1,
                },
            ) as response:
                assert response.status == expected_status
                if retcode == 0:
                    assert await response.json() == {}
        finally:
            await inbound.stop()
    assert len(received) == 1
    assert received[0]["message"][0]["data"]["text"] == "review"
    assert callbacks == ["commit" if retcode == 0 else "rollback"]
