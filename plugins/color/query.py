"""在已校验的颜色记录中执行确定性文本与近似颜色查询。"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Literal

from .data_manager import ColorRecord


def find_exact(
    colors: Sequence[ColorRecord], field: Literal["name", "RGB", "hex", "CMYK"], value: object
) -> ColorRecord | None:
    """按名称、RGB、HEX 或 CMYK 取第一条完全相同的颜色。"""

    return next((color for color in colors if color[field] == value), None)


def find_by_pinyin(colors: Sequence[ColorRecord], pinyin: str) -> list[ColorRecord]:
    normalized = pinyin.casefold()
    return [color for color in colors if color["pinyin"].casefold() == normalized]


def find_by_keyword(colors: Sequence[ColorRecord], keyword: str) -> list[ColorRecord]:
    """按名称或拼音搜索，并以精确、前缀、子串的顺序稳定排序。"""

    normalized                            = keyword.casefold()
    ranked: list[tuple[int, ColorRecord]] = []
    for color in colors:
        name          = color["name"]
        folded_name   = name.casefold()
        folded_pinyin = color["pinyin"].casefold()
        if folded_name == normalized:
            rank = 0
        elif folded_pinyin == normalized:
            rank = 1
        elif folded_name.startswith(normalized):
            rank = 2
        elif folded_pinyin.startswith(normalized):
            rank = 3
        elif normalized in folded_name:
            rank = 4
        elif normalized in folded_pinyin:
            rank = 5
        else:
            continue
        ranked.append((rank, color))
    ranked.sort(key=lambda item: item[0])
    return [color for _, color in ranked]


def _linearize(channel: int) -> float:
    """去掉 sRGB 通道值（0–255）的伽马编码，返回 0–1 的线性光强。"""

    normalized = channel / 255
    if normalized <= 0.04045:
        return normalized / 12.92
    return math.pow((normalized + 0.055) / 1.055, 2.4)


def _lab_pivot(value: float) -> float:
    """CIE L*a*b* 的 f(t)：t 是除以白点后的 X、Y 或 Z，暗部用线性段代替立方根。"""

    delta = 6 / 29
    if value > delta**3:
        return math.pow(value, 1 / 3)
    return value / (3 * delta**2) + 4 / 29


def _rgb_to_lab(rgb: Sequence[int]) -> tuple[float, float, float]:
    """把 sRGB 转换到 D65 CIE L*a*b*，用于确定性的感知近似。"""

    red, green, blue = (_linearize(channel) for channel in rgb)
    x = (0.4124564 * red + 0.3575761 * green + 0.1804375 * blue) / 0.95047
    y = 0.2126729 * red + 0.7151522 * green + 0.072175 * blue
    z = (0.0193339 * red + 0.119192 * green + 0.9503041 * blue) / 1.08883

    fx, fy, fz = _lab_pivot(x), _lab_pivot(y), _lab_pivot(z)
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def find_nearest_by_rgb(
    colors: Sequence[ColorRecord], rgb: Sequence[int]
) -> tuple[ColorRecord, float]:
    """返回 CIE76 距离最小的颜色；同距时保持词库顺序。"""

    target_lab = _rgb_to_lab(rgb)
    nearest = min(colors, key=lambda color: math.dist(target_lab, _rgb_to_lab(color["RGB"])))
    return nearest, math.dist(target_lab, _rgb_to_lab(nearest["RGB"]))
