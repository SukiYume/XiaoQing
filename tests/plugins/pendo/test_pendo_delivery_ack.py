"""定向投递通过 Core 传输回执结算真实租约。"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from core.app import XiaoQingApp
from core.interfaces import DeliveryTarget
from core.onebot import OneBotActionOutcomeUnknown
from plugins.pendo import main as pendo
from plugins.pendo.commands import scheduled
from plugins.pendo.config import PendoConfig
from plugins.pendo.services.db import Database
from tests.helpers import app_test_support
from tests.helpers.pendo_test_support import (
    freeze_pendo_reminder_clock,
    pendo_service_context,
    read_scheduled_delivery,
    settle_pendo_deliveries,
)

temp_app_root = app_test_support.temp_app_root


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("outcome", "state"), [(True, "sent"), (False, "pending"), (None, "claimed")]
)
async def test_core_delivers_owner_reminder_and_settles_lease(
    db, tmp_path, temp_app_root, monkeypatch, outcome, state
):
    fire = datetime(2030, 1, 1, 9, tzinfo=UTC)
    freeze_pendo_reminder_clock(monkeypatch, fire)
    db.update_user_settings("1001", {"timezone": "UTC"})
    event = db.insert_item(
        {
            "owner_id"    : "1001",
            "type"        : "event",
            "title"       : "owner reminder",
            "start_time"  : fire.isoformat(),
            "remind_times": [fire.isoformat()],
        }
    )
    actions = []

    async def transport(action):
        actions.append(action)
        if outcome is None:
            raise OneBotActionOutcomeUnknown("transport closed after write")
        return outcome

    app  = XiaoQingApp(temp_app_root)
    name = "reminder_receipts"
    try:
        await app_test_support.load_test_plugin(
            app, name, "from plugins.pendo.main import confirm_delivery, settle_delivery"
        )
        app.ws_client = SimpleNamespace(
            credentials_trusted=True, connected=lambda: True, send_action=transport
        )
        principal = app.identity_service.issue(
            kind="scheduled_system", schedule_delivery="targeted"
        )
        with pendo_service_context(
            db, tmp_path, event={"message_type": "group", "group_id": 2002}
        ) as context:
            (delivery,) = await pendo.scheduled(context)
            assert delivery.target == DeliveryTarget("private", 1001)
            assert db.get_reminder_logs(event)[0]["state"] == "claimed"
            await app._deliver_schedule_result([delivery], name, principal, "reminder")
            assert await pendo.scheduled(context) == []
        (action,) = actions
        assert action["action"] == "send_private_msg"
        assert action["params"]["user_id"] == 1001
        assert "owner reminder" in action["params"]["message"][0]["data"]["text"]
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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("outcome", "state"), [(True, "sent"), (False, "failed"), (None, "leased")]
)
async def test_daily_marker_and_lease_follow_transport_result(
    db, tmp_path, monkeypatch, outcome, state
):
    fire = datetime(2030, 1, 1, tzinfo=UTC)
    freeze_pendo_reminder_clock(monkeypatch, fire)
    db.update_user_settings("1001", {"timezone": "UTC", "daily_report_time": "00:00"})
    db.insert_item({"owner_id": "1001", "type": "note", "title": "用户笔记"})
    with pendo_service_context(db, tmp_path) as context:
        (delivery,) = await pendo.scheduled_daily_briefing(context)
        assert db.get_user_settings("1001")["settings_json"].get("last_daily_briefing_date") is None
        await settle_pendo_deliveries([delivery], context, outcome)
        row = read_scheduled_delivery(db, "daily_briefing", "1001", "2030-01-01")
        assert row["state"] == state
        assert bool(row["sent_at"]) is (outcome is True)
        marker = db.get_user_settings("1001")["settings_json"].get("last_daily_briefing_date")
        assert marker == ("2030-01-01" if outcome is True else None)
        if outcome is not False:
            assert await pendo.scheduled_daily_briefing(context) == []


@pytest.mark.asyncio
async def test_invalid_reminder_owner_releases_claim() -> None:
    """无法构造 QQ 私聊动作时，已领取的提醒不能滞留到租约超时。"""

    class ReminderService:
        def check_and_send_reminders(self):
            return {
                "messages": [
                    {
                        "user_id"    : "demo_web_TEST",
                        "message"    : "due",
                        "item_id"    : "evt-1",
                        "remind_time": "2030-01-01T00:00:00+00:00",
                        "claim_token": "lease-1",
                    }
                ]
            }

    released: list[tuple] = []
    db                    = SimpleNamespace(
        release_reminder_claim=lambda *args, **_kwargs: released.append(args) or True,
    )

    assert await scheduled.check_reminders(SimpleNamespace(), db, ReminderService()) == []
    assert released == [("evt-1", "2030-01-01T00:00:00+00:00", "lease-1")]


@pytest.mark.asyncio
async def test_restart_after_scheduler_downtime_replays_due_reminders_once(tmp_path, monkeypatch):
    start = datetime(2030, 1, 1, 12, tzinfo=UTC)
    clock = freeze_pendo_reminder_clock(monkeypatch, start)
    file  = str(tmp_path / "reminders.db")
    db    = Database(file)
    try:
        db.update_user_settings("1001", {"timezone": "UTC"})
        with pendo_service_context(db, tmp_path) as context:
            assert await pendo.scheduled(context) == []
        due = (start + timedelta(minutes=10)).isoformat()
        item = db.insert_item(
            {
                "type"        : "event",
                "owner_id"    : "1001",
                "title"       : "午间提醒",
                "start_time"  : due,
                "remind_times": [due],
            }
        )
    finally:
        db.cleanup()
    resumed = Database(file)
    try:
        clock.instant = start + timedelta(minutes=30)
        with pendo_service_context(resumed, tmp_path) as context:
            (delivery,) = await pendo.scheduled(context)
            assert delivery.target == DeliveryTarget("private", 1001)
            await settle_pendo_deliveries([delivery], context, True)
            assert resumed.get_reminder_logs(item)[0]["state"] == "sent"
            assert await pendo.scheduled(context) == []
    finally:
        resumed.cleanup()
