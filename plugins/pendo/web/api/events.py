"""提供日程概览、集合图增删改查和单个日程详情端点。"""

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ...core.exceptions import ItemNotFoundException, ItemVersionConflictException
from ...services import item_operations
from ...services.db import Database
from ...utils.time_utils import TimezoneHelper, normalize_datetime_for_storage
from ..analytics.events_overview import (
    build_event_collection_detail,
    build_event_detail,
    build_events_overview,
)
from ..deps import get_current_user, get_db
from ..utils import zoned_iso

router = APIRouter()

_COLLECTION_CHANGED = "日程集合已有更新，请保留草稿并重新加载"


# 当前 Pydantic 运行依赖没有向 Mypy 暴露基类类型，请求字段仍由 FastAPI 校验。
class EventCollectionChildCreate(BaseModel):  # type: ignore[misc]
    """创建多节点集合时提交的一个叶子日程。"""

    title     : str
    start_time: str
    end_time  : str | None = None
    notes     : str | None = ""


class EventCollectionCreate(BaseModel):  # type: ignore[misc]
    """创建多节点日程集合的请求体。"""

    kind          : str = "multi_node"
    title         : str
    content       : str | None = ""
    category      : str | None = None
    location      : str | None = ""
    tags          : list[str] = Field(default_factory=list)
    notes         : str | None                  = ""
    reminder_rules: list[dict[str, Any]] | None = None
    children      : list[EventCollectionChildCreate]


class EventCollectionUpdate(BaseModel):  # type: ignore[misc]
    """部分更新日程集合的请求体；显式空值用于清空可选字段。"""

    title         : str | None                  = None
    content       : str | None                  = None
    category      : str | None                  = None
    location      : str | None                  = None
    tags          : list[str] | None            = None
    notes         : str | None                  = None
    reminder_rules: list[dict[str, Any]] | None = None
    version       : int | None = Field(default=None, ge=0)


class EventReminderConfirmationUpdate(BaseModel):  # type: ignore[misc]
    """切换单条未来日程提醒确认状态的请求体；``remind_time`` 是用户时区的墙钟时间。"""

    remind_time: str = Field(min_length=1)
    confirmed  : bool


@router.get("/events/overview")
def get_events_overview(
    start_date: str,
    end_date: str,
    keyword: str  = "",
    category: str = "",
    kind: str     = "all",
    reminder: str = "all",
    owner_id: str = Depends(get_current_user),
    db: Database  = Depends(get_db),
) -> dict[str, object]:
    """按日期范围和筛选条件返回当前所有者的日程概览。"""

    try:
        overview = build_events_overview(
            db         = db,
            owner_id   = owner_id,
            start_date = start_date,
            end_date   = end_date,
            keyword    = keyword,
            category   = category,
            kind       = kind,
            reminder   = reminder,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"ok": True, "data": overview, "message": ""}


@router.post("/events/collections", status_code=201)
def create_event_collection(
    body: EventCollectionCreate,
    owner_id: str = Depends(get_current_user),
    db: Database  = Depends(get_db),
) -> dict[str, object]:
    """新建多节点日程。"""

    if body.kind != "multi_node":
        raise HTTPException(
            status_code=422, detail="Only multi_node collections can be created here"
        )
    if len(body.children) < 2:
        raise HTTPException(
            status_code=422, detail="Multi-node collections require at least 2 children"
        )
    fields = body.model_dump(exclude={"kind", "children"}, exclude_none=True)
    nodes = [
        {**child.model_dump(), "notes": child.notes or "", "event_node_key": f"m{index:02d}"}
        for index, child in enumerate(body.children, 1)
    ]
    try:
        collection_id, children = item_operations.create_collection(
            db, owner_id, body.kind, fields, nodes
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return {
        "ok"     : True,
        "data"   : {"id": collection_id, "child_ids": [child.id for child in children]},
        "message": "创建成功",
    }


@router.get("/events/collections/{collection_id}/detail")
def get_collection_detail(
    collection_id: str, owner_id: str = Depends(get_current_user), db: Database = Depends(get_db)
) -> dict[str, object]:
    """返回集合头及其全部叶子日程。"""

    detail = build_event_collection_detail(db=db, owner_id=owner_id, collection_id=collection_id)
    if not detail:
        raise HTTPException(status_code=404, detail="Event collection not found")
    return {"ok": True, "data": detail, "message": ""}


@router.put("/events/collections/{collection_id}")
def update_collection(
    collection_id: str,
    body: EventCollectionUpdate,
    owner_id: str = Depends(get_current_user),
    db: Database  = Depends(get_db),
) -> dict[str, object]:
    """修改集合共用的字段；改了提醒规则时全部节点重新排提醒。"""

    collection = db.get_event_collection(collection_id, owner_id)
    if collection is None:
        raise HTTPException(status_code=404, detail="Event collection not found")
    changes = body.model_dump(exclude_unset=True)
    changes.pop("version", None)
    if not changes:
        raise HTTPException(status_code=422, detail="No collection fields to update")
    if len(changes) >= 3 and body.version is None:
        raise HTTPException(status_code=422, detail="完整集合编辑需要版本号")
    if body.version not in (None, collection["version"]):
        raise HTTPException(status_code=409, detail=_COLLECTION_CHANGED)
    try:
        item_operations.update_collection(db, collection, changes)
    except (ItemVersionConflictException, ItemNotFoundException) as exc:
        raise HTTPException(status_code=409, detail=_COLLECTION_CHANGED) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {
        "ok"  : True,
        "data": {
            "id"     : str(collection["id"]),
            "version": (db.get_event_collection(str(collection["id"]), owner_id) or {}).get(
                "version"
            ),
        },
        "message": "更新成功",
    }


@router.delete("/events/collections/{collection_id}")
def delete_collection(
    collection_id: str, owner_id: str = Depends(get_current_user), db: Database = Depends(get_db)
) -> dict[str, object]:
    """在一个事务内软删除集合、叶子日程和提醒，并写入删除审计。"""

    collection = db.get_event_collection(collection_id, owner_id)
    if collection is None:
        raise HTTPException(status_code=404, detail="Event collection not found")
    resolved_id = str(collection["id"])
    if not db.delete_event_collection(resolved_id, owner_id):
        raise HTTPException(status_code=404, detail="Event collection not found")
    return {
        "ok"     : True,
        "data"   : {"id": resolved_id},
        "message": "已删除",
    }


@router.get("/events/{event_id}/detail")
def get_event_detail(
    event_id: str, owner_id: str = Depends(get_current_user), db: Database = Depends(get_db)
) -> dict[str, object]:
    """返回一个叶子日程及其提醒和同集合关联信息。"""

    detail = build_event_detail(db=db, owner_id=owner_id, event_id=event_id)
    if not detail:
        raise HTTPException(status_code=404, detail="Event not found")
    return {"ok": True, "data": detail, "message": ""}


@router.put("/events/{event_id}/reminders/confirmation")
def set_event_reminder_confirmation(
    event_id: str,
    body: EventReminderConfirmationUpdate,
    owner_id: str = Depends(get_current_user),
    db: Database  = Depends(get_db),
) -> dict[str, object]:
    """提前确认或重新开启当前用户的一条未到期日程提醒。"""

    zone = TimezoneHelper.get_user_timezone(owner_id, db)
    try:
        remind_time = normalize_datetime_for_storage(body.remind_time, "remind_time", zone)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    item_id  = db.resolve_item_id(owner_id, event_id)
    reminder = (
        db.set_future_reminder_confirmation(
            item_id, remind_time, owner_id, confirmed=body.confirmed
        )
        if item_id
        else None
    )

    if reminder is None:
        raise HTTPException(status_code=404, detail="Event reminder not found")
    if reminder.get("outcome") == "expired":
        raise HTTPException(status_code=409, detail="提醒时间已到，不能再修改确认状态")

    for name in ("time", "sent_at", "confirmed_at"):
        reminder[name] = zoned_iso(reminder[name], zone)
    return {
        "ok"     : True,
        "data"   : {"reminder": reminder},
        "message": "提醒已提前确认" if body.confirmed else "提醒已重新开启",
    }
