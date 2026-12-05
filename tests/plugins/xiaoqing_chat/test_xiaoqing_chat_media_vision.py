"""视觉分析、重试和降级。"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio

import tests.helpers.xiaoqing_chat_media_test_support as _fixture_support
from plugins.xiaoqing_chat.runtime_state import get_state
from tests.helpers.assertions import logged_events
from tests.helpers.xiaoqing_chat_media_test_support import (
    PNG_BYTES,
    VISION_GATEWAY,
    make_media_runtime,
    raw_media_response,
    render_event_media_text,
)

mock_context = _fixture_support.mock_context


@pytest_asyncio.fixture
async def refine_tasks():
    """真实的后台任务登记：返回当前还在跑的任务，测试里等它们做完；收尾取消没做完的。"""

    state = get_state()
    try:
        yield lambda: list(state.background_tasks())
    finally:
        pending = list(state.background_tasks())
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


@pytest.mark.asyncio
async def test_render_event_media_text_preserves_visible_text_for_text_heavy_screenshot(
    mock_context,
):
    runtime = make_media_runtime()
    event   = {
        "message": [{"type": "image", "data": {"url": "https://example.com/news_screenshot.jpg"}}]
    }
    captured: dict[str, object] = {}

    async def _fake_chat_raw(**kwargs):
        messages               = kwargs["messages"]
        captured["prompt"]     = messages[1]["content"][0]["text"]
        captured["max_tokens"] = kwargs["max_tokens"]
        return raw_media_response(
            json.dumps(
                {
                    "kind"        : "image",
                    "description" : "新闻截图，福岛陆上自卫队射击训练误燃干草引发山火，灭火后下山又遭熊袭击",
                    "visible_text": "22日福岛县陆上自卫队射击训练误燃干草，花5小时扑灭山火，下山时遭熊袭击导致队员受伤",
                    "emotion_tags": ["离谱", "惊险"],
                },
                ensure_ascii=False,
            )
        )

    with (
        patch(
            "plugins.xiaoqing_chat.media.sources._download_url_bytes",
            new=AsyncMock(return_value=(PNG_BYTES, "image/png")),
        ),
        patch(
            VISION_GATEWAY,
            new=AsyncMock(side_effect=_fake_chat_raw),
        ),
    ):
        text = await render_event_media_text(event, context=mock_context, runtime=runtime)

    prompt = str(captured["prompt"])
    assert "visible_text" in prompt
    assert captured["max_tokens"] >= 800
    assert "射击训练误燃干草" in text
    assert "5小时" in text
    assert "熊袭击导致队员受伤" in text


@pytest.mark.asyncio
async def test_text_on_the_image_is_not_mistaken_for_a_vision_refusal(mock_context):
    """图上写着“无法访问”、带下载参数的网址，都是图的内容；读出来的结果照常采用。"""

    runtime = make_media_runtime()
    event   = {"message": [{"type": "image", "data": {"url": "https://example.com/notice.png"}}]}
    calls   = 0

    async def _fake_chat_raw(**kwargs):
        nonlocal calls
        calls += 1
        return raw_media_response(
            json.dumps(
                {
                    "kind"        : "image",
                    "description" : "网页通知截图，蓝色标题栏。",
                    "visible_text": "系统维护通知\n10月25日 0:00-6:00 图书馆数据库无法访问，"
                    "https://lib.example.edu/download?appid=lib 同步停用",
                    "emotion_tags": [],
                },
                ensure_ascii=False,
            )
        )

    with (
        patch(
            "plugins.xiaoqing_chat.media.sources._download_url_bytes",
            new=AsyncMock(return_value=(PNG_BYTES, "image/png")),
        ),
        patch(
            VISION_GATEWAY,
            new=AsyncMock(side_effect=_fake_chat_raw),
        ),
    ):
        text = await render_event_media_text(event, context=mock_context, runtime=runtime)

    assert calls == 1
    assert "图书馆数据库无法访问" in text
    assert "download?appid=lib" in text
    assert "网页通知截图，蓝色标题栏，文字内容是“系统维护通知 10月25日" in text


@pytest.mark.asyncio
async def test_render_event_media_text_falls_back_after_semantic_retry_exhausted(
    mock_context, caplog
):
    runtime = make_media_runtime()
    event = {"message": [{"type": "image", "data": {"url": "https://example.com/cat_photo.png"}}]}
    used_models: list[str] = []

    async def _fake_chat_raw(*, secrets, **kwargs):
        model = secrets["_pinned_model"]
        used_models.append(model)
        if model == "glm-4.6v-flash":
            return raw_media_response('```json\n{"kind":"image","description":"')
        return raw_media_response(
            json.dumps({"kind": "image", "description": "窗边猫猫"}, ensure_ascii=False)
        )

    with (
        patch(
            "plugins.xiaoqing_chat.media.sources._download_url_bytes",
            new=AsyncMock(return_value=(PNG_BYTES, "image/png")),
        ),
        patch(
            VISION_GATEWAY,
            new=AsyncMock(side_effect=_fake_chat_raw),
        ),
    ):
        text = await render_event_media_text(event, context=mock_context, runtime=runtime)

    assert text == "[图片：窗边猫猫]"
    assert used_models == ["glm-4.6v-flash", "glm-4.6v-flash", "glm-4.6v"]
    assert logged_events(caplog, "media.analyze.provider_retry")
    fallbacks = logged_events(caplog, "media.analyze.provider_fallback")
    assert [event.fields["to_provider"] for event in fallbacks] == ["glm-4.6v"]


@pytest.mark.asyncio
async def test_render_event_media_text_falls_back_immediately_on_request_timeout(
    mock_context, caplog
):
    runtime = make_media_runtime()
    event = {"message": [{"type": "image", "data": {"url": "https://example.com/cat_photo.png"}}]}
    used_models: list[str] = []

    async def _fake_chat_raw(*, secrets, **kwargs):
        model = secrets["_pinned_model"]
        used_models.append(model)
        if model == "glm-4.6v-flash":
            raise TimeoutError()
        return raw_media_response(
            json.dumps({"kind": "image", "description": "草地小狗"}, ensure_ascii=False)
        )

    with (
        patch(
            "plugins.xiaoqing_chat.media.sources._download_url_bytes",
            new=AsyncMock(return_value=(PNG_BYTES, "image/png")),
        ),
        patch(
            VISION_GATEWAY,
            new=AsyncMock(side_effect=_fake_chat_raw),
        ),
    ):
        text = await render_event_media_text(event, context=mock_context, runtime=runtime)

    assert text == "[图片：草地小狗]"
    assert used_models == ["glm-4.6v-flash", "glm-4.6v"]
    fallbacks = logged_events(caplog, "media.analyze.provider_fallback")
    assert [event.fields["to_provider"] for event in fallbacks] == ["glm-4.6v"]


@pytest.mark.asyncio
async def test_render_event_media_text_defers_slow_emoji_refine_and_uses_detail(
    mock_context, refine_tasks, caplog
):
    runtime = make_media_runtime(
        enable_emoji_refine_background = True,
        emoji_refine_timeout_seconds   = 0.01,
    )
    event = {
        "message": [
            {
                "type": "image",
                "data": {
                    "url"             : "https://example.com/store_emoji.jpg",
                    "emoji_package_id": 1001,
                    "summary"         : "[动画表情]",
                },
            }
        ]
    }

    async def _fake_chat_raw(*, messages, **kwargs):
        content = messages[1]["content"]
        if isinstance(content, list):
            return raw_media_response(
                json.dumps(
                    {
                        "kind"        : "emoji",
                        "description" : "一只黑色猫咪，眼睛瞪得很大",
                        "emotion_tags": ["惊讶", "警觉"],
                    },
                    ensure_ascii=False,
                )
            )
        await asyncio.sleep(60)

    with (
        patch(
            "plugins.xiaoqing_chat.media.sources._download_url_bytes",
            new=AsyncMock(return_value=(PNG_BYTES, "image/png")),
        ),
        patch(
            VISION_GATEWAY,
            new=AsyncMock(side_effect=_fake_chat_raw),
        ),
    ):
        text = await render_event_media_text(event, context=mock_context, runtime=runtime)
        await asyncio.wait_for(asyncio.gather(*refine_tasks()), timeout=5)

    assert text == "[表情包：惊讶，警觉]"
    assert logged_events(caplog, "media.analyze.refine.background.timeout")


@pytest.mark.asyncio
async def test_render_event_media_text_does_not_leak_download_query_into_fallback_label(
    mock_context,
):
    runtime = make_media_runtime()
    event   = {
        "message": [
            {
                "type": "image",
                "data": {
                    "url": "https://example.com/download?appid=1407&fileid=EhR8SaLBMCs4n",
                },
            }
        ]
    }

    async def _fake_chat_raw(*, messages, **kwargs):
        content = messages[1]["content"]
        if isinstance(content, list):
            return raw_media_response(
                json.dumps(
                    {"kind": "image", "description": "", "emotion_tags": []}, ensure_ascii=False
                )
            )
        return raw_media_response(
            json.dumps({"description": "", "emotion_tags": []}, ensure_ascii=False)
        )

    with (
        patch(
            "plugins.xiaoqing_chat.media.sources._download_url_bytes",
            new=AsyncMock(return_value=(PNG_BYTES, "image/png")),
        ),
        patch(
            VISION_GATEWAY,
            new=AsyncMock(side_effect=_fake_chat_raw),
        ),
    ):
        text = await render_event_media_text(event, context=mock_context, runtime=runtime)

    assert text == "[图片：图片内容暂时无法识别]"


@pytest.mark.asyncio
async def test_render_event_media_text_resolves_remote_url_into_cache(mock_context):
    runtime = make_media_runtime()
    event   = {"message": [{"type": "image", "data": {"url": "https://example.com/cat_photo.png"}}]}

    with (
        patch(
            "plugins.xiaoqing_chat.media.sources._download_url_bytes",
            new=AsyncMock(return_value=(PNG_BYTES, "image/png")),
        ),
        patch(
            VISION_GATEWAY,
            new=AsyncMock(side_effect=TimeoutError()),
        ),
    ):
        text = await render_event_media_text(event, context=mock_context, runtime=runtime)

    cached_files = list((mock_context.data_dir / "media" / "inbox").glob("*"))
    assert text.startswith("[图片：")
    assert cached_files


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ["glm-4.6v-flash", "glm-4.1v-thinking-flash"])
async def test_vision_request_preserves_configured_budget_and_controls(monkeypatch, model):
    from plugins.xiaoqing_chat.llm.llm_config import LLMCallConfig
    from plugins.xiaoqing_chat.media import event_media_analysis as analysis

    runtime = make_media_runtime()
    llm     = LLMCallConfig(
        temperature            = 0.35,
        top_p                  = 0.75,
        max_tokens             = 317,
        timeout_seconds        = 4,
        total_timeout_seconds  = 11,
        max_retry              = 2,
        retry_interval_seconds = 0.3,
    )
    runtime.cfg._llm_configs["vision"] = llm
    complete                           = AsyncMock(
        return_value=(
            {"choices": [{"message": {"content": "description"}, "finish_reason": "stop"}]},
            "vision-test",
        )
    )
    monkeypatch.setattr(analysis, "chat_completions_raw_with_profile", complete)
    service = SimpleNamespace(list_models=lambda *args, **kwargs: ())
    result = await analysis._call_media_llm_once(
        runtime    = runtime,
        secrets    = {"_ai": service, "model": model},
        messages   = [{"role": "user", "content": "image"}],
        max_tokens = llm.max_tokens,
    )
    kwargs = complete.await_args.kwargs
    assert {key: kwargs[key] for key in llm.as_kwargs()} == llm.as_kwargs()
    assert kwargs["route"] == "vision"
    assert result.used_secrets["_effective_max_tokens"] == 317
    assert analysis._media_detail_base_max_tokens_for_reason("length_truncated", 317) == 634
