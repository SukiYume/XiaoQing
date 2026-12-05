"""Overview, detail and collection API behaviour of the Pendo web events page."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from plugins.pendo.models.item import EventItem
from plugins.pendo.services.db import Database
from plugins.pendo.utils.identifiers import is_canonical_internal_id
from plugins.pendo.web.analytics.event_schedule import build_event_schedule, event_kind
from plugins.pendo.web.analytics.events_overview import build_event_detail, build_events_overview
from tests.helpers.pendo_test_support import seed_sent_reminder
from tests.helpers.sqlite_test_support import trace_sql_statements


def test_build_events_overview_supports_multi_node_recurring_and_reminder_filters(db):
    owner_id = "u-events"

    db.insert_item(
        {
            "id"          : "ev1",
            "owner_id"    : owner_id,
            "type"        : "event",
            "title"       : "产品评审",
            "category"    : "会议",
            "start_time"  : "2026-03-10T09:00:00",
            "end_time"    : "2026-03-10T10:00:00",
            "location"    : "A1",
            "remind_times": ["2026-03-10T08:00:00", "2026-03-10T09:00:00"],
        }
    )
    db.create_event_collection(
        {
            "id"        : "ev2col",
            "owner_id"  : owner_id,
            "kind"      : "multi_node",
            "title"     : "发布准备",
            "content"   : "",
            "category"  : "项目",
            "location"  : "",
            "notes"     : "跨三天推进",
            "start_time": "2026-03-12T09:00:00",
            "end_time"  : "2026-03-14T20:00:00",
        }
    )
    db.insert_item(
        {
            "id"                   : "ev2col_m01",
            "owner_id"             : owner_id,
            "type"                 : "event",
            "title"                : "提审",
            "category"             : "项目",
            "start_time"           : "2026-03-13T18:00:00",
            "remind_times"         : ["2026-03-13T17:00:00"],
            "notes"                : "节点备注",
            "event_role"           : "multi_node_child",
            "event_collection_id"  : "ev2col",
            "event_collection_kind": "multi_node",
            "event_index"          : 1,
            "event_node_key"       : "m01",
        }
    )
    db.create_event_collection(
        {
            "id"        : "series",
            "owner_id"  : owner_id,
            "kind"      : "recurring",
            "title"     : "周会",
            "content"   : "",
            "category"  : "会议",
            "rrule"     : "FREQ=WEEKLY",
            "start_time": "2026-03-18T10:00:00",
            "end_time"  : "2026-03-18T11:00:00",
        }
    )
    db.insert_item(
        {
            "id"                   : "series_20260318",
            "owner_id"             : owner_id,
            "type"                 : "event",
            "title"                : "周会",
            "category"             : "会议",
            "start_time"           : "2026-03-18T10:00:00",
            "end_time"             : "2026-03-18T11:00:00",
            "remind_times"         : ["2026-03-18T09:30:00"],
            "event_role"           : "recurring_occurrence",
            "event_collection_id"  : "series",
            "event_collection_kind": "recurring",
            "event_index"          : 1,
            "event_node_key"       : "20260318",
        }
    )

    seed_sent_reminder(db, "ev1", "2026-03-10T00:00:00+00:00")
    db.confirm_reminder("ev1", remind_time="2026-03-10T00:00:00+00:00")
    seed_sent_reminder(db, "ev2col_m01", "2026-03-13T09:00:00+00:00")

    result = build_events_overview(
        db         = db,
        owner_id   = owner_id,
        start_date = "2026-03-01",
        end_date   = "2026-03-31",
    )

    assert result["summary"]["event_count"] == 3
    assert result["summary"]["multi_node_count"] == 1
    assert result["summary"]["reminder_count"] == 4
    assert result["calendar_days"]["2026-03-11"]["has_events"] is False
    assert result["calendar_days"]["2026-03-12"]["has_events"] is False
    assert result["calendar_days"]["2026-03-13"]["has_events"] is True
    assert result["calendar_days"]["2026-03-13"]["items"][0]["label"] == "提审"
    assert any(day["date"] == "2026-03-10" for day in result["timeline_days"])

    sent_only = build_events_overview(
        db         = db,
        owner_id   = owner_id,
        start_date = "2026-03-01",
        end_date   = "2026-03-31",
        reminder   = "sent",
    )
    assert sent_only["summary"]["event_count"] == 1
    assert sent_only["events"][0]["id"] == "ev2col_m01"

    meeting_only = build_events_overview(
        db         = db,
        owner_id   = owner_id,
        start_date = "2026-03-01",
        end_date   = "2026-03-31",
        category   = "会议",
        kind       = "recurring",
    )
    assert meeting_only["summary"]["event_count"] == 1
    assert meeting_only["events"][0]["id"] == "series_20260318"


def test_build_events_overview_includes_each_day_for_multi_day_events(db):
    owner_id = "u-events-multiday"

    db.insert_item(
        {
            "id"        : "ev_multiday",
            "owner_id"  : owner_id,
            "type"      : "event",
            "title"     : "跨天出差",
            "category"  : "工作",
            "start_time": "2026-03-10T22:00:00",
            "end_time"  : "2026-03-12T03:00:00",
        }
    )

    result = build_events_overview(
        db         = db,
        owner_id   = owner_id,
        start_date = "2026-03-10",
        end_date   = "2026-03-12",
    )

    assert result["calendar_days"]["2026-03-11"]["has_events"] is True
    assert [row["date"] for row in result["timeline_days"]] == [
        "2026-03-10",
        "2026-03-11",
        "2026-03-12",
    ]
    assert result["timeline_days"][1]["items"][0]["time_label"] == "跨天"
    assert result["timeline_days"][2]["items"][0]["time_label"] == "至 03:00"


def test_build_event_detail_includes_reminder_logs_and_related_instances(db):
    owner_id = "u-event-detail"

    db.create_event_collection(
        {
            "id"        : "series",
            "owner_id"  : owner_id,
            "kind"      : "recurring",
            "title"     : "周会",
            "content"   : "",
            "category"  : "会议",
            "rrule"     : "FREQ=WEEKLY",
            "start_time": "2026-03-18T10:00:00",
            "end_time"  : "2026-03-25T11:00:00",
        }
    )
    db.insert_item(
        {
            "id"                   : "series_20260318",
            "owner_id"             : owner_id,
            "type"                 : "event",
            "title"                : "周会",
            "category"             : "会议",
            "start_time"           : "2026-03-18T10:00:00",
            "end_time"             : "2026-03-18T11:00:00",
            "remind_times"         : ["2026-03-18T09:30:00"],
            "event_role"           : "recurring_occurrence",
            "event_collection_id"  : "series",
            "event_collection_kind": "recurring",
            "event_index"          : 1,
            "event_node_key"       : "20260318",
        }
    )
    db.insert_item(
        {
            "id"                   : "series_20260325",
            "owner_id"             : owner_id,
            "type"                 : "event",
            "title"                : "周会",
            "category"             : "会议",
            "start_time"           : "2026-03-25T10:00:00",
            "end_time"             : "2026-03-25T11:00:00",
            "remind_times"         : ["2026-03-25T09:30:00"],
            "event_role"           : "recurring_occurrence",
            "event_collection_id"  : "series",
            "event_collection_kind": "recurring",
            "event_index"          : 2,
            "event_node_key"       : "20260325",
        }
    )
    seed_sent_reminder(db, "series_20260318", "2026-03-18T01:30:00+00:00")

    detail = build_event_detail(db=db, owner_id=owner_id, event_id="series_20260318")

    assert detail is not None
    assert detail["event"]["kind"] == "recurring"
    assert detail["event"]["reminders"][0]["status"] == "sent"
    assert len(detail["related_instances"]) == 1
    assert detail["related_instances"][0]["id"] == "series_20260325"


def test_build_event_detail_preserves_multi_node_leaf_notes(db):
    owner_id = "u-event-milestone-notes"

    db.create_event_collection(
        {
            "id"        : "milestone-detail",
            "owner_id"  : owner_id,
            "kind"      : "multi_node",
            "title"     : "线下会议",
            "content"   : "",
            "category"  : "会议",
            "notes"     : "全局备注",
            "start_time": "2026-04-22T12:43:00",
            "end_time"  : "2026-04-26T12:00:00",
        }
    )
    db.insert_item(
        {
            "id"                   : "milestone-detail_m01",
            "owner_id"             : owner_id,
            "type"                 : "event",
            "title"                : "会议开始",
            "category"             : "会议",
            "start_time"           : "2026-04-22T12:43:00",
            "notes"                : "北京南 G823，7车5F 坐",
            "remind_times"         : ["2026-04-21T12:43:00", "2026-04-25T12:00:00"],
            "event_role"           : "multi_node_child",
            "event_collection_id"  : "milestone-detail",
            "event_collection_kind": "multi_node",
            "event_index"          : 1,
            "event_node_key"       : "m01",
        }
    )

    detail = build_event_detail(db=db, owner_id=owner_id, event_id="milestone-detail_m01")

    assert detail is not None
    assert detail["event"]["notes"] == "北京南 G823，7车5F 坐"
    assert detail["event"]["collection"]["notes"] == "全局备注"


def test_events_overview_and_detail_return_collection_context_for_leaf_events(db):
    owner_id = "u-web-event-graph"

    collection_id = db.create_event_collection(
        {
            "id"        : "colgraph",
            "owner_id"  : owner_id,
            "kind"      : "multi_node",
            "title"     : "发布项目",
            "category"  : "项目",
            "start_time": "2030-05-01T10:00:00",
            "end_time"  : "2030-05-02T18:00:00",
        }
    )
    db.insert_item(
        {
            "id"                   : "colgraph_m01",
            "owner_id"             : owner_id,
            "type"                 : "event",
            "title"                : "提审",
            "category"             : "项目",
            "start_time"           : "2030-05-01T10:00:00",
            "reminder_rules"       : [{"offset_seconds": 0}],
            "remind_times"         : ["2030-05-01T10:00:00"],
            "event_role"           : "multi_node_child",
            "event_collection_id"  : collection_id,
            "event_collection_kind": "multi_node",
            "event_index"          : 1,
        }
    )
    db.insert_item(
        {
            "id"                   : "colgraph_m02",
            "owner_id"             : owner_id,
            "type"                 : "event",
            "title"                : "上线",
            "category"             : "项目",
            "start_time"           : "2030-05-02T18:00:00",
            "reminder_rules"       : [{"offset_seconds": 0}],
            "remind_times"         : ["2030-05-02T18:00:00"],
            "event_role"           : "multi_node_child",
            "event_collection_id"  : collection_id,
            "event_collection_kind": "multi_node",
            "event_index"          : 2,
        }
    )

    overview = build_events_overview(
        db         = db,
        owner_id   = owner_id,
        start_date = "2030-05-01",
        end_date   = "2030-05-31",
    )

    assert overview["summary"]["event_count"] == 2
    assert overview["summary"]["multi_node_count"] == 2
    assert overview["events"][0]["collection"]["title"] == "发布项目"
    assert overview["events"][0]["kind"] == "multi_node"
    assert overview["timeline_days"][0]["items"][0]["event_id"] == "colgraph_m01"

    detail = build_event_detail(db=db, owner_id=owner_id, event_id="colgraph_m01")
    assert detail is not None
    assert detail["event"]["collection"]["id"] == collection_id
    assert detail["related_instances"][0]["id"] == "colgraph_m02"

    collection_detail = build_event_detail(db=db, owner_id=owner_id, event_id=collection_id)
    assert collection_detail is not None
    assert collection_detail["collection"]["id"] == collection_id
    assert [child["id"] for child in collection_detail["children"]] == [
        "colgraph_m01",
        "colgraph_m02",
    ]


def test_events_collection_api_creates_updates_and_deletes_graph(db):
    owner_id = "u-web-event-graph-api"
    from plugins.pendo.web.api import events as events_api

    created = events_api.create_event_collection(
        body=events_api.EventCollectionCreate(
            title          = "发布项目",
            category       = "项目",
            location       = "线上",
            reminder_rules = [{"offset_seconds": 3600}, {"offset_seconds": 0}],
            children       = [
                events_api.EventCollectionChildCreate(
                    title      = "提审",
                    start_time = "2030-05-01T10:00:00",
                ),
                events_api.EventCollectionChildCreate(
                    title      = "上线",
                    start_time = "2030-05-02T18:00:00",
                ),
            ],
        ),
        owner_id = owner_id,
        db       = db,
    )

    collection_id = created["data"]["id"]
    child_ids     = created["data"]["child_ids"]
    assert is_canonical_internal_id(collection_id)
    assert created["data"]["display_id"] == collection_id[:8]
    assert len(set(child_ids)) == 2
    assert all(is_canonical_internal_id(child_id) for child_id in child_ids)
    assert created["data"]["child_display_ids"] == [child_id[:8] for child_id in child_ids]
    assert db.get_item(child_ids[0], owner_id).remind_times == [
        "2030-05-01T01:00:00+00:00",
        "2030-05-01T02:00:00+00:00",
    ]

    detail = events_api.get_collection_detail(collection_id, owner_id=owner_id, db=db)
    assert detail["data"]["collection"]["title"] == "发布项目"
    assert [child["id"] for child in detail["data"]["children"]] == child_ids

    updated = events_api.update_collection(
        collection_id,
        body=events_api.EventCollectionUpdate(title="发布项目 v2"),
        owner_id = owner_id,
        db       = db,
    )
    assert updated["ok"] is True
    assert db.get_event_collection(collection_id, owner_id)["title"] == "发布项目 v2"

    deleted = events_api.delete_collection(collection_id, owner_id=owner_id, db=db)
    assert deleted["ok"] is True
    assert db.get_event_collection(collection_id, owner_id) is None
    assert db.get_item(child_ids[0], owner_id) is None
    assert db.get_item(child_ids[1], owner_id) is None


def test_events_collection_api_rejects_invalid_child_without_partial_writes(db):
    owner_id = "u-web-event-graph-invalid-child"
    from plugins.pendo.web.api import events as events_api

    with pytest.raises(events_api.HTTPException) as exc_info:
        events_api.create_event_collection(
            body=events_api.EventCollectionCreate(
                title    = "发布项目",
                children = [
                    events_api.EventCollectionChildCreate(
                        title      = "提审",
                        start_time = "2030-05-01T10:00:00",
                    ),
                    events_api.EventCollectionChildCreate(
                        title      = "上线",
                        start_time = "not-a-date",
                    ),
                ],
            ),
            owner_id = owner_id,
            db       = db,
        )

    assert exc_info.value.status_code == 422
    assert "Invalid start_time" in exc_info.value.detail
    assert (
        db.get_connection()
        .execute(
            "SELECT COUNT(*) FROM event_collections WHERE owner_id = ?",
            (owner_id,),
        )
        .fetchone()[0]
        == 0
    )
    assert (
        db.get_connection()
        .execute(
            "SELECT COUNT(*) FROM items WHERE owner_id = ?",
            (owner_id,),
        )
        .fetchone()[0]
        == 0
    )


def test_events_collection_update_rejects_invalid_reminder_rules(db):
    owner_id = "u-web-event-graph-invalid-rules"
    from plugins.pendo.web.api import events as events_api

    created = events_api.create_event_collection(
        body=events_api.EventCollectionCreate(
            title    = "发布项目",
            children = [
                events_api.EventCollectionChildCreate(
                    title      = "提审",
                    start_time = "2030-05-01T10:00:00",
                ),
                events_api.EventCollectionChildCreate(
                    title      = "上线",
                    start_time = "2030-05-02T18:00:00",
                ),
            ],
        ),
        owner_id = owner_id,
        db       = db,
    )

    with pytest.raises(events_api.HTTPException) as exc_info:
        events_api.update_collection(
            created["data"]["id"],
            body=events_api.EventCollectionUpdate(
                reminder_rules=[{"offset_seconds": -120}],
            ),
            owner_id = owner_id,
            db       = db,
        )

    assert exc_info.value.status_code == 422
    assert "offset_seconds" in exc_info.value.detail


def test_build_events_overview_batches_reminder_log_reads(db):
    owner_id = "u-events-batch"

    for event_id, start_time in [
        ("batch_ev1", "2026-03-10T09:00:00"),
        ("batch_ev2", "2026-03-11T09:00:00"),
        ("batch_ev3", "2026-03-12T09:00:00"),
    ]:
        end_time = start_time.replace("09:00:00", "10:00:00")
        db.insert_item(
            {
                "id"          : event_id,
                "owner_id"    : owner_id,
                "type"        : "event",
                "title"       : event_id,
                "category"    : "会议",
                "start_time"  : start_time,
                "end_time"    : end_time,
                "remind_times": [start_time.replace("09:00:00", "08:00:00")],
            }
        )

    seed_sent_reminder(db, "batch_ev1", db.get_item("batch_ev1", owner_id).remind_times[0])
    seed_sent_reminder(db, "batch_ev2", db.get_item("batch_ev2", owner_id).remind_times[0])

    with trace_sql_statements(db.get_connection()) as statements:
        result = build_events_overview(
            db         = db,
            owner_id   = owner_id,
            start_date = "2026-03-01",
            end_date   = "2026-03-31",
        )

    log_reads = [sql for sql in statements if "FROM reminder_logs" in sql]
    assert len(log_reads) == 1
    assert all(event_id in log_reads[0] for event_id in ("batch_ev1", "batch_ev2", "batch_ev3"))
    assert result["summary"]["event_count"] == 3
    assert result["summary"]["reminder_count"] == 3


def test_build_events_overview_counts_only_visible_nodes_and_in_range_reminders(db):
    owner_id = "u-events-visible"

    db.create_event_collection(
        {
            "id"        : "visible_nodes",
            "owner_id"  : owner_id,
            "kind"      : "multi_node",
            "title"     : "五月节点",
            "content"   : "",
            "category"  : "项目",
            "start_time": "2026-04-29T09:00:00",
            "end_time"  : "2026-05-20T10:00:00",
        }
    )
    db.insert_item(
        {
            "id"                   : "visible_nodes_m01",
            "owner_id"             : owner_id,
            "type"                 : "event",
            "title"                : "前置",
            "category"             : "项目",
            "start_time"           : "2026-04-29T09:00:00",
            "remind_times"         : ["2026-05-01T08:00:00"],
            "event_role"           : "multi_node_child",
            "event_collection_id"  : "visible_nodes",
            "event_collection_kind": "multi_node",
            "event_index"          : 1,
            "event_node_key"       : "m01",
        }
    )
    db.insert_item(
        {
            "id"          : "visible_nodes_m02",
            "owner_id"    : owner_id,
            "type"        : "event",
            "title"       : "发布",
            "category"    : "项目",
            "start_time"  : "2026-05-20T10:00:00",
            "remind_times": [
                "2026-04-29T08:00:00",
                "2026-05-20T09:00:00",
            ],
            "event_role"           : "multi_node_child",
            "event_collection_id"  : "visible_nodes",
            "event_collection_kind": "multi_node",
            "event_index"          : 2,
            "event_node_key"       : "m02",
        }
    )

    result = build_events_overview(
        db         = db,
        owner_id   = owner_id,
        start_date = "2026-05-01",
        end_date   = "2026-05-31",
    )

    assert result["summary"]["event_count"] == 1
    assert result["summary"]["multi_node_count"] == 1
    assert result["summary"]["reminder_count"] == 1
    assert result["calendar_days"]["2026-05-20"]["count"] == 1
    assert result["events"][0]["id"] == "visible_nodes_m02"


def test_build_events_overview_accepts_offset_aware_imported_events(db):
    owner_id = "u-events-offset"

    db.insert_item(
        {
            "id"          : "aware_event",
            "owner_id"    : owner_id,
            "type"        : "event",
            "title"       : "带时区的导入日程",
            "category"    : "导入",
            "start_time"  : "2026-01-21T22:27:00+08:00",
            "end_time"    : "2026-01-21T23:00:00+08:00",
            "timezone"    : "Asia/Shanghai",
            "remind_times": ["2026-01-21T22:27:00+08:00"],
            "created_at"  : "2026-01-21T22:27:00+08:00",
            "updated_at"  : "2026-01-21T22:27:00+08:00",
        }
    )

    result = build_events_overview(
        db         = db,
        owner_id   = owner_id,
        start_date = "2026-01-01",
        end_date   = "2026-01-31",
    )

    assert result["summary"]["event_count"] == 1
    assert result["events"][0]["id"] == "aware_event"
    assert result["calendar_days"]["2026-01-21"]["has_events"] is True


def test_overview_and_detail_only_publish_fields_used_by_the_page(db: Database) -> None:
    """概览与详情不得泄漏所有者、上下文或服务端中间字段。"""

    db.insert_item(
        {
            "id"          : "minimal-event",
            "owner_id"    : "owner-a",
            "type"        : "event",
            "title"       : "发布复盘",
            "content"     : "可搜索但不公开的正文",
            "category"    : "工作",
            "start_time"  : "2030-01-03T10:00:00",
            "end_time"    : "2030-01-03T11:00:00",
            "location"    : "会议室",
            "notes"       : "详情备注",
            "remind_times": ["2030-01-03T09:30:00"],
            "context"     : {"group_id": "private-group"},
            "ai_meta"     : {"summary": "private-summary"},
        }
    )
    seed_sent_reminder(db, "minimal-event", "2030-01-03T01:30:00+00:00")

    overview = build_events_overview(
        db,
        "owner-a",
        start_date = "2030-01-01",
        end_date   = "2030-01-31",
        keyword    = "可搜索",
    )

    assert set(overview) == {
        "summary",
        "categories",
        "calendar_days",
        "timeline_days",
        "events",
    }
    assert set(overview["summary"]) == {
        "event_count",
        "multi_node_count",
        "reminder_count",
    }
    assert overview["events"] == [
        {
            "id"        : "minimal-event",
            "display_id": "minimal-event",
            "title"     : "发布复盘",
            "category"  : "工作",
            "kind"      : "single",
            "collection": None,
        }
    ]

    detail = build_event_detail(db, "owner-a", "minimal-event")
    assert detail is not None
    assert set(detail) == {"event", "related_instances"}
    assert set(detail["event"]) == {
        "id",
        "display_id",
        "title",
        "category",
        "start_time",
        "end_time",
        "location",
        "notes",
        "event_role",
        "event_collection_kind",
        "kind",
        "collection",
        "reminders",
        "series_id",
        "version",
    }
    assert detail["event"]["reminders"][0]["status"] == "sent"


def test_overview_batches_collection_reads(db: Database) -> None:
    """多个集合叶子必须经批量入口读取，不逐条查询集合。"""

    for collection_id, event_day in (("group-a", "03"), ("group-b", "04")):
        db.create_event_collection(
            {
                "id"        : collection_id,
                "owner_id"  : "owner-a",
                "kind"      : "multi_node",
                "title"     : collection_id,
                "start_time": f"2030-01-{event_day}T10:00:00",
                "end_time"  : f"2030-01-{event_day}T10:00:00",
            }
        )
        db.insert_item(
            {
                "id"                   : f"{collection_id}_m01",
                "owner_id"             : "owner-a",
                "type"                 : "event",
                "title"                : "节点",
                "start_time"           : f"2030-01-{event_day}T10:00:00",
                "event_role"           : "multi_node_child",
                "event_collection_id"  : collection_id,
                "event_collection_kind": "multi_node",
            }
        )

    with trace_sql_statements(db.get_connection()) as statements:
        overview = build_events_overview(
            db,
            "owner-a",
            start_date = "2030-01-01",
            end_date   = "2030-01-31",
        )

    assert overview["summary"]["event_count"] == 2
    collection_reads = [sql for sql in statements if "FROM event_collections" in sql]
    assert len(collection_reads) == 1
    assert "group-a" in collection_reads[0] and "group-b" in collection_reads[0]


def test_build_event_schedule_expands_multi_day_event_once_per_day() -> None:
    """跨天日程应保留首日时间、中间日标记和末日结束时间。"""

    event = EventItem(
        title                 = "跨天出差",
        category              = "工作",
        location              = "上海",
        start_time            = "2026-03-10T09:00:00",
        end_time              = "2026-03-12T03:00:00",
        event_collection_kind = "multi_node",
    )

    result = build_event_schedule(
        event,
        date(2026, 3, 10),
        date(2026, 3, 12),
        ZoneInfo("Asia/Shanghai"),
    )

    assert event_kind(event) == "multi_node"
    assert result["display_days"] == ["2026-03-10", "2026-03-11", "2026-03-12"]
    assert result["day_entries"]["2026-03-10"][0]["time_label"] == "09:00"
    assert result["day_entries"]["2026-03-11"][0]["time_label"] == "跨天"
    assert result["day_entries"]["2026-03-12"][0]["time_label"] == "至 03:00"
    assert result["start_epoch_ms"] == round(
        datetime(2026, 3, 10, 9, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp() * 1000
    )
    assert result["end_epoch_ms"] == round(
        datetime(2026, 3, 12, 3, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp() * 1000
    )


def test_build_event_schedule_handles_missing_start_time() -> None:
    """缺少开始时间时返回稳定空时间轴。"""

    result = build_event_schedule(
        EventItem(title="待定"),
        date(2026, 3, 1),
        date(2026, 3, 31),
        ZoneInfo("Asia/Shanghai"),
    )

    assert result == {
        "kind"          : "single",
        "display_days"  : [],
        "day_entries"   : {},
        "time_summary"  : "未设置时间",
        "start_epoch_ms": None,
        "end_epoch_ms"  : None,
    }
