"""核对定时结算、管理操作和任务领奖的事务边界。"""

from __future__ import annotations

from datetime import UTC, datetime

from plugins.qingpet import main as qingpet_main
from plugins.qingpet import utils as qingpet_time
from plugins.qingpet.services.database import Database
from plugins.qingpet.services.pet_service import PetService
from plugins.qingpet.services.user_service import UserService
from plugins.qingpet.utils.constants import PetStage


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


def test_daily_reset_failure_rolls_back_users_pets_and_scheduler_then_retries(
    qingpet_db, qingpet_sql
):
    database = qingpet_db
    user = _seed_keeper(database, group_id=73002)
    persisted = database.get_user(user.user_id, user.group_id)
    assert persisted is not None
    persisted.today_feed_count = 4
    assert database.update_user(persisted)
    qingpet_sql(
        database,
        """CREATE TRIGGER fail_daily_pet_age BEFORE UPDATE ON pets
           BEGIN SELECT RAISE(ABORT, 'injected daily age failure'); END""",
    )
    period_key = "2026-07-13:73002"

    assert database.run_daily_reset_atomic(period_key, user.group_id) is None
    assert database.get_user(user.user_id, user.group_id).today_feed_count == 4
    assert database.get_pet(user.user_id, user.group_id).age == 3
    assert qingpet_sql(database, "SELECT COUNT(*) FROM scheduler_runs")[0][0] == 0

    qingpet_sql(database, "DROP TRIGGER fail_daily_pet_age")
    result = database.run_daily_reset_atomic(period_key, user.group_id)
    assert result is not None
    assert (result.users_reset, result.pets_aged) == (1, 1)
    assert database.get_user(user.user_id, user.group_id).today_feed_count == 0
    assert database.get_pet(user.user_id, user.group_id).age == 4
    assert database.run_daily_reset_atomic(period_key, user.group_id) is None
    scheduler = qingpet_sql(database, "SELECT * FROM scheduler_runs")[0]
    assert scheduler["status"] == "completed"


async def test_weekly_failure_is_retryable_and_announcement_uses_actual_grant(
    qingpet_runtime, qingpet_sql, monkeypatch
):
    context, database = qingpet_runtime
    user = _seed_keeper(database, group_id=database.group_key("qq", 73003))
    limited_user = database.get_user(user.user_id, user.group_id)
    assert limited_user is not None
    limited_user.today_coins_earned = 498
    assert database.update_user(limited_user)
    before_coins = limited_user.coins
    qingpet_sql(
        database,
        """CREATE TRIGGER fail_weekly_title BEFORE INSERT ON title_expiry
           BEGIN SELECT RAISE(ABORT, 'injected weekly title failure'); END""",
    )
    monkeypatch.setattr(qingpet_time, "utc_now", lambda: datetime(2026, 7, 13, 12, 0, tzinfo=UTC))

    assert await qingpet_main.scheduled_weekly_activity(context) == []
    assert database.get_user(user.user_id, user.group_id).coins == before_coins
    assert qingpet_sql(database, "SELECT COUNT(*) FROM scheduler_runs")[0][0] == 0

    qingpet_sql(database, "DROP TRIGGER fail_weekly_title")
    messages = await qingpet_main.scheduled_weekly_activity(context)
    assert len(messages) == 1
    rendered = messages[0].message[0]["data"]["text"]
    assert "+2金币" in rendered
    assert "+100金币" not in rendered
    winner = database.get_user(user.user_id, user.group_id)
    assert winner is not None
    assert winner.coins == before_coins + 2
    assert "本周之星" in winner.titles
    scheduler = qingpet_sql(database, "SELECT * FROM scheduler_runs")[0]
    assert scheduler["status"] == "completed"
    assert await qingpet_main.scheduled_weekly_activity(context) == []


def test_admin_delete_and_audit_log_share_one_transaction(qingpet_db, qingpet_sql):
    database = qingpet_db
    user = _seed_keeper(database, group_id=73005)
    qingpet_sql(
        database,
        """CREATE TRIGGER fail_admin_audit BEFORE INSERT ON operation_logs
                             BEGIN SELECT RAISE(ABORT, 'injected audit failure'); END""",
    )
    assert not database.admin_delete_pet_atomic(user.user_id, user.group_id, "operator")
    assert database.get_pet(user.user_id, user.group_id) is not None
    assert qingpet_sql(database, "SELECT count(*) FROM operation_logs")[0][0] == 0

    qingpet_sql(database, "DROP TRIGGER fail_admin_audit")
    assert database.admin_delete_pet_atomic(user.user_id, user.group_id, "operator")
    assert database.get_pet(user.user_id, user.group_id) is None
    log = qingpet_sql(database, "SELECT operation_type, target_user_id FROM operation_logs")[0]
    assert tuple(log) == ("DELETE", user.user_id)


def test_daily_task_claim_and_reward_share_one_transaction(qingpet_db, qingpet_sql):
    database = qingpet_db
    user = _seed_keeper(database, group_id=73006)
    database.get_or_create_daily_tasks(user.user_id, user.group_id)
    qingpet_sql(
        database,
        """UPDATE tasks SET current_value = target_value
           WHERE user_id = ? AND group_id = ? AND task_type = 'feed'""",
        (user.user_id, user.group_id),
    )
    before = database.get_user(user.user_id, user.group_id)
    assert before is not None
    qingpet_sql(
        database,
        """CREATE TRIGGER fail_task_reward BEFORE UPDATE OF coins ON users
           BEGIN SELECT RAISE(ABORT, 'injected task reward failure'); END""",
    )

    assert database.claim_task_reward(user.user_id, user.group_id, "feed") is None
    task = qingpet_sql(
        database,
        "SELECT claimed FROM tasks WHERE user_id = ? AND group_id = ? AND task_type = 'feed'",
        (user.user_id, user.group_id),
    )[0]
    assert task["claimed"] == 0
    assert database.get_user(user.user_id, user.group_id).coins == before.coins

    qingpet_sql(database, "DROP TRIGGER fail_task_reward")
    granted = database.claim_task_reward(user.user_id, user.group_id, "feed")
    assert granted == 30
    assert database.get_user(user.user_id, user.group_id).coins == before.coins + granted
