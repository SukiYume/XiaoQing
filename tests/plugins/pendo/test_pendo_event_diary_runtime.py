"""日程批处理、日记、重复规则、集合标题和 Web 运行态。"""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from core.sdk.session import Session
from plugins.pendo.config import PendoConfig
from plugins.pendo.handlers.event import EventHandler
from tests.helpers.pendo_test_support import insert_item, pendo_context, reject_inserts


@pytest.mark.parametrize("kind", ["single", "recurring", "multi_node"])
@pytest.mark.parametrize("timezone_name", [None, "America/Los_Angeles"])
def test_chat_creation_and_display_follow_the_user_timezone(db, kind, timezone_name):
    """聊天里写的钟点按用户时区读，显示也按它；用户换了时区，显示和日期范围一起跟着换。"""
    from plugins.pendo.services.ai_parser import AIParser

    if timezone_name:
        db.update_user_settings("qq:1001", {"timezone": timezone_name})
    selected = timezone_name or "Asia/Shanghai"
    offset   = "-08:00" if timezone_name else "+08:00"
    # 提醒一条带偏移、一条是墙钟（规则解析和 AI 解析各给一种写法），都按用户时区算提前量
    reminders = [f"2030-01-02T08:00:00{offset}", "2030-01-02T08:30:00"]
    parsed    = {"title": "会议", "start_time": "2030-01-02T09:00:00", "remind_times": reminders}
    if kind == "recurring":
        parsed["rrule"] = "FREQ=DAILY;COUNT=2"
    elif kind == "multi_node":
        parsed["milestones"] = [
            {"name": "开始", "time": "2030-01-02T09:00:00"},
            {"name": "结束", "time": "2030-01-02T10:00:00"},
        ]
    handler = EventHandler(db, AIParser(db=db), SimpleNamespace())
    result = asyncio.run(handler.create_event("qq:1001", parsed, allow_conflict=True))
    assert result["status"] == "success"
    items = db.get_all_items("qq:1001", {"type": "event"})
    assert len(items) == (1 if kind == "single" else 2)
    first = min(items, key=lambda item: item.start_time)
    starts = sorted(
        datetime.fromisoformat(item.start_time).astimezone(ZoneInfo(selected)) for item in items
    )
    assert starts[0].isoformat() == f"2030-01-02T09:00:00{offset}"
    start = datetime.fromisoformat(first.start_time)
    leads = sorted((start - datetime.fromisoformat(value)).seconds for value in first.remind_times)
    assert leads == [0, 1800, 3600]
    assert "2030-01-02 09:00" in asyncio.run(handler.view_event("qq:1001", first.id))["message"]

    # 换到东京：同一时刻显示成东京的钟点，日期范围也按东京的日界取
    db.update_user_settings("qq:1001", {"timezone": "Asia/Tokyo"})
    shifted = "2030-01-03 02:00" if timezone_name else "2030-01-02 10:00"
    assert shifted in asyncio.run(handler.view_event("qq:1001", first.id))["message"]
    day = shifted[:10]
    assert first.id in [
        event.id
        for event in db.get_events_for_range("qq:1001", f"{day}T00:00:00", f"{day}T23:59:59")
    ]


async def _create_los_angeles_recurrence(db, owner_id: str, start: str, rule: str):
    db.update_user_settings(owner_id, {"timezone": "America/Los_Angeles"})
    handler = EventHandler(db, SimpleNamespace(), SimpleNamespace())
    return await handler.create_event(
        owner_id, {"title": "夏令时重复", "start_time": start, "rrule": rule}, allow_conflict=True
    )


@pytest.mark.parametrize("rule", ["FREQ=DAILY;COUNT=3", "FREQ=DAILY;UNTIL=20300311T160000Z"])
async def test_recurrence_keeps_local_hour_across_dst_and_accepts_utc_until(db, rule):
    owner_id = "u-recurrence-dst"
    zone     = ZoneInfo("America/Los_Angeles")

    result = await _create_los_angeles_recurrence(db, owner_id, "2030-03-09T09:00:00-08:00", rule)

    assert result["status"] == "success"
    events = db.get_all_items(owner_id, {"type": "event"})
    assert sorted(
        datetime.fromisoformat(event.start_time).astimezone(zone).isoformat() for event in events
    ) == [
        "2030-03-09T09:00:00-08:00",
        "2030-03-10T09:00:00-07:00",
        "2030-03-11T09:00:00-07:00",
    ]


@pytest.mark.parametrize("start", ["2030-03-09T02:30:00", "2030-11-02T01:30:00"])
async def test_recurrence_reports_dst_gap_and_fold(db, start):
    owner_id = "u-recurrence-dst-error"

    result = await _create_los_angeles_recurrence(db, owner_id, start, "FREQ=DAILY;COUNT=3")

    assert result["status"] == "error"
    assert "夏令时" in result["message"]
    assert db.get_all_items(owner_id, {"type": "event"}) == []


def test_event_collection_reminder_update_rolls_back_every_child(db):
    """系列提醒任一节点失败时，节点和集合头都不得部分提交。"""
    owner_id      = "u-reminder-atomic"
    collection_id = "reminder-atomic"
    child_ids     = ["reminder-atomic-m01", "reminder-atomic-m02"]
    old_rules     = [{"offset_seconds": 0}]
    new_rules     = [{"offset_seconds": 3600}, {"offset_seconds": 0}]
    db.create_event_collection(
        {
            "id"            : collection_id,
            "owner_id"      : owner_id,
            "kind"          : "multi_node",
            "title"         : "原子提醒",
            "reminder_rules": old_rules,
        }
    )
    for index, child_id in enumerate(child_ids, 1):
        start_time = f"2030-01-0{index}T10:00:00"
        insert_item(
            db,
            owner_id,
            "event",
            f"节点 {index}",
            id                    = child_id,
            start_time            = start_time,
            remind_times          = [start_time],
            reminder_rules        = old_rules,
            event_role            = "multi_node_child",
            event_collection_id   = collection_id,
            event_collection_kind = "multi_node",
        )

    reject_inserts(db, "reminder_logs", "注入系列提醒失败", item_id=child_ids[1])
    updates = {
        child_id: ([f"2030-01-0{index}T01:00:00+00:00"], new_rules)
        for index, child_id in enumerate(child_ids, 1)
    }
    with pytest.raises(sqlite3.IntegrityError, match="注入系列提醒失败"):
        db.update_event_collection(
            collection_id, {"reminder_rules": new_rules}, owner_id, child_updates=updates
        )

    for index, child_id in enumerate(child_ids, 1):
        child = db.get_item(child_id, owner_id)
        assert child.remind_times == [f"2030-01-0{index}T02:00:00+00:00"]
        assert child.reminder_rules == old_rules
    assert db.get_event_collection(collection_id, owner_id)["reminder_rules"] == old_rules


def test_delete_last_multi_node_child_and_undo_restores_whole_family(db):
    owner_id      = "u-last-child"
    collection_id = "last-child-collection"
    child_id      = "last-child-event"
    db.create_event_collection(
        {"id": collection_id, "owner_id": owner_id, "kind": "multi_node", "title": "只有一个节点"}
    )
    insert_item(
        db,
        owner_id,
        "event",
        "唯一节点",
        id                    = child_id,
        start_time            = "2030-01-01T09:00:00",
        event_role            = "multi_node_child",
        event_collection_id   = collection_id,
        event_collection_kind = "multi_node",
    )

    assert db.delete_event_instance(child_id, owner_id) == ("唯一节点", True)
    assert db.get_event_collection(collection_id, owner_id) is None
    assert db.get_item(child_id, owner_id) is None

    restored = db.undo_delete(owner_id)
    assert restored["status"] == "success"
    assert restored["collection_id"] == collection_id
    assert db.get_event_collection(collection_id, owner_id)["title"] == "只有一个节点"
    assert db.get_item(child_id, owner_id).title == "唯一节点"


def test_event_range_uses_user_timezone_and_two_day_offset_prefilter(db):
    owner_id = "u-offset-range"
    db.update_user_settings(owner_id, {"timezone": "Etc/GMT+12"})
    insert_item(
        db,
        owner_id,
        "event",
        "跨 26 小时时区",
        id         = "extreme-offset-event",
        start_time = "2030-01-03T00:30:00+14:00",  # 在 UTC-12 仍是 1 月 1 日 22:30
    )
    insert_item(
        db,
        owner_id,
        "event",
        "跨午夜日程",
        id         = "spanning-event",
        start_time = "2030-01-01T23:30:00-12:00",
        end_time   = "2030-01-02T01:00:00-12:00",
    )

    first_day  = db.get_events_for_range(owner_id, "2030-01-01T00:00:00", "2030-01-01T23:59:59")
    second_day = db.get_events_for_range(owner_id, "2030-01-02T00:00:00", "2030-01-02T23:59:59")

    assert "extreme-offset-event" in [event.id for event in first_day]
    assert "spanning-event" in [event.id for event in second_day]


async def test_far_future_event_reminder_is_listed_and_unreadable_time_is_rejected(db):
    owner_id = "u-far-reminder"
    with pytest.raises(ValueError, match="Invalid remind_times"):
        insert_item(
            db,
            owner_id,
            "event",
            "损坏提醒必须被写入端拒绝",
            id           = "rejected-corrupt-reminder",
            start_time   = "2030-12-31T10:00:00+08:00",
            remind_times = ["损坏时间"],
        )
    insert_item(
        db,
        owner_id,
        "event",
        "很久以后的日程",
        id             = "far-reminder-event",
        start_time     = "2030-12-31T10:00:00+08:00",
        remind_times   = ["2030-01-01T09:00:00+08:00"],
        reminder_rules = [{"offset_seconds": 0}],
    )
    handler = EventHandler(db, SimpleNamespace(), SimpleNamespace())

    listed    = await handler.list_reminders(owner_id, "2030-01-01")
    confirmed = await handler.confirm_event_reminders(owner_id, "far-reminder-event all")

    assert listed["status"] == "success"
    assert "很久以后的日程" in listed["message"]
    assert confirmed["status"] == "success"
    assert "已确认 1 个提醒" in confirmed["message"]


async def test_diary_relative_dates_and_today_range_use_user_clock(monkeypatch, db):
    from plugins.pendo.handlers.diary import DiaryHandler
    from plugins.pendo.utils import time_utils

    class _FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            # 2030-01-01T00:30 在 UTC-12 的墙钟，此刻服务器所在的 UTC 已是 12:30。
            instant = datetime(2030, 1, 1, 12, 30, tzinfo=ZoneInfo("UTC"))
            return instant if tz is None else instant.astimezone(tz)

    monkeypatch.setattr(time_utils, "datetime", _FrozenDateTime)
    db.update_user_settings("u-diary-clock", {"timezone": "Etc/GMT+12"})
    handler = DiaryHandler(db)
    created = await handler.add_diary("u-diary-clock", "今天 时区边界日记 mood:calm score:5")
    insert_item(
        db,
        "u-diary-clock",
        "diary",
        "本机日期日记",
        id         = "server-day-diary",
        content    = "不应出现在用户今天",
        diary_date = "2026-07-14",
        entry_time = "2026-07-14T10:00:00",
    )

    listed       = await handler.list_diaries("u-diary-clock", "today")
    invalid_mood = await handler.list_diaries("u-diary-clock", "today mood:not-a-mood")

    saved = db.get_item(created["item_id"], "u-diary-clock")
    assert created["status"] == "success"
    assert saved.diary_date == "2030-01-01"
    assert saved.entry_time == "2030-01-01T12:30:00+00:00"
    assert "时区边界日记" in listed["message"]
    assert "不应出现在用户今天" not in listed["message"]
    assert invalid_mood["status"] == "error"
    assert "Invalid diary mood" in invalid_mood["message"]


async def test_diary_template_session_uses_scoped_user_identity(db):
    from plugins.pendo.handlers.diary import DiaryHandler

    result = await DiaryHandler(db).handle_session_message(
        "u-scoped",
        "完成代码整理",
        pendo_context(),
        Session(
            1,
            None,
            "pendo",
            data={
                "owner_id"   : "u-spoofed",
                "template_id": "summary",
                "diary_date" : "2030-01-01",
                "group_id"   : 987,
                "prompts"    : ["今天做了什么？"],
                "answers"    : [],
                "step"       : 0,
            },
        ),
    )

    assert result["status"] == "success"
    saved = db.get_items("u-scoped", filters={"type": "diary"})
    assert len(saved) == 1
    assert saved[0].diary_date == "2030-01-01"
    assert "完成代码整理" in saved[0].content
    assert db.get_items("u-spoofed", filters={"type": "diary"}) == []


@pytest.mark.parametrize(
    "wall,expected",
    [
        ("2030-03-10 02:30", None),
        ("2030-11-03 01:30", None),
        ("2030-03-10 03:30", "2030-03-10T03:30:00-04:00"),
    ],
)
def test_event_wall_time_resolves_only_unambiguous_instants(wall, expected):
    from plugins.pendo.utils.time_utils import resolve_wall_time

    local = datetime.fromisoformat(wall)
    zone  = ZoneInfo("America/New_York")
    if expected is None:
        with pytest.raises(ValueError):
            resolve_wall_time(local, "start_time", zone)
    else:
        assert resolve_wall_time(local, "start_time", zone).isoformat() == expected


async def test_rrule_generation_stops_iterating_at_the_configured_bound(db):
    """无界重复规则只生成配置上限内的实例。"""

    owner_id = "u-rrule-bound"
    handler  = EventHandler(db, SimpleNamespace(), SimpleNamespace())

    result = await handler.create_event(
        owner_id,
        {"title": "无界重复", "start_time": "2030-01-02T09:00:00", "rrule": "FREQ=DAILY"},
        allow_conflict=True,
    )

    assert result["status"] == "success"
    assert len(db.get_all_items(owner_id, {"type": "event"})) == PendoConfig.EVENT_MAX_RRULE_COUNT


async def test_event_and_reminder_lists_show_the_matching_collection_titles(db):
    owner = "u-event-range"
    for day, title in ((1, "项目甲"), (2, "项目乙"), (3, "项目丙")):
        when       = f"2030-01-{day:02}T02:00:00+00:00"
        collection = db.create_event_collection(
            {"owner_id": owner, "kind": "multi_node", "title": title, "start_time": when}
        )
        insert_item(
            db,
            owner,
            "event",
            "检查点",
            event_collection_id   = collection,
            event_role            = "multi_node_child",
            event_collection_kind = "multi_node",
            event_index           = 1,
            start_time            = when,
            remind_times          = [when],
        )
    handler = EventHandler(db, SimpleNamespace(), SimpleNamespace())
    for listing in (handler.list_events, handler.list_reminders):
        result = await listing(owner, "2030-01-01..2030-01-02")
        assert result["status"] == "success"
        assert "项目甲" in result["message"] and "项目乙" in result["message"]
        assert "项目丙" not in result["message"]
