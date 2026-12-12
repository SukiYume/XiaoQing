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
    conn = db._get_connection()
    conn.execute(
        "UPDATE pets SET energy = ? WHERE user_id = 'qq:player' AND group_id = ?", (energy, group)
    )
    conn.commit()


def _state(db: Database, group: int = GROUP) -> tuple:
    conn = db._get_connection()
    user = conn.execute(
        "SELECT coins, today_coins_earned FROM users WHERE user_id = 'qq:player' AND group_id = ?",
        (group,),
    ).fetchone()
    pet = conn.execute(
        "SELECT experience, energy FROM pets WHERE user_id = 'qq:player' AND group_id = ?", (group,)
    ).fetchone()
    return (
        tuple(user),
        tuple(pet),
        conn.execute(
            "SELECT COUNT(*) FROM action_quotas WHERE action LIKE 'minigame:%'"
        ).fetchone()[0],
        conn.execute(
            "SELECT COUNT(*) FROM asset_ledger WHERE reason != 'account_opening'"
        ).fetchone()[0],
        conn.execute("SELECT COUNT(*) FROM minigame_settlements").fetchone()[0],
    )


def test_two_connections_concurrently_settle_same_reference_once(qingpet_db):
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
    assert sum(result.duplicate for result in results) == 1 and rolls == [6]
    assert _state(db) == ((120, 20), (8, 100), 1, 1, 1)


def test_failed_game_settlement_restores_assets_and_quota(qingpet_db):
    db = qingpet_db
    _seed(db)
    before = _state(db)
    db._get_connection().execute("""CREATE TRIGGER fail_game BEFORE INSERT ON minigame_settlements
                                    BEGIN SELECT RAISE(ABORT, 'injected settlement failure'); END""")
    assert not SocialService(db).play_dice("qq:player", GROUP, message_id="retryable")[0]
    assert _state(db) == before


@pytest.mark.parametrize(("earned", "actual"), [(500, 0), (497, 3)])
def test_minigame_clips_reward_to_latest_daily_capacity_and_reports_actual(
    tmp_path, monkeypatch, earned, actual
):
    db = Database(str(tmp_path / f"cap-{earned}.db"))
    _seed(db)
    conn = db._get_connection()
    conn.execute(
        "UPDATE users SET today_coins_earned = ? WHERE user_id = 'qq:player' AND group_id = ?",
        (earned, GROUP),
    )
    conn.commit()
    monkeypatch.setattr(social_module.random, "choice", lambda _choices: "scissors")

    ok, message = SocialService(db).play_rock_paper_scissors(
        "qq:player", GROUP, "石头", message_id=f"cap-{earned}"
    )

    assert ok is True
    assert f"获得{actual}金币" in message
    assert db.get_user("qq:player", GROUP).coins == 100 + actual
    ledger = conn.execute(
        "SELECT delta FROM asset_ledger WHERE reason = 'minigame_rock_paper_scissors'"
    ).fetchone()
    assert ledger["delta"] == actual
    assert db.get_pet("qq:player", GROUP).experience == 5
    db.cleanup()


async def test_main_forwards_message_id_for_idempotent_minigame_replay(
    qingpet_runtime, monkeypatch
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
    assert _state(db, group) == ((120, 20), (8, 100), 1, 1, 1)
