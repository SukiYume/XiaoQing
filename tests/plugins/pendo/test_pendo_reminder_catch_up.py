"""停机补发、错过状态、定时窗口、延后写法、会话草稿和导出文件名。"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from core.message import PluginRequest
from plugins.pendo import main as pendo_main
from plugins.pendo.commands.operations import handle_snooze
from plugins.pendo.commands.scheduled import _is_within_schedule_window
from plugins.pendo.config import PendoConfig
from plugins.pendo.handlers.event_support import get_remind_status, get_remind_status_label
from plugins.pendo.services.exporter import _sanitize_export_filename
from plugins.pendo.services.reminder import ReminderService
from plugins.pendo.utils.time_utils import parse_delay_time, parse_event_time_range
from plugins.pendo.web.analytics.events_overview import _build_reminder_rows
from tests.helpers.pendo_test_support import (
    freeze_pendo_reminder_clock,
    pendo_service_context,
    settle_pendo_deliveries,
)

USER     = "10001"
SHANGHAI = ZoneInfo("Asia/Shanghai")
START = datetime(2030, 1, 1, 12, 0, tzinfo=UTC)


def _event(db, item_id: str, remind_at: datetime) -> str:
    remind_time = remind_at.isoformat(timespec="seconds")
    return db.insert_item(
        {
            "id"            : item_id,
            "owner_id"      : USER,
            "type"          : "event",
            "title"         : "汇报",
            "timezone"      : "Asia/Shanghai",
            "start_time"    : remind_time,
            "remind_times"  : [remind_time],
            "reminder_rules": [{"offset_seconds": 0}],
        }
    )


def _log(db, item_id: str) -> dict:
    return db.get_reminder_logs(item_id)[0]


def test_reminder_due_while_scheduler_was_down_is_still_delivered(db):
    db.get_due_reminder_items(now=START)
    item_id = _event(db, "down", START + timedelta(minutes=10))

    due = db.get_due_reminder_items(now=START + timedelta(minutes=30))

    assert [item.id for item in due] == [item_id]
    assert _log(db, item_id)["state"] == "pending"


def test_reminder_already_past_when_created_is_not_backfilled(db):
    db.get_due_reminder_items(now=START + timedelta(minutes=29))
    item_id = _event(db, "late", START + timedelta(minutes=10))

    due = db.get_due_reminder_items(now=START + timedelta(minutes=30))

    assert due == []
    assert _log(db, item_id)["user_action"] == "expired"


def test_first_ever_check_keeps_the_short_window(db):
    item_id = _event(db, "first", START + timedelta(minutes=10))

    assert db.get_due_reminder_items(now=START + timedelta(minutes=30)) == []
    assert _log(db, item_id)["user_action"] == "expired"


def test_catch_up_stops_at_the_configured_limit(db):
    db.get_due_reminder_items(now=START)
    item_id = _event(db, "stale", START + timedelta(minutes=10))
    resumed = START + timedelta(seconds=PendoConfig.REMINDER_CATCH_UP_SECONDS + 900)

    assert db.get_due_reminder_items(now=resumed) == []
    assert _log(db, item_id)["user_action"] == "expired"


def test_caught_up_delivery_says_how_late_it_is(db):
    db.get_due_reminder_items(now=START)
    remind_at = START + timedelta(minutes=10)
    item_id = _event(db, "note", remind_at)
    resumed = START + timedelta(minutes=30)
    [item] = db.get_due_reminder_items(now=resumed)
    service = ReminderService(db)

    delivery = service._claim_initial_delivery(
        item,
        item.remind_times[0],
        resumed.astimezone(SHANGHAI),
        _log(db, item_id),
        {"quiet_hours_start": "00:00", "quiet_hours_end": "00:00"},
    )

    assert delivery is not None
    assert "晚了20分钟送达" in delivery["message"]


def test_on_time_delivery_has_no_late_note(db):
    remind_at = START + timedelta(minutes=10)
    item_id = _event(db, "ontime", remind_at)
    [item] = db.get_due_reminder_items(now=remind_at + timedelta(seconds=30))

    delivery = ReminderService(db)._claim_initial_delivery(
        item,
        item.remind_times[0],
        (remind_at + timedelta(seconds=30)).astimezone(SHANGHAI),
        _log(db, item_id),
        {"quiet_hours_start": "00:00", "quiet_hours_end": "00:00"},
    )

    assert delivery is not None
    assert "送达" not in delivery["message"]


def test_missed_reminder_is_not_shown_as_confirmed(db):
    item_id = _event(db, "missed", START + timedelta(minutes=10))
    db.get_due_reminder_items(now=START + timedelta(minutes=30))
    log = db.get_reminder_logs_by_item_ids(USER, [item_id])[item_id][
        (START + timedelta(minutes=10)).isoformat(timespec="seconds")
    ]

    assert get_remind_status(log) == "⌛"
    assert get_remind_status_label(log) == "⌛ 已过期（未发送）"
    assert get_remind_status({"confirmed_at": "x", "user_action": "confirmed"}) == "✅"

    [row] = _build_reminder_rows(db.get_item(item_id, USER), db.get_reminder_logs(item_id))
    assert row["status"] == "confirmed"
    assert row["missed"] is True


@pytest.mark.parametrize(
    "clock,expected",
    [
        ((7, 59), False),
        ((8, 0), True),
        ((8, 1), True),
        ((9, 59), True),
        ((10, 0), False),
    ],
)
def test_schedule_window_covers_a_missed_minute_but_not_the_whole_day(clock, expected):
    current = datetime(2031, 5, 1, *clock, tzinfo=SHANGHAI)

    assert _is_within_schedule_window(current, "08:00") is expected
    assert _is_within_schedule_window(current, "25:00") is False


def test_schedule_window_does_not_wrap_past_midnight():
    assert (
        _is_within_schedule_window(datetime(2031, 5, 2, 0, 30, tzinfo=SHANGHAI), "23:30") is False
    )


@pytest.mark.parametrize(
    "text,delta",
    [
        ("10m", timedelta(minutes=10)),
        ("10min", timedelta(minutes=10)),
        ("30分钟", timedelta(minutes=30)),
        ("2小时", timedelta(hours=2)),
        ("1 h", timedelta(hours=1)),
        ("3天", timedelta(days=3)),
    ],
)
def test_snooze_accepts_documented_duration_spellings(text, delta):
    now = datetime(2031, 5, 1, 9, 0, 0, 123456, tzinfo=SHANGHAI)

    assert parse_delay_time(text, now=now) == (now + delta).isoformat(timespec="seconds")


@pytest.mark.parametrize("text", ["10", "min", "10x", "25:00", "999999d"])
def test_snooze_rejects_malformed_durations(text):
    assert parse_delay_time(text, now=datetime(2031, 5, 1, 9, 0, tzinfo=SHANGHAI)) is None


def test_snooze_receipt_uses_local_readable_time(db):
    remind_at = datetime.now(UTC) + timedelta(hours=3)
    item_id = _event(db, "snooze", remind_at)

    result = asyncio.run(handle_snooze(USER, f"{item_id} 10min", db))

    assert result["status"] == "success"
    assert "T" not in result["message"] and "+08:00" not in result["message"]
    assert "月" in result["message"]


def test_event_range_accepts_month_day_and_rejects_absurd_spans():
    now = datetime(2031, 3, 1, 9, 0)

    assert parse_event_time_range("05-01", now=now, strict=True) == (
        "2031-05-01T00:00:00",
        "2031-05-01T23:59:59",
    )
    with pytest.raises(ValueError):
        parse_event_time_range("02-30", now=now, strict=True)
    with pytest.raises(ValueError):
        parse_event_time_range("last99999999d", now=now, strict=True)


class _Session:
    user_id     = int(USER)
    group_id    = None
    plugin_name = "pendo"

    def __init__(self, data: dict) -> None:
        self.data = dict(data)

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value) -> None:
        self.data[key] = value


def _ledger_session(step: str) -> _Session:
    return _Session(
        {
            "type": "ledger_add",
            "step": step,
            "data": {
                "amount"          : 10.0,
                "amount_cents"    : 1000,
                "title"           : "午饭",
                "transaction_type": "expense",
                "account_name"    : "现金",
                "ledger_category" : "餐饮",
            },
        }
    )


@pytest.fixture
def session_context(db, tmp_path):
    """真实的 Pendo 服务集合（共用测试数据库），会话结束请求记录在 ``ended``。"""

    ended: list[bool] = []

    async def end_session() -> None:
        ended.append(True)

    with pendo_service_context(db, tmp_path, end_session=end_session, ended=ended) as context:
        yield context


def _run_ledger_step(context, session: _Session, text: str) -> tuple[str, list[bool]]:
    context.ended.clear()
    reply = asyncio.run(
        pendo_main.handle_session(
            PluginRequest(text=text, event={"user_id": int(USER)}, active_session=session), context
        )
    )
    return reply[0]["data"]["text"], list(context.ended)


def test_ledger_session_keeps_draft_when_merchant_is_too_long(session_context):
    session = _ledger_session("merchant")

    text, ended = _run_ledger_step(session_context, session, "商" * 200)

    assert "不能超过 120 个字符" in text
    assert ended == []

    text, ended = _run_ledger_step(session_context, session, "食堂")
    assert "记账成功" in text
    assert ended == [True]


def test_ledger_session_keeps_draft_when_saving_is_rejected(session_context):
    session                          = _ledger_session("merchant")
    session.data["data"]["currency"] = "人民币"

    text, ended = _run_ledger_step(session_context, session, "食堂")

    assert "草稿已保留" in text
    assert ended == []


def test_ledger_session_rejects_overlong_description_at_that_step(session_context):
    session = _Session(
        {"type": "ledger_add", "step": "description", "data": {"amount": 1.0, "amount_cents": 100}}
    )

    text, ended = _run_ledger_step(session_context, session, "饭" * 201)

    assert "描述不能超过 200 个字符" in text
    assert ended == []
    assert session.get("step") == "description"


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("../../evil", "_.._evil.md"),
        ("CON", "_CON.md"),
        ("nul.txt", "_nul.txt.md"),
        ("报告.md", "报告.md"),
        ("x" * 300, "x" * 80 + ".md"),
        ("..", ""),
    ],
)
def test_export_filename_is_bounded_and_avoids_reserved_device_names(raw, expected):
    assert _sanitize_export_filename(raw) == expected


@pytest.fixture
def reminder_context(db, tmp_path):
    """提醒调度与回执共享测试数据库。"""

    with pendo_service_context(db, tmp_path) as context:
        yield context


def _run_reminders(context) -> list[str]:
    """跑一轮提醒定时任务，返回这一轮发出的消息文本。"""

    deliveries = asyncio.run(pendo_main.scheduled(context))
    asyncio.run(settle_pendo_deliveries(deliveries, context))
    return [delivery.message[0]["data"]["text"] for delivery in deliveries]


class TestReminderConfirmation:
    def test_event_list_includes_day_delta_for_each_event(self, monkeypatch, db):
        from unittest.mock import MagicMock

        from plugins.pendo.handlers.event import EventHandler
        from plugins.pendo.models.item import EventItem

        future_event = EventItem(
            owner_id     = "u1",
            title        = "未来会议",
            start_time   = "2030-01-03T09:00:00",
            end_time     = "2030-01-03T10:00:00",
            remind_times = ["2030-01-03T08:00:00"],
            created_at   = "2030-01-01T00:00:00",
            updated_at   = "2030-01-01T00:00:00",
        )
        past_event = EventItem(
            owner_id     = "u1",
            title        = "过去会议",
            start_time   = "2029-12-30T09:00:00",
            end_time     = "2029-12-30T10:00:00",
            remind_times = ["2029-12-30T08:00:00"],
            created_at   = "2029-12-01T00:00:00",
            updated_at   = "2029-12-01T00:00:00",
        )
        db.insert_item(future_event, "evt_future")
        db.insert_item(past_event, "evt_past")

        freeze_pendo_reminder_clock(
            monkeypatch, datetime.fromisoformat("2030-01-01T08:00:00+08:00")
        )

        handler = EventHandler(db=db, ai_parser=MagicMock(), reminder_service=MagicMock())

        result = asyncio.run(
            handler.list_events(
                "u1",
                "2029-12-01..2030-01-31",
            )
        )

        assert result["status"] == "success"
        assert "01月03日 周四 - 2天后" in result["message"]
        assert "• 09:00 - 10:00 未来会议" in result["message"]
        assert "12月30日 周日 - 2天前" in result["message"]
        assert "• 09:00 - 10:00 过去会议" in result["message"]

    def test_event_list_handles_timezone_aware_event_start_time(self, db):
        from unittest.mock import MagicMock

        from plugins.pendo.handlers.event import EventHandler
        from plugins.pendo.models.item import EventItem

        event = EventItem(
            owner_id     = "u1",
            title        = "带时区会议",
            start_time   = "2026-05-01T09:00:00+08:00",
            end_time     = "2026-05-01T10:00:00+08:00",
            remind_times = ["2026-05-01T08:30:00+08:00"],
            created_at   = "2026-05-01T00:00:00",
            updated_at   = "2026-05-01T00:00:00",
        )
        db.insert_item(event, "evtaware")
        handler = EventHandler(db=db, ai_parser=MagicMock(), reminder_service=MagicMock())

        result = asyncio.run(handler.list_events("u1", "2026"))

        assert result["status"] == "success"
        assert "带时区会议" in result["message"]

    def test_confirm_requires_item_ownership(self):
        from unittest.mock import MagicMock

        from plugins.pendo.commands.operations import handle_confirm

        db                       = MagicMock()
        db.get_item.return_value = None

        result = asyncio.run(handle_confirm("u1", "evt123", db))

        assert result["status"] == "error"
        db.confirm_reminder.assert_not_called()

    def test_confirm_only_marks_latest_unconfirmed_log(self, db):

        from plugins.pendo.commands.operations import handle_confirm
        from plugins.pendo.models.item import EventItem

        event = EventItem(
            owner_id     = "u1",
            title        = "提醒测试",
            start_time   = "2020-01-01T10:00:00",
            remind_times = ["2020-01-01T08:00:00", "2020-01-01T09:00:00"],
            created_at   = "2020-01-01T00:00:00",
            updated_at   = "2020-01-01T00:00:00",
        )
        db.insert_item(event, "evt123")

        conn   = db.get_connection()
        cursor = conn.cursor()
        with conn:
            cursor.execute(
                """
                UPDATE reminder_logs
                SET sent_at = ?, last_sent_at = ?, repeat_count = 1, state = 'sent'
                WHERE item_id = ? AND remind_time = ?
                """,
                (
                    "2020-01-01T00:00:05+00:00",
                    "2020-01-01T00:00:05+00:00",
                    "evt123",
                    "2020-01-01T00:00:00+00:00",
                ),
            )
            cursor.execute(
                """
                UPDATE reminder_logs
                SET sent_at = ?, last_sent_at = ?, repeat_count = 1, state = 'sent'
                WHERE item_id = ? AND remind_time = ?
                """,
                (
                    "2020-01-01T01:00:05+00:00",
                    "2020-01-01T01:00:05+00:00",
                    "evt123",
                    "2020-01-01T01:00:00+00:00",
                ),
            )

        result = asyncio.run(handle_confirm("u1", "evt123", db))

        assert result["status"] == "success"
        logs           = db.get_reminder_logs("evt123")
        confirmed_logs = [log for log in logs if log["confirmed_at"]]
        pending_logs   = [log for log in logs if not log["confirmed_at"]]

        assert [log["remind_time"] for log in confirmed_logs] == ["2020-01-01T01:00:00+00:00"]
        assert [log["remind_time"] for log in pending_logs] == ["2020-01-01T00:00:00+00:00"]

    def test_confirm_future_remind_time_with_allow_future_creates_preconfirmed_log(self, db):

        from plugins.pendo.models.item import EventItem

        event = EventItem(
            owner_id     = "u1",
            title        = "提醒测试",
            start_time   = "2030-01-02T10:00:00",
            remind_times = ["2030-01-02T09:00:00", "2030-01-02T10:00:00"],
            created_at   = "2030-01-01T00:00:00",
            updated_at   = "2030-01-01T00:00:00",
        )
        db.insert_item(event, "evtfuture")

        result = db.confirm_reminder(
            "evtfuture",
            "preconfirmed",
            owner_id     = "u1",
            remind_time  = "2030-01-02T01:00:00+00:00",
            allow_future = True,
        )

        assert result["status"] == "success"
        logs = db.get_reminder_logs("evtfuture")
        assert len(logs) == 2
        target = next(log for log in logs if log["remind_time"] == "2030-01-02T01:00:00+00:00")
        assert target["sent_at"] is None
        assert target["confirmed_at"]
        assert target["user_action"] == "preconfirmed"
        assert target["repeat_count"] == 0
        assert target["last_sent_at"] is None

    def test_event_reminders_confirm_today_preconfirms_all_matching_reminders(
        self, db, monkeypatch
    ):
        from unittest.mock import MagicMock

        from plugins.pendo.handlers.event import EventHandler
        from plugins.pendo.models.item import EventItem

        freeze_pendo_reminder_clock(
            monkeypatch, datetime.fromisoformat("2030-01-02T08:00:00+08:00")
        )

        event = EventItem(
            owner_id     = "u1",
            title        = "今日提醒",
            start_time   = "2030-01-02T14:00:00",
            remind_times = [
                "2030-01-02T09:00:00",
                "2030-01-02T13:00:00",
                "2030-01-02T14:00:00",
                "2030-01-03T09:00:00",
            ],
            created_at = "2030-01-01T00:00:00",
            updated_at = "2030-01-01T00:00:00",
        )
        db.insert_item(event, "evtday02")

        handler = EventHandler(db=db, ai_parser=MagicMock(), reminder_service=MagicMock())
        result = asyncio.run(handler.handle_reminders("u1", "confirm evtday02 today"))

        assert result["status"] == "success"
        assert "已确认 3 个提醒" in result["message"]
        logs      = db.get_reminder_logs("evtday02")
        confirmed = {log["remind_time"] for log in logs if log["confirmed_at"]}
        assert confirmed == {
            "2030-01-02T01:00:00+00:00",
            "2030-01-02T05:00:00+00:00",
            "2030-01-02T06:00:00+00:00",
        }
        assert "2030-01-03T01:00:00+00:00" not in confirmed

    def test_reminder_disabled_user_does_not_receive_scheduled_reminder(
        self, db, reminder_context, monkeypatch
    ):
        # 2030-01-01 09:00（默认时区上海）到点的提醒。
        freeze_pendo_reminder_clock(monkeypatch, datetime(2030, 1, 1, 1, 0, tzinfo=UTC))
        item_id = db.insert_item(
            {
                "owner_id"    : "1001",
                "type"        : "event",
                "title"       : "晨会",
                "start_time"  : "2030-01-01T10:00:00",
                "end_time"    : "2030-01-01T11:00:00",
                "remind_times": ["2030-01-01T09:00:00"],
                "location"    : "会议室A",
            }
        )
        db.update_user_settings("1001", {"settings_json": {"reminder_enabled": False}})

        assert _run_reminders(reminder_context) == []

        log = db.get_reminder_logs(item_id)[0]
        assert log["sent_at"] is None
        assert log["state"] == "pending"

        # 同一时刻重新打开提醒后这条提醒确实到期：上面没发出，原因就是用户关了提醒。
        db.update_user_settings("1001", {"settings_json": {"reminder_enabled": True}})
        assert len(_run_reminders(reminder_context)) == 1

    def test_preconfirmed_future_reminder_is_not_sent_by_scheduler(
        self, db, reminder_context, monkeypatch
    ):
        freeze_pendo_reminder_clock(monkeypatch, datetime(2030, 1, 1, 0, 0, tzinfo=UTC))
        preconfirmed_id = db.insert_item(
            {
                "owner_id"    : "1001",
                "type"        : "event",
                "title"       : "已预确认",
                "start_time"  : "2030-01-01T10:00:00",
                "remind_times": ["2030-01-01T09:00:00"],
            }
        )
        db.insert_item(
            {
                "owner_id"    : "1001",
                "type"        : "event",
                "title"       : "待发送",
                "start_time"  : "2030-01-01T10:00:00",
                "remind_times": ["2030-01-01T09:00:00"],
            }
        )
        result = db.confirm_reminder(
            preconfirmed_id,
            "preconfirmed",
            owner_id     = "1001",
            remind_time  = "2030-01-01T01:00:00+00:00",
            allow_future = True,
        )
        assert result["status"] == "success"

        # 到点（上海 09:00）：只有没预确认的那条发出。
        freeze_pendo_reminder_clock(monkeypatch, datetime(2030, 1, 1, 1, 0, tzinfo=UTC))
        texts = _run_reminders(reminder_context)

        assert len(texts) == 1
        assert "待发送" in texts[0]
        assert "已预确认" not in texts[0]
        log = db.get_reminder_logs(preconfirmed_id)[0]
        assert log["sent_at"] is None
        assert log["user_action"] == "preconfirmed"

    def test_stale_unconfirmed_send_auto_confirms_after_one_day(
        self, db, reminder_context, monkeypatch
    ):
        freeze_pendo_reminder_clock(monkeypatch, datetime(2030, 1, 1, 1, 10, tzinfo=UTC))
        stale_id = db.insert_item(
            {
                "owner_id"    : "1001",
                "type"        : "event",
                "title"       : "过期未确认",
                "start_time"  : "2030-01-01T10:00:00",
                "remind_times": ["2030-01-01T08:00:00"],
            }
        )
        recent_id = db.insert_item(
            {
                "owner_id"    : "1001",
                "type"        : "event",
                "title"       : "刚发过未确认",
                "start_time"  : "2030-01-01T10:00:00",
                "remind_times": ["2030-01-01T08:00:00"],
            }
        )
        connection = db.get_connection()
        with connection:
            for item_id, sent_at in (
                (stale_id, "2029-12-31T01:00:00+00:00"),
                (recent_id, "2030-01-01T01:00:00+00:00"),
            ):
                connection.execute(
                    "UPDATE reminder_logs SET sent_at = ?, last_sent_at = ?, "
                    "repeat_count = 1, state = 'sent' WHERE item_id = ?",
                    (sent_at, sent_at, item_id),
                )

        texts = _run_reminders(reminder_context)

        # 发出一天多以前的那条被自动确认，不再重复发送；十分钟前发出的那条照常重复提醒。
        assert len(texts) == 1
        assert "刚发过未确认" in texts[0]
        stale_log = db.get_reminder_logs(stale_id)[0]
        assert stale_log["confirmed_at"]
        assert stale_log["user_action"] == "auto_confirmed"
        assert db.get_reminder_logs(recent_id)[0]["confirmed_at"] is None
