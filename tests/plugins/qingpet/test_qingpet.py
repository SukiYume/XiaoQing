import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from itertools import count
from types import SimpleNamespace

from core.sdk.interfaces import PluginPrincipal
from core.sdk.message import PluginRequest
from plugins.qingpet import main as qingpet_main
from plugins.qingpet.services import database_community
from plugins.qingpet.services.database_types import MinigameOutcome
from plugins.qingpet.services.economy_service import EconomyService
from plugins.qingpet.services.item_service import ItemService
from plugins.qingpet.services.pet_service import PetService
from plugins.qingpet.services.social_service import SocialService
from plugins.qingpet.services.user_service import UserService
from plugins.qingpet.utils.constants import PetStatus
from tests.helpers.assertions import text_segments_text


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


def test_pet_feed(qingpet_db):
    user_service = UserService(qingpet_db)
    user         = user_service.get_or_create_user("test_user", 123456)

    pet_service = PetService(qingpet_db)
    pet_service.adopt_pet("test_user", 123456, "小白")

    pet = qingpet_db.get_pet("test_user", 123456)
    success, _message, coins = pet_service.feed_pet(pet, user, "apple")
    assert success
    assert coins > 0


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

    def balances():
        return [qingpet_db.get_user(name, 123456).coins for name in ("visitor", "owner")]

    initial = balances()
    success, _ = social_service.visit_pet("visitor", "owner", 123456, message_id="qq-1")
    after = balances()
    assert success and all(end > start for start, end in zip(initial, after, strict=True))
    assert social_service.visit_pet("visitor", "owner", 123456, message_id="qq-1")[0]
    assert balances() == after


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
    user_service.get_or_create_user("test_user", qingpet_db.group_key("qq", 123456))
    pet_service = PetService(qingpet_db)
    pet_service.adopt_pet("test_user", qingpet_db.group_key("qq", 123456), "小白")

    assert (
        qingpet_db.update_group_config_field(qingpet_db.group_key("qq", 123456), "enabled", False)
        is True
    )

    pet, resolved_group_id, _, err = resolve_pet_for_self_command(
        qingpet_db, "test_user", 0, "123456", "状态"
    )

    assert pet is None
    assert resolved_group_id == qingpet_db.group_key("qq", 123456)
    assert "尚未启用" in err


def test_market_settles_racing_buyers_and_refunds_exact_expiry(qingpet_db, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from plugins.qingpet import utils as pet_time

    now = datetime(2026, 7, 13, 12)
    monkeypatch.setattr(pet_time, "utc_now", lambda: now)
    db    = qingpet_db
    group = 123456
    users = UserService(db)
    for actor in ("seller", "first", "second"):
        users.get_or_create_user(actor, group)
        assert PetService(db).adopt_pet(actor, group, actor)[0]
    outsider = users.get_or_create_user("first", group + 1)
    assert db.purchase_item_atomic("seller", group, "apple", 6, 0)[0]
    economy = EconomyService(db)
    assert economy.get_group_stats(group)["ledger_status"] == "baseline_created"

    def list_apples():
        assert db.create_trade_listing_atomic("seller", group, "apple", 3, 90, 1, 5)
        return db.get_active_listings(group)[0]["id"]

    def race(*operations):
        barrier = Barrier(len(operations))

        def start(operation):
            barrier.wait(timeout=5)
            return operation()

        with ThreadPoolExecutor(len(operations)) as pool:
            return list(pool.map(start, operations))

    sale = list_apples()
    assert not db.purchase_trade_listing(sale, "first", group + 1, 0.05)[0]
    assert db.get_user("first", group + 1).coins == outsider.coins
    assert not db.get_or_create_inventory("first", group + 1).items
    results = race(
        lambda: db.purchase_trade_listing(sale, "first", group, 0.05),
        lambda: db.purchase_trade_listing(sale, "second", group, 0.05),
    )
    assert sum(ok for ok, _ in results) == 1
    for name, (won, receipt) in zip(("first", "second"), results, strict=True):
        if won:
            assert receipt["tax"] == 4
        assert db.get_user(name, group).coins == (10 if won else 100)
        assert db.get_or_create_inventory(name, group).get_item_count("apple") == (3 if won else 0)

    expiring = list_apples()
    now += timedelta(hours=1)
    purchased, cancelled, _ = race(
        lambda: db.purchase_trade_listing(expiring, "first", group, 0.05)[0],
        lambda: db.cancel_trade_listing(expiring, "seller", group),
        lambda: db.settle_expired_trade_listings(group),
    )
    assert not purchased and not cancelled
    assert db.settle_expired_trade_listings(group) == 0
    assert db.get_or_create_inventory("seller", group).items == {"apple": 3}
    assert db.get_user("seller", group).coins == 186
    assert db.get_active_listings(group) == []
    stats = economy.get_group_stats(group)
    assert stats["total_coins"] == 296 and stats["ledger_consistent"]
    ledger = db._get_connection().execute(
        "SELECT delta FROM asset_ledger WHERE reference_id=?", (f"trade-expire:{expiring}",)
    )
    assert [row[0] for row in ledger] == [3]


def test_offline_snapshot_includes_committed_wal(tmp_path):
    from scripts.migrate_addresses import snapshot

    rel  = "qingpet/qingpet/qingpet.db"
    root = tmp_path / "data"
    path = root / rel
    path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(path)) as source:
        source.execute("PRAGMA journal_mode=WAL")
        source.execute("CREATE TABLE review_marker(value INTEGER)")
        source.commit()
        source.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        source.execute("INSERT INTO review_marker VALUES (42)")
        source.commit()
        copied = snapshot({"data": root}, tmp_path / "stage")
        with closing(sqlite3.connect(copied["data"] / rel)) as backup:
            assert backup.execute("SELECT value FROM review_marker").fetchall() == [(42,)]


def test_qingpet_day_boundary_is_shanghai(monkeypatch):
    from plugins.qingpet import utils as clock
    from plugins.qingpet import utils as pet_time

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


async def test_real_command_entry_reuses_one_pet_and_invalid_steps_do_not_mutate(
    monkeypatch, qingpet_runtime
):
    """领养、查看、改名、睡醒和删除必须作用于同一只真实宠物。"""

    context, qingpet_db = qingpet_runtime
    group_id = qingpet_db.group_key("qq", 880_721_001)
    user_id  = "qq:880721002"
    event    = {
        "message_type": "group",
        "group_id"    : 880_721_001,
        "user_id"     : "880721002",
        "message_id"  : 1,
    }
    context.principal = PluginPrincipal(
        kind="user", user_id=event["user_id"], group_id=event["group_id"]
    )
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
    with closing(sqlite3.connect(qingpet_db.db_path)) as connection, connection:
        connection.execute(
            "UPDATE group_configs SET sensitive_words=? WHERE group_id=?", ("broken-json", group_id)
        )
    assert "安全停用" in await call("adopt 不应领养")
    assert qingpet_db.get_pet(user_id, group_id) is None
