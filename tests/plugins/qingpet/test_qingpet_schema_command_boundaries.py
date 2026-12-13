"""数据库版本、命令作用域、事务回滚与调度边界测试。"""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from threading import Barrier
from types import SimpleNamespace

import pytest

from core.sdk.interfaces import PluginCapabilities, PluginPrincipal
from core.sdk.message import PluginRequest
from core.sdk.router import resolve_catalog_invocation
from plugins.qingpet import main as qingpet_main
from plugins.qingpet.commands.advanced_commands import handle_show, handle_treat
from plugins.qingpet.commands.basic_commands import handle_feed
from plugins.qingpet.services import database_community
from plugins.qingpet.services.database import Database
from plugins.qingpet.services.item_service import buy_item
from plugins.qingpet.services.pet_service import PetService
from plugins.qingpet.services.social_service import SocialService
from plugins.qingpet.services.user_service import UserService
from plugins.qingpet.utils.constants import PetStage, PetStatus
from tests.helpers.assertions import text_segments_text


def test_existing_database_requires_the_current_address_format(tmp_path):
    path = tmp_path / "qingpet.db"
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA user_version=7")
    with pytest.raises(ValueError, match="离线迁移"):
        Database(str(path))
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (7,)


async def test_database_failure_stops_the_command(qingpet_runtime):
    """读用户失败时命令直接中止，不按“没有宠物”之类的正常结果回复。"""

    context, database = qingpet_runtime
    context.principal = PluginPrincipal(kind="user", user_id=10013, group_id=70099)
    connection = database._get_connection()
    connection.execute("ALTER TABLE users RENAME TO users_lost")
    connection.commit()
    event = {"user_id": 10013, "group_id": 70099, "message_type": "group"}
    with pytest.raises(sqlite3.OperationalError):
        await qingpet_main.handle(PluginRequest(command="pet", args="状态", event=event), context)


@pytest.mark.parametrize("args", ["购买 apple 1", "送礼 @10015 apple", "互访 @10015"])
@pytest.mark.parametrize("days", [None, 3])
async def test_banned_user_cannot_move_assets(qingpet_runtime, args, days):
    """同一条命令只有未封禁时改动发起人的金币、背包或次数。"""

    context, database = qingpet_runtime
    group = database.group_key("qq", 70100)
    for user_id in ("qq:10014", "qq:10015"):
        UserService(database).get_or_create_user(user_id, group)
        PetService(database).adopt_pet(user_id, group, "宠物")
    assert buy_item(database, "qq:10014", group, "apple", 2)[0]
    if days:
        assert database.admin_set_ban_atomic("qq:10014", group, "qq:1", days=days)

    def assets():
        user = database.get_user("qq:10014", group)
        return (
            user.coins,
            user.friendship_points,
            database.get_or_create_inventory("qq:10014", group).items,
        )

    before            = assets()
    context.principal = PluginPrincipal(
        kind="user", user_id=10014, group_id=70100, person_id="qq:10014"
    )
    event = {"user_id": 10014, "group_id": 70100, "message_type": "group"}
    await qingpet_main.handle(PluginRequest(command="pet", args=args, event=event), context)
    assert (assets() == before) is bool(days)


@pytest.mark.parametrize(
    ("role", "is_bot_admin"), [("owner", False), ("admin", False), ("member", True)]
)
async def test_admin_command_uses_core_principal_for_current_group(
    role, is_bot_admin, qingpet_runtime
):
    context, _database = qingpet_runtime
    context.principal = PluginPrincipal(
        kind="user", user_id=123456789, group_id=10001, is_bot_admin=is_bot_admin, group_role=role
    )
    context.capabilities = PluginCapabilities(is_bot_admin=is_bot_admin)
    args                       = "管理 开启"
    context.command_invocation = resolve_catalog_invocation(context.get_command_catalog()[0], args)
    event                      = {"user_id": 123456789, "group_id": 10001, "message_type": "group"}
    reply                      = await qingpet_main.handle(
        PluginRequest(command="qingpet", args=args, event=event), context
    )
    assert "已在群 qq:10001 中启用" in text_segments_text(reply)


async def test_private_backpack_uses_real_group_scope_and_private_rate_bucket(qingpet_runtime):
    context, qingpet_db = qingpet_runtime
    user_service = UserService(qingpet_db)
    pet_service  = PetService(qingpet_db)

    context.principal = PluginPrincipal(
        kind="user", user_id="private_owner", is_private=True, channel_id="qq"
    )
    user_service.get_or_create_user("qq:private_owner", 81001)
    pet_service.adopt_pet("qq:private_owner", 81001, "私聊宠")
    assert buy_item(qingpet_db, "qq:private_owner", 81001, "apple", 2)[0]

    event = {
        "user_id"     : "private_owner",
        "message_type": "private",
        "message"     : [{"type": "text", "data": {"text": "/宠物 背包"}}],
    }

    msg = text_segments_text(
        await qingpet_main.handle(PluginRequest(command="pet", args="背包", event=event), context)
    )
    conn             = qingpet_db._get_connection()
    group_zero_count = conn.execute(
        "SELECT COUNT(*) AS cnt FROM command_timestamps WHERE group_id = 0"
    ).fetchone()["cnt"]
    real_group_count = conn.execute(
        "SELECT COUNT(*) AS cnt FROM command_timestamps WHERE user_id = ? AND group_id = ?",
        ("qq:private_owner", 81001),
    ).fetchone()["cnt"]
    negative_bucket_count = conn.execute(
        "SELECT COUNT(*) AS cnt FROM command_timestamps WHERE user_id = ? AND group_id < 0",
        ("qq:private_owner",),
    ).fetchone()["cnt"]

    assert "苹果" in msg
    assert group_zero_count == 0
    assert real_group_count == 1
    assert negative_bucket_count == 0


def test_private_feed_requires_group_when_user_has_multiple_pets(qingpet_db):
    pet_service  = PetService(qingpet_db)
    user_service = UserService(qingpet_db)

    user_service.get_or_create_user("u_multi", qingpet_db.group_key("qq", 40001))
    user_service.get_or_create_user("u_multi", qingpet_db.group_key("qq", 40002))
    pet_service.adopt_pet("u_multi", qingpet_db.group_key("qq", 40001), "甲")
    pet_service.adopt_pet("u_multi", qingpet_db.group_key("qq", 40002), "乙")

    ok, msg = handle_feed("u_multi", 0, "", qingpet_db, spam_decay_factor=1.0)

    assert ok is False
    assert "请先指定群号" in msg
    assert "40001" in msg
    assert "40002" in msg


def test_private_feed_with_group_uses_target_group_pet(qingpet_db):
    pet_service  = PetService(qingpet_db)
    user_service = UserService(qingpet_db)

    user_service.get_or_create_user("u_multi2", qingpet_db.group_key("qq", 50001))
    user_service.get_or_create_user("u_multi2", qingpet_db.group_key("qq", 50002))
    pet_service.adopt_pet("u_multi2", qingpet_db.group_key("qq", 50001), "阿白")
    pet_service.adopt_pet("u_multi2", qingpet_db.group_key("qq", 50002), "阿黑")

    ok, msg = handle_feed("u_multi2", 0, "50002 apple", qingpet_db, spam_decay_factor=1.0)

    assert ok is True
    assert "阿黑" in msg


@pytest.mark.parametrize(
    ("command", "trailing_text", "pet_name", "expected"),
    [
        pytest.param("查看", "", "球球", "球球", id="view"),
        pytest.param("互访", "", "被访宠", "访问了被访宠", id="visit"),
        pytest.param(
            "留言", " 你好呀", "留言宠", "已给留言宠留言", id="message-with-trailing-text"
        ),
    ],
)
async def test_qingpet_handle_uses_event_at_as_target_when_args_omit_it(
    command, trailing_text, pet_name, expected, qingpet_runtime
):
    context, qingpet_db = qingpet_runtime
    pet_service  = PetService(qingpet_db)
    user_service = UserService(qingpet_db)

    user_service.get_or_create_user("qq:10012", qingpet_db.group_key("qq", 60003))
    user_service.get_or_create_user("qq:10011", qingpet_db.group_key("qq", 60003))
    pet_service.adopt_pet("qq:10011", qingpet_db.group_key("qq", 60003), pet_name)

    segments = [
        {"type": "text", "data": {"text": f"/pet {command} "}},
        {"type": "mention", "data": {"user_id": "10011"}},
    ]
    if trailing_text:
        segments.append({"type": "text", "data": {"text": trailing_text}})
    context.principal = PluginPrincipal(kind="user", user_id=10012, group_id=60003, channel_id="qq")
    event = {"user_id": 10012, "group_id": 60003, "message": segments}

    msg = text_segments_text(
        await qingpet_main.handle(PluginRequest(command="pet", args=command, event=event), context)
    )

    assert expected in msg


def test_feed_updates_daily_task_before_task_panel_initialized(qingpet_db):
    user_service = UserService(qingpet_db)
    pet_service  = PetService(qingpet_db)

    user = user_service.get_or_create_user("task_feed_user", 70011)
    pet_service.adopt_pet("task_feed_user", 70011, "任务果")
    pet = qingpet_db.get_pet("task_feed_user", 70011)
    assert pet is not None

    ok, _ = pet_service.feed_pet(pet, user, "apple")
    tasks = qingpet_db.get_or_create_daily_tasks("task_feed_user", 70011)

    assert ok is True
    feed_task = next(t for t in tasks if t["task_type"] == "feed")
    assert feed_task["current_value"] == 1


def test_minigame_respects_configured_cooldown(qingpet_db):
    user_service   = UserService(qingpet_db)
    pet_service    = PetService(qingpet_db)
    social_service = SocialService(qingpet_db)

    user_service.get_or_create_user("dice_user", 70014)
    pet_service.adopt_pet("dice_user", 70014, "骰骰")

    ok1, _ = social_service.play_dice("dice_user", 70014)
    ok2, msg2 = social_service.play_dice("dice_user", 70014)

    assert ok1 is True
    assert ok2 is False
    assert "冷却" in msg2


def test_pet_show_deadline_is_shown_in_shanghai_time(qingpet_db):
    show_id = qingpet_db.create_pet_show(70016, "春季展示会", 24)
    with qingpet_db._get_connection() as conn:
        conn.execute("UPDATE pet_shows SET end_time='2099-12-15T18:00:30.5' WHERE id=?", (show_id,))
    _ok, text = handle_show("viewer", 70016, "", qingpet_db)
    assert "2099-12-16 02:00" in text


def test_pet_show_settlement_grants_temporary_champion_title(qingpet_db):
    user_service   = UserService(qingpet_db)
    pet_service    = PetService(qingpet_db)
    social_service = SocialService(qingpet_db)

    user_service.get_or_create_user("show_winner", 70015)
    user_service.get_or_create_user("show_other", 70015)
    user_service.get_or_create_user("voter-1", 70015)
    user_service.get_or_create_user("voter-2", 70015)
    user_service.get_or_create_user("voter-3", 70015)
    pet_service.adopt_pet("show_winner", 70015, "冠军宠")
    pet_service.adopt_pet("show_other", 70015, "陪跑宠")
    show_id = qingpet_db.create_pet_show(70015, "春季展示会", 24)
    assert show_id is not None
    assert qingpet_db.vote_pet_show_atomic(show_id, "voter-1", "show_winner", 5) is True
    assert qingpet_db.vote_pet_show_atomic(show_id, "voter-2", "show_winner", 5) is True
    assert qingpet_db.vote_pet_show_atomic(show_id, "voter-3", "show_other", 5) is True

    # 两个管理请求各自使用线程的 SQLite 连接，只有一次结算能获得发奖结果。
    ready = Barrier(2)

    def settle():
        ready.wait(timeout=5)
        return social_service.settle_pet_show(70015)

    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = [pool.submit(settle) for _ in range(2)]
        results = [job.result(timeout=10) for job in pending]
    assert sum("冠军宠" in result for result in results) == 1
    winner = qingpet_db.get_user("show_winner", 70015)
    assert winner.today_coins_earned == 200 and winner.titles.count("展示会冠军") == 1


def test_treatment_commits_quota_item_and_pet_state_together(qingpet_db):
    user_service = UserService(qingpet_db)
    pet_service  = PetService(qingpet_db)
    user         = user_service.get_or_create_user("atomic-treatment", 70022)
    pet_service.adopt_pet(user.user_id, user.group_id, "药药")
    pet = qingpet_db.get_pet(user.user_id, user.group_id)
    assert pet is not None
    pet.stage  = PetStage.YOUNG
    pet.status = PetStatus.SICK
    pet.health = 10
    assert qingpet_db.update_pet(pet)
    assert qingpet_db.purchase_item_atomic(user.user_id, user.group_id, "rare_medicine", 1, 0)[0]

    ok, _message = handle_treat(user.user_id, user.group_id, "稀有药品", qingpet_db)
    persisted_pet       = qingpet_db.get_pet(user.user_id, user.group_id)
    persisted_inventory = qingpet_db.get_or_create_inventory(user.user_id, user.group_id)
    quota_used          = (
        qingpet_db._get_connection()
        .execute(
            "SELECT COUNT(*) FROM action_quotas WHERE user_id = ? AND action = 'treat'",
            (user.user_id,),
        )
        .fetchone()[0]
    )

    assert ok is True
    assert persisted_pet is not None
    assert persisted_pet.health == 60
    assert persisted_pet.status == PetStatus.NORMAL
    assert persisted_inventory.items == {}
    assert quota_used == 1


def test_failed_treatment_rolls_back_quota_item_and_pet(qingpet_db):
    user_service = UserService(qingpet_db)
    pet_service  = PetService(qingpet_db)
    user         = user_service.get_or_create_user("failed-treatment", 70023)
    pet_service.adopt_pet(user.user_id, user.group_id, "安安")
    pet = qingpet_db.get_pet(user.user_id, user.group_id)
    assert pet is not None
    pet.stage  = PetStage.YOUNG
    pet.status = PetStatus.SICK
    pet.health = 10
    assert qingpet_db.update_pet(pet)
    assert qingpet_db.purchase_item_atomic(user.user_id, user.group_id, "rare_medicine", 1, 0)[0]
    before = (pet.health, pet.clean, pet.status, pet.version)

    connection = qingpet_db._get_connection()
    connection.execute(
        "CREATE TRIGGER reject_inventory BEFORE UPDATE ON inventories BEGIN SELECT RAISE(ABORT,'injected inventories write failure'); END"
    )
    connection.commit()
    ok, _message = handle_treat(user.user_id, user.group_id, "稀有药品", qingpet_db)
    persisted_pet       = qingpet_db.get_pet(user.user_id, user.group_id)
    persisted_inventory = qingpet_db.get_or_create_inventory(user.user_id, user.group_id)
    quota_used          = (
        qingpet_db._get_connection()
        .execute(
            "SELECT COUNT(*) FROM action_quotas WHERE user_id = ? AND action = 'treat'",
            (user.user_id,),
        )
        .fetchone()[0]
    )

    assert ok is False
    assert (pet.health, pet.clean, pet.status, pet.version) == before
    assert persisted_pet is not None
    assert (persisted_pet.health, persisted_pet.clean, persisted_pet.status) == before[:3]
    assert persisted_inventory.items == {"rare_medicine": 1}
    assert quota_used == 0


async def test_private_task_claim_takes_the_group_after_the_subcommand(
    monkeypatch, qingpet_runtime
):
    """私聊的群号写在“领取”之后，Core 才解析到会写入的 task claim；其他写法都停在只读的节点上。"""

    context, qingpet_db = qingpet_runtime
    user_id  = "qq:10026"
    group_id = qingpet_db.group_key("qq", 70026)
    PetService(qingpet_db).adopt_pet(user_id, group_id, "任务宝")
    PetService(qingpet_db).adopt_pet(user_id, qingpet_db.group_key("qq", 70030), "另一只")
    tasks = qingpet_db.get_or_create_daily_tasks(user_id, group_id)
    conn  = qingpet_db._get_connection()
    conn.execute(
        "UPDATE tasks SET current_value = target_value WHERE user_id = ? AND group_id = ?",
        (user_id, group_id),
    )
    conn.commit()
    coins_before = qingpet_db.get_user(user_id, group_id).coins
    root         = context.get_command_catalog()[0]
    context.principal = PluginPrincipal(kind="user", user_id="10026", is_private=True)
    event = {"user_id": "10026", "message_type": "private"}
    now   = [1_800_000_000.0]
    monkeypatch.setattr(database_community, "time", SimpleNamespace(time=lambda: now[0]))

    async def send(args: str) -> str:
        now[0] += 11  # 每条命令隔开一个群级限流窗口
        return text_segments_text(
            await qingpet_main.handle(PluginRequest(command="pet", args=args, event=event), context)
        )

    def claimed() -> int:
        return conn.execute(
            "SELECT COUNT(*) FROM tasks WHERE user_id = ? AND group_id = ? AND claimed = 1",
            (user_id, group_id),
        ).fetchone()[0]

    # 旧写法（群号在“领取”前面）和引号、-- 包着的“领取”：Core 停在只读节点上，什么都不领。
    old_form = "任务 70026 领取"
    assert resolve_catalog_invocation(root, old_form).node.effect == "read"
    assert "用法" in await send(old_form)
    for args in ('任务 "领取" 70026', "任务 -- 领取 70026", '"任务" 领取 70026'):
        assert resolve_catalog_invocation(root, args).node.effect == "read", args
        assert "成功领取" not in await send(args), args
    assert claimed() == 0
    assert qingpet_db.get_user(user_id, group_id).coins == coins_before

    claim = resolve_catalog_invocation(root, "任务 领取 70026").node
    assert (claim.code, claim.effect) == ("qingpet.qingpet.task.claim", "write")
    assert "成功领取" in await send("任务 领取 70026")
    assert claimed() == len(tasks) == 4
    assert qingpet_db.get_user(user_id, group_id).coins > coins_before


def test_expired_activity_is_hidden(qingpet_db):
    activity_id = qingpet_db.create_activity(70029, "feed", "限时活动", 10, 20)
    assert activity_id is not None
    qingpet_db._get_connection().execute(
        "UPDATE activities SET end_time = ? WHERE id = ?",
        (datetime(2000, 1, 1).isoformat(), activity_id),
    )
    qingpet_db._get_connection().commit()
    activities = qingpet_db.get_active_activities(70029)

    assert activities == []
