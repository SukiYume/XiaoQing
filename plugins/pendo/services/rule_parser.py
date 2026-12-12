"""基于关键词和正则的本地自然语言解析器，作为 AI 解析的降级路径。"""

import re
from datetime import datetime, timedelta
from typing import Any, Final

from ..models.item import ItemType
from ..utils.time_utils import CN_WEEKDAYS

TIME_KEYWORDS: Final[tuple[tuple[str, int], ...]] = (
    # 长词必须在短词前，避免“下下周”先命中“下周”。
    ("下下周", 14),
    ("今天", 0),
    ("明天", 1),
    ("后天", 2),
    ("今晚", 0),
    ("明晚", 1),
    ("这周", 0),
    ("下周", 7),
)
REPEAT_KEYWORDS: Final[tuple[tuple[str, str], ...]] = (
    ("每天", "DAILY"),
    ("每周", "WEEKLY"),
    ("每个月", "MONTHLY"),
    ("每月", "MONTHLY"),
)
NOTE_KEYWORDS : Final = ("想法", "灵感", "点子", "记录", "笔记", "idea")
EVENT_KEYWORDS: Final = ("会议", "开会", "约", "见面", "活动", "聚会", "上课")
TASK_KEYWORDS : Final = ("待办", "任务", "完成", "提交", "截止", "deadline", "todo")
DEADLINE_HINTS: Final = ("到", "截止", "之前", "前")
# “下下周三”“下周三”“本周三”“这周三”“这个星期三”：周前缀 + 可再写一遍的“周/星期/礼拜”+ 星期几。
_WEEKDAY_EXPRESSION: Final = (
    r"(下下周|下周|(?:本|这个?)(?:周|星期|礼拜))\s*(?:周|星期|礼拜)?([一二三四五六日天])"
)
TIME_EXPRESSION_PATTERNS: Final = (
    r"\d{1,2}[点:：]",
    r"今天|明天|后天",
    r"\d{4}-\d{1,2}-\d{1,2}",
    r"下周|这周",
    _WEEKDAY_EXPRESSION,
)
LOCATION_PATTERNS: Final = (
    r"在([^，,。.！!？?]+?)(开会|见面|会议)",
    r"地点[：:]\s*([^，,。.！!？?]+)",
)
REMINDER_UNIT_SECONDS: Final                              = {"分钟": 60, "小时": 3600, "天": 86400}
WEEKDAY_CODES        : Final[tuple[tuple[str, str], ...]] = tuple(
    zip(CN_WEEKDAYS, ("MO", "TU", "WE", "TH", "FR", "SA", "SU"), strict=True)
)
# 自然周：本周（这周、这个星期……）、下周、下下周后面跟具体星期时，按周一起算的自然周落到那一天，
# 本周的那一天即使已经过去也还是本周的那一天。
_WEEK_OFFSETS   : Final = {"下周": 1, "下下周": 2}
_WEEKDAY_PATTERN: Final = re.compile(_WEEKDAY_EXPRESSION)
_WEEKDAY_INDEX  : Final = {
    **{name.removeprefix("周"): index for index, name in enumerate(CN_WEEKDAYS)},
    "天": 6,
}
_NEGATED_REMINDER: Final = re.compile(r"(?:不|别|取消|无需|不用|不要)\s*$")
CATEGORY_KEYWORDS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("健康", ("体检", "锻炼", "跑步", "健身", "运动", "医院")),
    ("工作", ("工作", "会议", "项目", "报告", "开会", "邮件", "周报")),
    ("学习", ("学习", "课程", "作业", "论文", "考试", "阅读")),
    ("生活", ("购物", "家务", "做饭", "买菜")),
    ("财务", ("理财", "投资", "报销", "账单", "还款")),
)


def parse_by_rules(text: str, now: datetime) -> dict[str, Any]:
    """按关键词解析一条日程；``now`` 带用户时区，缺开始时间时由调用方追问。

    像待办的句子（提交、截止……）只认截止时间，把它当作日程的开始；像笔记的句子不认时间。
    """
    result: dict[str, Any] = {
        "title"   : text[:50],
        "category": _extract_category(text) or "未分类",
    }
    item_type = _detect_type(text)
    if item_type is ItemType.NOTE:
        return result

    time_info = _extract_time(text, now)
    if item_type is ItemType.TASK:
        found = {"start_time": time_info.get("deadline_at")}
    else:
        found = {
            "start_time": time_info.get("start_time"),
            "end_time"  : time_info.get("end_time"),
            "location"  : _extract_location(text),
            "rrule"     : _extract_rrule(text),
        }
    result.update((name, value) for name, value in found.items() if value)
    if remind_times := _extract_reminders(text, time_info, now):
        result["remind_times"] = remind_times
    return result


def _detect_type(text: str) -> ItemType:
    """检测条目类型"""
    text_lower = text.lower()
    if any(keyword in text_lower for keyword in NOTE_KEYWORDS):
        return ItemType.NOTE
    if any(keyword in text for keyword, _frequency in REPEAT_KEYWORDS):
        return ItemType.EVENT
    if any(keyword in text for keyword in EVENT_KEYWORDS):
        return ItemType.EVENT
    if any(keyword in text_lower for keyword in TASK_KEYWORDS):
        return ItemType.TASK
    if _has_time_expression(text):
        return ItemType.TASK if any(hint in text for hint in DEADLINE_HINTS) else ItemType.EVENT
    return ItemType.NOTE


def _extract_time(text: str, now: datetime) -> dict[str, str]:
    """提取开始、结束时间；句子说的是截止时只给 ``deadline_at``。"""
    result = _extract_relative_time(text, now)
    if result is None:
        # “25点”这类非法钟点不能悄悄换成 09:00，按没有时间处理。
        return {}
    if absolute_start := _extract_absolute_start(text, now):
        result["start_time"] = absolute_start
    if ("截止" in text or "deadline" in text.lower()) and "start_time" in result:
        return {"deadline_at": result["start_time"]}
    return result


def _extract_relative_time(text: str, now: datetime) -> dict[str, str] | None:
    """解析今天、明天、下周等相对日期；钟点不合法时返回 ``None``。"""
    weekday     = _WEEKDAY_PATTERN.search(text)
    days_offset = next((days for keyword, days in TIME_KEYWORDS if keyword in text), None)
    if days_offset is None and weekday is None:
        return {}
    target_date = now + timedelta(days=days_offset or 0)
    if weekday:
        monday = now - timedelta(days=now.weekday())
        target_date = monday + timedelta(
            weeks=_WEEK_OFFSETS.get(weekday.group(1), 0), days=_WEEKDAY_INDEX[weekday.group(2)]
        )
    start_match = re.search(r"(\d{1,2})[点:：](\d{1,2})?", text)
    clock       = _clock_on_date(target_date, start_match)
    if start_match is not None and clock is None:
        return None
    start_time = clock or target_date.replace(hour=9, minute=0, second=0, microsecond=0)
    result    = {"start_time": start_time.isoformat()}
    end_match = re.search(
        r"到\s*(?:凌晨|早上|上午|中午|下午|傍晚|晚上)?\s*(\d{1,2})[点:：](\d{1,2})?", text
    )
    if end_time := _clock_on_date(target_date, end_match):
        result["end_time"] = end_time.isoformat()
    return result


def _extract_absolute_start(text: str, now: datetime) -> str | None:
    """解析 YYYY-MM-DD 及其可选时分。"""
    date_match = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", text)
    if date_match is None:
        return None
    year, month, day = map(int, date_match.groups())
    try:
        target_date = datetime(year, month, day, tzinfo=now.tzinfo)
    except ValueError:
        return None
    time_match = re.search(r"(\d{1,2})[点:：](\d{1,2})?", text)
    clock      = _clock_on_date(target_date, time_match)
    if time_match is not None and clock is None:
        return None
    return (clock or target_date).isoformat()


def _clock_on_date(base: datetime, match: re.Match[str] | None) -> datetime | None:
    """把合法的时分匹配应用到指定日期，非法时钟返回 ``None``。"""
    if match is None:
        return None
    hour   = int(match.group(1))
    prefix = match.string[: match.start(1)]
    period = re.search(r"(凌晨|早上|上午|中午|下午|傍晚|晚上)\s*$", prefix)
    if period:
        if period.group(1) in {"下午", "傍晚", "晚上"} and hour < 12:
            hour += 12
        elif period.group(1) in {"凌晨", "早上", "上午"} and hour == 12:
            hour = 0
        elif period.group(1) == "中午" and hour < 11:
            hour += 12
    minute = int(match.group(2) or 0)
    if not 0 <= hour < 24 or not 0 <= minute < 60:
        return None
    return base.replace(hour=hour, minute=minute, second=0, microsecond=0)


def _has_time_expression(text: str) -> bool:
    """检查是否包含时间表达"""
    return any(re.search(pattern, text) for pattern in TIME_EXPRESSION_PATTERNS)


def _extract_location(text: str) -> str | None:
    """提取地点"""
    for pattern in LOCATION_PATTERNS:
        match = re.search(pattern, text)
        if match:
            return match.group(1).strip()
    return None


def _extract_rrule(text: str) -> str | None:
    """提取重复规则"""
    for keyword, freq in REPEAT_KEYWORDS:
        if keyword in text:
            rrule_parts = [f"FREQ={freq}"]

            # 提取重复次数
            count_match = re.search(r"重复(\d+)(个月|周|天|次)", text)
            if count_match:
                rrule_parts.append(f"COUNT={count_match.group(1)}")

            # 提取每月日期
            if freq == "MONTHLY":
                day_match = re.search(r"(\d{1,2})[号日]", text)
                if day_match:
                    rrule_parts.append(f"BYMONTHDAY={day_match.group(1)}")

            # 提取星期几
            if freq == "WEEKLY":
                for cn_day, en_day in WEEKDAY_CODES:
                    if cn_day in text:
                        rrule_parts.append(f"BYDAY={en_day}")
                        break

            return ";".join(rrule_parts)
    return None


def _extract_reminders(text: str, time_info: dict[str, str], now: datetime) -> list[str]:
    """提取提醒时间"""
    if "start_time" not in time_info:
        return []

    reminders: set[str] = set()
    start_time          = datetime.fromisoformat(time_info["start_time"])

    patterns = [r"提前(\d+)(分钟|小时|天)", r"(\d+)(分钟|小时|天)前提醒"]

    for pattern in patterns:
        for match in re.finditer(pattern, text):
            # “不要提前1小时提醒”是否定子句，与 AI 路径的偏移提取保持同一取舍。
            if _NEGATED_REMINDER.search(text[max(0, match.start() - 8) : match.start()]):
                continue
            num  = int(match.group(1))
            unit = match.group(2)

            remind_time = start_time - timedelta(seconds=num * REMINDER_UNIT_SECONDS[unit])

            if remind_time > now:
                reminders.add(remind_time.isoformat())

    return sorted(reminders)


def _extract_category(text: str) -> str | None:
    """提取分类"""
    for category, keywords in CATEGORY_KEYWORDS:
        if any(kw in text for kw in keywords):
            return category
    return None
