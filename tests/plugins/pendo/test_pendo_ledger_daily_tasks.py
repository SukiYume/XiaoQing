"""账本、每日迁移和任务解析。"""

from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core.session import Session
from plugins.pendo.handlers.task import TaskHandler
from plugins.pendo.services.db import Database
from tests.helpers.pendo_test_support import freeze_pendo_clock


@pytest.mark.parametrize("raw_amount", ["NaN", "Infinity", "-Infinity"])
def test_ledger_rejects_non_finite_amounts(raw_amount: str) -> None:
    from plugins.pendo.handlers.ledger import LedgerHandler
    from plugins.pendo.utils.validators import normalize_ledger_fields

    parsed, error = LedgerHandler._parse_quick_ledger_data(f"{raw_amount} 异常金额")

    assert parsed == {}
    assert error and "无法识别金额" in error
    with pytest.raises(ValueError, match="finite"):
        normalize_ledger_fields({"amount": raw_amount}, partial=False)


def test_ledger_list_filters_use_cents_and_validate_boundaries() -> None:
    from plugins.pendo.handlers.ledger import LedgerHandler

    filters = LedgerHandler._parse_list_filters(
        'month TYPE:income account:"招商 银行" amount:10.01..20.02 PAGE:2 ex'
    )

    assert filters.range_text == "month"
    assert filters.transaction_type == "income"
    assert filters.account == "招商 银行"
    assert filters.amount_min_cents == 1001
    assert filters.amount_max_cents == 2002
    assert filters.page == 2
    assert filters.show_extra is True

    for invalid in (
        "amount:20..10",
        "amount:NaN",
        "page:0",
        "type:unknown",
        "cat:餐饮 cat:交通",
    ):
        with pytest.raises(ValueError):
            LedgerHandler._parse_list_filters(invalid)

    parsed, error = LedgerHandler._parse_quick_ledger_data(
        "12 购买资料 https://example.com type:expense"
    )
    assert error is None
    assert parsed["title"] == "购买资料 https://example.com"


@pytest.mark.asyncio
async def test_ledger_session_uses_scoped_identity_and_rejects_corrupt_state(db) -> None:
    from plugins.pendo.handlers.ledger import LedgerHandler

    class _Context:
        def __init__(self) -> None:
            self.end_calls = 0

        async def end_session(self):
            self.end_calls += 1
            return True

    handler = LedgerHandler(db)
    create  = AsyncMock()
    started = await handler.start_add_session(SimpleNamespace(create_session=create))
    assert started["status"] == "success"
    create.assert_awaited_once()
    assert create.await_args.kwargs["initial_data"]["step"] == "amount"

    context = _Context()
    session = Session(
        1,
        42,
        "pendo",
        data={
            "step": "merchant",
            "data": {
                "owner_id"        : "u-spoofed",
                "amount"          : 12,
                "title"           : "午饭",
                "transaction_type": "expense",
                "account_name"    : "现金",
                "ledger_category" : "餐饮",
            },
            "group_id": 987,
        },
    )

    result = await handler.handle_session_step("u-scoped", "0", session, context)

    assert result["status"] == "success"
    assert context.end_calls == 1
    saved = db.get_item(result["item_id"], "u-scoped")
    assert saved is not None
    assert saved.title == "午饭"
    assert saved.context == {"group_id": 42}
    assert db.get_items("u-spoofed", filters={"type": "ledger"}) == []

    corrupt_context = _Context()
    corrupt         = await handler.handle_session_step(
        "u-scoped",
        "12",
        Session(1, None, "pendo", data={"data": {}, "group_id": 987}),
        corrupt_context,
    )
    assert corrupt == {"status": "error", "message": "❌ 记账会话状态损坏，请重新开始"}
    assert corrupt_context.end_calls == 1


@pytest.mark.asyncio
async def test_ledger_month_ranges_use_user_clock_and_integer_cents(
    db, monkeypatch: pytest.MonkeyPatch
) -> None:
    from plugins.pendo.handlers.ledger import LedgerHandler
    from plugins.pendo.utils import time_utils

    owner_id = "u-ledger-clock"
    for item_id, title, transaction_type, cents, ledger_date in (
        ("dec-expense", "十二月支出", "expense", 9999, "2029-12-31"),
        ("jan-expense", "一月支出", "expense", 105, "2030-01-01"),
        ("jan-income", "一月收入", "income", 205, "2030-01-02"),
        ("jan-transfer", "一月转账", "transfer", 305, "2030-01-03"),
    ):
        db.insert_item(
            {
                "id"                  : item_id,
                "owner_id"            : owner_id,
                "type"                : "ledger",
                "title"               : title,
                "amount_cents"        : cents,
                "transaction_type"    : transaction_type,
                "ledger_category"     : "转账" if transaction_type == "transfer" else "其他",
                "ledger_date"         : ledger_date,
                "account_name"        : "现金",
                "counter_account_name": "银行卡" if transaction_type == "transfer" else "",
                "created_at"          : f"{ledger_date}T12:00:00",
                "updated_at"          : f"{ledger_date}T12:00:00",
            }
        )

    # 用户（默认 Asia/Shanghai）此刻是 2030-01-01 00:30，服务器 UTC 还在 2029-12-31。
    freeze_pendo_clock(monkeypatch, datetime(2029, 12, 31, 16, 30, tzinfo=UTC), time_utils)
    handler = LedgerHandler(db)

    listing         = await handler.list_ledger(owner_id, "month all")
    summary         = await handler.summary(owner_id, "month")
    invalid_summary = await handler.summary(owner_id, "not-a-range")

    assert listing["status"] == "success"
    assert "2030年1月账目" in listing["message"]
    assert "十二月支出" not in listing["message"]
    assert "一月支出" in listing["message"]
    assert "支出 ¥1.05" in listing["message"]
    assert "收入 ¥2.05" in listing["message"]
    assert "转账 ¥3.05" in listing["message"]
    assert summary["status"] == "success"
    assert "2030年1月收支汇总" in summary["message"]
    assert "总支出: ¥1.05" in summary["message"]
    assert "总收入: ¥2.05" in summary["message"]
    assert invalid_summary["status"] == "error"
    assert "无法解析时间范围" in invalid_summary["message"]


def test_ledger_type_switch_clears_transfer_fields_and_rejects_ambiguous_edits(db) -> None:
    from plugins.pendo.handlers.ledger import LedgerHandler

    owner_id = "u-ledger-switch"
    item_id  = "ledger-transfer"
    db.insert_item(
        {
            "id"                  : item_id,
            "owner_id"            : owner_id,
            "type"                : "ledger",
            "title"               : "账户调拨",
            "amount_cents"        : 5000,
            "transaction_type"    : "transfer",
            "currency"            : "CNY",
            "ledger_category"     : "转账",
            "ledger_date"         : "2030-01-01",
            "account_name"        : "微信",
            "counter_account_name": "银行卡",
            "created_at"          : "2030-01-01T12:00:00",
            "updated_at"          : "2030-01-01T12:00:00",
        }
    )
    handler = LedgerHandler(db)

    changed = asyncio.run(handler.edit_ledger(owner_id, f"{item_id} type:expense"))
    item    = db.get_item(item_id, owner_id)
    assert changed["status"] == "success"
    assert item.transaction_type == "expense"
    assert item.counter_account_name == ""
    assert item.ledger_category == "其他"

    missing_counter = asyncio.run(handler.edit_ledger(owner_id, f"{item_id} type:transfer"))
    ambiguous       = asyncio.run(handler.edit_ledger(owner_id, f"{item_id} amount:60 多余正文"))
    empty_date      = asyncio.run(handler.edit_ledger(owner_id, f'{item_id} date:""'))
    extra_delete    = asyncio.run(handler.delete_ledger(owner_id, f"{item_id} extra"))

    assert missing_counter["status"] == "error"
    assert ambiguous["status"] == "error"
    assert "只接受 field:value" in ambiguous["message"]
    assert empty_date["status"] == "error"
    assert "编辑字段不能为空" in empty_date["message"]
    assert extra_delete["status"] == "error"
    assert db.get_item(item_id, owner_id) is not None


def test_daily_briefing_resolves_mixed_iso_values_in_user_timezone(db):
    owner_id = "u-briefing-mixed-timezones"

    db.update_user_settings(owner_id, {"timezone": "Asia/Shanghai"})
    db.insert_item(
        {
            "id"        : "event-after-local-midnight",
            "owner_id"  : owner_id,
            "type"      : "event",
            "title"     : "UTC 前一天、上海今天",
            "start_time": "2026-04-22T16:30:00+00:00",
        }
    )
    db.insert_item(
        {
            "id"         : "task-after-local-midnight",
            "owner_id"   : owner_id,
            "type"       : "task",
            "title"      : "上海今天截止",
            "status"     : "open",
            "deadline_at": "2026-04-22T17:00:00+00:00",
        }
    )

    events, tasks, overdue = db.get_briefing_items(
        owner_id,
        "2026-04-23T00:00:00",
        "2026-04-24T00:00:00",
    )

    assert [event.id for event in events] == ["event-after-local-midnight"]
    assert [task.id for task in tasks] == ["task-after-local-midnight"]
    assert overdue == []


def test_daily_migration_rechecks_business_state_and_rolls_back_marker_with_audit_failure(
    db,
    monkeypatch,
):
    owner_id = "u-task-migration-atomic"
    for item_id, status, plan_date, deleted in (
        ("move", "open", "2026-05-01", False),
        ("completed", "done", "2026-05-01", False),
        ("rescheduled", "open", "2026-05-02", False),
        ("deleted", "open", "2026-05-01", True),
    ):
        db.insert_item(
            {
                "id"        : item_id,
                "owner_id"  : owner_id,
                "type"      : "task",
                "title"     : item_id,
                "status"    : status,
                "plan_date" : plan_date,
                "deleted"   : deleted,
                "created_at": "2026-05-01T00:00:00",
                "updated_at": "2026-05-01T00:00:00",
            }
        )

    def fail_log(*_args, **_kwargs):
        raise RuntimeError("injected migration audit failure")

    monkeypatch.setattr(db, "_log_operation_with_cursor", fail_log)
    with pytest.raises(RuntimeError, match="injected migration audit failure"):
        db.migrate_undone_tasks_to_date(owner_id, "2026-05-01", "2026-05-02")

    rows = {
        row["id"]: (row["plan_date"], row["status"], row["deleted"], row["version"])
        for row in db.get_connection()
        .execute(
            "SELECT id, plan_date, status, deleted, version FROM items WHERE owner_id = ?",
            (owner_id,),
        )
        .fetchall()
    }
    assert rows["move"] == ("2026-05-01", "open", 0, 0)
    assert rows["completed"] == ("2026-05-01", "done", 0, 0)
    assert rows["rescheduled"] == ("2026-05-02", "open", 0, 0)
    assert rows["deleted"] == ("2026-05-01", "open", 1, 0)
    assert db.get_user_settings(owner_id)["settings_json"].get("last_todo_migrate_date") is None
    assert db.get_connection().execute("SELECT COUNT(*) FROM operation_logs").fetchone()[0] == 0


def test_daily_migration_is_atomic_across_database_instances(db):
    db2      = Database(db.db_path)
    owner_id = "u-task-migration-instances"
    try:
        db.insert_item(
            {
                "id"       : "move-once",
                "owner_id" : owner_id,
                "type"     : "task",
                "title"    : "Move once",
                "status"   : "open",
                "plan_date": "2026-05-03",
            }
        )
        barrier = threading.Barrier(2)

        def migrate(db):
            barrier.wait(timeout=5)
            return db.migrate_undone_tasks_to_date(
                owner_id,
                "2026-05-03",
                "2026-05-04",
            )

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(migrate, (db, db2)))

        assert sorted(results) == [0, 1]
        row = (
            db.get_connection()
            .execute("SELECT plan_date, version FROM items WHERE id = 'move-once'")
            .fetchone()
        )
        assert (row["plan_date"], row["version"]) == ("2026-05-04", 1)
        assert (
            db.get_connection()
            .execute(
                "SELECT COUNT(*) FROM operation_logs WHERE action = 'migrate_todos' AND user_id = ?",
                (owner_id,),
            )
            .fetchone()[0]
            == 1
        )
    finally:
        db2.cleanup()


def test_task_today_shortcut_uses_user_timezone(monkeypatch, db):
    from plugins.pendo.utils import time_utils

    db.update_user_settings("u-la", {"timezone": "America/Los_Angeles"})
    for key, title, day in [
        ("la", "LA today", "2030-01-01"),
        ("server", "Server tomorrow", "2030-01-02"),
    ]:
        db.insert_item(
            {
                "id"       : key,
                "owner_id" : "u-la",
                "type"     : "task",
                "title"    : title,
                "status"   : "open",
                "plan_date": day,
            }
        )
    # 洛杉矶此刻是 2030-01-01 23:30，服务器 UTC 已是 01-02。
    freeze_pendo_clock(monkeypatch, datetime(2030, 1, 2, 7, 30, tzinfo=UTC), time_utils)
    result = asyncio.run(TaskHandler(db).list_tasks("u-la", "today", SimpleNamespace()))
    assert "LA today" in result["message"]
    assert "Server tomorrow" not in result["message"]


@pytest.mark.parametrize(
    ("args", "title", "category", "deadline", "reminders"),
    [
        ("deadline:2026-05-01T24:00", "原标题", "原分类", "16:00", []),
        ('标题改为 "Release #1" cat:工作', "Release #1", "工作", "10:00", []),
        ("新标题", "新标题", "原分类", "10:00", []),
        ("cat:新分类", "原标题", "新分类", "10:00", []),
        ("remind:2026-04-30T24:00", "原标题", "原分类", "10:00", ["2026-04-30T16:00:00+00:00"]),
    ],
)
def test_todo_edits_preserve_unmentioned_fields(db, args, title, category, deadline, reminders):
    owner = "todo-edit"
    db.insert_item(
        {
            "id"          : "todo",
            "owner_id"    : owner,
            "type"        : "task",
            "title"       : "原标题",
            "category"    : "原分类",
            "plan_date"   : "2026-05-01",
            "deadline_at" : "2026-05-01T18:00:00",
            "priority"    : 2,
            "status"      : "open",
            "remind_times": [],
        }
    )
    result = asyncio.run(TaskHandler(db).edit_task(owner, f"todo {args}", SimpleNamespace()))
    assert result["status"] == "success"
    task = db.get_item("todo", owner)
    assert (task.title, task.category, task.priority, task.tags) == (title, category, 2, [])
    assert task.plan_date == "2026-05-01"
    assert task.deadline_at == f"2026-05-01T{deadline}:00+00:00"
    assert task.remind_times == reminders
