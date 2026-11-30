"""签发与撤销账户专属订阅，按完整日程记录生成只读 iCalendar。"""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, date, timedelta
from sqlite3 import Row
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Response
from icalendar import Alarm, Calendar, Event

from ...services.db import Database
from ...services.db_schema import EVENT_ROLES_SQL
from ...utils.time_utils import TimezoneHelper, parse_remind_times, parse_strict_day
from ..auth import WebSession
from ..deps import get_current_session, get_current_user, get_db

router = APIRouter()


@router.post("/settings/calendar-subscription")
def issue_subscription(
    response: Response,
    owner_id: str       = Depends(get_current_user),
    session: WebSession = Depends(get_current_session),
    db: Database        = Depends(get_db),
) -> dict[str, object]:
    """轮换只读订阅密钥，原文仅在签发响应中返回一次。"""

    if session.demo:
        raise HTTPException(403, "演示账户仅在临时会话中使用")
    key    = secrets.token_urlsafe(32)
    digest = hashlib.sha256(key.encode()).hexdigest()
    with db.transaction(immediate=True) as conn:
        conn.execute(
            """INSERT INTO calendar_subscriptions (owner_id, token_digest) VALUES (?, ?)
               ON CONFLICT(owner_id) DO UPDATE SET token_digest = excluded.token_digest""",
            (owner_id, digest),
        )
    response.headers["Cache-Control"] = "private, no-store"
    return {"ok": True, "data": {"path": f"api/calendar/pendo.ics?key={key}"}, "message": ""}


@router.delete("/settings/calendar-subscription")
def revoke_subscription(
    owner_id: str       = Depends(get_current_user),
    session: WebSession = Depends(get_current_session),
    db: Database        = Depends(get_db),
) -> dict[str, object]:
    """撤销当前账户的订阅地址。"""

    if session.demo:
        raise HTTPException(403, "演示账户仅在临时会话中使用")
    with db.transaction(immediate=True) as conn:
        conn.execute("DELETE FROM calendar_subscriptions WHERE owner_id = ?", (owner_id,))
    return {"ok": True, "message": ""}


def _calendar_event(row: Row, timezone: ZoneInfo) -> Event | None:
    """每个可调度节点对应一个稳定 UID，跨天日程保留为同一事件。"""

    start_raw = str(row["start_time"] or "").strip()
    start     = TimezoneHelper.try_parse(start_raw, timezone)
    if start is None:
        return None
    end_raw = str(row["end_time"] or "").strip()
    stamp   = TimezoneHelper.try_parse(row["updated_at"], timezone) or start
    event   = Event()
    event.add("uid", f"{row['id']}@pendo")
    event.add("dtstamp", stamp.astimezone(UTC))
    event.add("sequence", row["version"] or 0)
    title = row["title"] or "无标题"
    if row["kind"] == "multi_node":
        title = f"{row['collection_title'] or '多节点日程'} · {title}"
    event.add("summary", title)
    if parse_strict_day(start_raw) is not None:
        event.add("dtstart", start.date())
        end = TimezoneHelper.try_parse(end_raw, timezone)
        if end and start.date() <= end.date() < date.max:
            event.add("dtend", end.date() + timedelta(days=1))
    else:
        end_day = parse_strict_day(end_raw)
        end     = (
            TimezoneHelper.try_parse(f"{end_day.isoformat()}T23:59:59", timezone)
            if end_day is not None
            else TimezoneHelper.try_parse(end_raw, timezone)
        )
        # 定时日程按实际经过的时间补足一小时，跨夏令时切换也保持相同时长。
        start_utc = start.astimezone(UTC)
        end_utc   = end.astimezone(UTC) if end else None
        if end_utc is None or end_utc <= start_utc:
            end_utc = start_utc + timedelta(hours=1)
        event.add("dtstart", start_utc)
        event.add("dtend", end_utc)

    description = "\n".join(dict.fromkeys(part for part in (row["content"], row["notes"]) if part))
    if description:
        event.add("description", description)
    if row["location"]:
        event.add("location", row["location"])
    if row["category"]:
        event.add("categories", [row["category"]])
    for raw_remind in dict.fromkeys(parse_remind_times(row["remind_times"])):
        remind_dt = TimezoneHelper.try_parse(raw_remind, timezone)
        if remind_dt is None:
            continue
        alarm = Alarm()
        alarm.add("action", "DISPLAY")
        alarm.add("description", title)
        alarm.add("trigger", remind_dt.astimezone(UTC))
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
    timezone = TimezoneHelper.get_user_timezone(owner[0], db)
    calendar = Calendar()
    calendar.add("prodid", "-//Pendo//Private Calendar//ZH")
    calendar.add("version", "2.0")
    calendar.add("x-wr-calname", "Pendo")
    calendar.add("x-wr-timezone", str(timezone))
    rows = conn.execute(
        f"""SELECT i.id, i.title, c.title AS collection_title, c.kind,
                   COALESCE(NULLIF(i.content, ''), c.content) AS content,
                   COALESCE(NULLIF(i.notes, ''), c.notes) AS notes,
                   COALESCE(NULLIF(i.location, ''), c.location) AS location,
                   COALESCE(NULLIF(i.category, ''), c.category) AS category,
                   i.start_time, i.end_time, i.remind_times,
                   MAX(i.updated_at, COALESCE(c.updated_at, '')) AS updated_at,
                   i.version + COALESCE(c.version, 0) AS version
            FROM items AS i LEFT JOIN event_collections AS c
              ON c.id = i.event_collection_id AND c.owner_id = i.owner_id AND c.deleted = 0
            WHERE i.owner_id = ? AND i.type = 'event' AND i.deleted = 0
              AND (i.event_role IS NULL OR i.event_role IN {EVENT_ROLES_SQL})
              AND i.start_time IS NOT NULL ORDER BY i.start_time, i.id""",
        (owner[0],),
    )
    for row in rows:
        event = _calendar_event(row, timezone)
        if event is not None:
            calendar.add_component(event)
    return Response(calendar.to_ical(), media_type="text/calendar; charset=utf-8", headers=headers)
