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

    def test_config_helpers_fail_closed_on_wrong_shapes(self):
        assert chat._config_string(1) is None
        assert chat._config_string("") is None
        assert chat._config_string("", allow_empty=True) == ""
        assert chat._config_string(" token ") is None
        assert chat._config_string("x" * (chat.MAX_CONFIG_STRING_LENGTH + 1)) is None

    @pytest.mark.parametrize("value", [True, 0, -1, 1.5, chat.MAX_DAILY_QUOTA + 1])
    def test_quota_limit_rejects_implicit_or_out_of_range_values(self, value):
        with pytest.raises(ValueError, match="daily_user_limit"):
            chat._quota_limit({"daily_user_limit": value}, "daily_user_limit", 20)

    @pytest.mark.asyncio
    async def test_service_without_user_identity_spends_no_quota(self, mock_context):
        mock_context.principal = PluginPrincipal(kind="lifecycle")
        result = await chat.reply("测试", mock_context)
        assert "无法确认用户身份" in result[0]["data"]["text"]
        assert mock_context.http_session.calls == []
        assert not (mock_context.data_dir / "chat_quota.json").exists()

    def test_business_date_uses_core_configured_clock(self):
        context = SimpleNamespace(now=MagicMock(return_value=datetime(2026, 7, 14, 23, tzinfo=UTC)))

        assert chat._business_date(context) == "2026-07-14"

    def test_business_date_rejects_naive_or_non_datetime_clock_values(self):
        for value in (datetime(2026, 7, 14), "2026-07-14"):
            with pytest.raises(chat.ChatQuotaStateError):
                chat._business_date(SimpleNamespace(now=MagicMock(return_value=value)))

    @pytest.mark.parametrize(
        "payload",
        [
            {},
            {"data": []},
            {"data": {"id": "chat", "conversation_id": "conversation"}},
            {"data": {"id": "chat", "conversation_id": "conversation", "status": ""}},
            {
                "data": {
                    "id"             : "chat",
                    "conversation_id": "conversation",
                    "status"         : "failed\nFORGED_LOG",
                }
            },
        ],
    )
    def test_chat_state_rejects_incomplete_shapes(self, payload):
        assert chat._chat_state(payload) is None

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
    async def test_frozen_snapshot_config_supports_complete_call_chain(self, mock_context):
        from core.config import ConfigSnapshot

        snapshot = ConfigSnapshot(
            config  = {},
            secrets = {
                "plugins": {
                    "chat": {
                        "token" : "frozen-token",
                        "bot_id": "frozen-bot",
                    }
                }
            },
        )
        mock_context.secrets = snapshot.secrets

        result = await chat.handle(
            PluginRequest(command="chat", args="冻结配置", event={"user_id": 1}), mock_context
        )

        assert "测试回答" in str(result)

    def test_validate_config_valid(self):
        """测试有效配置验证"""
        config = {"token": "test_token", "bot_id": "test_bot"}
        is_valid, error = chat.validate_config(config)
        assert is_valid is True
        assert error is None

    @pytest.mark.parametrize(
        ("config", "expected"),
        [
            ({}, "配置为空"),
            ({"bot_id": "test_bot"}, "token"),
            ({"token": "test_token"}, "bot_id"),
        ],
        ids=["empty", "no-token", "no-bot-id"],
    )
    def test_validate_config_rejects_missing_values(self, config, expected):
        is_valid, error = chat.validate_config(config)
        assert is_valid is False
        assert expected in error

    @pytest.mark.parametrize(
        ("config", "field"),
        [
            ({"token": 123, "bot_id": "bot"}, "token"),
            ({"token": "token\nleak", "bot_id": "bot"}, "token"),
            ({"token": "token", "bot_id": ["bot"]}, "bot_id"),
            ({"token": "token", "bot_id": "bot", "proxy": True}, "proxy"),
        ],
    )
    def test_validate_config_rejects_non_string_and_control_values(self, config, field):
        valid, error = chat.validate_config(config)

        assert valid is False
        assert field in error

    def test_extract_answer_multiple_messages(self):
        """测试从多条消息中提取答案"""
        data = {
            "messages": [
                {"type": "question", "content": "问题"},
                {"type": "answer", "content": "答案"},
                {"type": "other", "content": "其他"},
            ]
        }
        answer = chat.extract_answer(data)
        assert answer == "答案"

    @pytest.mark.parametrize(
        "data",
        [
            {"messages": [{"type": "question", "content": "问题"}]},
            "not a dict",
            {"messages": "not a list"},
            {"messages": [{"type": "answer", "content": "   "}]},
        ],
        ids=["no-answer", "non-dict-response", "non-list-messages", "blank-answer"],
    )
    def test_extract_answer_returns_none_without_usable_answer(self, data):
        assert chat.extract_answer(data) is None

    def test_extract_answer_skips_malformed_answer_and_uses_next_text(self):
        data = {
            "messages": [
                {"type": "answer", "content": {"unexpected": "object"}},
                {"type": "answer", "content": "  可用答案  "},
            ]
        }

        assert chat.extract_answer(data) == "可用答案"

    @pytest.mark.asyncio
    async def test_call_coze_api_with_proxy(self, mock_context):
        """测试带代理的API调用"""
        query  = "测试问题"
        config = {"token": "test_token", "bot_id": "test_bot", "proxy": "http://proxy.example.com"}

        result = await chat.call_coze_api(query, config, mock_context, actor_id=12345)
        assert result is not None

        assert all(
            kwargs["proxy"] == "http://proxy.example.com"
            for _, _, kwargs in mock_context.http_session.calls
        )

    @pytest.mark.asyncio
    async def test_call_coze_api_uses_v3_non_stream_payload(self, mock_context):
        result = await chat.call_coze_api(
            "测试问题",
            {"token": "test_token", "bot_id": "test_bot"},
            mock_context,
            actor_id=12345,
        )

        assert result == {"messages": [{"type": "answer", "content": "测试回答"}]}
        method, url, kwargs = mock_context.http_session.calls[0]
        assert (method, url) == ("POST", chat.COZE_API_URL)
        assert kwargs["json"]["stream"] is False
        assert kwargs["json"]["auto_save_history"] is True
        assert len(kwargs["json"]["user_id"]) == 32
        assert kwargs["json"]["additional_messages"] == [
            {"role": "user", "content": "测试问题", "content_type": "text"}
        ]
        assert [call[1] for call in mock_context.http_session.calls] == [
            chat.COZE_API_URL,
            chat.COZE_MESSAGES_URL,
        ]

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
    async def test_call_coze_api_passes_remaining_deadline_to_every_request(
        self,
        mock_context,
    ):
        mock_context.http_session = _BoundedJsonSession(
            _Delayed(_completed_chat_payload(), 0.03),
            _answer_messages_payload("deadline success"),
        )

        result = await chat.call_coze_api(
            "测试问题",
            {"token": "test_token", "bot_id": "test_bot"},
            mock_context,
            actor_id=12345,
        )

        assert result == {"messages": [{"type": "answer", "content": "deadline success"}]}
        calls = mock_context.http_session.calls
        assert [url for _method, url, _kwargs in calls] == [
            chat.COZE_API_URL,
            chat.COZE_MESSAGES_URL,
        ]
        first_timeout, second_timeout = (kwargs["timeout"] for _method, _url, kwargs in calls)
        assert 0 < second_timeout < first_timeout <= chat.REQUEST_TIMEOUT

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
    async def test_call_coze_api_rejects_non_object_json(self, mock_context):
        mock_context.http_session = _BoundedJsonSession([])

        result = await chat.call_coze_api(
            "测试问题",
            {"token": "test_token", "bot_id": "test_bot"},
            mock_context,
            actor_id=12345,
        )

        assert result is None

    @pytest.mark.asyncio
    async def test_call_coze_api_rejects_invalid_create_state(self, mock_context):
        mock_context.http_session = _BoundedJsonSession(
            {"data": {"id": "聊天", "conversation_id": "conversation", "status": "completed"}}
        )

        result = await chat.call_coze_api(
            "测试问题",
            {"token": "test_token", "bot_id": "test_bot"},
            mock_context,
            actor_id=12345,
        )

        assert result is None
        assert len(mock_context.http_session.calls) == 1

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
    async def test_call_coze_api_rejects_missing_message_list(self, mock_context):
        mock_context.http_session = _BoundedJsonSession(
            _completed_chat_payload(),
            {"data": {"unexpected": "object"}},
        )

        result = await chat.call_coze_api(
            "测试问题",
            {"token": "test_token", "bot_id": "test_bot"},
            mock_context,
            actor_id=12345,
        )

        assert result is None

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
    async def test_command_rejects_invalid_config_before_http(self, mock_context, mock_event):
        mock_context.secrets["plugins"]["chat"]["token"] = 1
        result                                           = await chat.handle(
            PluginRequest(command="chat", args="测试问题", event=mock_event), mock_context
        )
        assert "配置错误" in result[0]["data"]["text"]
        assert mock_context.http_session.calls == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("error", [401, TimeoutError(), OSError("connection lost")])
    async def test_coze_request_failure_returns_no_reply(self, mock_context, error):
        session = MagicMock()
        request = session.request.return_value
        if isinstance(error, int):
            response                        = _BoundedJsonResponse({})
            response.status                 = error
            request.__aenter__.return_value = response
        else:
            request.__aenter__.side_effect = error
        mock_context.http_session = session

        result = await chat.call_coze_api(
            "测试问题", {"token": "token", "bot_id": "test_bot"}, mock_context, actor_id=12345
        )
        assert result is None
        session.request.assert_called_once()

    @pytest.mark.asyncio
    async def test_handle_help_command(self, mock_context, mock_event):
        """测试帮助命令"""
        result = await chat.handle(
            PluginRequest(command="chat", args="help", event=mock_event), mock_context
        )
        result_text = str(result)
        assert "AI" in result_text or "对话" in result_text

    @pytest.mark.parametrize("query", ["帮助我解释这个问题"])
    @pytest.mark.asyncio
    async def test_handle_help_prefix_is_a_normal_query(self, mock_context, mock_event, query):
        """没有空格分隔的中文正文不是 help 子命令。"""

        result = await chat.handle(
            PluginRequest(command="chat", args=query, event=mock_event), mock_context
        )

        assert "测试回答" in str(result)
        assert mock_context.http_session.calls

    @pytest.mark.asyncio
    async def test_handle_help_with_extra_arg_fails_before_remote(self, mock_context, mock_event):
        result = await chat.handle(
            PluginRequest(command="chat", args="help extra", event=mock_event), mock_context
        )

        assert "不接受额外参数" in str(result)
        assert "/chat help" in str(result)
        assert mock_context.http_session.calls == []

    @pytest.mark.asyncio
    async def test_handle_empty_query(self, mock_context, mock_event):
        """测试空查询"""
        result = await chat.handle(
            PluginRequest(command="chat", args="", event=mock_event), mock_context
        )
        result_text = str(result)
        assert "请输入" in result_text or "用法" in result_text

    @pytest.mark.asyncio
    async def test_handle_invalid_config(self, mock_context, mock_event):
        """测试无效配置"""
        mock_context.secrets = {}
        result               = await chat.handle(
            PluginRequest(command="chat", args="测试问题", event=mock_event), mock_context
        )
        assert result is not None
        result_text = str(result)
        assert "配置错误" in result_text or "配置" in result_text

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
    async def test_handle_rejects_invalid_quota_without_calling_remote(
        self, mock_context, mock_event
    ):
        mock_context.config["plugins"]["chat"]["daily_user_limit"] = True

        result = await chat.handle(
            PluginRequest(command="chat", args="测试问题", event=mock_event), mock_context
        )

        assert "daily_user_limit" in str(result)
        assert mock_context.http_session.calls == []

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
