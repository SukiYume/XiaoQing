"""读取小型恒星色表并提供光谱型查询，无需 DataFrame 依赖。"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from core.sdk.args import quote_token
from core.sdk.interfaces import PluginContextProtocol
from core.sdk.plugin_base import Segments, image, segments, text
from core.shared.log import LogEvent
from core.shared.text import has_control_characters

from .convert import hex_to_rgb
from .image_gen import generate_color_image

log = logging.getLogger(__name__)

MAX_SPECTRAL_TYPES     = 30
_SPECTRAL_TYPE_PATTERN = re.compile(r"[OBAFGKM][0-9](?:\.5)?V", re.IGNORECASE)


@dataclass(frozen=True)
class StellarColor:
    spectral_type: str
    temperature_k: int
    hex_value    : str


@lru_cache(maxsize=4)
def _load_stellar_rows(path: Path) -> tuple[StellarColor, ...]:
    """随插件发布的表，每行依次是光谱型、有效温度、log(g)、线性 RGB 和 HEX。

    表里的线性 RGB 只保留三位小数，HEX 来自更高精度原值，颜色只认 HEX。
    """

    rows = (line.split() for line in path.read_text(encoding="utf-8").splitlines()[1:])
    return tuple(StellarColor(row[0], int(row[1]), row[4]) for row in rows)


def load_stellar_colors(context: PluginContextProtocol) -> tuple[StellarColor, ...]:
    return _load_stellar_rows(context.plugin_dir / "stellar_colors.txt")


def _clean_spectral_term(value: str, *, allow_empty: bool) -> str:
    cleaned = value.strip().upper()
    if (not cleaned and not allow_empty) or len(cleaned) > 16:
        raise ValueError("光谱型为空或超过长度上限")
    if has_control_characters(cleaned):
        raise ValueError("光谱型包含控制字符")
    return cleaned


def is_spectral_type(value: str) -> bool:
    """判断直接查询是否是一个完整、受支持形态的主序星光谱型。"""

    return _SPECTRAL_TYPE_PATTERN.fullmatch(value.strip()) is not None


async def query_stellar_color(
    spec_type: str, context: PluginContextProtocol, image_dir: Path
) -> Segments:
    """查询光谱型；重复类型保持论文表顺序并采用第一条温度采样。"""

    try:
        normalized = _clean_spectral_term(spec_type, allow_empty=False)
        matches = [row for row in load_stellar_colors(context) if row.spectral_type == normalized]
        if not matches:
            return segments(
                f"❌ 没有找到光谱型「{normalized}」的恒星颜色\n\n"
                "提示：使用 /color stars 查看可用的光谱型"
            )

        selected    = matches[0]
        rgb         = hex_to_rgb(selected.hex_value)
        sample_note = ""
        if len(matches) > 1:
            sample_note = (
                f"\n温度采样：{matches[0].temperature_k:,}-"
                f"{matches[-1].temperature_k:,} K（展示第一条）"
            )
        info = (
            "🌟 恒星光谱颜色\n\n"
            f"光谱型：{selected.spectral_type}\n"
            f"有效温度：{selected.temperature_k:,} K\n"
            f"HEX：{selected.hex_value}\n"
            f"RGB：{', '.join(str(channel) for channel in rgb)}{sample_note}"
        )
        image_path = await generate_color_image(selected.spectral_type, rgb, image_dir, context)
        log.info(LogEvent("stellar.query", matches=len(matches)))
        result = [text(info)]
        if image_path:
            result.append(image(image_path))
        return result
    except ValueError as exc:
        return segments(f"❌ {exc}")


def list_spectral_types(keyword: str, context: PluginContextProtocol, *, page: int = 1) -> Segments:
    """按字面子串筛选并列出不重复的光谱型。"""

    try:
        normalized = _clean_spectral_term(keyword, allow_empty=True)
        unique_types = list(
            dict.fromkeys(row.spectral_type for row in load_stellar_colors(context))
        )
        matches = [spectral_type for spectral_type in unique_types if normalized in spectral_type]
        if not matches:
            return segments(f"❌ 没有找到包含「{normalized}」的光谱型")

        title = (
            f"包含「{normalized}」的光谱型（共 {len(matches)} 个）："
            if normalized
            else f"所有光谱型（共 {len(matches)} 个）："
        )
        total_pages = (len(matches) + MAX_SPECTRAL_TYPES - 1) // MAX_SPECTRAL_TYPES
        if page > total_pages:
            return segments(f"❌ 第 {page} 页超出范围（共 {total_pages} 页）")
        start                 = (page - 1) * MAX_SPECTRAL_TYPES
        displayed             = matches[start : start + MAX_SPECTRAL_TYPES]
        query_part            = f" {quote_token(normalized)}" if normalized else ""
        navigation: list[str] = []
        if page > 1:
            navigation.append(f"上一页：/color stars{query_part} --page {page - 1}")
        if page < total_pages:
            navigation.append(f"下一页：/color stars{query_part} --page {page + 1}")
        suffix = f"\n\n第 {page}/{total_pages} 页"
        if navigation:
            suffix += "\n" + "\n".join(navigation)
        log.info(
            LogEvent("stellar.list", keyword_chars=len(normalized), page=page, count=len(matches))
        )
        return segments(f"{title}\n{', '.join(displayed)}{suffix}")
    except ValueError as exc:
        return segments(f"❌ {exc}")
