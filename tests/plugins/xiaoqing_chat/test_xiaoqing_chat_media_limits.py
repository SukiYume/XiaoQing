"""表情作用域、生成限流和媒体资源硬边界。"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from plugins.xiaoqing_chat.generation_limiter import (
    GenerationLimiter,
    GenerationLimitExceeded,
)
from plugins.xiaoqing_chat.media.emoji_library import (
    collect_emoji_candidate,
    load_emoji_library,
)
from plugins.xiaoqing_chat.media.event_media import RenderedMedia, render_event_media
from plugins.xiaoqing_chat.media.sources import _prune_media_inbox
from tests.helpers.xiaoqing_chat_media_test_support import make_media_runtime

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


@pytest.mark.asyncio
async def test_auto_emoji_remains_chat_scoped(tmp_path: Path):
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
        source_chat_id = "g100",
        source_user_id = "u1",
    )
    assert result is not None
    assert len(await load_emoji_library(context, runtime, chat_id="g100")) == 1
    assert await load_emoji_library(context, runtime, chat_id="g200") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", ["deleted", "truncated", "tampered"])
async def test_pending_emoji_index_damage_never_promotes_to_global(tmp_path: Path, damage: str):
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
        context,
        runtime,
        rendered,
        source_path    = source,
        source_chat_id = "g100",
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
        await load_emoji_library(
            context,
            runtime,
            repair_invalid = False,
            chat_id        = "g200",
        )
        == []
    )
    repaired = json.loads(index_path.read_text(encoding="utf-8"))
    record = repaired["entries"][rendered.media_hash]
    assert record["status"] == "pending"
    assert record["visibility"] == "chat"
    assert record["global_approved"] is False


@pytest.mark.asyncio
async def test_generation_limiter_applies_to_every_admitted_request():
    limiter = GenerationLimiter()
    entered = asyncio.Event()
    release = asyncio.Event()

    async def first():
        async with limiter.admit(
            chat_id                    = "g1",
            user_id                    = "u1",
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
            chat_id                    = "g2",
            user_id                    = "u2",
            max_global                 = 1,
            max_per_chat               = 1,
            max_per_user               = 1,
            max_calls_per_user_per_day = 2,
        ):
            pass
    release.set()
    await task


@pytest.mark.asyncio
async def test_media_count_and_resource_limits_are_hard(tmp_path: Path):
    runtime = make_media_runtime(max_media_per_message=2)
    context = SimpleNamespace(data_dir=tmp_path)
    event = {
        "message": [
            {"type": "face", "data": {"id": str(index), "raw": {"text": f"[f{index}]"}}}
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


@pytest.mark.asyncio
async def test_life_export_registers_global_emoji_then_revokes_its_own_image(tmp_path):
    from plugins.xiaoqing_chat.life.online import sync_life_memes
    from plugins.xiaoqing_chat.media.emoji_library import mark_emoji_used_by_hash
    from tests.helpers.payloads import image_bytes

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
    for scope in ("u10", "g20"):
        (entry,) = await load_emoji_library(context, runtime, chat_id=scope)
        assert entry.media_hash == sha and entry.description == "好奇"
    mark_emoji_used_by_hash(context, sha)
    assert await sync_life_memes(context, runtime) == 1
    assert not await load_emoji_library(context, runtime, chat_id="g20")
