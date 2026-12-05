"""测试 ADnMB 论坛插件"""

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import pytest

from core.bounded_http import BoundedHttpResponse
from core.message import PluginRequest
from core.router import resolve_catalog_invocation
from core.safe_http import SafeHttpResponse
from plugins.adnmb import adapi
from plugins.adnmb import adapi as adnmb_adapi
from plugins.adnmb import main as adnmb_main
from plugins.adnmb.adapi import MAX_FORUM_CACHE_ENTRIES, AdnmbClient
from tests.helpers.assertions import text_segments_text
from tests.helpers.command_catalog_test_support import shipped_commands
from tests.helpers.http import AiohttpResponse, QueuedAiohttpSession, aiohttp_json_response
from tests.helpers.payloads import image_bytes
from tests.helpers.settings_snapshot import with_settings_reader

ADNMB_ROOT = shipped_commands("adnmb", adnmb_main.handle)[0].catalog


@pytest.mark.asyncio
async def test_adnmb_image_download_is_bounded_validated_and_hashed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body  = image_bytes()
    fetch = AsyncMock(
        return_value=SafeHttpResponse(
            url     = "https://image.nmb.best/image/a.png",
            status  = 200,
            body    = body,
            charset = None,
            headers = {"Content-Type": "image/png"},
        )
    )
    monkeypatch.setattr(adnmb_adapi, "fetch_public_bytes", fetch)
    client = AdnmbClient(object(), tmp_path, uuid="uuid")

    result = await client.download_image("folder/a.png")

    assert result is not None
    assert result.name != "a.png"
    assert result.read_bytes() == body
    assert fetch.await_args.kwargs["max_bytes"] == adnmb_adapi.MAX_IMAGE_BYTES


@pytest.mark.asyncio
async def test_format_posts_limits_concurrent_image_downloads(tmp_path: Path) -> None:
    posts = [
        adnmb_adapi.Post(
            id      = str(index),
            time    = "",
            user_id = "",
            content = f"post-{index}",
            img     = f"{index}.jpg",
        )
        for index in range(5)
    ]
    active  = 0
    maximum = 0

    class _Client:
        async def download_image(self, _image_path: str) -> Path:
            nonlocal active, maximum
            active += 1
            maximum = max(maximum, active)
            await asyncio.sleep(0)
            active -= 1
            return tmp_path / _image_path

    result = await adnmb_main.format_posts(posts, _Client())

    assert maximum <= 3
    assert sum(segment["type"] == "image" for segment in result) == 5


@pytest.mark.asyncio
async def test_feed_mutation_result_uses_shared_external_text_boundary(
    tmp_path: Path,
) -> None:
    session = QueuedAiohttpSession(aiohttp_json_response("\x1b[31m完成\x1b[0m\x00" + "长" * 1_000))
    client = AdnmbClient(session=session, cache_dir=tmp_path, uuid="uuid")

    result = await client.add_feed("123")

    assert "\x1b" not in result and "\x00" not in result
    assert result.endswith("…")
    assert len(result) <= adnmb_adapi.MAX_EXTERNAL_RESULT_CHARS
    assert len(result.encode("utf-8")) <= adnmb_adapi.MAX_EXTERNAL_RESULT_CHARS * 4


class _AdnmbTestContext:
    def __init__(self, plugin_dir: Path):
        self.plugin_dir   = plugin_dir
        self.http_session = object()
        self.state        = {}
        self.secrets      = {"plugins": {"adnmb": {"uuid": "uuid-1"}}}

    def get_command_catalog(self):
        return (ADNMB_ROOT,)


def _session_context(tmp_path: Path, *responses) -> tuple[_AdnmbTestContext, QueuedAiohttpSession]:
    """带命令目录和排好响应的 HTTP 会话的插件上下文。"""

    session              = QueuedAiohttpSession(*responses)
    context              = with_settings_reader(_AdnmbTestContext(tmp_path))
    context.data_dir     = tmp_path
    context.http_session = session
    return context, session


@pytest.mark.asyncio
async def test_feed_uses_a_distinct_subscription_for_each_user_and_seed(tmp_path):
    context, session = _session_context(tmp_path, *(aiohttp_json_response([]) for _ in range(4)))
    for seed, user_id in (("uuid-1", 1001), ("uuid-1", 1001), ("uuid-2", 1001), ("uuid-2", 1002)):
        context.secrets["plugins"]["adnmb"]["uuid"] = seed
        request = PluginRequest(command="adnmb", args="feed list", event={"user_id": user_id})
        await adnmb_main.handle(request, context)

    first, repeated, rotated, other = (call[2]["params"]["uuid"] for call in session.requests)
    assert first == repeated
    assert len({first, rotated, other}) == 3
    assert {first, rotated, other}.isdisjoint({"uuid-1", "uuid-2"})


@pytest.mark.asyncio
async def test_feed_subcommands_list_add_and_delete_on_the_node_core_resolved(tmp_path):
    """订阅的查看、添加和删除各是 Core 解析到的节点，性质标的就是它实际做的事。"""

    context, session = _session_context(
        tmp_path,
        aiohttp_json_response("订阅成功"),
        aiohttp_json_response([{"id": 12345678, "content": "订阅的串"}]),
        aiohttp_json_response("取消订阅成功"),
        aiohttp_json_response([]),
    )
    calls = [
        ("feed add 12345678", "write", "/Api/addFeed", "订阅结果: 订阅成功"),
        ("订阅 列表 -p 2", "read", "/Api/feed", "订阅的串"),
        ("feed 删除 12345678", "delete", "/Api/delFeed", "取消订阅结果: 取消订阅成功"),
        # 根命令的浏览选项顺序随意，只读
        ("-p 2 --timeline", "read", "/Api/timeline", "暂无内容"),
    ]
    for args, effect, endpoint, reply in calls:
        assert resolve_catalog_invocation(ADNMB_ROOT, args).node.effect == effect, args
        result = await adnmb_main.handle(
            PluginRequest(command="adnmb", args=args, event={"user_id": 1001}), context
        )
        assert reply in text_segments_text(result), args
        assert session.requests[-1][1].endswith(endpoint), args

    params = [request[2]["params"] for request in session.requests]
    assert [params[0]["tid"], params[1]["page"], params[2]["tid"], params[3]["page"]] == [
        "12345678",
        2,
        "12345678",
        2,
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "args",
    [
        # 引号或 -- 让 Core 停在根命令或 feed 组上，处理器不进 add、del
        '"feed" add 12345678',
        "-- feed add 12345678",
        'feed "add" 12345678',
        "feed -- del 12345678",
        "订阅 'del' 12345678",
        "feed 12345678",
    ],
)
async def test_unresolved_feed_operation_returns_usage_without_sending(tmp_path, args):
    context, session = _session_context(tmp_path)

    node = resolve_catalog_invocation(ADNMB_ROOT, args).node
    assert node.code in {"adnmb.adnmb", "adnmb.adnmb.feed"} and node.effect == "read"
    result = await adnmb_main.handle(
        PluginRequest(command="adnmb", args=args, event={"user_id": 1001}), context
    )

    assert "用法" in result[0]["data"]["text"]
    assert session.requests == []
    assert "adnmb_runtime" not in context.state


def test_adnmb_models_normalize_fields_and_ignore_malformed_replies():
    post   = adnmb_adapi.Post.from_json({"id": 1, "now": 2, "user_hash": 3, "content": None})
    thread = adnmb_adapi.Thread.from_json(
        {
            "id"     : "10",
            "content": "main",
            "Replies": [
                None,
                "bad",
                {"id": "9999999", "content": "special"},
                {"id": 11, "content": "reply"},
            ],
        }
    )

    assert (post.id, post.time, post.user_id, post.content) == ("1", "2", "3", "")
    assert [reply.id for reply in thread.replies] == ["11"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ("-m", "请指定板块名称"),
        ("--showforum", "请指定板块名称"),
        ("-c", "请指定串号"),
        ("--chuan", "请指定串号"),
        ("-r", "请指定回复号"),
        ("-p", "请指定页码"),
        ("feed add", "请指定要订阅的串号"),
        ("feed del", "请指定要取消订阅的串号"),
        ("feed add abc", "串号是正整数"),
        ("feed list -p", "请指定页码"),
    ],
)
async def test_adnmb_value_options_reject_missing_values_before_side_effects(
    tmp_path: Path,
    args: str,
    expected: str,
):
    context          = _AdnmbTestContext(tmp_path)
    context.data_dir = tmp_path

    result = await adnmb_main.handle(
        PluginRequest(command="adnmb", args=args, event={"user_id": 1001}), context
    )

    assert expected in result[0]["data"]["text"]
    assert "adnmb_runtime" not in context.state
    assert not (tmp_path / "images").exists()


@pytest.mark.asyncio
async def test_adnmb_list_endpoints_ignore_malformed_payload_items(tmp_path):
    session = QueuedAiohttpSession(
        aiohttp_json_response([None, "bad", {"id": 1}]),
        aiohttp_json_response([{"forums": [{"name": "综合版", "id": 1}]}]),
        aiohttp_json_response({"not": "a list"}),
        aiohttp_json_response([None, {"id": 2}]),
    )
    client = AdnmbClient(session=session, cache_dir=tmp_path, uuid="uuid")

    assert [thread.main_post.id for thread in await client.get_timeline()] == ["1"]
    assert await client.get_forum("综合版") == []
    assert [post.id for post in await client.get_feed()] == ["2"]


@pytest.mark.asyncio
async def test_adnmb_client_get_passes_timeout(tmp_path):
    captured = {}

    class _Content:
        async def iter_chunked(self, _size):
            yield b"{}"

    class _Response:
        status                            = 200
        url                               = "https://www.nmbxd1.com/Api/getForumList"
        headers: ClassVar[dict[str, str]] = {"Content-Type": "application/json"}
        content_length                    = None
        content                           = _Content()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        def close(self):
            pass

    class _Session:
        def request(self, _method, _url, **kwargs):
            captured.update(kwargs)
            return _Response()

    client = AdnmbClient(session=_Session(), cache_dir=tmp_path, uuid="uuid")
    await client._get("forum_list")

    assert captured["timeout"] is not None
    assert captured["allow_redirects"] is False
    assert captured["auto_decompress"] is False


def test_adnmb_malformed_html_is_bounded():
    from plugins.adnmb.adapi import Post

    start = time.monotonic()
    post  = Post.from_json({"content": "<" * 500000})
    assert len(post.content) == 65536
    assert time.monotonic() - start < 1
    assert Post.from_json({"content": "a<b>c</b>"}).content == "ac"


class _SharedSession:
    def __init__(self) -> None:
        self.close_calls = 0

    def close(self) -> None:
        self.close_calls += 1


def _adnmb_context(tmp_path: Path) -> SimpleNamespace:
    return with_settings_reader(
        SimpleNamespace(
            current_user_id = None,
            http_session    = _SharedSession(),
            secrets         = {"plugins": {"adnmb": {"uuid": "shared"}}},
            state           = {},
            data_dir        = tmp_path / "data",
        )
    )


@pytest.mark.asyncio
async def test_adnmb_client_registry_evicts_lru_and_shutdown_closes_wrappers_only(tmp_path):
    context   = _adnmb_context(tmp_path)
    cache_dir = context.data_dir / "images"
    limit     = adnmb_main.MAX_CACHED_CLIENTS

    clients = [
        adnmb_main._get_client(context, cache_dir, user_id=str(index)) for index in range(limit + 1)
    ]

    assert clients[0].closed is True
    assert all(not client.closed for client in clients[1:])
    assert len(context.state["adnmb_runtime"]["clients"]) == limit

    await adnmb_main.shutdown(context)

    assert all(client.closed for client in clients)
    assert context.http_session.close_calls == 0
    assert "adnmb_runtime" not in context.state


def test_adnmb_client_registry_expires_idle_entries(monkeypatch, tmp_path):
    clock = [1000.0]
    monkeypatch.setattr(adnmb_main, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    context   = _adnmb_context(tmp_path)
    cache_dir = context.data_dir / "images"

    first = adnmb_main._get_client(context, cache_dir, user_id="1")
    registry = context.state["adnmb_runtime"]["clients"]
    clock[0] += adnmb_main.CLIENT_IDLE_TTL_SECONDS
    second = adnmb_main._get_client(context, cache_dir, user_id="2")

    assert first.closed is True
    assert second.closed is False
    assert tuple(registry) == ("client:2",)


@pytest.mark.asyncio
async def test_adnmb_forum_cache_has_ttl_capacity_and_copy_boundary(monkeypatch, tmp_path):
    client = AdnmbClient(session=object(), cache_dir=tmp_path, uuid="uuid")
    calls  = 0
    clock  = [5000.0]
    forums = [
        {"name": f"forum-{index}", "id": index} for index in range(MAX_FORUM_CACHE_ENTRIES + 5)
    ]
    body = json.dumps([{"forums": forums}]).encode()

    async def fake_request(_session, _method, url, **_kwargs):
        nonlocal calls
        calls += 1
        return BoundedHttpResponse(
            url           = url,
            status        = 200,
            body          = body,
            media_type    = "application/json",
            charset       = "utf-8",
            headers       = {"Content-Type": "application/json"},
            wire_bytes    = len(body),
            decoded_bytes = len(body),
        )

    monkeypatch.setattr(adapi, "aiohttp_request_bounded", fake_request)
    monkeypatch.setattr(
        adapi,
        "time",
        SimpleNamespace(monotonic=lambda: clock[0], time=time.time),
    )

    first            = await client.get_forum_list()
    first["mutated"] = "outside"
    cached           = await client.get_forum_list()
    assert calls == 1
    assert len(cached) == MAX_FORUM_CACHE_ENTRIES
    assert "mutated" not in cached

    clock[0] += adapi.FORUM_CACHE_TTL_SECONDS
    await client.get_forum_list()
    assert calls == 2


@pytest.mark.asyncio
async def test_adnmb_get_uses_bounded_json_stream(tmp_path: Path) -> None:
    response = AiohttpResponse(
        '[{"forums":[{"name":"综合版1","id":"4"}]}]'.encode(),
        url        = "https://www.nmbxd1.com/Api/getForumList",
        media_type = "application/json",
    )
    session = QueuedAiohttpSession(response)
    client = AdnmbClient(session=session, cache_dir=tmp_path, uuid="uuid")

    result = await client.get_forum_list()

    assert result == {"综合版1": "4"}
    assert session.requests[0][0] == "GET"
    assert session.requests[0][2]["allow_redirects"] is False
    assert session.requests[0][2]["auto_decompress"] is False


@pytest.mark.asyncio
async def test_adnmb_image_fetch_is_restricted_to_https_cdn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    async def fake_fetch(url: str, **kwargs):
        captured["url"] = url
        captured.update(kwargs)
        return None

    monkeypatch.setattr(adapi, "fetch_public_bytes", fake_fetch)
    client = AdnmbClient(session=object(), cache_dir=tmp_path, uuid="uuid")

    assert await client.download_image("2026-07/test.jpg") is None
    assert urlsplit(captured["url"]).path == "/image/2026-07/test.jpg"
    assert captured["allowed_hosts"] == {urlsplit(captured["url"]).hostname}
    assert captured["allowed_schemes"] == {"https"}
