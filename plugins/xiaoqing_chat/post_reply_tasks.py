"""调度回复成功后的记忆取用与未完话头的结算和生活记录任务。

关于人和群的长期记忆由统一记忆从事件日志里每晚整理，不在这里提取。
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from .life.extract import extract_life_records
from .life.open_loops import mentions as reply_mentions_loop
from .memory import client as memory_client
from .message_parts import render_stored_message
from .store_base import session_is_current
from .task_scheduler import spawn_bg_task

if TYPE_CHECKING:
    from .reply_payload import SmalltalkTurn


def spawn_life_extraction(
    context: Any,
    runtime: Any,
    state: Any,
    *,
    chat_id: str,
    bot_name: str,
    secrets: dict[str, Any],
    history: Sequence[Any],
    source: str,
    backing: Sequence[str] = (),
) -> None:
    """角色的一条发言确认发出后，记下她说过的近况与承诺、群友提到的待办时间点。

    ``history`` 的最后一条必须是这条角色发言；``backing`` 见 ``extract_life_records``。
    """

    life = runtime.cfg.life
    if not (life.enable_self_timeline or life.enable_open_loops) or not history:
        return
    spawn_bg_task(
        context,
        extract_life_records(
            context  = context,
            state    = state,
            life_cfg = life,
            secrets  = secrets,
            llm      = runtime.cfg.llm_config("reasoning"),
            chat_id  = chat_id,
            bot_name = bot_name,
            history  = list(history),
            source   = source,
            backing  = backing,
        ),
        name=f"life_extract:{chat_id}",
    )


async def _settle_memory(turn: SmalltalkTurn, history: Sequence[Any]) -> None:
    """回复发出后结算这一轮用过的记忆：取用过的笔记记一次使用；提示过的未完话头真的问出口了就记为
    已问，对方答过的那一轮之后结束。"""

    ops: list[dict[str, Any]] = []
    if turn.recalled_notes:
        ops.append(memory_client.use_op(turn.recalled_notes))
    if turn.open_loop is not None and history:
        loop, mode = turn.open_loop
        if mode == "review":
            ops.append({"op": "close", "id": loop.loop_id, "status": "done"})
        elif reply_mentions_loop(render_stored_message(history[-1]), loop):
            asked = {"loop": "asked", "asked_at": time.time()}
            ops.append({"op": "update", "id": loop.loop_id, "data": asked})
        else:
            # 换了说法问的，由随后的生活记录抽取认出并记为已问。
            ops.append(
                {"op": "update", "id": loop.loop_id, "data": {"surfaced": loop.surfaced + 1}}
            )
    if ops:
        hctx = turn.hctx
        await memory_client.push_pending(
            hctx.context, hctx.state, hctx.chat_id, bot_name=hctx.bot_name, ops=ops
        )


async def spawn_post_reply_tasks(turn: SmalltalkTurn, history_snapshot: list[Any]) -> None:
    """回复发送后结算话头和记忆取用，启动生活记录抽取。"""
    hctx = turn.hctx
    if not session_is_current(hctx.data_dir, hctx.chat_id, turn.session_generation):
        return

    await _settle_memory(turn, history_snapshot)
    if history_snapshot and history_snapshot[-1].role == "assistant":
        spawn_life_extraction(
            hctx.context,
            hctx.runtime,
            hctx.state,
            chat_id  = hctx.chat_id,
            bot_name = hctx.bot_name,
            secrets  = hctx.secrets,
            history  = history_snapshot,
            source   = "chat",
        )
