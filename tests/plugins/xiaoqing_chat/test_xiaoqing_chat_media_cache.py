"""媒体读取、缓存和标记解析。"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import threading
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

import tests.helpers.xiaoqing_chat_media_test_support as _fixture_support
from plugins.xiaoqing_chat.llm.gateway import LLMError
from plugins.xiaoqing_chat.media.event_media import render_local_media_file
from plugins.xiaoqing_chat.media.marker_resolver import parse_marker, resolve_marker
from tests.helpers.xiaoqing_chat_media_test_support import (
    PNG_BYTES,
    VISION_GATEWAY,
    make_media_runtime,
    raw_media_response,
    write_png,
)

mock_context = _fixture_support.mock_context


def _vision_json(
    description: str,
    *,
    kind: str             = "image",
    visible_text: str     = "",
    tags: tuple[str, ...] = (),
):
    """视觉模型的一次成功回答（原始响应形状）。"""

    return raw_media_response(
        json.dumps(
            {
                "kind"                : kind,
                "detailed_description": description,
                "visible_text"        : visible_text,
                "emotion_tags"        : list(tags),
            },
            ensure_ascii=False,
        )
    )


def _scripted_vision(*answers) -> AsyncMock:
    """依次回答每次识图请求，用完重复最后一个。

    条目可以是原始响应、要抛出的异常，或返回前两者的函数 / 协程（用来在模型这条边界上
    做延迟或并发写盘）。
    """

    queue = list(answers)

    async def answer(**_kwargs):
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if callable(item):
            item = item()
            if inspect.isawaitable(item):
                item = await item
        if isinstance(item, BaseException):
            raise item
        return item

    return AsyncMock(side_effect=answer)


def _read_render_cache(context) -> dict:
    cache_path = context.data_dir / "media" / "render_cache.json"
    return json.loads(cache_path.read_text(encoding="utf-8"))["items"]


@pytest.mark.asyncio
async def test_identical_media_analysis_is_single_flight(mock_context):
    runtime    = make_media_runtime()
    image_path = write_png(mock_context.data_dir / "same-image.png")

    async def slow_answer():
        await asyncio.sleep(0.03)
        return _vision_json("白色方块")

    vision = _scripted_vision(slow_answer)

    with patch(VISION_GATEWAY, new=vision):
        first, second = await asyncio.gather(
            render_local_media_file(image_path, context=mock_context, runtime=runtime),
            render_local_media_file(image_path, context=mock_context, runtime=runtime),
        )

    assert first is not None and second is not None
    assert first.marker == second.marker == "[图片：白色方块]"
    vision.assert_awaited_once()


def test_corrupt_image_payload_is_rejected_before_inbox_write(mock_context):
    from plugins.xiaoqing_chat.media.sources import _materialize_resolved_media

    with pytest.raises(ValueError, match="image"):
        _materialize_resolved_media(
            b"not actually an image",
            segment_type      = "image",
            source_name       = "corrupt.png",
            suffix            = ".png",
            context           = mock_context,
            max_pixels        = 16_000_000,
            max_frames        = 120,
            disk_quota_bytes  = 1024 * 1024,
            cache_ttl_seconds = 3600.0,
        )

    assert list((mock_context.data_dir / "media" / "inbox").glob("*")) == []


def test_image_probe_rejects_decompression_bomb():
    from PIL import Image

    from plugins.xiaoqing_chat.media.loading import inspect_image_payload_details

    # 一千万像素宽高的全白位图：压缩后只有十几 KB，但像素数超过 Pillow 的炸弹阈值。
    # 像素预算放得很宽，拒绝只能来自炸弹防护。
    buffer = BytesIO()
    Image.new("1", (10_000, 10_000)).save(buffer, format="PNG")
    assert 10_000 * 10_000 > Image.MAX_IMAGE_PIXELS

    with pytest.raises(ValueError, match="image") as raised:
        inspect_image_payload_details(buffer.getvalue(), max_pixels=10**9, max_frames=120)

    assert getattr(raised.value.__cause__, "reason", "") == "decompression_bomb"


def test_concurrent_inbox_writes_cannot_race_past_disk_quota(mock_context):
    import time
    from concurrent.futures import ThreadPoolExecutor
    from io import BytesIO

    from PIL import Image

    from core.atomic_store import atomic_write_bytes as real_atomic_write_bytes
    from plugins.xiaoqing_chat.media.sources import _materialize_resolved_media

    def png_bytes(color: str) -> bytes:
        buffer = BytesIO()
        Image.new("RGB", (2, 2), color).save(buffer, format="PNG")
        return buffer.getvalue()

    payloads = [png_bytes("red"), png_bytes("blue")]
    quota    = max(len(payload) for payload in payloads)
    start    = threading.Barrier(len(payloads))

    def materialize(payload: bytes, index: int):
        start.wait(timeout=2)
        return _materialize_resolved_media(
            payload,
            segment_type      = "image",
            source_name       = f"concurrent-{index}.png",
            suffix            = ".png",
            context           = mock_context,
            max_pixels        = 16_000_000,
            max_frames        = 120,
            disk_quota_bytes  = quota,
            cache_ttl_seconds = 3600.0,
        )

    def slow_atomic_write(path: Path, payload: bytes) -> None:
        time.sleep(0.05)
        real_atomic_write_bytes(path, payload)

    with (
        patch(
            "plugins.xiaoqing_chat.media.sources.atomic_write_bytes",
            side_effect=slow_atomic_write,
        ),
        ThreadPoolExecutor(max_workers=2) as executor,
    ):
        futures = [
            executor.submit(materialize, payload, index) for index, payload in enumerate(payloads)
        ]
        for future in futures:
            future.result(timeout=3)

    inbox_files = list((mock_context.data_dir / "media" / "inbox").glob("*"))
    assert sum(path.stat().st_size for path in inbox_files) <= quota


@pytest.mark.asyncio
async def test_local_media_applies_pixel_budget_before_analysis(mock_context):
    from PIL import Image

    image_path = mock_context.data_dir / "too_many_pixels.png"
    Image.new("RGB", (2, 2), "white").save(image_path)
    runtime = make_media_runtime(max_image_pixels=1)

    vision = _scripted_vision(AssertionError("oversize image must not reach analysis"))

    with patch(VISION_GATEWAY, new=vision):
        rendered = await render_local_media_file(
            image_path,
            context = mock_context,
            runtime = runtime,
        )

    assert rendered is None
    vision.assert_not_awaited()


@pytest.mark.asyncio
async def test_resolve_image_marker_rejects_history_path_outside_data_root(tmp_path):
    data_root = tmp_path / "data"
    data_root.mkdir()
    outside_path = write_png(tmp_path / "outside.png")
    context = SimpleNamespace(data_dir=data_root)
    history = [
        SimpleNamespace(
            role  = "assistant",
            parts = (
                {
                    "kind"       : "image",
                    "file_path"  : str(outside_path),
                    "description": "outside",
                    "marker"     : "[图片：outside]",
                },
            ),
        )
    ]
    parsed = parse_marker("看看 [想发图片:outside]")

    resolved = await resolve_marker(
        parsed,
        context = context,
        runtime = SimpleNamespace(),
        history = history,
    )

    assert resolved is None


@pytest.mark.asyncio
async def test_render_local_media_file_retries_failed_analysis_on_next_send(mock_context):
    runtime    = make_media_runtime()
    image_path = write_png(mock_context.data_dir / "sticker_retry_probe.jpg")
    media_hash = hashlib.sha256(PNG_BYTES).hexdigest()
    service_up = False

    def answer():
        if not service_up:
            return LLMError("retryable_http_429:busy")
        return _vision_json(
            "一只猫皱着脸，配字是苦鲁西",
            kind = "emoji",
            tags = ("委屈", "难受"),
        )

    vision = _scripted_vision(answer)

    with patch(VISION_GATEWAY, new=vision):
        first = await render_local_media_file(
            image_path,
            context      = mock_context,
            runtime      = runtime,
            prefer_emoji = True,
        )
        failed_entry      = _read_render_cache(mock_context)[media_hash]
        calls_after_first = vision.await_count
        service_up        = True
        second            = await render_local_media_file(
            image_path,
            context      = mock_context,
            runtime      = runtime,
            prefer_emoji = True,
        )

    assert first is not None
    assert first.marker != "[表情包：委屈，难受]"
    assert failed_entry["analysis_source"] == "fallback"
    assert second is not None
    assert second.marker == "[表情包：委屈，难受]"
    assert vision.await_count > calls_after_first
    assert _read_render_cache(mock_context)[media_hash]["analysis_source"] == "llm"
