"""转换 RGB、CMYK 与 HEX 颜色值。"""

from __future__ import annotations

import re
from collections.abc import Sequence

RGB_MAX  = 255
CMYK_MAX = 100
# 可省略 ``#``，也可写三位简写。
HEX_INPUT_PATTERN = re.compile(r"#?(?:[0-9A-Fa-f]{3}|[0-9A-Fa-f]{6})")


def rgb_to_cmyk(rgb: Sequence[int]) -> list[int]:
    """把 RGB 转成 0-100 的整数 CMYK。"""

    red, green, blue = rgb
    if (red, green, blue) == (0, 0, 0):
        return [0, 0, 0, CMYK_MAX]

    cyan    = 1 - red / RGB_MAX
    magenta = 1 - green / RGB_MAX
    yellow  = 1 - blue / RGB_MAX
    black   = min(cyan, magenta, yellow)
    scale   = 1 - black
    return [
        round((cyan - black) / scale * CMYK_MAX),
        round((magenta - black) / scale * CMYK_MAX),
        round((yellow - black) / scale * CMYK_MAX),
        round(black * CMYK_MAX),
    ]


def cmyk_to_rgb(cmyk: Sequence[int]) -> list[int]:
    """按标准设备无关近似把 0-100 CMYK 转成整数 sRGB。"""

    cyan, magenta, yellow, black = cmyk
    return [
        round(RGB_MAX * (1 - channel / CMYK_MAX) * (1 - black / CMYK_MAX))
        for channel in (cyan, magenta, yellow)
    ]


def hex_to_rgb(hex_value: str) -> list[int]:
    """解析一个可带单个 ``#`` 的三位或六位 ASCII HEX 值。"""

    if HEX_INPUT_PATTERN.fullmatch(hex_value) is None:
        raise ValueError("HEX 颜色值必须是 #RGB、RGB、#RRGGBB 或 RRGGBB")
    value = hex_value.removeprefix("#")
    if len(value) == 3:
        value = "".join(character * 2 for character in value)
    return [int(value[index : index + 2], 16) for index in range(0, 6, 2)]


def rgb_to_hex(rgb: Sequence[int]) -> str:
    """把 RGB 规范化为小写 ``#rrggbb``。"""

    return "#{:02x}{:02x}{:02x}".format(*rgb)
