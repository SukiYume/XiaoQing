"""禁言、命令执行和会话错误。"""

from __future__ import annotations

import asyncio
import logging
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.runtime.dispatcher import Dispatcher
from core.runtime.plugin_execution import PluginExecutionGate
from core.sdk.delivery import CommandOutcome
from core.sdk.execution import (
    PluginExecutionClosed,
    PluginExecutionOverloaded,
    PluginExecutionTimeout,
    PluginExecutionUnavailable,
)
from core.sdk.plugin_base import segments
from core.sdk.public_errors import PUBLIC_ERROR_PREFIX
from core.sdk.router import CommandSpec
from core.shared.log import log_scope
from tests.helpers.assertions import logged_events, message_event, public_error_reply
from tests.helpers.asyncio_tools import BlockingConcurrencyProbe


@pytest.fixture
def wall_clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """分发器静音按 ``time.time()`` 计时：在标准库边界上换成可拨动的时钟，列表里放当前秒数。"""

    now = [1_000_000.0]
    monkeypatch.setattr(time, "time", lambda: now[0])
    return now


class TestDispatcherMuteControl:
    """Dispatcher 静音控制测试"""

    def test_expiration_keeps_the_other_groups_active_mute(
        self, dispatcher: Dispatcher, wall_clock: list[float]
    ):
        """短期禁言到期后，同一时刻的长期禁言仍然有效。"""

        dispatcher.mute_group(111, 1.0)
        dispatcher.mute_group(222, 5.0)
        wall_clock[0] += 120

        assert dispatcher.is_muted(222) is True
        assert not dispatcher.is_muted(111)
        assert dispatcher.get_mute_remaining(111) == 0


def _command(dispatcher, handler, *, gate=None, **policy):
    manifest = {"name": "run", "triggers": ["run"], "help": "run", **policy}
    spec = CommandSpec.from_manifest("demo", manifest, handler, gate)
    dispatcher.router.resolve.return_value = (spec, "")
    dispatcher.router.get_command_catalog.return_value = (spec.catalog,)


async def _dispatch(dispatcher, message="/run"):
    with log_scope("group-request"):
        return await dispatcher.handle_event(
            message_event({"user_id": 12345, "group_id": 67890, "message": message})
        )


async def _session(dispatcher, handler):
    module = SimpleNamespace(handle_session=handler, close_session=AsyncMock())
    dispatcher.plugin_registry.get.return_value = SimpleNamespace(
        module=module, execution_gate=None
    )
    await dispatcher.session_manager.create(12345, 67890, "demo")
    return module


@pytest.mark.parametrize("policy", [{"contexts": ["private"]}, {"permission": "bot_admin"}])
async def test_command_and_live_session_recheck_access(dispatcher, policy):
    dispatcher.identity_service.load_admins({})
    handler = AsyncMock(return_value=segments("secret"))
    _command(dispatcher, handler, **policy)
    denied = await _dispatch(dispatcher)
    assert denied.command_outcome == CommandOutcome("error")
    module = await _session(dispatcher, handler)
    assert await _dispatch(dispatcher, "继续") != segments("secret")
    module.close_session.assert_awaited_once()
    assert not await dispatcher.session_manager.exists(12345, 67890)
    handler.assert_not_awaited()

    if "permission" in policy:
        dispatcher.identity_service.load_admins({"admin_user_ids": ["qq:12345"]})
        await _session(dispatcher, handler)
        assert await _dispatch(dispatcher, "继续") == segments("secret")
        handler.assert_awaited_once()


async def test_command_of_a_closed_gate_is_refused_with_the_request_id(dispatcher):
    gate = PluginExecutionGate("parallel", plugin_name="demo")
    handler = AsyncMock()
    _command(dispatcher, handler, gate=gate)
    await gate.close()
    result = await _dispatch(dispatcher)
    assert result.command_outcome == CommandOutcome("error")
    assert "group-request" in result[0]["data"]["text"]
    handler.assert_not_awaited()


@pytest.mark.parametrize("session", [False, True], ids=["command", "session"])
async def test_execution_refusals_preserve_request_and_status(dispatcher, session):
    refusals = (
        PluginExecutionTimeout,
        PluginExecutionClosed,
        PluginExecutionOverloaded,
        PluginExecutionUnavailable,
    )
    handler = AsyncMock(side_effect=[exc("unavailable") for exc in refusals])
    _command(dispatcher, handler)
    if session:
        await _session(dispatcher, handler)
    replies  = [await _dispatch(dispatcher) for _ in refusals]
    messages = {reply[0]["data"]["text"] for reply in replies}
    assert len(messages) == len(refusals)
    assert all("group-request" in text and PUBLIC_ERROR_PREFIX not in text for text in messages)
    assert all(reply.command_outcome == CommandOutcome("error") for reply in replies)


@pytest.mark.parametrize("session", [False, True], ids=["command", "session"])
async def test_unexpected_error_is_correlated_and_redacted(dispatcher, caplog, session):
    canary                   = "DISPATCHER_SECRET"
    dispatcher.build_context = lambda plugin, user, group, request_id, principal: SimpleNamespace(
        request_id=request_id, secrets={"password": canary}, principal=principal
    )
    handler = AsyncMock(
        side_effect=RuntimeError(
            f"Authorization: Bearer {canary} https://user:{canary}@example.test/?token={canary}"
            rf" C:\private\{canary}.txt"
        )
    )
    _command(dispatcher, handler)
    if session:
        await _session(dispatcher, handler)
    with caplog.at_level(logging.ERROR):
        result = await _dispatch(dispatcher)

    assert result.command_outcome == CommandOutcome("error")
    text = result[0]["data"]["text"]
    [logged] = logged_events(caplog, "public_error")
    assert public_error_reply(text)["request_id"] == "group-request"
    assert {record.request_id for record in caplog.records} == {"group-request"}
    component = "session.demo" if session else "command.demo.run"
    assert logged.fields["component"] == f"dispatcher.{component}"
    assert logged.fields["error"] == "RuntimeError"
    assert canary not in text + caplog.text
    assert not await dispatcher.session_manager.exists(12345, 67890)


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

    async def test_private_url_policy_blocks_local_and_unavailable_provider_returns_no_reply(
        self, dispatcher, event_template
    ):
        handler                                     = AsyncMock()
        dispatcher.plugin_registry.get.return_value = SimpleNamespace(
            module=SimpleNamespace(handle=handler)
        )
        event = event_template(message_type="private", message="http://localhost/private")
        event.pop("group_id")
        assert await dispatcher.handle_event(message_event(event)) == []
        handler.assert_not_awaited()
        dispatcher.plugin_registry.get.return_value = None
        assert (
            await dispatcher.handle_event(
                message_event({**event, "message": "https://example.com"})
            )
            == []
        )

    async def test_group_plain_text_dropped(self, dispatcher, event_template):
        result = await dispatcher.handle_event(
            message_event(event_template(message="今天天气真好"))
        )
        assert result == []

    @pytest.mark.parametrize("muted", [False, True])
    async def test_group_command_during_mute(self, dispatcher, muted):
        if muted:
            dispatcher.mute_group(67890, 2)
        _command(dispatcher, AsyncMock(return_value=segments("ok")))
        assert await _dispatch(dispatcher) == segments("ok")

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
            result = await dispatcher.handle_event(
                message_event(event_template(message=signed_url))
            )
        assert result and result[0]["data"]["text"] == "parsed"
        observer.module.observe_message.assert_not_awaited()
        assert "synthetic-link-value" not in caplog.text

    async def test_private_plain_text_falls_to_smalltalk(self, dispatcher, event_template):
        dispatcher.router.resolve.return_value = None
        smalltalk                              = MagicMock()
        smalltalk.module.handle_smalltalk      = AsyncMock(
            return_value=[{"type": "text", "data": {"text": "嗯"}}]
        )
        dispatcher.plugin_registry.get.return_value = smalltalk
        event = event_template(message_type="private", message="在吗")
        event.pop("group_id")
        result = await dispatcher.handle_event(message_event(event))
        assert result and result[0]["data"]["text"] == "嗯"

    async def test_group_mute_blocks_smalltalk_only(self, dispatcher, event_template):
        dispatcher.mute_group(67890, 5.0)
        try:
            dispatcher.router.resolve.return_value = None
            smalltalk                              = MagicMock()
            smalltalk.module.handle_smalltalk      = AsyncMock(
                return_value=[{"type": "text", "data": {"text": "no"}}]
            )
            dispatcher.plugin_registry.get.return_value = smalltalk
            result                                      = await dispatcher.handle_event(
                message_event(event_template(message="小青 你好"))
            )
            assert result == []
            smalltalk.module.handle_smalltalk.assert_not_called()
        finally:
            dispatcher.unmute_group(67890)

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

        result = await dispatcher.handle_event(
            message_event(event_template(message="普通群聊消息"))
        )

        assert result and result[0]["data"]["text"] == "接一句"
        xiaoqing.module.handle_smalltalk.assert_awaited_once()

        # 有状态的人格插件故障时宁可静默，不能让无状态 provider 冒充小青接话。
        xiaoqing.module.handle_smalltalk = AsyncMock(side_effect=RuntimeError("provider failed"))
        result = await dispatcher.handle_event(
            message_event(event_template(message="另一条普通群聊消息"))
        )

        assert result == []
        generic.module.handle_smalltalk.assert_not_awaited()

    async def test_unknown_command_hint_for_slash_prefix(self, dispatcher, event_template, caplog):
        dispatcher.router.resolve.return_value = None
        caplog.set_level(logging.INFO)
        result = await dispatcher.handle_event(
            message_event(event_template(message="/未知命令 参数"))
        )
        assert result and "未知命令" in result[0]["data"]["text"]
        (unknown,) = logged_events(caplog, "command.unknown")
        # 日志只留命令词的长度和指纹，不留原文
        assert unknown.fields["command"] == "<redacted>"
        assert "未知命令" not in caplog.text

    @pytest.mark.parametrize(
        ("dispatcher", "at_only", "private"),
        [
            ({}, False, False),
            ({}, True, False),
            ({}, False, True),
            ({"bot_name": " 小青 "}, False, False),
            ({"bot_name": ""}, False, False),
            ({"bot_name": None}, False, False),
        ],
        indirect=["dispatcher"],
    )
    async def test_name_call_gets_xiaoqing_chat_short_reply(
        self, dispatcher, event_template, at_only, private
    ):
        """只喊一声是在看她在不在：交给 xiaoqing_chat 的短应答入口，不走完整聊天。

        配置的名字首尾有空白、为空或没写时，群里认的名字和别处一样按 ``resolve_bot_name`` 取。
        """

        dispatcher.config_provider.config["plugins"]["smalltalk_provider"] = "xiaoqing_chat"
        provider                                                           = MagicMock()
        provider.module.handle_smalltalk = AsyncMock(return_value=[])
        provider.module.call_bot_name_only = AsyncMock(
            return_value=[{"type": "text", "data": {"text": "在呢"}}]
        )
        dispatcher.plugin_registry.get.return_value = provider
        message = [{"type": "mention", "data": {"user_id": "11111"}}] if at_only else "小青"
        if private:
            event = event_template(message_type="private", message=message)
            event.pop("group_id")
        else:
            event = event_template(message=message)
        event["raw_message"] = "[CQ:at,qq=11111]" if at_only else "小青"
        result               = await dispatcher.handle_event(message_event(event))
        assert result and result[0]["data"]["text"] == "在呢"
        provider.module.call_bot_name_only.assert_awaited_once()
        provider.module.handle_smalltalk.assert_not_awaited()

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

        result = await dispatcher.handle_event(message_event(event_template(message="第三个选项")))
        assert result and result[0]["data"]["text"] == "session reply"

    async def test_active_session_preempts_resolved_global_command(
        self, dispatcher, event_template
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
            module=SimpleNamespace(handle_session=session_handler), execution_gate=None
        )

        result = await dispatcher.handle_event(
            message_event(event_template(message="echo from-session"))
        )

        assert result == [{"type": "text", "data": {"text": "session"}}]
        session_handler.assert_awaited_once()
        global_handler.assert_not_awaited()

    async def test_blank_input_reaches_active_session_but_not_smalltalk(
        self, dispatcher, event_template
    ):
        await dispatcher.session_manager.create(12345, None, "qingssh")
        dispatcher.router.resolve.return_value = None
        session_handler                        = AsyncMock(
            return_value=[{"type": "text", "data": {"text": "default accepted"}}]
        )
        dispatcher.plugin_registry.get.return_value = SimpleNamespace(
            module=SimpleNamespace(handle_session=session_handler), execution_gate=None
        )
        event = event_template(message_type="private", message=" ")
        event.pop("group_id")

        result = await dispatcher.handle_event(message_event(event))

        assert result == [{"type": "text", "data": {"text": "default accepted"}}]
        session_handler.assert_awaited_once()

        await dispatcher.session_manager.delete(12345, None)
        result = await dispatcher.handle_event(message_event(event))
        assert result == []

    async def test_provider_events_use_the_same_sequential_gate(self, dispatcher):
        gate    = PluginExecutionGate("sequential")
        entered = asyncio.Event()
        release = asyncio.Event()
        probe   = BlockingConcurrencyProbe(entered, release)

        dispatcher.plugin_registry.get.return_value = SimpleNamespace(
            module=SimpleNamespace(observe_message=probe.run), execution_gate=gate
        )

        first = asyncio.create_task(_dispatch(dispatcher, "旁听消息"))
        await entered.wait()
        second = asyncio.create_task(_dispatch(dispatcher, "旁听消息"))
        await asyncio.sleep(0)
        assert probe.maximum_active == 1

        release.set()
        await asyncio.gather(first, second)
        assert probe.maximum_active == 1

    async def test_provider_failure_logs_only_correlated_redacted_diagnostics(
        self, dispatcher, caplog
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
            result = await _dispatch(dispatcher, "旁听消息")

        log_text = "\n".join(record.getMessage() for record in caplog.records)
        assert result == []
        [logged] = logged_events(caplog, "public_error")
        assert logged.fields["component"] == "dispatcher.provider"
        assert logged.fields["category"] == "internal"
        assert canary not in log_text
        assert "user:password" not in log_text
        assert "C:\\private" not in log_text
