import asyncio
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

from plugins.pendo.commands import scheduled as scheduled_module
from plugins.pendo.config import PendoConfig
from plugins.pendo.services.db import Database
from plugins.pendo.services.reminder import ReminderService
from tests.helpers.pendo_test_support import (
    freeze_pendo_reminder_clock,
    pendo_service_context,
    read_scheduled_delivery,
    seed_sent_reminder,
    settle_pendo_deliveries,
)


def test_claimed_reminder_survives_initial_window_and_reaches_delivery(db, monkeypatch):
    owner = "1001"
    fire = datetime(2030, 1, 1, 9, tzinfo=UTC)
    db.update_user_settings(owner, {"timezone": "UTC"})
    item_id = db.insert_item(
        {
            "owner_id"    : owner,
            "type"        : "event",
            "title"       : "恢复领取中的提醒",
            "start_time"  : fire.isoformat(),
            "remind_times": [fire.isoformat()],
        }
    )
    first = db.claim_reminder(item_id, fire.isoformat(), now=fire + timedelta(seconds=30))
    assert first
    assert db.get_due_reminder_items(now=fire + timedelta(seconds=121)) == []
    recovered_at = fire + timedelta(seconds=151)
    due = db.get_due_reminder_items(now=recovered_at)
    assert [item.id for item in due] == [item_id]
    service = ReminderService(db)
    freeze_pendo_reminder_clock(monkeypatch, recovered_at)
    deliveries = service._collect_item_reminders(due[0])
    assert len(deliveries) == 1
    assert deliveries[0]["claim_token"] != first
    assert not db.complete_reminder_claim(item_id, fire.isoformat(), first)
    assert db.complete_reminder_claim(item_id, fire.isoformat(), deliveries[0]["claim_token"])
    assert db.get_due_reminder_items(now=recovered_at + timedelta(minutes=1)) == []


def test_abandoned_claim_expires_after_recovery_retention(db):
    fire = datetime(2030, 1, 1, 9, tzinfo=UTC)
    item_id = db.insert_item(
        {
            "owner_id"    : "1001",
            "type"        : "event",
            "title"       : "过期恢复",
            "start_time"  : fire.isoformat(),
            "remind_times": [fire.isoformat()],
        }
    )
    assert db.claim_reminder(item_id, fire.isoformat(), now=fire)
    assert (
        db.get_due_reminder_items(
            now=fire + timedelta(seconds=PendoConfig.REMINDER_STALE_AFTER_SECONDS + 1)
        )
        == []
    )
    assert db.get_reminder_logs(item_id)[0]["user_action"] == "expired"


def test_owner_mismatch_cannot_delete_item_auxiliary_rows(db):
    item_id = db.insert_item(
        {
            "id"          : "owner-isolation-event",
            "type"        : "event",
            "owner_id"    : "u-owner",
            "title"       : "所有者隔离测试",
            "start_time"  : "2030-01-01T10:00:00+00:00",
            "remind_times": ["2030-01-01T09:00:00+00:00"],
        }
    )
    seed_sent_reminder(db, item_id, "2030-01-01T09:00:00+00:00")

    assert not db.delete_item(item_id, owner_id="u-other")
    assert db.batch_soft_delete([item_id], "u-other") == 0

    assert db.get_item(item_id, "u-owner") is not None
    assert len(db.get_reminder_logs(item_id)) == 1
    results, total = db.search_items_page("u-owner", "所有者隔离测试")
    assert total == 1
    assert [item.id for item in results] == [item_id]


def test_batch_soft_delete_logs_and_cleans_only_actual_matches(db):
    for item_id in ("matched-a", "matched-b"):
        db.insert_item(
            {
                "id"      : item_id,
                "type"    : "note",
                "owner_id": "u-batch-delete",
                "title"   : item_id,
            }
        )
    db.insert_item(
        {
            "id"      : "wrong-type",
            "type"    : "task",
            "owner_id": "u-batch-delete",
            "title"   : "不应删除",
        }
    )
    seed_sent_reminder(db, "matched-a", "2030-01-01T00:00:00+00:00")

    affected = db.batch_soft_delete(
        ["matched-a", "missing", "wrong-type", "matched-b", "matched-a"],
        "u-batch-delete",
        item_type        = "note",
        operation_action = "delete_note",
    )

    assert affected == 2
    assert db.get_item("matched-a", "u-batch-delete") is None
    assert db.get_item("matched-b", "u-batch-delete") is None
    assert db.get_item("wrong-type", "u-batch-delete") is not None
    conn = db.get_connection()
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM reminder_logs WHERE item_id = 'matched-a' AND sent_at IS NULL"
        ).fetchone()[0]
        == 0
    )
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM items_fts WHERE id IN ('matched-a', 'matched-b')"
        ).fetchone()[0]
        == 0
    )
    logs = conn.execute(
        "SELECT item_id, created_at FROM operation_logs ORDER BY item_id"
    ).fetchall()
    assert [row["item_id"] for row in logs] == ["matched-a", "matched-b"]
    assert len({row["created_at"] for row in logs}) == 1


def test_future_reminder_confirmation_can_be_reopened_until_target_time(db):
    """提前确认只关闭指定提醒，重新开启后恢复全新的待发送状态。"""

    remind_time = "2030-01-01T12:00:00+00:00"
    item_id     = db.insert_item(
        {
            "id"          : "future-confirmation-toggle",
            "type"        : "event",
            "owner_id"    : "u-future-confirmation-toggle",
            "title"       : "未来提醒",
            "start_time"  : "2030-01-01T13:00:00+00:00",
            "remind_times": [remind_time, "2030-01-01T12:30:00+00:00"],
        }
    )
    current = datetime(2030, 1, 1, 11, 0, tzinfo=UTC)

    confirmed = db.set_future_reminder_confirmation(
        item_id,
        remind_time,
        "u-future-confirmation-toggle",
        confirmed = True,
        now       = current,
    )
    assert confirmed is not None and confirmed["status"] == "confirmed"
    logs = {row["remind_time"]: row for row in db.get_reminder_logs(item_id)}
    assert logs[remind_time]["user_action"] == "preconfirmed"
    assert logs["2030-01-01T12:30:00+00:00"]["confirmed_at"] is None

    reopened = db.set_future_reminder_confirmation(
        item_id,
        remind_time,
        "u-future-confirmation-toggle",
        confirmed = False,
        now       = current,
    )
    assert reopened is not None and reopened["status"] == "pending"
    reopened_log = next(
        row for row in db.get_reminder_logs(item_id) if row["remind_time"] == remind_time
    )
    assert reopened_log["confirmed_at"] is None
    assert reopened_log["user_action"] is None
    assert reopened_log["repeat_count"] == 0

    expired = db.set_future_reminder_confirmation(
        item_id,
        remind_time,
        "u-future-confirmation-toggle",
        confirmed=True,
        now=datetime(2030, 1, 1, 12, 0, tzinfo=UTC),
    )
    assert expired == {"outcome": "expired", "time": remind_time}
    assert (
        db.set_future_reminder_confirmation(
            item_id,
            remind_time,
            "another-owner",
            confirmed = True,
            now       = current,
        )
        is None
    )


def test_reminder_release_respects_next_attempt_time(db):
    now = datetime(2030, 1, 1, tzinfo=UTC)
    token = db.claim_reminder("event-2", "2030-01-01T00:00:00+00:00", now=now)
    assert token
    assert db.release_reminder_claim(
        "event-2", "2030-01-01T00:00:00+00:00", token, retry_at=now + timedelta(minutes=10)
    )
    assert (
        db.claim_reminder("event-2", "2030-01-01T00:00:00+00:00", now=now + timedelta(minutes=9))
        is None
    )
    assert db.claim_reminder(
        "event-2", "2030-01-01T00:00:00+00:00", now=now + timedelta(minutes=10)
    )


def test_repeat_release_respects_next_attempt_time(db):
    now = datetime(2030, 1, 1, tzinfo=UTC)
    item_id = db.insert_item(
        {
            "type"        : "event",
            "owner_id"    : "1001",
            "title"       : "repeat retry",
            "start_time"  : now.isoformat(),
            "remind_times": [now.isoformat()],
        }
    )
    seed_sent_reminder(db, item_id, now.isoformat())
    token = db.claim_reminder_repeat(item_id, now.isoformat(), 1, now=now)
    assert token
    assert db.release_reminder_repeat(
        item_id,
        now.isoformat(),
        token,
        1,
        retry_at=now + timedelta(minutes=10),
    )
    assert (
        db.claim_reminder_repeat(
            item_id,
            now.isoformat(),
            1,
            now=now + timedelta(minutes=9),
        )
        is None
    )
    assert db.claim_reminder_repeat(
        item_id,
        now.isoformat(),
        1,
        now=now + timedelta(minutes=10),
    )


def test_scheduled_delivery_outbox_is_cross_instance_atomic_and_recoverable(tmp_path, request):
    path     = str(tmp_path / "shared.db")
    first_db = Database(path)
    request.addfinalizer(first_db.cleanup)
    second_db = Database(path)
    request.addfinalizer(second_db.cleanup)
    now = datetime(2030, 1, 1, tzinfo=UTC)
    start = threading.Barrier(2, timeout=5)
    claims: list[dict[str, str] | None] = []

    def claim(database: Database) -> None:
        start.wait()
        claims.append(
            database.claim_scheduled_delivery(
                "daily_briefing",
                "1001",
                "2030-01-01",
                now           = now,
                lease_seconds = 30,
            )
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(claim, database) for database in (first_db, second_db)]
        for future in futures:
            future.result(timeout=10)
    assert len(claims) == 2

    winner = next(value for value in claims if value is not None)
    assert sum(value is not None for value in claims) == 1
    assert winner["delivery_key"] == Database.scheduled_delivery_key(
        "daily_briefing", "1001", "2030-01-01"
    )
    assert first_db.release_scheduled_delivery(
        "daily_briefing", "1001", "2030-01-01", winner["claim_token"], now=now
    )

    recovered = second_db.claim_scheduled_delivery("daily_briefing", "1001", "2030-01-01", now=now)
    assert recovered is not None
    assert recovered["delivery_key"] == winner["delivery_key"]
    assert second_db.complete_scheduled_delivery(
        "daily_briefing", "1001", "2030-01-01", recovered["claim_token"], now=now
    )
    assert (
        first_db.claim_scheduled_delivery(
            "daily_briefing", "1001", "2030-01-01", now=now + timedelta(days=1)
        )
        is None
    )
    row = read_scheduled_delivery(first_db, "daily_briefing", "1001", "2030-01-01")
    assert row is not None
    assert row["state"] == "sent"
    assert row["failure_count"] == 1


def test_scheduled_delivery_reclaims_expired_lease_with_same_key(db):
    now = datetime(2030, 1, 1, tzinfo=UTC)
    first = db.claim_scheduled_delivery(
        "weekly_finance_summary", "1001", "2030-W01", now=now, lease_seconds=30
    )
    assert first is not None
    assert (
        db.claim_scheduled_delivery(
            "weekly_finance_summary",
            "1001",
            "2030-W01",
            now=now + timedelta(seconds=29),
        )
        is None
    )
    recovered = db.claim_scheduled_delivery(
        "weekly_finance_summary",
        "1001",
        "2030-W01",
        now=now + timedelta(seconds=31),
    )
    assert recovered is not None
    assert recovered["delivery_key"] == first["delivery_key"]


def test_unconfirmed_repeat_is_leased_once_across_database_instances(tmp_path, request):
    path     = str(tmp_path / "repeat.db")
    first_db = Database(path)
    request.addfinalizer(first_db.cleanup)
    second_db = Database(path)
    request.addfinalizer(second_db.cleanup)
    remind_time = "2030-01-01T12:00:00+00:00"
    item_id     = first_db.insert_item(
        {
            "type"        : "event",
            "owner_id"    : "1001",
            "title"       : "leased repeat",
            "start_time"  : remind_time,
            "remind_times": [remind_time],
        }
    )
    seed_sent_reminder(first_db, item_id, remind_time)
    current = datetime(2030, 1, 1, 13, 0, tzinfo=UTC)
    old = (current - timedelta(minutes=10)).isoformat()
    first_db.get_connection().execute(
        "UPDATE reminder_logs SET sent_at = ?, last_sent_at = ?, repeat_count = 1, state = 'sent' "
        "WHERE item_id = ? AND remind_time = ?",
        (old, old, item_id, remind_time),
    )
    first_db.get_connection().commit()

    start = threading.Barrier(2, timeout=5)
    results: list[list[dict[str, object]]] = []

    def check(database: Database) -> None:
        start.wait()
        results.append(ReminderService(database)._check_unconfirmed_repeats(current))

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(check, database) for database in (first_db, second_db)]
        for future in futures:
            future.result(timeout=10)
    assert len(results) == 2

    messages = [message for batch in results for message in batch]
    assert len(messages) == 1
    message = messages[0]
    assert message["claim_kind"] == "repeat"
    assert message["claim_token"]
    assert message["delivery_key"].startswith("pendo-reminder-")
    assert first_db.complete_reminder_repeat(
        item_id,
        remind_time,
        str(message["claim_token"]),
        1,
    )
    log = first_db.get_reminder_logs(item_id)[0]
    assert log["repeat_count"] == 2


def test_daily_briefing_outbox_prevents_duplicate_after_marker_failure(tmp_path, monkeypatch):
    path      = str(tmp_path / "briefing.db")
    first_db  = Database(path)
    second_db = Database(path)

    # 2030-01-01 08:00（上海）；用户只有一个，两个实例共用同一个库文件。
    freeze_pendo_reminder_clock(monkeypatch, datetime(2030, 1, 1, tzinfo=UTC))
    first_db.update_user_settings(
        "1001",
        {
            "timezone"         : "Asia/Shanghai",
            "daily_report_time": "08:00",
            "settings_json"    : {"daily_briefing_enabled": True},
        },
    )
    first_db.insert_item({"owner_id": "1001", "type": "note", "title": "占位笔记"})

    async def run_both():
        with pendo_service_context(first_db, tmp_path) as context:
            first, second = await asyncio.gather(
                scheduled_module.send_daily_briefings(context, first_db),
                scheduled_module.send_daily_briefings(context, second_db),
            )
            (delivery,) = first + second
            assert delivery.payload["delivery_key"] == Database.scheduled_delivery_key(
                "daily_briefing", "1001", "2030-01-01"
            )
            conn = first_db.get_connection()
            with conn:
                conn.execute(
                    "CREATE TRIGGER fail_marker BEFORE UPDATE OF settings_json ON user_settings BEGIN SELECT RAISE(ABORT,'marker failed'); END"
                )
            with pytest.raises(sqlite3.IntegrityError, match="marker failed"):
                await settle_pendo_deliveries([delivery], context)
            assert (
                read_scheduled_delivery(second_db, "daily_briefing", "1001", "2030-01-01")["state"]
                == "leased"
            )
            assert (
                "last_daily_briefing_date"
                not in second_db.get_user_settings("1001")["settings_json"]
            )
            assert await scheduled_module.send_daily_briefings(context, second_db) == []
            with conn:
                conn.execute("DROP TRIGGER fail_marker")
            await settle_pendo_deliveries([delivery], context)
            assert (
                read_scheduled_delivery(second_db, "daily_briefing", "1001", "2030-01-01")["state"]
                == "sent"
            )
            assert (
                first_db.get_user_settings("1001")["settings_json"]["last_daily_briefing_date"]
                == "2030-01-01"
            )
            assert await scheduled_module.send_daily_briefings(context, second_db) == []

    asyncio.run(run_both())

    first_db.cleanup()
    second_db.cleanup()


def _ledger_row(item_id: str, title: str, ledger_date: str, amount_cents: int) -> dict:
    return {
        "id"              : item_id,
        "owner_id"        : "1001",
        "type"            : "ledger",
        "title"           : title,
        "currency"        : "CNY",
        "amount"          : amount_cents // 100,
        "amount_cents"    : amount_cents,
        "transaction_type": "expense",
        "ledger_category" : "餐饮",
        "ledger_date"     : ledger_date,
    }


@pytest.mark.parametrize(
    ("task", "start", "retry", "period", "routine", "retry_text", "ledger_dates"),
    [
        pytest.param(
            "daily_briefing",
            "2030-01-01T23:59:00+00:00",
            "2030-01-02T00:01:00+00:00",
            "2030-01-01",
            "send_daily_briefings",
            "补发 2030-01-01 每日简报",
            None,
            id="daily_briefing",
        ),
        pytest.param(
            "diary_reminder",
            "2030-01-01T23:59:00+00:00",
            "2030-01-02T00:01:00+00:00",
            "2030-01-01",
            "check_diary_reminders",
            "2030-01-01",
            None,
            id="diary_reminder",
        ),
        pytest.param(
            "weekly_finance_summary",
            "2030-01-06T21:00:00+00:00",
            "2030-01-07T00:01:00+00:00",
            "2030-W01",
            "send_weekly_finance_summaries",
            "本期账目",
            ("2030-01-05", "2030-01-07"),
            id="weekly_finance_summary",
        ),
        pytest.param(
            "month_end_finance_summary",
            "2030-03-31T21:00:00+00:00",
            "2030-04-01T00:01:00+00:00",
            "2030-03",
            "send_month_end_finance_summaries",
            "本期账目",
            ("2030-03-15", "2030-04-01"),
            id="month_end_finance_summary",
        ),
    ],
)
def test_scheduled_retry_preserves_original_period_across_boundary(
    db,
    tmp_path,
    monkeypatch,
    task,
    start,
    retry,
    period,
    routine,
    retry_text,
    ledger_dates,
):
    clock = freeze_pendo_reminder_clock(monkeypatch, datetime.fromisoformat(start))
    db.update_user_settings(
        "1001",
        {
            "timezone"         : "UTC",
            "daily_report_time": "23:59",
            "diary_remind_time": "23:59",
        },
    )
    db.insert_item({"owner_id": "1001", "type": "note", "title": "占位笔记"})
    if ledger_dates is not None:
        # 账目分别落在原周期和重试时所在的新周期：摘要必须只含原周期的那笔。
        in_period, next_period = ledger_dates
        db.insert_item(_ledger_row("in-period", "本期账目", in_period, 10_000))
        db.insert_item(_ledger_row("next-period", "下一期账目", next_period, 99_900))

    run = getattr(scheduled_module, routine)
    with pendo_service_context(db, tmp_path) as context:
        (first,) = asyncio.run(run(context, db))
        asyncio.run(settle_pendo_deliveries([first], context, False))
        assert read_scheduled_delivery(db, task, "1001", period)["state"] == "failed"
        clock.instant = datetime.fromisoformat(retry)
        (second,) = asyncio.run(run(context, db))
        assert first.payload["delivery_key"] == second.payload["delivery_key"]
        assert first.payload["claim_token"] != second.payload["claim_token"]
        assert not asyncio.run(scheduled_module.confirm_delivery(first.payload, context))
        asyncio.run(settle_pendo_deliveries([second], context))
        assert read_scheduled_delivery(db, task, "1001", period)["state"] == "sent"
        assert asyncio.run(run(context, db)) == []
    retry_message = second.message[0]["data"]["text"]
    assert retry_text in retry_message
    if ledger_dates is not None:
        assert "下一期账目" not in retry_message


def test_scheduled_retry_waits_for_lease_and_stops_after_recovery_window(db):
    now = datetime(2030, 1, 1, tzinfo=UTC)
    db.claim_scheduled_delivery("daily_briefing", "1001", "2030-01-01", now=now)
    assert db.get_due_scheduled_delivery_periods("daily_briefing", "1001", now=now) == []
    assert db.get_due_scheduled_delivery_periods(
        "daily_briefing",
        "1001",
        now=now + timedelta(minutes=3),
    ) == ["2030-01-01"]
    assert (
        db.get_due_scheduled_delivery_periods(
            "daily_briefing",
            "1001",
            now=now + timedelta(hours=25),
        )
        == []
    )


def test_item_update_uses_owner_type_and_version_compare_and_swap(db):
    item_id = db.insert_item({"type": "note", "owner_id": "u1", "title": "before"})

    assert db.update_item(
        item_id,
        {"title": "after"},
        owner_id         = "u1",
        item_type        = "note",
        expected_version = 0,
    )
    assert not db.update_item(
        item_id,
        {"title": "stale"},
        owner_id         = "u1",
        item_type        = "note",
        expected_version = 0,
    )
    assert not db.update_item(
        item_id,
        {"title": "wrong type"},
        owner_id         = "u1",
        item_type        = "task",
        expected_version = 1,
    )
    assert db.get_item(item_id, "u1").title == "after"


def test_operation_log_retention_redacts_snapshots_then_deletes_expired_rows(db):
    old = datetime(2030, 1, 1, tzinfo=UTC)
    db.log_operation("u1", "edit_note", details={"old_values": {"content": "secret"}})
    conn = db.get_connection()
    conn.execute(
        "UPDATE operation_logs SET created_at = ?", ((old - timedelta(minutes=10)).isoformat(),)
    )
    conn.commit()

    result = db.prune_operation_logs(now=old, retention_days=90, undo_snapshot_minutes=5)
    row = conn.execute("SELECT details FROM operation_logs").fetchone()
    assert result == {"deleted": 0, "redacted": 1}
    assert "secret" not in row["details"]

    result = db.prune_operation_logs(now=old + timedelta(days=91), retention_days=90)
    assert result["deleted"] == 1


def test_daily_log_prune_preserves_snapshots_inside_active_undo_window(db):
    cleanup_time = datetime(2030, 1, 2, 0, 15, tzinfo=UTC)
    db.log_operation("u1", "edit_note", details={"old_values": {"content": "fresh"}})
    db.log_operation("u1", "edit_note", details={"old_values": {"content": "expired"}})
    conn = db.get_connection()
    rows = conn.execute("SELECT id FROM operation_logs ORDER BY id").fetchall()
    conn.execute(
        "UPDATE operation_logs SET created_at = ? WHERE id = ?",
        ((cleanup_time - timedelta(minutes=4)).isoformat(), rows[0]["id"]),
    )
    conn.execute(
        "UPDATE operation_logs SET created_at = ? WHERE id = ?",
        ((cleanup_time - timedelta(minutes=6)).isoformat(), rows[1]["id"]),
    )
    conn.commit()

    result = db.prune_operation_logs(now=cleanup_time, retention_days=90)
    details = [
        row["details"]
        for row in conn.execute("SELECT details FROM operation_logs ORDER BY id").fetchall()
    ]

    assert result == {"deleted": 0, "redacted": 1}
    assert "fresh" in details[0]
    assert "expired" not in details[1]


def test_concurrent_user_setting_updates_preserve_disjoint_json_keys(db):
    start              = threading.Barrier(2)
    written: list[str] = []

    def write(key: str):
        start.wait()
        db.update_user_settings("u1", {"settings_json": {key: True}})
        written.append(key)

    left = threading.Thread(target=write, args=("feature_a",))
    right = threading.Thread(target=write, args=("feature_b",))
    left.start()
    right.start()
    left.join()
    right.join()

    assert sorted(written) == ["feature_a", "feature_b"]

    settings = db.get_user_settings("u1")
    assert settings["settings_json"].get("feature_a") is True, settings
    assert settings["settings_json"].get("feature_b") is True, settings
    assert settings["version"] == 1


def test_reminder_queue_materializes_utc_and_uses_partial_indexes(db):
    owner_id    = "u-reminder-queue"
    due_time    = "2030-01-01T09:00:00"
    future_time = "2030-01-02T09:00:00"
    db.insert_item(
        {
            "id"          : "due-reminder",
            "type"        : "event",
            "owner_id"    : owner_id,
            "title"       : "due",
            "content"     : "large field must not drive the queue" * 100,
            "start_time"  : "2030-01-01T10:00:00",
            "remind_times": [due_time],
        }
    )
    db.insert_item(
        {
            "id"          : "future-reminder",
            "type"        : "event",
            "owner_id"    : owner_id,
            "title"       : "future",
            "start_time"  : "2030-01-02T10:00:00",
            "remind_times": [future_time],
        }
    )

    rows = (
        db.get_connection()
        .execute("SELECT item_id, fire_at_utc FROM reminder_logs ORDER BY item_id")
        .fetchall()
    )
    assert [(row["item_id"], row["fire_at_utc"]) for row in rows] == [
        ("due-reminder", "2030-01-01T01:00:00+00:00"),
        ("future-reminder", "2030-01-02T01:00:00+00:00"),
    ]

    due = db.get_due_reminder_items(now=datetime(2030, 1, 1, 1, tzinfo=UTC))
    assert [item.id for item in due] == ["due-reminder"]
    assert due[0].content == ""

    pending_plan = (
        db.get_connection()
        .execute(
            """
        EXPLAIN QUERY PLAN
        SELECT item_id FROM reminder_logs
        WHERE sent_at IS NULL AND confirmed_at IS NULL AND fire_at_utc <= ?
        """,
            ("2030-01-01T01:00:00+00:00",),
        )
        .fetchall()
    )
    assert "idx_reminder_logs_pending_fire" in " ".join(str(row[3]) for row in pending_plan)

    seed_sent_reminder(db, "due-reminder", db.get_item("due-reminder", owner_id).remind_times[0])
    repeat_plan = (
        db.get_connection()
        .execute(
            """
        EXPLAIN QUERY PLAN
        SELECT item_id FROM reminder_logs
        WHERE sent_at IS NOT NULL AND confirmed_at IS NULL
        ORDER BY sent_at
        """
        )
        .fetchall()
    )
    assert "idx_reminder_logs_unconfirmed_sent" in " ".join(str(row[3]) for row in repeat_plan)


def test_timezone_change_preserves_canonical_pending_reminder_instant(db):
    owner_id = "u-reminder-timezone-change"
    db.insert_item(
        {
            "id"          : "timezone-reminder",
            "type"        : "task",
            "owner_id"    : owner_id,
            "title"       : "timezone",
            "remind_times": ["2030-01-01T09:00:00"],
        }
    )
    conn = db.get_connection()
    assert (
        conn.execute(
            "SELECT fire_at_utc FROM reminder_logs WHERE item_id = 'timezone-reminder'"
        ).fetchone()[0]
        == "2030-01-01T01:00:00+00:00"
    )

    db.update_user_settings(owner_id, {"timezone": "America/Los_Angeles"})

    assert (
        conn.execute(
            "SELECT fire_at_utc FROM reminder_logs WHERE item_id = 'timezone-reminder'"
        ).fetchone()[0]
        == "2030-01-01T01:00:00+00:00"
    )


def test_prune_reminder_logs_removes_only_expired_confirmed_history(db):
    db.insert_item(
        {
            "id"          : "retention-reminder",
            "type"        : "event",
            "owner_id"    : "u-retention",
            "title"       : "retention",
            "remind_times": ["2030-01-01T09:00:00", "2030-01-02T09:00:00"],
        }
    )
    conn = db.get_connection()
    with conn:
        conn.execute(
            """
            UPDATE reminder_logs SET confirmed_at = '2029-01-01T00:00:00+00:00',
                                     state = 'confirmed'
            WHERE item_id = 'retention-reminder'
              AND remind_time = '2030-01-01T01:00:00+00:00'
            """
        )

    assert db.prune_reminder_logs(before=datetime(2029, 4, 1, tzinfo=UTC)) == 1
    assert [log["remind_time"] for log in db.get_reminder_logs("retention-reminder")] == [
        "2030-01-02T01:00:00+00:00"
    ]


def test_reminder_log_public_producers_reject_noncanonical_keys(db: Database) -> None:
    operations = (
        lambda: db.claim_reminder("guard-item", "2030-01-01T09:00:00"),
        lambda: db.claim_reminder_repeat("guard-item", "2030-01-01T09:00:00", 1),
        lambda: db.complete_reminder_repeat("guard-item", "2030-01-01T09:00:00", "token", 1),
        lambda: db.release_reminder_repeat("guard-item", "2030-01-01T09:00:00", "token", 1),
        lambda: db.complete_reminder_claim("guard-item", "2030-01-01T09:00:00", "token"),
        lambda: db.release_reminder_claim("guard-item", "2030-01-01T09:00:00", "token"),
        lambda: db.confirm_reminder(
            "guard-item",
            remind_time="2030-01-01T09:00:00",
        ),
    )

    for operation in operations:
        with pytest.raises(ValueError, match="remind_time must use UTC"):
            operation()

    assert db.get_reminder_logs("guard-item") == []


def test_unsent_confirmation_normalizes_a_legacy_reminder_key(db: Database) -> None:
    owner_id = "guard-owner"
    item_id  = "guarded-confirm-event"
    db.insert_item(
        {
            "id"          : item_id,
            "owner_id"    : owner_id,
            "type"        : "event",
            "title"       : "旧提醒",
            "timezone"    : "America/Los_Angeles",
            "start_time"  : "2020-01-02T09:00:00",
            "remind_times": ["2020-01-01T09:00:00"],
        }
    )
    connection = db.get_connection()
    with connection:
        connection.execute("DELETE FROM reminder_logs WHERE item_id = ?", (item_id,))
        connection.execute(
            "UPDATE items SET remind_times = ? WHERE id = ?",
            ('["2020-01-01T09:00:00"]', item_id),
        )

    assert db.confirm_reminder(item_id, owner_id=owner_id)["status"] == "success"
    assert db.get_reminder_logs(item_id)[0]["remind_time"] == "2020-01-01T17:00:00+00:00"
