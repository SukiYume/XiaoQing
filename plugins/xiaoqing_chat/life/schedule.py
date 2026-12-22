"""按人设卡〔作息〕推出角色此刻大概在做什么，以及这对说话节奏的影响。

作息条目的写法和解析在 ``core.sdk.persona``。没有条目命中时视为自由时间，不注入任何状态。
作息只是语气和节奏的底色：它不改变人物事实，也不能成为拒绝正常交流的理由。
"""

from __future__ import annotations

import re
import time
from collections.abc import Sequence
from datetime import datetime, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from core.sdk.persona import PersonaCard, RoutineSlot, clock_text, life_day
from core.shared.constants import DEFAULT_CONFIG_TIMEZONE, WEEKDAY_NAMES


def state_text(slot: RoutineSlot | None) -> str:
    """给回复模型的作息底色；自由时间不注入。"""

    if slot is None:
        return ""
    if slot.availability == "asleep":
        return (
            f"按作息这会儿你该在{slot.activity}。看到消息照样回，像刚被吵醒或还没睡着那样，"
            "话少一点、短一点；对方有正事时照常帮忙。"
            "困这件事这段聊天里说过一次就够了，后面不用每句都提。"
        )
    if slot.availability == "busy":
        return (
            f"按作息你现在在{slot.activity}，抽空看的手机：回得短一点。"
            "不用每句都提自己在忙，对方问你在干嘛或这事影响回复时再顺口说。"
        )
    return (
        f"按作息你现在大概在{slot.activity}。只当语气底色，不必主动提；对方问你在干嘛时照这个说。"
    )


# 问到她自己几点起、几点睡、什么时候有课或有空。
_ROUTINE_QUESTION_RE = re.compile(
    r"几点的?(?:课|起|醒|睡|上课|下课|吃饭|有空|忙完)|什么时候的?(?:课|起|醒|睡|上课|下课|有空|忙完)"
    r"|早起|起得早|起床|作息|课表|几点到几点|有课|没课|满课"
)


def asks_about_routine(text: str) -> bool:
    return _ROUTINE_QUESTION_RE.search(text) is not None


def routine_block(slots: Sequence[RoutineSlot]) -> str:
    """被问到作息时交给模型的日程：她自己当然知道几点起、几点有课；每天浮动的时段写明是前后多少分钟。"""

    if not slots:
        return ""
    return (
        "你的作息（对方问到几点起、几点睡、什么时候有课时照这个说，说个大概就行，不用背课表）：\n"
        + "\n".join(
            f"- {slot.when} {clock_text(slot.start)}-{clock_text(slot.end)}"
            + (f"（前后{slot.drift}分钟）" if slot.drift else "")
            + f" {slot.activity}"
            for slot in slots
        )
    )


def routine_factor(slot: RoutineSlot | None, *, busy: float, asleep: float) -> float:
    """这个时段对应的乘数：空闲为 1，忙或睡时取调用方给的值。

    插话概率（忙或睡时少插话，明确召唤不受影响）和打字延迟（忙或睡时回得慢）都按它取。
    """

    if slot is None or slot.availability == "free":
        return 1.0
    return asleep if slot.availability == "asleep" else busy


def routine_day_plan(card: PersonaCard, moment: datetime) -> str:
    """她今天按作息的安排（带着当天的浮动），按先后排；没写作息时为空。

    只知道“此刻在做什么”时，被问到“今天下午有课吗”“早八上完回宿舍了吗”就无从说起：
    怎么答都没有依据。今天具体发生了什么仍以生活记录为准，这里只是这一天的框架。
    """

    day              = life_day(moment)
    plan             = card.day_plan(day)
    items: list[str] = []
    for span in plan:
        if span.slot is None:
            continue
        if span.slot.availability != "asleep":
            items.append(f"{clock_text(span.start)}-{clock_text(span.end)} {span.slot.activity}")
        elif span is plan[0]:
            # 一天开头的那段觉是前一晚睡下的，只说睡到几点
            items.append(f"{span.slot.activity}到 {clock_text(span.end)}")
        else:
            items.append(f"{clock_text(span.start)} {span.slot.activity}")
    if not items:
        return ""
    return (
        f"按作息你今天（周{WEEKDAY_NAMES[day.weekday()]}）的安排：{'；'.join(items)}。"
        "没写到的时段是自己的时间。被问到今天有没有课、某个时段在哪在干嘛时可以照这个说。"
    )


_zone: tzinfo = ZoneInfo(DEFAULT_CONFIG_TIMEZONE)


def configure_wall_clock(timezone_name: object) -> None:
    """运行配置加载时更新时区；无效名称沿用 Core 默认时区。"""

    global _zone
    name = str(timezone_name or "").strip() or DEFAULT_CONFIG_TIMEZONE
    try:
        _zone = ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        _zone = ZoneInfo(DEFAULT_CONFIG_TIMEZONE)


def local_datetime(ts: float | None = None) -> datetime:
    return datetime.fromtimestamp(time.time() if ts is None else float(ts), _zone)


def format_local(fmt: str, ts: float | None = None) -> str:
    return local_datetime(ts).strftime(fmt)


def day_period(hour: int) -> str:
    if hour < 5:
        return "凌晨"
    if hour < 9:
        return "早上"
    if hour < 12:
        return "上午"
    if hour < 14:
        return "中午"
    if hour < 18:
        return "下午"
    if hour < 23:
        return "晚上"
    return "深夜"


def describe_now(ts: float | None = None) -> str:
    """给模型的当前时间：日期、星期和时段一起出现，减少对时段的误判。"""

    moment = local_datetime(ts)
    return (
        f"{moment:%Y-%m-%d %H:%M}（周{WEEKDAY_NAMES[moment.weekday()]}{day_period(moment.hour)}）"
    )
