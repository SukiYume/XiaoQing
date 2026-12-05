"""Signin 的路由、配置、传输和第三方响应契约测试。"""

import json
from collections.abc import Mapping

import pytest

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
async def test_query_and_checkin_provider_failures_are_reported(context: _Context) -> None:
    context.queue({"code": -1, "msg": "查询失败"})
    query_result = await yingshi.yingshi_sign(context)
    assert "查询失败" in text_segments_text(query_result)

    _queue_success(context)
    context.raw_session.responses[-1] = aiohttp_json_response({"code": -1, "msg": "今日已签到"})
    checkin_result                    = await yingshi.yingshi_sign(context)
    assert "今日已签到" in text_segments_text(checkin_result)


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
