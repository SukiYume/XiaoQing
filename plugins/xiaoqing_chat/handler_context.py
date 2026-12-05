"""集中保存一次请求中重复使用的处理器上下文。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .chat_event import event_chat_id
from .chat_runtime import ai_route_context, configured_bot_name, load_runtime
from .runtime_state import bound_state

if TYPE_CHECKING:
    from .runtime_state import ChatRuntime, ChatRuntimeState


@dataclass(frozen=True)
class HandlerContext:
    """入口处一次性解析出的不可变请求上下文。"""

    chat_id : str
    runtime : ChatRuntime
    state   : ChatRuntimeState
    secrets : dict[str, Any]
    data_dir: Path
    bot_name: str
    context : Any

    @classmethod
    def from_event(
        cls,
        event: dict[str, Any],
        context: Any,
        *,
        runtime: ChatRuntime | None = None,
    ) -> HandlerContext:
        runtime = runtime or load_runtime(context)
        state   = bound_state(context)
        chat_id = event_chat_id(event)
        return cls(
            chat_id = chat_id,
            runtime = runtime,
            state   = state,
            secrets=ai_route_context(context, chat_id=chat_id),
            data_dir = context.data_dir,
            bot_name = configured_bot_name(context),
            context  = context,
        )
