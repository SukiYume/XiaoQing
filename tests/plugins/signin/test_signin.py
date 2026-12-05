"""Signin 的路由、配置、传输和第三方响应契约测试。"""

import json
from collections.abc import Mapping
from unittest.mock import Mock

import pytest

from core.bounded_http import ResponseFormatError
from core.config import ConfigSnapshot
from core.interfaces import DeliveryTarget, PluginPrincipal
from core.message import PluginRequest
from plugins.signin import main as signin
from plugins.signin import yingshi
from tests.helpers.assertions import text_segments_text
from tests.helpers.http import QueuedAiohttpSession, aiohttp_json_response
from tests.helpers.settings_snapshot import settings_snapshot


class _Context:
    def __init__(self, *, configured: bool = True, with_http: bool = True) -> None:
        self.principal = PluginPrincipal(
            kind              = "scheduled_system",
            schedule_delivery = "broadcast",
            delivery_targets  = (DeliveryTarget("group", 101),),
        )
        self.request_id   = "signin-test-request"
        self.raw_session  = QueuedAiohttpSession()
        self.http_session = self.raw_session if with_http else None
        platform_config   = (
            {
                "app_id"      : "test_app_id",
                "kdt_id"      : "test_kdt_id",
                "access_token": "test_access_token",
                "sid"         : "test_sid",
            }
            if configured
            else {}
        )
        self.secrets = {"plugins": {"signin": {"yingshijufeng": platform_config}}}

    def queue(self, *payloads: object) -> None:
        self.raw_session.queue(*(aiohttp_json_response(payload) for payload in payloads))

    def get_settings_snapshot(self):
        secrets = self.secrets if isinstance(self.secrets, Mapping) else {}
        return settings_snapshot(secrets=secrets)


@pytest.fixture
def context() -> _Context:
    return _Context()


@pytest.fixture
def event() -> dict[str, object]:
    return {"user_id": 12345, "message_type": "private"}


def _queue_success(
    context: _Context,
    *,
    checkin_id: object     = "checkin-123",
    description: object    = "连续签到 3 天",
    times: object          = 5,
    rewards: object | None = None,
) -> None:
    if rewards is None:
        rewards = []
    context.queue(
        {"code": 0, "data": {"checkInId": checkin_id}},
        {
            "code": 0,
            "data": {"desc": description, "times": times, "list": rewards},
        },
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("args", ["", "help", "帮助", "?"])
async def test_help_routes(args: str, context: _Context, event: dict[str, object]) -> None:
    result = await signin.handle(PluginRequest(command="signin", args=args, event=event), context)

    assert "/signin yingshi" in text_segments_text(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["unknown", "sony", "s"])
async def test_unknown_platform_returns_help(
    target: str,
    context: _Context,
    event: dict[str, object],
) -> None:
    result = await signin.handle(PluginRequest(command="signin", args=target, event=event), context)

    text = text_segments_text(result)
    assert f"未知平台: {target}" in text
    assert "/signin yingshi" in text
    assert context.raw_session.requests == []


@pytest.mark.asyncio
async def test_unknown_platform_echo_is_bounded(context: _Context) -> None:
    result = await signin.handle(PluginRequest(command="signin", args="x" * 500, event={}), context)
    text    = text_segments_text(result)
    visible = text.split("未知平台: ", 1)[1].split("\n", 1)[0]
    assert len(visible) <= 32
    assert "x" * 100 not in text


@pytest.mark.asyncio
@pytest.mark.parametrize("alias", ["yingshi", "yingshijufeng", "y"])
async def test_all_yingshi_aliases_execute_same_flow(
    alias: str,
    context: _Context,
    event: dict[str, object],
) -> None:
    _queue_success(context)

    result = await signin.handle(PluginRequest(command="signin", args=alias, event=event), context)

    text = text_segments_text(result)
    assert "✅ 影视签到" in text
    assert "累计签到: 5 次" in text
    assert len(context.raw_session.requests) == 2


@pytest.mark.asyncio
async def test_only_the_word_core_resolved_signs_in(
    context: _Context,
    event: dict[str, object],
) -> None:
    # 引号、-- 或多余参数让 Core 停在根命令上，插件不把它当成 yingshi，也不发请求。
    for args in ('"yingshi"', "yingshi --", "y extra"):
        result = await signin.handle(
            PluginRequest(command="signin", args=args, event=event), context
        )
        assert "✅ 影视签到" not in text_segments_text(result), args
    assert context.raw_session.requests == []

    _queue_success(context)
    result = await signin.handle(
        PluginRequest(command="signin", args="YingShi", event=event), context
    )
    assert "✅ 影视签到" in text_segments_text(result)


@pytest.mark.asyncio
async def test_success_formats_only_valid_reward_records(
    context: _Context,
    event: dict[str, object],
) -> None:
    _queue_success(
        context,
        rewards=[
            None,
            {"isSuccess": False, "times": "忽略"},
            {"isSuccess": True, "times": "第 5 天", "infos": "invalid"},
            {
                "isSuccess": True,
                "times"    : "第 6 天",
                "infos"    : {"title": "积分", "desc": "+10"},
            },
        ],
    )

    result = await signin.handle(
        PluginRequest(command="signin", args="yingshi", event=event), context
    )

    text = text_segments_text(result)
    assert "第 6 天: 积分 - +10" in text
    assert "🎁 奖励 第 5 天" in text
    assert ":  -" not in text
    assert "忽略" not in text


@pytest.mark.asyncio
async def test_missing_or_invalid_credentials_fail_before_http(event: dict[str, object]) -> None:
    context = _Context(configured=False)
    context.secrets["plugins"]["signin"]["yingshijufeng"] = {
        "app_id"      : "app",
        "kdt_id"      : "kdt",
        "access_token": {"nested": "invalid"},
        "sid"         : "sid",
    }

    result = await signin.handle(
        PluginRequest(command="signin", args="yingshi", event=event), context
    )

    assert "未配置" in text_segments_text(result)
    assert context.raw_session.requests == []


@pytest.mark.asyncio
async def test_missing_http_session_is_reported(event: dict[str, object]) -> None:
    context = _Context(with_http=False)

    result = await signin.handle(
        PluginRequest(command="signin", args="yingshi", event=event), context
    )

    assert "HTTP 会话未初始化" in text_segments_text(result)


@pytest.mark.asyncio
async def test_query_and_checkin_provider_failures_are_reported(context: _Context) -> None:
    context.queue({"code": -1, "msg": "查询失败"})
    query_result = await yingshi.yingshi_sign(context)
    assert "查询失败" in text_segments_text(query_result)

    _queue_success(context)
    context.raw_session.responses[-1] = aiohttp_json_response({"code": -1, "msg": "今日已签到"})
    checkin_result                    = await yingshi.yingshi_sign(context)
    assert "今日已签到" in text_segments_text(checkin_result)


@pytest.mark.asyncio
async def test_structured_provider_message_uses_safe_fallback(context: _Context) -> None:
    context.queue({"code": -1, "msg": {"secret": "must-not-echo"}})

    result = await yingshi.yingshi_sign(context)

    text = text_segments_text(result)
    assert "获取签到信息失败" in text
    assert "must-not-echo" not in text


@pytest.mark.asyncio
async def test_query_response_requires_json_object(context: _Context) -> None:
    context.queue([])

    with pytest.raises(ResponseFormatError):
        await yingshi.yingshi_sign(context)
    assert len(context.raw_session.requests) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("data", [None, [], "invalid"])
async def test_query_response_data_requires_mapping(
    data: object,
    context: _Context,
) -> None:
    context.queue({"code": 0, "data": data})

    ok, normalized, message = await yingshi._get_checkin_id(
        context.http_session,
        "app",
        "kdt",
        "token",
        {},
    )

    assert (ok, normalized, message) == (False, "", "获取签到信息失败")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("checkin_id", "expected_ok", "expected_id"),
    [
        ("cid", True, "cid"),
        (123, True, "123"),
        ("   ", False, ""),
        (True, False, ""),
        ([], False, ""),
    ],
)
async def test_checkin_id_requires_string_or_integer(
    checkin_id: object,
    expected_ok: bool,
    expected_id: str,
    context: _Context,
) -> None:
    context.queue({"code": 0, "data": {"checkInId": checkin_id}})

    ok, normalized, _message = await yingshi._get_checkin_id(
        context.http_session,
        "app",
        "kdt",
        "token",
        {},
    )

    assert ok is expected_ok
    assert normalized == expected_id


@pytest.mark.asyncio
@pytest.mark.parametrize("data", [None, [], "invalid"])
async def test_checkin_response_requires_mapping(data: object, context: _Context) -> None:
    context.queue({"code": 0, "data": data})

    ok, message = await yingshi._do_checkin(
        context.http_session,
        "cid",
        "app",
        "kdt",
        "token",
        {},
    )

    assert ok is False
    assert message == "签到响应格式异常"


@pytest.mark.asyncio
async def test_provider_fields_and_rewards_are_bounded(context: _Context) -> None:
    long_text = "x" * 1000
    rewards   = [
        None,
        {
            "isSuccess": True,
            "times"    : " ",
            "infos"    : {"title": "", "desc": ""},
        },
        *[
            {
                "isSuccess": True,
                "times"    : index,
                "infos"    : {"title": long_text, "desc": long_text},
            }
            for index in range(30)
        ],
    ]
    context.queue(
        {
            "code": 0,
            "data": {"desc": long_text, "times": 30, "list": rewards},
        }
    )

    ok, message = await yingshi._do_checkin(
        context.http_session,
        "cid",
        "app",
        "kdt",
        "token",
        {},
    )

    assert ok is True
    assert message.count("🎁") == yingshi._MAX_REWARD_LINES
    assert "…" in message
    assert len(message) < 12_000


@pytest.mark.asyncio
async def test_non_list_rewards_are_ignored(context: _Context) -> None:
    context.queue({"code": 0, "data": {"desc": "完成", "times": 1, "list": {}}})

    ok, message = await yingshi._do_checkin(
        context.http_session,
        "cid",
        "app",
        "kdt",
        "token",
        {},
    )

    assert ok is True
    assert "签到成功！完成" in message
    assert "🎁" not in message


@pytest.mark.asyncio
async def test_token_uses_authorization_header_not_query(context: _Context) -> None:
    _queue_success(context)

    await yingshi.yingshi_sign(context)

    assert len(context.raw_session.requests) == 2
    for _method, _url, request_kwargs in context.raw_session.requests:
        headers = request_kwargs["headers"]
        assert headers["Authorization"] == "Bearer test_access_token"
        assert headers["content-type"] == "application/json"
        assert "test_app_id" in headers["Referer"]
        assert headers["User-Agent"]
        assert "Host" not in headers and "Connection" not in headers
        extra = json.loads(headers["Extra-Data"])
        assert extra["sid"] == "test_sid"
        assert extra["ftime"] > 0 and extra["uuid"].endswith(str(extra["ftime"]))
        assert "access_token" not in request_kwargs["params"]
        assert "json" not in request_kwargs


@pytest.mark.asyncio
async def test_scheduled_entry_runs_the_signin_flow(context: _Context) -> None:
    _queue_success(context)

    (delivery,) = await signin.scheduled_yingshi(context)
    assert delivery.target == DeliveryTarget("group", 101)
    text = text_segments_text(list(delivery.message))
    assert "✅ 影视签到" in text
    assert "累计签到: 5 次" in text
    assert len(context.raw_session.requests) == 2


def test_get_config_accepts_frozen_and_malformed_mappings(context: _Context) -> None:
    context.secrets = ConfigSnapshot(
        config  = {},
        secrets = {
            "plugins": {
                "signin": {
                    "yingshijufeng": {
                        "app_id": "frozen-app",
                        "kdt_id": "frozen-kdt",
                    }
                }
            }
        },
    ).secrets
    frozen = yingshi._get_config(context)
    assert not isinstance(frozen, dict)
    assert frozen["app_id"] == "frozen-app"

    for secrets in (None, [], {"plugins": []}, {"plugins": {"signin": []}}):
        context.secrets = secrets
        assert yingshi._get_config(context) == {}


@pytest.mark.asyncio
async def test_signin_propagates_an_unexpected_transport_failure(context: _Context) -> None:
    context.raw_session.request = Mock(side_effect=RuntimeError("private upstream detail"))

    with pytest.raises(RuntimeError, match="private upstream detail"):
        await yingshi.yingshi_sign(context)


def _assert_transport_guards(call: tuple[str, str, dict]) -> None:
    kwargs = call[2]
    assert kwargs["allow_redirects"] is False
    assert kwargs["auto_decompress"] is False
    assert kwargs["headers"]["Accept-Encoding"] == "gzip, deflate"


@pytest.mark.asyncio
async def test_yingshi_uses_bounded_json_and_transport_guards() -> None:
    session = QueuedAiohttpSession(aiohttp_json_response({"code": 0, "data": {"checkInId": "cid"}}))

    ok, checkin_id, _message = await yingshi._get_checkin_id(
        session,
        "app",
        "kdt",
        "secret-token",
        {"Accept-Encoding": "br"},
    )

    assert (ok, checkin_id) == (True, "cid")
    _assert_transport_guards(session.requests[0])
    assert session.requests[0][2]["headers"]["Authorization"] == "Bearer secret-token"
