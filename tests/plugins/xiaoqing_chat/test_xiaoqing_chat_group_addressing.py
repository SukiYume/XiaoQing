"""群聊里分清在叫谁：@ 对象保留、点名他人不抢答、配额排队与观望不阻塞。"""

from __future__ import annotations

import asyncio
import time

import pytest
from pydantic import ValidationError

from core.sdk.interfaces import PluginCapabilities, PluginPrincipal
from core.sdk.message import PluginRequest
from core.sdk.router import command_access
from plugins.xiaoqing_chat import handlers
from plugins.xiaoqing_chat.chat_event import event_chat_id
from plugins.xiaoqing_chat.expression.bw_jargon_store import JargonRecord
from plugins.xiaoqing_chat.generation_limiter import (
    CHAT_SUPERSEDED,
    GenerationLimiter,
    GenerationLimitExceeded,
)
from plugins.xiaoqing_chat.media.models import RenderedMedia
from plugins.xiaoqing_chat.memory.memory import StoredMessage
from plugins.xiaoqing_chat.message_parts import render_stored_message
from plugins.xiaoqing_chat.runtime_state import bound_state, get_state
from tests.helpers import group_scope, private_scope
from tests.helpers.plugin_manager_test_support import shipped_commands
from tests.helpers.settings_snapshot import settings_context
from tests.helpers.xiaoqing_chat_test_support import (
    GROUP_GATE_CLOSED,
    GROUP_GATE_OPEN,
    ScriptedChatModel,
    ack_reply_delivery,
    chat_message_event,
    provider_test_ai,
    put_history,
    scripted_chat_context,
    set_context_principal,
    settle_chat_background,
)

BOT_ID   = 11111
OTHER_ID = "20003"


def _group_event(*segments: dict) -> dict:
    return {
        "self_id"   : BOT_ID,
        "group_id"  : 30001,
        "user_id"   : 10002,
        "message_id": 9,
        "message"   : list(segments),
        "sender"    : {"card": "阿禾"},
    }


def _at(qq, name: str | None = None) -> dict:
    data = {"all": True} if str(qq) == "all" else {"user_id": str(qq)}
    if name is not None:
        data["name"] = name
    return {"type": "mention", "data": data}


def _text(text: str) -> dict:
    return {"type": "text", "data": {"text": text}}


async def _recorded(mock_context, event: dict, text: str, *history: StoredMessage) -> StoredMessage:
    """群消息经观察入口记入聊天记录，返回记下的那一条。"""

    scripted_chat_context(mock_context, ScriptedChatModel())
    state   = bound_state(mock_context)
    chat_id = event_chat_id(event)
    put_history(state, chat_id, list(history))
    await handlers.observe_message(PluginRequest(text=text, event=event), mock_context)
    return state.memory_store.get(chat_id)[-1]


# @ 对象保留在本轮文本里


async def test_mention_of_another_member_is_kept_with_recent_speaker_name(mock_context):
    event = _group_event(_at(OTHER_ID), _text(" 看这个"))
    known = StoredMessage(role="user", name="小橘", ts=1.0, user_id=int(OTHER_ID), content="在。")

    recorded = await _recorded(mock_context, event, "看这个", known)

    assert recorded.content == "@小橘 看这个"


async def test_bot_mention_keeps_vocative_alongside_other_mention(mock_context):
    event = _group_event(_at(BOT_ID), _text(" "), _at("222", "Momo"), _text(" 你俩比一下"))

    recorded = await _recorded(mock_context, event, "你俩比一下")

    assert recorded.content == "小青，@Momo 你俩比一下"


async def test_recorded_message_interleaves_media_in_message_order(mock_context):
    event = _group_event(
        _text("先看这个"), {"type": "image", "data": {"file": "x.png"}}, _text("好笑吧")
    )
    event["_xc_rendered_media_items"] = [
        RenderedMedia("h1", "image", "一只猫在打哈欠", (), "[图片：一只猫在打哈欠]")
    ]

    recorded = await _recorded(mock_context, event, "先看这个好笑吧")

    assert render_stored_message(recorded) == "先看这个[图片：一只猫在打哈欠]好笑吧"
    assert [part["kind"] for part in recorded.parts] == ["text", "image", "text"]
    assert recorded.parts[1]["marker"] == "[图片：一只猫在打哈欠]"


# 点名他人不抢答


def _group_chat_context(mock_context, model, *config: dict) -> object:
    """群里没叫她时插话概率为 1（门控必放行）的上下文。"""

    return scripted_chat_context(mock_context, model, GROUP_GATE_OPEN, *config)


# 生成配额：同会话排队，最新的一轮接手


def _admit(
    limiter: GenerationLimiter,
    chat_id: str,
    user_id: str,
    *,
    wait: float     = 5.0,
    max_global: int = 4,
):
    return limiter.admit(
        chat_id                    = chat_id,
        user_id                    = user_id,
        max_global                 = max_global,
        max_per_chat               = 1,
        max_per_user               = 1,
        max_calls_per_user_per_day = 100,
        chat_wait_seconds          = wait,
    )


async def _hold_slot(
    limiter: GenerationLimiter,
    entered: asyncio.Event,
    release: asyncio.Event,
    *,
    max_global: int = 4,
):
    async with _admit(limiter, group_scope(1), private_scope(1), max_global=max_global):
        entered.set()
        await asyncio.wait_for(release.wait(), timeout=10)


async def test_queued_turn_is_superseded_by_a_newer_one():
    limiter = GenerationLimiter()
    entered, release = asyncio.Event(), asyncio.Event()
    holder = asyncio.create_task(_hold_slot(limiter, entered, release))
    owned  = [holder]
    try:
        await asyncio.wait_for(entered.wait(), timeout=10)

        async def queued(user_id: str):
            async with _admit(limiter, group_scope(1), user_id):
                return user_id

        older = asyncio.create_task(queued(private_scope(2)))
        owned.append(older)
        newer = asyncio.create_task(queued(private_scope(3)))
        owned.append(newer)

        with pytest.raises(GenerationLimitExceeded, match=CHAT_SUPERSEDED):
            await asyncio.wait_for(older, 1)
        release.set()
        assert await asyncio.wait_for(newer, 1) == private_scope(3)
        await holder
    finally:
        release.set()
        for task in owned:
            task.cancel()
        await asyncio.gather(*owned, return_exceptions=True)


async def test_chat_slot_wait_is_bounded_and_other_chats_are_unaffected():
    limiter = GenerationLimiter()
    entered, release = asyncio.Event(), asyncio.Event()
    holder = asyncio.create_task(_hold_slot(limiter, entered, release))
    owned  = [holder]
    try:
        await asyncio.wait_for(entered.wait(), timeout=10)

        with pytest.raises(GenerationLimitExceeded, match="chat_inflight"):
            async with _admit(limiter, group_scope(1), private_scope(2), wait=0.05):
                pass
        with pytest.raises(GenerationLimitExceeded, match="chat_inflight"):
            async with _admit(limiter, group_scope(1), private_scope(2), wait=0):
                pass
        async with _admit(limiter, group_scope(2), private_scope(3), wait=0):
            pass

        release.set()
        await holder
    finally:
        release.set()
        for task in owned:
            task.cancel()
        await asyncio.gather(*owned, return_exceptions=True)


async def test_global_generation_limit_applies_across_chats():
    limiter = GenerationLimiter()
    entered, release = asyncio.Event(), asyncio.Event()
    holder = asyncio.create_task(_hold_slot(limiter, entered, release, max_global=1))
    try:
        await asyncio.wait_for(entered.wait(), timeout=10)
        with pytest.raises(GenerationLimitExceeded, match="global_inflight"):
            async with _admit(limiter, group_scope(2), private_scope(2), wait=0, max_global=1):
                pass
    finally:
        release.set()
        await asyncio.gather(holder, return_exceptions=True)


# 群聊点名


@pytest.mark.parametrize(
    "text,entry",
    [
        ("小青来点推荐", "plain"),
        ("这句先放着", "bot_at"),
        ("这件事说完了", "reply"),
        ("聊聊刚才的事", "command"),
    ],
)
async def test_group_turns_addressed_to_her_get_a_direct_reply(
    mock_context, sample_group_event, text, entry
):
    result, model = await _run_group_turn(mock_context, sample_group_event, text, entry)
    assert len(model.calls_of("reply")) == 1
    assert result == [{"type": "text", "data": {"text": "接话内容"}}]


@pytest.mark.parametrize(
    ("speaker", "asked_ago", "taken_up"),
    [
        pytest.param(2, 30, True, id="the-member-she-answered"),
        pytest.param(3, 30, False, id="someone-else"),
        pytest.param(3, 3600, True, id="she-opened"),
    ],
)
async def test_only_the_member_she_answered_counts_as_talking_back_to_her(
    mock_context, sample_group_event, speaker, asked_ago, taken_up
):
    """她刚回了甲：甲紧接着说的算在接她的话，不掷骰子也接；乙紧接着说的照常掷骰子（这里必不接）。
    她前面一阵没人说话、是她先开的口时，谁紧接着说都算在接她的话。
    """

    from plugins.xiaoqing_chat.handlers import handle_smalltalk

    model = ScriptedChatModel(reply="接话内容")
    scripted_chat_context(mock_context, model, GROUP_GATE_CLOSED)
    chat_id = group_scope(67890)
    store   = bound_state(mock_context).memory_store
    now     = time.time()
    store.append(
        chat_id, role="user", name="甲", user_id=2, ts=now - asked_ago, content="周末去哪玩好"
    )
    store.append(
        chat_id,
        role          = "assistant",
        name          = "小青",
        ts            = now - 20,
        content       = "去爬山吧，天气正好",
        source_plugin = "xiaoqing_chat",
    )
    event = chat_message_event(
        sample_group_event,
        "爬哪座",
        user_id = speaker,
        sender  = {"user_id": speaker, "name": "甲" if speaker == 2 else "乙"},
    )

    result = await handle_smalltalk(PluginRequest(text="爬哪座", event=event), mock_context)
    if result:
        await ack_reply_delivery(result)
    await settle_chat_background(mock_context, model)
    assert bool(result) is taken_up


@pytest.mark.parametrize("mark", ["[不接]", "【不接】"])
async def test_a_group_line_she_decides_not_to_take_up_gets_no_reply(
    mock_context, sample_group_event, mark
):
    """没叫她的一句，她听完决定不接：不发消息、不再重试，这句照样记进聊天记录。"""

    from plugins.xiaoqing_chat.handlers import handle_smalltalk

    model = ScriptedChatModel(reply=mark)
    _group_chat_context(mock_context, model)
    event = chat_message_event(sample_group_event, "周六几点集合来着")

    assert (
        await handle_smalltalk(PluginRequest(text="周六几点集合来着", event=event), mock_context)
        == []
    )
    await settle_chat_background(mock_context, model)
    assert len(model.calls_of("reply")) == 1
    recorded = bound_state(mock_context).memory_store.get(group_scope(67890))
    assert [render_stored_message(message) for message in recorded] == ["周六几点集合来着"]


async def _run_group_turn(mock_context, sample_group_event, text: str, entry: str):
    """在已有点名和回复的群聊里接收一条新消息。"""

    from plugins.xiaoqing_chat.handlers import handle_smalltalk
    from plugins.xiaoqing_chat.runtime_state import bound_state

    chat_id = group_scope(67890)
    model = ScriptedChatModel(reply="接话内容")
    _group_chat_context(mock_context, model)
    state = bound_state(mock_context)
    now   = time.time()
    state.memory_store.append(
        chat_id, role="user", name="甲", user_id=2, ts=now - 60, local_id="m1", content="小青"
    )
    state.memory_store.append(
        chat_id,
        role       = "assistant",
        name       = "小青",
        ts         = now - 50,
        local_id   = "m2",
        message_id = 88,
        content    = "刚才已经回答了",
    )
    segments = [_text(text)]
    if entry == "bot_at":
        segments.insert(0, _at(BOT_ID))
    if entry == "other_at":
        segments.insert(0, _at(OTHER_ID))
    if entry == "reply":
        segments.insert(0, {"type": "reply", "data": {"id": "88"}})
    extra = {"_xc_command_forced": True} if entry == "command" else {}
    event = chat_message_event(sample_group_event, text, message=segments, **extra)

    result = await handle_smalltalk(PluginRequest(text=text, event=event), mock_context)
    if result:
        await ack_reply_delivery(result)
    await settle_chat_background(mock_context, model)
    return result, model


async def test_handle_provider_list_mode_shows_the_fallback_chain(mock_context, sample_group_event):
    from core.runtime.config import freeze_config_mapping
    from plugins.xiaoqing_chat.commands import handle_provider

    state                = get_state()
    mock_context.secrets = freeze_config_mapping({})
    set_context_principal(mock_context, sample_group_event, group_role="admin")

    result = await handle_provider("", sample_group_event, mock_context)

    assert state.get_chat_provider(group_scope(67890)) is None
    assert "LLM 模型" in result[0]["data"]["text"]
    assert "当前会话覆盖" in result[0]["data"]["text"]


async def test_handle_provider_group_admin_switch_is_scoped_to_current_group(
    mock_context, sample_group_event
):
    from plugins.xiaoqing_chat.chat_runtime import ai_route_context
    from plugins.xiaoqing_chat.commands import handle_provider

    state                = get_state()
    mock_context.secrets = {}
    set_context_principal(mock_context, sample_group_event, group_role="admin")

    result = await handle_provider("glm", sample_group_event, mock_context)
    group_a = ai_route_context(mock_context, chat_id=group_scope(67890))
    group_b = ai_route_context(mock_context, chat_id=group_scope(99999))

    assert state.get_chat_provider(group_scope(67890)) == "glm"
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
        channel_id   = "qq",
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
        (
            ("model",),
            PluginPrincipal(channel_id="qq", kind="user", user_id=12345, is_private=True),
            False,
        ),
        (
            ("model",),
            PluginPrincipal(
                channel_id="qq", kind="user", user_id=12345, is_private=True, is_bot_admin=True
            ),
            True,
        ),
        (("model", "global"), _group_user("owner"), False),
        (("model", "global"), _group_user("member", admin=True), True),
    ],
)
def test_model_switching_authorizes_the_current_principal(path, principal, allowed):
    """谁能查看和切换模型写在 plugin.json 里，由 Core 的 command_access 在调用插件前判断。"""

    assert (command_access(_xc_node(*path), principal) is None) is allowed


async def test_handle_provider_global_switch_is_separate_from_session_switch(
    mock_context, sample_group_event
):
    from plugins.xiaoqing_chat.chat_runtime import ai_route_context
    from plugins.xiaoqing_chat.commands import handle_provider

    state                = get_state()
    mock_context.secrets = {}
    set_context_principal(mock_context, sample_group_event, group_role="member", is_bot_admin=True)

    allowed = await handle_provider("global glm", sample_group_event, mock_context)
    other_group = ai_route_context(mock_context, chat_id=group_scope(99999))
    await handle_provider("deepseek", sample_group_event, mock_context)
    local = ai_route_context(mock_context, chat_id=group_scope(67890))
    await handle_provider("default", sample_group_event, mock_context)
    inherited = ai_route_context(mock_context, chat_id=group_scope(67890))
    await handle_provider("global default", sample_group_event, mock_context)
    reset_global = ai_route_context(mock_context, chat_id=group_scope(99999))

    assert "全局运行时模型" in allowed[0]["data"]["text"]
    assert other_group["_provider_name"] == "glm"
    assert local["_provider_name"] == "deepseek"
    assert inherited["_provider_name"] == "glm"
    assert reset_global["_provider_name"] == "deepseek"
    assert state.global_active_provider is None


async def test_handle_provider_concurrent_groups_do_not_overwrite_each_other():
    from plugins.xiaoqing_chat.commands import handle_provider

    state  = get_state()
    config = {
        "plugins": {
            "xiaoqing_chat": {
                "ai": {"model_aliases": {"deepseek": "deepseek-flash", "glm": "glm-5.2"}}
            }
        }
    }
    event_a   = {"user_id": 1, "group_id": 10}
    event_b   = {"user_id": 2, "group_id": 20}
    context_a = settings_context(
        secrets = {},
        config  = config,
        principal=PluginPrincipal(kind="user", user_id=1, group_id=10, group_role="admin"),
        capabilities=PluginCapabilities(ai=provider_test_ai()),
        request_id="provider-a",
    )
    context_b = settings_context(
        secrets = {},
        config  = config,
        principal=PluginPrincipal(kind="user", user_id=2, group_id=20, group_role="owner"),
        capabilities=PluginCapabilities(ai=provider_test_ai()),
        request_id="provider-b",
    )

    await asyncio.gather(
        handle_provider("glm", event_a, context_a), handle_provider("deepseek", event_b, context_b)
    )

    assert state.get_chat_provider(group_scope(10)) == "glm"
    assert state.get_chat_provider(group_scope(20)) == "deepseek"


def test_config_file_loader_surfaces_validation_error(tmp_path):
    import json

    from plugins.xiaoqing_chat.config.config import load_xiaoqing_chat_config

    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "xiaoqing_config.json").write_text(
        json.dumps({"max_generation_inflight_per_chat": 0}), encoding="utf-8"
    )

    with pytest.raises(ValidationError):
        load_xiaoqing_chat_config(context_config={}, plugin_dir=tmp_path)


def test_deployment_settings_override_the_behavior_file_field_by_field(tmp_path):
    import json

    from plugins.xiaoqing_chat.config.config import load_xiaoqing_chat_config

    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "xiaoqing_config.json").write_text(
        json.dumps({"life": {"busy_delay_factor": 7.0, "asleep_delay_factor": 8.0}}),
        encoding="utf-8",
    )
    deployment = {"plugins": {"xiaoqing_chat": {"life": {"asleep_delay_factor": 9.0}}}}

    life = load_xiaoqing_chat_config(context_config=deployment, plugin_dir=tmp_path).life

    assert (life.busy_delay_factor, life.asleep_delay_factor) == (7.0, 9.0)


def test_behavior_file_rejects_a_second_ai_registry(tmp_path):
    from plugins.xiaoqing_chat.config.config import load_xiaoqing_chat_config

    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "xiaoqing_config.json").write_text(
        '{"ai": {"routes": {}}}', encoding="utf-8"
    )
    with pytest.raises(ValueError, match="AI routes belong in config.plugins.xiaoqing_chat.ai"):
        load_xiaoqing_chat_config(context_config={}, plugin_dir=tmp_path)


async def test_current_chat_command_views_show_only_its_history_and_settings(
    mock_context, sample_group_event
):
    from core.sdk.message import PluginRequest
    from plugins.xiaoqing_chat import main
    from plugins.xiaoqing_chat.runtime_state import bound_state

    set_context_principal(mock_context, sample_group_event, group_role="admin")
    state = bound_state(mock_context)
    for scope in (group_scope(67890), private_scope(12345)):
        state.memory_store.append(scope, role="user", name="甲", content="本地记录")
    jargons = state.bw_jargon_store.load()
    record = JargonRecord("电子烧水", scope_chat_id=group_scope(99999), meaning="另一个群的说法")
    jargons[state.bw_jargon_store.key_for(record.content, record.scope_chat_id)] = record
    state.bw_jargon_store.save(jargons)

    async def command(args):
        request = PluginRequest(command="xc", args=args, event=sample_group_event)
        return (await main.handle(request, mock_context))[0]["data"]["text"]

    assert "上下文消息数: 1" in await command("统计")
    assert "电子烧水" not in await command("jargon")
