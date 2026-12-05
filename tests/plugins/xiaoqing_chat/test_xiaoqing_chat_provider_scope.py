"""模型提供方权限和作用域。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

import tests.helpers.xiaoqing_chat_test_support as _fixture_support
from core.message import PluginRequest
from core.router import command_access
from plugins.xiaoqing_chat.config.config import XiaoQingChatConfig
from plugins.xiaoqing_chat.planning.pfc_state import PFCConversationState
from plugins.xiaoqing_chat.runtime_state import bound_state, get_state
from tests.helpers.command_catalog_test_support import shipped_commands
from tests.helpers.settings_snapshot import with_settings_reader
from tests.helpers.xiaoqing_chat_test_support import (
    GROUP_GATE_OPEN,
    PluginCapabilities,
    PluginPrincipal,
    ScriptedChatModel,
    chat_message_event,
    plan_answer,
    provider_test_ai,
    scripted_chat_context,
    set_context_principal,
    settle_chat_background,
)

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


def test_provider_resolution_prunes_removed_provider_overrides() -> None:
    from plugins.xiaoqing_chat.runtime_state import ChatRuntimeState

    state = ChatRuntimeState()
    state.set_chat_provider("g1", "removed")
    state.set_chat_provider("g2", "still-present")
    state.set_global_provider("removed")

    resolved = state.resolve_provider_name(
        "g1",
        ["default-provider", "still-present"],
        "default-provider",
    )

    assert resolved == "default-provider"
    assert state.global_active_provider is None
    assert state.get_chat_provider("g1") is None
    assert state.get_chat_provider("g2") == "still-present"


def test_chat_id_requires_group_or_user_identifier():
    from plugins.xiaoqing_chat.chat_event import event_chat_id

    with pytest.raises(ValueError, match="missing chat identifier"):
        event_chat_id({"message_id": 1})


@pytest.mark.asyncio
async def test_smalltalk_new_user_turn_clears_sticky_pfc_ended_before_planner_runs(
    mock_context, sample_group_event
):
    from plugins.xiaoqing_chat.handlers import handle_smalltalk

    chat_id = "g67890"
    model = ScriptedChatModel(plan=plan_answer("wait", "再观察"))
    scripted_chat_context(mock_context, model, GROUP_GATE_OPEN)
    # 上一轮以告别结束，规划器状态里留着“已结束”。
    bound_state(mock_context).pfc_state_store.set_state(
        chat_id,
        PFCConversationState(
            chat_id                      = chat_id,
            ended                        = True,
            last_successful_reply_action = "say_goodbye",
        ),
    )

    result = await handle_smalltalk(
        PluginRequest(text="新消息", event=chat_message_event(sample_group_event, "新消息")),
        mock_context,
    )

    # 对方的新消息让规划器重新开始：规划器真的被问了一次，而不是直接回“已结束”。
    assert result == []
    assert len(model.calls_of("plan")) == 1
    await settle_chat_background(mock_context, model)


def test_default_model_tracks_available_route_order_without_a_separate_default():
    from core.ai import AIModelInfo
    from plugins.xiaoqing_chat.chat_runtime import ai_route_context

    models = [
        AIModelInfo("chatgpt", "openai", "chat-latest", ("text",)),
        AIModelInfo("deepseek-flash", "deepseek", "deepseek-flash", ("text",)),
    ]
    context = with_settings_reader(
        SimpleNamespace(
            config={
                "plugins": {
                    "xiaoqing_chat": {
                        "ai": {
                            "model_aliases": {"deepseek": "deepseek-flash"},
                        }
                    }
                }
            },
            secrets      = {},
            capabilities = PluginCapabilities(
                ai=SimpleNamespace(
                    list_models=lambda *args, **kwargs: tuple(models),
                )
            ),
        )
    )
    assert ai_route_context(context)["_default"] == "chatgpt"
    # Core omits the first entry while its provider has no key.
    models.pop(0)
    resolved = ai_route_context(context)
    assert resolved["_default"] == "deepseek"
    assert resolved["_profile"] == "deepseek-flash"
    assert resolved["_pinned_model"] is None


@pytest.mark.parametrize(
    "payload",
    [
        {"reply_probability_base": 1.01},
        {"max_generation_inflight_global": 0},
        {"timeout_seconds": 0},
        {"max_context_size": 0},
        {"temperature": float("nan")},
        {"media": {"max_image_pixels": 0}},
        {"media": {"max_analyze_bytes": 128 * 1024 * 1024}},
        {"humanize": {"interbubble_min_seconds": 2.0, "interbubble_max_seconds": 1.0}},
        {"ban_regex": ["("]},
        {"ban_regex": ["x" * 513]},
        {"ban_regex": ["(a+)+$"]},
        {
            "keyword_reaction": {
                "regex_rules": [{"pattern": "(broken", "prompt": "never used"}],
            }
        },
    ],
)
def test_config_rejects_unsafe_numeric_and_regex_values(payload):
    with pytest.raises(ValidationError):
        XiaoQingChatConfig.model_validate(payload)


def test_config_accepts_safe_zero_disable_values_and_probability_boundaries():
    cfg = XiaoQingChatConfig.model_validate(
        {
            "reply_probability_base"        : 0.0,
            "active_topic_reply_probability": 1.0,
            "io_persist_debounce_seconds"   : 0.0,
        }
    )

    assert cfg.reply_probability_base == 0.0
    assert cfg.active_topic_reply_probability == 1.0
    assert cfg.io_persist_debounce_seconds == 0.0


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


def test_deployment_config_deep_merge_preserves_unoverridden_file_values(tmp_path):
    import json

    from plugins.xiaoqing_chat.config.config import load_xiaoqing_chat_config

    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "xiaoqing_config.json").write_text(
        json.dumps({"media": {"max_media_per_message": 3, "enable_inbound_media_context": True}}),
        encoding="utf-8",
    )
    context_config = {
        "plugins": {"xiaoqing_chat": {"media": {"enable_inbound_media_context": False}}}
    }

    loaded = load_xiaoqing_chat_config(
        context_config = context_config,
        plugin_dir     = tmp_path,
    )

    assert loaded.media.max_media_per_message == 3
    assert loaded.media.enable_inbound_media_context is False


def test_main_routes_supply_distinct_runtime_parameters(tmp_path):
    from plugins.xiaoqing_chat.config.config import load_xiaoqing_chat_config

    routes = {
        name: {
            "models"                : ["profile"],
            "temperature"           : 0.1 * index,
            "top_p"                 : 0.8,
            "max_tokens"            : 1000 * index,
            "timeout_seconds"       : index + 3,
            "total_timeout_seconds" : index + 10,
            "max_retry"             : index,
            "retry_interval_seconds": index / 10,
        }
        for index, name in enumerate(("chat", "reasoning", "checker", "vision"), 1)
    }
    config = {"plugins": {"xiaoqing_chat": {"ai": {"routes": routes}}}}
    cfg = load_xiaoqing_chat_config(context_config=config, plugin_dir=tmp_path)
    for name, route in routes.items():
        assert cfg.llm_config(name).as_kwargs() == {
            key: value for key, value in route.items() if key != "models"
        }
    routes["chat"]["temperature"] = 0.99
    updated = load_xiaoqing_chat_config(context_config=config, plugin_dir=tmp_path)
    assert updated.llm_config("chat").temperature == 0.99
    assert cfg.llm_config("chat").temperature == 0.1


def test_behavior_file_rejects_a_second_ai_registry(tmp_path):
    from plugins.xiaoqing_chat.config.config import load_xiaoqing_chat_config

    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "xiaoqing_config.json").write_text(
        '{"ai": {"routes": {}}}', encoding="utf-8"
    )
    with pytest.raises(ValueError, match="AI routes belong in config.plugins.xiaoqing_chat.ai"):
        load_xiaoqing_chat_config(context_config={}, plugin_dir=tmp_path)
