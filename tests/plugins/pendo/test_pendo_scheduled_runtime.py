"""定时任务锁、周期消息和投递状态。"""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from plugins.pendo import main as pendo_main
from plugins.pendo.commands import scheduled as scheduled_module
from tests.helpers.companion_test_support import CompanionHarness, absent_companion
from tests.helpers.pendo_test_support import (
    freeze_pendo_reminder_clock,
    pendo_service_context,
    settle_pendo_deliveries,
)


@pytest.fixture
def pendo_context(db, tmp_path):
    """定时入口、命名回执与测试共用同一个数据库。"""

    with pendo_service_context(db, tmp_path) as context:
        yield context


def _seed_note(db, owner_id: str) -> None:
    """定时任务只处理至少有一条数据的用户。"""

    db.insert_item({"owner_id": owner_id, "type": "note", "title": f"笔记{owner_id}"})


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
            owner_id,
            {"settings_json": {"demo_mode": True, "demo_expires_at": expires_at}},
        )
        _seed_note(db, owner_id)


def _assert_only_active_demo_owner_remains(db) -> None:
    assert db.get_items("demo_web_expired", filters={"type": "note"}, limit=10) == []
    assert db.get_user_settings("demo_web_expired")["settings_json"].get("demo_mode") is not True
    assert len(db.get_items("demo_web_active", filters={"type": "note"}, limit=10)) == 1
    assert db.get_user_settings("demo_web_active")["settings_json"]["demo_mode"] is True


class TestScheduledTasks:
    def test_daily_briefing_respects_user_timezone_and_configured_time(
        self, db, pendo_context, monkeypatch
    ):
        # 2030-01-01 08:00（上海）；同一时刻纽约是 2029-12-31 19:00。
        freeze_pendo_reminder_clock(monkeypatch, datetime(2030, 1, 1, 0, 0, tzinfo=UTC))
        for owner_id, timezone_name, start_time in (
            ("1001", "Asia/Shanghai", "2030-01-01T09:30:00"),
            ("1002", "America/New_York", "2029-12-31T09:30:00"),
        ):
            _set_schedule(db, owner_id, timezone_name)
            db.update_user_settings(owner_id, {"settings_json": {"daily_briefing_enabled": True}})
            db.insert_item(
                {
                    "owner_id"  : owner_id,
                    "type"      : "event",
                    "title"     : f"晨跑{owner_id}",
                    "start_time": start_time,
                }
            )
        result = asyncio.run(pendo_main.scheduled_daily_briefing(pendo_context))

        sent = asyncio.run(settle_pendo_deliveries(result, pendo_context))
        assert [delivery.target.user_id for delivery in sent] == [1001]
        assert "晨跑1001" in sent[0].message[0]["data"]["text"]
        assert (
            db.get_user_settings("1001")["settings_json"]["last_daily_briefing_date"]
            == "2030-01-01"
        )
        assert "last_daily_briefing_date" not in db.get_user_settings("1002")["settings_json"]

    def test_generate_daily_briefing_includes_today_multi_node_leaf_events(
        self, tmp_path, monkeypatch
    ):
        from plugins.pendo.models.item import EventItem
        from plugins.pendo.services.db import Database

        freeze_pendo_reminder_clock(
            monkeypatch, datetime.fromisoformat("2030-01-02T08:00:00+08:00")
        )

        db = Database(str(tmp_path / "pendo_briefing_milestone.db"))

        try:
            db.create_event_collection(
                {
                    "id"        : "milebrief",
                    "owner_id"  : "u1",
                    "kind"      : "multi_node",
                    "title"     : "学术会议",
                    "category"  : "未分类",
                    "start_time": "2030-01-01T09:00:00",
                    "end_time"  : "2030-01-03T18:00:00",
                }
            )
            event = EventItem(
                owner_id              = "u1",
                title                 = "主会场报告",
                start_time            = "2030-01-02T10:30:00",
                remind_times          = [],
                event_role            = "multi_node_child",
                event_collection_id   = "milebrief",
                event_collection_kind = "multi_node",
                event_index           = 2,
                event_node_key        = "m02",
                created_at            = "2030-01-01T00:00:00",
                updated_at            = "2030-01-01T00:00:00",
            )
            db.insert_item(event, "milebrief_m02")

            briefing = asyncio.run(scheduled_module._generate_briefing_content("u1", db))

            assert "🗓️ 今日日程" in briefing
            assert "10:30 学术会议 · 主会场报告" in briefing
            assert "报到" not in briefing
            assert "闭幕" not in briefing
            assert "今日暂无日程安排" not in briefing
        finally:
            db.cleanup()

    def test_generate_daily_briefing_ignores_malformed_overdue_deadline(self):
        from plugins.pendo.models.item import TaskItem

        overdue = TaskItem(owner_id="1001", title="旧数据", deadline_at="not-an-iso-time")
        db = SimpleNamespace(
            get_briefing_items=lambda *_args: ([], [], [overdue]),
        )

        briefing = asyncio.run(scheduled_module._generate_briefing_content("1001", db))

        assert "⚠️ 逾期待办 (1项):" in briefing
        assert "(截止:" not in briefing

    def test_migrate_todos_returns_private_delivery(self, db, pendo_context, monkeypatch):
        # 2030-01-02 00:05（上海）：昨天的未完成待办顺延到今天。
        freeze_pendo_reminder_clock(monkeypatch, datetime(2030, 1, 1, 16, 5, tzinfo=UTC))
        task_id = db.insert_item(
            {
                "owner_id" : "1001",
                "type"     : "task",
                "title"    : "昨天没做完",
                "status"   : "open",
                "plan_date": "2030-01-01",
            }
        )

        result = asyncio.run(pendo_main.scheduled_migrate_todos(pendo_context))

        assert len(result) == 1
        assert result[0].target.user_id == 1001
        assert not result[0].settle
        assert db.get_item(task_id, "1001").plan_date == "2030-01-02"

    def test_diary_reminder_respects_user_timezone_and_existing_diary(
        self, db, pendo_context, monkeypatch
    ):
        # 2030-01-01 21:30（上海）；同一时刻纽约是 08:30。
        freeze_pendo_reminder_clock(monkeypatch, datetime(2030, 1, 1, 13, 30, tzinfo=UTC))
        for owner_id, timezone_name in (
            ("2001", "Asia/Shanghai"),
            ("2002", "Asia/Shanghai"),
            ("2003", "America/New_York"),
        ):
            _set_schedule(db, owner_id, timezone_name)
            _seed_note(db, owner_id)
        db.insert_item(
            {
                "owner_id"  : "2002",
                "type"      : "diary",
                "title"     : "已写日记",
                "diary_date": "2030-01-01",
            }
        )
        result = asyncio.run(pendo_main.scheduled_diary_reminder(pendo_context))

        sent = asyncio.run(settle_pendo_deliveries(result, pendo_context))
        assert [delivery.target.user_id for delivery in sent] == [2001]

    def test_demo_cleanup_scheduled_handler_purges_the_runtime_database(self, db, pendo_context):
        _seed_demo_owners(db)

        result = asyncio.run(pendo_main.scheduled_cleanup_demo_data(pendo_context))

        assert result == []
        _assert_only_active_demo_owner_remains(db)

    def test_reminder_scheduled_handler_uses_the_shared_services(
        self, db, pendo_context, monkeypatch
    ):
        # 2030-01-01 09:00（上海）到点的提醒。
        freeze_pendo_reminder_clock(monkeypatch, datetime(2030, 1, 1, 1, 0, tzinfo=UTC))
        db.insert_item(
            {
                "owner_id"    : "1001",
                "type"        : "event",
                "title"       : "到点提醒",
                "start_time"  : "2030-01-01T10:00:00",
                "remind_times": ["2030-01-01T09:00:00"],
            }
        )

        result = asyncio.run(pendo_main.scheduled(pendo_context))

        assert len(result) == 1
        assert result[0].target.user_id == 1001
        assert "到点提醒" in result[0].message[0]["data"]["text"]


# ──────────────────── 主动素材 ────────────────────

OWNER = "1001"  # 账本开着的 QQ 用户，时区默认上海


def _companion_world(db, monkeypatch, instant: datetime):
    """Pendo 的时钟停在 ``instant``，账本的时钟（``time.time``）跟着它走；上下文带着账本能力。"""

    clock = freeze_pendo_reminder_clock(monkeypatch, instant)
    monkeypatch.setattr(time, "time", lambda: clock.instant.timestamp())
    _set_schedule(db, OWNER, "Asia/Shanghai")
    return clock


def _run_briefing(db, data_dir, harness: CompanionHarness):
    """Pendo 用 ``harness`` 的账本（插件装着）跑一次每日简报的定时检查，返回这次发出的模板简报动作。"""

    with pendo_service_context(
        db,
        data_dir,
        capabilities=SimpleNamespace(companion=harness.service("pendo")),
        list_plugins=lambda: ["pendo", "xiaoqing_companion"],
    ) as context:
        return asyncio.run(pendo_main.scheduled_daily_briefing(context))


# 简报交给小青之后两边在到期边界上的先后（时刻是 2030-01-01 的 UTC：设定的简报时刻 00:00，02:00 过期），
class TestCompanionMaterial:
    """提醒照旧发，同时把这件事递进所有者私聊的账本；每日简报采用二选一：账本开着交给小青，否则发模板。"""

    def test_first_reminder_offers_the_item_once_with_its_due_time(self, db, tmp_path, monkeypatch):
        clock = _companion_world(db, monkeypatch, datetime(2030, 1, 1, 1, 0, tzinfo=UTC))
        harness = CompanionHarness(tmp_path / "companion", f"u{OWNER}")
        meeting = db.insert_item(
            {
                "owner_id"    : OWNER,
                "type"        : "event",
                "title"       : "组会",
                "start_time"  : "2030-01-01T10:00:00",
                "end_time"    : "2030-01-01T11:00:00",
                "location"    : "A302",
                "remind_times": ["2030-01-01T09:00:00", "2030-01-01T09:30:00"],
            }
        )
        db.insert_item(
            {
                "owner_id"  : OWNER,
                "type"      : "event",
                "title"     : "答辩彩排",
                "start_time": "2030-01-01T10:30:00",
                "end_time"  : "2030-01-01T11:30:00",
            }
        )
        demo = {"owner_id": "demo_web_active", "type": "event", "title": "演示日程"}
        db.insert_item(
            {**demo, "start_time": "2030-01-01T10:00:00", "remind_times": ["2030-01-01T09:00:00"]}
        )

        with pendo_service_context(
            db, tmp_path, capabilities=SimpleNamespace(companion=harness.service("pendo"))
        ) as context:
            result = asyncio.run(pendo_main.scheduled(context))
            clock.instant = datetime(2030, 1, 1, 1, 30, tzinfo=UTC)
            asyncio.run(pendo_main.scheduled(context))

        assert {action.target.user_id for action in result} == {int(OWNER)}, "提醒照旧"
        (offer,) = harness.inbox(f"u{OWNER}")
        starts_at = datetime(2030, 1, 1, 2, 0, tzinfo=UTC).timestamp()
        assert (offer["source"], offer["kind"], offer["title"]) == ("pendo", "event", "组会")
        assert offer["tags"] == ["schedule"]
        stored = db.get_item(meeting).start_time
        assert offer["dedupe_key"] == f"{meeting}@{stored}", "两个提醒点只递一次"
        assert offer["due_at"] == starts_at
        assert offer["expires_at"] == starts_at + 2 * 3600
        assert "A302" in offer["detail"] and "和「答辩彩排」时间重叠" in offer["detail"]
        assert "/pendo confirm" not in offer["detail"]

    def test_open_ledger_takes_daily_briefing_without_template_fallback(
        self, db, tmp_path, monkeypatch
    ):
        clock = _companion_world(db, monkeypatch, datetime(2030, 1, 1, 0, 0, tzinfo=UTC))
        harness = CompanionHarness(tmp_path / "companion", f"u{OWNER}")
        db.insert_item(
            {
                "owner_id"  : OWNER,
                "type"      : "event",
                "title"     : "晨跑",
                "start_time": "2030-01-01T09:30:00",
            }
        )

        # 账本开着时直接交给小青说，Pendo 记为完成、不再补发模板
        assert _run_briefing(db, tmp_path, harness) == []
        (offer,) = harness.inbox(f"u{OWNER}")
        assert (offer["kind"], offer["dedupe_key"]) == ("briefing", "daily_briefing:2030-01-01")
        assert offer["tags"] == ["briefing"]
        assert offer["due_at"] == clock.instant.timestamp()
        assert offer["expires_at"] == clock.instant.timestamp() + 2 * 3600
        assert "晨跑" in offer["detail"]
        marker = db.get_user_settings(OWNER)["settings_json"]["last_daily_briefing_date"]
        assert marker == "2030-01-01"

        # 过了两小时再次调度也不会补发模板简报
        clock.instant = datetime(2030, 1, 1, 2, 1, tzinfo=UTC)
        assert _run_briefing(db, tmp_path, harness) == []

    def test_unavailable_companion_falls_back_immediately_to_template(
        self, db, tmp_path, monkeypatch
    ):
        _companion_world(db, monkeypatch, datetime(2030, 1, 1, 0, 0, tzinfo=UTC))
        harness      = CompanionHarness(tmp_path / "companion", f"u{OWNER}")
        harness.down = True
        db.insert_item(
            {
                "owner_id"  : OWNER,
                "type"      : "event",
                "title"     : "晨跑",
                "start_time": "2030-01-01T09:30:00",
            }
        )

        sent = _run_briefing(db, tmp_path, harness)
        assert [action.target.user_id for action in sent] == [int(OWNER)]
        assert "晨跑" in sent[0].message[0]["data"]["text"]

    def test_day_summary_reports_today_load_and_whether_she_is_busy(
        self, db, tmp_path, monkeypatch
    ):
        clock = _companion_world(db, monkeypatch, datetime(2030, 1, 1, 0, 0, tzinfo=UTC))
        db.insert_item(
            {
                "owner_id"  : OWNER,
                "type"      : "event",
                "title"     : "晨跑",
                "start_time": "2030-01-01T09:30:00",
            }
        )
        db.insert_item(
            {
                "owner_id"  : OWNER,
                "type"      : "event",
                "title"     : "组会",
                "start_time": "2030-01-01T13:00:00",
                "end_time"  : "2030-01-01T15:00:00",
            }
        )
        db.insert_item(
            {
                "owner_id"   : OWNER,
                "type"       : "task",
                "title"      : "写周报",
                "status"     : "open",
                "deadline_at": "2030-01-01T18:00:00",
            }
        )

        def summary_at(local_time: str) -> dict:
            """上海时间 2030-01-01 ``local_time``（``HH:MM``）时的摘要。"""

            hour, minute = map(int, local_time.split(":"))
            clock.instant = datetime(2030, 1, 1, hour - 8, minute, tzinfo=UTC)
            with pendo_service_context(db, tmp_path) as context:
                return asyncio.run(pendo_main.day_summary({"scope": f"u{OWNER}"}, context))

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
        _companion_world(db, monkeypatch, datetime(2030, 1, 1, 0, 0, tzinfo=UTC))
        harness = CompanionHarness(tmp_path / "companion")
        companion, installed = {
            "not_declared" : (None, ["pendo"]),
            "plugin_absent": (absent_companion("pendo"), ["pendo"]),
            "ledger_off"   : (harness.service("pendo"), ["pendo", "xiaoqing_companion"]),
        }[setup]
        db.insert_item(
            {
                "owner_id"    : OWNER,
                "type"        : "event",
                "title"       : "晨跑",
                "start_time"  : "2030-01-01T09:30:00",
                "remind_times": ["2030-01-01T08:00:00"],
            }
        )

        with pendo_service_context(
            db,
            tmp_path,
            capabilities=SimpleNamespace(companion=companion),
            list_plugins=lambda: installed,
        ) as context:
            sent = asyncio.run(pendo_main.scheduled_daily_briefing(context))
            sent.extend(asyncio.run(pendo_main.scheduled(context)))

        texts = [action.message[0]["data"]["text"] for action in sent]
        assert len(texts) == 2 and "早上好" in texts[0] and "⏰ 提醒" in texts[1]
        assert not harness.context.data_dir.exists()
