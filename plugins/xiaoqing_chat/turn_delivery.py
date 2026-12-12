"""单轮投递：拟人化延迟、分批外发，并只在投递确认后提交记忆、规划与行动状态。"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from core.sdk.delivery import DeliveryReceipt, DeliverySegments, send_with_receipt
from core.sdk.plugin_base import build_action, segments
from core.sdk.public_errors import log_public_error
from core.shared.log import LogEvent

from .chat_event import COMMAND_FORCED_EVENT_KEY
from .chat_runtime import chat_lock, configured_bot_name
from .follow_ups import carry_attention, carry_text, sender_has_follow_up
from .frequency_control import record_reply_frequency
from .media.stickers import supports_builtin
from .message_parts import build_text_message_parts, is_media_part, normalize_message_parts
from .persona import maybe_add_mode_indicator
from .post_reply_tasks import spawn_post_reply_tasks
from .reply_media import (
    display_reply_text,
    mark_reply_media_used,
    prefix_reply_parts,
    reply_send_prefix,
    sync_message_parts_to_registry,
)
from .reply_payload import GeneratedSmalltalkTurn, ReplyPayload, build_reply_payload_from_parts
from .runtime_state import (
    DIRECT_REPLY_RECENT_MESSAGES,
    allocate_local_id,
    bound_state,
    split_history_at,
    stale_reason,
)
from .store_base import get_profile_generation, session_is_current
from .task_scheduler import schedule_memory_persist, spawn_bg_task
from .turn_generation import accumulate_timing

if TYPE_CHECKING:
    from .chat_runtime import HandlerContext
    from .reply_payload import PreparedSmalltalkTurn
    from .runtime_state import ChatRuntime

log = logging.getLogger(__name__)


def _jittered(value: float, ratio: float) -> float:
    if ratio <= 0:
        return value
    factor = 1.0 + random.uniform(-ratio, ratio)
    return max(0.0, value * factor)


def _compute_typing_delay(
    runtime: ChatRuntime, *, input_text: str, output_text: str, factor: float = 1.0
) -> float:
    """读消息 + 打字的总延迟，单位秒。返回 0 表示禁用。

    ``factor`` 来自作息：上课或睡觉时整体放慢，封顶也随之放宽。
    """
    cfg = runtime.cfg.humanize
    if not bool(cfg.enable_typing_delay):
        return 0.0
    read_base = float(cfg.read_base_seconds)
    read_per  = float(cfg.read_per_char_seconds)
    type_per  = float(cfg.type_per_char_seconds)
    jitter    = float(cfg.jitter_ratio)
    cap       = float(cfg.max_total_delay_seconds)
    in_len    = len(str(input_text or ""))
    out_len   = len(str(output_text or ""))
    scale     = max(1.0, float(factor))
    raw       = ((read_base + read_per * in_len) + (type_per * out_len)) * scale
    raw       = _jittered(raw, jitter)
    if cap > 0:
        raw = min(raw, cap * scale)
    return max(0.0, raw)


def _compute_interbubble_delay(runtime: ChatRuntime) -> float:
    cfg = runtime.cfg.humanize
    if not bool(cfg.enable_typing_delay):
        return 0.0
    lo = max(0.0, float(cfg.interbubble_min_seconds))
    hi = max(lo, float(cfg.interbubble_max_seconds))
    if hi <= 0:
        return 0.0
    return random.uniform(lo, hi)


def _batch_text_length(batch: Any) -> int:
    """估算一批 segment 的文本字符数，用于 inter-bubble 节奏。"""
    if isinstance(batch, dict):
        batch = [batch]
    total = 0
    if not isinstance(batch, (list, tuple)):
        return 0
    for seg in batch:
        if not isinstance(seg, dict):
            continue
        data = seg.get("data") or {}
        text = data.get("text")
        if isinstance(text, str):
            total += len(text)
    return total


@dataclass
class _SmalltalkFinalization:
    """单次收尾生命周期使用的输入。"""

    prepared  : PreparedSmalltalkTurn
    generated : GeneratedSmalltalkTurn
    event     : dict[str, Any]
    context   : Any
    hctx      : HandlerContext
    started_at: float


async def record_bot_reply(
    context,
    runtime,
    state,
    chat_id: str,
    bot_name: str,
    *,
    forced: bool,
    route: str                                                      = "",
    parts: tuple[dict[str, Any], ...] | list[dict[str, Any]] | None = None,
    message_ids: tuple[Any, ...]                                    = (),
) -> list[Any]:
    """将助手回复写入聊天记录，并返回最新历史快照。

    ``message_ids`` 是这条回复发出后的全部消息 ID（来自发送回执），和记录一起写入。
    调用方必须已经持有 ``chat_id`` 对应的异步锁。
    """
    assistant_local_id = allocate_local_id(chat_id)
    state.memory_store.append(
        chat_id,
        route       = route or context.principal.conversation_scope,
        role        = "assistant",
        name        = bot_name,
        local_id    = assistant_local_id,
        parts       = parts,
        message_ids = message_ids,
    )
    schedule_memory_persist(context, runtime, chat_id=chat_id)
    log.info(LogEvent("smalltalk.memory.append_bot", chat_id=chat_id, local_id=assistant_local_id))
    history_snapshot: list[Any] = await state.memory_store.get_async(chat_id)
    record_reply_frequency(chat_id, runtime, state, forced=forced)
    state.inc_stats(chat_id, "replies")
    return history_snapshot


def spoken_line_receipt(
    context, runtime, chat_id: str, text: str, *, route: str = ""
) -> DeliveryReceipt:
    """她不经聊天生成说出的一句话（预设短应答、管理员让她去说的话）：发出后记进这个会话的聊天记录。

    结果未知时也按已发出记下：对方可能已经看到了这句话。
    """

    generation = get_profile_generation(context.data_dir, chat_id)

    async def commit() -> None:
        state = bound_state(context)
        async with chat_lock(chat_id):
            if not session_is_current(context.data_dir, chat_id, generation):
                return
            await record_bot_reply(
                context,
                runtime,
                state,
                chat_id,
                configured_bot_name(context),
                forced      = True,
                route       = route,
                parts       = build_text_message_parts(text),
                message_ids = tuple(receipt.message_ids),
            )

    async def rollback() -> None:
        return None

    receipt = DeliveryReceipt(expected_actions=1, commit=commit, rollback=rollback, unknown=commit)
    return receipt


def _build_reply_payload(
    runtime,
    generated: GeneratedSmalltalkTurn,
    *,
    brain_chat_active: bool,
    context: Any,
    display_parts: tuple[dict[str, Any], ...] | list[dict[str, Any]] | None,
) -> ReplyPayload | None:
    normalized_display_parts = normalize_message_parts(display_parts)
    if not supports_builtin(context):
        normalized_display_parts = tuple(
            part for part in normalized_display_parts if part.get("kind") != "builtin_sticker"
        )
    if not generated.reply and not normalized_display_parts:
        return None

    reply_for_send = (
        maybe_add_mode_indicator(generated.reply, runtime) if brain_chat_active else generated.reply
    )
    send_parts = prefix_reply_parts(
        normalized_display_parts, reply_send_prefix(generated.reply, reply_for_send)
    )
    return build_reply_payload_from_parts(send_parts, display_parts=normalized_display_parts)


def _drop_stale_generated_turn(finalization: _SmalltalkFinalization, *, phase: str) -> bool:
    """检查会话重置、目标消息丢失和距离上限。"""

    generated = finalization.generated
    split     = split_history_at(finalization.hctx.chat_id, generated.local_id)
    if not session_is_current(
        finalization.context.data_dir, finalization.hctx.chat_id, generated.session_generation
    ):
        reason = "session_reset"
    elif split is None:
        reason = "missing"
    else:
        reason = stale_reason(split[1])
    if not reason:
        return False
    log.info(
        LogEvent(
            "smalltalk.stale.drop",
            chat_id        = finalization.hctx.chat_id,
            phase          = phase,
            reason_code    = reason,
            local_id       = generated.local_id,
            newer_messages = None if split is None else len(split[1]),
        )
    )
    return True


def _yield_to_follow_up(finalization: _SmalltalkFinalization, *, phase: str) -> bool:
    """生成期间对方又发来了消息：这条回复不发，让排在后面的那一轮看着完整的几条一起回。"""

    event = finalization.event
    if event.get(COMMAND_FORCED_EVENT_KEY) or not sender_has_follow_up(event, finalization.context):
        return False
    if finalization.prepared.forced:
        carry_attention(event)
    carry_text(event, finalization.prepared.text)
    log.info(
        LogEvent(
            "smalltalk.stale.drop",
            chat_id     = finalization.hctx.chat_id,
            phase       = phase,
            reason_code = "sender_continued",
            local_id    = finalization.generated.local_id,
        )
    )
    return True


async def _confirm_delivery_context(finalization: _SmalltalkFinalization, *, phase: str) -> bool:
    """在会话锁内核对连续来信、重置代际和目标消息窗口。"""
    async with chat_lock(finalization.hctx.chat_id):
        return not (
            _yield_to_follow_up(finalization, phase=phase)
            or _drop_stale_generated_turn(finalization, phase=phase)
        )


def _quote_far_target(finalization: _SmalltalkFinalization, batches: list[Any]) -> None:
    """要接的那句已经不在最近 5 条里时，第一条气泡引用它，大家知道小青在接哪句。"""

    event      = finalization.event
    message_id = event.get("message_id")
    if event.get("group_id") is None or message_id in (None, "") or not batches:
        return
    split = split_history_at(finalization.hctx.chat_id, finalization.generated.local_id)
    if split is None or len(split[1]) < DIRECT_REPLY_RECENT_MESSAGES:
        return
    batches[0] = [{"type": "reply", "data": {"id": str(message_id)}}, *batches[0]]


def _prepare_smalltalk_reply_output(finalization: _SmalltalkFinalization):
    """提交前构造展示输出并同步媒体引用。"""

    generated   = finalization.generated
    reply_parts = sync_message_parts_to_registry(
        finalization.hctx.state,
        generated.reply_parts if generated.reply else (),
        context = finalization.context,
        runtime = finalization.hctx.runtime,
    )
    generated.reply_parts   = reply_parts
    generated.reply_payload = (
        _build_reply_payload(
            finalization.hctx.runtime,
            generated,
            context           = finalization.context,
            brain_chat_active = finalization.prepared.brain_chat_active,
            display_parts     = reply_parts,
        )
        if generated.reply
        else None
    )
    return reply_parts


def _smalltalk_outbound_batches(finalization: _SmalltalkFinalization) -> list[Any]:
    generated        = finalization.generated
    outbound_batches = (
        generated.reply_payload.outbound_batches
        if generated.reply_payload is not None
        else segments(generated.reply)
    )
    if outbound_batches and isinstance(outbound_batches[0], dict):
        outbound_batches = [outbound_batches]
    return list(outbound_batches or [])


async def _commit_smalltalk_delivery(
    finalization: _SmalltalkFinalization,
    reply_parts,
    message_ids: tuple[Any, ...] = (),
    *,
    complete: bool = True,
) -> None:
    """按已送达或结果未知的范围提交内部状态与消息 ID。"""

    hctx = finalization.hctx
    async with chat_lock(hctx.chat_id):
        if not session_is_current(
            finalization.context.data_dir, hctx.chat_id, finalization.generated.session_generation
        ):
            return
        history_snapshot = await record_bot_reply(
            finalization.context,
            hctx.runtime,
            hctx.state,
            hctx.chat_id,
            hctx.bot_name,
            forced      = finalization.prepared.forced,
            parts       = reply_parts,
            message_ids = message_ids,
        )
        if complete and (ids := finalization.event.get("_xc_watch_told")):
            from .life.watch_requests import report_watched

            for request_id in ids:
                await report_watched(finalization.context, hctx.runtime, request_id, hctx.chat_id)

    spawn_bg_task(
        finalization.context,
        spawn_post_reply_tasks(finalization.hctx, history_snapshot, finalization.event),
        name=f"post_reply:{finalization.hctx.chat_id}",
    )
    spawn_bg_task(
        finalization.context,
        asyncio.to_thread(mark_reply_media_used, finalization.context, reply_parts),
        name=f"reply_media_used:{finalization.hctx.chat_id}",
    )
    log.info(
        LogEvent(
            "smalltalk.done",
            chat_id     = finalization.hctx.chat_id,
            elapsed_s   = round(time.monotonic() - finalization.started_at, 3),
            reply_chars = len(display_reply_text(finalization.generated)),
            reply       = display_reply_text(finalization.generated),
            timings     = finalization.generated.timings,
        )
    )


class _ReplyBubbles:
    """一条回复的各个气泡分别结算，都有了结果再按真实发出的气泡结算整条回复。

    Core 在 ``send_action()`` 返回之前就按传输结果结算动作上的回执。整条回复共用一张
    回执时，第二个气泡明确失败会当场回滚整条回复，结果未知会当场按整条回复提交，插件
    事后再补记已发出的气泡都来不及。所以每个气泡单独领一张回执，结果先记在这里；不再
    发新气泡、并且发出去的都有了结果之后，才结算整条回复，且只结算一次：

    - 每个气泡都确认发出：提交整条回复；
    - 每个气泡都发了，只是有的结果未知：可能已被看到，仍按整条回复记；
    - 只发出了一部分：只记确认发出或结果未知的气泡，没发出去的不算她说过；
    - 一个都没发出去：回滚。

    结算在最后一个有结果的气泡回执的回调里进行，提交失败会记在那张回执上。
    """

    def __init__(self, finalization: _SmalltalkFinalization, reply_parts, batches: list[Any]):
        self._finalization                            = finalization
        self._reply_parts                             = reply_parts
        self._batches                                 = list(batches)
        self._outcomes: dict[int, bool | None]        = {}
        self._message_ids: dict[int, tuple[Any, ...]] = {}
        self._dispatched                              = 0
        self._closed                                  = False
        self._settled                                 = False
        self._release_hold: Callable[[], None] | None = None

    def receipt(self, index: int) -> DeliveryReceipt:
        """第 ``index`` 个气泡交给发送层之前领取它自己的回执。"""

        if self._release_hold is None:
            # 第一个气泡发出前登记：结算之前，同会话后面的轮次不开始规划。
            finalization       = self._finalization
            self._release_hold = finalization.hctx.state.generation_limiter.hold_for_delivery(
                finalization.hctx.chat_id
            )
        self._dispatched = max(self._dispatched, index + 1)

        def settle(outcome: bool | None):
            async def callback() -> None:
                self._outcomes[index]    = outcome
                self._message_ids[index] = receipt.message_ids
                await self._maybe_settle()

            return callback

        receipt = DeliveryReceipt(
            expected_actions=1, commit=settle(True), rollback=settle(False), unknown=settle(None)
        )
        return receipt

    async def close(self) -> None:
        """不再发新气泡；已经发出的都有了结果就立即结算整条回复。"""

        self._closed = True
        try:
            await self._maybe_settle()
        except Exception as exc:
            # 这里没有回执兜底：和回执回调失败一样只记日志，不打断本轮处理。
            log_public_error(
                self._finalization.context, exc, component="xiaoqing_chat.reply_settlement"
            )

    def _seen(self) -> list[int]:
        """确认发出或结果未知（可能已被看到）的气泡，按发送顺序。"""

        return [
            index for index in range(self._dispatched) if self._outcomes.get(index) is not False
        ]

    async def _maybe_settle(self) -> None:
        if self._settled or not self._closed or len(self._outcomes) < self._dispatched:
            return
        # 先占住结算权再 await，之后到达的回调不会重复提交或回滚。
        self._settled = True
        try:
            await self._settle()
        finally:
            if self._release_hold is not None:
                self._release_hold()

    async def _settle(self) -> None:
        seen = self._seen()
        if not seen:
            log.info(
                LogEvent(
                    "smalltalk.delivery.rollback",
                    chat_id  = self._finalization.hctx.chat_id,
                    local_id = self._finalization.generated.local_id,
                    batches  = len(self._batches),
                )
            )
            return
        message_ids = tuple(item for index in seen for item in self._message_ids.get(index, ()))
        payload     = self._finalization.generated.reply_payload
        assert payload is not None
        if len(seen) == len(self._batches):
            emitted_media = [
                part for batch in payload.batch_parts for part in batch if is_media_part(part)
            ]
            parts = tuple(
                part
                for part in self._reply_parts
                if not is_media_part(part) or part in emitted_media
            )
        else:
            parts = _sent_bubble_parts([payload.batch_parts[index] for index in seen])
            log.info(
                LogEvent(
                    "smalltalk.delivery.partial",
                    chat_id  = self._finalization.hctx.chat_id,
                    local_id = self._finalization.generated.local_id,
                    sent     = len(seen),
                    batches  = len(self._batches),
                )
            )
        await _commit_smalltalk_delivery(
            self._finalization, parts, message_ids, complete=len(seen) == len(self._batches)
        )


async def _apply_smalltalk_presend_delay(
    finalization: _SmalltalkFinalization, *, has_outbound_batches: bool
) -> bool:
    prepared = finalization.prepared
    factor   = float(finalization.event.get("_xc_delay_factor") or 1.0)
    # 上课或睡觉时被叫到也回，只是回得慢一点；显式命令照旧立刻回。
    routine_slowdown = factor > 1.0 and prepared.force_reason != "command"
    apply_humanize   = (
        not prepared.forced
        or finalization.hctx.runtime.cfg.humanize.apply_to_forced
        or routine_slowdown
    )
    if not apply_humanize or not has_outbound_batches:
        return apply_humanize
    target = _compute_typing_delay(
        finalization.hctx.runtime,
        input_text  = prepared.text,
        output_text = display_reply_text(finalization.generated),
        factor      = factor,
    )
    # 读消息和打字的时间从收到消息算起；理解、规划和生成已经花掉的时间不再重复等待。
    elapsed = max(0.0, time.monotonic() - finalization.started_at)
    delay   = max(0.0, target - elapsed)
    if delay > 0:
        log.info(
            LogEvent(
                "smalltalk.humanize.delay",
                chat_id   = finalization.hctx.chat_id,
                phase     = "pre_send",
                delay_s   = round(delay, 3),
                target_s  = round(target, 3),
                elapsed_s = round(elapsed, 3),
            )
        )
        await asyncio.sleep(delay)
        accumulate_timing(finalization.generated.timings, "send_wait_s", delay)
    return apply_humanize


def _smalltalk_interbubble_delay(runtime: ChatRuntime, batch: Any) -> float:
    gap         = _compute_interbubble_delay(runtime)
    batch_chars = _batch_text_length(batch)
    if not batch_chars:
        return gap
    type_per = float(runtime.cfg.humanize.type_per_char_seconds)
    return gap + min(1.2, type_per * batch_chars * 0.6)


def _sent_bubble_parts(batches: list[list[dict[str, object]]]) -> tuple[dict[str, object], ...]:
    """合并已投递批次的结构化内容，保留媒体身份和顺序。"""

    parts: list[dict[str, object]] = []
    for batch in batches:
        if parts:
            if parts[-1]["kind"] == "text":
                parts[-1]["text"] = str(parts[-1]["text"]) + "\n\n"
            else:
                parts.append({"kind": "text", "text": "\n\n"})
        for part in batch:
            if parts and part["kind"] == "text" and parts[-1]["kind"] == "text":
                parts[-1]["text"] = str(parts[-1]["text"]) + str(part["text"])
            else:
                parts.append(dict(part))
    normalized: list[dict[str, object]] = []
    for part in parts:
        if part["kind"] == "text":
            normalized.extend(
                {"kind": "text", "text": line}
                for line in str(part["text"]).splitlines(keepends=True)
            )
        else:
            normalized.append(part)
    return tuple(normalized)


async def _send_smalltalk_intermediate_batches(
    finalization: _SmalltalkFinalization,
    outbound_batches: list[Any],
    bubbles: _ReplyBubbles,
    *,
    apply_humanize: bool,
) -> bool:
    """发送末批之前的所有批次；最后一批由调用方返回给核心层。

    通道支持即时回复时，中间气泡独立投递，气泡之间按配置停顿。

    每个气泡用自己的回执发出；中途停发时整条回复按 :class:`_ReplyBubbles` 的规则结算。
    """

    user_id  = finalization.event.get("user_id")
    group_id = finalization.event.get("group_id")
    direct   = finalization.event.get("direct_replies") is True
    for index, batch in enumerate(outbound_batches[:-1]):
        if not await _confirm_delivery_context(finalization, phase="between_batches"):
            await bubbles.close()
            return False
        action = build_action(batch, user_id, group_id, finalization.event.get("channel_id"))
        if not action:
            await bubbles.close()
            return False
        if direct:
            action.bypass_sink = True
        receipt = bubbles.receipt(index)
        try:
            delivered = await send_with_receipt(finalization.context.send_action, action, receipt)
        except BaseException:
            # Core 已结算时这里不会改写结果；没走到 Core 的按没发出处理。
            await asyncio.shield(receipt.record(False))
            raise
        if delivered is not True:
            await bubbles.close()
            return False
        if apply_humanize or finalization.hctx.runtime.cfg.humanize.interbubble_applies_to_forced:
            gap = _smalltalk_interbubble_delay(finalization.hctx.runtime, batch)
            if gap > 0:
                await asyncio.sleep(gap)
                accumulate_timing(finalization.generated.timings, "send_wait_s", gap)
    return True


async def finalize_smalltalk_turn(
    prepared: PreparedSmalltalkTurn,
    generated: GeneratedSmalltalkTurn,
    event: dict[str, Any],
    context: Any,
    hctx: HandlerContext,
    *,
    started_at: float,
) -> list[dict[str, Any]]:
    """完成生成轮次，并把状态提交绑定到投递确认。"""

    finalization = _SmalltalkFinalization(
        prepared   = prepared,
        generated  = generated,
        event      = event,
        context    = context,
        hctx       = hctx,
        started_at = started_at,
    )

    async with chat_lock(finalization.hctx.chat_id):
        if _drop_stale_generated_turn(finalization, phase="before_commit"):
            return []

    reply_parts = _prepare_smalltalk_reply_output(finalization)
    if not generated.reply:
        return []

    outbound_batches = _smalltalk_outbound_batches(finalization)
    if not outbound_batches:
        return []

    bubbles        = _ReplyBubbles(finalization, reply_parts, outbound_batches)
    apply_humanize = await _apply_smalltalk_presend_delay(
        finalization, has_outbound_batches=bool(outbound_batches)
    )
    if not await _confirm_delivery_context(finalization, phase="after_presend_delay"):
        return []
    _quote_far_target(finalization, outbound_batches)
    last = len(outbound_batches) - 1
    try:
        if last > 0:
            sent = await _send_smalltalk_intermediate_batches(
                finalization, outbound_batches, bubbles, apply_humanize=apply_humanize
            )
            if not sent:
                return []
            if not await _confirm_delivery_context(finalization, phase="before_last_batch"):
                # 前面的气泡已经发出，最后一个不再发。
                await bubbles.close()
                return []
        receipt = bubbles.receipt(last)
        await bubbles.close()
    except BaseException:
        # 中途被取消时不再发后面的气泡，已经发出的照常结算。
        await asyncio.shield(bubbles.close())
        raise
    return DeliverySegments(outbound_batches[last], receipt)
