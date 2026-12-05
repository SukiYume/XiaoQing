"""回复生成上下文、超限重建和草稿结构。"""

from __future__ import annotations

import pytest
from PIL import Image

import tests.helpers.xiaoqing_chat_test_support as _fixture_support
from plugins.xiaoqing_chat import reply_draft
from plugins.xiaoqing_chat.media.models import RenderedMedia
from plugins.xiaoqing_chat.memory.person_profile import clear_profiles_and_memory
from plugins.xiaoqing_chat.reply_payload import build_reply_payload_from_parts
from tests.helpers.xiaoqing_chat_test_support import (
    ScriptedChatModel,
    chat_message_event,
    draft_reply,
    scripted_chat_context,
    settle_chat_background,
)

mock_context       = _fixture_support.mock_context
sample_group_event = _fixture_support.sample_group_event


@pytest.mark.asyncio
async def test_reply_route_gets_current_image_and_retains_the_text_projection(
    mock_context, sample_group_event, tmp_path
):
    path = tmp_path / "photo.png"
    Image.new("RGB", (2, 2), "blue").save(path)
    summary = "[图片：一张蓝色的图]"

    async def reply(call):
        adapter = call.kwargs["adapt_messages"]
        direct  = await adapter(call.messages, ("text", "image"))
        assert direct[1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
        fallback = await adapter(call.messages, ("text",))
        assert fallback == call.messages
        assert summary in fallback[1]["content"]
        return "看到了。"

    model = ScriptedChatModel(reply=reply)
    scripted_chat_context(mock_context, model)
    event                             = chat_message_event(sample_group_event, "看这张图")
    event["_xc_effective_user_parts"] = (
        {"kind": "text", "text": "看这张图"},
        {"kind": "image", "description": "一张蓝色的图", "file_path": str(path)},
    )
    event["_xc_rendered_media_items"] = [
        RenderedMedia("image-hash", "image", "一张蓝色的图", (), summary, cached_path=path)
    ]
    draft = await draft_reply(mock_context, event, text=f"看这张图{summary}")

    assert draft is not None and draft.text == "看到了。"
    await settle_chat_background(mock_context, model)


@pytest.mark.asyncio
async def test_generate_reply_draft_exposes_canonical_text_parts(mock_context, sample_group_event):
    model = ScriptedChatModel(reply="第一句。第二句")
    scripted_chat_context(mock_context, model)

    draft = await draft_reply(
        mock_context,
        chat_message_event(sample_group_event, "你好"),
        text="你好",
    )

    assert draft is not None
    # 分段之间以空行分隔，最终发送按空行拆成与分段结果一致的两个气泡。
    assert draft.text == "第一句。\n\n第二句"
    assert draft.text_parts == ("第一句。", "第二句")
    payload = build_reply_payload_from_parts(draft.parts)
    assert len(payload.outbound_batches) == 2
    await settle_chat_background(mock_context, model)


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["[想发QQ表情：微笑]", "去这里看看 https://unknown.example/link"])
async def test_unavailable_media_or_unsourced_link_is_repaired_before_delivery(
    mock_context, sample_group_event, monkeypatch, first
):
    model = ScriptedChatModel(reply=[first, "好呀"])
    scripted_chat_context(mock_context, model)
    monkeypatch.setattr(reply_draft, "marker_media_part", lambda *args, **kwargs: None)
    event = chat_message_event(sample_group_event, "好久不见")
    draft = await draft_reply(mock_context, event, text="好久不见", forced=True)
    assert draft is not None
    payload = build_reply_payload_from_parts(draft.parts)
    assert draft.text_parts == ("好呀",) and draft.media_marker is None
    assert len(payload.outbound_batches) == 1 and len(model.calls_of("reply")) == 2
    await settle_chat_background(mock_context, model)


@pytest.mark.asyncio
async def test_reset_during_generation_discards_candidate(mock_context, sample_group_event):
    event = chat_message_event(sample_group_event, "晚上见", _xc_session_generation="")

    def reset_while_writing(call):
        clear_profiles_and_memory(mock_context.data_dir, f"g{event['group_id']}", None)
        return "晚上见"

    model = ScriptedChatModel(reply=reset_while_writing)
    scripted_chat_context(mock_context, model)
    assert await draft_reply(mock_context, event, text="晚上见", forced=True) is None
    assert len(model.calls_of("reply")) == 1
    await settle_chat_background(mock_context, model)
