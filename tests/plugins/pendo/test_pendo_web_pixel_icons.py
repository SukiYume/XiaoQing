"""Pendo 位图生成器校验像素尺寸和颜色并产生 SVG 遮罩。"""

import pytest

from plugins.pendo.scripts import build_pixel_icons


def test_mask_encodes_square_bitmap_and_rejects_invalid_pixels() -> None:
    square = "\n".join(["#..........."] * 12)
    assert "M0 0h1v1h-1z" in build_pixel_icons.mask_url(square)
    for malformed in (
        "\n".join(["#..........."] * 11),
        "\n".join(["#.........."] * 12),
        square.replace("#", "x"),
    ):
        with pytest.raises(ValueError):
            build_pixel_icons.mask_url(malformed)
