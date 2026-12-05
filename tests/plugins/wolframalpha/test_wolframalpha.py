"""验证 Wolfram|Alpha 插件的命令、配置、解析和网络边界。"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import aiohttp
import pytest

from core.bounded_http import (
    BoundedHttpResponse,
    HttpStatusError,
    ResponseFormatError,
    ResponseLimitError,
)
from core.message import PluginRequest
from plugins.wolframalpha import main as wolframalpha
from tests.helpers.assertions import logged_events
from tests.helpers.http import AiohttpResponse, QueuedAiohttpSession, aiohttp_json_response
from tests.helpers.settings_snapshot import with_settings_reader


def _context(appid: object = "TEST-APPID") -> SimpleNamespace:
    """构造插件实际需要的最小上下文。"""

    return with_settings_reader(
        SimpleNamespace(
            secrets      = {"plugins": {"wolframalpha": {"appid": appid}}},
            http_session = object(),
        )
    )


def _response(
    body: bytes,
    media_type: str,
    *,
    charset: str | None = "utf-8",
) -> BoundedHttpResponse:
    return BoundedHttpResponse(
        url           = "https://api.wolframalpha.com/test",
        status        = 200,
        body          = body,
        media_type    = media_type,
        charset       = charset,
        headers       = {"Content-Type": media_type},
        wire_bytes    = len(body),
        decoded_bytes = len(body),
    )


def test_get_appid_reads_only_valid_secret_hierarchy() -> None:
    context = _context(" APP_123-xyz ")
    assert wolframalpha._get_appid(context) == "APP_123-xyz"
    boundary_value = "x" * wolframalpha.MAX_APPID_LENGTH
    assert wolframalpha._get_appid(_context(boundary_value)) == boundary_value

    for secrets in (None, [], {"plugins": []}, {"plugins": {"wolframalpha": []}}):
        context.secrets = secrets
        assert wolframalpha._get_appid(context) == ""


@pytest.mark.parametrize(
    "appid",
    [
        None,
        123,
        "",
        "with space",
        "bad\nvalue",
        "!invalid",
        "x" * (wolframalpha.MAX_APPID_LENGTH + 1),
    ],
    ids=["none", "non-string", "empty", "space", "control", "punctuation", "too-long"],
)
def test_get_appid_rejects_invalid_values(appid: object) -> None:
    assert wolframalpha._get_appid(_context(appid)) == ""


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, "empty"),
        ("   ", "empty"),
        (" short ", "short"),
        ("x" * (wolframalpha.MAX_RESULT_TEXT_LENGTH + 1), "x" * 2399 + "…"),
    ],
)
def test_result_text_is_normalized_and_bounded(value: object, expected: str) -> None:
    assert wolframalpha._bound_result_text(value, empty_message="empty") == expected


def test_text_response_accepts_utf8_and_ascii_aliases() -> None:
    assert wolframalpha._decode_text_response(_response("答案".encode(), "text/plain")) == "答案"
    assert (
        wolframalpha._decode_text_response(_response(b"42", "text/plain", charset="US_ASCII"))
        == "42"
    )


@pytest.mark.parametrize(
    "response",
    [
        _response(b"42", "text/plain", charset="utf-16"),
        _response(b"\xff", "text/plain", charset="utf-8"),
    ],
    ids=["unsupported-charset", "invalid-utf8"],
)
def test_text_response_rejects_ambiguous_or_invalid_encoding(response) -> None:
    with pytest.raises(ResponseFormatError):
        wolframalpha._decode_text_response(response)


@pytest.mark.asyncio
async def test_handle_help_and_validation_errors() -> None:
    context = _context()
    assert "Wolfram|Alpha" in str(
        await wolframalpha.handle(PluginRequest(command="alpha", args="", event={}), context)
    )
    assert "Wolfram|Alpha" in str(
        await wolframalpha.handle(PluginRequest(command="alpha", args="--help", event={}), context)
    )
    assert "不接受额外参数" in str(
        await wolframalpha.handle(
            PluginRequest(command="alpha", args="--help extra", event={}), context
        )
    )
    assert "不支持的选项" in str(
        await wolframalpha.handle(
            PluginRequest(command="alpha", args="--z=1 --a=2 1+1", event={}), context
        )
    )
    assert "mode 仅支持" in str(
        await wolframalpha.handle(
            PluginRequest(command="alpha", args="--mode=invalid 1+1", event={}), context
        )
    )
    assert "请输入问题" in str(
        await wolframalpha.handle(
            PluginRequest(command="alpha", args="--mode=step", event={}), context
        )
    )
    assert "查询过长" in str(
        await wolframalpha.handle(
            PluginRequest(
                command="alpha", args="x" * (wolframalpha.MAX_QUERY_LENGTH + 1), event={}
            ),
            context,
        )
    )
    assert "控制字符" in str(
        await wolframalpha.handle(
            PluginRequest(command="alpha", args="bad\0query", event={}), context
        )
    )
    assert "未配置有效 appid" in str(
        await wolframalpha.handle(
            PluginRequest(command="alpha", args="1+1", event={}), _context("")
        )
    )


def _answer_response(mode: str) -> AiohttpResponse:
    """各查询模式对应的 API 响应，答案文本都是 ``ok``。"""

    if mode == "step":
        return AiohttpResponse(
            b"<queryresult><pod><plaintext>ok</plaintext></pod></queryresult>",
            media_type="application/xml",
        )
    if mode == "complete":
        return aiohttp_json_response(
            {"queryresult": {"pods": [{"subpods": [{"plaintext": "ok"}]}]}},
            url="https://api.wolframalpha.com/test",
        )
    return AiohttpResponse(b"ok", media_type="text/plain")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("args", "question", "mode"),
    [
        ("1+1", "1+1", "simple"),
        ("-1+2", "-1+2", "simple"),
        ("-3σ 偏差明显", "-3σ 偏差明显", "simple"),
        ("-- --mode=step", "--mode=step", "simple"),
        ("--mode=simple 1+1", "1+1", "simple"),
        ("--mode=step integrate x^2", "integrate x^2", "step"),
        ("--mode complete population of China", "population of China", "complete"),
        ("--mode=cp 6*7", "6*7", "complete"),
        ("help extra", "help extra", "simple"),
        ("帮助 extra", "帮助 extra", "simple"),
    ],
)
async def test_handle_passes_explicit_mode_and_question(
    args: str,
    question: str,
    mode: str,
) -> None:
    context              = _context()
    session              = QueuedAiohttpSession(_answer_response(mode))
    context.http_session = session

    assert "ok" in str(
        await wolframalpha.handle(PluginRequest(command="alpha", args=args, event={}), context)
    )

    assert len(session.requests) == 1
    _method, url, kwargs = session.requests[0]
    params = kwargs["params"]
    assert params["appid"] == "TEST-APPID"
    if mode == "simple":
        assert url == wolframalpha.WA_RESULT_URL
        assert params["i"] == question
    else:
        assert url == wolframalpha.WA_QUERY_URL
        assert params["input"] == question
        assert ("podstate" in params) is (mode == "step")
        assert ("includepodid" in params) is (mode == "complete")


@pytest.mark.asyncio
async def test_simple_answer_uses_fixed_get_query_timeout_and_limits() -> None:
    context = _context()
    session = QueuedAiohttpSession(AiohttpResponse(b"42", media_type="text/plain"))
    context.http_session = session

    result = await wolframalpha._get_answer("6*7", "APPID", context)

    assert "6*7" in str(result) and "42" in str(result)
    method, url, kwargs = session.requests[0]
    assert method == "GET"
    assert url == wolframalpha.WA_RESULT_URL
    assert "APPID" not in url
    assert kwargs["params"] == {"appid": "APPID", "i": "6*7"}
    assert 0 < kwargs["timeout"].connect <= kwargs["timeout"].total
    assert 0 < kwargs["timeout"].sock_read <= kwargs["timeout"].total
    assert kwargs["allow_redirects"] is False
    assert kwargs["auto_decompress"] is False
    assert kwargs["headers"]["Accept-Encoding"] == "gzip, deflate"
    session.queue(
        AiohttpResponse(b"x" * (wolframalpha.MAX_RESPONSE_BYTES + 1), media_type="text/plain")
    )
    with pytest.raises(ResponseLimitError):
        await wolframalpha._get_answer("6*7", "APPID", context)


@pytest.mark.asyncio
async def test_simple_answer_handles_empty_and_long_results() -> None:
    context = _context()
    context.http_session = QueuedAiohttpSession(AiohttpResponse(b"   ", media_type="text/plain"))
    assert "未找到结果" in str(await wolframalpha._get_answer("x", "APPID", context))

    context.http_session = QueuedAiohttpSession(
        AiohttpResponse(b"x" * (wolframalpha.MAX_RESULT_TEXT_LENGTH + 1), media_type="text/plain"),
    )
    result = await wolframalpha._get_answer("x", "APPID", context)
    text   = result[0]["data"]["text"]
    assert text.endswith("…")
    assert len(text) < 3_000


@pytest.mark.asyncio
async def test_answer_runs_step_and_complete_queries_with_their_own_results() -> None:
    context = _context()
    context.http_session = session = QueuedAiohttpSession(
        AiohttpResponse(
            b"<queryresult><pod><plaintext>step result</plaintext></pod></queryresult>",
            media_type="application/xml",
        ),
        aiohttp_json_response(
            {"queryresult": {"pods": [{"subpods": [{"plaintext": "complete result"}]}]}},
            url="https://api.wolframalpha.com/test",
        ),
    )

    step = str(await wolframalpha._get_answer("x", "APPID", context, mode="step"))
    complete = str(await wolframalpha._get_answer("x", "APPID", context, mode="complete"))

    assert "步骤解答" in step and "step result" in step
    assert "计算结果" in complete and "complete result" in complete
    assert [call[1] for call in session.requests] == [wolframalpha.WA_QUERY_URL] * 2


@pytest.mark.asyncio
async def test_answer_rejects_missing_http_session() -> None:
    context              = _context()
    context.http_session = None
    assert "HTTP 会话未初始化" in str(await wolframalpha._get_answer("1+1", "APPID", context))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("exception", "marker", "event", "level"),
    [
        (HttpStatusError(429), "HTTP 429", "query.http_error", logging.WARNING),
        (TimeoutError(), "查询超时", "query.timeout", logging.WARNING),
        (aiohttp.ClientError("network"), "网络错误", "query.network_error", logging.WARNING),
        (ResponseFormatError("bad"), "格式异常", "query.response_invalid", logging.WARNING),
    ],
    ids=["http", "timeout", "network", "format"],
)
async def test_answer_maps_failures_to_stable_public_messages(
    monkeypatch,
    caplog,
    exception: Exception,
    marker: str,
    event: str,
    level: int,
) -> None:
    async def fail(*_args, **_kwargs):
        raise exception

    monkeypatch.setattr(wolframalpha, "aiohttp_request_bounded", fail)
    with caplog.at_level(logging.WARNING):
        result = await wolframalpha._get_answer("1+1", "APPID", _context())
    assert marker in result[0]["data"]["text"]
    assert logged_events(caplog, event)
    assert max(record.levelno for record in caplog.records) == level
    if detail := str(exception):
        assert detail not in result[0]["data"]["text"]


@pytest.mark.asyncio
async def test_step_query_extracts_only_first_twenty_nonempty_items() -> None:
    items = ["<plaintext>   </plaintext>"] + [
        f"<plaintext>item-{index}</plaintext>" for index in range(21)
    ]
    session = QueuedAiohttpSession(
        AiohttpResponse(
            f"<queryresult><pod>{''.join(items)}</pod></queryresult>".encode(),
            media_type="application/xml",
        ),
    )

    result = await wolframalpha._query_step("integrate x", "APPID", session)

    assert "item-0" in result and "item-19" in result
    assert "item-20" not in result
    assert session.requests[0][1] == wolframalpha.WA_QUERY_URL
    assert session.requests[0][2]["params"]["podstate"].startswith("Result__")


@pytest.mark.asyncio
async def test_step_query_returns_stable_empty_message() -> None:
    session = QueuedAiohttpSession(
        AiohttpResponse(b"<queryresult><pod /></queryresult>", media_type="application/xml"),
    )
    assert await wolframalpha._query_step("x", "APPID", session) == "未找到步骤解答"


@pytest.mark.asyncio
async def test_complete_query_collects_valid_subpods_and_skips_bad_items() -> None:
    payload = {
        "queryresult": {
            "pods": [
                None,
                {"subpods": None},
                {"subpods": [None, {"plaintext": 1}, {"plaintext": " 42 "}]},
                {"subpods": [{"plaintext": "second"}]},
            ]
        }
    }
    session = QueuedAiohttpSession(
        aiohttp_json_response(payload, url="https://api.wolframalpha.com/test")
    )

    result = await wolframalpha._query_complete("6*7", "APPID", session)

    assert result == "42\n\nsecond"
    request_params = session.requests[0][2]["params"]
    assert request_params["includepodid"] == "Result"
    assert request_params["output"] == "json"


@pytest.mark.asyncio
async def test_complete_query_stops_after_twenty_results() -> None:
    subpods = [{"plaintext": f"item-{index}"} for index in range(21)]
    session = QueuedAiohttpSession(
        aiohttp_json_response(
            {"queryresult": {"pods": [{"subpods": subpods}]}},
            url="https://api.wolframalpha.com/test",
        ),
    )

    result = await wolframalpha._query_complete("x", "APPID", session)

    assert "item-19" in result
    assert "item-20" not in result


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"queryresult": {}}, "结果解析失败"),
        ({"queryresult": {"pods": []}}, "未找到结果"),
        ({"queryresult": {"pods": [None, {"subpods": None}]}}, "未找到结果"),
    ],
)
async def test_complete_query_handles_missing_or_empty_structure(
    payload: object,
    expected: str,
) -> None:
    session = QueuedAiohttpSession(
        aiohttp_json_response(payload, url="https://api.wolframalpha.com/test")
    )
    assert await wolframalpha._query_complete("x", "APPID", session) == expected


@pytest.mark.asyncio
async def test_complete_query_rejects_non_object_root() -> None:
    session = QueuedAiohttpSession(
        aiohttp_json_response([], url="https://api.wolframalpha.com/test")
    )
    with pytest.raises(ResponseFormatError):
        await wolframalpha._query_complete("x", "APPID", session)


def _response_for_wolframalpha(body: bytes, media_type: str) -> BoundedHttpResponse:
    return BoundedHttpResponse(
        url           = "https://api.wolframalpha.com/test",
        status        = 200,
        body          = body,
        media_type    = media_type,
        charset       = "utf-8",
        headers       = {},
        wire_bytes    = len(body),
        decoded_bytes = len(body),
    )


@pytest.mark.parametrize("question", ["show the next step", "copy cp"])
@pytest.mark.asyncio
async def test_natural_step_and_cp_suffixes_remain_part_of_simple_question(
    question: str,
    monkeypatch: pytest.MonkeyPatch,
):
    captured: list[str] = []

    async def request(_session, _method, _url, **kwargs):
        captured.append(kwargs["request_kwargs"]["params"]["i"])
        return _response_for_wolframalpha(b"plain answer", "text/plain")

    monkeypatch.setattr(wolframalpha, "aiohttp_request_bounded", request)
    context = with_settings_reader(
        SimpleNamespace(
            secrets      = {"plugins": {"wolframalpha": {"appid": "appid"}}},
            http_session = object(),
        )
    )

    result = await wolframalpha.handle(
        PluginRequest(command="alpha", args=question, event={}), context
    )

    assert captured == [question]
    assert "plain answer" in str(result)
    assert "步骤解答" not in str(result)


@pytest.mark.asyncio
async def test_all_wolfram_modes_share_two_request_concurrency_limit(
    monkeypatch: pytest.MonkeyPatch,
):
    active = 0
    peak   = 0

    async def request(_session, _method, _url, **kwargs):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        mime_policy = kwargs["mime_policy"]
        if mime_policy is wolframalpha.XML_MIME_POLICY:
            return _response_for_wolframalpha(
                b"<queryresult><pod><plaintext>step</plaintext></pod></queryresult>",
                "application/xml",
            )
        if mime_policy is wolframalpha.JSON_MIME_POLICY:
            return _response_for_wolframalpha(
                b'{"queryresult":{"pods":[{"subpods":[{"plaintext":"complete"}]}]}}',
                "application/json",
            )
        return _response_for_wolframalpha(b"simple", "text/plain")

    monkeypatch.setattr(wolframalpha, "aiohttp_request_bounded", request)
    context = SimpleNamespace(http_session=object())
    tasks = []
    for index in range(4):
        tasks.extend(
            (
                wolframalpha._get_answer(f"simple-{index}", "appid", context),
                wolframalpha._query_step(f"step-{index}", "appid", context.http_session),
                wolframalpha._query_complete(
                    f"complete-{index}",
                    "appid",
                    context.http_session,
                ),
            )
        )

    await asyncio.gather(*tasks)

    assert peak == 2
    assert active == 0
