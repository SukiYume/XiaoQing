"""Pendo Web 日程集合路由的规范化、事务和审计。"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, cast

import pytest
from fastapi import HTTPException

from plugins.pendo.core.exceptions import ItemNotFoundException, ItemVersionConflictException
from plugins.pendo.services.db import Database
from plugins.pendo.web.api import events as events_api
from tests.helpers.pendo_test_support import reject_inserts


def _create_collection(
    db: Database,
    owner_id: str,
    *,
    title: str                                  = "发布项目",
    reminder_rules: list[dict[str, int]] | None = None,
) -> tuple[str, list[str]]:
    """通过公开路由创建供更新、删除用例复用的两节点集合。"""

    created = events_api.create_event_collection(
        body=events_api.EventCollectionCreate(
            title          = title,
            reminder_rules = (
                reminder_rules if reminder_rules is not None else [{"offset_seconds": 0}]
            ),
            children=[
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
    data = cast(dict[str, Any], created["data"])
    return str(data["id"]), cast(list[str], data["child_ids"])


def _operation_rows(db: Database, owner_id: str, action: str) -> list[dict[str, Any]]:
    """读取指定动作的原始审计行，便于验证次数和事务内容。"""

    rows = db.get_connection().execute(
        """
        SELECT action, item_type, item_id, details
        FROM operation_logs
        WHERE user_id = ? AND action = ?
        ORDER BY id
        """,
        (owner_id, action),
    )
    return [dict(row) for row in rows.fetchall()]


def test_collection_stale_form_and_changed_child_return_conflict(db):
    owner = "collection-version"
    collection_id, children = _create_collection(db, owner)
    original = db.get_event_collection(collection_id, owner)
    events_api.update_collection(
        collection_id,
        events_api.EventCollectionUpdate(
            title    = "最新标题",
            category = "学习",
            location = "新地点",
            version  = original["version"],
        ),
        owner,
        db,
    )
    with pytest.raises(HTTPException) as caught:
        events_api.update_collection(
            collection_id,
            events_api.EventCollectionUpdate(
                title    = original["title"],
                category = original["category"],
                location = "旧地点",
                version  = original["version"],
            ),
            owner,
            db,
        )
    assert caught.value.status_code == 409
    assert db.get_event_collection(collection_id, owner)["location"] == "新地点"
    before_child_edit = db.get_event_collection(collection_id, owner)["version"]
    db.update_item(children[0], {"title": "节点更新"}, owner)
    with pytest.raises(HTTPException) as caught:
        events_api.update_collection(
            collection_id,
            events_api.EventCollectionUpdate(
                reminder_rules = [],
                version        = before_child_edit,
            ),
            owner,
            db,
        )
    assert caught.value.status_code == 409


def test_collection_edit_syncs_category_and_restores_all_children_on_undo(db):
    owner = "collection-undo"
    collection_id, children = _create_collection(db, owner)
    original     = db.get_event_collection(collection_id, owner)
    old_children = {child_id: db.get_item(child_id, owner).to_dict() for child_id in children}
    events_api.update_collection(
        collection_id,
        events_api.EventCollectionUpdate(
            title          = "新集合标题",
            category       = "新分类",
            reminder_rules = [],
            version        = original["version"],
        ),
        owner,
        db,
    )
    assert len(db.get_all_items(owner, {"type": "event", "category": "新分类"})) == 2
    assert all(db.get_item(child_id, owner).remind_times == [] for child_id in children)
    result = db.undo_edit(owner)
    assert result["status"] == "success"
    assert db.get_event_collection(collection_id, owner)["title"] == original["title"]
    for child_id in children:
        item = db.get_item(child_id, owner).to_dict()
        assert item["category"] == old_children[child_id]["category"]
        assert item["remind_times"] == old_children[child_id]["remind_times"]
        assert item["reminder_rules"] == old_children[child_id]["reminder_rules"]
    assert db.undo_edit(owner)["status"] == "error"


def test_collection_edit_undo_refuses_newer_child_mutation(db):
    owner = "collection-undo-conflict"
    collection_id, children = _create_collection(db, owner)
    db.update_event_collection(collection_id, {"category": "学习"}, owner)
    db.update_item(children[0], {"category": "独立修改"}, owner)
    assert db.undo_edit(owner)["status"] == "error"
    assert db.get_item(children[0], owner).category == "独立修改"


@pytest.mark.parametrize("change", ["updated", "added", "deleted"])
def test_bulk_reminder_edit_checks_the_complete_child_snapshot(db, change):
    """批量提醒提交前完整校验节点集合和各节点版本。"""
    owner = "collection-reminder-snapshot"
    collection_id, children = _create_collection(db, owner)
    versions = {child_id: db.get_item(child_id, owner).version for child_id in children}
    before   = db.get_item(children[0], owner).remind_times
    if change == "updated":
        db.update_item(children[1], {"title": "并发更新"}, owner)
    elif change == "deleted":
        db.delete_item(children[1], owner_id=owner)
    else:
        db.insert_item(
            {
                "owner_id"             : owner,
                "type"                 : "event",
                "title"                : "新增节点",
                "start_time"           : "2030-05-03T10:00:00+08:00",
                "event_collection_id"  : collection_id,
                "event_collection_kind": "multi_node",
            }
        )
    with pytest.raises(ItemVersionConflictException):
        db.update_event_collection_reminders(
            collection_id,
            owner,
            {children[0]: ([], [])},
            [],
            expected_child_versions=versions,
        )
    assert db.get_item(children[0], owner).remind_times == before


def test_moving_deleting_and_restoring_leaf_refreshes_collection_bounds(db):
    owner = "collection-range"
    collection_id, children = _create_collection(db, owner)
    db.update_item(
        children[1],
        {
            "start_time": "2030-07-05T10:00:00+00:00",
            "end_time"  : "2030-07-05T12:00:00+00:00",
        },
        owner,
    )
    assert db.get_event_collection(collection_id, owner)["end_time"] == "2030-07-05T12:00:00+00:00"
    db.delete_event_instance(children[1], owner)
    assert (
        db.get_event_collection(collection_id, owner)["end_time"]
        == db.get_item(children[0], owner).start_time
    )
    assert db.undo_delete(owner)["status"] == "success"
    assert db.get_event_collection(collection_id, owner)["end_time"] == "2030-07-05T12:00:00+00:00"


def test_event_detail_supplies_version_for_complete_editor_update(db):
    from plugins.pendo.web.api.items import ItemUpdate, update_item

    owner = "event-detail-edit"
    _collection_id, children = _create_collection(db, owner)
    detail   = events_api.get_event_detail(children[0], owner, db)["data"]["event"]
    response = update_item(
        children[0],
        ItemUpdate(
            title      = "详情修改",
            start_time = detail["start_time"],
            version    = detail["version"],
        ),
        owner,
        db,
    )
    assert response["ok"] is True
    assert db.get_item(children[0], owner).title == "详情修改"


def test_event_reminder_confirmation_route_toggles_only_owned_future_reminder(
    db: Database,
) -> None:
    """Web 只能提前确认并重新开启当前用户日程中的指定未来提醒。"""

    owner_id    = "owner-web-reminder-toggle"
    event_id    = "future-web-reminder"
    remind_time = "2099-01-01T08:00:00+00:00"
    db.insert_item(
        {
            "id"          : event_id,
            "owner_id"    : owner_id,
            "type"        : "event",
            "title"       : "未来提醒",
            "start_time"  : "2099-01-01T09:00:00+00:00",
            "remind_times": [remind_time],
        }
    )

    confirmed = events_api.set_event_reminder_confirmation(
        event_id,
        body=events_api.EventReminderConfirmationUpdate(
            remind_time = remind_time,
            confirmed   = True,
        ),
        owner_id = owner_id,
        db       = db,
    )
    assert confirmed["message"] == "提醒已提前确认"
    assert cast(dict[str, Any], confirmed["data"])["reminder"]["status"] == "confirmed"

    reopened = events_api.set_event_reminder_confirmation(
        event_id,
        body=events_api.EventReminderConfirmationUpdate(
            remind_time = remind_time,
            confirmed   = False,
        ),
        owner_id = owner_id,
        db       = db,
    )
    assert reopened["message"] == "提醒已重新开启"
    reminder = cast(dict[str, Any], reopened["data"])["reminder"]
    assert reminder["status"] == "pending"
    assert reminder["confirmed_at"] is None

    for request_owner, request_time in (
        ("another-owner", remind_time),
        (owner_id, "2099-01-01T07:00:00+00:00"),
    ):
        with pytest.raises(HTTPException) as missing:
            events_api.set_event_reminder_confirmation(
                event_id,
                body=events_api.EventReminderConfirmationUpdate(
                    remind_time = request_time,
                    confirmed   = True,
                ),
                owner_id = request_owner,
                db       = db,
            )
        assert missing.value.status_code == 404


def test_event_reminder_confirmation_route_rejects_expired_or_invalid_time(
    db: Database,
) -> None:
    """到期提醒和非规范时间不能通过 Web 改写确认状态。"""

    owner_id    = "owner-expired-web-reminder"
    event_id    = "expired-web-reminder"
    remind_time = "2000-01-01T08:00:00+00:00"
    db.insert_item(
        {
            "id"          : event_id,
            "owner_id"    : owner_id,
            "type"        : "event",
            "title"       : "已到期提醒",
            "start_time"  : "2000-01-01T09:00:00+00:00",
            "remind_times": [remind_time],
        }
    )

    with pytest.raises(HTTPException) as expired:
        events_api.set_event_reminder_confirmation(
            event_id,
            body=events_api.EventReminderConfirmationUpdate(
                remind_time = remind_time,
                confirmed   = True,
            ),
            owner_id = owner_id,
            db       = db,
        )
    assert expired.value.status_code == 409

    with pytest.raises(HTTPException) as invalid:
        events_api.set_event_reminder_confirmation(
            event_id,
            body=events_api.EventReminderConfirmationUpdate(
                remind_time = "2000-01-01T08:00:00",
                confirmed   = True,
            ),
            owner_id = owner_id,
            db       = db,
        )
    assert invalid.value.status_code == 422


def test_create_collection_rejects_wrong_kind_and_too_few_children(db: Database) -> None:
    """创建入口应在写库前拒绝错误集合类型和单节点伪集合。"""

    valid_children = [
        events_api.EventCollectionChildCreate(title="一", start_time="2030-01-01T10:00:00"),
        events_api.EventCollectionChildCreate(title="二", start_time="2030-01-02T10:00:00"),
    ]
    with pytest.raises(HTTPException) as kind_error:
        events_api.create_event_collection(
            body=events_api.EventCollectionCreate(
                kind     = "recurring",
                title    = "错误类型",
                children = valid_children,
            ),
            owner_id = "owner-create-errors",
            db       = db,
        )
    assert kind_error.value.status_code == 422

    with pytest.raises(HTTPException) as child_error:
        events_api.create_event_collection(
            body=events_api.EventCollectionCreate(
                title    = "节点不足",
                children = valid_children[:1],
            ),
            owner_id = "owner-create-errors",
            db       = db,
        )
    assert child_error.value.status_code == 422


def test_create_collection_normalizes_shared_fields_and_orders_offset_times(
    db: Database,
) -> None:
    """集合头应复用叶子规范值，并按真实时刻而非字符串顺序计算边界。"""

    owner_id = "owner-create-normalized"
    db.update_user_settings(
        owner_id,
        {"timezone": "America/Los_Angeles", "default_category": "工作手稿"},
    )

    created = events_api.create_event_collection(
        body=events_api.EventCollectionCreate(
            title    = "\x00  跨区发布  ",
            content  = "\x01  正文  ",
            category = "未分类",
            location = " 线上 ",
            tags     = ["Alpha", "alpha", "二期"],
            notes    = "\x02  集合备注  ",
            children = [
                events_api.EventCollectionChildCreate(
                    title      = "早发生但日期字符串较大",
                    start_time = "2030-01-02T00:30:00+14:00",
                ),
                events_api.EventCollectionChildCreate(
                    title      = "晚发生但日期字符串较小",
                    start_time = "2030-01-01T23:00:00-10:00",
                ),
            ],
        ),
        owner_id = owner_id,
        db       = db,
    )
    collection_id = str(cast(dict[str, Any], created["data"])["id"])
    collection    = db.get_event_collection(collection_id, owner_id)

    assert collection is not None
    assert collection["title"] == "跨区发布"
    assert collection["content"] == "正文"
    assert collection["category"] == "工作手稿"
    assert collection["location"] == "线上"
    assert collection["tags"] == ["Alpha", "二期"]
    assert collection["notes"] == "集合备注"
    assert collection["timezone"] == "America/Los_Angeles"
    assert collection["start_time"] == "2030-01-01T10:30:00+00:00"
    assert collection["end_time"] == "2030-01-02T09:00:00+00:00"

    children = db.get_collection_events(collection_id, owner_id)
    assert [child.category for child in children] == ["工作手稿", "工作手稿"]
    assert [child.tags for child in children] == [["Alpha", "二期"], ["Alpha", "二期"]]
    assert [child.timezone for child in children] == [
        "America/Los_Angeles",
        "America/Los_Angeles",
    ]


def test_update_collection_normalizes_metadata_and_all_child_reminders(db: Database) -> None:
    """混合更新应一次写入规范化集合字段、所有叶子提醒和一条审计。"""

    owner_id = "owner-update-normalized"
    db.update_user_settings(
        owner_id,
        {"timezone": "America/New_York", "default_category": "默认工作"},
    )
    collection_id, child_ids = _create_collection(db, owner_id)

    response = events_api.update_collection(
        collection_id,
        body=events_api.EventCollectionUpdate(
            title          = "\x00  发布项目 v2  ",
            version        = db.get_event_collection(collection_id, owner_id)["version"],
            category       = "未分类",
            location       = None,
            tags           = ["Release", "release", "二期"],
            notes          = "\x01  新备注  ",
            timezone       = None,
            reminder_rules = [
                {"offset_seconds": 0},
                {"offset_seconds": 3600},
                {"offset_seconds": 3600},
            ],
        ),
        owner_id = owner_id,
        db       = db,
    )

    assert response["ok"] is True
    collection = db.get_event_collection(collection_id, owner_id)
    assert collection is not None
    assert collection["title"] == "发布项目 v2"
    assert collection["category"] == "默认工作"
    assert collection["location"] == ""
    assert collection["tags"] == ["Release", "二期"]
    assert collection["notes"] == "新备注"
    assert collection["timezone"] == "America/New_York"
    assert collection["reminder_rules"] == [
        {"offset_seconds": 3600},
        {"offset_seconds": 0},
    ]

    for child_id, expected_times in zip(
        child_ids,
        (
            ["2030-05-01T13:00:00+00:00", "2030-05-01T14:00:00+00:00"],
            ["2030-05-02T21:00:00+00:00", "2030-05-02T22:00:00+00:00"],
        ),
        strict=True,
    ):
        child = db.get_item(child_id, owner_id)
        assert child is not None
        assert child.reminder_rules == collection["reminder_rules"]
        assert child.remind_times == expected_times

    update_rows = _operation_rows(db, owner_id, "update_event_collection")
    assert len(update_rows) == 1
    assert update_rows[0]["item_id"] == collection_id
    logged_updates = json.loads(str(update_rows[0]["details"]))["updates"]
    assert logged_updates["title"] == "发布项目 v2"
    assert logged_updates["reminder_rules"] == collection["reminder_rules"]


def test_explicit_null_reminder_rules_clear_collection_and_children(db: Database) -> None:
    """显式 null 与空列表都表示清空提醒，不得只清集合头。"""

    owner_id = "owner-clear-reminders"
    collection_id, child_ids = _create_collection(
        db,
        owner_id,
        reminder_rules=[{"offset_seconds": 3600}, {"offset_seconds": 0}],
    )

    events_api.update_collection(
        collection_id,
        body=events_api.EventCollectionUpdate(reminder_rules=None),
        owner_id = owner_id,
        db       = db,
    )

    collection = db.get_event_collection(collection_id, owner_id)
    assert collection is not None and collection["reminder_rules"] == []
    for child_id in child_ids:
        child = db.get_item(child_id, owner_id)
        assert child is not None
        assert child.reminder_rules == []
        assert child.remind_times == []
        assert db.get_reminder_logs(child_id) == []


def test_mixed_update_rolls_back_metadata_and_reminders_when_audit_fails(db: Database) -> None:
    """审计写入失败时，集合头和两个叶子提醒必须全部回滚。"""

    owner_id = "owner-update-rollback"
    collection_id, child_ids = _create_collection(db, owner_id, title="旧标题")
    reject_inserts(db, "operation_logs", "注入更新审计失败", action="update_event_collection")

    with pytest.raises(sqlite3.IntegrityError, match="注入更新审计失败"):
        events_api.update_collection(
            collection_id,
            body=events_api.EventCollectionUpdate(
                title          = "不应提交的新标题",
                reminder_rules = [{"offset_seconds": 3600}, {"offset_seconds": 0}],
            ),
            owner_id = owner_id,
            db       = db,
        )

    row = (
        db.get_connection()
        .execute(
            "SELECT title, reminder_rules FROM event_collections WHERE id = ?",
            (collection_id,),
        )
        .fetchone()
    )
    assert row is not None
    assert row["title"] == "旧标题"
    assert json.loads(row["reminder_rules"]) == [{"offset_seconds": 0}]
    for child_id in child_ids:
        child_row = (
            db.get_connection()
            .execute(
                "SELECT reminder_rules, remind_times FROM items WHERE id = ?",
                (child_id,),
            )
            .fetchone()
        )
        assert child_row is not None
        assert json.loads(child_row["reminder_rules"]) == [{"offset_seconds": 0}]
        assert len(json.loads(child_row["remind_times"])) == 1
    assert _operation_rows(db, owner_id, "update_event_collection") == []


def test_delete_collection_writes_one_atomic_audit_with_child_ids(db: Database) -> None:
    """成功删除应把集合、叶子和一条可撤销审计作为同一事务提交。"""

    owner_id = "owner-delete-success"
    collection_id, child_ids = _create_collection(db, owner_id)

    response = events_api.delete_collection(collection_id, owner_id=owner_id, db=db)

    assert response["ok"] is True
    assert db.get_event_collection(collection_id, owner_id) is None
    assert all(db.get_item(child_id, owner_id) is None for child_id in child_ids)
    delete_rows = _operation_rows(db, owner_id, "delete_event_collection")
    assert len(delete_rows) == 1
    assert json.loads(str(delete_rows[0]["details"])) == {"child_ids": child_ids}


def test_delete_collection_rolls_back_data_when_audit_fails(db: Database) -> None:
    """删除审计失败时不得留下已删除集合或叶子。"""

    owner_id = "owner-delete-rollback"
    collection_id, child_ids = _create_collection(db, owner_id)
    reject_inserts(db, "operation_logs", "注入删除审计失败", action="delete_event_collection")

    with pytest.raises(sqlite3.IntegrityError, match="注入删除审计失败"):
        events_api.delete_collection(collection_id, owner_id=owner_id, db=db)

    collection_row = (
        db.get_connection()
        .execute(
            "SELECT deleted FROM event_collections WHERE id = ?",
            (collection_id,),
        )
        .fetchone()
    )
    assert collection_row is not None and collection_row["deleted"] == 0
    child_rows = (
        db.get_connection()
        .execute(
            "SELECT id, deleted FROM items WHERE event_collection_id = ? ORDER BY id",
            (collection_id,),
        )
        .fetchall()
    )
    assert [row["id"] for row in child_rows] == sorted(child_ids)
    assert all(row["deleted"] == 0 for row in child_rows)
    assert _operation_rows(db, owner_id, "delete_event_collection") == []


def test_update_collection_translates_repository_races(
    monkeypatch: pytest.MonkeyPatch,
    db: Database,
) -> None:
    """并发删除集合或叶子时应分别返回 404 与可重试的 409。"""

    owner_id = "owner-update-races"
    collection_id, _child_ids = _create_collection(db, owner_id)
    monkeypatch.setattr(db, "update_event_collection", lambda *_args, **_kwargs: False)

    with pytest.raises(HTTPException) as lost_header:
        events_api.update_collection(
            collection_id,
            body=events_api.EventCollectionUpdate(category="项目"),
            owner_id = owner_id,
            db       = db,
        )
    assert lost_header.value.status_code == 404

    def lose_collection(*_args: object, **_kwargs: object) -> int:
        """模拟读取后集合被另一请求删除。"""

        raise ItemNotFoundException(collection_id)

    monkeypatch.setattr(db, "update_event_collection_reminders", lose_collection)
    with pytest.raises(HTTPException) as missing_collection:
        events_api.update_collection(
            collection_id,
            body=events_api.EventCollectionUpdate(reminder_rules=[]),
            owner_id = owner_id,
            db       = db,
        )
    assert missing_collection.value.status_code == 404

    def lose_child(*_args: object, **_kwargs: object) -> int:
        """模拟集合图读取后其中一个叶子被并发删除。"""

        raise ItemNotFoundException("missing-child")

    monkeypatch.setattr(db, "update_event_collection_reminders", lose_child)
    with pytest.raises(HTTPException) as changed_collection:
        events_api.update_collection(
            collection_id,
            body=events_api.EventCollectionUpdate(reminder_rules=[]),
            owner_id = owner_id,
            db       = db,
        )
    assert changed_collection.value.status_code == 409
    assert changed_collection.value.detail == "Event collection changed; reload and retry"


def test_browser_follows_a_calendar_occurrence_to_its_series(client, temp_db):
    from plugins.pendo.web.auth import issue_login_code

    owner    = "calendar-owner"
    weeks    = ("2030-06-03", "2030-06-10")
    children = [
        (
            f"meeting-{index}",
            {"title": "周会", "start_time": f"{date}T09:00:00", "event_index": index},
        )
        for index, date in enumerate(weeks, 1)
    ]
    series = temp_db.create_event_collection(
        {
            "owner_id"  : owner,
            "kind"      : "recurring",
            "title"     : "团队周会",
            "rrule"     : "FREQ=WEEKLY",
            "start_time": weeks[0] + "T09:00:00",
        },
        children,
    )
    assert (
        client.post(
            "/api/auth/exchange", json={"code": issue_login_code(owner, db=temp_db)}
        ).status_code
        == 200
    )
    overview = client.get(
        "/api/events/overview",
        params={"start_date": weeks[0], "end_date": weeks[0], "kind": "recurring"},
    )
    assert overview.status_code == 200, overview.text
    (event,) = overview.json()["data"]["events"]
    detail = client.get(f"/api/events/{event['id']}/detail")
    assert detail.status_code == 200, detail.text
    leaf = detail.json()["data"]
    assert leaf["event"]["series_id"] == series
    assert [entry["id"] for entry in leaf["related_instances"]] == ["meeting-2"]
