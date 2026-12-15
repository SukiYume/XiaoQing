"""测试 ADnMB 论坛插件"""

import asyncio
import time
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import pytest

from core.runtime.context import PluginContext
from core.sdk.message import PluginRequest
from core.sdk.router import resolve_catalog_invocation
from core.shared.bounded_http import BoundedHttpResponse
from plugins.adnmb import adapi as adnmb_adapi
from plugins.adnmb import main as adnmb_main
from plugins.adnmb.adapi import AdnmbClient
from tests.helpers.assertions import text_segments_text
from tests.helpers.http import (
    AiohttpResponse,
    QueuedAiohttpSession,
    aiohttp_json_response,
    image_bytes,
)
from tests.helpers.plugin_manager_test_support import shipped_commands
from tests.helpers.settings_snapshot import plugin_test_context

ADNMB_ROOT = shipped_commands("adnmb", adnmb_main.handle)[0].catalog


async def test_adnmb_image_download_is_bounded_validated_and_hashed(tmp_path, monkeypatch):
    body  = image_bytes()
    fetch = AsyncMock(
        return_value=BoundedHttpResponse(
            url        = "https://image.nmb.best/image/a.png",
            status     = 200,
            body       = body,
            charset    = None,
            headers    = {"Content-Type": "image/png"},
            media_type = "image/png",
        )
    )
    monkeypatch.setattr(adnmb_adapi, "fetch_public_bytes", fetch)
    client = AdnmbClient(object(), tmp_path, adnmb_adapi.ForumCache())

    result = await client.download_image("folder/a.png")

    assert result is not None
    assert result.name != "a.png"
    assert result.read_bytes() == body
    assert fetch.await_args.kwargs["max_bytes"] == adnmb_adapi.MAX_IMAGE_BYTES


async def test_format_posts_limits_concurrent_image_downloads(tmp_path):
    posts = [
        adnmb_adapi.Post(
            id=str(index), time="", user_id="", content=f"post-{index}", img=f"{index}.jpg"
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


def _context(tmp_path: Path, http_session: object = None) -> PluginContext:
    """插件目录和数据目录都在 ``tmp_path``、订阅用的 uuid 是 ``uuid-1`` 的上下文。"""

    return plugin_test_context(
        tmp_path,
        "adnmb",
        plugin_dir          = tmp_path,
        data_dir            = tmp_path,
        http_session        = object() if http_session is None else http_session,
        secrets             = {"plugins": {"adnmb": {"uuid": "uuid-1"}}},
        get_command_catalog = lambda: (ADNMB_ROOT,),
    )


def _session_context(tmp_path: Path, *responses) -> tuple[PluginContext, QueuedAiohttpSession]:
    """带命令目录和排好响应的 HTTP 会话的插件上下文。"""

    session = QueuedAiohttpSession(*responses)
    return _context(tmp_path, session), session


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


def test_adnmb_models_normalize_fields_and_ignore_malformed_replies():
    post  = adnmb_adapi.Post.from_json({"id": 1, "now": 2, "user_hash": 3, "content": None})
    posts = adnmb_adapi.thread_posts(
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
    assert [item.id for item in posts] == ["10", "11"]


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
    tmp_path, args: str, expected: str
):
    context = _context(tmp_path)

    result = await adnmb_main.handle(
        PluginRequest(command="adnmb", args=args, event={"user_id": 1001}), context
    )

    assert expected in result[0]["data"]["text"]
    assert not (tmp_path / "images").exists()


def test_adnmb_malformed_html_is_bounded():
    start = time.monotonic()
    post  = adnmb_adapi.Post.from_json({"content": "<" * 500000})
    assert len(post.content) == 65536
    assert time.monotonic() - start < 1
    assert adnmb_adapi.Post.from_json({"content": "a<b>c</b>"}).content == "ac"


async def test_forum_list_is_fetched_once_an_hour_for_everyone(tmp_path):
    forums = [{"forums": [{"name": "综合版1", "id": "4"}]}]
    context, session = _session_context(tmp_path, aiohttp_json_response(forums))

    for user_id in (1001, 1002):
        request = PluginRequest(command="adnmb", args="-f", event={"user_id": user_id})
        reply = await adnmb_main.handle(request, context)
        assert "综合版1 (ID: 4)" in text_segments_text(reply)
    assert len(session.requests) == 1


async def test_adnmb_get_uses_bounded_json_stream(tmp_path):
    response = AiohttpResponse(
        '[{"forums":[{"name":"综合版1","id":"4"}]}]'.encode(),
        url        = "https://www.nmbxd1.com/Api/getForumList",
        media_type = "application/json",
    )
    session = QueuedAiohttpSession(response)
    client  = AdnmbClient(session, tmp_path, adnmb_adapi.ForumCache())

    result = await client.get_forum_list()

    assert result == {"综合版1": "4"}
    assert session.requests[0][0] == "GET"
    assert session.requests[0][2]["allow_redirects"] is False
    assert session.requests[0][2]["auto_decompress"] is False


async def test_adnmb_image_fetch_is_restricted_to_https_cdn(tmp_path, monkeypatch):
    captured: dict[str, Any] = {}

    async def fake_fetch(url: str, **kwargs):
        captured["url"] = url
        captured.update(kwargs)
        return None

    monkeypatch.setattr(adnmb_adapi, "fetch_public_bytes", fake_fetch)
    client = AdnmbClient(object(), tmp_path, adnmb_adapi.ForumCache())

    assert await client.download_image("2026-07/test.jpg") is None
    assert urlsplit(captured["url"]).path == "/image/2026-07/test.jpg"
    assert captured["allowed_hosts"] == {urlsplit(captured["url"]).hostname}
    assert captured["allowed_schemes"] == {"https"}
