"""整理各步共用的部分：模型调用的形状、事件写成行。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from core.shared.constants import WEEKDAY_NAMES

from ..model import Event
from ..text import clip

# 提示词改版时加一；页面记下写它时的版本，改版后只重写旧版本的页面。
PROMPT_VERSION = 3

Complete = Callable[[list[dict[str, str]]], Awaitable[str]]


# 写着的日子过了以后，笔记再留这么久：被问到时还记得这件事发生过，之后结束。
ENDED_KEEP_DAYS = 30

# 写笔记和写页面共用的两句要求。
KEEP_SCOPE     = "条件和范围（在群里、某段时间、对某件事）照写，别写成笼统的说法。"
SPECIFIC_DATES = "时间写成具体日期，不写“明天”“下周五”这类说法"


def local_time(ts: float, zone: ZoneInfo) -> str:
    """带星期的本地时间，模型才能把“周五”“明天”换成具体日期。"""

    moment = datetime.fromtimestamp(ts, zone)
    return f"{moment:%m-%d} 周{WEEKDAY_NAMES[moment.weekday()]} {moment:%H:%M}"


def today_line(ts: float, zone: ZoneInfo) -> str:
    moment = datetime.fromtimestamp(ts, zone)
    return f"{moment:%Y-%m-%d} 周{WEEKDAY_NAMES[moment.weekday()]}"


def day_end(day: str, zone: ZoneInfo, *, said_at: float) -> float:
    """``YYYY-MM-DD`` 那天结束的时刻；格式不对，或者早于说这话的前一天、晚于 400 天以后时返回 0。"""

    try:
        parsed = datetime.strptime(day.strip(), "%Y-%m-%d").date()
    except ValueError:
        return 0.0
    said = datetime.fromtimestamp(said_at, zone).date()
    if not -1 <= (parsed - said).days <= 400:
        return 0.0
    return datetime.combine(parsed + timedelta(days=1), datetime.min.time(), zone).timestamp()


def event_line(event: Event, zone: ZoneInfo, bot_name: str, asked: int) -> str:
    """一条记录写成给模型看的一行。办事记录写发起人的请求和办理结果；``asked`` 是这一批里已经写着
    这句请求的那条消息的编号（没有时为 0），有它时请求不再抄一遍，指回那条消息。"""

    when = local_time(event.ts, zone)
    if event.kind == "task":
        who    = f"{event.name or '有人'}<{event.user_id}>" if event.user_id else "有人"
        said   = f"原话见 e{asked}" if asked else clip(event.speaker_text, 800)
        result = clip(event.refs.get("result"), 300)
        done   = f"（办理结果，不是他说的话：{result}）" if result else ""
        return f"e{event.seq} [{when}] {who}（办事请求）：{said}{done}"
    if event.role == "assistant":
        return f"e{event.seq} [{when}] {bot_name}（你）：{clip(event.text, 400)}"
    who = f"{event.name or '有人'}<{event.user_id}>" if event.user_id else (event.name or "有人")
    return f"e{event.seq} [{when}] {who}：{clip(event.text, 400)}"


def seq_of(value: Any) -> int:
    text = str(value or "").strip().lstrip("eE")
    try:
        return int(text)
    except ValueError:
        return 0
