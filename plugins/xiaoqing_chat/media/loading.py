"""媒体读取与解码：阻塞任务限流、有界读文件、来源识别、图片检测与动图拼帧。"""

from __future__ import annotations

import asyncio
import io
import mimetypes
import re
import weakref
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote, urlparse

from core.shared.image_validation import ImageValidationLimits, validate_image_bytes

from .models import ImagePayloadInfo, MediaPayloadTooLarge

if TYPE_CHECKING:
    from ..config.config import MediaConfig

_MEDIA_BLOCKING_MAX_CONCURRENCY = 2

_media_blocking_limiters: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, asyncio.Semaphore
] = weakref.WeakKeyDictionary()


async def run_media_blocking(callback: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
    """在事件循环外执行媒体磁盘或编解码工作，并施加插件级背压。"""

    loop = asyncio.get_running_loop()
    if loop not in _media_blocking_limiters:
        _media_blocking_limiters[loop] = asyncio.Semaphore(_MEDIA_BLOCKING_MAX_CONCURRENCY)
    limiter = _media_blocking_limiters[loop]
    await limiter.acquire()
    task = loop.create_task(asyncio.to_thread(callback, *args, **kwargs))

    # 额度跟随线程的真实生命周期：等待方被取消时线程仍在解码，线程结束后才归还额度。
    def finished(done: asyncio.Task[Any]) -> None:
        limiter.release()
        if not done.cancelled():
            done.exception()

    task.add_done_callback(finished)
    return await asyncio.shield(task)


def read_file_bounded(path: Path, *, max_bytes: int) -> bytes:
    """最多读到配置上限之外一个字节，超限即拒绝。"""

    with path.open("rb") as handle:
        payload = handle.read(max_bytes + 1)
    if len(payload) > max_bytes:
        raise MediaPayloadTooLarge(path.stat().st_size, max_bytes)
    return payload


_GENERIC_SOURCE_LABELS = frozenset(
    {
        "download",
        "image",
        "img",
        "photo",
        "picture",
        "file",
        "attachment",
        "sticker",
        "emoji",
        "cache",
        "blob",
        "view",
    }
)


_SOURCE_QUERY_HINTS = (
    "download?",
    "appid=",
    "fileid=",
    "file_id=",
    "authkey=",
    "rkey=",
    "spec=",
    "cache=",
    "uuid=",
)


def looks_like_url(value: str) -> bool:
    return value.startswith(("http://", "https://"))


def looks_like_base64_source(value: str) -> bool:
    return value.startswith("base64://")


def looks_like_data_url(value: str) -> bool:
    return value.startswith("data:")


def safe_source_name(value: str) -> str:
    normalized = normalize_source_label(value)
    return normalized[:40]


def looks_like_unusable_source_label(value: str) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    lowered = text.lower()
    compact = re.sub(r"[\s_\-]+", "", lowered)
    if any(token in lowered for token in _SOURCE_QUERY_HINTS):
        return True
    if compact in _GENERIC_SOURCE_LABELS:
        return True
    if re.fullmatch(
        r"(?:img|image|photo|picture|screenshot|file|attachment|download)\d{0,8}", compact
    ):
        return True
    if re.fullmatch(r"[0-9a-f]{24,64}", compact):
        return True
    return bool(
        re.fullmatch(r"[a-z0-9_-]{28,64}", lowered) and sum(ch.isdigit() for ch in compact) >= 6
    )


def normalize_source_label(value: str) -> str:
    if not value:
        return ""
    if looks_like_base64_source(value) or looks_like_data_url(value):
        return ""
    if looks_like_url(value):
        parsed = urlparse(value)
        name   = Path(unquote(parsed.path or "")).stem or ""
        if parsed.query and looks_like_unusable_source_label(f"{name}?{parsed.query}"):
            return ""
    else:
        name = Path(value).stem if any(ch in value for ch in ("/", "\\")) else value
    name = re.sub(r"[_\-]+", " ", name)
    name = re.sub(r"\s+", " ", name).strip()
    if looks_like_unusable_source_label(name):
        return ""
    return name


def image_validation_limits(media: MediaConfig) -> ImageValidationLimits:
    """插件媒体预算对应的图片校验边界。"""

    return ImageValidationLimits(
        max_bytes  = media.max_analyze_bytes,
        max_pixels = media.max_image_pixels,
        max_frames = media.max_animation_frames,
    )


def inspect_image_payload_details(payload: bytes, media: MediaConfig) -> ImagePayloadInfo:
    """完整解码并校验图片字节，返回格式、尺寸和是否动图。"""

    validated = validate_image_bytes(payload, limits=image_validation_limits(media))
    mime_type = mimetypes.guess_type(f"image{validated.extension}")[0] or "image/png"
    return ImagePayloadInfo(
        mime_type   = mime_type,
        suffix      = validated.extension,
        width       = validated.width,
        height      = validated.height,
        is_animated = validated.frames > 1,
    )


def render_animation_contact_sheet(payload: bytes) -> tuple[bytes, int]:
    """把已验证的动画字节取首、中、末三帧拼成联系表。"""

    from PIL import Image

    gap            = 8
    frame_max_side = 320
    with Image.open(io.BytesIO(payload)) as image:
        total             = int(getattr(image, "n_frames", 1) or 1)
        frames: list[Any] = []
        for idx in sorted({0, total // 2, total - 1}):
            image.seek(idx)
            frame = image.convert("RGBA")
            frame.thumbnail((frame_max_side, frame_max_side))
            frames.append(frame.copy())

    total_width  = sum(frame.width for frame in frames) + gap * (len(frames) - 1)
    total_height = max(frame.height for frame in frames)
    sheet        = Image.new("RGBA", (total_width, total_height), (255, 255, 255, 255))
    cursor_x     = 0
    for frame in frames:
        offset_y = (total_height - frame.height) // 2
        sheet.alpha_composite(frame, (cursor_x, offset_y))
        cursor_x += frame.width + gap

    buffer = io.BytesIO()
    sheet.save(buffer, format="PNG")
    return buffer.getvalue(), len(frames)
