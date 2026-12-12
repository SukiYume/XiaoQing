"""测试chat插件 - AI对话助手"""

import asyncio
import gzip
import json
import logging
import threading
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.sdk.interfaces import PluginPrincipal
from core.sdk.message import PluginRequest
from plugins.chat import main as chat
from tests.helpers import REPOSITORY_ROOT
from tests.helpers.assertions import logged_events, text_segments_text
from tests.helpers.http import AiohttpResponse, QueuedAiohttpSession
from tests.helpers.settings_snapshot import settings_context, with_settings_reader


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


def _completed_chat_payload():
    return {
        "data": {"id": "chat-123", "conversation_id": "conversation-456", "status": "completed"}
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
            "plugins": {"chat": {"token": "test_token_123", "bot_id": "test_bot_456"}}
        }
        context.principal = PluginPrincipal(kind="user", user_id=12345, is_private=True)
        context.plugin_dir = REPOSITORY_ROOT / "plugins" / "chat"
        context.data_dir   = tmp_path / "data"
        context.config     = {"timezone": "Asia/Shanghai", "plugins": {"chat": {}}}
        context.state      = {}
        context.now.return_value = datetime(2026, 7, 14, 12, tzinfo=UTC)
        context.http_session = _BoundedJsonSession(
            _completed_chat_payload(), _answer_messages_payload()
        )

        return with_settings_reader(context)

    @pytest.fixture
    def mock_event(self):
        """模拟事件"""
        return {"user_id": 12345, "message": "test", "message_type": "private"}

    async def test_service_without_user_identity_spends_no_quota(self, mock_context):
        mock_context.principal = PluginPrincipal(kind="lifecycle")
        result = await chat.reply("测试", mock_context)
        assert "无法确认用户身份" in result[0]["data"]["text"]
        assert mock_context.http_session.calls == []
        assert not (mock_context.data_dir / "chat_quota.json").exists()

    async def test_service_reply_treats_help_prefix_as_query(self, mock_context):
        result = await chat.reply("help me", mock_context)

        assert "测试回答" in str(result)
        assert mock_context.http_session.calls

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
            actor_id="12345",
        )

        assert result == [{"type": "answer", "content": "轮询完成"}]
        assert [call[1] for call in mock_context.http_session.calls] == [
            chat.COZE_API_URL,
            chat.COZE_RETRIEVE_URL,
            chat.COZE_MESSAGES_URL,
        ]
        assert [call[0] for call in mock_context.http_session.calls] == ["POST", "GET", "GET"]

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
                actor_id="12345",
            )

        assert result is None
        assert "REMOTE_CANARY_SHOULD_NOT_BE_LOGGED" not in caplog.text
        [business_error] = logged_events(caplog, "coze.business_error")
        assert business_error.fields["code"] == 4000

    async def test_call_coze_api_rejects_terminal_failure_without_fetching_messages(
        self, mock_context
    ):
        mock_context.http_session = _BoundedJsonSession(
            {"data": {"id": "chat-123", "conversation_id": "conversation-456", "status": "failed"}}
        )

        result = await chat.call_coze_api(
            "测试问题",
            {"token": "test_token", "bot_id": "test_bot"},
            mock_context,
            actor_id="12345",
        )

        assert result is None
        assert [call[1] for call in mock_context.http_session.calls] == [chat.COZE_API_URL]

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
                actor_id="12345",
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

    async def test_handle_help_command(self, mock_context, mock_event):
        result = await chat.handle(
            PluginRequest(command="chat", args="help", event=mock_event), mock_context
        )
        result_text = str(result)
        assert "AI" in result_text or "对话" in result_text

    async def test_handle_query_too_long(self, mock_context, mock_event):
        long_query = "a" * 2500
        result     = await chat.handle(
            PluginRequest(command="chat", args=long_query, event=mock_event), mock_context
        )
        assert result is not None
        result_text = str(result)
        assert "过长" in result_text or "字符" in result_text

    async def test_declared_reply_service_uses_same_handler(self, mock_context):
        result = await chat.reply("测试", mock_context)

        assert "测试回答" in str(result)


async def test_chat_cancel_compensates_quota(tmp_path, monkeypatch):
    context = _chat_context(tmp_path)
    started, release = (threading.Event(), threading.Event())
    original = chat._reserve_quota_file

    def delayed(*args):
        started.set()
        assert release.wait(3)
        original(*args)

    monkeypatch.setattr(chat, "_reserve_quota_file", delayed)
    task = asyncio.create_task(_ask(context))
    try:
        assert await asyncio.to_thread(started.wait, 3)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        state = json.loads((tmp_path / "chat_quota.json").read_text())
        assert state["total"] == 0 and state["users"] == {}
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)


def _chat_context(data_dir, *, day=14, channel="qq", person_id="", user_id=7):
    principal = PluginPrincipal(
        kind="user", user_id=user_id, channel_id=channel, is_private=True, person_id=person_id
    )
    return settings_context(
        principal = principal,
        data_dir  = data_dir,
        now=lambda: datetime(2026, 7, day, 12, tzinfo=UTC),
        config       = {"plugins": {"chat": {"daily_user_limit": 1, "daily_global_limit": 10}}},
        secrets      = {"plugins": {"chat": {"token": "token", "bot_id": "bot"}}},
        http_session = object(),
        state        = {},
    )


async def _ask(context):
    request = PluginRequest(
        command="chat", args="hello", event={"user_id": context.principal.user_id}
    )
    return text_segments_text(await chat.handle(request, context))


@pytest.fixture
def coze(monkeypatch):
    api = AsyncMock(return_value=[{"type": "answer", "content": "ok"}])
    monkeypatch.setattr(chat, "call_coze_api", api)
    return api


async def test_daily_quota_follows_the_person_across_services_and_fresh_contexts(tmp_path, coze):
    assert await _ask(_chat_context(tmp_path)) == "ok"
    linked = _chat_context(tmp_path, channel="tg", user_id=44, person_id="qq:7")
    assert "额度已用完" in text_segments_text(await chat.reply("hello", linked))
    assert await _ask(_chat_context(tmp_path, channel="tg")) == "ok"
    usage = chat.AtomicJsonStore(tmp_path / "chat_quota.json")
    assert usage.read(None)["users"] == {"qq:7": 1, "tg:7": 1}
    assert await _ask(_chat_context(tmp_path, day=15)) == "ok"
    assert usage.read(None) == {"window": "2026-07-15", "users": {"qq:7": 1}, "total": 1}
    assert coze.await_count == 3


async def test_invalid_usage_blocks_access_and_preserves_the_store(tmp_path, coze):
    usage   = chat.AtomicJsonStore(tmp_path / "chat_quota.json")
    corrupt = {"window": "2026-07-14", "users": [], "total": -1}
    usage.write(corrupt)
    assert "额度状态异常" in await _ask(_chat_context(tmp_path))
    coze.assert_not_awaited()
    assert usage.read(None) == corrupt


@pytest.mark.parametrize("next_day", [False, True])
async def test_concurrent_chat_and_late_failure_only_release_their_own_reservation(
    tmp_path, coze, next_day
):
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow_failure(*args, **kwargs):
        entered.set()
        await release.wait()

    coze.side_effect = slow_failure
    first            = asyncio.create_task(_ask(_chat_context(tmp_path)))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        coze.side_effect = None
        assert "额度已用完" in await _ask(_chat_context(tmp_path))
        if next_day:
            assert await _ask(_chat_context(tmp_path, day=15)) == "ok"
    finally:
        release.set()
        failed = await first
    assert "对话失败" in failed
    usage = chat.AtomicJsonStore(tmp_path / "chat_quota.json").read(None)
    if next_day:
        assert usage == {"window": "2026-07-15", "users": {"qq:7": 1}, "total": 1}
    else:
        assert usage == {"window": "2026-07-14", "users": {}, "total": 0}
        assert await _ask(_chat_context(tmp_path)) == "ok"
    assert coze.await_count == 2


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


async def test_chat_preserves_proxy_and_parses_chunked_json():
    session = QueuedAiohttpSession(
        _json_response(_completed_chat_payload(), compressed=True),
        _json_response(_answer_messages_payload("coze answer"), compressed=True),
    )
    context = SimpleNamespace(http_session=session)

    result = await chat.call_coze_api(
        "question",
        {"token": "token", "bot_id": "bot", "proxy": "http://127.0.0.1:7890"},
        context,
        actor_id="12345",
    )

    assert result == [{"type": "answer", "content": "coze answer"}]
    assert [call[1] for call in session.requests] == [chat.COZE_API_URL, chat.COZE_MESSAGES_URL]
    timeouts = [call[2]["timeout"] for call in session.requests]
    assert all(0 < timeout <= chat.REQUEST_TIMEOUT for timeout in timeouts)
    assert timeouts[1] <= timeouts[0]
    for _, _, kwargs in session.requests:
        assert kwargs["proxy"] == "http://127.0.0.1:7890"
        assert kwargs["allow_redirects"] is False
