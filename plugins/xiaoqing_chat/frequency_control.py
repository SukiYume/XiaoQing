"""依据上下文、频率和活跃度控制群聊中的主动回复概率。"""

from __future__ import annotations

import dataclasses
import random
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .constants import GENERIC_MEDIA_LABELS, REPLY_RATE_WINDOW_SECONDS
from .llm.media_evidence import media_summary_label

if TYPE_CHECKING:
    from .runtime_state import ChatRuntime


@dataclass(frozen=True)
class ReplyGateDecision:
    should_reply            : bool
    reason                  : str
    probability             : float | None = None
    roll                    : float | None = None
    seconds_since_last_reply: float        = 0.0
    min_interval_seconds    : float        = 0.0
    replies_last_minute     : int          = 0
    max_replies_per_minute  : int          = 0
    cooldown_left_seconds   : float        = 0.0
    active_topic            : bool         = False
    # 作息对插话概率的乘数：忙或睡时小于 1。
    routine_factor: float = 1.0

    def as_log_fields(self) -> dict[str, object]:
        fields: dict[str, object] = {
            "reason_code"             : self.reason,
            "seconds_since_last_reply": round(self.seconds_since_last_reply, 3),
            "min_interval_seconds"    : round(self.min_interval_seconds, 3),
            "replies_last_minute"     : self.replies_last_minute,
            "max_replies_per_minute"  : self.max_replies_per_minute,
            "cooldown_left_seconds"   : round(self.cooldown_left_seconds, 3),
            "active_topic"            : self.active_topic,
        }
        if self.probability is not None:
            fields["probability"] = round(self.probability, 4)
        if self.roll is not None:
            fields["roll"] = round(self.roll, 4)
        if self.routine_factor != 1.0:
            fields["routine_factor"] = round(self.routine_factor, 4)
        return fields


def record_reply_frequency(chat_id: str, runtime: ChatRuntime, state, *, forced: bool) -> None:
    now = time.time()
    state.set_last_reply_ts(chat_id, now)
    timestamps = state.get_reply_timestamps(chat_id)
    timestamps.append(now)
    state.set_reply_timestamps(chat_id, timestamps)

    if forced:
        state.set_continuous_reply_count(chat_id, 0)
        return

    c = state.get_continuous_reply_count(chat_id) + 1
    state.set_continuous_reply_count(chat_id, c)
    if runtime.cfg.continuous_reply_limit > 0 and c >= runtime.cfg.continuous_reply_limit:
        state.set_continuous_cooldown_until(
            chat_id, now + max(0.0, runtime.cfg.continuous_cooldown_seconds)
        )
        state.set_continuous_reply_count(chat_id, 0)


def _min_reply_interval(cfg, *, active_topic: bool) -> float:
    interval = float(cfg.min_reply_interval_seconds)
    if active_topic:
        # 群聊中连续话题允许更快回复；别人紧接着追问时不再套用普通群聊的长间隔。
        interval = min(interval, max(0.0, cfg.active_topic_min_reply_interval))
    return interval


def _hard_limit_reason(
    cfg, decision: ReplyGateDecision, text: str, *, is_private: bool, follow_up: bool = False
) -> str:
    """限流、冷却和明显不该接的消息无论其他信号如何都拦下。

    ``follow_up``：这句紧跟着她的发言、多半在接她的话时不算每分钟上限。她刚问了“推番还是推游戏”，
    对方答“番”，不能因为这一分钟说得多就不理；最小间隔和连续冷却照旧。
    """

    if decision.min_interval_seconds > 0 and (
        decision.seconds_since_last_reply < decision.min_interval_seconds
    ):
        return "min_interval"
    if (
        not follow_up
        and cfg.max_replies_per_minute > 0
        and decision.replies_last_minute >= cfg.max_replies_per_minute
    ):
        return "max_replies_per_minute"
    if decision.cooldown_left_seconds > 0:
        return "continuous_cooldown"
    if not is_private and is_low_information_group_turn(text):
        return "low_information"
    return ""


async def decide_reply(
    runtime: ChatRuntime,
    state,
    chat_id: str,
    text: str,
    is_private: bool,
    enable_private_brain_chat: bool,
    *,
    routine_factor: float     = 1.0,
    follows_own_reply: bool   = False,
    addressed_elsewhere: bool = False,
) -> bool:
    """群聊按频率、作息及最近一次接话判定。明确呼叫通过入站召唤判断直接响应。"""
    cfg    = runtime.cfg
    now    = time.time()
    last   = state.get_last_reply_ts(chat_id)
    since  = max(0.0, now - last) if last else 9999.0
    window = [t for t in state.get_reply_timestamps(chat_id) if now - t < REPLY_RATE_WINDOW_SECONDS]
    state.set_reply_timestamps(chat_id, window)
    decision = ReplyGateDecision(
        should_reply             = False,
        reason                   = "",
        seconds_since_last_reply = since,
        min_interval_seconds=_min_reply_interval(cfg, active_topic=follows_own_reply),
        replies_last_minute    = len(window),
        max_replies_per_minute = cfg.max_replies_per_minute,
        cooldown_left_seconds  = max(0.0, state.get_continuous_cooldown_until(chat_id) - now),
        active_topic           = follows_own_reply,
    )
    if addressed_elsewhere:
        decision = dataclasses.replace(decision, reason="addressed_elsewhere")
    elif reason := _hard_limit_reason(
        cfg, decision, text, is_private=is_private, follow_up=follows_own_reply
    ):
        decision = dataclasses.replace(decision, reason=reason)
    elif enable_private_brain_chat and is_private:
        # 深度对话模式下跳过概率控制。
        decision = dataclasses.replace(decision, should_reply=True, reason="private_brain_chat")
    elif follows_own_reply and not is_private:
        decision = dataclasses.replace(decision, should_reply=True, reason="follows_own_reply")
    else:
        factor      = 1.0 if is_private else max(0.0, min(1.0, routine_factor))
        probability = max(0.0, min(1.0, float(cfg.reply_probability_base))) * factor
        roll        = random.random()
        decision    = dataclasses.replace(
            decision,
            should_reply   = roll < probability,
            reason         = "allowed" if roll < probability else "probability",
            probability    = probability,
            roll           = roll,
            routine_factor = factor,
        )
    state.set_reply_gate_decision(chat_id, decision)
    return decision.should_reply


_BUILTIN_TOKEN = re.compile(r"\[内置表情：[^\]\r\n]+\]")


_MEDIA_MARKER_RE = re.compile(r"\[(图片|表情包)：([^\]\n]{1,400})\]")


def _content_free_media(match: re.Match[str]) -> str:
    return "" if media_summary_label(match.group(2)) in GENERIC_MEDIA_LABELS else match.group(0)


def is_low_information_group_turn(text: str) -> bool:
    """识别只有协议表情码、无内容媒体和标点的群消息，让群里的纯占位消息跳过回复生成。"""

    value = str(text or "").strip()
    if not value:
        return False
    stripped = _MEDIA_MARKER_RE.sub(_content_free_media, value)
    if stripped == value and _BUILTIN_TOKEN.search(value) is None:
        return False
    residue = _BUILTIN_TOKEN.sub("", stripped)
    residue = re.sub(r"[\s，,。.!！?？~～…、:：;；]+", "", residue)
    return not residue
