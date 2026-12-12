"""异步生成并有界缓存颜色预览 PNG。"""

from __future__ import annotations

import hashlib
import importlib
import io
import logging
from functools import lru_cache
from importlib.util import find_spec
from pathlib import Path
from typing import Any

from core.sdk.interfaces import PluginContextProtocol
from core.sdk.plugin_base import run_sync
from core.sdk.public_errors import log_public_error
from core.shared.atomic_store import BoundedFileCache, FileCacheLimits
from core.shared.log import LogEvent

IMAGE_CACHE_LIMITS = FileCacheLimits(
    max_entries=256, max_bytes=32 * 1024 * 1024, ttl_seconds=30 * 24 * 60 * 60
)

MATPLOTLIB_AVAILABLE = find_spec("numpy") is not None and find_spec("matplotlib") is not None
_CJK_FONT_FAMILIES   = (
    "Noto Sans CJK SC",
    "Noto Sans CJK",
    "WenQuanYi Zen Hei",
    "Microsoft YaHei",
    "SimHei",
)
log = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _renderer_modules() -> tuple[Any, Any, Any]:
    """首次真正生成色卡时才加载两个体积较大的绘图库。"""

    numpy      = importlib.import_module("numpy")
    matplotlib = importlib.import_module("matplotlib")
    matplotlib.use("Agg")
    pyplot       = importlib.import_module("matplotlib.pyplot")
    font_manager = importlib.import_module("matplotlib.font_manager")
    return numpy, pyplot, font_manager


def _find_cjk_font(font_manager: Any) -> Any | None:
    for family in _CJK_FONT_FAMILIES:
        try:
            path = font_manager.findfont(family, fallback_to_default=False)
        except (OSError, ValueError):
            continue
        return font_manager.FontProperties(fname=path)
    log.debug(LogEvent("font.cjk_missing", fallback="matplotlib-default"))
    return None


def _cache_filename(name: str, rgb: list[int]) -> str:
    identity = f"{name}\0{','.join(str(value) for value in rgb)}"
    return f"{hashlib.sha256(identity.encode('utf-8')).hexdigest()}.png"


def _render_color_image(name: str, rgb: list[int]) -> bytes:
    numpy, pyplot, font_manager = _renderer_modules()
    image_array: Any = numpy.zeros([100, 200, 3], numpy.uint8)
    image_array[:]   = rgb
    figure, axes = pyplot.subplots(figsize=(2, 1))
    try:
        axes.imshow(image_array)
        axes.axis("off")
        font_properties = _find_cjk_font(font_manager)
        if font_properties is None:
            axes.set_title(name, fontsize=10)
        else:
            axes.set_title(name, fontsize=10, fontproperties=font_properties)
        output = io.BytesIO()
        figure.savefig(output, format="png", dpi=72, bbox_inches="tight", pad_inches=0.1)
        return output.getvalue()
    finally:
        pyplot.close(figure)


async def generate_color_image(
    name: str, rgb: list[int], output_dir: Path, context: PluginContextProtocol
) -> str | None:
    """生成内容寻址色卡；依赖缺失或生成失败时返回 ``None``。"""

    if not MATPLOTLIB_AVAILABLE:
        log.warning(LogEvent("image.dependency_missing", packages="matplotlib+numpy"))
        return None

    try:
        cache    = BoundedFileCache(output_dir, IMAGE_CACHE_LIMITS)
        filename = _cache_filename(name, rgb)
        cached   = await run_sync(cache.get_any, (filename,))
        if cached is not None:
            return str(cached)

        payload    = await run_sync(_render_color_image, name, rgb)
        image_path = await run_sync(cache.put, filename, payload)
        if image_path is None:
            log.warning(LogEvent("image.cache_budget_exceeded"))
            return None
        log.debug(LogEvent("image.generated", bytes=len(payload)))
        return str(image_path)
    except Exception as exc:
        log_public_error(context, exc, component="color.generate_image")
        return None
