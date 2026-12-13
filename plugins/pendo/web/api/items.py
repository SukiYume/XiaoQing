"""提供五类 Pendo 条目的统一查询、汇总和原子增删改查端点。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, StrictInt

from ...models.item import Item
from ...services.db import Database
from ...utils.identifiers import public_id
from ...utils.time_utils import TimezoneHelper, now_in_timezone
from ...utils.validators import (
    TASK_STATUSES,
    derive_reminder_rules,
    normalize_item_fields,
    normalize_note_fields,
)
from ..deps import get_current_user, get_db
from ..utils import (
    category_column,
    category_or_default,
    clean_optional_text,
    infer_item_query_type,
    item_to_dict,
    ledger_filters,
    normalize_choice_query,
    normalize_currency_query,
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
            "timezone",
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
    "note": frozenset(
        {"title", "content", "category", "tags", "references", "related_items", "last_viewed"}
    ),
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

FieldDependency = tuple[frozenset[str], frozenset[str]]
UPDATE_FIELD_DEPENDENCIES: Final[dict[str, tuple[FieldDependency, ...]]] = {
    "event": (
        (frozenset({"start_time"}), frozenset({"end_time", "reminder_rules", "remind_times"})),
        (
            frozenset({"reminder_rules", "remind_times"}),
            frozenset({"reminder_rules", "remind_times"}),
        ),
    ),
    "task": (
        (
            frozenset({"deadline_at", "reminder_rules", "remind_times"}),
            frozenset({"reminder_rules", "remind_times"}),
        ),
        (
            frozenset({"status", "completed_at", "cancelled_at"}),
            frozenset({"completed_at", "cancelled_at"}),
        ),
    ),
    "note": (
        (frozenset({"references", "related_items"}), frozenset({"references", "related_items"})),
    ),
    "ledger": ((frozenset({"amount", "amount_cents"}), frozenset({"amount", "amount_cents"})),),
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
    timezone      : str | None                  = None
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


def _collect_note_reference_ids(payload: dict[str, Any]) -> list[str]:
    """按首次出现顺序合并笔记引用对象和关联 ID。"""

    return list(
        dict.fromkeys([*(ref["id"] for ref in payload["references"]), *payload["related_items"]])
    )


def _resolve_note_reference_payload(
    db: Database, owner_id: str, payload: dict[str, Any]
) -> dict[str, Any]:
    """在所有者范围内批量验证并补齐笔记引用快照。"""
    ids = _collect_note_reference_ids(payload)

    if not ids:
        payload["references"]    = []
        payload["related_items"] = []
        return payload

    canonical_ids : list[str] = []
    missing_ids   : list[str] = []
    seen_canonical: set[str]  = set()
    for ref_id in ids:
        resolved_id = db.resolve_item_id(owner_id, ref_id)
        if resolved_id is None:
            missing_ids.append(ref_id)
        elif resolved_id not in seen_canonical:
            seen_canonical.add(resolved_id)
            canonical_ids.append(resolved_id)
    if missing_ids:
        raise HTTPException(status_code=422, detail=f"Referenced item not found: {missing_ids[0]}")
    targets = db.get_items_by_ids(owner_id, canonical_ids)

    references: list[dict[str, str]] = []
    for ref_id in canonical_ids:
        target = targets[ref_id]
        references.append(
            {
                "kind" : "item",
                "id"   : ref_id,
                "type" : target.type.value,
                "title": target.title or "无标题",
            }
        )

    payload["references"]    = references
    payload["related_items"] = canonical_ids
    return payload


def _merge_date_range_inputs(
    start_date: str | None, end_date: str | None, date_range: str | None
) -> tuple[str, str]:
    """合并两种日期区间输入形式，并拒绝残缺或冲突的参数。"""

    start_text = str(start_date or "").strip()
    end_text   = str(end_date or "").strip()
    range_text = str(date_range or "").strip()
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
        reversed_range = datetime.fromisoformat(start_text.replace("Z", "+00:00")) > (
            datetime.fromisoformat(end_text.replace("Z", "+00:00"))
        )
    except (TypeError, ValueError) as exc:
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


def _shift_event_end_time_if_start_moved(current: dict[str, Any], updates: dict[str, Any]) -> None:
    """只修改起始时间时保留原日程持续时长。"""

    if "start_time" not in updates or "end_time" in updates:
        return
    old_start = current.get("start_time")
    old_end   = current.get("end_time")
    new_start = updates.get("start_time")
    if not old_start or not old_end or not new_start:
        return
    try:
        old_start_dt = datetime.fromisoformat(str(old_start))
        old_end_dt   = datetime.fromisoformat(str(old_end))
        new_start_dt = datetime.fromisoformat(str(new_start))
    except (TypeError, ValueError):
        return
    if old_end_dt < old_start_dt:
        return
    updates["end_time"] = (new_start_dt + (old_end_dt - old_start_dt)).isoformat(timespec="seconds")


def _prepare_event_update(current: dict[str, Any], updates: dict[str, Any]) -> None:
    """补齐移动日程时必须同步更新的结束时间和相对提醒规则。"""

    _shift_event_end_time_if_start_moved(current, updates)
    if "reminder_rules" in updates and not updates.get("reminder_rules"):
        updates["reminder_rules"] = []
        updates["remind_times"]   = []
    elif "start_time" in updates and "reminder_rules" not in updates:
        old_rules = current.get("reminder_rules") or derive_reminder_rules(
            current.get("start_time"), current.get("remind_times")
        )
        if old_rules:
            current["reminder_rules"] = old_rules


def _resolve_note_reference_update(
    db: Database,
    owner_id: str,
    current: dict[str, Any],
    updates: dict[str, Any],
    requested_fields: set[str],
    normalized: dict[str, Any],
) -> None:
    """解析新引用；ID 集合未变时保留旧快照，允许编辑含悬空旧引用的笔记。"""

    reference_fields = {"references", "related_items"} & requested_fields
    if not reference_fields:
        return
    reference_payload = normalize_note_fields(
        {field: updates.get(field) or [] for field in reference_fields}, partial=True
    )
    if set(_collect_note_reference_ids(reference_payload)) == set(
        _collect_note_reference_ids(current)
    ):
        reference_payload = {field: current[field] for field in ("references", "related_items")}
    else:
        reference_payload = _resolve_note_reference_payload(db, owner_id, reference_payload)
    if current["id"] in _collect_note_reference_ids(reference_payload):
        raise ValueError("笔记关联目标需要选择其他条目")
    normalized["references"]    = reference_payload["references"]
    normalized["related_items"] = reference_payload["related_items"]


def _normalize_update_payload(
    db: Database,
    owner_id: str,
    item_type: str,
    current: dict[str, Any],
    requested_updates: dict[str, Any],
    requested_fields: set[str],
) -> dict[str, Any]:
    """合并当前条目，执行统一规范化，并只返回请求字段及必要联动字段。"""

    updates = dict(requested_updates)
    merged  = dict(current)
    if item_type == "event":
        _prepare_event_update(merged, updates)
    amount_only = "amount" in requested_fields and "amount_cents" not in requested_fields
    if item_type == "ledger" and amount_only:
        merged.pop("amount_cents", None)
    # 显式绝对提醒优先于存量相对规则，空列表同时清除旧规则。
    if "remind_times" in requested_fields and "reminder_rules" not in requested_fields:
        merged["reminder_rules"] = []
    merged.update(updates)
    normalized = normalize_item_fields(merged)
    if item_type == "note":
        _resolve_note_reference_update(db, owner_id, current, updates, requested_fields, normalized)
    # 规范化时由请求字段连带生成的字段也要落库。
    fields_to_apply = requested_fields.union(
        *(
            dependents
            for triggers, dependents in UPDATE_FIELD_DEPENDENCIES.get(item_type, ())
            if triggers & requested_fields
        )
    )
    return {field: normalized[field] for field in fields_to_apply if field in normalized}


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

    currency    = normalize_currency_query(currency) or "CNY"
    by_currency = db.aggregate_ledger_by_currency(owner_id, filters)
    empty       = dict.fromkeys(("income", "expense", "transfer", "balance", "count"), 0)
    totals      = by_currency.get(currency, empty)
    return {
        "ok"     : True,
        "data"   : {"currency": currency, "by_currency": by_currency, **totals},
        "message": "",
    }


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

    currency = normalize_currency_query(currency)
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
    normalized_order = str(order).strip().upper()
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

    return {
        "ok"     : True,
        "data"   : {"items": [item_to_dict(item) for item in items], "total": total},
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
    return {"ok": True, "data": item_to_dict(item), "message": ""}


@router.post("/items", status_code=201)
def create_item(
    body: ItemCreate, owner_id: str = Depends(get_current_user), db: Database = Depends(get_db)
) -> dict[str, object]:
    """统一规范化请求，并原子写入条目及创建审计。"""

    item_type = normalize_item_type_query(body.type)
    if item_type is None:  # ``type`` 是必填字段，仅用于帮助类型检查器收窄。
        raise HTTPException(status_code=422, detail="Item type is required")

    local_now = now_in_timezone(owner_id, db)
    local_now_iso = local_now.replace(tzinfo=None).isoformat()
    storage_now = local_now.astimezone(UTC).isoformat(timespec="seconds")
    item_data = body.model_dump(exclude_none=True)
    item_data.update(
        {
            "type"      : item_type,
            "owner_id"  : owner_id,
            "created_at": storage_now,
            "updated_at": storage_now,
            "context"   : {},
            "deleted"   : False,
        }
    )

    if item_type == "event" and not item_data.get("timezone"):
        item_data["timezone"] = str(TimezoneHelper.get_user_timezone(owner_id, db))
    if item_type in {"event", "note"}:
        item_data["category"] = category_or_default(db, owner_id, item_data.get("category"))
    if item_type == "diary":
        if not item_data.get("entry_time"):
            # 日记发生时间是用户墙钟；数据库入口会按用户时区唯一化并转 UTC。
            diary_date              = str(item_data.get("diary_date") or "").strip()
            item_data["entry_time"] = (
                f"{diary_date}T{local_now_iso[11:19]}" if diary_date else local_now_iso
            )
    if item_type == "ledger" and not item_data.get("ledger_date"):
        item_data["ledger_date"] = local_now_iso[:10]

    try:
        item_data = normalize_item_fields(item_data)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if item_type == "note" and _collect_note_reference_ids(item_data):
        item_data = _resolve_note_reference_payload(db, owner_id, item_data)
    if item_type == "diary" and not str(item_data.get("title") or "").strip():
        entry_time         = str(item_data["entry_time"])
        user_timezone      = TimezoneHelper.get_user_timezone(owner_id, db)
        entry_label        = TimezoneHelper.parse(entry_time, user_timezone).strftime("%H:%M")
        item_data["title"] = f"{item_data['diary_date']} {entry_label} 日记".strip()

    try:
        item_id = db.insert_item(
            item_data,
            operation_log={"user_id": owner_id, "action": "create", "item_type": item_type},
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return {
        "ok"     : True,
        "data"   : {"id": item_id, "display_id": public_id(item_id)},
        "message": "创建成功",
    }


@router.put("/items/{item_id}")
def update_item(
    item_id: str,
    body: ItemUpdate,
    owner_id: str = Depends(get_current_user),
    db: Database  = Depends(get_db),
) -> dict[str, object]:
    """规范化有效变更，并以乐观版本号原子更新条目和审计。"""

    item = _owned_item(db, item_id, owner_id)
    requested_updates = body.model_dump(exclude_unset=True)
    requested_updates.pop("version", None)
    requested_fields = set(requested_updates)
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
    current         = item.to_dict()
    current_version = item.version
    if body.version is not None and body.version != current_version:
        raise HTTPException(
            status_code=409, detail="Item changed by another request; refresh and retry"
        )
    try:
        normalized_updates = _normalize_update_payload(
            db, owner_id, item_type, current, requested_updates, requested_fields
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    updates = {
        field: value for field, value in normalized_updates.items() if current.get(field) != value
    }
    if not updates:
        return {
            "ok": True,
            "data": {"id": str(item.id), "display_id": item.display_id, "version": current_version},
            "message": "无变化",
        }

    # 前后值和版本由 update_item 在写事务中记录；只更新查看时间的请求不进入撤销。
    action = "update" if updates.keys() == {"last_viewed"} else f"edit_{item_type}"

    try:
        success = db.update_item(
            item_id,
            updates,
            owner_id         = owner_id,
            expected_version = current_version,
            item_type        = item_type,
            operation_log    = {"user_id": owner_id, "action": action, "item_type": item_type},
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not success:
        raise HTTPException(
            status_code=409, detail="Item changed by another request; refresh and retry"
        )

    return {
        "ok": True,
        "data": {"id": str(item.id), "display_id": item.display_id, "version": current_version + 1},
        "message": "更新成功",
    }


@router.delete("/items/{item_id}")
def delete_item(
    item_id: str, owner_id: str = Depends(get_current_user), db: Database = Depends(get_db)
) -> dict[str, object]:
    """原子软删除条目；日程使用图感知删除，避免遗留空集合头。"""

    item      = _owned_item(db, item_id, owner_id)
    item_type = item.type.value
    if item_type == "event":
        success = db.delete_event_instance(item_id, owner_id) is not None
    else:
        success = db.delete_item(
            item_id,
            owner_id      = owner_id,
            operation_log = {"user_id": owner_id, "action": "delete", "item_type": item_type},
        )
    if not success:
        raise HTTPException(
            status_code=409, detail="Item changed by another request; refresh and retry"
        )

    return {
        "ok"     : True,
        "data"   : {"id": str(item.id), "display_id": item.display_id},
        "message": "已删除",
    }
