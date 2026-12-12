"""验证私有订阅的签发、跨年日程内容、更新和撤销。"""

from datetime import UTC, datetime
from types import SimpleNamespace

from icalendar import Calendar

from plugins.pendo.web import deps
from plugins.pendo.web.auth import create_web_session
from plugins.pendo.web.deps import SESSION_COOKIE_NAME
from tests.helpers.pendo_test_support import insert_item


def test_subscription_preserves_elapsed_time_across_dst(client, db):
    """回拨时的两个同名时刻各自按实际时长导出，显式的结束时刻优先。"""
    db.update_user_settings("owner", {"timezone": "America/New_York"})
    session = create_web_session("owner", db=db)
    client.cookies.set(SESSION_COOKIE_NAME, session.session_id)
    issued = client.post(
        "/api/settings/calendar-subscription", headers={"X-CSRF-Token": session.csrf_token}
    )
    path = "/" + issued.json()["data"]["path"]
    for key, start, end in [
        ("fall-first", "2026-11-01T01:30:00-04:00", None),
        ("fall-second", "2026-11-01T01:30:00-05:00", None),
        ("spring", "2026-03-08T01:30:00-05:00", None),
        ("explicit", "2026-11-01T01:45:00-04:00", "2026-11-01T01:15:00-05:00"),
    ]:
        insert_item(db, "owner", "event", key, id=key, start_time=start, end_time=end)

    events = Calendar.from_ical(client.get(path).content).walk("VEVENT")
    assert {
        str(event["UID"]): (
            event.decoded("DTSTART").isoformat(),
            event.decoded("DTEND").isoformat(),
        )
        for event in events
    } == {
        "fall-first@pendo" : ("2026-11-01T05:30:00+00:00", "2026-11-01T06:30:00+00:00"),
        "fall-second@pendo": ("2026-11-01T06:30:00+00:00", "2026-11-01T07:30:00+00:00"),
        "spring@pendo"     : ("2026-03-08T06:30:00+00:00", "2026-03-08T07:30:00+00:00"),
        "explicit@pendo"   : ("2026-11-01T05:45:00+00:00", "2026-11-01T06:15:00+00:00"),
    }


def test_subscription_stops_showing_the_primary_account_after_unlink(client, db, monkeypatch):
    links = {"tg:2": "qq:1"}
    monkeypatch.setattr(
        deps, "_web_person", SimpleNamespace(resolve=lambda raw: links.get(raw, raw))
    )
    insert_item(
        db, "qq:1", "event", "private", id="private", start_time="2026-11-01T01:30:00+00:00"
    )
    session = create_web_session("tg:2", db=db)
    client.cookies.set(SESSION_COOKIE_NAME, session.session_id)
    issued = client.post(
        "/api/settings/calendar-subscription", headers={"X-CSRF-Token": session.csrf_token}
    )
    path = "/" + issued.json()["data"]["path"]
    assert len(Calendar.from_ical(client.get(path).content).walk("VEVENT")) == 1
    assert client.get("/api/settings").json()["data"]["calendar_subscription_active"] is True
    links.clear()
    assert Calendar.from_ical(client.get(path).content).walk("VEVENT") == []


def test_private_calendar_subscription_lifecycle(client, db):
    manage = "/api/settings/calendar-subscription"
    assert client.post(manage).status_code == 401
    session = create_web_session("owner", db=db)
    client.cookies.set(SESSION_COOKIE_NAME, session.session_id)
    headers = {"X-CSRF-Token": session.csrf_token}
    assert client.post(manage).status_code == 403
    assert client.get("/api/settings").json()["data"]["calendar_subscription_active"] is False
    issued = client.post(manage, headers=headers)
    assert issued.status_code == 200 and "no-store" in issued.headers["cache-control"]
    assert client.get("/api/settings").json()["data"]["calendar_subscription_active"] is True
    path   = "/" + issued.json()["data"]["path"]
    digest = (
        db.get_connection().execute("SELECT token_digest FROM calendar_subscriptions").fetchone()[0]
    )
    assert path.split("key=")[1] != digest
    client.cookies.clear()
    assert client.get("/api/calendar/pendo.ics").status_code == 404
    assert (
        client.get(
            "/api/settings", headers={"Authorization": "Bearer " + path.split("key=")[1]}
        ).status_code
        == 401
    )
    assert Calendar.from_ical(client.get(path).content).walk("VEVENT") == []

    title = "旧日程,含分号;和中文" * 12
    for key, owner, start, end, reminds in [
        ("old", "owner", "2001-01-01T09:00:00+08:00", None, ["2001-01-01T08:30:00+08:00"]),
        ("future", "owner", "2071-11-01T10:00:00Z", "2071-11-02T23:59:59+08:00", []),
        ("private", "other", "2026-01-01T12:00:00Z", None, []),
    ]:
        insert_item(
            db,
            owner,
            "event",
            title,
            id           = key,
            start_time   = start,
            end_time     = end,
            remind_times = reminds,
            location     = "A, B",
            notes        = "第一行\n第二行",
            content      = "正文",
        )
    response = client.get(path)
    assert response.headers["content-type"].startswith("text/calendar")
    assert all(len(line) <= 75 for line in response.content.split(b"\r\n"))
    cal = Calendar.from_ical(response.content)
    assert str(cal["X-WR-TIMEZONE"]) == "Asia/Shanghai"
    events = cal.walk("VEVENT")
    assert [str(event["UID"]) for event in events] == ["old@pendo", "future@pendo"]
    assert events[0].decoded("DTSTART") == datetime(2001, 1, 1, 1, tzinfo=UTC)
    assert events[0].decoded("DTEND") == datetime(2001, 1, 1, 2, tzinfo=UTC)
    alarms = events[0].walk("VALARM")
    assert len(alarms) == 1
    assert alarms[0].decoded("TRIGGER") == datetime(2001, 1, 1, 0, 30, tzinfo=UTC)
    assert events[1].decoded("DTEND") == datetime(2071, 11, 2, 15, 59, 59, tzinfo=UTC)
    assert str(events[0]["SUMMARY"]) == title
    assert str(events[0]["DESCRIPTION"]) == "正文\n第一行\n第二行"
    assert str(events[0]["LOCATION"]) == "A, B"
    assert db.update_item(
        "old", {"title": "改期", "start_time": "2031-05-01T10:00:00Z"}, owner_id="owner"
    )
    assert db.delete_item("future", owner_id="owner")
    (updated,) = Calendar.from_ical(client.get(path).content).walk("VEVENT")
    assert updated["UID"] == events[0]["UID"] and str(updated["SUMMARY"]) == "改期"
    assert updated.decoded("DTSTART") == datetime(2031, 5, 1, 10, tzinfo=UTC)

    for kind, role in [("multi_node", "multi_node_child"), ("recurring", "recurring_occurrence")]:
        db.create_event_collection(
            {"id": kind, "owner_id": "owner", "kind": kind, "title": "年会", "location": "大会堂"}
        )
        insert_item(
            db,
            "owner",
            "event",
            "开幕",
            id                    = role,
            start_time            = "2026-05-01T10:00:00Z",
            end_time              = "2026-05-03T12:00:00Z",
            event_role            = role,
            event_collection_id   = kind,
            event_collection_kind = kind,
            event_index           = 1,
            event_node_key        = "m01",
        )
    calendar = {
        str(event["UID"]): event
        for event in Calendar.from_ical(client.get(path).content).walk("VEVENT")
    }
    assert len(calendar) == 3
    node = calendar["multi_node_child@pendo"]
    assert str(node["SUMMARY"]) == "年会 · 开幕" and str(node["LOCATION"]) == "大会堂"
    assert node.decoded("DTEND") == datetime(2026, 5, 3, 12, tzinfo=UTC)
    assert str(calendar["recurring_occurrence@pendo"]["SUMMARY"]) == "开幕"

    client.cookies.set(SESSION_COOKIE_NAME, session.session_id)
    new_path = "/" + client.post(manage, headers=headers).json()["data"]["path"]
    assert client.get(path).status_code == 404
    assert client.get(new_path).status_code == 200
    assert client.delete(manage, headers=headers).status_code == 200
    assert client.get("/api/settings").json()["data"]["calendar_subscription_active"] is False
    assert client.get(new_path).status_code == 404
