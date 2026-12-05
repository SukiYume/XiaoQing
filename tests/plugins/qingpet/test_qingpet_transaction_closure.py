"""核对定时结算、管理操作与资产账本的事务边界。"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from plugins.qingpet import main as qingpet_main
from plugins.qingpet.services.database import Database
from plugins.qingpet.services.pet_service import PetService
from plugins.qingpet.services.user_service import UserService
from plugins.qingpet.utils import time as qingpet_time
from plugins.qingpet.utils.constants import PetStage


def _setup(path: str, *, group_id: int = 73001):
    database = Database(path)
    return database, _seed_keeper(database, group_id=group_id)


def _seed_keeper(database: Database, *, group_id: int):
    """建一个带幼年宠物的用户。"""

    user    = UserService(database).get_or_create_user("keeper", group_id)
    service = PetService(database)
    assert service.adopt_pet(user.user_id, group_id, "事务兽")[0]
    pet = database.get_pet(user.user_id, group_id)
    assert pet is not None
    pet.stage = PetStage.YOUNG
    pet.clean = 50
    pet.age   = 3
    assert database.update_pet(pet)
    return user


def _drop_trigger(database: Database, name: str) -> None:
    database._get_connection().execute(f"DROP TRIGGER {name}")
    database._get_connection().commit()


def test_daily_reset_failure_rolls_back_users_pets_and_scheduler_then_retries(tmp_path):
    database, user = _setup(str(tmp_path / "daily-reset.db"), group_id=73002)
    try:
        persisted_user = database.get_user(user.user_id, user.group_id)
        assert persisted_user is not None
        persisted_user.today_feed_count = 4
        assert database.update_user(persisted_user)
        conn = database._get_connection()
        conn.execute(
            """CREATE TRIGGER fail_daily_pet_age BEFORE UPDATE ON pets
               BEGIN SELECT RAISE(ABORT, 'injected daily age failure'); END"""
        )
        conn.commit()
        period_key = "2026-07-13:73002"

        assert database.run_daily_reset_atomic(period_key, user.group_id) is None
        assert database.get_user(user.user_id, user.group_id).today_feed_count == 4
        assert database.get_pet(user.user_id, user.group_id).age == 3
        assert conn.execute("SELECT COUNT(*) FROM scheduler_runs").fetchone()[0] == 0

        _drop_trigger(database, "fail_daily_pet_age")
        result = database.run_daily_reset_atomic(period_key, user.group_id)
        assert result is not None
        assert (result.users_reset, result.pets_aged) == (1, 1)
        assert database.get_user(user.user_id, user.group_id).today_feed_count == 0
        assert database.get_pet(user.user_id, user.group_id).age == 4
        assert database.run_daily_reset_atomic(period_key, user.group_id) is None
        scheduler = conn.execute("SELECT * FROM scheduler_runs").fetchone()
        assert scheduler["status"] == "completed"
        assert scheduler["attempt_count"] == 1
    finally:
        database.cleanup()


@pytest.mark.asyncio
async def test_weekly_failure_is_retryable_and_announcement_uses_actual_ledger_grant(
    qingpet_runtime,
    monkeypatch,
):
    context, database = qingpet_runtime
    user = _seed_keeper(database, group_id=73003)
    limited_user = database.get_user(user.user_id, user.group_id)
    assert limited_user is not None
    limited_user.today_coins_earned = 498
    assert database.update_user(limited_user)
    before_coins = limited_user.coins
    conn         = database._get_connection()
    conn.execute(
        """CREATE TRIGGER fail_weekly_ledger BEFORE INSERT ON asset_ledger
           BEGIN SELECT RAISE(ABORT, 'injected weekly ledger failure'); END"""
    )
    conn.commit()
    monkeypatch.setattr(qingpet_time, "utc_now", lambda: datetime(2026, 7, 13, 12, 0, tzinfo=UTC))

    assert await qingpet_main.scheduled_weekly_activity(context) == []
    assert database.get_user(user.user_id, user.group_id).coins == before_coins
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM asset_ledger WHERE reason = 'weekly_ranking'"
        ).fetchone()[0]
        == 0
    )
    assert conn.execute("SELECT COUNT(*) FROM scheduler_runs").fetchone()[0] == 0

    _drop_trigger(database, "fail_weekly_ledger")
    messages = await qingpet_main.scheduled_weekly_activity(context)
    assert len(messages) == 1
    rendered = messages[0].message[0]["data"]["text"]
    assert "+2金币" in rendered
    assert "+100金币" not in rendered
    ledger = conn.execute(
        "SELECT delta FROM asset_ledger WHERE reason = 'weekly_ranking'"
    ).fetchone()
    assert ledger is not None and ledger["delta"] == 2
    winner = database.get_user(user.user_id, user.group_id)
    assert winner is not None
    assert winner.coins == before_coins + 2
    assert "本周之星" in winner.titles
    scheduler = conn.execute("SELECT * FROM scheduler_runs").fetchone()
    assert scheduler["status"] == "completed"
    assert await qingpet_main.scheduled_weekly_activity(context) == []


def test_admin_delete_and_audit_log_share_one_transaction(qingpet_db):
    database = qingpet_db
    user = _seed_keeper(database, group_id=73005)
    conn = database._get_connection()
    conn.execute("""CREATE TRIGGER fail_admin_audit BEFORE INSERT ON operation_logs
                    BEGIN SELECT RAISE(ABORT, 'injected audit failure'); END""")
    assert not database.admin_delete_pet_atomic(user.user_id, user.group_id, "operator")
    assert database.get_pet(user.user_id, user.group_id) is not None
    assert conn.execute("SELECT count(*) FROM operation_logs").fetchone()[0] == 0

    _drop_trigger(database, "fail_admin_audit")
    assert database.admin_delete_pet_atomic(user.user_id, user.group_id, "operator")
    assert database.get_pet(user.user_id, user.group_id) is None
    log = conn.execute("SELECT operation_type, target_user_id FROM operation_logs").fetchone()
    assert tuple(log) == ("DELETE", user.user_id)


def test_daily_task_claim_and_ledger_share_one_transaction(tmp_path):
    database, user = _setup(str(tmp_path / "task-reward.db"), group_id=73006)
    try:
        database.get_or_create_daily_tasks(user.user_id, user.group_id)
        conn = database._get_connection()
        conn.execute(
            """UPDATE tasks SET current_value = target_value
               WHERE user_id = ? AND group_id = ? AND task_type = 'feed'""",
            (user.user_id, user.group_id),
        )
        conn.commit()
        before = database.get_user(user.user_id, user.group_id)
        assert before is not None
        conn.execute(
            """CREATE TRIGGER fail_task_ledger BEFORE INSERT ON asset_ledger
               BEGIN SELECT RAISE(ABORT, 'injected task ledger failure'); END"""
        )
        conn.commit()

        assert database.claim_task_reward(user.user_id, user.group_id, "feed") is None
        task = conn.execute(
            "SELECT claimed FROM tasks WHERE user_id = ? AND group_id = ? AND task_type = 'feed'",
            (user.user_id, user.group_id),
        ).fetchone()
        assert task["claimed"] == 0
        assert database.get_user(user.user_id, user.group_id).coins == before.coins

        _drop_trigger(database, "fail_task_ledger")
        granted = database.claim_task_reward(user.user_id, user.group_id, "feed")
        ledger  = conn.execute(
            "SELECT delta FROM asset_ledger WHERE reason = 'daily_task'"
        ).fetchone()
        assert granted == 30
        assert ledger is not None and ledger["delta"] == granted
        assert database.get_user(user.user_id, user.group_id).coins == before.coins + granted
    finally:
        database.cleanup()
