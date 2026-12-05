from __future__ import annotations

import asyncio
import hashlib
import socket
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import requests

from core.bounded_http import (
    BoundedHttpResponse,
    ResponseLimitError,
)
from core.delivery import load_pending
from core.message import PluginRequest
from plugins.earthquake import main as earthquake
from tests.helpers import app_test_support
from tests.helpers.app_test_support import app_with_plugin_commands, run_targeted_schedule
from tests.helpers.assertions import logged_events, public_error_reply, text_segments_text
from tests.helpers.http import bounded_json_response, mocked_aiohttp
from tests.helpers.payloads import image_bytes

temp_app_root = app_test_support.temp_app_root


EARTHQUAKE_TEXT = (
    '#地震快讯#<a href="/123">中国地震台网正式测定</a>'
    '：01月01日00:00在四川发生4.5级地震（ <a href="/location">震源深度10公里</a>）'
)


def weibo_card(
    post_id: str = "1234567890",
    *,
    magnitude: str        = "4.5",
    image_url: str | None = None,
) -> dict:
    """索引里的一张地震快讯卡片：``post_id`` 是微博 id，``magnitude`` 替换正文里的震级，
    给出 ``image_url`` 时带一张原图。"""

    raw_text = EARTHQUAKE_TEXT.replace("4.5", magnitude)
    mblog    = {"id": post_id, "text": raw_text}
    if image_url is not None:
        mblog["original_pic"] = image_url
    return {"mblog": mblog}


def _javascript_response(url: str, payload: bytes) -> BoundedHttpResponse:
    """已经完成有界读取的 ``text/javascript`` 响应（访客脚本）。"""

    return BoundedHttpResponse(
        url        = url,
        status     = 200,
        body       = payload,
        media_type = "text/javascript",
        charset    = "utf-8",
        headers    = {"Content-Type": "text/javascript"},
        wire_bytes = len(payload),
    )


class Weibo:
    """微博有界 HTTP 请求的替身：按 URL 返回访客脚本、配置和索引，并记录每次调用。"""

    def __init__(
        self,
        cards: list[dict] | None = None,
        *,
        error: BaseException | None         = None,
        visitor_error: BaseException | None = None,
        index_error: BaseException | None   = None,
        config_payload: object              = None,
    ) -> None:
        self.cards          = cards or []
        self.error          = error
        self.visitor_error  = visitor_error
        self.index_error    = index_error
        self.config_payload = (
            {"ok": 1, "data": {"login": False}} if config_payload is None else config_payload
        )
        self.calls: list[tuple[str, str, object, int, dict]] = []

    def __call__(self, method: str, url: str, **kwargs):
        self.calls.append((method, url, kwargs["session"], threading.get_ident(), kwargs))
        if self.error is not None:
            raise self.error
        if "genvisitor2" in url:
            if self.visitor_error is not None:
                raise self.visitor_error
            return _javascript_response(url, b"visitor_gray_callback({});")
        if url.endswith("/api/config"):
            return bounded_json_response(self.config_payload, url=url)
        if self.index_error is not None:
            raise self.index_error
        return bounded_json_response({"ok": 1, "data": {"cards": self.cards}}, url=url)

    @property
    def index_calls(self) -> list[tuple[str, str, object, int, dict]]:
        return [call for call in self.calls if call[1].endswith("/getIndex")]


def serve_weibo(monkeypatch: pytest.MonkeyPatch, *cards: dict, **failures: object) -> Weibo:
    """把插件的微博有界 HTTP 请求换成 ``Weibo``；``cards`` 是索引卡片，``failures`` 传给 ``Weibo``。"""

    weibo = Weibo(list(cards), **failures)
    monkeypatch.setattr(earthquake, "requests_request_bounded", weibo)
    return weibo


def _reported(caplog: pytest.LogCaptureFixture, event_name: str, component: str) -> int:
    """日志里某个组件的 ``event_name`` 事件条数：上游故障是 upstream.failed，意外错误是 public_error。"""

    return sum(
        1 for event in logged_events(caplog, event_name) if event.fields["component"] == component
    )


def _group_context(context, send_result: bool | None) -> None:
    context.default_groups = lambda: [123]
    context.send_action = AsyncMock(return_value=send_result)


@pytest.fixture(autouse=True)
def no_real_weibo(monkeypatch: pytest.MonkeyPatch) -> None:
    """默认不放行真实网络：需要微博响应的测试用 ``serve_weibo`` 覆盖。"""

    def refuse(method: str, url: str, **kwargs):
        del method, kwargs
        raise AssertionError(f"unexpected Weibo request: {url}")

    monkeypatch.setattr(earthquake, "requests_request_bounded", refuse)


@pytest.fixture
def closed_sessions(monkeypatch: pytest.MonkeyPatch) -> list[requests.Session]:
    """记录被关闭的 requests 会话（第三方类上的记录，会话本身仍是真实对象）。"""

    closed: list[requests.Session] = []
    real_close                     = requests.Session.close

    def close(self: requests.Session) -> None:
        closed.append(self)
        real_close(self)

    monkeypatch.setattr(requests.Session, "close", close)
    return closed


@pytest.fixture
def context(tmp_path: Path):
    return SimpleNamespace(
        data_dir       = tmp_path,
        state          = {},
        secrets        = {},
        request_id     = "earthquake-test",
        default_groups = lambda: [],
        send_action=AsyncMock(return_value=True),
    )


async def query(context, args="latest"):
    return await earthquake.handle(
        PluginRequest(command="earthquake", args=args, event={}), context
    )


@pytest.mark.asyncio
async def test_index_failure_closes_session_and_returns_stable_error(
    temp_app_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    closed_sessions: list[requests.Session],
) -> None:
    serve_weibo(
        monkeypatch,
        config_payload = {"ok": 1, "data": {}},
        index_error    = requests.RequestException("index unavailable"),
    )

    handler = AsyncMock(wraps=earthquake.handle)
    app = app_with_plugin_commands(temp_app_root, "earthquake", handler)
    try:
        response = await app.dispatcher.run_command_text(
            "/earthquake", user_id=42, group_id=None, request_id="earthquake-index"
        )
        text  = text_segments_text(response)
        reply = public_error_reply(text)
        assert reply["request_id"] == handler.await_args.args[1].request_id
        assert reply["type_name"] == "RequestException"
        assert "index unavailable" not in text
    finally:
        if handler.await_args is not None:
            await earthquake.shutdown(handler.await_args.args[1])
        await app.scheduler.shutdown_async()
    assert len(closed_sessions) == 1


def test_api_envelope_rejects_excess_cards() -> None:
    payload = {"ok": 1, "data": {"cards": [{}] * (earthquake._MAX_WEIBO_CARDS + 1)}}
    with pytest.raises(ResponseLimitError):
        earthquake._validate_api_envelope(payload, require_cards=True)


def test_card_expansion_applies_one_budget_to_nested_nodes() -> None:
    cards = [{"card_group": [{}] * earthquake._MAX_WEIBO_CARDS}]
    with pytest.raises(ResponseLimitError, match="nested"):
        earthquake._iter_mblogs(cards)


def test_state_file_size_is_bounded_before_json_decode(context) -> None:
    earthquake._save_since(context, "23")
    state_path = context.data_dir / "earthquake.json"
    state_path.write_bytes(b"0" * (earthquake.MAX_STATE_BYTES + 1))

    assert earthquake._load_since(context) == "23"
    quarantined = list(context.data_dir.glob("earthquake.json.corrupt-*"))
    assert len(quarantined) == 1
    assert quarantined[0].stat().st_size == earthquake.MAX_STATE_BYTES + 1


def test_state_symlink_is_quarantined_without_touching_target(context) -> None:
    earthquake._save_since(context, "29")
    state_path = context.data_dir / "earthquake.json"
    target     = context.data_dir / "external-state.json"
    target.write_text('{"since_id":"999"}', encoding="utf-8")
    state_path.unlink()
    try:
        state_path.symlink_to(target.name)
    except OSError as exc:
        pytest.skip(f"symlink creation is unavailable: {exc}")

    assert earthquake._load_since(context) == "29"
    assert target.read_text(encoding="utf-8") == '{"since_id":"999"}'
    assert not state_path.is_symlink()


def test_text_cleaning_removes_hidden_nodes_and_enforces_budget() -> None:
    raw = (
        "<script>secret</script><style>hidden</style>"
        "#地震快讯#<b>中国地震台网正式测定</b>\x00：发生4.0级地震"
    )
    cleaned = earthquake._extract_clean_text(raw)
    assert "secret" not in cleaned
    assert "hidden" not in cleaned
    assert "\x00" not in cleaned

    with pytest.raises(ResponseLimitError, match="raw text"):
        earthquake._extract_clean_text("1" * (earthquake.MAX_RAW_TEXT_CHARS + 1))


def test_prepared_card_keeps_text_but_drops_untrusted_figure_url() -> None:
    for figure_url in (
        "https://example.test/map.jpg",
        "https://[broken",
        "https://user@wx1.sinaimg.cn/map.jpg",
        "https://wx1.sinaimg.cn:444/map.jpg",
    ):
        prepared = earthquake._prepare_mblog(
            {
                "id"          : "42",
                "text"        : EARTHQUAKE_TEXT,
                "original_pic": figure_url,
            }
        )
        assert prepared is not None
        assert prepared.event_id == "42"
        assert prepared.figure_url is None


@pytest.mark.asyncio
async def test_manual_query_does_not_advance_cursor(
    context,
    monkeypatch: pytest.MonkeyPatch,
    closed_sessions: list[requests.Session],
) -> None:
    earthquake._save_since(context, "10")
    serve_weibo(monkeypatch, weibo_card("11"))

    result = await query(context)

    assert result
    assert earthquake._load_since(context) == "10"
    await earthquake.shutdown(context)
    assert len(closed_sessions) == 1


@pytest.mark.asyncio
async def test_scheduled_scan_keeps_scanning_after_low_magnitude(
    context,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    earthquake._save_since(context, "198")
    serve_weibo(
        monkeypatch,
        weibo_card("200", magnitude="3.5"),
        weibo_card("199", magnitude="5.0"),
        weibo_card("198"),
    )
    _group_context(context, send_result=False)

    await run_targeted_schedule(earthquake, earthquake.scheduled, context)

    sent = str(context.send_action.await_args.args[0])
    assert "5.0级地震" in sent
    assert "3.5级地震" not in sent
    # 有卡片要投递时，新游标只写在投递记录里，投递确认后才提交为活动游标。
    pending = load_pending(context.data_dir / "earthquake_delivery.json")
    assert pending is not None
    assert pending.commit == {"since_id": "200"}
    assert earthquake._load_since(context) == "198"


def test_feed_selection_scans_sorts_and_deduplicates_out_of_order_events() -> None:
    mblogs = [
        weibo_card("198", magnitude="5.0")["mblog"],
        weibo_card("202", magnitude="5.2")["mblog"],
        weibo_card("200", magnitude="5.0")["mblog"],
        weibo_card("202", magnitude="6.0")["mblog"],
        weibo_card("201", magnitude="5.1")["mblog"],
    ]

    scheduled = earthquake._select_earthquakes(mblogs, since_id="199", force=False)
    manual = earthquake._select_earthquakes(mblogs, since_id="199", force=True)

    assert scheduled.event_ids == ("200", "201", "202")
    assert scheduled.newest_seen_id == "202"
    assert len(scheduled.cards) == 3
    assert manual.event_ids == ("202",)


@pytest.mark.asyncio
async def test_scheduled_unknown_delivery_advances_cursor_without_retry(
    context,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    earthquake._save_since(context, "100")
    serve_weibo(monkeypatch, weibo_card("200", magnitude="5.0"))
    _group_context(context, send_result=None)

    await run_targeted_schedule(earthquake, earthquake.scheduled, context)

    assert earthquake._load_since(context) == "200"
    assert load_pending(context.data_dir / "earthquake_delivery.json") is None
    await run_targeted_schedule(earthquake, earthquake.scheduled, context)
    context.send_action.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("media_type", ["image/png", "image/jpeg", "text/plain"])
async def test_figure_transport_persistence_and_text_fallback(
    context, monkeypatch, caplog, media_type
):
    # 合成 DNS 与 HTTP 响应，实际运行公开主机校验、流式读取、图片解码和磁盘缓存。
    url = "https://wx1.sinaimg.cn/large/map.jpg"
    serve_weibo(monkeypatch, weibo_card("123", magnitude="5.0", image_url=url))
    dns = AsyncMock(return_value=[(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("8.8.8.8", 443))])
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", dns)
    data = image_bytes("PNG")
    with mocked_aiohttp() as http:
        http.get(url, body=data, content_type=media_type)
        result = await query(context)
    assert "5.0级地震" in result[0]["data"]["text"]
    headers = next(iter(http.requests.values()))[0].kwargs["headers"]
    assert headers["Referer"] == "https://m.weibo.cn/"
    assert not {"cookie", "authorization"} & {name.lower() for name in headers}
    files = list((context.data_dir / "EarthquakeFigures").glob("*.*"))
    if media_type == "image/png":
        assert result[1]["type"] == "image"
        (stored,) = files
        assert stored.name == hashlib.sha256(data).hexdigest() + ".png"
        assert stored.read_bytes() == data
    else:
        assert len(result) == 1 and not files
        assert _reported(caplog, "upstream.failed", "earthquake.download_image") == 1
    await earthquake.shutdown(context)


@pytest.mark.asyncio
async def test_scheduled_api_failure_is_not_broadcast_and_keeps_cursor(
    context,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _group_context(context, send_result=True)
    earthquake._save_since(context, "42")
    serve_weibo(monkeypatch, index_error=requests.RequestException("outage-canary"))

    result = await earthquake.scheduled(context)

    assert result == []
    context.send_action.assert_not_awaited()
    assert earthquake._load_since(context) == "42"
    assert _reported(caplog, "upstream.failed", "earthquake.scheduled") == 1


@pytest.mark.asyncio
async def test_scheduled_corrupt_cursor_fails_closed_without_raising(
    context,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    context.default_groups = lambda: [123]
    (context.data_dir / "earthquake.json").write_text("{broken", encoding="utf-8")
    weibo = serve_weibo(monkeypatch, weibo_card("200", magnitude="5.0"))

    result = await earthquake.scheduled(context)
    again  = await earthquake.scheduled(context)

    assert result == [] and again == []
    context.send_action.assert_not_awaited()
    assert weibo.calls == []
    assert _reported(caplog, "public_error", "earthquake.scheduled") >= 1


@pytest.mark.asyncio
async def test_handle_routes_help_latest_and_default(
    context,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 低于推送门槛的快讯：只有手动查询（不限震级）才会返回它。
    weibo = serve_weibo(monkeypatch, weibo_card("7", magnitude="3.5"))

    help_result = await query(context, "help")
    assert "地震快讯" in str(help_result)
    assert weibo.calls == []

    latest  = await query(context)
    default = await query(context, "")

    assert "3.5级地震" in str(latest)
    assert "3.5级地震" in str(default)
    assert len(weibo.index_calls) == 2
    assert not (context.data_dir / "earthquake.json").exists()
    await earthquake.shutdown(context)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "args,expected",
    [
        ("unknown", "未知子命令"),
        ("latest extra", "用法"),
        ('"unterminated', "引号"),
        ("latest\n", "控制字符"),
    ],
)
async def test_handle_rejects_invalid_commands_without_fetching(
    context,
    monkeypatch: pytest.MonkeyPatch,
    args: str,
    expected: str,
) -> None:
    weibo = serve_weibo(monkeypatch, weibo_card())

    result = await query(context, args)

    assert expected in text_segments_text(result)
    assert weibo.calls == []


@pytest.mark.asyncio
async def test_earthquake_partial_fanout_retries_only_unacknowledged_group(
    context,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context.default_groups = lambda: [303, 404]
    earthquake._save_since(context, "100")
    weibo = serve_weibo(monkeypatch, weibo_card("200", magnitude="5.0"))
    context.send_action = AsyncMock(side_effect=[True, False])

    await run_targeted_schedule(earthquake, earthquake.scheduled, context)

    pending = load_pending(tmp_path / "earthquake_delivery.json")
    assert pending is not None
    assert pending.delivered == {"group:303"}
    assert earthquake._load_since(context) == "100"

    context.send_action = AsyncMock(return_value=True)
    await run_targeted_schedule(earthquake, earthquake.scheduled, context)
    await earthquake.shutdown(context)

    assert [call[1] for call in weibo.index_calls] == ["https://m.weibo.cn/api/container/getIndex"]
    assert context.send_action.await_count == 1
    assert context.send_action.await_args.args[0]["params"]["group_id"] == 404
    assert earthquake._load_since(context) == "200"
    assert load_pending(tmp_path / "earthquake_delivery.json") is None
