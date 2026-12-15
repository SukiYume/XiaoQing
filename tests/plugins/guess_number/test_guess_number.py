"""guess_number 插件的命令、状态不变量和会话所有权测试。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from core.runtime.context import PluginContext
from core.sdk.message import PluginRequest
from core.sdk.session import Session, SessionManager
from plugins.guess_number import main as guess_number
from tests.helpers.plugin_manager_test_support import shipped_commands
from tests.helpers.settings_snapshot import plugin_test_context

CATALOG = tuple(spec.catalog for spec in shipped_commands("guess_number", guess_number.handle))


def _game_data(
    *,
    target: int               = 50,
    minimum: int              = 1,
    maximum: int              = 100,
    attempts: int             = 0,
    history: list[int] | None = None,
    difficulty: str           = "normal",
    max_attempts: int         = 7,
) -> dict[str, Any]:
    return {
        "target"      : target,
        "min"         : minimum,
        "max"         : maximum,
        "attempts"    : attempts,
        "max_attempts": max_attempts,
        "history"     : list(history or []),
        "difficulty"  : difficulty,
    }


def _text(response: guess_number.Segments) -> str:
    assert len(response) == 1
    return str(response[0]["data"]["text"])


def _real_context(tmp_path: Path, manager: SessionManager) -> PluginContext:
    return plugin_test_context(
        tmp_path,
        guess_number.PLUGIN_NAME,
        session_manager     = manager,
        get_command_catalog = lambda: CATALOG,
        current_user_id     = 123,
        current_group_id    = 456,
        request_id          = "guess-number-integration",
    )


@pytest.fixture
def context(tmp_path: Path) -> PluginContext:
    """用户 123 在群 456 里的插件上下文，会话由真实的会话管理器保存。"""

    return _real_context(tmp_path, SessionManager())


async def _open_game(context: PluginContext, data: dict[str, Any]) -> Session:
    """不经过命令，直接给这个用户开一局本插件的游戏。"""

    return await context.session_manager.create(123, 456, guess_number.PLUGIN_NAME, data)


async def _game(context: PluginContext) -> Session | None:
    return await context.session_manager.peek(123, 456)


async def _send(context: PluginContext, text: str) -> guess_number.Segments:
    """把一条消息交给进行中的游戏：和 Core 一样在单会话事务里调用会话入口。"""

    async def handle(session: Session) -> guess_number.Segments:
        return await guess_number.handle_session(
            PluginRequest(text=text, active_session=session), context
        )

    result = await context.session_manager.update(123, 456, handle)
    assert result is not None
    return result


async def test_help_and_invalid_command_do_not_create_session(context):
    assert "猜数字游戏" in _text(
        await guess_number.handle(PluginRequest(command="猜数字", args="help"), context)
    )
    assert "未知难度" in _text(
        await guess_number.handle(PluginRequest(command="猜数字", args="impossible"), context)
    )
    assert await _game(context) is None


@pytest.mark.parametrize("args", ["", "restart", "status"])
async def test_foreign_session_is_never_deleted_or_replaced(context, args):
    other = await context.session_manager.create(123, 456, "other_plugin", {"keep": True})

    response = await guess_number.handle(PluginRequest(command="猜数字", args=args), context)

    assert "其他插件会话" in _text(response)
    current = await _game(context)
    assert current is not None
    assert current.plugin_name == "other_plugin"
    assert current.session_id == other.session_id
    assert current.get("keep") is True


async def test_restart_replaces_only_own_game(context, monkeypatch):
    old = await _open_game(context, _game_data(target=42))
    monkeypatch.setattr(guess_number.secrets, "randbelow", lambda _size: 10)

    response = await guess_number.handle(PluginRequest(command="猜数字", args="restart"), context)

    assert "游戏开始" in _text(response)
    game = await _game(context)
    assert game is not None and game.session_id != old.session_id
    assert game.get("target") == 11


async def test_status_shows_the_running_game(context):
    assert "当前没有" in _text(
        await guess_number.handle(PluginRequest(command="猜数字", args="status"), context)
    )

    await _open_game(
        context, _game_data(target=50, minimum=26, maximum=74, attempts=2, history=[25, 75])
    )
    rendered = _text(
        await guess_number.handle(PluginRequest(command="猜数字", args="status"), context)
    )
    assert "26-74" in rendered
    assert "5/7" in rendered
    assert "25 → 75" in rendered


@pytest.mark.parametrize("text", ["abc", "+42", "٤٢", "42\n", "9" * 65])
async def test_invalid_guess_does_not_consume_attempt(context, text: str):
    await _open_game(context, _game_data())

    response = await _send(context, text)

    assert "ASCII 数字" in _text(response)
    game = await _game(context)
    assert game is not None
    assert game.get("attempts") == 0
    assert game.get("history") == []


async def test_low_and_high_guesses_update_only_canonical_state(context):
    await _open_game(context, _game_data())

    low = _text(await _send(context, "25"))
    assert "太小" in low and "26-100" in low
    game = await _game(context)
    assert game is not None
    assert game.data == _game_data(target=50, minimum=26, maximum=100, attempts=1, history=[25])

    high = _text(await _send(context, "75"))
    assert "太大" in high and "26-74" in high
    game = await _game(context)
    assert game is not None
    assert game.data == _game_data(target=50, minimum=26, maximum=74, attempts=2, history=[25, 75])


async def test_prefixed_session_controls_are_not_swallowed(context, monkeypatch):
    before = _game_data(target=50, minimum=26, maximum=74, attempts=2, history=[25, 75])
    old = await _open_game(context, before)

    assert "26-74" in _text(await _send(context, "/猜数字 status"))
    assert "猜数字游戏" in _text(await _send(context, "/猜数字 help"))
    game = await _game(context)
    assert game is not None and game.data == before

    monkeypatch.setattr(guess_number.secrets, "randbelow", lambda _size: 10)
    assert "游戏开始" in _text(await _send(context, "/猜数字 restart"))
    game = await _game(context)
    assert game is not None and game.session_id != old.session_id
    assert game.get("target") == 11


async def test_last_wrong_guess_ends_game_without_persisting_dead_state(context):
    await _open_game(
        context,
        _game_data(target=50, minimum=7, maximum=100, attempts=6, history=[1, 2, 3, 4, 5, 6]),
    )

    response = await _send(context, "7")

    assert "次数用尽" in _text(response)
    assert "正确答案是: 50" in _text(response)
    assert await _game(context) is None


async def test_real_session_transaction_persists_range_and_reentrant_win(tmp_path, monkeypatch):
    manager = SessionManager()
    context = _real_context(tmp_path, manager)
    monkeypatch.setattr(guess_number.secrets, "randbelow", lambda _size: 49)
    await guess_number.handle(PluginRequest(command="猜数字"), context)

    async def guess_low(session: Session) -> guess_number.Segments:
        return await guess_number.handle_session(
            PluginRequest(text="25", active_session=session), context
        )

    await manager.update(123, 456, guess_low)
    persisted = await manager.peek(123, 456)
    assert persisted is not None
    assert persisted.get("attempts") == 1
    assert persisted.get("min") == 26
    assert "remaining" not in persisted.data and "hint" not in persisted.data

    async def guess_correct(session: Session) -> guess_number.Segments:
        return await guess_number.handle_session(
            PluginRequest(text="50", active_session=session), context
        )

    result = await manager.update(123, 456, guess_correct)
    assert result is not None and "猜对" in _text(result)
    assert await manager.peek(123, 456) is None
