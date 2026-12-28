"""带媒体的回复和持久化，可发素材的挑选，群友说法与黑话的选取、学习、推断和会话重置。"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core.sdk.ai import AICompletionResult, AIConfigError, AIModelInfo, AIRequestError
from core.sdk.message import PluginRequest
from plugins.xiaoqing_chat.commands import reset_chat_session as _reset_chat_session
from plugins.xiaoqing_chat.config.config import XiaoQingChatConfig
from plugins.xiaoqing_chat.context_builder import expression_context, jargon_block, recent_bot_text
from plugins.xiaoqing_chat.expression.bw_expression_learner import (
    LearnedExpression,
    learn_from_messages,
    upsert_learned,
)
from plugins.xiaoqing_chat.expression.bw_expression_store import ExpressionRecord
from plugins.xiaoqing_chat.expression.bw_jargon_miner import mine_jargon
from plugins.xiaoqing_chat.expression.bw_jargon_store import JargonRecord
from plugins.xiaoqing_chat.handlers import handle_smalltalk
from plugins.xiaoqing_chat.llm.gateway import LLMCallConfig
from plugins.xiaoqing_chat.llm.prompt_builder import outbound_media_prompt
from plugins.xiaoqing_chat.media.emoji_library import EmojiLibraryEntry, mark_emoji_used_by_hash
from plugins.xiaoqing_chat.media.marker_resolver import (
    ImageLibraryEntry,
    OfferedMedia,
    media_candidates_block,
    offered_media,
    resolve_outbound_marker,
)
from plugins.xiaoqing_chat.media.stickers import BuiltinEntry
from plugins.xiaoqing_chat.memory.memory import StoredMessage
from plugins.xiaoqing_chat.message_parts import message_parts_to_content
from plugins.xiaoqing_chat.runtime_state import (
    ChatRuntime,
    ChatRuntimeState,
    bind_all_stores,
    bound_state,
)
from tests.helpers import group_scope, private_scope
from tests.helpers.assertions import logged_events
from tests.helpers.xiaoqing_chat_test_support import (
    GROUP_GATE_CLOSED,
    ScriptedChatModel,
    ack_reply_delivery,
    animated_gif_bytes,
    bot_message,
    chat_message_event,
    make_media_runtime,
    put_history,
    scripted_chat_context,
    seed_stickers,
    serve_media,
    user_message,
)

_GROUP_CHAT   = group_scope(67890)
_PRIVATE_CHAT = private_scope(12345)
# 不额外起后台的识图精修和梗解读，这些轮次里模型只被问到剧本里写了的事。
_QUIET_MEDIA = {
    "media": {"enable_emoji_refine_background": False, "enable_meme_cultural_hint": False}
}


_SPEECHLESS_CAT = {"name": "无语猫猫", "tags": ["无语"]}


async def _take_turn(
    context,
    event,
    *,
    text: str         = "你好",
    reply: str | None = None,
    gate: dict | None = None,
    sticker: bool     = False,
) -> tuple[list[dict], ScriptedChatModel]:
    """走完整一轮闲聊：模型按剧本回答 ``reply``，发出了消息就确认送达。

    ``sticker`` 表示入站消息里带一张动画表情：下载返回一张动图，识图模型把它认作一张“开心”表情（和库里预置的“无语”表情不是同一张）；
    否则不分析入站媒体。返回发出的消息段和剧本模型，收尾由调用方负责。
    """

    script = {} if reply is None else {"reply": reply}
    if sticker:
        script["vision"] = (
            '{"kind":"emoji","description":"一只狗开心地跳起来","emotion_tags":["开心"]}'
        )
    model = ScriptedChatModel(**script)
    if sticker:
        model.models = (
            AIModelInfo("scripted-vision", "scripted", "scripted-vision", ("text", "image")),
        )
    config = [_QUIET_MEDIA, gate or {}]
    if not sticker:
        config.append({"media": {"enable_inbound_media_context": False}})
    scripted_chat_context(context, model, *config)
    with serve_media(animated_gif_bytes(), "image/gif"):
        result = await handle_smalltalk(PluginRequest(text=text, event=event), context)
    if result:
        await ack_reply_delivery(result)
    return result, model


async def _await_emoji_usage(context, media_hash: str) -> int:
    """送达确认后，表情包的使用次数在后台线程里登记到表情库；等它落盘后返回次数。"""

    path  = context.data_dir / "media" / "library" / "index.json"
    count = 0
    for _ in range(500):
        try:
            entries = json.loads(path.read_text(encoding="utf-8")).get("entries", {})
        except (FileNotFoundError, PermissionError):
            # 还没落盘；或者后台线程正在替换这个文件，Windows 上这一刻打不开：下一轮再读
            entries = {}
        count = int(entries.get(media_hash, {}).get("usage_count", 0))
        if count:
            break
        await asyncio.sleep(0.01)
    return count


async def _last_reply_parts(context, chat_id: str) -> tuple[dict, ...]:
    history = await bound_state(context).memory_store.get_async(chat_id)
    return history[-1].parts


async def test_smalltalk_emoji_reply_returns_mixed_text_and_image_and_persists_marker(
    mock_context, sample_group_event
):
    (media_hash,) = seed_stickers(mock_context, _GROUP_CHAT, _SPEECHLESS_CAT)
    event = chat_message_event(sample_group_event, "你好", _xc_command_forced=True)

    result, _ = await _take_turn(mock_context, event, reply="懂了[想发表情：无语猫猫]")

    assert mock_context.send_action.await_count == 0
    assert [segment["type"] for segment in result] == ["text", "emoji"]
    assert result[0]["data"]["text"] == "懂了"
    parts = await _last_reply_parts(mock_context, _GROUP_CHAT)
    content, media_items = message_parts_to_content(parts)
    assert content == "懂了[[xc_media_1]]"
    assert media_items[0]["kind"] == "emoji"
    assert media_items[0]["media_hash"] == media_hash
    assert media_items[0]["marker"] == "[表情包：无语]"
    assert await _await_emoji_usage(mock_context, media_hash) == 1


async def test_smalltalk_emoji_only_reply_returns_single_image_and_marker_memory(
    mock_context, sample_group_event
):
    (media_hash,) = seed_stickers(mock_context, _GROUP_CHAT, _SPEECHLESS_CAT)
    event = chat_message_event(
        sample_group_event,
        "",
        message=[
            {
                "type": "image",
                "data": {"url": "https://example.com/sticker.png", "summary": "[动画表情]"},
            }
        ],
        _xc_command_forced=True,
    )

    result, _ = await _take_turn(
        mock_context, event, text="", reply="[想发表情：无语猫猫]", sticker=True
    )

    assert mock_context.send_action.await_count == 0
    assert [segment["type"] for segment in result] == ["emoji"]
    parts = await _last_reply_parts(mock_context, _GROUP_CHAT)
    content, media_items = message_parts_to_content(parts)
    assert content == "[[xc_media_1]]"
    assert media_items[0]["media_hash"] == media_hash
    assert await _await_emoji_usage(mock_context, media_hash) == 1


async def test_smalltalk_reply_applies_only_one_outbound_media_plan(
    mock_context, sample_group_event
):
    (media_hash,) = seed_stickers(mock_context, _GROUP_CHAT, _SPEECHLESS_CAT)
    event = chat_message_event(sample_group_event, "你好", _xc_command_forced=True)

    result, _ = await _take_turn(
        mock_context, event, reply="懂了\n你看这个\n再说[想发表情：无语猫猫]"
    )

    assert mock_context.send_action.await_count == 0
    assert [segment["type"] for segment in result] == ["text", "emoji", "text"]
    assert result[0]["data"]["text"] == "懂了"
    assert result[2]["data"]["text"] == "你看这个\n再说"
    parts = await _last_reply_parts(mock_context, _GROUP_CHAT)
    content, media_items = message_parts_to_content(parts)
    assert content == "懂了[[xc_media_1]]\n你看这个\n再说"
    assert [item["kind"] for item in media_items] == ["emoji"]
    # 持久化的文本按行分段：中间那句“你看这个”和“再说”各占一段。
    assert [part["kind"] for part in parts] == ["text", "emoji", "text", "text"]
    assert media_items[0]["media_hash"] == media_hash
    assert await _await_emoji_usage(mock_context, media_hash) == 1


async def test_smalltalk_does_not_force_reply_when_new_emoji_collected(
    mock_context, sample_group_event, caplog
):
    caplog.set_level(logging.INFO, logger="plugins.xiaoqing_chat")
    event = chat_message_event(
        sample_group_event,
        "",
        message=[
            {
                "type": "image",
                "data": {"url": "https://example.com/sticker.png", "summary": "[动画表情]"},
            }
        ],
    )

    result, model = await _take_turn(
        mock_context, event, text="", gate=GROUP_GATE_CLOSED, sticker=True
    )

    # 收到的表情被收进了候选库，但没人叫她，是否接话仍交给门控。
    assert event["_xc_new_emoji_count"] == 1
    assert result == []
    (skipped,) = logged_events(caplog, "smalltalk.no_reply")
    assert skipped.fields["reason_code"] == "probability"
    assert model.calls_of("reply") == []


def _media_funnel(caplog) -> dict:
    """最近一条回复记下的出站素材去向：这一轮给没给素材、她写了哪类标记、对上真实素材没有。"""

    fields = logged_events(caplog, "reply.media")[-1].fields
    return {key: fields[key] for key in ("offered", "kind", "resolved")}


async def test_sticker_goes_out_only_on_a_turn_that_offered_material(
    mock_context, sample_group_event, caplog
):
    """她刚带过装饰的那几条之内不摆素材，写了出站标记也只发文字；对方开口要表情时照样发。"""

    caplog.set_level(logging.INFO, logger="plugins.xiaoqing_chat")
    seed_stickers(mock_context, _GROUP_CHAT, _SPEECHLESS_CAT)
    recent = time.time() - 60
    put_history(
        bound_state(mock_context),
        _GROUP_CHAT,
        [user_message("在吗", recent), bot_message("在的～", recent + 1)],
    )

    event = chat_message_event(sample_group_event, "你好", _xc_command_forced=True)
    result = (await _take_turn(mock_context, event, reply="懂了[想发表情：无语猫猫]"))[0]
    assert [segment["type"] for segment in result] == ["text"]
    assert result[0]["data"]["text"] == "懂了"
    assert _media_funnel(caplog) == {"offered": False, "kind": "none", "resolved": False}

    asked = chat_message_event(sample_group_event, "发个表情看看", _xc_command_forced=True)
    result = (
        await _take_turn(mock_context, asked, text="发个表情看看", reply="给[想发表情：无语猫猫]")
    )[0]
    assert [segment["type"] for segment in result] == ["text", "emoji"]
    assert _media_funnel(caplog) == {"offered": True, "kind": "emoji", "resolved": True}


def _library_context(
    tmp_path, *, builtin_faces: dict[str, str | list[str]] | None = None
) -> SimpleNamespace:
    """只带数据目录的上下文；给了 ``builtin_faces``（编号 → 名字）时，通道的内置表情目录就是这些。"""

    catalog = tmp_path / "stickers.json"
    catalog.write_text(
        json.dumps({"entries": builtin_faces or {}}, ensure_ascii=False), encoding="utf-8"
    )
    channel_media = SimpleNamespace(
        builtin_stickers=builtin_faces is not None, sticker_catalog=catalog
    )
    return SimpleNamespace(
        data_dir=tmp_path, capabilities=SimpleNamespace(channel_media=channel_media)
    )


def _library_state(tmp_path) -> ChatRuntimeState:
    state = ChatRuntimeState()
    bind_all_stores(state, tmp_path)
    return state


async def test_candidates_show_the_picture_follow_the_conversation_and_take_turns(tmp_path):
    """摆给她的表情包写明名字、画面、图上的字和什么时候发：和眼前的话贴近的排最前；同一种情绪最多两张，发过的
    让位给没发过的；起了名却没写什么时候发的梗图不摆，别的会话收来的看不到。"""

    context = _library_context(tmp_path)
    runtime = make_media_runtime()
    state   = _library_state(tmp_path)
    chat_id = group_scope(1)
    seeded  = seed_stickers(
        context,
        chat_id,
        {"name": "一只猫瘫在键盘上，文字内容是“不想动”", "tags": ["摆烂"]},
        {
            "name" : "熊猫头戴着小丑帽",
            "tags" : ["尴尬"],
            "label": "小丑竟是我",
            "usage": "发现自己被耍了的时候",
        },
        {"name": "红衣卡通猪拿着棒棒糖", "tags": ["得意"], "label": "猪猪坏笑"},
        {"name": "小狗原地转圈", "tags": ["开心"]},
        {"name": "小狗叼着飞盘", "tags": ["开心"]},
        {"name": "小狗趴在车窗上", "tags": ["开心"]},
    )
    dogs = dict(zip(("小狗原地转圈", "小狗叼着飞盘", "小狗趴在车窗上"), seeded[3:], strict=True))

    async def block(text: str, chat: str = chat_id) -> str:
        earlier = [user_message("我又被耍了", time.time())]
        return media_candidates_block(
            await offered_media(context, runtime, state, chat_id=chat, text=text, earlier=earlier)
        )

    shown = await block("好尴尬")
    assert "- 小丑竟是我（画面：熊猫头戴着小丑帽；尴尬；发现自己被耍了的时候）" in shown
    assert "- 不想动（画面：一只猫瘫在键盘上；摆烂）" in shown
    assert shown.index("小丑竟是我") < shown.index("不想动")
    assert "猪猪坏笑" not in shown
    first = {dog for dog in dogs if dog in shown}
    assert len(first) == 2

    for dog in first:
        mark_emoji_used_by_hash(context, dogs[dog])
    assert (dogs.keys() - first).pop() in await block("哈哈")
    assert await block("哈哈", group_scope(2)) == ""


async def test_only_a_name_offered_this_turn_is_sent(tmp_path):
    """出站标记只认这一轮摆出的名字：写成表情包的内置表情名照样对上；情绪词、沾边的描述、编的名字，和目录里有却没
    摆出来的内置表情都不发。"""

    context = _library_context(tmp_path, builtin_faces={"285": ["摸鱼", "划水"], "5": "流泪"})
    chat_id = group_scope(1)
    petted, named, puzzled = seed_stickers(
        context,
        chat_id,
        {"name": "一只被抚摸的小狗", "tags": ["放松"]},
        {"name": "阿福", "tags": ["惊讶"]},
        {"name": "猫歪着头，文字内容是“我？”", "tags": ["疑惑"]},
    )
    media = await offered_media(
        context, make_media_runtime(), _library_state(tmp_path), chat_id=chat_id
    )

    assert "内置表情：摸鱼" in media_candidates_block(media).splitlines()

    def sent(marker: str) -> str | None:
        text, part = resolve_outbound_marker(context, f"好 {marker}", media, chat_id=chat_id)
        assert text == "好"
        return part and (part.get("media_hash") or part["face_id"])

    assert sent("[想发表情:一只被抚摸的小狗]") == petted
    assert sent("[想发表情:摸鱼]") == "285"
    assert sent("[想发内置表情:我?]") == puzzled
    # 连候选的括号说明一起抄进来、“想发”后面多打一个字，对上的仍是写了名字的那一张。
    assert sent("[想发表情:阿福（画面：一只橘猫；惊讶）]") == named
    assert sent("[想发表表情:阿福]") == named
    for vague in ("惊讶", "小狗", "抚摸小狗", "被抚摸的狗", "277", "不存在的图"):
        assert sent(f"[想发表情:{vague}]") is None
    for hidden in ("划水", "流泪"):
        assert sent(f"[想发内置表情:{hidden}]") is None


@pytest.mark.parametrize(
    "titles,markers",
    [
        (("表情包",), ["想发表情"]),
        (("内置表情",), ["想发内置表情"]),
        (("图片",), ["想发图片"]),
        (("表情包", "内置表情", "图片"), ["想发表情", "想发内置表情", "想发图片"]),
    ],
)
def test_prompt_only_teaches_the_markers_of_offered_kinds(titles, markers):
    emoji  = EmojiLibraryEntry("h", "h.png", "小狗转圈", ("开心",), "", "", "", 0.0, (), True)
    offers = {
        "表情包" : {"emojis": (emoji,)},
        "内置表情": {"builtins": (BuiltinEntry("285", "摸鱼"),)},
        "图片"  : {"images": (ImageLibraryEntry("k", "h", Path("a.png"), "桌面截图", ""),)},
    }
    media  = OfferedMedia(**{kind: v for title in titles for kind, v in offers[title].items()})
    prompt = outbound_media_prompt(media_candidates_block(media))
    assert re.findall(r"\[(想发\w+):名字\]", prompt) == markers


async def test_media_is_offered_on_request_or_by_chance_after_the_cooldown(tmp_path):
    """她最近六条里发过图就不摆素材，隔了多久、是不是主动开口发的都一样；过了冷却也只按配置的机会摆，刚发过的
    那张先不摆。对方开口要图时一定摆，刚发过的也在内。"""

    context = _library_context(tmp_path)
    runtime = make_media_runtime()
    state   = _library_state(tmp_path)
    chat_id = private_scope(1)
    (sent, fresh) = seed_stickers(
        context,
        chat_id,
        {"name": "猫咪吐舌", "tags": ["搞怪"]},
        {"name": "猴子敬礼", "tags": ["致敬"]},
    )

    async def offered(text: str = "") -> set[str]:
        media = await offered_media(context, runtime, state, chat_id=chat_id, text=text)
        return {entry.media_hash for entry in media.emojis}

    def say(*parts: dict) -> None:
        state.memory_store.append(
            chat_id, role="assistant", name="小青", parts=parts, ts=time.time() - 86400
        )

    say({"kind": "text", "text": "看这个"}, {"kind": "emoji", "media_hash": sent})
    assert await offered("哈哈") == set()
    assert await offered("来个猫猫表情包") == {sent, fresh}

    for _ in range(6):
        say({"kind": "text", "text": "嗯"})
    assert await offered() == {fresh}
    runtime.cfg.media.offer_probability = 0.0
    assert await offered() == set()
    assert await offered("发个表情看看") == {sent, fresh}


_REAL_REQUESTS = (
    "来个猫猫表情包",
    "再来一张",
    "刚才那张图发我",
    "能不能发个表情包",
    "要不要发张图",
    "要不发个表情",
    "不错 再来一张",
    "别的图发我",
    "至少发个表情嘛",
    "我不要图 你发个表情",
    "别发图了 来个表情包",
    "刚才那张发我",
    "刚才那张再发一次",
    "刚才那张图再发一次",
    "把刚才那张图再发一遍",
    "刚刚那张图片发我",
    "能不能把刚才那张图再发一遍",
    "不是这张 刚才那张发我",
)
_NOT_REQUESTS = (
    "不要发图",
    "不用发图",
    "少发表情",
    "别发图",
    "别给我发图",
    "别把图发我",
    "不要再发图",
    "别再随便发表情包",
    "不准发表情包",
    "不需要发图",
    "能不发图吗",
    "别斗图",
    "停止发图",
    "怎么又发表情",
    "你老是发图",
    "怎么一直在发表情包",
    "刚发图的是你吗",
    "你配这个表情包是什么意思",
    "发这个表情什么意思",
    "[表情包：无语；内容：发张图]",
    "刚发的图真搞笑",
    "刚才那张真搞笑",
    "刚才那张别再发了",
    "别把刚才那张再发一次",
    "别把刚才那张图发我",
    "怎么又把那张图再发一遍",
    "那张卷子发我",
    "刚才那句再发一次",
)


@pytest.mark.parametrize(
    "text,asked",
    [*((text, True) for text in _REAL_REQUESTS), *((text, False) for text in _NOT_REQUESTS)],
)
async def test_only_a_real_request_skips_the_cooldown(tmp_path, text, asked):
    """冷却里只有真的开口要图才摆素材；拦着、嫌多、说已经发生的事、没看懂和发来一张表情包都不算要。"""

    context = _library_context(tmp_path)
    state   = _library_state(tmp_path)
    chat_id = private_scope(1)
    seed_stickers(context, chat_id, {"name": "猴子敬礼", "tags": ["致敬"]})
    state.memory_store.append(chat_id, role="assistant", name="小青", content="好呀～")
    media = await offered_media(context, make_media_runtime(), state, chat_id=chat_id, text=text)
    assert bool(media) is asked


LLM = LLMCallConfig(
    temperature            = 0,
    top_p                  = 1,
    max_tokens             = 512,
    timeout_seconds        = 1,
    max_retry              = 0,
    retry_interval_seconds = 0,
)


@pytest.fixture
def state(tmp_path):
    value = ChatRuntimeState()
    bind_all_stores(value, tmp_path)
    return value


def _seed_expressions(state, records: list[ExpressionRecord]) -> None:
    snapshot = state.bw_expr_store.load()
    snapshot.extend(records)
    state.bw_expr_store.save(snapshot)


def _seed_jargon(state, records: list[JargonRecord]) -> None:
    store    = state.bw_jargon_store
    snapshot = store.load()
    snapshot.update({store.key_for(r.content, r.scope_chat_id): r for r in records})
    store.save(snapshot)


async def test_group_sayings_are_offered_by_closeness_once_approved_and_not_just_said(state):
    """给她参考的群友说法：只给本群审核通过、她最近没说过的；和对方这句话贴近的排最前，其余轮换着补。"""

    approved = ("作业最终章", "这波不亏", "主打一个陪伴", "稳了稳了")
    _seed_expressions(
        state,
        [
            ExpressionRecord("a", group_scope(1), approved[0], "赶作业熬到很晚时", checked=True),
            ExpressionRecord("b", group_scope(1), approved[1], "占到小便宜时", checked=True),
            ExpressionRecord("c", group_scope(1), approved[2], "帮不上忙只能陪着时", checked=True),
            ExpressionRecord("d", group_scope(1), approved[3], "事情有把握时", checked=True),
            ExpressionRecord("pending", group_scope(1), "还没审的说法", "赶作业熬夜时"),
            ExpressionRecord("no", group_scope(1), "被否决的说法", "赶作业熬夜时", rejected=True),
            ExpressionRecord("other", group_scope(2), "别的群的说法", "赶作业熬夜时", checked=True),
        ],
    )
    embed = AsyncMock()

    block  = await _offered(state, "又要熬夜赶作业了", embed)
    picked = [phrase for phrase in approved if phrase in block]
    assert len(picked) == 3
    assert min(picked, key=block.index) == "作业最终章"
    assert "还没审" not in block and "被否决" not in block and "别的群" not in block
    # 对方这句话和哪句都不沾边时照样给几句，贴不贴合由她判断。
    unrelated = await _offered(state, "周末去爬山", embed)
    assert sum(phrase in unrelated for phrase in approved) == 3
    state.memory_store.append(
        group_scope(1), role="assistant", name="小青", content="作业最终章 今晚通宵"
    )
    assert "作业最终章" not in await _offered(state, "又要熬夜赶作业了", embed)
    # 没有一句说法带着向量时，不为对方这句话去要向量。
    assert embed.await_count == 0


def test_local_meme_definition_and_transfer_candidates_are_scoped(state):
    _seed_jargon(
        state,
        [
            JargonRecord(
                "电子烧水",
                scope_chat_id = group_scope(1),
                meaning       = "动静很大，实际没有进展",
                usage         = "无效会议和无效忙碌",
                tone          = "轻松自嘲",
                confirmed     = True,
            ),
            JargonRecord("电子烧水", scope_chat_id=group_scope(2), meaning="另一个群的私有定义"),
        ],
    )
    block = jargon_block(
        state, group_scope(1), "电子烧水是什么意思", recent_bot_text(state, group_scope(1))
    )[0]
    assert "动静很大" in block and "轻松自嘲" in block
    assert "私有定义" not in block
    transfer = jargon_block(
        state, group_scope(1), "会议开了三小时还没决定", recent_bot_text(state, group_scope(1))
    )[0]
    assert "无效会议" in transfer
    # 释义确认了、却没记下用在什么场合的词条：提到了才解释，不拿来主动活用。
    _seed_jargon(
        state,
        [
            JargonRecord(
                "连续谱", scope_chat_id=group_scope(1), meaning="没有明显特征的光谱", confirmed=True
            )
        ],
    )
    assert "连续谱" not in jargon_block(state, group_scope(1), "会议开了三小时还没决定", "")[0]
    assert "没有明显特征的光谱" in jargon_block(state, group_scope(1), "连续谱是啥", "")[0]
    state.memory_store.append(
        group_scope(1), role="assistant", name="小青", content="又在电子烧水了"
    )
    assert (
        jargon_block(state, group_scope(1), "今天又开会", recent_bot_text(state, group_scope(1)))[0]
        == ""
    )


def _ai_result(payload) -> AICompletionResult:
    content = json.dumps(payload, ensure_ascii=False)
    return AICompletionResult({"choices": [{"message": {"content": content}}]}, "test", "stop")


def _ai_service(complete, embed=None) -> SimpleNamespace:
    """替掉 AI 服务这个外部边界：``complete`` 是每次调用的结果或处理函数。

    ``embed`` 是向量接口；不给时按没配向量路由处理。
    """

    unconfigured = AsyncMock(side_effect=AIConfigError("AI route is not configured"))
    return SimpleNamespace(complete=complete, embed=embed or unconfigured)


async def _offered(state, said: str, embed) -> str:
    """对方说了 ``said`` 的这一轮，从本群说法库里挑给她参考的几句。"""

    return await expression_context(
        ChatRuntime(XiaoQingChatConfig(), []),
        state,
        {"_ai": _ai_service(AsyncMock(), embed)},
        group_scope(1),
        said,
        recent_bot_text(state, group_scope(1)),
    )


async def _mine(state, said: str | list[str], items: list[dict], *verdicts: dict) -> AsyncMock:
    """对群友的一批发言（``said``，一条或几条）做一次黑话挖掘：模型先回抽取的 ``items``，库里有够
    用法的未确认词条时再依次回 ``verdicts``。"""

    call = AsyncMock(side_effect=[_ai_result(items), *map(_ai_result, verdicts)])
    now = time.time()
    await mine_jargon(
        store               = state.bw_jargon_store,
        chat_id             = group_scope(1),
        bot_name            = "小青",
        expected_generation = "",
        messages            = [
            StoredMessage(role="user", name="用户", content=line, ts=now + index)
            for index, line in enumerate([said] if isinstance(said, str) else said)
        ],
        secrets = {"_ai": _ai_service(call)},
        llm     = LLM,
    )
    return call


async def test_meme_extraction_accepts_supported_correction(state):
    text = "纠正一下，本群的空转指忙半天没有进展，适合轻松自嘲。"
    _seed_jargon(
        state,
        [JargonRecord("空转", scope_chat_id=group_scope(1), meaning="旧含义", confirmed=True)],
    )
    payload = [
        {
            "term"     : "空转",
            "is_jargon": True,
            "meaning"  : "忙碌却没有进展",
            "usage"    : "无效忙碌",
            "tone"     : "轻松自嘲",
            "evidence" : text,
            "explained": True,
        },
        {"term": "凭空新词", "is_jargon": True, "meaning": "无来源"},
    ]
    await _mine(state, text, payload)
    records = state.bw_jargon_store.load()
    record  = records[state.bw_jargon_store.key_for("空转", group_scope(1))]
    assert record.meaning == "忙碌却没有进展"
    assert record.usage == "无效忙碌" and record.tone == "轻松自嘲"
    assert record.confirmed is True
    assert len(records) == 1


def _record(state, term: str) -> JargonRecord:
    return state.bw_jargon_store.load()[state.bw_jargon_store.key_for(term, group_scope(1))]


async def test_candidate_never_overwrites_a_confirmed_meaning(state):
    _seed_jargon(
        state,
        [
            JargonRecord(
                "空转", scope_chat_id=group_scope(1), meaning="已确认的含义", confirmed=True
            )
        ],
    )
    text = "今天又空转了一天"
    await _mine(
        state, text, [{"term": "空转", "is_jargon": True, "meaning": "新猜测", "evidence": text}]
    )
    record = _record(state, "空转")
    assert record.meaning == "已确认的含义" and record.confirmed is True


_TWO_USES = ["对方(甲)：来杯快乐水", "对方(乙)：今天又喝了两瓶快乐水"]


def _pending_word(**fields) -> JargonRecord:
    return JargonRecord(
        "快乐水", scope_chat_id=group_scope(1), count=3, raw_content=list(_TWO_USES), **fields
    )


async def test_inference_confirms_only_with_stated_and_cited_evidence(state):
    _seed_jargon(
        state,
        [
            _pending_word(),
            JargonRecord(
                "乙", scope_chat_id=group_scope(1), meaning="定论", count=3, confirmed=True
            ),
        ],
    )
    verdict = {"meaning": "碳酸饮料", "sufficient": True, "support": [1, 2]}
    call    = await _mine(state, "今天天气不错", [], verdict)
    assert call.await_count == 2
    record = _record(state, "快乐水")
    assert (record.meaning, record.confirmed) == ("碳酸饮料", True)
    assert _record(state, "乙").meaning == "定论"
    prompt = call.await_args.args[1][0]["content"]
    assert "[1]\n对方(甲)：来杯快乐水" in prompt and "[2]\n对方(乙)" in prompt


async def test_term_the_group_keeps_saying_is_counted_and_inferred_without_renomination(state):
    """词条被群友说过几次由代码数：模型这一批没再提它，说够了次数、有了几段用法照样去推断。"""

    _seed_jargon(
        state,
        [
            JargonRecord("快乐水", scope_chat_id=group_scope(1), meaning="某种饮料的叫法"),
            JargonRecord("水", scope_chat_id=group_scope(1), meaning="单个字数不出次数"),
        ],
    )
    said    = ["来杯快乐水", "今天天气不错", "又喝了两瓶快乐水", "明天要开会", "快乐水才是本体"]
    verdict = {"meaning": "碳酸饮料", "sufficient": True, "support": [1, 3]}
    assert (await _mine(state, said, [], verdict)).await_count == 2
    record = _record(state, "快乐水")
    assert (record.count, record.meaning, record.confirmed) == (3, "碳酸饮料", True)
    assert len(record.raw_content) == 3 and all("快乐水" in use for use in record.raw_content)
    assert _record(state, "水").count == 0


@pytest.mark.parametrize(
    "verdict",
    [
        {"meaning": "可能指饮料，具体含义不明确", "sufficient": True, "support": [1, 2]},
        {"meaning": "碳酸饮料", "sufficient": False, "support": [1, 2]},
        {"meaning": "碳酸饮料", "sufficient": "true", "support": [1, 2]},
        {"meaning": "碳酸饮料", "sufficient": True, "support": [1]},
        {"meaning": "碳酸饮料", "sufficient": True, "support": [1, 7]},
        {"meaning": "碳酸饮料", "sufficient": True, "support": [1, 1]},
        {"meaning": "碳酸饮料", "sufficient": True},
    ],
)
async def test_unsupported_or_hedged_inference_stays_a_candidate(state, verdict):
    _seed_jargon(state, [_pending_word()])
    assert (await _mine(state, "今天天气不错", [], verdict)).await_count == 2
    record = _record(state, "快乐水")
    assert record.confirmed is False and record.meaning == verdict["meaning"]
    assert record.last_inference_count == 3  # 等出现更多用法再推断
    assert (await _mine(state, "今天天气不错", [])).await_count == 1


def test_unconfirmed_meaning_is_a_marked_guess_and_never_a_transfer_candidate(state):
    _seed_jargon(
        state,
        [
            JargonRecord(
                "空转",
                scope_chat_id = group_scope(1),
                meaning       = "忙碌却没有进展",
                usage         = "无效忙碌",
                tone          = "轻松自嘲",
            )
        ],
    )
    mentioned = jargon_block(
        state, group_scope(1), "空转是什么意思", recent_bot_text(state, group_scope(1))
    )[0]
    assert "空转：忙碌却没有进展" in mentioned and "未经本群确认的猜测" in mentioned
    assert "无效忙碌" not in mentioned and "轻松自嘲" not in mentioned
    assert (
        jargon_block(
            state, group_scope(1), "今天忙了一天没进展", recent_bot_text(state, group_scope(1))
        )[0]
        == ""
    )


async def _learn(
    state, learned: list[LearnedExpression], said: list[str], complete, embed=None
) -> int:
    """把一批发言（``said``）和这一批学到的说法并进本群的说法库；``complete`` 替掉模型调用，
    ``embed`` 替掉向量接口。"""

    return await upsert_learned(
        store               = state.bw_expr_store,
        chat_id             = group_scope(1),
        learned             = learned,
        said                = said,
        max_store           = 2000,
        expected_generation = "",
        bot_name            = "小青",
        personality         = XiaoQingChatConfig().personality,
        secrets             = {"_ai": _ai_service(complete, embed)},
        llm                 = LLM,
    )


async def test_learned_sayings_are_verbatim_counted_by_use_and_reviewed(state):
    """学到的说法只收逐字出自所标那一行、不带群友名字的片段；按群友说到的条数记数；审核定去留，
    被否决的不再学。"""

    messages = [
        StoredMessage(role="user", name="阿梨", content="这也能迟到 真有你的", ts=1, local_id="m1"),
        StoredMessage(
            role="user", name="阿树", content="真有你的 我直接笑出声", ts=2, local_id="m2"
        ),
        StoredMessage(role="user", name="阿梨", content="阿树今天属于是白给", ts=3, local_id="m3"),
        StoredMessage(role="assistant", name="小青", content="她自己的话不学", ts=4, local_id="m4"),
    ]
    proposals = [
        {"phrase": "真有你的", "situation": "对方干了离谱的事时", "source_id": "m1"},
        {"phrase": "属于是白给", "situation": "有人白白送分时", "source_id": "m3"},
        {"phrase": "凭空编出来的话", "situation": "任何时候", "source_id": "m1"},
        {"phrase": "阿树今天", "situation": "提到某人时", "source_id": "m3"},
        {"phrase": "自己的话", "situation": "任何时候", "source_id": "m4"},
    ]
    verdicts = [
        {"id": "1", "rejected": False, "situation": "别人干了离谱事时"},
        {"id": "2", "rejected": True, "situation": ""},
    ]
    learned = await learn_from_messages(
        secrets={"_ai": _ai_service(AsyncMock(return_value=_ai_result(proposals)))},
        messages = messages,
        llm      = LLM,
        bot_name = "小青",
    )
    assert [item.phrase for item in learned] == ["真有你的", "属于是白给"]

    said = [message.content for message in messages if message.role == "user"]
    assert await _learn(state, learned, said, AsyncMock(return_value=_ai_result(verdicts))) == 2
    records = {record.phrase: record for record in state.bw_expr_store.load()}
    kept, refused = records["真有你的"], records["属于是白给"]
    assert (kept.checked, kept.count, kept.situation) == (True, 2, "别人干了离谱事时")
    assert (refused.checked, refused.rejected) == (False, True)

    # 下一批又有人说：说过的条数接着记；被否决的那句不重新学，也没有要再送审的。
    review = AsyncMock()
    again  = [LearnedExpression("属于是白给", "有人白白送分时")]
    assert await _learn(state, again, ["真有你的", "属于是白给 属于是白给"], review) == 1
    assert review.await_count == 0
    records = {record.phrase: record for record in state.bw_expr_store.load()}
    assert records["真有你的"].count == 3 and records["属于是白给"].rejected is True


async def test_sayings_are_ranked_by_meaning_once_they_have_vectors(state, caplog):
    """审核通过的说法各算一次语义向量存下来：之后和对方这句话意思相近的排最前；向量拿不到时
    说法照样给，退回按字面排。"""

    caplog.set_level(logging.INFO, logger="plugins.xiaoqing_chat")
    sayings = [
        LearnedExpression("寄了", "事情彻底没希望时"),
        LearnedExpression("考试周见", "约人考完再聚时"),
        LearnedExpression("这波不亏", "占到小便宜时"),
        LearnedExpression("稳了稳了", "事情有把握时"),
    ]
    said = [saying.phrase for saying in sayings]
    approved = _ai_result([{"id": str(n), "rejected": False, "situation": ""} for n in range(1, 5)])
    requests: list[list[str]] = []
    available = False

    async def embed(route, texts, *, dimensions):
        """说“没希望”和“挂科”的是一个意思，其余是另一个意思。"""

        requests.append(list(texts))
        if not available:
            raise AIRequestError("timeout")
        return [[1.0, 0.0] if "没希望" in text or "挂科" in text else [0.0, 1.0] for text in texts]

    def first(block: str) -> str:
        return min((phrase for phrase in said if phrase in block), key=block.index)

    # 入库时向量接口不通：说法照样审核入库，取用时按字面排，也不为对方这句话去要向量。
    assert await _learn(state, sayings, said, AsyncMock(return_value=approved), embed) == 4
    assert first(await _offered(state, "这次考试估计要挂科", embed)) == "考试周见"
    assert len(requests) == 1

    # 接口通了：下一批把还没有向量的一次补齐，之后不再重算。
    available = True
    await _learn(state, [], ["寄了 寄了"], AsyncMock(), embed)
    await _learn(state, [], ["稳了稳了"], AsyncMock(), embed)
    assert [len(texts) for texts in requests] == [4, 4]

    assert first(await _offered(state, "这次考试估计要挂科", embed)) == "寄了"
    assert requests[-1] == ["这次考试估计要挂科"]

    available = False
    block     = await _offered(state, "这次考试估计要挂科", embed)
    assert first(block) == "考试周见" and sum(phrase in block for phrase in said) == 3
    assert logged_events(caplog, "expression.embed.unavailable")


async def test_reset_during_expression_review_drops_new_learned_record(state, tmp_path):
    started, release = asyncio.Event(), asyncio.Event()
    approved = _ai_result([{"id": "1", "rejected": False, "situation": ""}])

    async def review(route, messages, **kwargs):
        started.set()
        await release.wait()
        return approved

    # 屏障放在审核说法的那次模型调用上：重置发生在审核进行当中。
    task = asyncio.create_task(
        _learn(state, [LearnedExpression("这波不亏", "占到小便宜时")], ["这波不亏"], review)
    )
    try:
        await asyncio.wait_for(started.wait(), 1)
        await _reset_chat_session(state, group_scope(1), tmp_path)
        release.set()
        assert await task == 0
        assert state.bw_expr_store.load() == []
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
