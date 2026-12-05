import sqlite3
from datetime import datetime, timedelta
from itertools import count
from types import SimpleNamespace

import pytest

from core.message import PluginRequest
from plugins.qingpet import main as qingpet_main
from plugins.qingpet.commands.admin_commands import handle_manage_disable, handle_manage_enable
from plugins.qingpet.services import database_community
from plugins.qingpet.services.admin_service import set_group_config
from plugins.qingpet.services.database_types import MinigameOutcome
from plugins.qingpet.services.economy_service import EconomyService
from plugins.qingpet.services.item_service import ItemService
from plugins.qingpet.services.pet_service import PetService
from plugins.qingpet.services.social_service import SocialService
from plugins.qingpet.services.user_service import UserService
from plugins.qingpet.utils.constants import PetStatus
from tests.helpers.assertions import text_segments_text
from tests.helpers.sqlite_test_support import trace_sql_statements


def test_user_creation(qingpet_db):
    user_service = UserService(qingpet_db)
    user         = user_service.get_or_create_user("test_user", 123456)
    assert user.user_id == "test_user"
    assert user.group_id == 123456
    assert user.coins == 100


def test_group_economy_stats_use_constant_query_count(qingpet_db):
    user_service = UserService(qingpet_db)
    pet_service  = PetService(qingpet_db)
    for index in range(4):
        user_id = f"stats-user-{index}"
        user_service.get_or_create_user(user_id, 123456)
        pet_service.adopt_pet(user_id, 123456, f"统计宠{index}")

    with trace_sql_statements(qingpet_db._get_connection()) as statements:
        stats = EconomyService(qingpet_db).get_group_stats(123456)

    selects = [
        statement
        for statement in statements
        if statement.lstrip().upper().startswith(("SELECT", "WITH"))
    ]
    assert len(selects) == 3
    assert stats["total_pets"] == 4
    assert stats["total_coins"] == 400
    assert stats["ledger_status"] == "baseline_created"
    assert stats["ledger_consistent"] is True


def test_group_economy_stats_detect_unledgered_balance_drift(qingpet_db):
    user_service = UserService(qingpet_db)
    pet_service  = PetService(qingpet_db)
    user_service.get_or_create_user("ledger-user", 123456)
    pet_service.adopt_pet("ledger-user", 123456, "账本宠")
    service = EconomyService(qingpet_db)

    baseline   = service.get_group_stats(123456)
    settlement = qingpet_db.settle_minigame_atomic(
        "ledger-user",
        123456,
        "reconciliation_test",
        reference_id     = "reconciliation-test:credit",
        cooldown_seconds = 0,
        outcome_factory=lambda _pet, _opponent: MinigameOutcome(requested_coins=25),
    )
    consistent = service.get_group_stats(123456)
    user       = qingpet_db.get_user("ledger-user", 123456)
    user.coins -= 10
    assert qingpet_db.update_user(user) is True
    after_user_update = service.get_group_stats(123456)
    bought_item, _ = qingpet_db.purchase_item_atomic("ledger-user", 123456, "apple", 1, 5)
    after_item_purchase = service.get_group_stats(123456)
    bought_dress, _ = qingpet_db.purchase_dress_atomic(
        "ledger-user", 123456, "red_hat", "coins", 50
    )
    after_dress_purchase = service.get_group_stats(123456)
    connection           = qingpet_db._get_connection()
    connection.execute(
        "UPDATE users SET coins = coins + 7 WHERE user_id = ? AND group_id = ?",
        ("ledger-user", 123456),
    )
    connection.commit()
    mismatched = service.get_group_stats(123456)

    assert baseline["ledger_status"] == "baseline_created"
    assert settlement.success is True
    assert settlement.coin_grant == 25
    assert consistent["total_coins"] == 125
    assert consistent["ledger_status"] == "consistent"
    assert consistent["ledger_difference"] == 0
    assert after_user_update["total_coins"] == 115
    assert after_user_update["ledger_consistent"] is True
    assert bought_item is True
    assert after_item_purchase["total_coins"] == 110
    assert after_item_purchase["ledger_consistent"] is True
    assert bought_dress is True
    assert after_dress_purchase["total_coins"] == 60
    assert after_dress_purchase["ledger_consistent"] is True
    assert mismatched["total_coins"] == 67
    assert mismatched["ledger_expected_coins"] == 60
    assert mismatched["ledger_difference"] == 7
    assert mismatched["ledger_consistent"] is False
    assert "⚠️ 金币账本" in service.format_stats(123456)


def test_pet_adopt(qingpet_db):
    user_service = UserService(qingpet_db)
    user_service.get_or_create_user("test_user", 123456)

    pet_service = PetService(qingpet_db)
    success, message = pet_service.adopt_pet("test_user", 123456, "小白")
    assert success
    assert "小白" in message


def test_pet_feed(qingpet_db):
    user_service = UserService(qingpet_db)
    user         = user_service.get_or_create_user("test_user", 123456)

    pet_service = PetService(qingpet_db)
    pet_service.adopt_pet("test_user", 123456, "小白")

    pet = qingpet_db.get_pet("test_user", 123456)
    success, _message, coins = pet_service.feed_pet(pet, user, "apple")
    assert success
    assert coins > 0


def test_pet_play(qingpet_db):
    user_service = UserService(qingpet_db)
    user         = user_service.get_or_create_user("test_user", 123456)

    pet_service = PetService(qingpet_db)
    pet_service.adopt_pet("test_user", 123456, "小白")

    pet = qingpet_db.get_pet("test_user", 123456)
    success, _message, _coins = pet_service.play_with_pet(pet, user)
    assert success
    assert pet.intimacy > 0


def test_pet_sleep_and_wake(qingpet_db):
    pet_service = PetService(qingpet_db)
    pet_service.adopt_pet("test_user", 123456, "小白")

    pet = qingpet_db.get_pet("test_user", 123456)

    success, message = pet_service.sleep_pet(pet)
    assert success
    assert "睡觉" in message

    success, message = pet_service.wake_pet(pet)
    assert success
    assert "睡醒" in message


def test_item_service(qingpet_db):
    item_service = ItemService(qingpet_db)
    user_service = UserService(qingpet_db)
    _user        = user_service.get_or_create_user("test_user", 123456)

    success, _message = item_service.buy_item("test_user", 123456, "apple", 5)
    assert success

    inventory = item_service.get_inventory("test_user", 123456)
    assert inventory.get_item_count("apple") == 5


def test_social_visit(qingpet_db):
    user_service = UserService(qingpet_db)
    user_service.get_or_create_user("visitor", 123456)
    user_service.get_or_create_user("owner", 123456)

    pet_service = PetService(qingpet_db)
    pet_service.adopt_pet("owner", 123456, "小白")

    social_service = SocialService(qingpet_db)
    success, _message = social_service.visit_pet("visitor", "owner", 123456)
    assert success


def test_social_ranking(qingpet_db):
    pet_service  = PetService(qingpet_db)
    user_service = UserService(qingpet_db)

    for i in range(5):
        user_id = f"user{i}"
        user_service.get_or_create_user(user_id, 123456)
        pet_service.adopt_pet(user_id, 123456, f"宠物{i}")

    social_service = SocialService(qingpet_db)
    ranking        = social_service.get_ranking(123456, "care_score", 10)
    assert len(ranking) == 5


def test_admin_enable_disable(qingpet_db):
    assert handle_manage_disable("10001", 123456, "", qingpet_db)[0]
    assert not qingpet_db.get_group_config(123456).enabled
    assert handle_manage_enable("10001", 123456, "", qingpet_db)[0]
    assert qingpet_db.get_group_config(123456).enabled


def test_admin_config(qingpet_db):
    assert set_group_config(qingpet_db, 123456, "economy_multiplier", "2.0")
    assert set_group_config(qingpet_db, 123456, "trade_enabled", "no")
    assert not set_group_config(qingpet_db, 123456, "economy_multiplier", "20")
    assert not set_group_config(qingpet_db, 123456, "trade_enabled", "maybe")
    assert not set_group_config(qingpet_db, 123456, "enabled", "true")

    config = qingpet_db.get_group_config(123456)
    assert config.economy_multiplier == 2.0
    assert not config.trade_enabled


def test_user_daily_reset(qingpet_db):
    user_service = UserService(qingpet_db)
    user         = user_service.get_or_create_user("test_user", 123456)

    user.today_coins_earned = 100
    user.today_feed_count   = 5
    qingpet_db.update_user(user)

    result = qingpet_db.run_daily_reset_atomic("test-user-daily-reset:123456", 123456)
    assert result is not None
    assert result.users_reset >= 1

    user = qingpet_db.get_user("test_user", 123456)
    assert user.today_coins_earned == 0
    assert user.today_feed_count == 0


def test_admin_reset_clears_pet_cooldowns_and_social_cooldowns(qingpet_db):
    user_service = UserService(qingpet_db)
    user_service.get_or_create_user("test_user", 123456)

    pet_service = PetService(qingpet_db)
    pet_service.adopt_pet("test_user", 123456, "小白")

    pet = qingpet_db.get_pet("test_user", 123456)
    pet.last_feed = datetime.now() - timedelta(minutes=1)
    pet.last_clean = datetime.now() - timedelta(minutes=1)
    pet.last_play = datetime.now() - timedelta(minutes=1)
    pet.last_train = datetime.now() - timedelta(minutes=1)
    pet.last_explore = datetime.now() - timedelta(minutes=1)
    pet.status = PetStatus.SICK
    pet.status_expire_time = datetime.now() + timedelta(hours=1)
    qingpet_db.update_pet(pet)

    user = qingpet_db.get_user("test_user", 123456)
    user.last_visit_time = datetime.now() - timedelta(minutes=1)
    user.last_gift_time = datetime.now() - timedelta(minutes=1)
    qingpet_db.update_user(user)

    assert qingpet_db.admin_reset_user_pet_atomic("test_user", 123456, "ADMIN") is True

    reset_pet  = qingpet_db.get_pet("test_user", 123456)
    reset_user = qingpet_db.get_user("test_user", 123456)

    assert reset_pet.status == PetStatus.NORMAL
    assert reset_pet.status_expire_time is None
    assert reset_pet.last_feed is None
    assert reset_pet.last_clean is None
    assert reset_pet.last_play is None
    assert reset_pet.last_train is None
    assert reset_pet.last_explore is None
    assert reset_user.last_visit_time is None
    assert reset_user.last_gift_time is None


def test_resolve_pet_for_self_command_rejects_disabled_group_in_private(qingpet_db):
    from plugins.qingpet.commands.basic_commands import resolve_pet_for_self_command

    user_service = UserService(qingpet_db)
    user_service.get_or_create_user("test_user", 123456)
    pet_service = PetService(qingpet_db)
    pet_service.adopt_pet("test_user", 123456, "小白")

    assert qingpet_db.update_group_config_field(123456, "enabled", False) is True

    pet, resolved_group_id, _, err = resolve_pet_for_self_command(
        qingpet_db,
        "test_user",
        0,
        "123456",
        "状态",
    )

    assert pet is None
    assert resolved_group_id == 123456
    assert "尚未启用" in err


@pytest.mark.asyncio
async def test_trade_cancel_returns_item_to_listing_group_inventory(qingpet_db):
    from plugins.qingpet.commands.new_commands import _trade_cancel, _trade_sell

    UserService(qingpet_db).get_or_create_user("seller", 123456)
    assert qingpet_db.purchase_item_atomic("seller", 123456, "apple", 2, 0)[0] is True

    ok, _ = _trade_sell("seller", 123456, "apple 2 20", qingpet_db)
    assert ok is True

    ok, _ = _trade_cancel("seller", 999999, "1", qingpet_db)
    assert ok is False

    ok, _ = _trade_cancel("seller", 123456, "1", qingpet_db)
    assert ok is True

    listing_group_inventory = qingpet_db.get_or_create_inventory("seller", 123456)
    other_group_inventory   = qingpet_db.get_or_create_inventory("seller", 999999)
    assert listing_group_inventory.get_item_count("apple") == 2
    assert other_group_inventory.get_item_count("apple") == 0


def test_purchase_trade_listing_updates_users_and_inventory(qingpet_db):
    user_service = UserService(qingpet_db)
    seller       = user_service.get_or_create_user("seller", 123456)
    buyer        = user_service.get_or_create_user("buyer", 123456)
    seller.coins = 100
    buyer.coins  = 200
    qingpet_db.update_user(seller)
    qingpet_db.update_user(buyer)
    pet_service = PetService(qingpet_db)
    assert pet_service.adopt_pet("seller", 123456, "卖家宠")[0] is True
    assert pet_service.adopt_pet("buyer", 123456, "买家宠")[0] is True
    economy_service = EconomyService(qingpet_db)
    assert economy_service.get_group_stats(123456)["ledger_status"] == "baseline_created"

    assert qingpet_db.purchase_item_atomic("seller", 123456, "apple", 3, 0)[0] is True
    assert qingpet_db.create_trade_listing_atomic("seller", 123456, "apple", 3, 90, 72, 10) is True

    success, result = qingpet_db.purchase_trade_listing(1, "buyer", 123456, 0.05)

    assert success is True
    assert result["tax"] == 4
    assert qingpet_db.get_user("buyer", 123456).coins == 110
    assert qingpet_db.get_user("seller", 123456).coins == 186
    assert qingpet_db.get_or_create_inventory("buyer", 123456).get_item_count("apple") == 3
    assert qingpet_db.get_listing_by_id(1) is None
    stats = economy_service.get_group_stats(123456)
    assert stats["total_coins"] == 296
    assert stats["ledger_consistent"] is True


def test_pet_show_votes_allow_multiple_votes_per_user(qingpet_db):
    user_service = UserService(qingpet_db)
    pet_service  = PetService(qingpet_db)
    user_service.get_or_create_user("voter", 123456)
    user_service.get_or_create_user("pet_a", 123456)
    user_service.get_or_create_user("pet_b", 123456)
    pet_service.adopt_pet("pet_a", 123456, "展示宠A")
    pet_service.adopt_pet("pet_b", 123456, "展示宠B")
    show_id = qingpet_db.create_pet_show(123456, "春季展示会", 24)
    assert show_id is not None

    assert qingpet_db.vote_pet_show_atomic(show_id, "voter", "pet_a", 5) is True
    assert qingpet_db.vote_pet_show_atomic(show_id, "voter", "pet_b", 5) is True

    votes = qingpet_db.get_pet_show_votes(show_id)
    assert votes["pet_a"] == 1
    assert votes["pet_b"] == 1


def test_admin_ban_user_logs_operator_id(qingpet_db):
    user_service = UserService(qingpet_db)
    user_service.get_or_create_user("target", 123456)

    assert qingpet_db.admin_set_ban_atomic("target", 123456, "operator", days=3) is True

    logs = qingpet_db.get_operation_logs(123456, 5)
    assert logs
    assert logs[0].user_id == "operator"


def test_qingpet_backup_contains_committed_wal(tmp_path):
    from plugins.qingpet.services.database import Database

    path   = tmp_path / "pet.db"
    source = sqlite3.connect(path)
    source.execute("PRAGMA journal_mode=WAL")
    source.execute("CREATE TABLE review_marker(value INTEGER)")
    source.commit()
    source.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    source.execute("INSERT INTO review_marker VALUES (42)")
    source.commit()
    database = Database(str(path))
    try:
        backup = sqlite3.connect(str(path) + ".pre-migration-v0.bak")
        try:
            assert backup.execute("SELECT value FROM review_marker").fetchall() == [(42,)]
        finally:
            backup.close()
    finally:
        database.cleanup()
        source.close()


def test_qingpet_day_boundary_is_shanghai(monkeypatch):
    from plugins.qingpet.utils import time as clock
    from plugins.qingpet.utils import time as pet_time

    for value, expected in [
        (datetime(2030, 1, 1, 15, 59), "2030-01-01"),
        (datetime(2030, 1, 1, 16), "2030-01-02"),
        (datetime(2030, 1, 2), "2030-01-02"),
    ]:
        monkeypatch.setattr(pet_time, "utc_now", lambda value=value: value)
        monkeypatch.setattr(clock, "utc_now", lambda value=value: value)
        assert pet_time.business_date() == clock.business_date() == expected


def test_qingpet_decay_persists_fractional_progress(tmp_path, monkeypatch):
    from plugins.qingpet.services import pet_service
    from plugins.qingpet.services.database import Database

    database = Database(str(tmp_path / "decay.db"))
    base     = datetime(2030, 1, 1)
    current  = base
    monkeypatch.setattr(pet_service, "utc_now", lambda: current)
    service = pet_service.PetService(database)
    try:
        for actor in ("a", "b"):
            assert service.adopt_pet(actor, 1, actor)[0]
            pet             = database.get_pet(actor, 1)
            pet.last_update = base
            assert database.update_pet(pet)
        for minute in range(1, 21):
            current = base + timedelta(minutes=minute)
            service.apply_decay(database.get_pet("a", 1), is_trustee_override=False)
        service.apply_decay(database.get_pet("b", 1), is_trustee_override=False)
        a, b = (database.get_pet("a", 1), database.get_pet("b", 1))
        assert [getattr(a, key) for key in ("hunger", "mood", "clean", "energy", "health")] == [
            getattr(b, key) for key in ("hunger", "mood", "clean", "energy", "health")
        ]
    finally:
        database.cleanup()


@pytest.mark.asyncio
async def test_real_command_entry_reuses_one_pet_and_invalid_steps_do_not_mutate(
    monkeypatch: pytest.MonkeyPatch,
    qingpet_runtime,
) -> None:
    """领养、查看、改名、睡醒和删除必须作用于同一只真实宠物。"""

    context, qingpet_db = qingpet_runtime
    group_id = 880_721_001
    user_id  = "880721002"
    event    = {
        "message_type": "group",
        "group_id"    : group_id,
        "user_id"     : int(user_id),
        "message_id"  : 1,
    }
    assert qingpet_db.update_group_config_field(group_id, "enabled", True) is True

    times = count(1_800_000_000, 11)
    monkeypatch.setattr(database_community, "time", SimpleNamespace(time=lambda: next(times)))

    async def call(args: str) -> str:
        result = await qingpet_main.handle(
            PluginRequest(command="qingpet", args=args, event=event), context
        )
        return text_segments_text(result, separator="\n")

    assert "还没有宠物" in await call("status")
    assert "请提供宠物名字" in await call("adopt")
    assert qingpet_db.get_pet(user_id, group_id) is None

    assert "小青团" in await call("adopt 小青团")
    pet = qingpet_db.get_pet(user_id, group_id)
    assert pet is not None
    original_pet_id = pet.id

    duplicate_text = await call("adopt 第二只")
    assert "已经" in duplicate_text or "只能" in duplicate_text
    pet = qingpet_db.get_pet(user_id, group_id)
    assert pet is not None
    assert pet.id == original_pet_id
    assert pet.name == "小青团"
    assert "小青团" in await call("status")

    assert "请提供新名字" in await call("rename")
    unchanged = qingpet_db.get_pet(user_id, group_id)
    assert unchanged is not None and unchanged.name == "小青团"

    assert "小蓝团" in await call("rename 小蓝团")
    renamed = qingpet_db.get_pet(user_id, group_id)
    assert renamed is not None
    assert renamed.id == original_pet_id
    assert renamed.name == "小蓝团"

    assert "睡" in await call("sleep")
    sleeping = qingpet_db.get_pet(user_id, group_id)
    assert sleeping is not None and sleeping.status == PetStatus.SLEEPING
    second_sleep = await call("sleep")
    assert "已经" in second_sleep or "正在" in second_sleep
    still_sleeping = qingpet_db.get_pet(user_id, group_id)
    assert still_sleeping is not None and still_sleeping.status == PetStatus.SLEEPING

    assert "睡醒" in await call("wake")
    awake = qingpet_db.get_pet(user_id, group_id)
    assert awake is not None and awake.status != PetStatus.SLEEPING
    second_wake = await call("wake")
    assert "没有" in second_wake or "已经" in second_wake
    still_awake = qingpet_db.get_pet(user_id, group_id)
    assert still_awake is not None and still_awake.status != PetStatus.SLEEPING

    assert qingpet_db.admin_delete_pet_atomic(user_id, group_id, "lifecycle-test")
    assert qingpet_db.get_pet(user_id, group_id) is None
    assert "还没有宠物" in await call("status")
