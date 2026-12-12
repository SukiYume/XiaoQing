"""签发与撤销账户专属订阅，按完整日程记录生成只读 iCalendar。"""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timedelta
from typing import Any, cast

from fastapi import APIRouter, Depends, HTTPException, Response
from icalendar import Alarm, Calendar, Event

from ...models.item import EventItem
from ...services.db import Database
from ...utils.time_utils import TimezoneHelper
from ..analytics.event_schedule import event_display_fields
from ..auth import WebSession
from ..deps import data_owner, get_current_session, get_current_user, get_db

router = APIRouter()


@router.post("/settings/calendar-subscription")
def issue_subscription(
    response: Response,
    _user: str          = Depends(get_current_user),
    session: WebSession = Depends(get_current_session),
    db: Database        = Depends(get_db),
) -> dict[str, object]:
    """轮换只读订阅密钥，原文仅在签发响应中返回一次。

    记下登录的账号，读取时再换算成主账号，解绑后旧地址就读不到主账号的日程。
    """

    if session.demo:
        raise HTTPException(403, "演示账户仅在临时会话中使用")
    key    = secrets.token_urlsafe(32)
    digest = hashlib.sha256(key.encode()).hexdigest()
    with db.transaction(immediate=True) as conn:
        conn.execute(
            """INSERT INTO calendar_subscriptions (owner_id, token_digest) VALUES (?, ?)
               ON CONFLICT(owner_id) DO UPDATE SET token_digest = excluded.token_digest""",
            (session.owner_id, digest),
        )
    response.headers["Cache-Control"] = "private, no-store"
    return {"ok": True, "data": {"path": f"api/calendar/pendo.ics?key={key}"}, "message": ""}


@router.delete("/settings/calendar-subscription")
def revoke_subscription(
    _user: str          = Depends(get_current_user),
    session: WebSession = Depends(get_current_session),
    db: Database        = Depends(get_db),
) -> dict[str, object]:
    """撤销当前账户的订阅地址。"""

    if session.demo:
        raise HTTPException(403, "演示账户仅在临时会话中使用")
    with db.transaction(immediate=True) as conn:
        conn.execute("DELETE FROM calendar_subscriptions WHERE owner_id = ?", (session.owner_id,))
    return {"ok": True, "message": ""}


def _calendar_event(item: EventItem, collection: dict[str, Any] | None) -> Event:
    """每个可调度节点对应一个稳定 UID，跨天日程保留为同一事件。"""

    header  = collection or {}
    display = event_display_fields(item, collection)
    event   = Event()
    event.add("uid", f"{item.id}@pendo")
    event.add(
        "dtstamp", datetime.fromisoformat(max(item.updated_at, header.get("updated_at") or ""))
    )
    event.add("sequence", item.version + header.get("version", 0))
    event.add("summary", display["title"])
    start = datetime.fromisoformat(item.start_time or "")
    end   = datetime.fromisoformat(item.end_time) if item.end_time else start
    event.add("dtstart", start)
    event.add("dtend", end if end > start else start + timedelta(hours=1))

    description = "\n".join(
        dict.fromkeys(
            part
            for part in (item.content or header.get("content"), item.notes or header.get("notes"))
            if part
        )
    )
    if description:
        event.add("description", description)
    if display["location"]:
        event.add("location", display["location"])
    event.add("categories", [display["category"]])
    for remind_time in dict.fromkeys(item.remind_times):
        alarm = Alarm()
        alarm.add("action", "DISPLAY")
        alarm.add("description", display["title"])
        alarm.add("trigger", datetime.fromisoformat(remind_time))
        event.add_component(alarm)
    return event


@router.get("/calendar/pendo.ics")
def download_calendar(key: str = "", db: Database = Depends(get_db)) -> Response:
    """按订阅凭据独立认证，返回所有年份中有效、未删除的日程。"""

    headers = {"Cache-Control": "private, no-store"}
    if not key:
        return Response(status_code=404, headers=headers)
    conn   = db.get_connection()
    digest = hashlib.sha256(key.encode()).hexdigest()
    owner  = conn.execute(
        "SELECT owner_id FROM calendar_subscriptions WHERE token_digest = ?", (digest,)
    ).fetchone()
    if owner is None:
        return Response(status_code=404, headers=headers)
    owner_id = data_owner(owner[0])
    calendar = Calendar()
    calendar.add("prodid", "-//Pendo//Private Calendar//ZH")
    calendar.add("version", "2.0")
    calendar.add("x-wr-calname", "Pendo")
    calendar.add("x-wr-timezone", TimezoneHelper.get_user_timezone(owner_id, db).key)
    events = [
        item
        for item in cast(list[EventItem], db.get_all_items(owner_id, {"type": "event"}))
        if item.start_time
    ]
    events.sort(key=lambda item: (item.start_time, item.id))
    collections = db.get_event_collections_by_ids(
        owner_id, [item.event_collection_id for item in events if item.event_collection_id]
    )
    for item in events:
        calendar.add_component(
            _calendar_event(item, collections.get(item.event_collection_id or ""))
        )
    return Response(calendar.to_ical(), media_type="text/calendar; charset=utf-8", headers=headers)
