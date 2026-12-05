"""定义小聊准备、生成和投递阶段共享的数据结构。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .reply_payload import ReplyPayload


@dataclass(frozen=True)
class PreparedSmalltalkTurn:
    text             : str
    mentioned        : bool
    is_private       : bool
    forced           : bool
    force_reason     : str
    brain_chat_active: bool
    mood_text        : str


@dataclass
class GeneratedSmalltalkTurn:
    local_id          : str                        = ""
    session_generation: str | None                 = None
    reply             : str                        = ""
    reply_parts       : tuple[dict[str, Any], ...] = ()
    reply_payload     : ReplyPayload | None        = None
    media_marker      : Any                        = None
    # 本轮生成、修正与发送前等待的耗时，随 smalltalk.done 记录。
    timings: dict[str, Any] = field(default_factory=dict)
