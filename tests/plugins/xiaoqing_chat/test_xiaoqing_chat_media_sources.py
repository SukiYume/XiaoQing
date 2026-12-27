"""媒体来源、消息段和有效文本。"""

from __future__ import annotations

import base64
import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from core.sdk.ai import AIModelInfo
from core.sdk.interfaces import PluginCapabilities
from plugins.xiaoqing_chat.life.online import sync_life_memes
from plugins.xiaoqing_chat.media.emoji_library import (
    collect_emoji_candidate,
    load_emoji_library,
    mark_emoji_used_by_hash,
)
from plugins.xiaoqing_chat.media.event_media import render_event_media
from plugins.xiaoqing_chat.media.models import RenderedMedia
from plugins.xiaoqing_chat.media.sources import resolve_segment_media
from tests.helpers import group_scope, private_scope
from tests.helpers.http import PNG_BYTES, image_bytes
from tests.helpers.xiaoqing_chat_test_support import (
    VISION_GATEWAY,
    ScriptedChatModel,
    animated_gif_bytes,
    make_media_runtime,
    raw_media_response,
    render_event_media_text,
    seed_stickers,
    serve_media,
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
async def test_qq_media_fake_dns_is_scoped_to_https_host(media_context, url, enabled):
    hosts                      = frozenset({"multimedia.nt.qq.com.cn"})
    media_context.capabilities = PluginCapabilities(
        channel_media=SimpleNamespace(proxy_media_hosts=hosts)
    )
    segment = {"type": "image", "data": {"url": url}}

    with serve_media(PNG_BYTES) as fetch:
        await resolve_segment_media(
            segment, context=media_context, media=make_media_runtime().cfg.media, event={}
        )

    kwargs = fetch.await_args.kwargs
    assert kwargs["allow_transparent_proxy_fake_dns"] is enabled
    assert kwargs["allowed_hosts"] == (hosts if enabled else None)
    assert kwargs["allowed_schemes"] == ({"https"} if enabled else None)


async def test_adapter_recovery_retains_size_and_local_path_limits(media_context):
    segment = {"type": "image", "data": {"file": "image-42.image"}}
    media   = SimpleNamespace(
        get_message=AsyncMock(return_value={}),
        get_image=AsyncMock(return_value={"base64": base64.b64encode(PNG_BYTES).decode("ascii")}),
    )
    media_context.capabilities = PluginCapabilities(channel_media=media)
    with pytest.raises(FileNotFoundError):
        await resolve_segment_media(
            segment,
            context=media_context,
            media=make_media_runtime(max_analyze_bytes=8).cfg.media,
            event={"message_id": 42},
        )
    assert media.get_image.await_count == 1
    media.get_image.reset_mock()
    segment["data"]["file"] = "C:/outside/adapter-cache.png"
    with pytest.raises(FileNotFoundError):
        await resolve_segment_media(
            segment,
            context = media_context,
            media   = make_media_runtime().cfg.media,
            event   = {"message_id": 42},
        )
    media.get_image.assert_not_awaited()


async def test_ordinary_image_recovery_keeps_multiple_attachments_distinct(media_context):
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
        await resolve_segment_media(
            {"type": "image", "data": {"file": "wanted.image"}},
            context = media_context,
            media   = make_media_runtime().cfg.media,
            event   = {"message_id": 42},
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

    with patch("aiohttp.ClientSession") as network:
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

    async def _fake_chat_raw(*, messages, **kwargs):
        captured_urls.append(messages[1]["content"][1]["image_url"]["url"])
        return raw_media_response(
            '{"kind":"emoji","description":"一只猫皱着脸，配字是苦鲁西","emotion_tags":["委屈","难受"]}'
        )

    with (
        serve_media(animated_gif_bytes(), "application/octet-stream"),
        patch(VISION_GATEWAY, new=AsyncMock(side_effect=_fake_chat_raw)),
    ):
        text = await render_event_media_text(event, context=media_context, runtime=runtime)

    assert text == "[表情包：委屈，难受]"
    assert captured_urls and captured_urls[0].startswith("data:image/png;base64,")
    assert event["_xc_new_emoji_count"] == 1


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
        "plugins.xiaoqing_chat.media.sources.fetch_public_bytes", new=AsyncMock(return_value=None)
    ):
        text = await render_event_media_text(event, context=media_context, runtime=runtime)

    assert text.startswith("[表情包：")


async def test_auto_emoji_remains_chat_scoped(tmp_path):
    context = SimpleNamespace(data_dir=tmp_path)
    runtime = make_media_runtime()
    source  = tmp_path / "source.png"
    source.write_bytes(PNG_BYTES)
    rendered = RenderedMedia(
        media_hash   = hashlib.sha256(PNG_BYTES).hexdigest(),
        kind         = "emoji",
        description  = "猫猫疑惑",
        emotion_tags = ("疑惑",),
        marker       = "[表情包：猫猫疑惑]",
        cached_path  = source,
    )

    assert collect_emoji_candidate(
        context,
        runtime,
        rendered,
        source_path    = source,
        source_chat_id = group_scope(100),
    )
    assert len(await load_emoji_library(context, runtime, chat_id=group_scope(100))) == 1
    assert await load_emoji_library(context, runtime, chat_id=group_scope(200)) == []


async def test_only_emotion_words_count_as_sticker_tags(media_context):
    """写成画面描述的标签不算情绪：收图时去掉，一个情绪词都没有就不收；库里带着这种标签的重新分析，分析不出来就去掉。"""

    runtime = make_media_runtime()
    chat_id = group_scope(100)
    answers = iter(
        [
            '{"kind":"emoji","description":"一只黑鸟","emotion_tags":["图片上方有文字","呆"]}',
            '{"kind":"emoji","description":"一只黑鸟，画面写着字","emotion_tags":["图片上方有文字"]}',
            '{"kind":"emoji","description":"一只胖黑鸟","emotion_tags":["无辜"]}',
            '{"kind":"emoji","description":"一团灰影","emotion_tags":[]}',
        ]
    )

    async def receive(color: tuple[int, int, int]) -> str:
        data  = "base64://" + base64.b64encode(image_bytes("PNG", color)).decode()
        event = {
            "message" : [{"type": "sticker", "data": {"format": "animated", "file": data}}],
            "group_id": 100,
        }
        return await render_event_media_text(event, context=media_context, runtime=runtime)

    async def library() -> list[tuple[str, tuple[str, ...]]]:
        entries = await load_emoji_library(media_context, runtime, chat_id=chat_id)
        return [(entry.description, entry.emotion_tags) for entry in entries]

    async def answer(**_kwargs):
        return raw_media_response(next(answers))

    with patch(VISION_GATEWAY, new=answer):
        assert await receive((1, 2, 3)) == "[表情包：呆]"
        assert await receive((200, 2, 3)) == "[表情包：一只黑鸟，画面写着字]"
        assert await library() == [("一只黑鸟", ("呆",))]

        dirty = {"tags": ["一张加字的鸟类照片表情包"]}
        seed_stickers(media_context, chat_id, {"name": "黑鸟", **dirty}, {"name": "灰影", **dirty})
        assert ("一只胖黑鸟", ("无辜",)) in await library()
        assert not any(tags == () or "照片" in tags[0] for _, tags in await library())


async def test_media_count_and_inbox_quota_are_hard(media_context):
    runtime = make_media_runtime(max_media_per_message=2)
    event = {
        "message": [
            {
                "type": "sticker",
                "data": {"format": "builtin", "id": str(index), "raw": {"text": f"[f{index}]"}},
            }
            for index in range(5)
        ]
    }
    assert len(await render_event_media(event, context=media_context, runtime=runtime)) == 2

    inbox = media_context.data_dir / "media" / "inbox"
    inbox.mkdir(parents=True)
    (inbox / "old.bin").write_bytes(b"x" * 8)
    media = make_media_runtime(inbox_disk_quota_bytes=len(PNG_BYTES) + 4).cfg.media
    segment = {
        "type": "image",
        "data": {"file": "base64://" + base64.b64encode(PNG_BYTES).decode()},
    }
    await resolve_segment_media(segment, context=media_context, media=media, event={})
    assert not (inbox / "old.bin").exists()


async def test_life_export_registers_global_emoji_then_revokes_its_own_image(tmp_path):
    runtime                            = make_media_runtime()
    runtime.cfg.life.enable_life_memes = True
    image                              = image_bytes()
    sha                                = hashlib.sha256(image).hexdigest()
    meme                               = {
        "sha256"      : sha,
        "label"       : "好奇猫",
        "description" : "一只猫歪着头",
        "visible_text": "啥情况",
        "mime"        : "image/png",
        "data_b64"    : base64.b64encode(image).decode(),
        "emotion_tags": ["好奇"],
        "usage"       : "没看懂的时候发",
    }
    pages = [
        {"memes": [meme, meme], "revoked": [], "next_since": 1, "has_more": False},
        {"memes": [], "revoked": [sha], "next_since": 2, "has_more": False},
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
        assert entry.media_hash == sha
        assert (entry.label, entry.usage) == ("好奇猫", "没看懂的时候发")
        assert entry.description == "一只猫歪着头，文字内容是“啥情况”"
    mark_emoji_used_by_hash(context, sha)
    # 群友也发来同一张图：说明仍是导入时的，撤销照样删得掉。
    source = tmp_path / "same.png"
    source.write_bytes(image)
    rendered = RenderedMedia(sha, "emoji", "一只猫", ("疑惑",), "[表情包：疑惑]", source)
    collect_emoji_candidate(
        context, runtime, rendered, source_path=source, source_chat_id=group_scope(20)
    )
    (entry,) = await load_emoji_library(context, runtime, chat_id=group_scope(20))
    assert (entry.label, entry.emotion_tags) == ("好奇猫", ("好奇",))
    assert await sync_life_memes(context, runtime) == 1
    assert not await load_emoji_library(context, runtime, chat_id=group_scope(20))
