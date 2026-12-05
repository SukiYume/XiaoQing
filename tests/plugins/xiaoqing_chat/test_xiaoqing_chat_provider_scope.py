"""模型提供方权限和作用域。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

import tests.helpers.xiaoqing_chat_test_support as _fixture_support
from core.interfaces import PluginCapabilities, PluginPrincipal
from core.router import command_access
from plugins.xiaoqing_chat.runtime_state import get_state
from tests.helpers.command_catalog_test_support import shipped_commands
from tests.helpers.settings_snapshot import with_settings_reader
from tests.helpers.xiaoqing_chat_test_support import provider_test_ai, set_context_principal

mock_context       = _fixture_support.mock_context
sample_group_event = _fixture_support.sample_group_event


@pytest.mark.asyncio
async def test_handle_provider_list_mode_shows_the_fallback_chain(mock_context, sample_group_event):
    from core.config import ConfigSnapshot
    from plugins.xiaoqing_chat.commands import handle_provider

    state                = get_state()
    mock_context.secrets = ConfigSnapshot(
        config  = {},
        secrets = {},
    ).secrets
    set_context_principal(mock_context, sample_group_event, group_role="admin")

    result = await handle_provider("", sample_group_event, mock_context)

    assert state.get_chat_provider("g67890") is None
    assert "LLM 模型" in result[0]["data"]["text"]
    assert "当前会话覆盖" in result[0]["data"]["text"]


@pytest.mark.asyncio
async def test_handle_provider_group_admin_switch_is_scoped_to_current_group(
    mock_context,
    sample_group_event,
):
    from plugins.xiaoqing_chat.chat_runtime import ai_route_context
    from plugins.xiaoqing_chat.commands import handle_provider

    state                = get_state()
    mock_context.secrets = {}
    set_context_principal(mock_context, sample_group_event, group_role="admin")

    result = await handle_provider("glm", sample_group_event, mock_context)
    group_a = ai_route_context(mock_context, chat_id="g67890")
    group_b = ai_route_context(mock_context, chat_id="g99999")

    assert state.get_chat_provider("g67890") == "glm"
    assert state.global_active_provider is None
    assert group_a["_provider_name"] == "glm"
    assert group_b["_provider_name"] == "deepseek"
    assert "已将当前会话模型切换到" in result[0]["data"]["text"]


def _xc_node(*path: str):
    from plugins.xiaoqing_chat.main import handle

    node = shipped_commands("xiaoqing_chat", handle)[0].catalog
    for name in path:
        node = node.resolve_child(name)
        assert node is not None, path
    return node


def _group_user(role: str, *, admin: bool = False) -> PluginPrincipal:
    return PluginPrincipal(
        kind         = "user",
        user_id      = 12345,
        group_id     = 67890,
        is_bot_admin = admin,
        group_role   = role,
    )


@pytest.mark.parametrize(
    ("path", "principal", "allowed"),
    [
        (("model",), _group_user("owner"), True),
        (("model",), _group_user("admin"), True),
        (("model",), _group_user("member"), False),
        (("model",), _group_user("unknown"), False),
        (("model",), _group_user("member", admin=True), True),
        (("model",), PluginPrincipal(kind="user", user_id=12345, is_private=True), False),
        (
            ("model",),
            PluginPrincipal(kind="user", user_id=12345, is_private=True, is_bot_admin=True),
            True,
        ),
        (("model", "global"), _group_user("owner"), False),
        (("model", "global"), _group_user("member", admin=True), True),
    ],
)
def test_model_switching_authorizes_the_current_principal(path, principal, allowed):
    """谁能查看和切换模型写在 plugin.json 里，由 Core 的 command_access 在调用插件前判断。"""

    assert (command_access(_xc_node(*path), principal) is None) is allowed


@pytest.mark.asyncio
async def test_handle_provider_global_switch_is_separate_from_session_switch(
    mock_context,
    sample_group_event,
):
    from plugins.xiaoqing_chat.chat_runtime import ai_route_context
    from plugins.xiaoqing_chat.commands import handle_provider

    state                = get_state()
    mock_context.secrets = {}
    set_context_principal(
        mock_context,
        sample_group_event,
        group_role   = "member",
        is_bot_admin = True,
    )

    allowed = await handle_provider("global glm", sample_group_event, mock_context)
    other_group = ai_route_context(mock_context, chat_id="g99999")
    await handle_provider("deepseek", sample_group_event, mock_context)
    local = ai_route_context(mock_context, chat_id="g67890")
    await handle_provider("default", sample_group_event, mock_context)
    inherited = ai_route_context(mock_context, chat_id="g67890")
    await handle_provider("global default", sample_group_event, mock_context)
    reset_global = ai_route_context(mock_context, chat_id="g99999")

    assert "全局运行时模型" in allowed[0]["data"]["text"]
    assert other_group["_provider_name"] == "glm"
    assert local["_provider_name"] == "deepseek"
    assert inherited["_provider_name"] == "glm"
    assert reset_global["_provider_name"] == "deepseek"
    assert state.global_active_provider is None


@pytest.mark.asyncio
async def test_handle_provider_concurrent_groups_do_not_overwrite_each_other():
    from plugins.xiaoqing_chat.commands import handle_provider

    state  = get_state()
    config = {
        "plugins": {
            "xiaoqing_chat": {
                "ai": {
                    "model_aliases": {
                        "deepseek": "deepseek-flash",
                        "glm"     : "glm-5.2",
                    },
                }
            }
        }
    }
    event_a   = {"user_id": 1, "group_id": 10}
    event_b   = {"user_id": 2, "group_id": 20}
    context_a = with_settings_reader(
        SimpleNamespace(
            secrets = {},
            config  = config,
            principal=PluginPrincipal(kind="user", user_id=1, group_id=10, group_role="admin"),
            capabilities=PluginCapabilities(ai=provider_test_ai()),
            request_id="provider-a",
        )
    )
    context_b = with_settings_reader(
        SimpleNamespace(
            secrets = {},
            config  = config,
            principal=PluginPrincipal(kind="user", user_id=2, group_id=20, group_role="owner"),
            capabilities=PluginCapabilities(ai=provider_test_ai()),
            request_id="provider-b",
        )
    )

    await asyncio.gather(
        handle_provider("glm", event_a, context_a),
        handle_provider("deepseek", event_b, context_b),
    )

    assert state.get_chat_provider("g10") == "glm"
    assert state.get_chat_provider("g20") == "deepseek"


def test_config_file_loader_surfaces_validation_error(tmp_path):
    import json

    from plugins.xiaoqing_chat.config.config import load_xiaoqing_chat_config

    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "xiaoqing_config.json").write_text(
        json.dumps({"max_generation_inflight_per_chat": 0}),
        encoding="utf-8",
    )

    with pytest.raises(ValidationError):
        load_xiaoqing_chat_config(context_config={}, plugin_dir=tmp_path)


def test_behavior_file_rejects_a_second_ai_registry(tmp_path):
    from plugins.xiaoqing_chat.config.config import load_xiaoqing_chat_config

    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "xiaoqing_config.json").write_text(
        '{"ai": {"routes": {}}}', encoding="utf-8"
    )
    with pytest.raises(ValueError, match="AI routes belong in config.plugins.xiaoqing_chat.ai"):
        load_xiaoqing_chat_config(context_config={}, plugin_dir=tmp_path)


@pytest.mark.asyncio
async def test_current_chat_command_views_show_only_its_history_and_settings(
    mock_context, sample_group_event
):
    from core.message import PluginRequest
    from plugins.xiaoqing_chat import main
    from plugins.xiaoqing_chat.runtime_state import bound_state

    set_context_principal(mock_context, sample_group_event, group_role="admin")
    state = bound_state(mock_context)
    for scope in ("g67890", "u12345"):
        state.memory_store.append(scope, role="user", name="甲", content="本地记录")

    async def command(args):
        request = PluginRequest(command="xc", args=args, event=sample_group_event)
        return (await main.handle(request, mock_context))[0]["data"]["text"]

    assert "上下文消息数: 1" in await command("统计")
    settings = await command("配置")
    assert "插件配置概要" in settings and "test_key" not in settings
    assert "深度对话模式" in await command("brain")
    assert "表达" in await command("expression")
    assert "黑话" in await command("jargon")
    assert "使用方法" in await command("记忆")
    assert "未找到相关记忆" in await command("记忆 天气")
