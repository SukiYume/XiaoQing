"""定时任务锁、周期消息和投递状态。"""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from core.app import XiaoQingApp
from core.channels.onebot.transport import OneBotActionOutcomeUnknown
from core.sdk.interfaces import DeliveryTarget, PluginCapabilities
from plugins.pendo import main as pendo_main
from plugins.pendo.commands import scheduled
from plugins.pendo.config import PendoConfig
from plugins.pendo.services.db import Database
from plugins.pendo.services.reminder import ReminderService
from tests.helpers import private_scope
from tests.helpers.app_test_support import attach_test_channel, deliver_schedule, load_test_plugin
from tests.helpers.companion_test_support import CompanionHarness, absent_companion
from tests.helpers.pendo_test_support import (
    freeze_pendo_reminder_clock,
    insert_item,
    insert_record,
    pendo_context,
    pendo_service_context,
    read_scheduled_delivery,
    settle_pendo_deliveries,
)


@pytest.fixture
def service_context(db, tmp_path):
    """定时入口、命名回执与测试共用同一个数据库。"""

    with pendo_service_context(db, tmp_path) as context:
        yield context


def _seed_note(db, owner_id: str) -> None:
    """定时任务只处理至少有一条数据的用户。"""

    insert_item(db, owner_id, "note", f"笔记{owner_id}")


def _set_schedule(db, owner_id: str, timezone_name: str) -> None:
    db.update_user_settings(
        owner_id,
        {
            "timezone"         : timezone_name,
            "daily_report_time": "08:00",
            "diary_remind_time": "21:30",
            "quiet_hours_start": "23:00",
            "quiet_hours_end"  : "07:00",
        },
    )


def _seed_demo_owners(db) -> None:
    """一个早已过期、一个远未过期的 Web 演示用户，各有一条笔记。"""

    for owner_id, expires_at in (
        ("demo_web_expired", "2020-01-01T00:00:00"),
        ("demo_web_active", "2999-01-01T00:00:00"),
    ):
        db.update_user_settings(
            owner_id, {"settings_json": {"demo_mode": True, "demo_expires_at": expires_at}}
        )
        _seed_note(db, owner_id)


def _assert_only_active_demo_owner_remains(db) -> None:
    assert db.get_items("demo_web_expired", filters={"type": "note"}, limit=10) == []
    assert db.get_user_settings("demo_web_expired")["settings_json"].get("demo_mode") is not True
    assert len(db.get_items("demo_web_active", filters={"type": "note"}, limit=10)) == 1
    assert db.get_user_settings("demo_web_active")["settings_json"]["demo_mode"] is True


class TestScheduledTasks:
    def test_daily_briefing_respects_user_timezone_and_configured_time(
        self, db, service_context, monkeypatch
    ):
        # 2030-01-01 08:00（上海）；同一时刻纽约是 2029-12-31 19:00。
        freeze_pendo_reminder_clock(monkeypatch, datetime(2030, 1, 1, 0, 0, tzinfo=UTC))
        for owner_id, timezone_name, start_time in (
            ("qq:1001", "Asia/Shanghai", "2030-01-01T09:30:00"),
            ("qq:1002", "America/New_York", "2029-12-31T09:30:00"),
        ):
            _set_schedule(db, owner_id, timezone_name)
            db.update_user_settings(owner_id, {"settings_json": {"daily_briefing_enabled": True}})
            insert_item(db, owner_id, "event", f"晨跑{owner_id}", start_time=start_time)
        result = asyncio.run(pendo_main.scheduled_daily_briefing(service_context))

        sent = asyncio.run(settle_pendo_deliveries(result, service_context))
        assert [delivery.target.user_id for delivery in sent] == ["1001"]
        assert "晨跑qq:1001" in sent[0].message[0]["data"]["text"]
        assert (
            db.get_user_settings("qq:1001")["settings_json"]["last_daily_briefing_date"]
            == "2030-01-01"
        )
        assert "last_daily_briefing_date" not in db.get_user_settings("qq:1002")["settings_json"]

    def test_migrate_todos_returns_private_delivery(self, db, service_context, monkeypatch):
        # 2030-01-02 00:05（上海）：昨天的未完成待办顺延到今天。
        freeze_pendo_reminder_clock(monkeypatch, datetime(2030, 1, 1, 16, 5, tzinfo=UTC))
        task_id = insert_item(
            db, "qq:1001", "task", "昨天没做完", status="open", plan_date="2030-01-01"
        )

        result = asyncio.run(pendo_main.scheduled_migrate_todos(service_context))

        assert len(result) == 1
        assert result[0].target.user_id == "1001"
        assert not result[0].settle
        assert db.get_item(task_id, "qq:1001").plan_date == "2030-01-02"

    def test_diary_reminder_respects_user_timezone_and_existing_diary(
        self, db, service_context, monkeypatch
    ):
        # 2030-01-01 21:30（上海）；同一时刻纽约是 08:30。
        freeze_pendo_reminder_clock(monkeypatch, datetime(2030, 1, 1, 13, 30, tzinfo=UTC))
        for owner_id, timezone_name in (
            ("qq:2001", "Asia/Shanghai"),
            ("qq:2002", "Asia/Shanghai"),
            ("qq:2003", "America/New_York"),
        ):
            _set_schedule(db, owner_id, timezone_name)
            _seed_note(db, owner_id)
        insert_item(db, "qq:2002", "diary", "已写日记", diary_date="2030-01-01")
        result = asyncio.run(pendo_main.scheduled_diary_reminder(service_context))

        sent = asyncio.run(settle_pendo_deliveries(result, service_context))
        assert [delivery.target.user_id for delivery in sent] == ["2001"]

    def test_diary_reminder_catches_up_only_what_the_scheduler_missed(
        self, db, service_context, monkeypatch
    ):
        """上次检查之后才到的 21:30 是停机错过的，照常补发；检查时就已经过了的（这时才开始用 Pendo）当天不补。"""

        def remind(day: int, local_time: str) -> list[str]:
            """上海时间 2030-01-``day`` ``local_time`` 跑一轮日记提醒，返回收到提醒的用户。"""

            hour, minute = map(int, local_time.split(":"))
            clock.instant = datetime(2030, 1, day, hour - 8, minute, tzinfo=UTC)
            result = asyncio.run(pendo_main.scheduled_diary_reminder(service_context))
            sent   = asyncio.run(settle_pendo_deliveries(result, service_context))
            return sorted(delivery.target.user_id for delivery in sent)

        clock = freeze_pendo_reminder_clock(monkeypatch, datetime(2030, 1, 1, tzinfo=UTC))
        for owner_id in ("qq:2001", "qq:2002"):
            _set_schedule(db, owner_id, "Asia/Shanghai")
        _seed_note(db, "qq:2001")
        assert remind(1, "21:00") == []
        # 21:00 之后停机，22:00 恢复：停机时到的 21:30 照常补发
        assert remind(1, "22:00") == ["2001"]
        # 22:07 才开始用 Pendo：21:30 在上次检查前就过了，当天不补发
        _seed_note(db, "qq:2002")
        assert remind(1, "22:08") == []

        # 有用户出错的几轮不算检查过，修好后还能补上他当天的提醒
        conn = db.get_connection()
        with conn:
            conn.execute(
                "CREATE TRIGGER fail_claim BEFORE INSERT ON scheduled_delivery_outbox "
                "WHEN NEW.owner_id = 'qq:2002' BEGIN SELECT RAISE(ABORT, 'database locked'); END"
            )
        assert remind(2, "21:30") == ["2001"]
        assert remind(2, "21:33") == []
        with conn:
            conn.execute("DROP TRIGGER fail_claim")
        assert remind(2, "21:36") == ["2002"]

    def test_demo_cleanup_scheduled_handler_purges_the_runtime_database(self, db, service_context):
        _seed_demo_owners(db)

        result = asyncio.run(pendo_main.scheduled_cleanup_demo_data(service_context))

        assert result == []
        _assert_only_active_demo_owner_remains(db)

    def test_daily_prune_drops_only_confirmed_reminders_older_than_the_retention(
        self, db, service_context, monkeypatch
    ):
        freeze_pendo_reminder_clock(monkeypatch, datetime(2030, 6, 1, tzinfo=UTC))
        insert_item(
            db,
            "qq:1001",
            "event",
            "保留期",
            id           = "retention-event",
            remind_times = ["2030-01-01T09:00:00", "2030-05-30T09:00:00", "2030-05-31T09:00:00"],
        )
        with db.get_connection() as conn:
            for remind_time in ("2030-01-01T01:00:00+00:00", "2030-05-30T01:00:00+00:00"):
                conn.execute(
                    "UPDATE reminder_logs SET confirmed_at = ?, state = 'confirmed' "
                    "WHERE item_id = 'retention-event' AND remind_time = ?",
                    (remind_time, remind_time),
                )

        assert asyncio.run(pendo_main.scheduled_prune_operation_logs(service_context)) == []

        kept = [row["remind_time"] for row in db.get_reminder_logs("retention-event")]
        assert kept == ["2030-05-30T01:00:00+00:00", "2030-05-31T01:00:00+00:00"]


# ──────────────────── 主动素材 ────────────────────

OWNER = "qq:1001"  # 账本开着的 QQ 用户，时区默认上海


def _companion_world(db, monkeypatch, instant: datetime):
    """Pendo 的时钟停在 ``instant``，账本的时钟（``time.time``）跟着它走；上下文带着账本能力。"""

    clock = freeze_pendo_reminder_clock(monkeypatch, instant)
    monkeypatch.setattr(time, "time", lambda: clock.instant.timestamp())
    _set_schedule(db, OWNER, "Asia/Shanghai")
    return clock


def _run_with_ledger(
    db, data_dir, harness: CompanionHarness, entry=pendo_main.scheduled_daily_briefing
):
    """Pendo 用 ``harness`` 的账本（插件装着）跑一次定时入口 ``entry``，返回这次发出的模板消息动作。"""

    with pendo_service_context(
        db,
        data_dir,
        capabilities=PluginCapabilities(companion=harness.service("pendo")),
        list_plugins=lambda: ["pendo", "xiaoqing_companion"],
    ) as context:
        return asyncio.run(entry(context))


# 简报交给小青之后两边在到期边界上的先后（时刻是 2030-01-01 的 UTC：设定的简报时刻 00:00，02:00 过期），
class TestCompanionMaterial:
    """提醒照旧发，同时把这件事递进所有者私聊的账本；每日简报和日记提醒采用二选一：账本开着交给小青，否则发模板。"""

    def test_first_reminder_offers_the_item_once_with_its_due_time(self, db, tmp_path, monkeypatch):
        clock = _companion_world(db, monkeypatch, datetime(2030, 1, 1, 1, 0, tzinfo=UTC))
        harness = CompanionHarness(tmp_path / "companion", private_scope(1001))
        meeting = insert_item(
            db,
            OWNER,
            "event",
            "组会",
            start_time   = "2030-01-01T10:00:00",
            end_time     = "2030-01-01T11:00:00",
            location     = "A302",
            remind_times = ["2030-01-01T09:00:00", "2030-01-01T09:30:00"],
        )
        insert_item(
            db,
            OWNER,
            "event",
            "答辩彩排",
            start_time = "2030-01-01T10:30:00",
            end_time   = "2030-01-01T11:30:00",
        )
        demo = {"owner_id": "demo_web_active", "type": "event", "title": "演示日程"}
        insert_record(
            db,
            {**demo, "start_time": "2030-01-01T10:00:00", "remind_times": ["2030-01-01T09:00:00"]},
        )

        with pendo_service_context(
            db, tmp_path, capabilities=PluginCapabilities(companion=harness.service("pendo"))
        ) as context:
            result = asyncio.run(pendo_main.scheduled(context))
            clock.instant = datetime(2030, 1, 1, 1, 30, tzinfo=UTC)
            asyncio.run(pendo_main.scheduled(context))

        assert {action.target.user_id for action in result} == {"1001"}, "提醒照旧"
        (offer,) = harness.inbox(private_scope(1001))
        starts_at = datetime(2030, 1, 1, 2, 0, tzinfo=UTC).timestamp()
        assert (offer["source"], offer["kind"], offer["title"]) == ("pendo", "event", "组会")
        assert offer["tags"] == ["schedule"]
        stored = db.get_item(meeting).start_time
        assert offer["dedupe_key"] == f"{meeting}@{stored}", "两个提醒点只递一次"
        assert offer["due_at"] == starts_at
        assert offer["expires_at"] == starts_at + 2 * 3600
        assert "A302" in offer["detail"] and "和「答辩彩排」时间重叠" in offer["detail"]
        assert "/pendo confirm" not in offer["detail"]

    def test_open_ledger_takes_briefing_and_diary_reminder_without_template_fallback(
        self, db, tmp_path, monkeypatch
    ):
        clock = _companion_world(db, monkeypatch, datetime(2030, 1, 1, 0, 0, tzinfo=UTC))
        harness = CompanionHarness(tmp_path / "companion", private_scope(1001))
        insert_item(db, OWNER, "event", "晨跑", start_time="2030-01-01T09:30:00")

        # 账本开着时直接交给小青说，Pendo 记为完成、不再补发模板
        assert _run_with_ledger(db, tmp_path, harness) == []
        (offer,) = harness.inbox(private_scope(1001))
        assert (offer["kind"], offer["dedupe_key"]) == ("briefing", "daily_briefing:2030-01-01")
        assert offer["tags"] == ["briefing"]
        assert offer["due_at"] == clock.instant.timestamp()
        assert offer["expires_at"] == clock.instant.timestamp() + 2 * 3600
        assert "晨跑" in offer["detail"]
        marker = db.get_user_settings(OWNER)["settings_json"]["last_daily_briefing_date"]
        assert marker == "2030-01-01"

        # 过了两小时再次调度也不会补发模板简报
        clock.instant = datetime(2030, 1, 1, 2, 1, tzinfo=UTC)
        assert _run_with_ledger(db, tmp_path, harness) == []

        # 21:30 还没写日记：日记提醒也交给小青说，同样只留两小时
        clock.instant = datetime(2030, 1, 1, 13, 30, tzinfo=UTC)
        diary_reminder = pendo_main.scheduled_diary_reminder
        assert _run_with_ledger(db, tmp_path, harness, diary_reminder) == []
        (offer,) = harness.inbox(private_scope(1001))
        assert (offer["kind"], offer["dedupe_key"]) == ("diary", "diary_reminder:2030-01-01")
        assert offer["due_at"] == clock.instant.timestamp()
        assert offer["expires_at"] == clock.instant.timestamp() + 2 * 3600
        marker = db.get_user_settings(OWNER)["settings_json"]["last_diary_remind_date"]
        assert marker == "2030-01-01"

    def test_unavailable_companion_falls_back_immediately_to_template(
        self, db, tmp_path, monkeypatch
    ):
        _companion_world(db, monkeypatch, datetime(2030, 1, 1, 0, 0, tzinfo=UTC))
        harness      = CompanionHarness(tmp_path / "companion", private_scope(1001))
        harness.down = True
        insert_item(db, OWNER, "event", "晨跑", start_time="2030-01-01T09:30:00")

        sent = _run_with_ledger(db, tmp_path, harness)
        assert [action.target.user_id for action in sent] == ["1001"]
        assert "晨跑" in sent[0].message[0]["data"]["text"]

    def test_day_summary_reports_today_load_and_whether_she_is_busy(
        self, db, tmp_path, monkeypatch
    ):
        clock = _companion_world(db, monkeypatch, datetime(2030, 1, 1, 0, 0, tzinfo=UTC))
        insert_item(db, OWNER, "event", "晨跑", start_time="2030-01-01T09:30:00")
        insert_item(
            db,
            OWNER,
            "event",
            "组会",
            start_time = "2030-01-01T13:00:00",
            end_time   = "2030-01-01T15:00:00",
        )
        insert_item(db, OWNER, "task", "写周报", status="open", deadline_at="2030-01-01T18:00:00")

        def summary_at(local_time: str) -> dict:
            """上海时间 2030-01-01 ``local_time``（``HH:MM``）时的摘要。"""

            hour, minute = map(int, local_time.split(":"))
            clock.instant = datetime(2030, 1, 1, hour - 8, minute, tzinfo=UTC)
            with pendo_service_context(db, tmp_path) as context:
                return asyncio.run(pendo_main.day_summary({"scope": private_scope(1001)}, context))

        morning = summary_at("08:00")
        assert (morning["date"], morning["event_count"], morning["open_tasks"]) == (
            "2030-01-01",
            2,
            1,
        )
        assert morning["upcoming"] == [
            {"time": "09:30", "title": "晨跑"},
            {"time": "13:00", "title": "组会"},
        ]

        # 下一场 30 分钟之内开始，或有日程正在进行（没写结束时间的按一小时）时忙；结束的那一刻起不算
        busy = {}
        for local_time in ("08:00", "09:10", "09:45", "10:31", "14:00", "15:00"):
            summary          = summary_at(local_time)
            busy[local_time] = (summary["busy_now"], summary["next_event_in_minutes"])
        assert busy == {
            "08:00": (False, 90),
            "09:10": (True, 20),
            "09:45": (True, 195),
            "10:31": (False, 149),
            "14:00": (True, None),
            "15:00": (False, None),
        }
        with pendo_service_context(db, tmp_path) as context:
            assert "error" in asyncio.run(pendo_main.day_summary({"scope": "g123"}, context))

    @pytest.mark.parametrize("setup", ["not_declared", "plugin_absent", "ledger_off"])
    def test_without_an_open_ledger_the_briefing_and_reminders_are_unchanged(
        self, db, tmp_path, monkeypatch, setup
    ):
        clock = _companion_world(db, monkeypatch, datetime(2030, 1, 1, 0, 0, tzinfo=UTC))
        harness = CompanionHarness(tmp_path / "companion")
        companion, installed = {
            "not_declared" : (None, ["pendo"]),
            "plugin_absent": (absent_companion("pendo"), ["pendo"]),
            "ledger_off"   : (harness.service("pendo"), ["pendo", "xiaoqing_companion"]),
        }[setup]
        insert_item(
            db,
            OWNER,
            "event",
            "晨跑",
            start_time   = "2030-01-01T09:30:00",
            remind_times = ["2030-01-01T08:00:00"],
        )

        with pendo_service_context(
            db,
            tmp_path,
            capabilities=PluginCapabilities(companion=companion),
            list_plugins=lambda: installed,
        ) as context:
            sent = asyncio.run(pendo_main.scheduled_daily_briefing(context))
            sent.extend(asyncio.run(pendo_main.scheduled(context)))
            clock.instant = datetime(2030, 1, 1, 13, 30, tzinfo=UTC)
            sent.extend(asyncio.run(pendo_main.scheduled_diary_reminder(context)))

        texts = [action.message[0]["data"]["text"] for action in sent]
        assert len(texts) == 3 and "早上好" in texts[0] and "⏰ 提醒" in texts[1]
        assert not harness.context.data_dir.exists()


@pytest.mark.parametrize(
    ("outcome", "state"), [(True, "sent"), (False, "pending"), (None, "claimed")]
)
async def test_core_delivers_owner_reminder_and_settles_lease(
    db, tmp_path, temp_app_root, monkeypatch, outcome, state
):
    fire = datetime(2030, 1, 1, 9, tzinfo=UTC)
    freeze_pendo_reminder_clock(monkeypatch, fire)
    db.update_user_settings("qq:1001", {"timezone": "UTC"})
    event = insert_item(
        db,
        "qq:1001",
        "event",
        "owner reminder",
        start_time   = fire.isoformat(),
        remind_times = [fire.isoformat()],
    )
    actions = []

    async def transport(action):
        actions.append(action)
        if outcome is None:
            raise OneBotActionOutcomeUnknown("transport closed after write")
        return outcome

    app     = XiaoQingApp(temp_app_root)
    adapter = attach_test_channel(app)
    name    = "reminder_receipts"
    try:
        await load_test_plugin(
            app, name, "from plugins.pendo.main import confirm_delivery, settle_delivery"
        )
        adapter.ws_client = SimpleNamespace(connected=lambda: True, send_action=transport)
        principal = app.identity_service.issue(
            kind="scheduled_system", schedule_delivery="targeted"
        )
        with pendo_service_context(
            db, tmp_path, event={"message_type": "group", "group_id": 2002}
        ) as context:
            (delivery,) = await pendo_main.scheduled(context)
            assert delivery.target == DeliveryTarget("private", 1001)
            assert db.get_reminder_logs(event)[0]["state"] == "claimed"
            await deliver_schedule(app, name, [delivery], principal)
            assert await pendo_main.scheduled(context) == []
        (action,) = actions
        assert action.target == DeliveryTarget("private", 1001)
        assert "owner reminder" in action.segments[0].data["text"]
        (row,) = db.get_reminder_logs(event)
        assert row["state"] == state
        assert bool(row["sent_at"]) is (outcome is True)
        if outcome is False:
            assert datetime.fromisoformat(row["next_attempt_at"]) == fire + timedelta(
                seconds=PendoConfig.REMINDER_REPEAT_INTERVAL_SECONDS
            )
    finally:
        await app.plugin_manager.unload_plugin(name)
        await app.scheduler.shutdown_async()


@pytest.mark.parametrize(
    ("outcome", "state"), [(True, "sent"), (False, "failed"), (None, "leased")]
)
async def test_daily_marker_and_lease_follow_transport_result(
    db, tmp_path, monkeypatch, outcome, state
):
    fire = datetime(2030, 1, 1, tzinfo=UTC)
    freeze_pendo_reminder_clock(monkeypatch, fire)
    db.update_user_settings("qq:1001", {"timezone": "UTC", "daily_report_time": "00:00"})
    insert_item(db, "qq:1001", "note", "用户笔记")
    with pendo_service_context(db, tmp_path) as context:
        (delivery,) = await pendo_main.scheduled_daily_briefing(context)
        assert (
            db.get_user_settings("qq:1001")["settings_json"].get("last_daily_briefing_date") is None
        )
        await settle_pendo_deliveries([delivery], context, outcome)
        row = read_scheduled_delivery(db, "daily_briefing", "qq:1001", "2030-01-01")
        assert row["state"] == state
        assert bool(row["sent_at"]) is (outcome is True)
        marker = db.get_user_settings("qq:1001")["settings_json"].get("last_daily_briefing_date")
        assert marker == ("2030-01-01" if outcome is True else None)
        if outcome is not False:
            assert await pendo_main.scheduled_daily_briefing(context) == []


async def test_invalid_reminder_owner_releases_claim(db, monkeypatch):
    """演示空间的所有者没有私聊地址，已领取的提醒不能滞留到租约超时。"""

    fire = datetime(2030, 1, 1, tzinfo=UTC)
    freeze_pendo_reminder_clock(monkeypatch, fire)
    event = insert_item(
        db,
        "demo_web_TEST",
        "event",
        "演示日程",
        start_time   = fire.isoformat(),
        remind_times = [fire.isoformat()],
    )

    assert await scheduled.check_reminders(pendo_context(), db, ReminderService(db)) == []
    (row,) = db.get_reminder_logs(event)
    assert (row["state"], row["sent_at"], row["claim_expires_at"]) == ("pending", None, None)


async def test_restart_after_scheduler_downtime_replays_due_reminders_once(tmp_path, monkeypatch):
    start = datetime(2030, 1, 1, 12, tzinfo=UTC)
    clock = freeze_pendo_reminder_clock(monkeypatch, start)
    file  = str(tmp_path / "reminders.db")
    db    = Database(file)
    try:
        db.update_user_settings("qq:1001", {"timezone": "UTC"})
        with pendo_service_context(db, tmp_path) as context:
            assert await pendo_main.scheduled(context) == []
        due = (start + timedelta(minutes=10)).isoformat()
        item = insert_item(db, "qq:1001", "event", "午间提醒", start_time=due, remind_times=[due])
    finally:
        db.cleanup()
    resumed = Database(file)
    try:
        clock.instant = start + timedelta(minutes=30)
        with pendo_service_context(resumed, tmp_path) as context:
            (delivery,) = await pendo_main.scheduled(context)
            assert delivery.target == DeliveryTarget("private", 1001)
            await settle_pendo_deliveries([delivery], context, True)
            assert resumed.get_reminder_logs(item)[0]["state"] == "sent"
            assert await pendo_main.scheduled(context) == []
    finally:
        resumed.cleanup()
