"""URL 过滤、上下文和线性事件流。"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.plugin_execution import PluginExecutionGate
from core.router import CommandSpec
from tests.helpers.assertions import logged_events
from tests.helpers.asyncio_tools import BlockingConcurrencyProbe


class TestProcessEventLinearFlow:
    """从实际事件入口验证会话、命令、预览和聊天的路由优先级。"""

    @pytest.fixture
    def event_template(self):
        def _build(**overrides):
            base = {
                "post_type"   : "message",
                "message_type": "group",
                "user_id"     : 12345,
                "group_id"    : 67890,
                "self_id"     : 11111,
                "message"     : "",
            }
            base.update(overrides)
            return base

        return _build

    @pytest.mark.asyncio
    async def test_private_url_policy_blocks_local_and_unavailable_provider_returns_no_reply(
        self, dispatcher, event_template
    ):
        handler                                     = AsyncMock()
        dispatcher.plugin_registry.get.return_value = SimpleNamespace(
            module=SimpleNamespace(handle=handler)
        )
        event = event_template(message_type="private", message="http://localhost/private")
        event.pop("group_id")
        assert await dispatcher.handle_event(event) == []
        handler.assert_not_awaited()
        dispatcher.plugin_registry.get.return_value = None
        assert await dispatcher.handle_event({**event, "message": "https://example.com"}) == []

    @pytest.mark.asyncio
    async def test_group_plain_text_dropped(self, dispatcher, event_template):
        result = await dispatcher.handle_event(event_template(message="今天天气真好"))
        assert result == []

    @pytest.mark.asyncio
    async def test_group_command_prefix_executes(self, dispatcher, event_template):
        spec = CommandSpec.from_manifest(
            "echo",
            {"name": "echo", "triggers": ["echo"], "help": "echo"},
            AsyncMock(return_value=[{"type": "text", "data": {"text": "hi"}}]),
        )
        dispatcher.router.resolve.return_value = (spec, "")
        result = await dispatcher.handle_event(event_template(message="/echo"))
        assert result and result[0]["data"]["text"] == "hi"

    @pytest.mark.asyncio
    async def test_group_url_only_invokes_url_parser_when_group_processing_enabled(
        self, dispatcher, event_template, caplog
    ):
        dispatcher.config_provider.config["require_bot_name_in_group"] = False
        url_parser                                                     = MagicMock()
        url_parser.module.handle                                       = AsyncMock(
            return_value=[{"type": "text", "data": {"text": "parsed"}}]
        )
        observer = SimpleNamespace(module=SimpleNamespace(observe_message=AsyncMock()))
        dispatcher.config_provider.config["plugins"]["smalltalk_provider"] = "xiaoqing_chat"
        dispatcher.plugin_registry.get.side_effect                         = {
            "url_parser"   : url_parser,
            "xiaoqing_chat": observer,
        }.get
        signed_url = "https://example.test/resource?access_token=synthetic-link-value"
        with caplog.at_level(logging.INFO):
            result = await dispatcher.handle_event(event_template(message=signed_url))
        assert result and result[0]["data"]["text"] == "parsed"
        observer.module.observe_message.assert_not_awaited()
        assert "synthetic-link-value" not in caplog.text

    @pytest.mark.asyncio
    async def test_private_plain_text_falls_to_smalltalk(self, dispatcher, event_template):
        dispatcher.router.resolve.return_value = None
        smalltalk                              = MagicMock()
        smalltalk.module.handle_smalltalk      = AsyncMock(
            return_value=[{"type": "text", "data": {"text": "嗯"}}]
        )
        dispatcher.plugin_registry.get.return_value = smalltalk
        event = event_template(message_type="private", message="在吗")
        event.pop("group_id")
        result = await dispatcher.handle_event(event)
        assert result and result[0]["data"]["text"] == "嗯"

    @pytest.mark.asyncio
    async def test_group_mute_blocks_smalltalk_only(self, dispatcher, event_template):
        dispatcher.mute_group(67890, 5.0)
        try:
            dispatcher.router.resolve.return_value = None
            smalltalk                              = MagicMock()
            smalltalk.module.handle_smalltalk      = AsyncMock(
                return_value=[{"type": "text", "data": {"text": "no"}}]
            )
            dispatcher.plugin_registry.get.return_value = smalltalk
            result = await dispatcher.handle_event(event_template(message="小青 你好"))
            assert result == []
            smalltalk.module.handle_smalltalk.assert_not_called()
        finally:
            dispatcher.unmute_group(67890)

    @pytest.mark.asyncio
    async def test_group_mute_does_not_block_command(self, dispatcher, event_template):
        dispatcher.mute_group(67890, 5.0)
        try:
            spec = CommandSpec.from_manifest(
                "echo",
                {"name": "echo", "triggers": ["echo"], "help": "echo"},
                AsyncMock(return_value=[{"type": "text", "data": {"text": "ok"}}]),
            )
            dispatcher.router.resolve.return_value = (spec, "")
            result = await dispatcher.handle_event(event_template(message="/echo"))
            assert result and result[0]["data"]["text"] == "ok"
        finally:
            dispatcher.unmute_group(67890)

    @pytest.mark.asyncio
    async def test_xiaoqing_provider_receives_group_plain_text_for_own_reply_gate(
        self, dispatcher, event_template
    ):
        dispatcher.config_provider.config["require_bot_name_in_group"]     = True
        dispatcher.config_provider.config["plugins"]["smalltalk_provider"] = "xiaoqing_chat"
        dispatcher.router.resolve.return_value                             = None
        xiaoqing                                                           = MagicMock()
        xiaoqing.module.observe_message = AsyncMock(return_value=[])
        xiaoqing.module.handle_smalltalk = AsyncMock(
            return_value=[{"type": "text", "data": {"text": "接一句"}}]
        )
        generic                         = MagicMock()
        generic.module.handle_smalltalk = AsyncMock(
            return_value=[{"type": "text", "data": {"text": "错误的通用回退"}}]
        )
        dispatcher.plugin_registry.get.side_effect = lambda name: {
            "xiaoqing_chat": xiaoqing,
            "smalltalk"    : generic,
        }.get(name)

        result = await dispatcher.handle_event(event_template(message="普通群聊消息"))

        assert result and result[0]["data"]["text"] == "接一句"
        xiaoqing.module.handle_smalltalk.assert_awaited_once()

        # 有状态的人格插件故障时宁可静默，不能让无状态 provider 冒充小青接话。
        xiaoqing.module.handle_smalltalk = AsyncMock(side_effect=RuntimeError("provider failed"))
        result = await dispatcher.handle_event(event_template(message="另一条普通群聊消息"))

        assert result == []
        generic.module.handle_smalltalk.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_unknown_command_hint_for_slash_prefix(self, dispatcher, event_template, caplog):
        dispatcher.router.resolve.return_value = None
        caplog.set_level(logging.INFO)
        result = await dispatcher.handle_event(event_template(message="/未知命令 参数"))
        assert result and "未知命令" in result[0]["data"]["text"]
        (unknown,) = logged_events(caplog, "command.unknown")
        # 日志只留命令词的长度和指纹，不留原文
        assert unknown.fields["command"] == "<redacted>"
        assert "未知命令" not in caplog.text

    @pytest.mark.asyncio
    @pytest.mark.parametrize("at_only,private", [(False, False), (True, False), (False, True)])
    async def test_name_call_gets_xiaoqing_chat_short_reply(
        self,
        dispatcher,
        event_template,
        at_only,
        private,
    ):
        """只喊一声是在看她在不在：交给 xiaoqing_chat 的短应答入口，不走完整聊天。"""

        dispatcher.config_provider.config["plugins"]["smalltalk_provider"] = "xiaoqing_chat"
        provider                                                           = MagicMock()
        provider.module.handle_smalltalk = AsyncMock(return_value=[])
        provider.module.call_bot_name_only = AsyncMock(
            return_value=[{"type": "text", "data": {"text": "在呢"}}]
        )
        dispatcher.plugin_registry.get.return_value = provider
        message = [{"type": "at", "data": {"qq": "11111"}}] if at_only else "小青"
        if private:
            event = event_template(message_type="private", message=message)
            event.pop("group_id")
        else:
            event = event_template(message=message)
        event["raw_message"] = "[CQ:at,qq=11111]" if at_only else "小青"
        result               = await dispatcher.handle_event(event)
        assert result and result[0]["data"]["text"] == "在呢"
        provider.module.call_bot_name_only.assert_awaited_once()
        provider.module.handle_smalltalk.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_group_no_prefix_with_active_session_routes_to_session(
        self, dispatcher, event_template
    ):
        dispatcher.router.resolve.return_value = None
        await dispatcher.session_manager.create(12345, 67890, "pendo")

        pendo                       = MagicMock()
        pendo.module.handle_session = AsyncMock(
            return_value=[{"type": "text", "data": {"text": "session reply"}}]
        )
        dispatcher.plugin_registry.get.return_value = pendo

        result = await dispatcher.handle_event(event_template(message="第三个选项"))
        assert result and result[0]["data"]["text"] == "session reply"

    @pytest.mark.asyncio
    async def test_active_session_preempts_resolved_global_command(
        self,
        dispatcher,
        event_template,
    ):
        await dispatcher.session_manager.create(12345, 67890, "qingssh")
        global_handler = AsyncMock(return_value=[{"type": "text", "data": {"text": "global"}}])
        dispatcher.router.resolve.return_value = (
            CommandSpec.from_manifest(
                "echo", {"name": "echo", "triggers": ["echo"], "help": "echo"}, global_handler
            ),
            "from-session",
        )
        session_handler = AsyncMock(return_value=[{"type": "text", "data": {"text": "session"}}])
        dispatcher.plugin_registry.get.return_value = SimpleNamespace(
            module=SimpleNamespace(handle_session=session_handler),
            execution_gate=None,
        )

        result = await dispatcher.handle_event(event_template(message="echo from-session"))

        assert result == [{"type": "text", "data": {"text": "session"}}]
        session_handler.assert_awaited_once()
        global_handler.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_blank_input_reaches_active_session_but_not_smalltalk(
        self,
        dispatcher,
        event_template,
    ):
        await dispatcher.session_manager.create(12345, None, "qingssh")
        dispatcher.router.resolve.return_value = None
        session_handler                        = AsyncMock(
            return_value=[{"type": "text", "data": {"text": "default accepted"}}]
        )
        dispatcher.plugin_registry.get.return_value = SimpleNamespace(
            module=SimpleNamespace(handle_session=session_handler),
            execution_gate=None,
        )
        event = event_template(message_type="private", message=" ")
        event.pop("group_id")

        result = await dispatcher.handle_event(event)

        assert result == [{"type": "text", "data": {"text": "default accepted"}}]
        session_handler.assert_awaited_once()

        await dispatcher.session_manager.delete(12345, None)
        result = await dispatcher.handle_event(event)
        assert result == []

    @pytest.mark.asyncio
    async def test_provider_events_use_the_same_sequential_gate(
        self, dispatcher, sample_message_context
    ):
        gate    = PluginExecutionGate("sequential")
        entered = asyncio.Event()
        release = asyncio.Event()
        probe   = BlockingConcurrencyProbe(entered, release)

        dispatcher.plugin_registry.get.return_value = SimpleNamespace(
            module=SimpleNamespace(observe_message=probe.run),
            execution_gate=gate,
        )

        first = asyncio.create_task(
            dispatcher._call_provider(
                "stateful",
                "observe_message",
                sample_message_context,
            )
        )
        await entered.wait()
        second = asyncio.create_task(
            dispatcher._call_provider(
                "stateful",
                "observe_message",
                sample_message_context,
            )
        )
        await asyncio.sleep(0)
        assert probe.maximum_active == 1

        release.set()
        await asyncio.gather(first, second)
        assert probe.maximum_active == 1

    @pytest.mark.asyncio
    async def test_provider_failure_logs_only_correlated_redacted_diagnostics(
        self,
        dispatcher,
        sample_message_context,
        caplog,
    ):
        canary = "PROVIDER_SECRET"

        async def observe_message(*_args):
            raise RuntimeError(
                f"Authorization: Bearer {canary} "
                f"https://user:password@example.test/{canary} "
                rf"C:\private\{canary}.txt"
            )

        dispatcher.plugin_registry.get.return_value = SimpleNamespace(
            module=SimpleNamespace(observe_message=observe_message),
            execution_gate=PluginExecutionGate("parallel"),
        )

        with caplog.at_level(logging.ERROR):
            result = await dispatcher._call_provider(
                "stateful",
                "observe_message",
                sample_message_context,
            )

        log_text = "\n".join(record.getMessage() for record in caplog.records)
        assert result is None
        [logged] = logged_events(caplog, "public_error")
        assert logged.fields["component"] == "dispatcher.provider"
        assert logged.fields["category"] == "internal"
        assert canary not in log_text
        assert "user:password" not in log_text
        assert "C:\\private" not in log_text
