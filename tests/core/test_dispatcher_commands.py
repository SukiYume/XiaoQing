"""禁言、命令执行和会话错误。"""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from core.delivery import CommandOutcome
from core.dispatcher import Dispatcher, MessageContext
from core.plugin_execution import (
    PluginExecutionClosed,
    PluginExecutionGate,
    PluginExecutionOverloaded,
    PluginExecutionTimeout,
    PluginExecutionUnavailable,
)
from core.public_errors import PUBLIC_ERROR_PREFIX
from core.router import CommandCatalogNode, CommandSpec
from tests.helpers.assertions import logged_events, public_error_reply


@pytest.fixture
def wall_clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """分发器静音按 ``time.time()`` 计时：在标准库边界上换成可拨动的时钟，列表里放当前秒数。"""

    now = [1_000_000.0]
    monkeypatch.setattr(time, "time", lambda: now[0])
    return now


class TestDispatcherMuteControl:
    """Dispatcher 静音控制测试"""

    def test_expiration_keeps_the_other_groups_active_mute(
        self,
        dispatcher: Dispatcher,
        wall_clock: list[float],
    ):
        """短期禁言到期后，同一时刻的长期禁言仍然有效。"""

        dispatcher.mute_group(111, 1.0)
        dispatcher.mute_group(222, 5.0)
        wall_clock[0] += 120

        assert dispatcher.is_muted(222) is True
        assert not dispatcher.is_muted(111)
        assert dispatcher.get_mute_remaining(111) == 0


class TestExecuteCommand:
    """_execute_command 测试"""

    @pytest.mark.asyncio
    async def test_admin_only_denied(
        self,
        dispatcher: Dispatcher,
        sample_message_context: MessageContext,
    ):
        """测试管理员命令权限检查"""
        dispatcher.identity_service.load_admins({})

        handler = AsyncMock()
        spec    = CommandSpec.from_manifest(
            "admin",
            {
                "name"      : "reload",
                "triggers"  : ["reload"],
                "help"      : "重载",
                "priority"  : 0,
                "permission": "bot_admin",
            },
            handler,
        )

        result = await dispatcher._execute_command((spec, ""), sample_message_context)
        assert result is not None
        assert result[0]["data"]["text"] == "权限不足"
        handler.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("replacement_loaded", [False, True])
    async def test_resolved_command_never_runs_after_its_execution_gate_closes(
        self,
        dispatcher: Dispatcher,
        sample_message_context: MessageContext,
        replacement_loaded: bool,
    ) -> None:
        """已解析的命令仍须通过注册它的执行门。"""

        old_gate = PluginExecutionGate("parallel", plugin_name="stateful")
        new_gate = PluginExecutionGate("parallel", plugin_name="stateful")
        old_handler = AsyncMock(return_value=[{"type": "text", "data": {"text": "stale"}}])
        old_spec = CommandSpec.from_manifest(
            "stateful",
            {"name": "work", "triggers": ["work"], "help": "work"},
            old_handler,
            old_gate,
        )

        # 路由已取到命令，插件在实际准入前关闭了执行门。
        await old_gate.close()
        dispatcher.plugin_registry.get.return_value = (
            SimpleNamespace(execution_gate=new_gate) if replacement_loaded else None
        )

        result = await dispatcher._execute_command(
            (old_spec, ""),
            sample_message_context,
        )

        assert result is not None
        (segment,) = result
        assert sample_message_context.request_id in segment["data"]["text"]
        assert PUBLIC_ERROR_PREFIX not in segment["data"]["text"]
        old_handler.assert_not_awaited()
        assert new_gate.drained is True

    @pytest.mark.asyncio
    async def test_execution_refusals_name_the_state_and_carry_the_request_id(
        self,
        dispatcher: Dispatcher,
        sample_message_context: MessageContext,
    ) -> None:
        """执行门的几种拒绝是预期状态：各说各的状态，带 request id，不当成公开错误。"""

        refusals = (
            PluginExecutionTimeout("timed out"),
            PluginExecutionClosed("unloading"),
            PluginExecutionOverloaded("queue full"),
            PluginExecutionUnavailable("temporarily unavailable"),
        )
        command_texts: list[str] = []
        session_texts: list[str] = []
        for refusal in refusals:
            await dispatcher.session_manager.create(12345, 67890, "busy")
            spec = CommandSpec.from_manifest(
                "busy",
                {"name": "work", "triggers": ["work"], "help": "work"},
                AsyncMock(side_effect=refusal),
            )
            dispatcher.plugin_registry.get.return_value = SimpleNamespace(
                module=SimpleNamespace(handle_session=AsyncMock(side_effect=refusal)),
                execution_gate=None,
            )
            command = await dispatcher._execute_command((spec, ""), sample_message_context)
            session = await dispatcher._try_handle_session(sample_message_context)
            assert command is not None and session is not None
            command_texts.extend(segment["data"]["text"] for segment in command)
            session_texts.extend(segment["data"]["text"] for segment in session)

        texts = command_texts + session_texts
        assert len(set(texts)) == len(texts) == 2 * len(refusals)
        assert all(sample_message_context.request_id in text for text in texts)
        assert not any(PUBLIC_ERROR_PREFIX in text for text in texts)

    @pytest.mark.asyncio
    async def test_unexpected_command_error_uses_redacted_public_response(
        self,
        dispatcher: Dispatcher,
        sample_message_context: MessageContext,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        canary                   = "DISPATCHER_SECRET"
        dispatcher.build_context = Mock(
            side_effect=lambda _plugin, _user, _group, request_id, principal: SimpleNamespace(
                request_id = request_id,
                secrets    = {"token": canary},
                principal  = principal,
            )
        )
        handler = AsyncMock(
            side_effect=RuntimeError(f"Authorization: Bearer {canary} C:\\private\\{canary}.txt")
        )
        spec = CommandSpec.from_manifest(
            "public_demo", {"name": "demo", "triggers": ["demo"], "help": "demo"}, handler
        )

        with caplog.at_level("ERROR"):
            result = await dispatcher._execute_command((spec, ""), sample_message_context)

        assert result is not None
        assert getattr(result, "command_outcome", None) == CommandOutcome("error")
        response_text = result[0]["data"]["text"]
        log_text      = "\n".join(record.getMessage() for record in caplog.records)
        assert public_error_reply(response_text)["request_id"] == sample_message_context.request_id
        assert {record.request_id for record in caplog.records} == {
            sample_message_context.request_id
        }
        [logged] = logged_events(caplog, "public_error")
        assert logged.fields["component"] == "dispatcher.command.public_demo.demo"
        assert logged.fields["error"] == "RuntimeError"
        assert canary not in response_text
        assert canary not in log_text


@pytest.mark.asyncio
async def test_unexpected_session_error_is_redacted_and_closes_session(
    dispatcher: Dispatcher,
    sample_message_context: MessageContext,
    caplog: pytest.LogCaptureFixture,
) -> None:
    canary = "SESSION_SECRET"
    await dispatcher.session_manager.create(12345, 67890, "public_session")

    plugin = SimpleNamespace(
        module=SimpleNamespace(
            handle_session=AsyncMock(
                side_effect=RuntimeError(f"https://user:{canary}@example.test/?token={canary}")
            )
        ),
        execution_gate=None,
    )
    dispatcher.plugin_registry.get.return_value = plugin
    context                                     = SimpleNamespace(
        request_id = sample_message_context.request_id,
        secrets    = {"password": canary},
    )
    dispatcher.build_context = Mock(return_value=context)

    with caplog.at_level("ERROR"):
        result = await dispatcher._try_handle_session(sample_message_context)

    assert result is not None
    response_text = result[0]["data"]["text"]
    log_text      = "\n".join(record.getMessage() for record in caplog.records)
    assert public_error_reply(response_text)["request_id"] == sample_message_context.request_id
    assert canary not in response_text
    assert canary not in log_text
    assert not await dispatcher.session_manager.exists(12345, 67890)


@pytest.mark.asyncio
async def test_session_continuation_obeys_published_command_contexts(
    dispatcher: Dispatcher,
    sample_message_context: MessageContext,
) -> None:
    await dispatcher.session_manager.create(12345, 67890, "private_tool")

    close_session = AsyncMock()
    handle_session = AsyncMock(return_value=[{"type": "text", "data": {"text": "secret"}}])
    dispatcher.plugin_registry.get.return_value = SimpleNamespace(
        module=SimpleNamespace(close_session=close_session, handle_session=handle_session),
        execution_gate=None,
    )
    dispatcher.router.get_command_catalog.return_value = (
        CommandCatalogNode(
            code      = "private_tool.run",
            plugin    = "private_tool",
            path      = ("run",),
            name      = "run",
            aliases   = (),
            help_text = "run",
            usage     = "/run",
            contexts  = ("private",),
        ),
    )

    result = await dispatcher._try_handle_session(sample_message_context)

    assert result == [
        {"type": "text", "data": {"text": "你在这里已经不能再用这个功能，会话已关闭"}}
    ]
    close_session.assert_awaited_once()
    assert not await dispatcher.session_manager.exists(12345, 67890)
    handle_session.assert_not_awaited()


@pytest.mark.asyncio
async def test_session_closes_once_the_user_loses_the_commands_permission(
    dispatcher: Dispatcher,
    sample_message_context: MessageContext,
) -> None:
    """会话每次继续都和命令同一处判断：plugin.json 声明只给 Bot 管理员，撤权后会话关闭。"""

    plugin_name = "declared_privileged_tool"
    await dispatcher.session_manager.create(12345, 67890, plugin_name)

    dispatcher.identity_service.load_admins({})
    close_session = AsyncMock()
    handle_session = AsyncMock(return_value=[{"type": "text", "data": {"text": "secret"}}])
    dispatcher.plugin_registry.get.return_value = SimpleNamespace(
        module=SimpleNamespace(close_session=close_session, handle_session=handle_session),
        execution_gate=None,
    )
    dispatcher.router.get_command_catalog.return_value = (
        CommandCatalogNode(
            code       = f"{plugin_name}.run",
            plugin     = plugin_name,
            path       = ("run",),
            name       = "run",
            aliases    = (),
            help_text  = "run",
            usage      = "/run",
            permission = "bot_admin",
            contexts   = ("group",),
        ),
    )

    result = await dispatcher._try_handle_session(sample_message_context)

    assert result == [
        {"type": "text", "data": {"text": "你在这里已经不能再用这个功能，会话已关闭"}}
    ]
    close_session.assert_awaited_once()
    handle_session.assert_not_awaited()

    dispatcher.identity_service.load_admins({"admin_user_ids": [12345]})
    await dispatcher.session_manager.create(12345, 67890, plugin_name)
    close_session.reset_mock()
    result = await dispatcher._try_handle_session(sample_message_context)
    assert result == [{"type": "text", "data": {"text": "secret"}}]
    close_session.assert_not_awaited()
