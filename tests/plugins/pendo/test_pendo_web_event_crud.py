"""Pendo Web 日程校验和提醒。"""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from plugins.pendo.utils.validators import normalize_event_fields
from plugins.pendo.web.api import items as items_api
from plugins.pendo.web.api.items import ItemCreate, create_item
from tests.helpers.pendo_test_support import seed_sent_reminder


def test_nonexistent_local_event_time_returns_validation_error_for_create_and_edit(db):
    db.update_user_settings("dst-owner", {"timezone": "America/Los_Angeles"})
    with pytest.raises(HTTPException) as caught:
        create_item(
            ItemCreate(type="event", title="不存在时间", start_time="2030-03-10T02:30:00"),
            "dst-owner",
            db,
        )
    assert caught.value.status_code == 422
    assert db.get_all_items("dst-owner", {"type": "event"}) == []
    created = create_item(
        ItemCreate(type="event", title="正常", start_time="2030-03-10T09:00:00"), "dst-owner", db
    )
    item_id = created["data"]["id"]
    with pytest.raises(HTTPException) as caught:
        items_api.update_item(
            item_id, items_api.ItemUpdate(start_time="2030-03-10T02:30:00"), "dst-owner", db
        )
    assert caught.value.status_code == 422
    assert db.get_item(item_id, "dst-owner").version == 0


def test_event_validation_rejects_invalid_merged_update_values():
    existing = normalize_event_fields(
        {
            "title"       : "好事件",
            "category"    : "会议",
            "start_time"  : "2026-03-26T10:00:00",
            "end_time"    : "2026-03-26T11:00:00",
            "remind_times": ["2026-03-26T09:00:00"],
        },
        partial=False,
    )

    merged = dict(existing)
    merged.update({"end_time": "2026-03-26T08:00:00"})

    with pytest.raises(ValueError, match="end_time"):
        normalize_event_fields(merged, partial=False)


def test_item_create_event_accepts_reminder_rules_and_builds_cache(db):
    owner_id = "u-event-rules-create"

    body = items_api.ItemCreate(
        type           = "event",
        title          = "规则提醒",
        category       = "会议",
        start_time     = "2030-01-02T09:00:00",
        reminder_rules = [{"offset_seconds": 3600}, {"offset_seconds": 0}],
    )

    result = items_api.create_item(body=body, owner_id=owner_id, db=db)

    assert result["ok"] is True
    event = db.get_item(result["data"]["id"], owner_id=owner_id)
    assert event.reminder_rules == [
        {"offset_seconds": 3600},
        {"offset_seconds": 0},
    ]
    assert event.remind_times == [
        "2030-01-02T00:00:00+00:00",
        "2030-01-02T01:00:00+00:00",
    ]


def test_item_update_event_explicit_times_replace_existing_rules(db):
    owner_id = "u-event-rules-update"

    db.insert_item(
        normalize_event_fields(
            {
                "id"            : "ev-rules",
                "owner_id"      : owner_id,
                "type"          : "event",
                "title"         : "移动时间",
                "category"      : "会议",
                "start_time"    : "2030-01-02T09:00:00",
                "reminder_rules": [{"offset_seconds": 3600}, {"offset_seconds": 0}],
            },
            partial=False,
        )
    )

    body = items_api.ItemUpdate(
        start_time   = "2030-01-03T10:00:00",
        remind_times = ["2030-01-02T08:00:00", "2030-01-02T09:00:00"],
    )

    result = items_api.update_item("ev-rules", body=body, owner_id=owner_id, db=db)

    assert result["ok"] is True
    event = db.get_item("ev-rules", owner_id=owner_id)
    assert event.reminder_rules == [
        {"offset_seconds": 93600},
        {"offset_seconds": 90000},
        {"offset_seconds": 0},
    ]
    assert event.remind_times == [
        "2030-01-02T00:00:00+00:00",
        "2030-01-02T01:00:00+00:00",
        "2030-01-03T02:00:00+00:00",
    ]


def test_item_update_event_start_time_preserves_duration_when_end_time_omitted(db):
    owner_id = "u-event-duration-update"

    db.insert_item(
        normalize_event_fields(
            {
                "id"            : "ev-duration",
                "owner_id"      : owner_id,
                "type"          : "event",
                "title"         : "移动含结束时间事件",
                "category"      : "会议",
                "start_time"    : "2030-01-02T09:00:00",
                "end_time"      : "2030-01-02T11:30:00",
                "reminder_rules": [{"offset_seconds": 3600}, {"offset_seconds": 0}],
            },
            partial=False,
        )
    )

    body = items_api.ItemUpdate(start_time="2030-01-03T10:00:00")

    result = items_api.update_item("ev-duration", body=body, owner_id=owner_id, db=db)

    assert result["ok"] is True
    event = db.get_item("ev-duration", owner_id=owner_id)
    assert event.start_time == "2030-01-03T02:00:00+00:00"
    assert event.end_time == "2030-01-03T04:30:00+00:00"
    assert event.remind_times == [
        "2030-01-03T01:00:00+00:00",
        "2030-01-03T02:00:00+00:00",
    ]


def test_event_reminder_log_sync_preserves_sent_history_but_excludes_removed_reminders_from_repeat_queue(
    db,
):
    owner_id = "u-event-sync"

    db.insert_item(
        {
            "id"          : "ev1",
            "owner_id"    : owner_id,
            "type"        : "event",
            "title"       : "提醒同步",
            "category"    : "会议",
            "start_time"  : "2026-03-26T10:00:00",
            "end_time"    : "2026-03-26T11:00:00",
            "remind_times": ["2026-03-26T09:00:00", "2026-03-26T09:30:00"],
        }
    )
    seed_sent_reminder(db, "ev1", "2026-03-26T01:00:00+00:00")
    seed_sent_reminder(db, "ev1", "2026-03-26T01:30:00+00:00")

    db.update_item("ev1", {"remind_times": ["2026-03-26T09:30:00"]}, owner_id=owner_id)

    logs   = db.get_reminder_logs("ev1")
    queued = db.get_unconfirmed_sent_reminders()
    assert [row["remind_time"] for row in logs] == [
        "2026-03-26T01:00:00+00:00",
        "2026-03-26T01:30:00+00:00",
    ]
    assert [row["remind_time"] for row in queued] == ["2026-03-26T01:30:00+00:00"]

    assert db.delete_item("ev1", owner_id=owner_id) is True
    assert len(db.get_reminder_logs("ev1")) == 2
    assert db.get_unconfirmed_sent_reminders() == []


def test_event_create_uses_owner_timezone(db):
    db.update_user_settings("u", {"timezone": "America/Los_Angeles"})
    create_item(
        ItemCreate(type="event", title="morning", start_time="2030-01-01T10:00:00"), "u", db
    )
    event = db.get_items("u")[0]
    assert event.timezone == "America/Los_Angeles"
    assert event.start_time == "2030-01-01T18:00:00+00:00"
