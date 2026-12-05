"""聊天媒体的图像样本、视觉网关与插件测试上下文。"""

import base64
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core.ai import AIModelInfo
from core.interfaces import PluginCapabilities
from plugins.xiaoqing_chat.config.config import XiaoQingChatConfig
from plugins.xiaoqing_chat.llm.gateway import LLMError
from plugins.xiaoqing_chat.llm.llm_config import LLMCallConfig
from plugins.xiaoqing_chat.media.event_media import (
    render_event_media,
)
from tests.helpers.xiaoqing_chat_test_support import chat_context

# 视觉模型调用的边界：识图请求都经这个网关函数发出，测试在这里替换它。
VISION_GATEWAY = (
    "plugins.xiaoqing_chat.media.event_media_analysis.chat_completions_raw_with_profile"
)

PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGP4////fwAJ+wP9KobjigAAAABJRU5ErkJggg=="
)


async def render_event_media_text(event, *, context, runtime) -> str:
    """把生产渲染结果投影成便于断言的标记文本。"""

    rendered = await render_event_media(event, context=context, runtime=runtime)
    return "\n".join(item.marker for item in rendered if item.marker.strip()).strip()


def write_png(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(PNG_BYTES)
    return path


def animated_gif_bytes() -> bytes:
    from PIL import Image

    colors = [(255, 255, 255, 0), (255, 120, 120, 255), (120, 255, 120, 255)]
    first, *others = [Image.new("RGBA", (24, 24), color) for color in colors]
    buffer = BytesIO()
    first.save(
        buffer, format="GIF", save_all=True, append_images=others, duration=80, loop=0, disposal=2
    )
    return buffer.getvalue()


def raw_media_response(
    content: str,
    *,
    used_path: str     = "/chat/completions",
    finish_reason: str = "stop",
) -> tuple[dict[str, object], str]:
    choice = {"message": {"content": content}, "finish_reason": finish_reason}
    return {"choices": [choice]}, used_path


def make_media_runtime(**media_overrides):
    cfg                                      = XiaoQingChatConfig()
    media_cfg                                = cfg.media
    media_cfg.max_media_per_message          = 3
    media_cfg.max_analyze_bytes              = 1024 * 1024
    media_cfg.enable_emoji_refine_background = False
    media_cfg.enable_meme_cultural_hint      = False
    for key, value in media_overrides.items():
        setattr(media_cfg, key, value)
    cfg._llm_configs["vision"] = LLMCallConfig(
        timeout_seconds        = 5,
        max_retry              = 0,
        retry_interval_seconds = 0.1,
        temperature            = 0.2,
        top_p                  = 0.9,
        max_tokens             = 800,
    )
    return SimpleNamespace(cfg=cfg)


def _vision_ai_service() -> SimpleNamespace:
    names  = ("glm-4.6v-flash", "glm-4.6v", "glm-4v-flash", "glm-4.1v-thinking-flash")
    models = tuple(AIModelInfo(name, "zhipu", name, ("text", "image")) for name in names)
    return SimpleNamespace(
        list_models=lambda route, **kwargs: models,
        complete=AsyncMock(side_effect=LLMError("test route call not stubbed")),
    )


@pytest.fixture
def mock_context(tmp_path: Path):
    context = chat_context(tmp_path)
    context.plugin_dir.mkdir(parents=True)
    context.data_dir.mkdir(parents=True)
    context.capabilities = PluginCapabilities(ai=_vision_ai_service())
    return context
