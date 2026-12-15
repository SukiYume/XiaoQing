"""提供五类 Pendo 条目的统一查询、汇总和原子增删改查端点。"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, StrictInt

from ...core.exceptions import ItemNotFoundException, ItemVersionConflictException
from ...models.item import Item, ItemType
from ...services import item_operations
from ...services.db import Database
from ...utils.time_utils import TimezoneHelper
from ...utils.validators import TASK_STATUSES
from ..deps import get_current_user, get_db
from ..utils import (
    category_column,
    clean_optional_text,
    infer_item_query_type,
    item_to_dict,
    ledger_filters,
    normalize_choice_query,
    normalize_item_type_query,
)

router = APIRouter()

DEFAULT_DATE_FIELDS: Final[dict[str | None, str]] = {
    "event" : "start_time",
    "task"  : "plan_date",
    "diary" : "diary_date",
    "ledger": "ledger_date",
    "note"  : "created_at",
    None    : "created_at",
}

ALLOWED_DATE_FIELDS_BY_TYPE: Final[dict[str | None, frozenset[str]]] = {
    "event" : frozenset({"created_at", "start_time", "end_time"}),
    "task"  : frozenset({"created_at", "plan_date", "deadline_at", "completed_at", "cancelled_at"}),
    "diary" : frozenset({"created_at", "diary_date", "entry_time"}),
    "ledger": frozenset({"created_at", "ledger_date"}),
    "note"  : frozenset({"created_at"}),
    None    : frozenset(Database.ALLOWED_DATE_FIELDS),
}

_ITEM_CHANGED: Final = "Item changed by another request; refresh and retry"

DATE_ONLY_FIELDS   : Final = frozenset({"plan_date", "diary_date", "ledger_date"})
ALLOWED_SORT_FIELDS: Final = frozenset(Database._ALLOWED_SORT_FIELDS)


MUTABLE_FIELDS_BY_TYPE: Final[dict[str, frozenset[str]]] = {
    "event": frozenset(
        {
            "title",
            "category",
            "start_time",
            "end_time",
            "location",
            "remind_times",
            "reminder_rules",
            "notes",
        }
    ),
    "task": frozenset(
        {
            "title",
            "content",
            "category",
            "plan_date",
            "deadline_at",
            "priority",
            "status",
            "remind_times",
            "reminder_rules",
            "repeat_rule",
            "completed_at",
            "cancelled_at",
        }
    ),
    "note" : frozenset({"title", "content", "category", "tags", "references", "related_items"}),
    "diary": frozenset(
        {
            "title",
            "content",
            "diary_date",
            "mood",
            "mood_score",
            "weather",
            "location",
            "template_id",
            "entry_time",
            "template_answers",
            "is_favorite",
        }
    ),
    "ledger": frozenset(
        {
            "title",
            "content",
            "amount",
            "amount_cents",
            "currency",
            "transaction_type",
            "ledger_category",
            "ledger_date",
            "account_name",
            "counter_account_name",
            "merchant",
            "remark",
        }
    ),
}


# 当前 Pydantic 运行依赖没有向 Mypy 暴露基类类型，请求字段仍由 FastAPI 校验。
class _ItemPayload(BaseModel):  # type: ignore[misc]
    """创建与更新接口共用的可写字段。"""

    title   : str | None       = None
    content : str | None       = None
    tags    : list[str] | None = None
    category: str | None       = None
    # 日程字段
    start_time    : str | None                  = None
    end_time      : str | None                  = None
    location      : str | None                  = None
    remind_times  : list[str] | None            = None
    reminder_rules: list[dict[str, Any]] | None = None
    notes         : str | None                  = None
    # 待办字段
    plan_date   : str | None = None
    deadline_at : str | None = None
    priority    : int | None = None
    status      : str | None = None
    repeat_rule : str | None = None
    completed_at: str | None = None
    cancelled_at: str | None = None
    # 日记字段
    diary_date      : str | None                  = None
    mood            : str | None                  = None
    mood_score      : int | None                  = None
    weather         : str | None                  = None
    template_id     : str | None                  = None
    entry_time      : str | None                  = None
    template_answers: list[dict[str, Any]] | None = None
    is_favorite     : bool | None                 = None
    # 账目字段
    amount              : float | None     = None
    amount_cents        : StrictInt | None = None
    currency            : str | None       = None
    transaction_type    : str | None       = None
    ledger_category     : str | None       = None
    ledger_date         : str | None       = None
    account_name        : str | None       = None
    counter_account_name: str | None       = None
    merchant            : str | None       = None
    remark              : str | None       = None
    # 笔记字段
    references   : list[dict[str, Any]] | None = None
    related_items: list[str] | None            = None


class ItemCreate(_ItemPayload):
    """创建一个受支持类型条目的请求体。"""

    type   : str
    title  : str | None = ""
    content: str | None = ""
    tags   : list[str] = Field(default_factory=list)


class ItemUpdate(_ItemPayload):
    """按乐观版本号部分更新一个条目的请求体。"""

    version: int | None = None


def _normalize_currency_query(value: str | None) -> str | None:
    """规范币种查询值为大写三字母代码；空白视为未提供，其他写法返回 422。"""

    code = (value or "").strip().upper()
    if not code:
        return None
    if len(code) != 3 or not code.isascii() or not code.isalpha():
        raise HTTPException(status_code=422, detail="currency 必须为三个字母的币种代码")
    return code


def _merge_date_range_inputs(
    start_date: str | None, end_date: str | None, date_range: str | None
) -> tuple[str, str]:
    """合并两种日期区间输入形式，并拒绝残缺或冲突的参数。"""

    start_text = (start_date or "").strip()
    end_text   = (end_date or "").strip()
    range_text = (date_range or "").strip()
    if range_text:
        if start_text or end_text:
            raise HTTPException(
                status_code=422, detail="range cannot be combined with start_date or end_date"
            )
        parts = [part.strip() for part in range_text.split("..")]
        if len(parts) != 2 or not all(parts):
            raise HTTPException(status_code=422, detail="range must use start..end")
        start_text, end_text = parts
    if bool(start_text) != bool(end_text):
        raise HTTPException(
            status_code=422, detail="start_date and end_date must be provided together"
        )
    return start_text, end_text


def _resolve_date_filters(
    item_type: str | None,
    date_field: str | None,
    start_date: str | None,
    end_date: str | None,
    date_range: str | None = None,
) -> dict[str, str]:
    """校验直接或 ``start..end`` 日期区间，并生成数据库过滤字段。"""

    start_text, end_text = _merge_date_range_inputs(start_date, end_date, date_range)
    if date_field and date_field not in ALLOWED_DATE_FIELDS_BY_TYPE[item_type]:
        allowed_display = ", ".join(sorted(ALLOWED_DATE_FIELDS_BY_TYPE[item_type]))
        raise HTTPException(
            status_code=422,
            detail=f"Invalid date_field '{date_field}' for type '{item_type or 'all'}'. Allowed values: {allowed_display}",
        )
    if not start_text:
        return {}
    try:
        reversed_range = datetime.fromisoformat(start_text) > datetime.fromisoformat(end_text)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Invalid ISO date range") from exc
    if reversed_range:
        raise HTTPException(status_code=422, detail="start_date cannot exceed end_date")
    resolved_field = date_field or DEFAULT_DATE_FIELDS[item_type]
    if resolved_field not in DATE_ONLY_FIELDS:
        if len(start_text) == 10:
            start_text = f"{start_text}T00:00:00"
        if len(end_text) == 10:
            end_text = f"{end_text}T23:59:59"
    return {"date_field": resolved_field, "start_date": start_text, "end_date": end_text}


@router.get("/items/aggregate")
def aggregate_items(
    type: str | None                 = None,
    transaction_type: str | None     = None,
    account_name: str | None         = None,
    counter_account_name: str | None = None,
    merchant: str | None             = None,
    category: str | None             = None,
    date_field: str | None           = None,
    start_date: str | None           = None,
    end_date: str | None             = None,
    amount_min: float | None         = None,
    amount_max: float | None         = None,
    owner_id: str                    = Depends(get_current_user),
    db: Database                     = Depends(get_db),
    currency: str                    = "CNY",
) -> dict[str, object]:
    """按完整过滤结果汇总账目收入、支出、转账和条目数。"""

    item_type = normalize_item_type_query(type or "ledger")
    if item_type != "ledger":
        raise HTTPException(status_code=422, detail="Aggregate endpoint requires type=ledger")
    filters: dict[str, Any] = {
        "type": item_type,
        **ledger_filters(
            transaction_type, account_name, counter_account_name, merchant, amount_min, amount_max
        ),
    }
    if category := clean_optional_text(category):
        filters["ledger_category"] = category
    filters.update(_resolve_date_filters(item_type, date_field, start_date, end_date))

    currency    = _normalize_currency_query(currency) or "CNY"
    by_currency = db.aggregate_ledger_by_currency(owner_id, filters)
    empty       = dict.fromkeys(("income", "expense", "transfer", "balance", "count"), 0)
    totals      = by_currency.get(currency, empty)
    return {
        "ok"     : True,
        "data"   : {"currency": currency, "by_currency": by_currency, **totals},
        "message": "",
    }


@router.get("/items/defaults")
def get_item_defaults(
    owner_id: str = Depends(get_current_user), db: Database = Depends(get_db)
) -> dict[str, object]:
    """新建表单预先填好的计划日期和分类。"""

    return {"ok": True, "data": item_operations.new_item_defaults(db, owner_id), "message": ""}


@router.get("/items/categories")
def list_categories(
    type: str | None = None,
    owner_id: str    = Depends(get_current_user),
    db: Database     = Depends(get_db),
) -> dict[str, object]:
    """返回当前所有者指定类型的非空去重分类。"""

    item_type         = normalize_item_type_query(type)
    category_field    = category_column(item_type)
    where             = ["owner_id = ?", "deleted = 0"]
    params: list[Any] = [owner_id]
    if item_type:
        where.append("type = ?")
        params.append(item_type)
    rows = db.get_connection().execute(
        f"SELECT DISTINCT {category_field} FROM items WHERE {' AND '.join(where)} ORDER BY {category_field}",
        params,
    )
    categories = [str(row[0]) for row in rows]
    return {"ok": True, "data": {"categories": categories}, "message": ""}


@router.get("/items/ledger/accounts")
def list_ledger_accounts(
    owner_id: str = Depends(get_current_user), db: Database = Depends(get_db)
) -> dict[str, object]:
    """返回账目两侧出现过的账户名；空数据提供现金默认项。"""

    conn = db.get_connection()
    rows = conn.execute(
        """
        SELECT account_name AS account FROM items
        WHERE owner_id = ? AND type = 'ledger' AND deleted = 0
        UNION
        SELECT counter_account_name AS account FROM items
        WHERE owner_id = ? AND type = 'ledger' AND deleted = 0 AND counter_account_name != ''
        ORDER BY account
        """,
        (owner_id, owner_id),
    ).fetchall()
    accounts = [str(row[0]) for row in rows] or ["现金"]
    return {"ok": True, "data": {"accounts": accounts}, "message": ""}


@router.get("/items/date-bounds")
def item_date_bounds(
    type: str,
    currency: Annotated[str | None, Query(pattern="^[A-Za-z]{3}$")] = None,
    category: str | None         = None,
    tags: str | None             = None,
    keyword: str | None          = None,
    account_name: str | None     = None,
    transaction_type: str | None = None,
    amount_min: float | None     = None,
    amount_max: float | None     = None,
    owner_id: str                = Depends(get_current_user),
    db: Database                 = Depends(get_db),
) -> dict[str, object]:
    """返回当前所有者数据的本地自然日边界，覆盖未来记录。"""
    item_type = normalize_item_type_query(type)
    if item_type is None:
        raise HTTPException(status_code=422, detail="type is required")
    filters = ledger_filters(transaction_type, account_name, None, None, amount_min, amount_max)
    for key, value in (("tags", tags), ("keyword", keyword)):
        if value := clean_optional_text(value):
            filters[key] = value
    if category := clean_optional_text(category):
        filters[category_column(item_type)] = category
    bounds = db.get_item_date_bounds(owner_id, item_type, currency=currency, filters=filters)
    return {"ok": True, "data": bounds, "message": ""}


@router.get("/items")
def list_items(
    type: str | None                 = None,
    status: str | None               = None,
    category: str | None             = None,
    tags: str | None                 = None,
    keyword: str | None              = None,
    priority: int | None             = None,
    transaction_type: str | None     = None,
    account_name: str | None         = None,
    counter_account_name: str | None = None,
    merchant: str | None             = None,
    date_field: str | None           = None,
    start_date: str | None           = None,
    end_date: str | None             = None,
    amount_min: float | None         = None,
    amount_max: float | None         = None,
    date_range: Annotated[str | None, Query(alias="range")] = None,
    sort: str  = "created_at",
    order: str = "desc",
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    owner_id: str        = Depends(get_current_user),
    db: Database         = Depends(get_db),
    currency: str | None = None,
) -> dict[str, object]:
    """按同一过滤契约返回当前页条目和完整匹配总数。"""

    currency = _normalize_currency_query(currency)
    status   = normalize_choice_query(status, TASK_STATUSES, "status")
    if priority is not None and not 1 <= priority <= 5:
        raise HTTPException(status_code=422, detail="priority must be between 1 and 5")
    ledger = ledger_filters(
        transaction_type, account_name, counter_account_name, merchant, amount_min, amount_max
    )
    item_type = infer_item_query_type(
        normalize_item_type_query(type),
        has_task_filters   = status is not None or priority is not None,
        has_ledger_filters = bool(ledger) or currency is not None,
    )
    if sort not in ALLOWED_SORT_FIELDS:
        raise HTTPException(status_code=422, detail=f"Invalid sort field: {sort}")
    normalized_order = order.strip().upper()
    if normalized_order not in {"ASC", "DESC"}:
        raise HTTPException(status_code=422, detail=f"Invalid sort order: {order}")

    filters: dict[str, Any] = {
        key: value
        for key, value in (
            ("type", item_type),
            ("status", status),
            ("tags", clean_optional_text(tags)),
            ("keyword", clean_optional_text(keyword)),
            ("currency", currency),
            ("priority", priority),
        )
        if value is not None
    }
    filters.update(ledger)
    if category := clean_optional_text(category):
        filters[category_column(item_type)] = category
    filters.update(_resolve_date_filters(item_type, date_field, start_date, end_date, date_range))
    filters["sort_field"] = sort
    filters["sort_order"] = normalized_order

    offset = (page - 1) * page_size
    items = db.get_items(owner_id, filters=filters, limit=page_size, offset=offset)
    total = db.count_items(owner_id, filters)
    zone  = TimezoneHelper.get_user_timezone(owner_id, db)

    return {
        "ok"     : True,
        "data"   : {"items": [item_to_dict(item, zone) for item in items], "total": total},
        "message": "",
    }


def _owned_item(db: Database, item_id: str, owner_id: str) -> Item:
    """按所有者和 ID 取一个未删除条目；不存在或不属于该所有者时返回 404。"""

    item = db.get_item(item_id, owner_id=owner_id)
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")
    return item


@router.get("/items/{item_id}")
def get_item(
    item_id: str, owner_id: str = Depends(get_current_user), db: Database = Depends(get_db)
) -> dict[str, object]:
    """按所有者和 ID 返回一个未删除条目。"""

    item = _owned_item(db, item_id, owner_id)
    zone = TimezoneHelper.get_user_timezone(owner_id, db)
    return {"ok": True, "data": item_to_dict(item, zone), "message": ""}


@router.post("/items", status_code=201)
def create_item(
    body: ItemCreate, owner_id: str = Depends(get_current_user), db: Database = Depends(get_db)
) -> dict[str, object]:
    """新建一个条目，没有提交的字段取默认值。"""

    fields = body.model_dump(exclude_unset=True)
    item_type = normalize_item_type_query(fields.pop("type"))
    if item_type is None:
        raise HTTPException(status_code=422, detail="Item type is required")
    try:
        item = item_operations.create_item(db, owner_id, ItemType(item_type), fields)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        "ok"     : True,
        "data"   : {"id": item.id},
        "message": "创建成功",
    }


@router.put("/items/{item_id}")
def update_item(
    item_id: str,
    body: ItemUpdate,
    owner_id: str = Depends(get_current_user),
    db: Database  = Depends(get_db),
) -> dict[str, object]:
    """修改条目，受影响的字段一起更新。"""

    item = _owned_item(db, item_id, owner_id)
    changes = body.model_dump(exclude_unset=True)
    changes.pop("version", None)
    requested_fields = set(changes)
    if not requested_fields:
        raise HTTPException(status_code=422, detail="No fields to update")

    item_type      = item.type.value
    allowed_fields = MUTABLE_FIELDS_BY_TYPE[item_type]
    invalid_fields = requested_fields - allowed_fields
    if invalid_fields:
        raise HTTPException(
            status_code=422,
            detail=f"Fields are not valid for {item_type}: {', '.join(sorted(invalid_fields))}",
        )
    # 完整表单必须携带读取时版本，防止旧窗口写回已经更新的正文。
    form_fields = {
        "note"  : {"title", "content"},
        "diary" : {"diary_date", "content"},
        "event" : {"title", "start_time"},
        "ledger": {"title", "amount"},
    }.get(item_type, set())
    if form_fields and form_fields <= requested_fields and body.version is None:
        raise HTTPException(status_code=422, detail="Full item edits require version")
    if body.version not in (None, item.version):
        raise HTTPException(status_code=409, detail=_ITEM_CHANGED)
    try:
        updated = item_operations.update_item(db, item, changes)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ItemVersionConflictException as exc:
        raise HTTPException(status_code=409, detail=_ITEM_CHANGED) from exc
    return {
        "ok"     : True,
        "data"   : {"id": item.id, "version": (updated or item).version},
        "message": "更新成功" if updated else "无变化",
    }


@router.delete("/items/{item_id}")
def delete_item(
    item_id: str, owner_id: str = Depends(get_current_user), db: Database = Depends(get_db)
) -> dict[str, object]:
    """删除条目，可以在聊天里撤销。"""

    item = _owned_item(db, item_id, owner_id)
    try:
        item_operations.delete_item(db, item)
    except ItemNotFoundException as exc:
        raise HTTPException(status_code=409, detail=_ITEM_CHANGED) from exc

    return {
        "ok"     : True,
        "data"   : {"id": item.id},
        "message": "已删除",
    }
