"""跨插件测试共享的图片与消息载荷构造器。"""

from __future__ import annotations

import io


def image_bytes(
    image_format: str           = "PNG",
    color: tuple[int, int, int] = (1, 2, 3),
    *,
    size: tuple[int, int] = (2, 2),
) -> bytes:
    """生成一个最小 RGB 图片，供格式识别和下载边界测试使用。"""

    from PIL import Image

    output = io.BytesIO()
    Image.new("RGB", size, color).save(output, format=image_format)
    return output.getvalue()
