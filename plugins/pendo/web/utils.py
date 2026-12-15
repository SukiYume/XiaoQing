"""Pendo Web API 共用的查询校验与数据转换辅助函数。"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, timedelta, tzinfo
from math import isfinite
from typing import TYPE_CHECKING, Any, Final, Literal, cast

from fastapi import HTTPException

from ..models.item import Item, ItemType
from ..utils.identifiers import public_id
from ..utils.time_utils import months_in_range, now_in_timezone, parse_strict_day
from ..utils.validators import LEDGER_TRANSACTION_TYPES, ledger_amount_filter_to_cents

if TYPE_CHECKING:
    from ..services.db import Database

BucketGranularity = Literal["day", "week", "month", "year"]
# 条目里只在服务端使用、网页从不读取的字段，不随接口返回。
_HIDDEN_ITEM_FIELDS: Final = frozenset(
    {
        "owner_id",
        "context",
        "visibility",
        "attachments",
        "ai_meta",
        "deleted",
        "deleted_at",
        "remind_times",
        "participants",
        "event_index",
        "event_node_key",
        "source_item_id",
        "repeat_rule",
        "amount_cents",
        "last_viewed",
    }
)
_COLLECTION_PAYLOAD_FIELDS: Final = (
    "id",
    "version",
    "kind",
    "title",
    "category",
    "location",
    "notes",
)


def clean_optional_text(value: str | None) -> str | None:
    """去除查询文本首尾空白；空白或缺省视为未提供。"""

    return str(value or "").strip() or None


def normalize_currency_query(value: str | None) -> str | None:
    """规范币种查询值为大写三字母代码；空白视为未提供，其他写法返回 422。"""

    code = (value or "").strip().upper()
    if not code:
        return None
    if len(code) != 3 or not code.isascii() or not code.isalpha():
        raise HTTPException(status_code=422, detail="currency 必须为三个字母的币种代码")
    return code


def normalize_item_type_query(value: str | None) -> str | None:
    """把可选查询类型收敛到五类公开值，未知值明确返回 422。"""

    if value is None:
        return None
    try:
        return str(ItemType(str(value).strip()).value)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"Invalid type: {value}") from exc


def normalize_choice_query(
    value: str | None, allowed: frozenset[str], field_name: str
) -> str | None:
    """规范枚举查询值，空白视为未提供，未知值明确返回 422。"""

    if value is None:
        return None
    normalized = str(value).strip().lower()
    if not normalized:
        return None
    if normalized not in allowed:
        raise HTTPException(status_code=422, detail=f"Invalid {field_name}: {value}")
    return normalized


def infer_item_query_type(
    item_type: str | None, *, has_task_filters: bool, has_ledger_filters: bool
) -> str | None:
    """从类型专属筛选推断条目类型，并拒绝互相矛盾的组合。"""

    if has_task_filters and has_ledger_filters:
        raise HTTPException(status_code=422, detail="Task and ledger filters cannot be combined")
    if has_task_filters:
        if item_type not in (None, "task"):
            raise HTTPException(status_code=422, detail="Task filters require type=task")
        return "task"
    if has_ledger_filters:
        if item_type not in (None, "ledger"):
            raise HTTPException(status_code=422, detail="Ledger filters require type=ledger")
        return "ledger"
    return item_type


def amount_filter_cents(value: float) -> int:
    """把元金额筛选值按账目规则转换为非负整数分。"""
    if not isfinite(value):
        raise HTTPException(status_code=422, detail="金额筛选必须是有限数值")
    try:
        return ledger_amount_filter_to_cents(value)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def ledger_filters(
    transaction_type: str | None,
    account_name: str | None,
    counter_account_name: str | None,
    merchant: str | None,
    amount_min: float | None,
    amount_max: float | None,
) -> dict[str, Any]:
    """规范账目专属筛选；缺省或空白的条件不进入结果。"""

    transaction_type = normalize_choice_query(
        transaction_type, LEDGER_TRANSACTION_TYPES, "transaction_type"
    )
    minimum_cents = amount_filter_cents(amount_min) if amount_min is not None else None
    maximum_cents = amount_filter_cents(amount_max) if amount_max is not None else None
    if minimum_cents is not None and maximum_cents is not None and minimum_cents > maximum_cents:
        raise HTTPException(status_code=422, detail="amount_min cannot exceed amount_max")
    filters = {
        "transaction_type"    : transaction_type,
        "account_name"        : clean_optional_text(account_name),
        "counter_account_name": clean_optional_text(counter_account_name),
        "merchant"            : clean_optional_text(merchant),
        "amount_min"          : minimum_cents / 100 if minimum_cents is not None else None,
        "amount_max"          : maximum_cents / 100 if maximum_cents is not None else None,
    }
    return {key: value for key, value in filters.items() if value is not None}


def category_column(item_type: str | None) -> str:
    """账目使用专属分类列，其余类型使用通用分类列。"""

    return "ledger_category" if item_type == "ledger" else "category"


def collection_payload(collection: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """只保留 API 允许公开的日程集合字段。"""
    if not collection:
        return None
    return {field: collection.get(field) for field in _COLLECTION_PAYLOAD_FIELDS}


def item_to_dict(item: Item) -> dict[str, Any]:
    """把条目转成 API 返回的字典，去掉网页不读的内部字段，并给引用的条目补上展示 ID。"""
    result = {key: value for key, value in item.to_dict().items() if key not in _HIDDEN_ITEM_FIELDS}
    if references := result.get("references"):
        result["references"] = [
            {**reference, "display_id": public_id(reference.get("id"))} for reference in references
        ]
    return result


def parse_iso_date(value: object, zone: tzinfo | None = None) -> date | None:
    """从 ISO 日期或日期时间中提取日期；非法值返回 ``None``。

    给了 ``zone`` 时，带偏移的时间先换到这个时区再取日期。
    """
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if zone is not None and parsed.tzinfo is not None:
        parsed = parsed.astimezone(zone)
    return parsed.date()


def parse_day_range(start: str | None, end: str | None) -> tuple[date, date]:
    """解析闭区间两端的 ``YYYY-MM-DD``；缺一端、格式不对或先后颠倒都抛 ``ValueError``。

    HTTP 状态码由各路由决定。
    """

    if not start or not end:
        raise ValueError("start_date 与 end_date 必须同时提供")
    start_day = parse_strict_day(start.strip())
    end_day   = parse_strict_day(end.strip())
    if start_day is None or end_day is None:
        raise ValueError("日期范围必须使用 YYYY-MM-DD 格式")
    if start_day > end_day:
        raise ValueError("开始日期不能晚于结束日期")
    return start_day, end_day


def bucket_granularity(start: date, end: date) -> BucketGranularity:
    """按闭区间的天数选趋势图粒度：7 天及以内按日，8 到 62 天按周，更长按月，跨年按年。"""

    if start.year != end.year:
        return "year"
    days = (end - start).days + 1
    if days > 62:
        return "month"
    return "week" if days > 7 else "day"


def bucket_key(day: date, granularity: BucketGranularity) -> str:
    """日期所在的桶键：日期本身、所在周的周一、年月或年份。"""

    if granularity == "year":
        return str(day.year)
    if granularity == "month":
        return day.strftime("%Y-%m")
    if granularity == "week":
        return (day - timedelta(days=day.weekday())).isoformat()
    return day.isoformat()


def bucket_slots(
    start_day: date, end_day: date, granularity: BucketGranularity
) -> list[tuple[str, str]]:
    """闭区间内的全部桶（桶键，标签）；没有数据的桶也在，图表的时间轴连续。"""

    if granularity == "year":
        return [(str(year), str(year)) for year in range(start_day.year, end_day.year + 1)]
    if granularity == "month":
        return [(cursor.strftime("%Y-%m"),) * 2 for cursor in months_in_range(start_day, end_day)]

    first = start_day - timedelta(days=start_day.weekday()) if granularity == "week" else start_day
    step  = 7 if granularity == "week" else 1
    slots = []
    for offset in range(0, (end_day - first).days + 1, step):
        cursor = first + timedelta(days=offset)
        slots.append((cursor.isoformat(), f"{cursor.month}/{cursor.day}"))
    return slots


def resolve_today(db: Database, owner_id: str, today: str | None = None) -> date:
    """显式给出的 ``today`` 优先（非法值抛 ``ValueError``），缺省是用户时区的今天。"""

    if today is None or not today.strip():
        return cast(date, now_in_timezone(owner_id, db).date())
    parsed = parse_iso_date(today)
    if parsed is None:
        raise ValueError("today must be a valid ISO date")
    return parsed


def preset_range(preset: str, today: date) -> tuple[date, date] | None:
    """week / month / quarter / year / last_year 预设对应的闭区间日期；其他名字返回 ``None``。

    本周从周一起算，本季从季首月起算，区间都截止到 ``today``（去年是整年）。
    """

    if preset == "week":
        return today - timedelta(days=today.weekday()), today
    if preset == "month":
        return today.replace(day=1), today
    if preset == "quarter":
        return date(today.year, (today.month - 1) // 3 * 3 + 1, 1), today
    if preset == "year":
        return date(today.year, 1, 1), today
    if preset == "last_year" and today.year > 1:
        return date(today.year - 1, 1, 1), date(today.year - 1, 12, 31)
    return None
