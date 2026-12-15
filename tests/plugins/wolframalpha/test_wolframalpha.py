"""验证 Wolfram|Alpha 插件的命令、配置、解析和网络边界。"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import aiohttp
import pytest

from core.runtime.context import PluginContext
from core.sdk.message import PluginRequest
from core.shared.bounded_http import (
    BoundedHttpResponse,
    HttpStatusError,
    ResponseFormatError,
    ResponseLimitError,
)
from plugins.wolframalpha import main as wolframalpha
from tests.helpers.assertions import logged_events
from tests.helpers.http import (
    AiohttpResponse,
    QueuedAiohttpSession,
    aiohttp_json_response,
    json_session,
)
from tests.helpers.plugin_manager_test_support import shipped_commands
from tests.helpers.settings_snapshot import plugin_test_context


def _context(root: Path, appid: object = "TEST-APPID") -> PluginContext:
    """构造插件实际需要的最小上下文。"""

    return plugin_test_context(
        root,
        "wolframalpha",
        secrets             = {"plugins": {"wolframalpha": {"appid": appid}}},
        http_session        = object(),
        get_command_catalog = lambda: tuple(
            spec.catalog for spec in shipped_commands("wolframalpha", wolframalpha.handle)
        ),
    )


async def test_handle_help_and_validation_errors(tmp_path):
    context = _context(tmp_path)
    assert "Wolfram|Alpha" in str(
        await wolframalpha.handle(PluginRequest(command="alpha"), context)
    )
    assert "Wolfram|Alpha" in str(
        await wolframalpha.handle(PluginRequest(command="alpha", args="--help"), context)
    )
    assert "不接受额外参数" in str(
        await wolframalpha.handle(PluginRequest(command="alpha", args="--help extra"), context)
    )
    assert "不支持的选项" in str(
        await wolframalpha.handle(PluginRequest(command="alpha", args="--z=1 --a=2 1+1"), context)
    )
    assert "mode 仅支持" in str(
        await wolframalpha.handle(
            PluginRequest(command="alpha", args="--mode=invalid 1+1"), context
        )
    )
    assert "请输入问题" in str(
        await wolframalpha.handle(PluginRequest(command="alpha", args="--mode=step"), context)
    )
    assert "查询过长" in str(
        await wolframalpha.handle(
            PluginRequest(command="alpha", args="x" * (wolframalpha.MAX_QUERY_LENGTH + 1)), context
        )
    )
    assert "未配置有效 appid" in str(
        await wolframalpha.handle(
            PluginRequest(command="alpha", args="1+1"), _context(tmp_path, "")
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
    tmp_path, args: str, question: str, mode: str
):
    context              = _context(tmp_path)
    session              = QueuedAiohttpSession(_answer_response(mode))
    context.http_session = session

    assert "ok" in str(
        await wolframalpha.handle(PluginRequest(command="alpha", args=args), context)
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


async def _ask(tmp_path, session, args):
    context              = _context(tmp_path, "APPID")
    context.http_session = session
    return await wolframalpha.handle(PluginRequest(command="alpha", args=args), context)


async def test_simple_answer_uses_fixed_get_query_timeout_and_limits(tmp_path):
    session = QueuedAiohttpSession(AiohttpResponse(b"42", media_type="text/plain"))
    result = await _ask(tmp_path, session, "6*7")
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
        await _ask(tmp_path, session, "6*7")


async def test_answer_runs_step_and_complete_queries_with_their_own_results(tmp_path):
    session = QueuedAiohttpSession(
        AiohttpResponse(
            b"<queryresult><pod><plaintext>step result</plaintext></pod></queryresult>",
            media_type="application/xml",
        ),
        aiohttp_json_response(
            {"queryresult": {"pods": [{"subpods": [{"plaintext": "complete result"}]}]}},
            url="https://api.wolframalpha.com/test",
        ),
    )

    step     = str(await _ask(tmp_path, session, "--mode=step x"))
    complete = str(await _ask(tmp_path, session, "--mode=complete x"))

    assert "步骤解答" in step and "step result" in step
    assert "计算结果" in complete and "complete result" in complete
    assert [call[1] for call in session.requests] == [wolframalpha.WA_QUERY_URL] * 2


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
    tmp_path, monkeypatch, caplog, exception: Exception, marker: str, event: str, level: int
):
    async def fail(*_args, **_kwargs):
        raise exception

    monkeypatch.setattr(wolframalpha, "aiohttp_request_bounded", fail)
    with caplog.at_level(logging.WARNING):
        result = await _ask(tmp_path, object(), "1+1")
    assert marker in result[0]["data"]["text"]
    assert logged_events(caplog, event)
    assert max(record.levelno for record in caplog.records) == level
    if detail := str(exception):
        assert detail not in result[0]["data"]["text"]


async def test_step_query_extracts_only_first_twenty_nonempty_items(tmp_path):
    items = ["<plaintext>   </plaintext>"] + [
        f"<plaintext>item-{index}</plaintext>" for index in range(21)
    ]
    session = QueuedAiohttpSession(
        AiohttpResponse(
            f"<queryresult><pod>{''.join(items)}</pod></queryresult>".encode(),
            media_type="application/xml",
        )
    )

    result = (await _ask(tmp_path, session, "--mode=step integrate x"))[0]["data"]["text"]

    assert "item-0" in result and "item-19" in result
    assert "item-20" not in result
    assert session.requests[0][1] == wolframalpha.WA_QUERY_URL
    assert session.requests[0][2]["params"]["podstate"].startswith("Result__")


async def test_complete_query_collects_valid_subpods_and_skips_bad_items(tmp_path):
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
    session = json_session(payload, url="https://api.wolframalpha.com/test")

    result = (await _ask(tmp_path, session, "--mode=cp 6*7"))[0]["data"]["text"]

    assert result.endswith("42\n\nsecond")
    request_params = session.requests[0][2]["params"]
    assert request_params["includepodid"] == "Result"
    assert request_params["output"] == "json"


async def test_complete_query_rejects_non_object_root(tmp_path):
    session = json_session([], url="https://api.wolframalpha.com/test")
    assert "格式异常" in str(await _ask(tmp_path, session, "--mode=cp x"))


def _response_for_wolframalpha(body: bytes, media_type: str) -> BoundedHttpResponse:
    return BoundedHttpResponse(
        url        = "https://api.wolframalpha.com/test",
        status     = 200,
        body       = body,
        media_type = media_type,
        charset    = "utf-8",
        headers    = {},
    )


@pytest.mark.parametrize("question", ["show the next step", "copy cp"])
async def test_natural_step_and_cp_suffixes_remain_part_of_simple_question(
    question: str, monkeypatch, tmp_path
):
    captured: list[str] = []

    async def request(_session, _method, _url, **kwargs):
        captured.append(kwargs["request_kwargs"]["params"]["i"])
        return _response_for_wolframalpha(b"plain answer", "text/plain")

    monkeypatch.setattr(wolframalpha, "aiohttp_request_bounded", request)
    context = plugin_test_context(
        tmp_path,
        "wolframalpha",
        secrets      = {"plugins": {"wolframalpha": {"appid": "appid"}}},
        http_session = object(),
    )

    result = await wolframalpha.handle(PluginRequest(command="alpha", args=question), context)

    assert captured == [question]
    assert "plain answer" in str(result)
    assert "步骤解答" not in str(result)


async def test_all_wolfram_modes_share_two_request_concurrency_limit(tmp_path, monkeypatch):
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
    await asyncio.gather(
        *(
            _ask(tmp_path, object(), f"--mode={mode} question-{index}")
            for index in range(4)
            for mode in ("simple", "step", "complete")
        )
    )
    assert peak == 2
    assert active == 0
