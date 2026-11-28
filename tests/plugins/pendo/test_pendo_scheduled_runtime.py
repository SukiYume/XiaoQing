"""定时任务锁、周期消息和投递状态。"""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from plugins.pendo import main as pendo_main
from plugins.pendo.commands import scheduled as scheduled_module
from plugins.pendo.config import PendoConfig
from tests.helpers.companion_test_support import CompanionHarness, absent_companion
from tests.helpers.pendo_test_support import (
    ROOT,
    ReminderMessageService,
    attach_action_recorder,
    freeze_pendo_reminder_clock,
    managed_pendo_database,
    pendo_service_context,
)


@pytest.fixture
def pendo_context(db, tmp_path):
    """真实服务集合（共用测试数据库）；没有 ``send_action``，定时任务把动作原样返回。"""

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
    def test_check_reminders_returns_messages_without_send_action(self, monkeypatch):

        from plugins.pendo.commands import scheduled as scheduled_module

        db = SimpleNamespace(logged=[])

        def fake_log_reminder(item_id, remind_time, sent=True):
            db.logged.append((item_id, remind_time, sent))

        db.log_reminder = fake_log_reminder

        result = asyncio.run(
            scheduled_module.check_reminders(SimpleNamespace(), db, ReminderMessageService())
        )

        assert len(result) == 1
        assert result[0]["params"]["user_id"] == 1001
        assert db.logged == []

    def test_check_reminders_does_not_confirm_onebot_rejection(self, monkeypatch):

        from plugins.pendo.commands import scheduled as scheduled_module

        class _RejectedContext:
            async def send_action(self, action):
                return False

        db = SimpleNamespace(logged=[])
        db.log_reminder = lambda item_id, remind_time, sent=True: db.logged.append(
            (item_id, remind_time, sent)
        )

        result = asyncio.run(
            scheduled_module.check_reminders(_RejectedContext(), db, ReminderMessageService())
        )

        assert result == []
        assert db.logged == []

    def test_rejected_claimed_reminder_is_throttled_before_retry(self):
        from plugins.pendo.commands import scheduled as scheduled_module

        class _Db:
            retry_at = None

            def release_reminder_claim(self, item_id, remind_time, claim_token, *, retry_at):
                assert (item_id, remind_time, claim_token) == (
                    "evt123",
                    "2030-01-01T09:00:00",
                    "claim-1",
                )
                self.retry_at = retry_at
                return True

        db       = _Db()
        delivery = scheduled_module._ReminderDelivery(
            user_id            = "1001",
            message            = "提醒消息",
            item_id            = "evt123",
            remind_time        = "2030-01-01T09:00:00",
            claim_token        = "claim-1",
            claim_kind         = "initial",
            claim_repeat_count = 0,
            delivery_key       = "delivery-1",
        )
        before = datetime.now(UTC)

        asyncio.run(scheduled_module._settle_reminder_delivery(db, delivery, delivered=False))

        assert db.retry_at is not None
        delay = (db.retry_at - before).total_seconds()
        assert (
            PendoConfig.REMINDER_REPEAT_INTERVAL_SECONDS
            <= delay
            <= (PendoConfig.REMINDER_REPEAT_INTERVAL_SECONDS + 2)
        )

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
        sent = attach_action_recorder(pendo_context)

        result = asyncio.run(pendo_main.scheduled_daily_briefing(pendo_context))

        assert result == []
        assert [action["params"]["user_id"] for action in sent] == [1001]
        assert "晨跑1001" in sent[0]["params"]["message"][0]["data"]["text"]
        assert (
            db.get_user_settings("1001")["settings_json"]["last_daily_briefing_date"]
            == "2030-01-01"
        )
        assert "last_daily_briefing_date" not in db.get_user_settings("1002")["settings_json"]

    def test_daily_briefing_returns_messages_without_send_action(
        self, db, pendo_context, monkeypatch
    ):
        freeze_pendo_reminder_clock(monkeypatch, datetime(2030, 1, 1, 0, 0, tzinfo=UTC))
        _set_schedule(db, "1001", "Asia/Shanghai")
        _seed_note(db, "1001")

        result = asyncio.run(pendo_main.scheduled_daily_briefing(pendo_context))

        assert len(result) == 1
        assert result[0]["params"]["user_id"] == 1001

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

    def test_migrate_todos_returns_messages_without_send_action(
        self, db, pendo_context, monkeypatch
    ):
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
        assert result[0]["params"]["user_id"] == 1001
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
        sent = attach_action_recorder(pendo_context)

        result = asyncio.run(pendo_main.scheduled_diary_reminder(pendo_context))

        assert result == []
        assert [action["params"]["user_id"] for action in sent] == [2001]

    def test_plugin_manifest_schedule_matches_runtime_contract(self):
        from core.models import PluginManifest

        plugin_json_path = ROOT / "plugins" / "pendo" / "plugin.json"
        with open(plugin_json_path, encoding="utf-8") as f:
            config = json.load(f)

        # 先走生产清单模型，避免测试只验证局部字段却漏掉 schema 漂移。
        manifest = PluginManifest.model_validate(config)
        assert manifest.name == "pendo"

        expected = {
            "pendo_reminders"     : ("scheduled", "targeted", {"minute": "*"}),
            "pendo_daily_briefing": (
                "scheduled_daily_briefing",
                "targeted",
                {"minute": "*"},
            ),
            "pendo_diary_reminder": (
                "scheduled_diary_reminder",
                "targeted",
                {"minute": "*"},
            ),
            "pendo_migrate_todos": (
                "scheduled_migrate_todos",
                "targeted",
                # 每小时检查，按用户本地日期跨天后迁移；数据库标记保证每天只迁移一次。
                {"minute": 5},
            ),
            "pendo_prune_operation_logs": (
                "scheduled_prune_operation_logs",
                "silent",
                {"hour": 0, "minute": 15},
            ),
            "pendo_weekly_finance_summary": (
                "scheduled_weekly_finance_summary",
                "targeted",
                {"minute": "*"},
            ),
            "pendo_month_end_finance_summary": (
                "scheduled_month_end_finance_summary",
                "targeted",
                {"minute": "*"},
            ),
            "pendo_cleanup_demo_data": (
                "scheduled_cleanup_demo_data",
                "silent",
                {"hour": "*/6", "minute": 15},
            ),
        }
        schedule = config.get("schedule", [])
        assert len(schedule) == len(expected)
        assert {
            entry["id"]: (entry["handler"], entry["delivery"], entry["cron"]) for entry in schedule
        } == expected

        from plugins.pendo import main as pendo_main

        assert all(hasattr(pendo_main, handler) for handler, _delivery, _cron in expected.values())

    def test_cleanup_expired_demo_data_runs_periodic_purge(self, db, pendo_context):
        _seed_demo_owners(db)

        result = asyncio.run(scheduled_module.cleanup_expired_demo_data(pendo_context, db))

        assert result == []
        _assert_only_active_demo_owner_remains(db)

    def test_demo_cleanup_scheduled_handler_purges_the_runtime_database(self, db, pendo_context):
        _seed_demo_owners(db)

        result = asyncio.run(pendo_main.scheduled_cleanup_demo_data(pendo_context))

        assert result is None
        _assert_only_active_demo_owner_remains(db)

    def test_reminder_scheduled_handler_uses_the_shared_services(
        self, db, pendo_context, monkeypatch
    ):
        # 2030-01-01 09:00（上海）到点的提醒；上下文没有 send_action，动作原样返回。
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
        assert result[0]["params"]["user_id"] == 1001
        assert "到点提醒" in result[0]["params"]["message"][0]["data"]["text"]


# ──────────────────── 主动素材 ────────────────────

OWNER = "1001"  # 账本开着的 QQ 用户，时区默认上海


def _companion_world(db, monkeypatch, instant: datetime):
    """Pendo 的时钟停在 ``instant``，账本的时钟（``time.time``）跟着它走；上下文带着账本能力。"""

    clock = freeze_pendo_reminder_clock(monkeypatch, instant)
    monkeypatch.setattr(time, "time", lambda: clock.instant.timestamp())
    _set_schedule(db, OWNER, "Asia/Shanghai")
    return clock


def _run_briefing(db, data_dir, harness: CompanionHarness) -> list[dict]:
    """Pendo 用 ``harness`` 的账本（插件装着）跑一次每日简报的定时检查，返回这次发出的模板简报动作。"""

    with pendo_service_context(
        db,
        data_dir,
        capabilities=SimpleNamespace(companion=harness.service("pendo")),
        list_plugins=lambda: ["pendo", "xiaoqing_companion"],
    ) as context:
        sent = attach_action_recorder(context)
        asyncio.run(pendo_main.scheduled_daily_briefing(context))
    return sent


# 简报交给小青之后两边在到期边界上的先后（时刻是 2030-01-01 的 UTC：设定的简报时刻 00:00，02:00 过期），
# 值是（步骤, 她说出的条数）。聊天一侧的步骤照它接入的顺序：交给传输之前认领（claim），确认送达报说出
# （spoken），发送被拒或结果未知带着认领的 token 报放开（released）；off 是本人关上账本；check 是 Pendo
# 的一次定时检查；down / up 之间账本插件还在、每次调用都答不上来；restart 之后的检查换用重新打开的数据库和
# 新的账本实例，进程中途退出时聊天的认领一直等不到结局。
BRIEFING_RACES = {
    "said_early": (("00:30:00 check", "00:40:00 claim", "00:41:00 spoken", "02:01:00 check"), 1),
    "confirmed_then_checked": (("01:59:30 claim", "02:00:10 spoken", "02:01:00 check"), 1),
    "checked_then_confirmed": (
        ("01:59:30 claim", "02:00:20 check", "02:00:40 spoken", "02:01:30 check", "02:03:00 check"),
        1,
    ),
    "confirmed_across_restart": (
        ("01:59:30 claim", "02:00:20 check", "02:00:40 spoken", "restart", "02:01:30 check"),
        1,
    ),
    "claimed_after_expiry": (("02:00:20 check", "02:00:30 claim", "02:01:30 check"), 0),
    "released"            : (
        ("01:59:30 claim", "02:00:20 check", "02:00:40 released", "02:01:30 check"),
        0,
    ),
    "lease_ran_out": (("01:59:30 claim", "02:00:20 check", "restart", "02:01:40 check"), 0),
    "switched_off_after_confirmed": (
        ("01:59:30 claim", "02:00:10 spoken", "02:00:30 off", "02:01:00 check"),
        1,
    ),
    "switched_off_in_flight_then_confirmed": (
        ("01:59:30 claim", "01:59:50 off", "02:00:20 check", "02:00:40 spoken", "02:01:30 check"),
        1,
    ),
    "switched_off_in_flight_then_released": (
        ("01:59:30 claim", "01:59:50 off", "02:00:20 check", "02:00:40 released", "02:01:30 check"),
        0,
    ),
    "switched_off_unsaid"            : (("01:00:00 off", "02:01:00 check"), 0),
    "unanswered_once_after_confirmed": (
        ("01:59:30 claim", "02:00:10 spoken", "down", "02:01:00 check", "up", "02:02:00 check"),
        1,
    ),
}


class TestCompanionMaterial:
    """提醒照旧发，同时把这件事递进所有者私聊的账本；每日简报账本开着时先交给小青说。"""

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

        assert {action["params"]["user_id"] for action in result} == {int(OWNER)}, "提醒照旧"
        (offer,) = harness.inbox(f"u{OWNER}")
        starts_at = datetime(2030, 1, 1, 2, 0, tzinfo=UTC).timestamp()
        assert (offer["source"], offer["kind"], offer["title"]) == ("pendo", "event", "组会")
        stored = db.get_item(meeting).start_time
        assert offer["dedupe_key"] == f"{meeting}@{stored}", "两个提醒点只递一次"
        assert offer["due_at"] == starts_at
        assert offer["expires_at"] == starts_at + 2 * 3600
        assert "A302" in offer["detail"] and "和「答辩彩排」时间重叠" in offer["detail"]
        assert "/pendo confirm" not in offer["detail"]

    @pytest.mark.parametrize(("steps", "said"), BRIEFING_RACES.values(), ids=BRIEFING_RACES)
    def test_a_briefing_goes_out_once_whichever_side_moves_first(
        self, db, tmp_path, monkeypatch, steps, said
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

        # 设定的简报时刻先交给小青说，不发模板
        assert _run_briefing(db, tmp_path, harness) == [], "交给小青说的时候不发模板简报"
        (offer,) = harness.inbox(f"u{OWNER}")
        assert (offer["kind"], offer["dedupe_key"]) == ("briefing", "daily_briefing:2030-01-01")
        assert offer["due_at"] == clock.instant.timestamp()
        assert offer["expires_at"] == clock.instant.timestamp() + 2 * 3600
        assert "晨跑" in offer["detail"]

        # 按顺序走完两边的步骤；聊天只在认领到时发出，确认送达才算她说了
        database, held, delivered, templates = db, {"claimed": [], "token": ""}, 0, []
        with ExitStack() as restarts:
            for step in steps:
                if step == "restart":
                    database = restarts.enter_context(managed_pendo_database(tmp_path))
                    harness  = CompanionHarness(tmp_path / "companion", f"u{OWNER}")
                    continue
                if step in ("down", "up"):
                    harness.down = step == "down"
                    continue
                moment, action = step.split()
                clock.instant = datetime.fromisoformat(f"2030-01-01T{moment}+00:00")
                if action == "check":
                    templates += _run_briefing(database, tmp_path, harness)
                    continue
                if action == "off":
                    harness.switch(f"u{OWNER}", False)
                    continue
                chat = harness.service()
                if action == "claim":
                    held = asyncio.run(chat.claim({"scope": f"u{OWNER}", "ids": [offer["id"]]}))
                    continue
                outcome = {"scope": f"u{OWNER}", action: held["claimed"], "token": held["token"]}
                asyncio.run(chat.report_outcome(outcome))
                delivered += len(held["claimed"]) if action == "spoken" else 0
            marker = database.get_user_settings(OWNER)["settings_json"]["last_daily_briefing_date"]

        assert (delivered, len(templates)) == (said, 1 - said), "两条通道合计交付一次"
        assert all("晨跑" in action["params"]["message"][0]["data"]["text"] for action in templates)
        assert marker == "2030-01-01"

    def test_briefing_she_did_not_say_goes_out_as_the_template(self, db, tmp_path, monkeypatch):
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

        with pendo_service_context(
            db, tmp_path, capabilities=SimpleNamespace(companion=harness.service("pendo"))
        ) as context:
            sent = attach_action_recorder(context)
            asyncio.run(pendo_main.scheduled_daily_briefing(context))
            clock.instant = datetime(2030, 1, 1, 2, 1, tzinfo=UTC)
            asyncio.run(pendo_main.scheduled_daily_briefing(context))

        assert [action["params"]["user_id"] for action in sent] == [int(OWNER)]
        assert "晨跑" in sent[0]["params"]["message"][0]["data"]["text"]
        assert harness.inbox(f"u{OWNER}") == []

    @pytest.mark.parametrize("stops_at", ["briefing_time", "expiry"])
    def test_a_ledger_that_stops_answering_delays_the_template_for_a_grace(
        self, db, tmp_path, monkeypatch, stops_at
    ):
        briefing_time = datetime(2030, 1, 1, 0, 0, tzinfo=UTC)
        clock   = _companion_world(db, monkeypatch, briefing_time)
        harness = CompanionHarness(tmp_path / "companion", f"u{OWNER}")
        db.insert_item(
            {
                "owner_id"  : OWNER,
                "type"      : "event",
                "title"     : "晨跑",
                "start_time": "2030-01-01T09:30:00",
            }
        )

        # 账本插件还在，从简报时刻（第一次递）或者过期（再递）起一直答不上来：她可能已经说了，
        # 从那个时点起宽限之内每分钟再看，过了宽限才发模板
        stopped = briefing_time
        if stops_at == "expiry":
            assert _run_briefing(db, tmp_path, harness) == [], "简报时刻账本收下了"
            stopped += timedelta(minutes=PendoConfig.COMPANION_BRIEFING_WAIT_MINUTES)
        harness.down = True
        grace_end = stopped + timedelta(minutes=PendoConfig.COMPANION_BRIEFING_GRACE_MINUTES)
        for moment, templates in (
            (stopped, 0),
            (stopped + timedelta(minutes=1), 0),
            (grace_end - timedelta(minutes=1), 0),
            (grace_end, 1),
            (grace_end + timedelta(minutes=1), 0),
        ):
            clock.instant = moment
            assert len(_run_briefing(db, tmp_path, harness)) == templates, moment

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
            sent = attach_action_recorder(context)
            asyncio.run(pendo_main.scheduled_daily_briefing(context))
            asyncio.run(pendo_main.scheduled(context))

        texts = [action["params"]["message"][0]["data"]["text"] for action in sent]
        assert len(texts) == 2 and "早上好" in texts[0] and "⏰ 提醒" in texts[1]
        assert not harness.context.data_dir.exists(), "关着的账本不收也不建文件"
