"""插件身份、能力和服务边界。"""

from __future__ import annotations

import asyncio
import copy
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from core.app import XiaoQingApp
from core.sdk.interfaces import DeliveryTarget, PluginPrincipal
from core.sdk.message import PluginRequest
from core.sdk.plugin_base import segments
from core.sdk.router import command_access
from core.shared.config import materialize_snapshot_value
from plugins.xiaoqing_chat.runtime_state import ChatRuntimeState, get_state
from tests.helpers import group_scope, private_scope
from tests.helpers.app_test_support import (
    UNUSED_COMMAND_SOURCE,
    attach_test_channel,
    command_declaration,
    load_shipped_plugin,
    load_test_plugin,
    plugin_context_for,
    set_app_config,
    user_principal,
)
from tests.helpers.assertions import message_event
from tests.helpers.plugin_manager_test_support import PROBE, shipped_commands
from tests.helpers.xiaoqing_chat_test_support import reset_chat_state

pytestmark = pytest.mark.unit


CODEX_ARXIV_SERVICE = {"name": "codex.enqueue_arxiv_summary", "callback": "enqueue_arxiv_summary"}


async def _publish_secret_command(app: XiaoQingApp) -> None:
    """装入声明了 /set_secret（只给 Bot 管理员、仅私聊）的 bot_core；秘密管理能力按它授权。"""

    await load_test_plugin(
        app,
        "bot_core",
        UNUSED_COMMAND_SOURCE,
        commands=[command_declaration("set_secret", permission="bot_admin", contexts=("private",))],
    )


async def _publish_codex_command(app: XiaoQingApp) -> None:
    """只声明 /codex（只给 Bot 管理员）的 codex 插件；Codex 能力按它授权。"""

    await load_test_plugin(
        app,
        "codex",
        UNUSED_COMMAND_SOURCE,
        commands=[command_declaration("codex", permission="bot_admin")],
    )


VOICE_SOURCE = """
from tests.helpers.plugin_manager_test_support import PROBE

async def synthesize(value, context):
    PROBE.log("synthesize").append(context)
    return [{"type": "text", "data": {"text": value}}]

async def shutdown(context):
    raise RuntimeError("shutdown failed")
"""

CHAT_REPLY_SOURCE = """
from tests.helpers.plugin_manager_test_support import PROBE

async def reply(text, context):
    PROBE.log("reply").append(context)
    return [{"type": "text", "data": {"text": f"{text}:{context.principal.user_id}"}}]
"""

# ``{result}`` 是这一代插件把请求记成什么、并交回给调用方的值。
CODEX_ENQUEUE_SOURCE = (
    UNUSED_COMMAND_SOURCE
    + """
from tests.helpers.plugin_manager_test_support import PROBE

async def enqueue_arxiv_summary(payload, context):
    PROBE.log("enqueue").append((context, payload))
    PROBE.log("enqueue_value").append("{result}")
    return "{result}"
"""
)


@pytest.fixture
def chat_runtime_state():
    """聊天插件的进程内运行状态是单例：每条用到它的测试从全新状态开始、结束后清掉。"""

    reset_chat_state()
    yield get_state()
    reset_chat_state()


async def test_app_grants_only_plugin_scoped_capabilities(temp_app_root):
    secrets = {
        "admin_user_ids": ["qq:12345"],
        "channels": {"qq": {"onebot_token": "top-level-token", "inbound_token": "inbound-token"}},
        "plugins": {
            "bot_core"     : {"own_key": "own-value"},
            "other"        : {"hidden_key": "hidden-value"},
            "xiaoqing_chat": {"chat_key": "chat-value"},
        },
    }
    (temp_app_root / "config" / "secrets.json").write_text(json.dumps(secrets), encoding="utf-8")
    app = XiaoQingApp(temp_app_root)
    attach_test_channel(app)
    await _publish_secret_command(app)
    principal = user_principal(app, 12345)

    name_only_context = plugin_context_for(app, "bot_core", principal=principal)
    assert name_only_context.capabilities.secret_admin is None

    bot_context = plugin_context_for(
        app, "bot_core", principal=principal, manifest_capabilities=frozenset({"secret_admin"})
    )
    assert set(bot_context.secrets["plugins"]) == {"bot_core"}
    assert "channels" not in bot_context.secrets
    assert bot_context.capabilities.is_bot_admin is True
    assert bot_context.capabilities.is_system is False
    assert bot_context.capabilities.secret_admin is not None
    assert bot_context.capabilities.secret_admin.get("plugins.other.hidden_key") == "hidden-value"

    ordinary_context = plugin_context_for(app, "other", principal=principal)
    assert set(ordinary_context.secrets["plugins"]) == {"other"}
    with pytest.raises(TypeError):
        ordinary_context.secrets["plugins"]["other"]["hidden_key"] = "changed"
    assert ordinary_context.capabilities.secret_admin is None
    assert ordinary_context.capabilities.channel_media is None

    media_context = plugin_context_for(
        app,
        "xiaoqing_chat",
        principal             = principal,
        manifest_capabilities = frozenset({"channel_media"}),
    )
    assert media_context.capabilities.channel_media is not None
    assert "onebot_http_base" not in media_context.config
    assert "channels" not in media_context.secrets


def test_app_rejects_forged_copied_and_mismatched_principals(temp_app_root):
    app    = XiaoQingApp(temp_app_root)
    issued = user_principal(app, 12345)
    forged = PluginPrincipal(kind="user", user_id=12345, is_bot_admin=True, is_private=True)
    foreign = XiaoQingApp(temp_app_root).identity_service.issue(kind="user", user_id=12345)
    copied      = copy.copy(issued)
    deep_copied = copy.deepcopy(issued)

    for principal in (
        forged,
        foreign,
        copied,
        deep_copied,
        PluginPrincipal(kind="scheduled_system"),
    ):
        with pytest.raises(PermissionError, match="not issued"):
            plugin_context_for(app, "test", principal=principal)

    with pytest.raises(PermissionError, match="do not match"):
        plugin_context_for(app, "test", user_id=67890, principal=issued)


async def test_app_recomputes_admin_capability_after_revocation(app):
    await _publish_secret_command(app)
    principal = user_principal(app, 12345)
    before    = plugin_context_for(
        app, "bot_core", principal=principal, manifest_capabilities=frozenset({"secret_admin"})
    )
    assert before.capabilities.is_bot_admin is True
    assert before.capabilities.secret_admin is not None

    app.identity_service.load_admins({})
    after = plugin_context_for(
        app, "bot_core", principal=principal, manifest_capabilities=frozenset({"secret_admin"})
    )
    assert after.capabilities.is_bot_admin is False
    assert after.capabilities.secret_admin is None


def test_app_issues_group_role_only_for_matching_sender(temp_app_root):
    app      = XiaoQingApp(temp_app_root)
    matching = app.identity_service.issue_user_principal(
        {"sender": {"user_id": 111, "role": "admin"}}, user_id=111, group_id=222, is_private=False
    )
    mismatched = app.identity_service.issue_user_principal(
        {"sender": {"user_id": 999, "role": "owner"}}, user_id=111, group_id=222, is_private=False
    )
    private = app.identity_service.issue_user_principal(
        {"sender": {"user_id": 111, "role": "owner"}}, user_id=111, group_id=None, is_private=True
    )

    assert matching.can_manage_group(222) is True
    assert matching.can_manage_group(333) is False
    assert mismatched.group_role == "unknown"
    assert mismatched.can_manage_group(222) is False
    assert private.group_role == "unknown"
    assert private.can_manage_group(222) is False


async def test_bot_core_secret_admin_works_with_production_context(temp_app_root):
    secrets = {
        "admin_user_ids": ["qq:12345"],
        "channels"      : {"qq": {"onebot_token": "", "inbound_token": ""}},
        "plugins"       : {"bot_core": {"managed": "before", "values": [1, 2]}},
    }
    (temp_app_root / "config" / "secrets.json").write_text(json.dumps(secrets), encoding="utf-8")
    app = XiaoQingApp(temp_app_root)

    principal = user_principal(app, 12345)
    bot_core  = (await load_shipped_plugin(app, "bot_core")).module
    context = app.plugin_manager.build_context("bot_core", user_id=12345, principal=principal)
    secret_admin = context.capabilities.secret_admin
    assert secret_admin is not None
    assert secret_admin.get("plugins.bot_core.managed") == "before"
    detached_values = secret_admin.get("plugins.bot_core.values")
    detached_values.append(3)
    assert app.config_manager.snapshot().secrets["plugins"]["bot_core"]["values"] == (1, 2)

    result = await bot_core.handle(
        PluginRequest(
            command = "set_secret",
            args    = "plugins.bot_core.managed after",
            event   = {"user_id": 12345, "message_type": "private"},
        ),
        context,
    )

    assert "已更新" in result[0]["data"]["text"]
    assert app.config_manager.snapshot().secrets["plugins"]["bot_core"]["managed"] == "after"
    assert "after" not in repr(context.secrets)


async def test_declared_voice_service_preserves_signed_principal_and_target_scope(app):
    secrets = {
        "admin_user_ids": ["qq:12345"],
        "channels"      : {"qq": {"onebot_token": "", "inbound_token": ""}},
        "plugins"       : {
            "smalltalk": {"source_key": "s"},
            "voice"    : {"target_key": "t"},
            "chat"     : {"chat_key": "c"},
        },
    }
    config            = materialize_snapshot_value(app.config_manager.config)
    config["plugins"] = {
        "smalltalk": {"source_option": 1},
        "voice"    : {"target_option": 2},
        "chat"     : {"chat_option": 3},
    }
    app.config_manager._replace_snapshot(config, secrets)
    app.identity_service.load_admins(secrets)
    principal     = user_principal(app, 12345)
    seen_contexts = PROBE.log("synthesize")
    await load_test_plugin(
        app,
        "voice",
        VOICE_SOURCE,
        services    = [{"name": "voice.synthesize_text", "callback": "synthesize"}],
        concurrency = "sequential",
    )
    source = plugin_context_for(
        app,
        "smalltalk",
        principal     = principal,
        uses_services = frozenset({"chat.reply", "voice.synthesize_text"}),
    )
    service      = source.services.get("voice.synthesize_text")
    chat_service = source.services.get("chat.reply")
    assert service is not None
    assert chat_service is not None

    chat_contexts = PROBE.log("reply")
    await load_test_plugin(
        app,
        "chat",
        CHAT_REPLY_SOURCE,
        services=[{"name": "chat.reply", "callback": "reply"}],
    )
    assert await chat_service("hello") == [{"type": "text", "data": {"text": "hello:12345"}}]
    assert chat_contexts[-1].plugin_name == "chat"
    assert chat_contexts[-1].principal is principal

    assert await service("first") == [{"type": "text", "data": {"text": "first"}}]
    first = seen_contexts[-1]
    assert first.principal is principal
    assert first.capabilities.is_bot_admin is True
    assert set(first.secrets["plugins"]) == {"voice"}
    assert set(first.config["plugins"]) == {"voice"}
    first.state["calls_seen"] = 1

    app.identity_service.load_admins({})
    assert await service("second") == [{"type": "text", "data": {"text": "second"}}]
    assert seen_contexts[-1].capabilities.is_bot_admin is False
    assert seen_contexts[-1].state["calls_seen"] == 1

    # 关闭钩子失败的插件卸载后留在隔离状态：它导出的服务不再接受调用。
    with pytest.raises(RuntimeError, match="shutdown failed"):
        await app.plugin_manager.unload_plugin("voice")
    with pytest.raises(RuntimeError, match="unavailable"):
        await service("third")


async def test_arxiv_codex_capability_is_source_scoped_and_resolves_current_loaded_gate(app):
    await _publish_codex_command(app)
    principal = user_principal(app, 12345)
    assert (
        plugin_context_for(app, "other", principal=principal).services.get(
            "codex.enqueue_arxiv_summary"
        )
        is None
    )
    service = plugin_context_for(
        app,
        "arxiv_filter",
        principal     = principal,
        uses_services = frozenset({"codex.enqueue_arxiv_summary"}),
    ).services.get("codex.enqueue_arxiv_summary")
    assert service is not None

    with pytest.raises(RuntimeError, match="unavailable"):
        await service({"date": "2026-07-11", "links": ["https://arxiv.org/abs/2607.00001"]})

    await app.plugin_manager.unload_plugin("codex")
    await load_test_plugin(
        app,
        "codex",
        CODEX_ENQUEUE_SOURCE.format(result="accepted"),
        commands=[command_declaration("codex", permission="bot_admin")],
        services    = [CODEX_ARXIV_SERVICE],
        concurrency = "sequential",
    )
    assert (
        await service({"date": "2026-07-11", "links": ["https://arxiv.org/abs/2607.00001"]})
        == "accepted"
    )

    # 插件卸载后，/codex 的声明随之撤销，已经发出的能力下一次调用就被拒绝。
    await app.plugin_manager.unload_plugin("codex")
    with pytest.raises(PermissionError, match="revoked"):
        await service({"date": "2026-07-11", "links": ["https://arxiv.org/abs/2607.00001"]})


# 计划任务到期时记下 Core 交给插件的上下文和投递目标，返回 ``PROBE.script("scheduled", ...)`` 预设的结果。
SCHEDULED_CONTEXT_SOURCE = """
from core.sdk.delivery import scheduled_broadcast
from tests.helpers.plugin_manager_test_support import PROBE

async def scheduled(context):
    PROBE.log("contexts").append(context)
    PROBE.log("targets").append(context.principal.delivery_targets)
    return await scheduled_broadcast(context, PROBE.next_result("scheduled") or [])
"""


def _schedule_entry(schedule_id: str, **fields: Any) -> dict[str, Any]:
    return {"id": schedule_id, "handler": "scheduled", "cron": {"minute": "*"}, **fields}


async def test_run_job_builds_real_system_capability_context(temp_app_root):
    PROBE.script("scheduled", [])
    app = XiaoQingApp(temp_app_root)
    await load_test_plugin(
        app,
        "scheduled_test",
        SCHEDULED_CONTEXT_SOURCE,
        schedule=[_schedule_entry("poll", group_ids=["qq:123", "qq:456"])],
    )
    app._reschedule()
    assert app.scheduler.scheduler is not None
    (job,) = app.scheduler.scheduler.get_jobs()

    await job.func()

    (context,) = PROBE.log("contexts")
    assert context.principal.kind == "scheduled_system"
    assert context.principal.user_id is None
    assert context.principal.group_id is None
    assert context.principal.delivery_targets == (
        DeliveryTarget("group", 123),
        DeliveryTarget("group", 456),
    )
    assert context.capabilities.is_system is True
    assert context.capabilities.is_bot_admin is False


async def test_scheduled_job_freezes_default_explicit_and_empty_delivery_targets(app):
    adapter = attach_test_channel(app)
    set_app_config(app, default_group_ids=[9])
    PROBE.script("scheduled", *(segments("scheduled result") for _ in range(3)))
    adapter.send_action = AsyncMock(return_value=True)
    await load_test_plugin(
        app,
        "scheduled_test",
        SCHEDULED_CONTEXT_SOURCE,
        schedule=[
            _schedule_entry("default"),
            _schedule_entry("empty", group_ids=[]),
            _schedule_entry("explicit", group_ids=["qq:11", "qq:22"]),
        ],
    )
    app._reschedule()
    assert app.scheduler.scheduler is not None
    app.scheduler.scheduler.pause()
    jobs = {job.id: job for job in app.scheduler.scheduler.get_jobs()}

    for schedule_id in ("default", "empty", "explicit"):
        await jobs[f"plugin.scheduled_test.{schedule_id}"].func()

    assert PROBE.log("targets") == [
        (DeliveryTarget("group", 9),),
        (),
        (DeliveryTarget("group", 11), DeliveryTarget("group", 22)),
    ]
    sent = adapter.send_action.await_args_list
    assert [call.args[0].target.group_id for call in sent] == ["9", "11", "22"]


async def test_xiaoqing_provider_scope_uses_production_principal_capabilities(
    temp_app_root, chat_runtime_state: ChatRuntimeState
):
    from plugins.xiaoqing_chat.chat_runtime import ai_route_context
    from plugins.xiaoqing_chat.commands import handle_provider

    app          = XiaoQingApp(temp_app_root)
    config       = materialize_snapshot_value(app.config_manager.config)
    config["ai"] = {
        "providers": {
            "deepseek": {"api_base": "https://a.example", "endpoint_path": "/chat/completions"},
            "zhipu"   : {"api_base": "https://b.example", "endpoint_path": "/chat/completions"},
        },
        "models": {
            "deepseek-flash": {
                "provider"  : "deepseek",
                "model"     : "deepseek-chat",
                "modalities": ["text"],
            },
            "glm-5.2": {"provider": "zhipu", "model": "glm-5.2", "modalities": ["text"]},
        },
    }
    config["plugins"] = {
        "xiaoqing_chat": {
            "ai": {
                "model_aliases": {"deepseek": "deepseek-flash", "glm": "glm-5.2"},
                "routes"       : {"chat": {"models": ["deepseek-flash", "glm-5.2"]}},
            }
        }
    }
    secrets       = materialize_snapshot_value(app.config_manager.secrets)
    secrets["ai"] = {
        "providers": {
            "deepseek": {"api_key": "<DEEPSEEK_API_KEY>"},
            "zhipu"   : {"api_key": "<ZHIPU_API_KEY>"},
        }
    }
    app.config_manager._replace_snapshot(config, secrets)
    app.identity_service.load_admins(secrets)
    group_admin_event = {
        "user_id" : 777,
        "group_id": 100,
        "sender"  : {"user_id": 777, "role": "admin"},
    }
    group_admin = app.identity_service.issue_user_principal(
        group_admin_event, user_id=777, group_id=100, is_private=False
    )
    group_context = plugin_context_for(app, "xiaoqing_chat", principal=group_admin)
    state = chat_runtime_state

    local_result = await handle_provider("glm", group_admin_event, group_context)
    group_a = ai_route_context(group_context, chat_id=group_scope(100))
    group_b = ai_route_context(group_context, chat_id=group_scope(200))

    bot_admin_event = {
        "user_id" : 12345,
        "group_id": 200,
        "sender"  : {"user_id": 12345, "role": "member"},
    }
    bot_admin = app.identity_service.issue_user_principal(
        bot_admin_event, user_id=12345, group_id=200, is_private=False
    )
    bot_context = plugin_context_for(app, "xiaoqing_chat", principal=bot_admin)
    global_result = await handle_provider("global glm", bot_admin_event, bot_context)

    assert "当前会话模型" in local_result[0]["data"]["text"]
    # 全局切换只给 Bot 管理员：写在 plugin.json 里，Core 用签发的身份在调用插件前判断。
    xc_root     = shipped_commands("xiaoqing_chat", handle_provider)[0].catalog
    global_node = xc_root.resolve_child("model").resolve_child("global")
    assert command_access(global_node, group_admin) == "bot_admin"
    assert command_access(global_node, bot_admin) is None
    assert group_a["_provider_name"] == "glm"
    assert group_b["_provider_name"] == "deepseek"
    assert "全局运行时模型" in global_result[0]["data"]["text"]
    assert state.global_active_provider == "glm"


def test_inbound_backlog_capability_is_scoped_to_the_current_sender(temp_app_root):

    app = XiaoQingApp(temp_app_root)

    def message(message_id: int, user_id: int, group_id: int | None) -> dict[str, Any]:
        event: dict[str, Any] = {
            "post_type" : "message",
            "user_id"   : user_id,
            "message_id": message_id,
            "message"   : [{"type": "text", "data": {"text": f"消息{message_id}"}}],
        }
        if group_id is not None:
            event["group_id"] = group_id
        return event

    app.inbound_backlog.arrived(message(1, 12345, 777))
    app.inbound_backlog.arrived(message(2, 99999, 777))
    app.inbound_backlog.arrived(message(3, 12345, None))

    context = plugin_context_for(
        app,
        "xiaoqing_chat",
        user_id               = 12345,
        group_id              = 777,
        manifest_capabilities = frozenset({"inbound_backlog"}),
    )
    backlog = context.capabilities.inbound_backlog
    assert backlog is not None
    # 只看得到这位发送者在这个群里排着的消息：别人的、他在私聊里的都不在。
    assert [item["message_id"] for item in backlog()] == [1]

    # 没在 Manifest 里声明的插件拿不到这项能力。
    undeclared = plugin_context_for(app, "xiaoqing_chat", user_id=12345, group_id=777)
    assert undeclared.capabilities.inbound_backlog is None


async def test_declared_memory_and_companion_services_receive_the_real_chat_identity(app):
    echo = "async def accept(payload, context):\n    return dict(payload)\n"
    await load_test_plugin(
        app,
        "xiaoqing_memory",
        echo,
        services=[{"name": "memory.recall", "callback": "accept"}],
    )
    await load_test_plugin(
        app,
        "xiaoqing_companion",
        echo,
        services=[{"name": "companion.offer", "callback": "accept"}],
    )
    services = frozenset({"memory.recall", "companion.offer"})
    unauthorized = plugin_context_for(app, "other_plugin", uses_services=services)
    with pytest.raises(PermissionError):
        await unauthorized.services["companion.offer"]({"title": "试读"})
    await load_test_plugin(
        app, "xiaoqing_chat", UNUSED_COMMAND_SOURCE, uses_services=list(services)
    )
    fake = {
        "caller"         : "other_plugin",
        "principal_scope": private_scope(100),
        "principal_kind" : "system",
    }
    for group in (None, 300):
        ctx = plugin_context_for(
            app, "xiaoqing_chat", principal=user_principal(app, 7, group), uses_services=services
        )
        record = await ctx.services["memory.recall"](fake)
        assert record == {
            "caller"         : "xiaoqing_chat",
            "principal_scope": private_scope(7) if group is None else group_scope(300),
            "principal_kind" : "user",
        }
        offer = await ctx.services["companion.offer"]({"caller": "other_plugin", "title": "试读"})
        assert offer == {"caller": "xiaoqing_chat", "title": "试读"}
        assert "memory.record" not in ctx.services


async def test_name_only_event_uses_installed_smalltalk_response(app, sample_private_event):
    try:
        await load_shipped_plugin(app, "smalltalk")
        responses = app.plugin_manager.data_root / "smalltalk" / "responses.json"
        responses.write_text(json.dumps({"responses": ["这句来自闲聊插件"]}), encoding="utf-8")
        event = {**sample_private_event, "message": "小青", "raw_message": "小青"}
        assert await app.dispatcher.handle_event(message_event(event)) == segments(
            "这句来自闲聊插件"
        )
    finally:
        await app.plugin_manager.unload_plugin("smalltalk")
        await app.plugin_manager.close()


async def test_chat_can_use_only_the_declared_life_export(app):
    name = "life.export_memes"
    await load_test_plugin(
        app,
        "xiaoqing_life",
        "async def export(payload, context):\n    return dict(payload)\n",
        services=[{"name": name, "callback": "export"}],
    )
    await load_test_plugin(app, "xiaoqing_chat", UNUSED_COMMAND_SOURCE, uses_services=[name])
    context = app.plugin_manager.build_context(
        "xiaoqing_chat", user_id=7, principal=user_principal(app, 7)
    )
    assert set(context.services) == {name}
    life = context.capabilities.life_context
    assert life is not None and not hasattr(life, "turn_context")
    assert await life.export_memes({"limit": 1}) == {"limit": 1}


async def test_scheduled_life_travel_uses_codex_queue_and_publishes_once(
    temp_app_root, monkeypatch
):
    from PIL import Image

    from tests.helpers.codex_test_support import FakeRunner

    config                               = temp_app_root / "config/config.json"
    settings                             = json.loads(config.read_bytes())
    settings["plugins"]["xiaoqing_life"] = {"enabled": True}
    settings["plugins"]["codex"]         = {"travel_model": "postcard-test-model"}
    config.write_text(json.dumps(settings), encoding="utf8")
    app   = XiaoQingApp(temp_app_root)
    codex = (await load_shipped_plugin(app, "codex")).module
    life  = (await load_shipped_plugin(app, "xiaoqing_life")).module
    principal = app.identity_service.issue(kind="scheduled_system", schedule_delivery="silent")
    ctx = app.plugin_manager.build_context("xiaoqing_life", None, None, "travel-test", principal)
    runner_context = app.plugin_manager.build_context("codex", None, None, "travel-test", principal)
    assert (
        ctx.services.get("codex.travel_postcards") and ctx.services.get("codex.agent_task") is None
    )
    user = plugin_context_for(
        app,
        "xiaoqing_life",
        principal     = user_principal(app, 1),
        uses_services = frozenset({"codex.travel_postcards"}),
    )
    assert user.services.get("codex.travel_postcards") is None
    manager     = await codex.get_manager(runner_context)
    real_runner = manager.runner
    draw        = FakeRunner(
        result_text   = '{"country":"日本","city":"松本","captions":["松本的傍晚"]}',
        artifact_name = "2026-11-18-1.png",
    )
    manager.runner = draw
    runtime        = life.get_runtime(ctx)
    runtime.clock = lambda _: datetime(2026, 11, 18, 3, tzinfo=UTC)  # 北京时间 11-18 上午
    try:
        # 生成失败后，同一天的下一次调度可以重试。
        draw.exit_code = 1
        await life.scheduled_travel(ctx)
        await runtime.travel_task
        folder = ctx.data_dir / "travel/2026-11-18"
        assert not folder.exists()
        draw.exit_code = 0
        await life.scheduled_travel(ctx)
        task = runtime.travel_task
        await life.scheduled_travel(ctx)
        assert runtime.travel_task is task
        await task
        assert (
            json.loads((folder / "entry.json").read_bytes())["photos"][0]["caption"] == "松本的傍晚"
        )
        with Image.open(folder / "1.webp") as photo:
            assert photo.format == "WEBP"
        await life.scheduled_travel(ctx)
        await runtime.travel_task
        assert len(draw.calls) == 2
        label, prompt, _ = draw.calls[-1]
        assert label == "life-travel" and "灰紫短发" in prompt and "里斯本" in prompt
        history = manager.data_dir / "session/life-travel/conversation.jsonl"
        queued  = next(
            row
            for line in history.read_bytes().splitlines()
            if (row := json.loads(line)).get("status") == "queued"
        )
        references = queued["metadata"]["input_images"]
        assert len(references) == 3 and all(Path(p).is_file() for p in references)
        assert queued["metadata"]["source"] == "xiaoqing_life"
        assert queued["metadata"]["model"] == "postcard-test-model"
        launches = []

        async def refuse_spawn(*args, **_options):
            launches.append(args)
            raise OSError("测试不启动 Codex")

        monkeypatch.setattr(asyncio, "create_subprocess_exec", refuse_spawn)
        job = SimpleNamespace(label=label, metadata=queued["metadata"])
        for thread in (None, "resumed-thread"):
            with pytest.raises(OSError):
                await real_runner.run(
                    cwd=temp_app_root, prompt=prompt, thread_id=thread, job=job, artifact_dir=folder
                )
            args = launches[-1]
            assert args[args.index("--model") + 1] == "postcard-test-model"
            assert [args[n + 1] for n, arg in enumerate(args) if arg == "--image"] == references
            assert args[args.index("--add-dir") + 1] == str(folder)
    finally:
        await life.shutdown(ctx)
        await codex.shutdown(runner_context)


def test_deployed_life_persona_reaches_scoped_settings(temp_app_root):
    from plugins.xiaoqing_life.persona_bridge import persona_card

    config_dir                          = temp_app_root / "config"
    config_file                         = config_dir / "config.json"
    config                              = json.loads(config_file.read_bytes())
    config["persona_file"]              = "test-persona.md"
    config["plugins"]["another_plugin"] = {"private_option": "isolated"}
    config_file.write_text(json.dumps(config), encoding="utf-8")
    card = config_dir / "test-persona.md"
    card.write_text("## 基本情况\n曾观测过木星。\n", encoding="utf-8")

    ctx      = plugin_context_for(XiaoQingApp(temp_app_root), "xiaoqing_life")
    settings = ctx.get_settings_snapshot()
    assert Path(settings.config["persona_file"]) == card
    assert "曾观测过木星" in persona_card(ctx).facts
    assert "another_plugin" not in settings.config["plugins"]
    assert "admin_user_ids" not in settings.config and "onebot_token" not in settings.secrets


async def test_plugin_owned_service_closes_with_the_consumer(app):
    name = "forecast.lookup"
    await load_test_plugin(
        app,
        "forecast",
        "async def lookup(payload, context):\n    return [context.plugin_name, payload['city']]\n",
        services=[{"name": name, "callback": "lookup"}],
    )
    await load_test_plugin(app, "weather", UNUSED_COMMAND_SOURCE, uses_services=[name])
    lookup = app.plugin_manager.build_context("weather").services[name]
    assert await lookup({"city": "北京"}) == ["forecast", "北京"]
    await app.plugin_manager.unload_plugin("weather")
    with pytest.raises(PermissionError):
        await lookup({"city": "北京"})
