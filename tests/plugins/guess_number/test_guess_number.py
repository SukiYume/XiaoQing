"""guess_number 插件的命令、状态不变量和会话所有权测试。"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from core.context import PluginContext
from core.message import PluginRequest
from core.session import Session, SessionManager
from plugins.guess_number import main as guess_number


def _session(data: dict[str, Any], *, plugin_name: str = guess_number.PLUGIN_NAME) -> Session:
    return Session(user_id=12345, group_id=None, plugin_name=plugin_name, data=data)


class MockContext:
    def __init__(self, session: Session | None = None) -> None:
        self._session                                           = session
        self.created: list[tuple[dict[str, Any], float | None]] = []
        self.end_calls                                          = 0
        self.request_id                                         = "guess-number-test"
        self.secrets: dict[str, Any]                            = {"plugins": {"guess_number": {}}}

    async def create_session(
        self,
        initial_data: dict[str, Any] | None = None,
        timeout: float | None               = None,
    ) -> Session:
        data = dict(initial_data or {})
        self.created.append((data, timeout))
        self._session = _session(data)
        return self._session

    async def get_session(self) -> Session | None:
        return self._session

    async def end_session(self) -> bool:
        self.end_calls += 1
        existed       = self._session is not None
        self._session = None
        return existed


@pytest.fixture
def context() -> MockContext:
    return MockContext()


@pytest.fixture
def event() -> dict[str, Any]:
    return {"user_id": 12345, "message_type": "private"}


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
    return PluginContext(
        config              = {},
        secrets             = {},
        plugin_name         = guess_number.PLUGIN_NAME,
        plugin_dir          = tmp_path,
        data_dir            = tmp_path / "data",
        runtime_root        = tmp_path,
        http_session        = None,
        send_action         = AsyncMock(),
        get_command_catalog = tuple,
        list_plugins        = list,
        session_manager     = manager,
        current_user_id     = 123,
        current_group_id    = 456,
        request_id          = "guess-number-integration",
    )


@pytest.mark.asyncio
async def test_help_and_invalid_command_do_not_create_session(
    context: MockContext,
    event: dict[str, Any],
) -> None:
    assert "猜数字游戏" in _text(
        await guess_number.handle(
            PluginRequest(command="猜数字", args="help", event=event), context
        )
    )
    assert "未知难度" in _text(
        await guess_number.handle(
            PluginRequest(command="猜数字", args="impossible", event=event), context
        )
    )
    assert context.created == []


@pytest.mark.asyncio
@pytest.mark.parametrize("args", ["", "restart", "status"])
async def test_foreign_session_is_never_deleted_or_replaced(
    event: dict[str, Any],
    args: str,
) -> None:
    session = _session({"token": "keep"}, plugin_name="other_plugin")
    context = MockContext(session)

    response = await guess_number.handle(
        PluginRequest(command="猜数字", args=args, event=event), context
    )

    assert "其他插件会话" in _text(response)
    assert context._session is session
    assert context.created == []
    assert context.end_calls == 0


@pytest.mark.asyncio
async def test_restart_replaces_only_own_game(
    event: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = MockContext(_session(_game_data(target=42)))
    monkeypatch.setattr(guess_number.secrets, "randbelow", lambda _size: 10)

    response = await guess_number.handle(
        PluginRequest(command="猜数字", args="restart", event=event), context
    )

    assert "游戏开始" in _text(response)
    assert context.end_calls == 1
    assert context.created[0][0]["target"] == 11


@pytest.mark.asyncio
async def test_status_handles_none_valid_and_invalid_sessions(
    event: dict[str, Any],
) -> None:
    context = MockContext()
    assert "当前没有" in _text(
        await guess_number.handle(
            PluginRequest(command="猜数字", args="status", event=event), context
        )
    )

    context._session = _session(
        _game_data(
            target   = 50,
            minimum  = 26,
            maximum  = 74,
            attempts = 2,
            history  = [25, 75],
        )
    )
    rendered = _text(
        await guess_number.handle(
            PluginRequest(command="猜数字", args="status", event=event), context
        )
    )
    assert "26-74" in rendered
    assert "5/7" in rendered
    assert "25 → 75" in rendered

    context._session = _session(_game_data(max_attempts=8))
    assert "状态无效" in _text(
        await guess_number.handle(
            PluginRequest(command="猜数字", args="status", event=event), context
        )
    )
    assert context._session is None


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["abc", "+42", "٤٢", "42\n", "9" * 65])
async def test_invalid_guess_does_not_consume_attempt(
    event: dict[str, Any],
    text: str,
) -> None:
    session = _session(_game_data())
    context = MockContext(session)

    response = await guess_number.handle_session(
        PluginRequest(text=text, event=event, active_session=session), context
    )

    assert "ASCII 数字" in _text(response)
    assert session.get("attempts") == 0
    assert session.get("history") == []


@pytest.mark.asyncio
async def test_low_and_high_guesses_update_only_canonical_state(
    event: dict[str, Any],
) -> None:
    session = _session(_game_data())
    context = MockContext(session)

    low = _text(
        await guess_number.handle_session(
            PluginRequest(text="25", event=event, active_session=session), context
        )
    )
    assert "太小" in low and "26-100" in low
    assert session.data == _game_data(
        target   = 50,
        minimum  = 26,
        maximum  = 100,
        attempts = 1,
        history  = [25],
    )

    high = _text(
        await guess_number.handle_session(
            PluginRequest(text="75", event=event, active_session=session), context
        )
    )
    assert "太大" in high and "26-74" in high
    assert session.data == _game_data(
        target   = 50,
        minimum  = 26,
        maximum  = 74,
        attempts = 2,
        history  = [25, 75],
    )


@pytest.mark.asyncio
async def test_prefixed_session_controls_are_not_swallowed(
    event: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    session = _session(_game_data(target=50, minimum=26, maximum=74, attempts=2, history=[25, 75]))
    context = MockContext(session)
    before  = dict(session.data)

    status = await guess_number.handle_session(
        PluginRequest(text="/猜数字 status", event=event, active_session=session), context
    )
    assert "26-74" in _text(status)
    assert session.data == before

    help_response = await guess_number.handle_session(
        PluginRequest(text="/猜数字 help", event=event, active_session=session), context
    )
    assert "猜数字游戏" in _text(help_response)
    assert session.data == before

    monkeypatch.setattr(guess_number.secrets, "randbelow", lambda _size: 10)
    restarted = await guess_number.handle_session(
        PluginRequest(text="/猜数字 restart", event=event, active_session=session), context
    )
    assert "游戏开始" in _text(restarted)
    assert context.end_calls == 1
    assert context.created[-1][0]["target"] == 11


@pytest.mark.asyncio
async def test_last_wrong_guess_ends_game_without_persisting_dead_state(
    event: dict[str, Any],
) -> None:
    session = _session(
        _game_data(
            target   = 50,
            minimum  = 7,
            maximum  = 100,
            attempts = 6,
            history  = [1, 2, 3, 4, 5, 6],
        )
    )
    context = MockContext(session)

    response = await guess_number.handle_session(
        PluginRequest(text="7", event=event, active_session=session), context
    )

    assert "次数用尽" in _text(response)
    assert "正确答案是: 50" in _text(response)
    assert context._session is None
    assert session.get("attempts") == 6


@pytest.mark.asyncio
async def test_invalid_active_state_is_ended_safely(event: dict[str, Any]) -> None:
    session = _session(_game_data(target=50, attempts=1, history=[50]))
    context = MockContext(session)

    response = await guess_number.handle_session(
        PluginRequest(text="40", event=event, active_session=session), context
    )

    assert "状态无效" in _text(response)
    assert context._session is None
    assert context.end_calls == 1


@pytest.mark.asyncio
async def test_real_session_transaction_persists_range_and_reentrant_win(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = SessionManager()
    context = _real_context(tmp_path, manager)
    monkeypatch.setattr(guess_number.secrets, "randbelow", lambda _size: 49)
    await guess_number.handle(PluginRequest(command="猜数字", args="", event={}), context)

    async def guess_low(session: Session) -> guess_number.Segments:
        return await guess_number.handle_session(
            PluginRequest(text="25", event={}, active_session=session), context
        )

    await manager.update(123, 456, guess_low)
    persisted = await manager.peek(123, 456)
    assert persisted is not None
    assert persisted.get("attempts") == 1
    assert persisted.get("min") == 26
    assert "remaining" not in persisted.data and "hint" not in persisted.data

    async def guess_correct(session: Session) -> guess_number.Segments:
        return await guess_number.handle_session(
            PluginRequest(text="50", event={}, active_session=session), context
        )

    result = await manager.update(123, 456, guess_correct)
    assert result is not None and "猜对" in _text(result)
    assert await manager.peek(123, 456) is None


@pytest.mark.asyncio
async def test_real_foreign_session_survives_restart_command(tmp_path: Path) -> None:
    manager = SessionManager()
    context = _real_context(tmp_path, manager)
    other   = await manager.create(123, 456, "other_plugin", {"keep": True})

    response = await guess_number.handle(
        PluginRequest(command="猜数字", args="restart", event={}), context
    )

    assert "其他插件会话" in _text(response)
    current = await manager.peek(123, 456)
    assert current is not None
    assert current.plugin_name == "other_plugin"
    assert current.session_id == other.session_id
    assert current.get("keep") is True
