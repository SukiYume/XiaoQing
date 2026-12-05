"""读取人设卡的人物资料和作息，供生活调度与独立观测站使用。"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from core.config import BUNDLED_PERSONA_FILE
from core.constants import now_in_configured_timezone
from core.log import LogEvent
from core.plugin_base import resolve_bot_name

from .config import LifeConfig

log = logging.getLogger(__name__)

Availability = Literal["free", "busy", "asleep"]

_LOOKAHEAD_MIN   = 24 * 60
_SCAN_STEP_MIN   = 5
_WAKE_WINDOW_MIN = 120
PLAN_HORIZON_MIN = 12 * 60


@dataclass(frozen=True, slots=True)
class Presence:
    availability: Availability
    activity    : str
    # 距离下一次睡觉还有多少分钟；当前已在睡觉时为 0，24 小时内没有睡眠时段为 None。
    minutes_until_sleep: int | None
    # 睡眠时段结束后过了多少分钟（只看最近 2 小时）；没有或仍在睡为 None。
    minutes_since_wake: int | None = None


def now(context: Any) -> datetime:
    """一律配置时区；宿主机时区与用户不同，不用 ``time.localtime``。"""

    return now_in_configured_timezone(context)


def bot_name(context: Any) -> str:
    try:
        name = context.get_settings_snapshot().config.get("bot_name")
    except Exception:
        name = None
    return resolve_bot_name(name)


@dataclass(frozen=True, slots=True)
class RoutineSlot:
    days        : frozenset[int]
    start       : int
    end         : int
    activity    : str
    availability: Availability


@dataclass(frozen=True, slots=True)
class LifePersona:
    facts  : str
    routine: tuple[str, ...]
    slots  : tuple[RoutineSlot, ...]

    def current_slot(self, moment: datetime) -> RoutineSlot | None:
        minute = moment.hour * 60 + moment.minute
        today  = moment.weekday()
        for slot in self.slots:
            if slot.end > slot.start:
                if today in slot.days and slot.start <= minute < slot.end:
                    return slot
            elif (today in slot.days and minute >= slot.start) or (
                (today - 1) % 7 in slot.days and minute < slot.end
            ):
                return slot
        return None


_WEEKDAYS      = {day: i for i, day in enumerate("一二三四五六日")}
_WEEKDAYS["天"] = 6
_DAY_GROUPS    = {"每天": range(7), "天天": range(7), "工作日": range(5), "周末": range(5, 7)}
_CLOCK_RANGE   = re.compile(
    r"(\S+)\s+(\d{1,2}):(\d{2})\s*[-~～–—至到]\s*(\d{1,2}):(\d{2})\s+(.+?)(?:\s*[（(]([忙睡闲])[)）])?$"
)


def _slot(line: str) -> RoutineSlot:
    matched = _CLOCK_RANGE.fullmatch(line.strip())
    if matched is None:
        raise ValueError(f"作息条目格式错误：{line}")
    days, h1, m1, h2, m2, text, tag = matched.groups()
    start, end = int(h1) * 60 + int(m1), int(h2) * 60 + int(m2)
    if max(start, end) > 1440 or max(int(m1), int(m2)) > 59 or start == end:
        raise ValueError(f"作息条目时间错误：{line}")
    if days in _DAY_GROUPS:
        active = frozenset(_DAY_GROUPS[days])
    elif bounds := re.fullmatch(
        r"(?:周|星期)?([一二三四五六日天])(?:至|到|-|~|～)(?:周|星期)?([一二三四五六日天])", days
    ):
        a, b = (_WEEKDAYS[d] for d in bounds.groups())
        active = frozenset((a + i) % 7 for i in range((b - a) % 7 + 1))
    elif re.fullmatch(
        r"(?:周|星期)?[一二三四五六日天](?:[、,，/](?:周|星期)?[一二三四五六日天])*", days
    ):
        active = frozenset(_WEEKDAYS[d] for d in days if d in _WEEKDAYS)
    else:
        raise ValueError(f"作息条目的日期格式错误：{days}")
    availability: Availability = "busy" if tag == "忙" else "asleep" if tag == "睡" else "free"
    return RoutineSlot(active, start, end % 1440, text.strip(), availability)


def read_persona(config: Mapping[str, Any]) -> LifePersona:
    path = Path(str(config.get("persona_file") or "").strip() or BUNDLED_PERSONA_FILE)
    document = re.sub(r"<!--.*?-->", "", path.read_text(encoding="utf-8"), flags=re.DOTALL)
    parts = re.split(r"^##[ \t]+([^\n]+?)[ \t]*$", document, flags=re.MULTILINE)
    name               = resolve_bot_name(config.get("bot_name"))
    facts              = [f"你的名字是{name}。"]
    routine: list[str] = []
    if not any(part.strip() for part in parts[::2]):
        raise ValueError("人设卡是空的")
    for title, body in zip(["", *parts[1::2]], parts[::2], strict=True):
        tags = {tag.strip() for tag in re.findall(r"〔([^〕]*)〕", title)}
        if tags - {"聊天", "办事", "深度对话", "心境", "作息"}:
            raise ValueError(f"人设卡「{title}」含未知标记")
        title = re.sub(r"〔[^〕]*〕", "", title).strip()
        body  = body.strip()
        if not body:
            continue
        label   = title if ":" in title or "：" in title else f"{title}："
        section = f"{label}\n{body}" if title else body
        if not tags:
            facts.append(section)
        if "作息" in tags:
            routine.extend(re.findall(r"^[ \t]*[-*][ \t]+(.+?)[ \t]*$", body, re.MULTILINE))
    return LifePersona(
        "\n\n".join(facts).replace("{{name}}", name), tuple(routine), tuple(map(_slot, routine))
    )


def persona_card(context: Any) -> LifePersona | None:
    try:
        return read_persona(context.get_settings_snapshot().config)
    except (AttributeError, KeyError, OSError, TypeError, ValueError) as exc:
        log.debug(LogEvent("persona.unavailable", error=exc))
        return None


def persona_facts(context: Any) -> str:
    card = persona_card(context)
    return card.facts if card is not None else f"你是{bot_name(context)}。"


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
    return Presence("free", "", _until_sleep(asleep_at, moment), _since_wake(asleep_at, moment))


def _until_sleep(asleep_at: Callable[[datetime], bool], moment: datetime) -> int | None:
    """往后扫 24 小时，找到下一次睡觉还有多少分钟；没有睡眠时段返回 None。"""

    for offset in range(_SCAN_STEP_MIN, _LOOKAHEAD_MIN + 1, _SCAN_STEP_MIN):
        if asleep_at(moment + timedelta(minutes=offset)):
            return offset
    return None


def _since_wake(asleep_at: Callable[[datetime], bool], moment: datetime) -> int | None:
    """往回扫 2 小时，找到仍在睡觉的最近时刻，当前已醒时返回醒来后的分钟数。"""

    if asleep_at(moment):
        return None
    for offset in range(_SCAN_STEP_MIN, _WAKE_WINDOW_MIN + 1, _SCAN_STEP_MIN):
        if asleep_at(moment - timedelta(minutes=offset)):
            return offset
    return None


def _routine_presence(card: LifePersona, moment: datetime) -> Presence | None:
    if not card.slots:
        return None
    slot = card.current_slot(moment)
    if slot is not None and slot.availability == "asleep":
        return Presence("asleep", slot.activity, 0)

    def asleep_at(point: datetime) -> bool:
        found = card.current_slot(point)
        return found is not None and found.availability == "asleep"

    until = _until_sleep(asleep_at, moment)
    since = _since_wake(asleep_at, moment)
    if slot is None:
        return Presence("free", "", until, since)
    return Presence(slot.availability, slot.activity, until, since)


def upcoming_plans(context: Any, moment: datetime, limit: int = 3) -> list[str]:
    """今天剩下的作息时段（不含睡觉），形如 ``20:00 社团活动``；读不到作息就是空。"""

    card = persona_card(context)
    if card is None:
        return []
    now_minute = moment.hour * 60 + moment.minute
    ahead      = sorted(
        (
            s
            for s in card.slots
            if moment.weekday() in s.days
            and s.availability != "asleep"
            and 0 < s.start - now_minute <= PLAN_HORIZON_MIN
        ),
        key=lambda s: s.start,
    )
    return [f"{s.start // 60:02d}:{s.start % 60:02d} {s.activity}" for s in ahead[:limit]]


def availability(context: Any, cfg: LifeConfig, moment: datetime) -> Presence:
    """此刻是空闲、在忙还是睡着，以及离睡觉还有多久。任何异常都按读不到作息处理。"""

    card = persona_card(context)
    if card is not None:
        try:
            presence = _routine_presence(card, moment)
            if presence is not None:
                return presence
        except Exception as exc:
            log.debug(LogEvent("routine.unreadable", error=exc))
    return _quiet_presence(cfg, moment)
