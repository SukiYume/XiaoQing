"""测试chat插件 - AI对话助手"""

import asyncio
import gzip
import json
import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

from core.interfaces import PluginPrincipal
from core.message import PluginRequest
from plugins.chat import main as chat
from plugins.chat import main as chat_main
from tests.helpers.assertions import logged_events, text_segments_text
from tests.helpers.http import AiohttpResponse, QueuedAiohttpSession
from tests.helpers.paths import REPOSITORY_ROOT
from tests.helpers.settings_snapshot import with_settings_reader


class _ChunkedContent:
    def __init__(self, body: bytes):
        self.body = body

    async def iter_chunked(self, _size: int):
        yield self.body


class _BoundedJsonResponse:
    status = 200

    def __init__(self, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.headers        = {"Content-Type": "application/json"}
        self.content        = _ChunkedContent(body)
        self.content_length = len(body)
        self.url            = chat.COZE_API_URL


class _BoundedJsonContextManager:
    def __init__(self, payload):
        self.response = _BoundedJsonResponse(payload)

    async def __aenter__(self):
        return self.response

    async def __aexit__(self, *_args):
        return None


class _Delayed:
    """响应在给定秒数之后才返回。"""

    def __init__(self, payload, seconds: float):
        self.payload = payload
        self.seconds = seconds


class _Hang:
    """响应一直不返回；等待被取消时登记 ``cancelled``。"""

    def __init__(self, cancelled: asyncio.Event):
        self.cancelled = cancelled


class _DelayedContextManager(_BoundedJsonContextManager):
    def __init__(self, delayed: _Delayed):
        super().__init__(delayed.payload)
        self.seconds = delayed.seconds

    async def __aenter__(self):
        await asyncio.sleep(self.seconds)
        return await super().__aenter__()


class _HangingContextManager:
    def __init__(self, hang: _Hang):
        self.hang = hang

    async def __aenter__(self):
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            self.hang.cancelled.set()
            raise
        raise AssertionError("hanging request must be cancelled")

    async def __aexit__(self, *_args):
        return None


class _BoundedJsonSession:
    def __init__(self, *payloads):
        self.payloads = list(payloads)
        self.calls    = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        item = self.payloads.pop(0)
        if isinstance(item, _Delayed):
            return _DelayedContextManager(item)
        if isinstance(item, _Hang):
            return _HangingContextManager(item)
        return _BoundedJsonContextManager(item)


def _fixed_clock() -> datetime:
    """Core 配置时钟的替身：固定在 2026-07-14（UTC）。"""

    return datetime(2026, 7, 14, 12, tzinfo=UTC)


def _completed_chat_payload():
    return {
        "data": {
            "id"             : "chat-123",
            "conversation_id": "conversation-456",
            "status"         : "completed",
        }
    }


def _answer_messages_payload(answer: str = "测试回答"):
    return {"data": [{"type": "answer", "content": answer}]}


class TestChatPlugin:
    """测试chat插件"""

    @pytest.fixture
    def mock_context(self, tmp_path):
        """模拟插件上下文"""
        context         = MagicMock()
        context.secrets = {
            "plugins": {
                "chat": {
                    "token" : "test_token_123",
                    "bot_id": "test_bot_456",
                }
            }
        }
        context.principal = PluginPrincipal(kind="user", user_id=12345, is_private=True)
        context.plugin_dir = REPOSITORY_ROOT / "plugins" / "chat"
        context.data_dir   = tmp_path / "data"
        context.config     = {"timezone": "Asia/Shanghai", "plugins": {"chat": {}}}
        context.state      = {}
        context.now.return_value = datetime(2026, 7, 14, 12, tzinfo=UTC)
        context.http_session = _BoundedJsonSession(
            _completed_chat_payload(),
            _answer_messages_payload(),
        )

        return with_settings_reader(context)

    @pytest.fixture
    def mock_event(self):
        """模拟事件"""
        return {"user_id": 12345, "message": "test", "message_type": "private"}

    @pytest.mark.asyncio
    async def test_service_without_user_identity_spends_no_quota(self, mock_context):
        mock_context.principal = PluginPrincipal(kind="lifecycle")
        result = await chat.reply("测试", mock_context)
        assert "无法确认用户身份" in result[0]["data"]["text"]
        assert mock_context.http_session.calls == []
        assert not (mock_context.data_dir / "chat_quota.json").exists()

    @pytest.mark.asyncio
    async def test_quota_is_durable_across_context_instances(self, tmp_path):
        context = SimpleNamespace(data_dir=tmp_path, now=_fixed_clock)
        reservation = await chat._reserve_quota(
            context,
            actor          = "user",
            per_user_limit = 1,
            global_limit   = 1,
        )
        reservation.commit()
        with pytest.raises(chat.ChatQuotaExceeded):
            await chat._reserve_quota(
                SimpleNamespace(data_dir=tmp_path, now=_fixed_clock),
                actor          = "user",
                per_user_limit = 1,
                global_limit   = 1,
            )

    @pytest.mark.asyncio
    async def test_quota_rejects_corrupt_state_instead_of_resetting_it(self, tmp_path):
        chat.AtomicJsonStore(tmp_path / "chat_quota.json").write(
            {"window": "2026-07-14", "users": [], "total": -1}
        )
        with pytest.raises(chat.ChatQuotaStateError):
            await chat._reserve_quota(
                SimpleNamespace(data_dir=tmp_path, now=_fixed_clock),
                actor          = "user",
                per_user_limit = 10,
                global_limit   = 10,
            )

    @pytest.mark.asyncio
    async def test_quota_rollback_ignores_replaced_window(self, tmp_path):
        path = tmp_path / "chat_quota.json"
        chat.AtomicJsonStore(path).write({"window": "2026-07-15", "users": {"user": 1}, "total": 1})
        reservation = chat._QuotaReservation(path, "2026-07-14", "user")

        await reservation.rollback()

        assert reservation.active is False
        assert chat.AtomicJsonStore(path).read(None)["total"] == 1

    @pytest.mark.asyncio
    async def test_service_reply_treats_help_prefix_as_query(self, mock_context):
        result = await chat.reply("help me", mock_context)

        assert "测试回答" in str(result)
        assert mock_context.http_session.calls

    @pytest.mark.asyncio
    async def test_call_coze_api_polls_until_completed(self, mock_context):
        mock_context.http_session = _BoundedJsonSession(
            {
                "data": {
                    "id"             : "chat-123",
                    "conversation_id": "conversation-456",
                    "status"         : "in_progress",
                }
            },
            _completed_chat_payload(),
            _answer_messages_payload("轮询完成"),
        )

        result = await chat.call_coze_api(
            "测试问题",
            {"token": "test_token", "bot_id": "test_bot"},
            mock_context,
            actor_id=12345,
        )

        assert result == {"messages": [{"type": "answer", "content": "轮询完成"}]}
        assert [call[1] for call in mock_context.http_session.calls] == [
            chat.COZE_API_URL,
            chat.COZE_RETRIEVE_URL,
            chat.COZE_MESSAGES_URL,
        ]
        assert [call[0] for call in mock_context.http_session.calls] == ["POST", "GET", "GET"]

    @pytest.mark.asyncio
    async def test_call_coze_api_rejects_business_error_without_logging_message(
        self, mock_context, caplog
    ):
        mock_context.http_session = _BoundedJsonSession(
            {"code": 4000, "msg": "REMOTE_CANARY_SHOULD_NOT_BE_LOGGED"}
        )

        with caplog.at_level(logging.DEBUG):
            result = await chat.call_coze_api(
                "测试问题",
                {"token": "test_token", "bot_id": "test_bot"},
                mock_context,
                actor_id=12345,
            )

        assert result is None
        assert "REMOTE_CANARY_SHOULD_NOT_BE_LOGGED" not in caplog.text
        [business_error] = logged_events(caplog, "coze.business_error")
        assert business_error.fields["code"] == 4000

    @pytest.mark.asyncio
    async def test_call_coze_api_rejects_terminal_failure_without_fetching_messages(
        self, mock_context
    ):
        mock_context.http_session = _BoundedJsonSession(
            {
                "data": {
                    "id"             : "chat-123",
                    "conversation_id": "conversation-456",
                    "status"         : "failed",
                }
            }
        )

        result = await chat.call_coze_api(
            "测试问题",
            {"token": "test_token", "bot_id": "test_bot"},
            mock_context,
            actor_id=12345,
        )

        assert result is None
        assert [call[1] for call in mock_context.http_session.calls] == [chat.COZE_API_URL]

    @pytest.mark.asyncio
    async def test_call_coze_api_timeout_attempts_remote_cancel(self, mock_context, monkeypatch):
        monkeypatch.setattr(chat, "REQUEST_TIMEOUT", 0.08)
        monkeypatch.setattr(chat, "POLL_INTERVAL_SECONDS", 0)
        retrieve_cancelled        = asyncio.Event()
        mock_context.http_session = _BoundedJsonSession(
            _Delayed(
                {
                    "data": {
                        "id"             : "chat-123",
                        "conversation_id": "conversation-456",
                        "status"         : "in_progress",
                    }
                },
                0.02,
            ),
            _Hang(retrieve_cancelled),
            {"data": {}},
        )

        result = await asyncio.wait_for(
            chat.call_coze_api(
                "测试问题",
                {"token": "test_token", "bot_id": "test_bot"},
                mock_context,
                actor_id=12345,
            ),
            timeout=1.5,
        )

        calls = mock_context.http_session.calls
        assert result is None
        assert retrieve_cancelled.is_set()
        assert [url for _method, url, _kwargs in calls] == [
            chat.COZE_API_URL,
            chat.COZE_RETRIEVE_URL,
            chat.COZE_CANCEL_URL,
        ]
        assert 0 < calls[1][2]["timeout"] < calls[0][2]["timeout"] <= chat.REQUEST_TIMEOUT

    @pytest.mark.asyncio
    async def test_handle_help_command(self, mock_context, mock_event):
        """测试帮助命令"""
        result = await chat.handle(
            PluginRequest(command="chat", args="help", event=mock_event), mock_context
        )
        result_text = str(result)
        assert "AI" in result_text or "对话" in result_text

    @pytest.mark.asyncio
    async def test_handle_query_too_long(self, mock_context, mock_event):
        """测试查询过长"""
        long_query = "a" * 2500
        result     = await chat.handle(
            PluginRequest(command="chat", args=long_query, event=mock_event), mock_context
        )
        assert result is not None
        result_text = str(result)
        assert "过长" in result_text or "字符" in result_text

    @pytest.mark.asyncio
    async def test_declared_reply_service_uses_same_handler(self, mock_context):
        result = await chat.reply("测试", mock_context)

        assert "测试回答" in str(result)


@pytest.mark.asyncio
async def test_chat_cancel_compensates_quota(tmp_path, monkeypatch):
    from plugins.chat import main

    context = SimpleNamespace(data_dir=tmp_path, now=lambda: datetime.now(UTC))
    started, release = (threading.Event(), threading.Event())
    original = main._reserve_quota_file

    def delayed(*args):
        started.set()
        assert release.wait(3)
        original(*args)

    monkeypatch.setattr(main, "_reserve_quota_file", delayed)
    task = asyncio.create_task(
        main._reserve_quota(context, actor="123", per_user_limit=20, global_limit=100)
    )
    try:
        assert await asyncio.to_thread(started.wait, 3)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        state = json.loads(main._quota_path(context).read_text())
        assert state["total"] == 0 and state["users"] == {}
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)


def _business_day(day: int) -> datetime:
    return datetime(2026, 7, day, 12, 0, tzinfo=ZoneInfo("Asia/Shanghai"))


def _chat_context(
    *,
    data_dir: Path,
    user_limit: int             = 1,
    global_limit: int           = 10,
    now: Callable[[], datetime] = lambda: _business_day(14),
) -> SimpleNamespace:
    return with_settings_reader(
        SimpleNamespace(
            now    = now,
            config = {
                "timezone": "Asia/Shanghai",
                "plugins" : {
                    "chat": {
                        "daily_user_limit"  : user_limit,
                        "daily_global_limit": global_limit,
                    }
                },
            },
            http_session = object(),
            data_dir     = data_dir,
            secrets      = {
                "plugins": {
                    "chat": {
                        "token" : "token",
                        "bot_id": "bot",
                    }
                }
            },
            state={},
        )
    )


@pytest.mark.asyncio
async def test_chat_quota_resets_at_business_date_boundary(monkeypatch, tmp_path):
    current_day = [14]
    context = _chat_context(data_dir=tmp_path, now=lambda: _business_day(current_day[0]))
    calls = 0

    async def fake_call(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        return {"messages": [{"type": "answer", "content": "ok"}]}

    monkeypatch.setattr(chat_main, "call_coze_api", fake_call)

    first = await chat_main.handle(
        PluginRequest(command="chat", args="first", event={"user_id": 7}), context
    )
    denied = await chat_main.handle(
        PluginRequest(command="chat", args="second", event={"user_id": 7}), context
    )
    current_day[0] = 15
    next_day       = await chat_main.handle(
        PluginRequest(command="chat", args="third", event={"user_id": 7}), context
    )

    assert text_segments_text(first) == "ok"
    assert "额度已用完" in text_segments_text(denied)
    assert text_segments_text(next_day) == "ok"
    assert calls == 2
    assert chat_main.AtomicJsonStore(tmp_path / "chat_quota.json").read(None) == {
        "window": "2026-07-15",
        "users" : {"7": 1},
        "total" : 1,
    }


@pytest.mark.asyncio
async def test_chat_failed_remote_call_rolls_back_reserved_quota(monkeypatch, tmp_path):
    context = _chat_context(data_dir=tmp_path)
    responses = [None, {"messages": [{"type": "answer", "content": "retry-ok"}]}]

    async def fake_call(*_args, **_kwargs):
        return responses.pop(0)

    monkeypatch.setattr(chat_main, "call_coze_api", fake_call)

    failed = await chat_main.handle(
        PluginRequest(command="chat", args="first", event={"user_id": 8}), context
    )
    assert "对话失败" in text_segments_text(failed)
    assert chat_main.AtomicJsonStore(tmp_path / "chat_quota.json").read(None) == {
        "window": "2026-07-14",
        "users" : {},
        "total" : 0,
    }

    retried = await chat_main.handle(
        PluginRequest(command="chat", args="retry", event={"user_id": 8}), context
    )
    assert text_segments_text(retried) == "retry-ok"
    assert chat_main.AtomicJsonStore(tmp_path / "chat_quota.json").read(None)["users"] == {"8": 1}


@pytest.mark.asyncio
async def test_chat_concurrent_reservations_cannot_oversubscribe(monkeypatch, tmp_path):
    context = _chat_context(data_dir=tmp_path, user_limit=1, global_limit=1)
    entered = asyncio.Event()
    release = asyncio.Event()
    calls   = 0

    async def fake_call(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        entered.set()
        await release.wait()
        return {"messages": [{"type": "answer", "content": "ok"}]}

    monkeypatch.setattr(chat_main, "call_coze_api", fake_call)

    first_task = asyncio.create_task(
        chat_main.handle(PluginRequest(command="chat", args="first", event={"user_id": 9}), context)
    )
    await entered.wait()
    second = await chat_main.handle(
        PluginRequest(command="chat", args="second", event={"user_id": 9}), context
    )
    release.set()
    first = await first_task

    assert text_segments_text(first) == "ok"
    assert "额度已用完" in text_segments_text(second)
    assert calls == 1


def _json_response(payload: Any, *, compressed: bool = False) -> AiohttpResponse:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {}
    if compressed:
        body                        = gzip.compress(body)
        headers["Content-Encoding"] = "gzip"
    response = AiohttpResponse(body, media_type="application/json", headers=headers)
    stream                        = response.content.iter_chunked
    response.content.iter_chunked = lambda _size: stream(7)
    return response


@pytest.mark.asyncio
async def test_chat_preserves_proxy_and_parses_chunked_json() -> None:
    session = QueuedAiohttpSession(
        _json_response(
            {
                "data": {
                    "id"             : "chat-123",
                    "conversation_id": "conversation-456",
                    "status"         : "completed",
                }
            },
            compressed=True,
        ),
        _json_response(
            {"data": [{"type": "answer", "content": "coze answer"}]},
            compressed=True,
        ),
    )
    context = SimpleNamespace(http_session=session)

    result = await chat.call_coze_api(
        "question",
        {"token": "token", "bot_id": "bot", "proxy": "http://127.0.0.1:7890"},
        context,
        actor_id=12345,
    )

    assert result == {"messages": [{"type": "answer", "content": "coze answer"}]}
    assert [call[1] for call in session.requests] == [chat.COZE_API_URL, chat.COZE_MESSAGES_URL]
    timeouts = [call[2]["timeout"] for call in session.requests]
    assert all(0 < timeout <= chat.REQUEST_TIMEOUT for timeout in timeouts)
    assert timeouts[1] <= timeouts[0]
    for _, _, kwargs in session.requests:
        assert kwargs["proxy"] == "http://127.0.0.1:7890"
        assert kwargs["allow_redirects"] is False
