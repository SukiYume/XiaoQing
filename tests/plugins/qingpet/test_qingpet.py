import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from itertools import count
from types import SimpleNamespace

from core.sdk.interfaces import PluginPrincipal
from core.sdk.message import PluginRequest
from plugins.qingpet import main as qingpet_main
from plugins.qingpet.commands.admin_commands import handle_manage_stats
from plugins.qingpet.commands.advanced_commands import handle_use
from plugins.qingpet.services import database_community
from plugins.qingpet.services.database_types import MinigameOutcome
from plugins.qingpet.services.item_service import buy_item
from plugins.qingpet.services.pet_service import PetService
from plugins.qingpet.services.social_service import SocialService
from plugins.qingpet.services.user_service import UserService
from plugins.qingpet.utils.constants import PetStatus
from tests.helpers.assertions import text_segments_text


def test_group_stats_follow_the_coins_of_pet_owners(qingpet_db):
    group = 123456
    users = UserService(qingpet_db)
    for name in ("keeper", "visitor"):
        users.get_or_create_user(name, group)
    PetService(qingpet_db).adopt_pet("keeper", group, "小白")

    def total_coins():
        return qingpet_db.get_group_economy_snapshot(group).total_coins

    # 只统计有宠物的人
    assert total_coins() == 100
    settlement = qingpet_db.settle_minigame_atomic(
        "keeper",
        group,
        "dice",
        reference_id     = "stats:credit",
        cooldown_seconds = 0,
        outcome_factory=lambda _pet, _opponent: MinigameOutcome(requested_coins=25),
    )
    assert settlement.coin_grant == 25 and total_coins() == 125
    user = qingpet_db.get_user("keeper", group)
    user.coins -= 10
    assert qingpet_db.update_user(user) and total_coins() == 115
    assert qingpet_db.purchase_item_atomic("keeper", group, "apple", 1, 5)[0]
    assert total_coins() == 110
    assert qingpet_db.purchase_dress_atomic("keeper", group, "red_hat", "coins", 50)[0]
    ok, report = handle_manage_stats("admin", group, "", qingpet_db)
    assert ok and "60" in report


def test_pet_feed(qingpet_db):
    user_service = UserService(qingpet_db)
    user         = user_service.get_or_create_user("test_user", 123456)

    pet_service = PetService(qingpet_db)
    pet_service.adopt_pet("test_user", 123456, "小白")

    pet    = qingpet_db.get_pet("test_user", 123456)
    before = user.coins
    assert pet_service.feed_pet(pet, user, "apple")[0]
    assert user.coins > before


def test_bought_items_arrive_in_the_backpack(qingpet_db):
    UserService(qingpet_db).get_or_create_user("test_user", 123456)

    assert buy_item(qingpet_db, "test_user", 123456, "apple", 5)[0]

    assert qingpet_db.get_or_create_inventory("test_user", 123456).items == {"apple": 5}


def test_a_toy_cheers_the_pet_up_and_is_used_up(qingpet_db):
    UserService(qingpet_db).get_or_create_user("test_user", 123456)
    PetService(qingpet_db).adopt_pet("test_user", 123456, "小白")
    pet      = qingpet_db.get_pet("test_user", 123456)
    pet.mood = 50
    assert qingpet_db.update_pet(pet)
    assert buy_item(qingpet_db, "test_user", 123456, "ball", 1)[0]

    assert handle_use("test_user", 123456, "小球", qingpet_db)[0]
    assert qingpet_db.get_pet("test_user", 123456).mood == 60
    assert not handle_use("test_user", 123456, "小球", qingpet_db)[0]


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


def test_admin_reset_clears_cooldowns_so_the_pet_can_be_fed_again(qingpet_db):
    user_service = UserService(qingpet_db)
    pet_service  = PetService(qingpet_db)
    user_service.get_or_create_user("test_user", 123456)
    pet_service.adopt_pet("test_user", 123456, "小白")

    def feed():
        pet  = qingpet_db.get_pet("test_user", 123456)
        user = qingpet_db.get_user("test_user", 123456)
        return pet_service.feed_pet(pet, user, "apple")

    assert feed()[0]
    ok, message = feed()
    assert not ok and "冷却" in message

    pet        = qingpet_db.get_pet("test_user", 123456)
    pet.status = PetStatus.SICK
    pet.status_expire_time = datetime.now() + timedelta(hours=1)
    assert qingpet_db.update_pet(pet)

    assert qingpet_db.admin_reset_user_pet_atomic("test_user", 123456, "ADMIN") is True

    reset_pet = qingpet_db.get_pet("test_user", 123456)
    assert reset_pet.status == PetStatus.NORMAL
    assert reset_pet.status_expire_time is None
    assert feed()[0]


def test_private_commands_respect_the_chosen_groups_switch_and_ban(qingpet_db):
    from plugins.qingpet.commands.basic_commands import handle_status, resolve_pet_for_self_command

    group, other = qingpet_db.group_key("qq", 123456), qingpet_db.group_key("qq", 654321)
    for group_key, name in ((group, "小白"), (other, "小黑")):
        UserService(qingpet_db).get_or_create_user("test_user", group_key)
        PetService(qingpet_db).adopt_pet("test_user", group_key, name)

    def resolve():
        return resolve_pet_for_self_command(qingpet_db, "test_user", 0, "123456 苹果", "喂食")

    def status():
        return handle_status("test_user", 0, "123456", qingpet_db)

    def listed():
        """私聊不带群号时列出的宠物名。"""
        ok, text = handle_status("test_user", 0, "", qingpet_db)
        return [name for name in ("小白", "小黑") if ok and name in text]

    assert listed() == ["小白", "小黑"]
    assert qingpet_db.update_group_config_field(group, "enabled", False) is True
    assert isinstance(resolve(), str)
    assert status()[0] is False
    assert listed() == ["小黑"]

    # 同一条命令只在群重新开启后才选中宠物，并去掉参数里的群号。
    assert qingpet_db.update_group_config_field(group, "enabled", True) is True
    pet, resolved_group, rest = resolve()
    assert (pet.name, resolved_group, rest) == ("小白", group, "苹果")
    ok, card = status()
    assert ok and "小白" in card

    # 在这个群被封禁的人，私聊也查不到也用不了这个群的宠物。
    assert qingpet_db.admin_set_ban_atomic("test_user", group, "admin", days=1)
    assert isinstance(resolve(), str)
    assert status()[0] is False
    assert listed() == ["小黑"]

    # 每个群都用不了时，不带群号的查询也不列出宠物。
    assert qingpet_db.update_group_config_field(other, "enabled", False) is True
    assert handle_status("test_user", 0, "", qingpet_db)[0] is False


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
    assert isinstance(db.purchase_trade_listing(sale, "first", group + 1, 0.05), str)
    assert db.get_user("first", group + 1).coins == outsider.coins
    assert not db.get_or_create_inventory("first", group + 1).items
    results = race(
        lambda: db.purchase_trade_listing(sale, "first", group, 0.05),
        lambda: db.purchase_trade_listing(sale, "second", group, 0.05),
    )
    assert sum(isinstance(receipt, dict) for receipt in results) == 1
    for name, receipt in zip(("first", "second"), results, strict=True):
        won = isinstance(receipt, dict)
        if won:
            assert receipt["tax"] == 4
        assert db.get_user(name, group).coins == (10 if won else 100)
        assert db.get_or_create_inventory(name, group).items == ({"apple": 3} if won else {})

    expiring = list_apples()
    now += timedelta(hours=1)
    purchased, cancelled, _ = race(
        lambda: isinstance(db.purchase_trade_listing(expiring, "first", group, 0.05), dict),
        lambda: db.cancel_trade_listing(expiring, "seller", group),
        lambda: db.settle_expired_trade_listings(group),
    )
    assert not purchased and not cancelled
    assert db.settle_expired_trade_listings(group) == 0
    assert db.get_or_create_inventory("seller", group).items == {"apple": 3}
    assert db.get_user("seller", group).coins == 186
    assert db.get_active_listings(group) == []


def test_qingpet_day_boundary_is_shanghai(monkeypatch):
    from plugins.qingpet import utils as pet_time

    for value, expected in [
        (datetime(2030, 1, 1, 15, 59), "2030-01-01"),
        (datetime(2030, 1, 1, 16), "2030-01-02"),
        (datetime(2030, 1, 2), "2030-01-02"),
    ]:
        monkeypatch.setattr(pet_time, "utc_now", lambda value=value: value)
        assert pet_time.business_date() == expected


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
