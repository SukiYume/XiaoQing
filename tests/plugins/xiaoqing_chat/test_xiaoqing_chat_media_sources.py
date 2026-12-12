"""媒体来源、消息段和有效文本。"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from core.sdk.ai import AIModelInfo
from core.sdk.interfaces import PluginCapabilities
from plugins.xiaoqing_chat.generation_limiter import GenerationLimiter, GenerationLimitExceeded
from plugins.xiaoqing_chat.media.emoji_library import collect_emoji_candidate, load_emoji_library
from plugins.xiaoqing_chat.media.event_media import RenderedMedia, render_event_media
from plugins.xiaoqing_chat.media.event_media_analysis import _prepare_media_for_llm
from plugins.xiaoqing_chat.media.sources import _prune_media_inbox
from tests.helpers import group_scope, private_scope
from tests.helpers.xiaoqing_chat_test_support import (
    PNG_BYTES,
    VISION_GATEWAY,
    ScriptedChatModel,
    animated_gif_bytes,
    make_media_runtime,
    raw_media_response,
    render_event_media_text,
    write_png,
)


def _vision_model(**script) -> ScriptedChatModel:
    """识图 route 上的剧本模型：能看图，``vision=`` 给出识图回答；没写剧本的调用会被记下。"""

    model        = ScriptedChatModel(**script)
    model.models = (
        AIModelInfo("scripted-vision", "scripted", "scripted-vision", ("text", "image")),
    )
    return model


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
        payload, mime = await _download_url_bytes(
            url, max_bytes=1024, proxy_hosts=frozenset({"multimedia.nt.qq.com.cn"})
        )
    assert payload == PNG_BYTES and mime == "image/png"
    kwargs = fetch.await_args.kwargs
    assert kwargs["allow_transparent_proxy_fake_dns"] is enabled
    assert kwargs["allowed_hosts"] == (frozenset({"multimedia.nt.qq.com.cn"}) if enabled else None)
    assert kwargs["allowed_schemes"] == ({"https"} if enabled else None)


async def test_adapter_recovery_retains_size_and_local_path_limits(media_context):
    from plugins.xiaoqing_chat.media.sources import _resolve_media_bytes

    segment = {"type": "image", "data": {"file": "image-42.image"}}
    media   = SimpleNamespace(
        get_message=AsyncMock(return_value={}),
        get_image=AsyncMock(return_value={"base64": base64.b64encode(PNG_BYTES).decode("ascii")}),
    )
    media_context.capabilities = PluginCapabilities(channel_media=media)
    with pytest.raises(FileNotFoundError):
        await _resolve_media_bytes(
            segment, context=media_context, max_bytes=8, event={"message_id": 42}
        )
    assert media.get_image.await_count == 1
    media.get_image.reset_mock()
    segment["data"]["file"] = "C:/outside/adapter-cache.png"
    with pytest.raises(FileNotFoundError):
        await _resolve_media_bytes(
            segment, context=media_context, max_bytes=1024, event={"message_id": 42}
        )
    media.get_image.assert_not_awaited()


async def test_ordinary_image_recovery_keeps_multiple_attachments_distinct(media_context):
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
    media_context.capabilities = PluginCapabilities(channel_media=media)
    with pytest.raises(FileNotFoundError):
        await _resolve_media_bytes(
            {"type": "image", "data": {"file": "wanted.image"}},
            context   = media_context,
            max_bytes = 1024,
            event     = {"message_id": 42},
        )
    media.get_image.assert_awaited_once_with(file="wanted.image", file_id=None)


@pytest.mark.parametrize(
    "file_value",
    [
        "base64://" + base64.b64encode(PNG_BYTES).decode("ascii"),
        "data:image/png;base64," + base64.b64encode(PNG_BYTES).decode("ascii"),
    ],
)
async def test_render_event_media_text_supports_inline_image_sources(media_context, file_value):
    runtime                    = make_media_runtime()
    media_context.capabilities = PluginCapabilities()
    event                      = {
        "message": [{"type": "image", "data": {"file": file_value, "name": "inline_image.png"}}]
    }

    text = await render_event_media_text(event, context=media_context, runtime=runtime)

    cached_files = list((media_context.data_dir / "media" / "inbox").glob("*"))
    assert text.startswith("[图片：")
    assert cached_files


async def test_render_event_media_blocks_private_image_url_without_download(media_context):
    runtime = make_media_runtime()
    event   = {"message": [{"type": "image", "data": {"url": "http://127.0.0.1/private.png"}}]}
    from plugins.xiaoqing_chat.media.sources import _download_url_bytes

    with patch("aiohttp.ClientSession") as network:
        with pytest.raises(ValueError, match="non-public"):
            await _download_url_bytes("http://127.0.0.1/private.png", max_bytes=1024)
        rendered = await render_event_media(event, context=media_context, runtime=runtime)
    network.assert_not_called()
    assert len(rendered) == 1
    assert rendered[0].marker.startswith("[图片：")


async def test_render_event_media_blocks_file_uri_outside_plugin_data_dir(media_context, tmp_path):
    runtime = make_media_runtime()
    outside = write_png(tmp_path / "outside.png")
    event   = {"message": [{"type": "image", "data": {"file": outside.as_uri()}}]}

    model = _vision_model(vision='{"kind":"image","description":"不该被看到"}')
    media_context.capabilities = PluginCapabilities(ai=model)  # type: ignore[arg-type]

    rendered = await render_event_media(event, context=media_context, runtime=runtime)

    assert model.calls == []
    cached_files = list((media_context.data_dir / "media" / "inbox").glob("*"))
    assert len(rendered) == 1
    assert rendered[0].marker.startswith("[图片：")
    assert cached_files == []


async def test_render_event_media_text_transcodes_octet_stream_sticker_for_vision(media_context):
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
        patch(VISION_GATEWAY, new=AsyncMock(side_effect=_fake_chat_raw)),
    ):
        text = await render_event_media_text(event, context=media_context, runtime=runtime)

    assert text == "[表情包：委屈，难受]"
    assert captured_urls and captured_urls[0].startswith("data:image/png;base64,")
    assert "同一个动画表情里抽取的" in captured_prompt
    assert "不是多个人物" in captured_prompt
    assert event["_xc_new_emoji_count"] == 1


def test_prepare_media_for_llm_never_sends_original_when_decode_fails(media_context):
    image_path = media_context.data_dir / "decode_failure.png"
    image_path.write_bytes(b"not an image")
    resolved = SimpleNamespace(mime_type="image/png", cached_path=image_path, is_animated=False)

    with pytest.raises(ValueError, match="decode"):
        _prepare_media_for_llm(resolved)


async def test_render_event_media_text_fetches_mface_image_via_onebot_apis(media_context):
    runtime = make_media_runtime()
    event   = {
        "message_id": 42,
        "message"   : [
            {
                "type": "sticker",
                "data": {
                    "format"          : "animated",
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
                "message": [{"type": "image", "data": {"file_id": "file-1", "summary": "无语"}}]
            }
        ),
        get_image=AsyncMock(
            return_value={
                "base64"   : base64.b64encode(PNG_BYTES).decode("ascii"),
                "file_name": "sticker.png",
            }
        ),
    )
    media_context.capabilities = PluginCapabilities(channel_media=media)

    text = await render_event_media_text(event, context=media_context, runtime=runtime)

    assert text.startswith("[表情包：")
    assert event["_xc_new_emoji_count"] == 1
    media.get_message.assert_awaited_once_with(42)
    media.get_image.assert_awaited_once_with(file_id="file-1", file=None)


async def test_render_event_media_text_falls_back_to_store_emoji_summary_when_download_fails(
    media_context,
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
        text = await render_event_media_text(event, context=media_context, runtime=runtime)

    assert text.startswith("[表情包：")


_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


async def test_auto_emoji_remains_chat_scoped(tmp_path):
    context = SimpleNamespace(data_dir=tmp_path)
    runtime = make_media_runtime()
    source  = tmp_path / "source.png"
    source.write_bytes(_PNG)
    rendered = RenderedMedia(
        media_hash   = hashlib.sha256(_PNG).hexdigest(),
        kind         = "emoji",
        description  = "猫猫疑惑",
        emotion_tags = ("疑惑",),
        marker       = "[表情包：猫猫疑惑]",
        cached_path  = source,
    )

    result = collect_emoji_candidate(
        context,
        runtime,
        rendered,
        source_path    = source,
        source_chat_id = group_scope(100),
        source_user_id = private_scope(1),
    )
    assert result is not None
    assert len(await load_emoji_library(context, runtime, chat_id=group_scope(100))) == 1
    assert await load_emoji_library(context, runtime, chat_id=group_scope(200)) == []


@pytest.mark.parametrize("damage", ["deleted", "truncated", "tampered"])
async def test_pending_emoji_index_damage_never_promotes_to_global(tmp_path, damage: str):
    context = SimpleNamespace(data_dir=tmp_path)
    runtime = make_media_runtime(emoji_auto_collect_requires_approval=True)
    source = tmp_path / "pending-source.png"
    source.write_bytes(_PNG)
    rendered = RenderedMedia(
        media_hash   = hashlib.sha256(_PNG).hexdigest(),
        kind         = "emoji",
        description  = "待审核猫猫",
        emotion_tags = ("疑惑",),
        marker       = "[表情包：待审核猫猫]",
        cached_path  = source,
    )
    assert collect_emoji_candidate(
        context, runtime, rendered, source_path=source, source_chat_id=group_scope(100)
    )
    index_path = tmp_path / "media" / "library" / "index.json"
    if damage == "deleted":
        index_path.unlink()
    elif damage == "truncated":
        index_path.write_text("{", encoding="utf-8")
    else:
        payload = json.loads(index_path.read_text(encoding="utf-8"))
        record = payload["entries"][rendered.media_hash]
        record.update({"status": "active", "visibility": "global", "global_approved": True})
        index_path.write_text(json.dumps(payload), encoding="utf-8")

    assert (
        await load_emoji_library(context, runtime, repair_invalid=False, chat_id=group_scope(200))
        == []
    )
    repaired = json.loads(index_path.read_text(encoding="utf-8"))
    record = repaired["entries"][rendered.media_hash]
    assert record["status"] == "pending"
    assert record["visibility"] == "chat"
    assert record["global_approved"] is False


async def test_generation_limiter_applies_to_every_admitted_request():
    limiter = GenerationLimiter()
    entered = asyncio.Event()
    release = asyncio.Event()

    async def first():
        async with limiter.admit(
            chat_id                    = group_scope(1),
            user_id                    = private_scope(1),
            max_global                 = 1,
            max_per_chat               = 1,
            max_per_user               = 1,
            max_calls_per_user_per_day = 2,
        ):
            entered.set()
            await release.wait()

    task = asyncio.create_task(first())
    await entered.wait()
    with pytest.raises(GenerationLimitExceeded, match="global_inflight"):
        async with limiter.admit(
            chat_id                    = group_scope(2),
            user_id                    = private_scope(2),
            max_global                 = 1,
            max_per_chat               = 1,
            max_per_user               = 1,
            max_calls_per_user_per_day = 2,
        ):
            pass
    release.set()
    await task


async def test_media_count_and_resource_limits_are_hard(tmp_path):
    runtime = make_media_runtime(max_media_per_message=2)
    context = SimpleNamespace(data_dir=tmp_path)
    event = {
        "message": [
            {
                "type": "sticker",
                "data": {"format": "builtin", "id": str(index), "raw": {"text": f"[f{index}]"}},
            }
            for index in range(5)
        ]
    }
    rendered = await render_event_media(event, context=context, runtime=runtime)
    assert len(rendered) == 2

    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "old.bin").write_bytes(b"x" * 8)
    _prune_media_inbox(inbox, quota_bytes=10, ttl_seconds=3600, incoming_bytes=8)
    assert not (inbox / "old.bin").exists()


async def test_life_export_registers_global_emoji_then_revokes_its_own_image(tmp_path):
    from plugins.xiaoqing_chat.life.online import sync_life_memes
    from plugins.xiaoqing_chat.media.emoji_library import mark_emoji_used_by_hash
    from tests.helpers.http import image_bytes

    runtime                            = make_media_runtime()
    runtime.cfg.life.enable_life_memes = True
    image                              = image_bytes()
    sha                                = hashlib.sha256(image).hexdigest()
    meme                               = {
        "sha256"      : sha,
        "label"       : "好奇",
        "mime"        : "image/png",
        "data_b64"    : base64.b64encode(image).decode(),
        "emotion_tags": ["好奇"],
    }
    pages = [
        {"memes": [{**meme, "sha256": "错误摘要"}, meme, meme], "next_since": 1},
        {"revoked": [sha], "next_since": 2},
    ]

    async def export(payload):
        return pages[int(payload["since"])]

    context = SimpleNamespace(
        data_dir=tmp_path,
        capabilities=SimpleNamespace(life_context=SimpleNamespace(export_memes=export)),
    )
    assert await sync_life_memes(context, runtime) == 1
    for scope in (private_scope(10), group_scope(20)):
        (entry,) = await load_emoji_library(context, runtime, chat_id=scope)
        assert entry.media_hash == sha and entry.description == "好奇"
    mark_emoji_used_by_hash(context, sha)
    assert await sync_life_memes(context, runtime) == 1
    assert not await load_emoji_library(context, runtime, chat_id=group_scope(20))
