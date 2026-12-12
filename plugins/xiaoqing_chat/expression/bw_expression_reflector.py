"""从待审表达中抽样，并向指定操作者发起反思确认。"""

from __future__ import annotations

import random
import time
from functools import partial
from pathlib import Path
from typing import Any

from core.sdk.address import channel_name, format_scope, parse_owner_id, peer_text
from core.sdk.delivery import DeliveryReceipt, send_with_receipt
from core.sdk.plugin_base import build_action, load_json, segments, write_json
from core.shared.lifecycle import to_thread_owned

from .bw_expression_store import ExpressionRecord, ExpressionStore
from .bw_reflect_tracker import ReflectTrackerStore


def _state_path(data_dir: Path) -> Path:
    return data_dir / "bw_learner" / "reflector_state.json"


def _load_state(data_dir: Path) -> dict[str, Any]:
    path = _state_path(data_dir)
    try:
        obj = load_json(path, default=None)
        return obj if isinstance(obj, dict) else {"last_sent_ts": 0.0}
    except OSError:
        return {"last_sent_ts": 0.0}


def _save_state(data_dir: Path, st: dict[str, Any]) -> None:
    path = _state_path(data_dir)
    try:
        write_json(path, st)
    except OSError:
        return


def _pick_candidates(items: list[ExpressionRecord], *, max_pick: int) -> list[ExpressionRecord]:
    cands = [x for x in items if (not x.checked) and (not x.rejected) and x.situation and x.style]
    cands.sort(key=lambda x: (-x.count, -x.last_active_time))
    top = cands[:80]
    random.shuffle(top)
    return top[: max(1, int(max_pick))]


async def maybe_ask_for_reflection(
    *,
    context,
    expr_store: ExpressionStore,
    tracker_store: ReflectTrackerStore,
    operator_user_id: int | str,
    operator_group_id: int | str,
    min_interval_seconds: float,
    ask_per_check: int,
) -> int:
    if not operator_user_id and not operator_group_id:
        return 0
    data_dir: Path = context.data_dir
    st             = await to_thread_owned(_load_state, data_dir)
    last_sent      = float(st.get("last_sent_ts", 0.0) or 0.0)
    now            = time.time()
    if min_interval_seconds > 0 and now - last_sent < float(min_interval_seconds):
        return 0

    expr_store.bind(data_dir)
    tracker_store.bind(data_dir)

    items = await to_thread_owned(expr_store.load)
    picks = _pick_candidates(items, max_pick=int(ask_per_check or 1))
    if not picks:
        return 0

    channel, target = parse_owner_id(operator_group_id or operator_user_id)
    if channel != channel_name():
        return 0
    op_chat_id = format_scope(channel, "group" if operator_group_id else "private", target)

    sent = 0
    for ex in picks:
        msg = (
            "表达反思：这条“说话方式”你觉得合适吗？\n"
            f"- 情景：{ex.situation}\n"
            f"- 风格：{ex.style}\n\n"
            "你可以直接回复：\n"
            "- 同意 / 可以\n"
            "- 不行 / 拒绝\n"
            "- 按‘情景改成… 风格改成…’给修改意见\n"
        ).strip()
        segs   = segments(msg)
        action = build_action(
            segs,
            user_id  = None if operator_group_id else peer_text(target),
            group_id = peer_text(target) if operator_group_id else None,
        )
        if action:
            confirm = partial(
                to_thread_owned, tracker_store.set_tracker, op_chat_id, ex.expression_id
            )
            receipt = DeliveryReceipt(
                expected_actions = 1,
                commit           = confirm,
                rollback         = lambda: None,
                # 审查提示若可能已经送达，就登记 tracker，避免重复追问同一条表达。
                unknown=confirm,
            )
            outcome = await send_with_receipt(context.send_action, action, receipt)
            if receipt.callback_error is not None:
                raise receipt.callback_error
            if outcome is False:
                continue
            sent += 1

    if sent:
        st["last_sent_ts"] = now
        await to_thread_owned(_save_state, data_dir, st)
    return sent
