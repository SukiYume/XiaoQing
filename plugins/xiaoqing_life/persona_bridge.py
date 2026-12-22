"""读取人设卡的人物资料和作息，供生活调度与独立观测站使用。"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from core.sdk.persona import (
    DAY_MINUTES,
    Availability,
    PersonaCard,
    clock_text,
    day_minute,
    life_day,
)
from core.sdk.plugin_base import resolve_bot_name
from core.shared.log import LogEvent

from .config import LifeConfig

log = logging.getLogger(__name__)

_LOOKAHEAD_MIN   = 24 * 60
_SCAN_STEP_MIN   = 5
PLAN_HORIZON_MIN = 12 * 60
_PURSUITS_HEADER = "你手头挂着的事（断断续续在做、在拖的，各自现在的进展）："


@dataclass(frozen=True, slots=True)
class Presence:
    availability: Availability
    activity    : str
    # 距离下一次睡觉还有多少分钟；当前已在睡觉时为 0，24 小时内没有睡眠时段为 None。
    minutes_until_sleep: int | None


def persona_card(context: Any) -> PersonaCard | None:
    try:
        return PersonaCard.configured(context.get_settings_snapshot().config)
    except (AttributeError, KeyError, OSError, TypeError, ValueError) as exc:
        log.debug(LogEvent("persona.unavailable", error=exc))
        return None


def persona_facts(context: Any, pursuits: Sequence[Mapping[str, str]]) -> str:
    """交给各处提示词的人设：人物事实，后面接上她手头的事此刻的进展（聊天插件 ``chat.day`` 给的
    ``pursuits``，没有就不接）。"""

    card     = persona_card(context)
    bot_name = context.get_settings_snapshot().config.get("bot_name")
    facts    = f"你是{resolve_bot_name(bot_name)}。" if card is None else card.facts(bot_name)
    lines    = "".join(f"\n- {item['name']}：{item['progress']}" for item in pursuits)
    return f"{facts}\n\n{_PURSUITS_HEADER}{lines}" if lines else facts


def _quiet_presence(cfg: LifeConfig, moment: datetime) -> Presence:
    """没有〔作息〕时只按 ``quiet_hours`` 区分睡眠与空闲。"""

    start, end = cfg.quiet_window()

    def asleep_at(point: datetime) -> bool:
        minute = point.hour * 60 + point.minute
        if start <= end:
            return start <= minute < end
        return minute >= start or minute < end

    if asleep_at(moment):
        return Presence("asleep", "睡觉", 0)
    return Presence("free", "", _until_sleep(asleep_at, moment))


def _until_sleep(asleep_at: Callable[[datetime], bool], moment: datetime) -> int | None:
    """往后扫 24 小时，找到下一次睡觉还有多少分钟；没有睡眠时段返回 None。"""

    for offset in range(_SCAN_STEP_MIN, _LOOKAHEAD_MIN + 1, _SCAN_STEP_MIN):
        if asleep_at(moment + timedelta(minutes=offset)):
            return offset
    return None


def _routine_presence(card: PersonaCard, moment: datetime) -> Presence | None:
    """按当天带浮动的作息：此刻在做什么，离下一次睡下还有几分钟（今天和明天的安排里都没有睡觉时为 None）。"""

    if not card.slots:
        return None
    slot = card.slot_at(moment)
    if slot is not None and slot.availability == "asleep":
        return Presence("asleep", slot.activity, 0)
    day   = life_day(moment)
    now   = day_minute(day, moment)
    until = next(
        (
            span.start + ahead * DAY_MINUTES - now
            for ahead in (0, 1)
            for span in card.day_plan(day + timedelta(days=ahead))
            if span.slot is not None
            and span.slot.availability == "asleep"
            and span.start + ahead * DAY_MINUTES > now
        ),
        None,
    )
    if slot is None:
        return Presence("free", "", until)
    return Presence(slot.availability, slot.activity, until)


def upcoming_plans(context: Any, moment: datetime) -> list[str]:
    """她这一天接下来的至多三个作息时段（不含睡觉），形如 ``20:00 社团活动``；读不到作息就是空。"""

    card = persona_card(context)
    if card is None:
        return []
    day   = life_day(moment)
    now   = day_minute(day, moment)
    ahead = [
        f"{clock_text(span.start)} {span.slot.activity}"
        for span in card.day_plan(day)
        if span.slot is not None
        and span.slot.availability != "asleep"
        and 0 < span.start - now <= PLAN_HORIZON_MIN
    ]
    return ahead[:3]


def presence(card: PersonaCard | None, cfg: LifeConfig, moment: datetime) -> Presence:
    """此刻是空闲、在忙还是睡着，以及离睡觉还有多久；没有人设卡或卡里没写〔作息〕时只看 ``quiet_hours``。"""

    routine = _routine_presence(card, moment) if card is not None else None
    return routine or _quiet_presence(cfg, moment)


def availability(context: Any, cfg: LifeConfig, moment: datetime) -> Presence:
    """按部署配置的人设卡判断此刻的 ``presence``；人设卡读不到时只看 ``quiet_hours``。"""

    return presence(persona_card(context), cfg, moment)
