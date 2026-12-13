"""聊天插件使用的人设卡文件。"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from core.sdk.persona import PersonaCard
from core.shared.constants import BUNDLED_PERSONA_FILE


@lru_cache(maxsize=1)
def bundled_persona_card() -> PersonaCard:
    """插件自带的人设卡；配置没指定别的文件时用它。"""

    return PersonaCard.load(BUNDLED_PERSONA_FILE)


def persona_card_path(plugin_dir: Path, persona_file: str) -> Path:
    """配置里的人设卡路径：留空用插件自带的，相对路径从插件的 config/ 目录算起。"""

    directory = plugin_dir / "config"
    path      = directory / (persona_file.strip() or "persona.md")
    if path == directory / "persona.md" and not path.is_file():
        return BUNDLED_PERSONA_FILE
    return path
