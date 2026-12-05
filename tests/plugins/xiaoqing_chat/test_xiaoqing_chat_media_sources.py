"""媒体来源、消息段和有效文本。"""

from __future__ import annotations

import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

import tests.helpers.xiaoqing_chat_media_test_support as _fixture_support
from core.ai import AIModelInfo
from core.interfaces import PluginCapabilities
from plugins.xiaoqing_chat.media.event_media import render_event_media
from plugins.xiaoqing_chat.media.event_media_analysis import _prepare_media_for_llm
from tests.helpers.xiaoqing_chat_media_test_support import (
    PNG_BYTES,
    VISION_GATEWAY,
    animated_gif_bytes,
    make_media_runtime,
    raw_media_response,
    render_event_media_text,
    write_png,
)
from tests.helpers.xiaoqing_chat_test_support import ScriptedChatModel

mock_context = _fixture_support.mock_context


def _vision_model(**script) -> ScriptedChatModel:
    """识图 route 上的剧本模型：能看图，``vision=`` 给出识图回答；没写剧本的调用会被记下。"""

    model        = ScriptedChatModel(**script)
    model.models = (
        AIModelInfo("scripted-vision", "scripted", "scripted-vision", ("text", "image")),
    )
    return model


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url,enabled",
    [
        ("https://multimedia.nt.qq.com.cn/download?fileid=test", True),
        ("https://MULTIMEDIA.NT.QQ.COM.CN/download", True),
        ("http://multimedia.nt.qq.com.cn/download", False),
        ("https://multimedia.nt.qq.com.cn.attacker.example/image", False),
        ("https://example.com/image", False),
        ("https://198.18.1.211/image", False),
    ],
)
async def test_qq_media_fake_dns_is_scoped_to_https_host(url, enabled):
    from plugins.xiaoqing_chat.media.sources import _download_url_bytes

    response = SimpleNamespace(body=PNG_BYTES, headers={"Content-Type": "image/png"})
    with patch(
        "plugins.xiaoqing_chat.media.sources.fetch_public_bytes",
        new=AsyncMock(return_value=response),
    ) as fetch:
        payload, mime = await _download_url_bytes(url, max_bytes=1024)
    assert payload == PNG_BYTES and mime == "image/png"
    kwargs = fetch.await_args.kwargs
    assert kwargs["allow_transparent_proxy_fake_dns"] is enabled
    assert kwargs["allowed_hosts"] == (frozenset({"multimedia.nt.qq.com.cn"}) if enabled else None)
    assert kwargs["allowed_schemes"] == ({"https"} if enabled else None)


@pytest.mark.asyncio
async def test_adapter_recovery_retains_size_and_local_path_limits(mock_context):
    from plugins.xiaoqing_chat.media.sources import _resolve_media_bytes

    segment = {"type": "image", "data": {"file": "image-42.image"}}
    media   = SimpleNamespace(
        get_message=AsyncMock(return_value={}),
        get_image=AsyncMock(return_value={"base64": base64.b64encode(PNG_BYTES).decode("ascii")}),
    )
    mock_context.capabilities = PluginCapabilities(onebot_media=media)
    with pytest.raises(FileNotFoundError):
        await _resolve_media_bytes(
            segment, context=mock_context, max_bytes=8, event={"message_id": 42}
        )
    assert media.get_image.await_count == 1
    media.get_image.reset_mock()
    segment["data"]["file"] = "C:/outside/adapter-cache.png"
    with pytest.raises(FileNotFoundError):
        await _resolve_media_bytes(
            segment, context=mock_context, max_bytes=1024, event={"message_id": 42}
        )
    media.get_image.assert_not_awaited()


@pytest.mark.asyncio
async def test_ordinary_image_recovery_keeps_multiple_attachments_distinct(mock_context):
    from plugins.xiaoqing_chat.media.sources import _resolve_media_bytes

    media = SimpleNamespace(
        get_message=AsyncMock(
            return_value={
                "message": [
                    {"type": "image", "data": {"file": "other-a.image"}},
                    {"type": "image", "data": {"file": "other-b.image"}},
                ]
            }
        ),
        get_image=AsyncMock(return_value={}),
    )
    mock_context.capabilities = PluginCapabilities(onebot_media=media)
    with pytest.raises(FileNotFoundError):
        await _resolve_media_bytes(
            {"type": "image", "data": {"file": "wanted.image"}},
            context   = mock_context,
            max_bytes = 1024,
            event     = {"message_id": 42},
        )
    media.get_image.assert_awaited_once_with(file="wanted.image", file_id=None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "file_value",
    [
        "base64://" + base64.b64encode(PNG_BYTES).decode("ascii"),
        "data:image/png;base64," + base64.b64encode(PNG_BYTES).decode("ascii"),
    ],
)
async def test_render_event_media_text_supports_inline_image_sources(mock_context, file_value):
    runtime                   = make_media_runtime()
    mock_context.capabilities = PluginCapabilities()
    event                     = {
        "message": [{"type": "image", "data": {"file": file_value, "name": "inline_image.png"}}]
    }

    text = await render_event_media_text(event, context=mock_context, runtime=runtime)

    cached_files = list((mock_context.data_dir / "media" / "inbox").glob("*"))
    assert text.startswith("[图片：")
    assert cached_files


@pytest.mark.asyncio
async def test_render_event_media_blocks_private_image_url_without_download(mock_context):
    runtime = make_media_runtime()
    event   = {
        "message": [
            {
                "type": "image",
                "data": {"url": "http://127.0.0.1/private.png"},
            }
        ]
    }
    from plugins.xiaoqing_chat.media.sources import _download_url_bytes

    with patch("aiohttp.ClientSession") as network:
        with pytest.raises(ValueError, match="non-public"):
            await _download_url_bytes("http://127.0.0.1/private.png", max_bytes=1024)
        rendered = await render_event_media(event, context=mock_context, runtime=runtime)
    network.assert_not_called()
    assert len(rendered) == 1
    assert rendered[0].marker.startswith("[图片：")


@pytest.mark.asyncio
async def test_render_event_media_blocks_file_uri_outside_plugin_data_dir(mock_context, tmp_path):
    runtime = make_media_runtime()
    outside = write_png(tmp_path / "outside.png")
    event   = {
        "message": [
            {
                "type": "image",
                "data": {"file": outside.as_uri()},
            }
        ]
    }

    model = _vision_model(vision='{"kind":"image","description":"不该被看到"}')
    mock_context.capabilities = PluginCapabilities(ai=model)  # type: ignore[arg-type]

    rendered = await render_event_media(event, context=mock_context, runtime=runtime)

    assert model.calls == []
    cached_files = list((mock_context.data_dir / "media" / "inbox").glob("*"))
    assert len(rendered) == 1
    assert rendered[0].marker.startswith("[图片：")
    assert cached_files == []


@pytest.mark.asyncio
async def test_render_event_media_text_transcodes_octet_stream_sticker_for_vision(mock_context):
    runtime = make_media_runtime()
    event   = {
        "message": [
            {
                "type": "image",
                "data": {
                    "url"             : "https://example.com/store_emoji.bin",
                    "emoji_package_id": 1001,
                    "emoji_id"        : "emo-1",
                    "summary"         : "[动画表情]",
                },
            }
        ]
    }
    captured_urls: list[str] = []
    captured_prompt          = ""

    async def _fake_chat_raw(*, messages, **kwargs):
        nonlocal captured_prompt
        content         = messages[1]["content"]
        captured_prompt = content[0]["text"]
        image_url       = content[1]["image_url"]["url"]
        captured_urls.append(image_url)
        return raw_media_response(
            '{"kind":"emoji","description":"一只猫皱着脸，配字是苦鲁西","emotion_tags":["委屈","难受"]}'
        )

    with (
        patch(
            "plugins.xiaoqing_chat.media.sources._download_url_bytes",
            new=AsyncMock(return_value=(animated_gif_bytes(), "application/octet-stream")),
        ),
        patch(
            VISION_GATEWAY,
            new=AsyncMock(side_effect=_fake_chat_raw),
        ),
    ):
        text = await render_event_media_text(event, context=mock_context, runtime=runtime)

    assert text == "[表情包：委屈，难受]"
    assert captured_urls and captured_urls[0].startswith("data:image/png;base64,")
    assert "同一个动画表情里抽取的" in captured_prompt
    assert "不是多个人物" in captured_prompt
    assert event["_xc_new_emoji_count"] == 1


def test_prepare_media_for_llm_never_sends_original_when_decode_fails(mock_context):
    image_path = mock_context.data_dir / "decode_failure.png"
    image_path.write_bytes(b"not an image")
    resolved = SimpleNamespace(
        mime_type   = "image/png",
        cached_path = image_path,
        is_animated = False,
    )

    with pytest.raises(ValueError, match="decode"):
        _prepare_media_for_llm(resolved)


@pytest.mark.asyncio
async def test_render_event_media_text_fetches_mface_image_via_onebot_apis(mock_context):
    runtime = make_media_runtime()
    event   = {
        "message_id": 42,
        "message"   : [
            {
                "type": "mface",
                "data": {
                    "emoji_package_id": 1001,
                    "emoji_id"        : "emo-1",
                    "key"             : "pkg_123",
                    "summary"         : "无语",
                },
            }
        ],
    }

    media = SimpleNamespace(
        get_message=AsyncMock(
            return_value={
                "message": [
                    {
                        "type": "image",
                        "data": {
                            "file_id": "file-1",
                            "summary": "无语",
                        },
                    }
                ]
            }
        ),
        get_image=AsyncMock(
            return_value={
                "base64"   : base64.b64encode(PNG_BYTES).decode("ascii"),
                "file_name": "sticker.png",
            }
        ),
    )
    mock_context.capabilities = PluginCapabilities(onebot_media=media)

    text = await render_event_media_text(event, context=mock_context, runtime=runtime)

    assert text.startswith("[表情包：")
    assert event["_xc_new_emoji_count"] == 1
    media.get_message.assert_awaited_once_with(42)
    media.get_image.assert_awaited_once_with(file_id="file-1", file=None)


@pytest.mark.asyncio
async def test_render_event_media_text_falls_back_to_store_emoji_summary_when_download_fails(
    mock_context,
):
    runtime = make_media_runtime()
    event   = {
        "message": [
            {
                "type": "image",
                "data": {
                    "url"             : "https://example.com/store_emoji.bin",
                    "emoji_package_id": 1001,
                    "emoji_id"        : "emo-1",
                    "key"             : "pkg_123",
                },
            }
        ]
    }

    with patch(
        "plugins.xiaoqing_chat.media.sources._download_url_bytes",
        new=AsyncMock(side_effect=FileNotFoundError("expired")),
    ):
        text = await render_event_media_text(event, context=mock_context, runtime=runtime)

    assert text.startswith("[表情包：")
