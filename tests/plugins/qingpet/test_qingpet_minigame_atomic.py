from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from core.sdk.interfaces import PluginPrincipal
from core.sdk.message import PluginRequest
from plugins.qingpet import main as qingpet_main
from plugins.qingpet.services import social_service as social_module
from plugins.qingpet.services.database import Database
from plugins.qingpet.services.database_types import MinigameOutcome
from plugins.qingpet.services.pet_service import PetService
from plugins.qingpet.services.social_service import SocialService
from plugins.qingpet.services.user_service import UserService

GROUP = 98001


def _seed(db: Database, group: int = GROUP, *, energy: int = 100) -> None:
    users = UserService(db)
    users.get_or_create_user("qq:player", group)
    users.get_or_create_user("opponent", group)
    assert PetService(db).adopt_pet("qq:player", group, "原子玩家")[0]
    assert PetService(db).adopt_pet("opponent", group, "原子对手")[0]
    pet        = db.get_pet("qq:player", group)
    pet.energy = energy
    assert db.update_pet(pet)


def _state(db: Database, sql, group: int = GROUP) -> tuple:
    user = db.get_user("qq:player", group)
    pet  = db.get_pet("qq:player", group)
    return (
        (user.coins, user.today_coins_earned),
        (pet.experience, pet.energy),
        sql(db, "SELECT COUNT(*) FROM action_quotas WHERE action LIKE 'minigame:%'")[0][0],
        sql(db, "SELECT COUNT(*) FROM minigame_settlements")[0][0],
    )


def test_two_connections_concurrently_settle_same_reference_once(qingpet_db, qingpet_sql):
    db = qingpet_db
    _seed(db)
    barrier = threading.Barrier(2)
    rolls   = []

    def draw(_pet, _opponent):
        rolls.append(6)
        return MinigameOutcome(requested_coins=20, experience=8, payload={"roll": 6})

    def settle(_attempt):
        barrier.wait(timeout=5)
        return db.settle_minigame_atomic(
            "qq:player",
            GROUP,
            "dice",
            reference_id     = "game:concurrent",
            cooldown_seconds = 120,
            outcome_factory  = draw,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(settle, range(2)))
    assert all(result.success and result.payload == {"roll": 6} for result in results)
    assert rolls == [6]
    assert _state(db, qingpet_sql) == ((120, 20), (8, 100), 1, 1)


def test_failed_game_settlement_restores_assets_and_quota(qingpet_db, qingpet_sql):
    db = qingpet_db
    _seed(db)
    before = _state(db, qingpet_sql)
    qingpet_sql(
        db,
        """CREATE TRIGGER fail_game BEFORE INSERT ON minigame_settlements
                       BEGIN SELECT RAISE(ABORT, 'injected settlement failure'); END""",
    )
    assert not SocialService(db).play_dice("qq:player", GROUP, message_id="retryable")[0]
    assert _state(db, qingpet_sql) == before


@pytest.mark.parametrize(("earned", "actual"), [(500, 0), (497, 3)])
def test_minigame_clips_reward_to_latest_daily_capacity_and_reports_actual(
    qingpet_db, monkeypatch, earned, actual
):
    db = qingpet_db
    _seed(db)
    user                    = db.get_user("qq:player", GROUP)
    user.today_coins_earned = earned
    assert db.update_user(user)
    monkeypatch.setattr(social_module.random, "choice", lambda _choices: "scissors")

    ok, message = SocialService(db).play_rock_paper_scissors(
        "qq:player", GROUP, "石头", message_id=f"cap-{earned}"
    )

    assert ok is True
    assert f"获得{actual}金币" in message
    assert db.get_user("qq:player", GROUP).coins == 100 + actual
    assert db.get_pet("qq:player", GROUP).experience == 5


async def test_main_forwards_message_id_for_idempotent_minigame_replay(
    qingpet_runtime, qingpet_sql, monkeypatch
):
    context, db = qingpet_runtime
    group             = db.group_key("qq", 76543)
    context.principal = PluginPrincipal(
        kind="user", user_id="player", group_id=76543, channel_id="qq"
    )
    _seed(db, group)
    rolls = iter((6, 1, 1, 6))
    monkeypatch.setattr(social_module.random, "randint", lambda _a, _b: next(rolls))
    event = {"user_id": "player", "group_id": 76543, "message_id": 7654321}

    first = await qingpet_main.handle(
        PluginRequest(command="pet", args="游戏 骰子", event=event), context
    )
    second = await qingpet_main.handle(
        PluginRequest(command="pet", args="游戏 骰子", event=event), context
    )

    assert first == second
    assert _state(db, qingpet_sql, group) == ((120, 20), (8, 100), 1, 1)
