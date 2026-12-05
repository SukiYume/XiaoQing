"""观测站用的作息、日期和只读数据边界。"""

import json
import socket
from datetime import date, datetime
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from aiohttp import ClientConnectorError, ClientSession
from aiohttp.test_utils import TestClient, TestServer
from PIL import Image

from plugins.xiaoqing_life.travel import publish
from plugins.xiaoqing_life.website import archive, create_app, live_status
from tests.helpers.settings_snapshot import settings_snapshot

ZONE = ZoneInfo("Asia/Shanghai")


@pytest.mark.asyncio
async def test_plugin_owns_web_listener_and_recovers_after_port_conflict(tmp_path):
    from plugins.xiaoqing_life import main as life

    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        port   = occupied.getsockname()[1]
        config = {"timezone": "UTC", "plugins": {"xiaoqing_life": {"web_port": port}}}
        (tmp_path / "config").mkdir()
        (tmp_path / "config/config.json").write_text(json.dumps(config))
        ctx = SimpleNamespace(
            runtime_root = tmp_path,
            data_dir     = tmp_path / "data/xiaoqing_life",
            state        = {},
            get_settings_snapshot=lambda: settings_snapshot(config=config),
        )
        await life.init(ctx)
        assert life.get_runtime(ctx).web_runner is None

    url = f"http://127.0.0.1:{port}/api/live"
    async with ClientSession() as client:
        for _ in range(2):
            try:
                await life.init(ctx)
                await life.init(ctx)
                async with client.get(url) as response:
                    assert response.status == 200 and (await response.json())["zone"] == "UTC"
                async with client.get(f"http://127.0.0.1:{port}/api/archive") as response:
                    assert response.status == 200
            finally:
                await life.shutdown(ctx)
            with pytest.raises(ClientConnectorError):
                await client.get(url)


def test_live_session_expires_and_keeps_query_private(tmp_path: Path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config/config.json").write_text(
        '{"plugins":{"xiaoqing_life":{"enabled":true}}}', encoding="utf8"
    )
    directory = tmp_path / "data/xiaoqing_life"
    directory.mkdir(parents=True)
    moment = datetime(2026, 11, 13, 20, tzinfo=ZONE)
    at      = moment.timestamp()
    current = {"start": at, "end": at + 60, "choice": "interest_dive", "query": "private-query"}
    (directory / "state.json").write_text(json.dumps({"current": current}), encoding="utf8")
    live = live_status(tmp_path, moment)
    assert (live["scene"], live["source"]) == ("desk", "生活记录")
    assert "private-query" not in str(live)
    assert live_status(tmp_path, datetime.fromtimestamp(at + 60, ZONE))["scene"] == "club"


def test_archive_filters_future_and_private_fields_and_reads_backup_without_writing(tmp_path):
    directory = tmp_path / "data/xiaoqing_life"
    directory.mkdir(parents=True)
    now = datetime(2026, 11, 16, 2, tzinfo=ZONE)
    at      = now.timestamp()
    episode = {"title": "观测笔记", "at": at, "share": True, "chat_topic": "private-topic"}
    # 研究时为小课题读到的（带 thread_id）是小课题的材料，不进足迹
    research = {**episode, "title": "查资料读到的", "thread_id": "t1"}
    rows     = [episode, {**episode, "at": at + 1}, {**episode, "share": False}, research]
    (directory / "episodes.json").write_text(json.dumps(rows), encoding="utf8")
    (directory / "journal.json").write_bytes(b"broken")
    (directory / "journal.json.bak").write_text(
        json.dumps([{"kind": "weekly", "at": at, "week": "2026-W46", "text": "周末整理"}]),
        encoding="utf8",
    )
    (directory / "state.json").write_text(
        json.dumps(
            {
                "stats": {
                    # 计数留两周，统计页只取最近七个生活日
                    "2026-11-05": {"episodes": 9},
                    "2026-11-14": {},
                    "2026-11-15": {
                        "session.hot_scroll"      : 2,
                        "session.thread_continue" : 1,
                        "episodes"                : 4,
                        "chat.turns"              : 48,
                        "thread_continue.rounds"  : 3,
                        "thread_continue.findings": 2,
                        "terms_seen"              : 4,
                        "term_lookup.hits"        : 2,
                        "term_lookup.misses"      : 1,
                    },
                },
                "bili_login": "private-login",
            }
        ),
        encoding="utf8",
    )
    data = archive(tmp_path, now)
    assert len(data["episodes"]) == 1
    assert data["journal"] == [{"date": "2026-W46", "kind": "weekly", "text": "周末整理"}]
    assert data["today"] == "2026-11-15"
    assert data["week"][-1] == {
        "day"       : data["today"],
        "recorded"  : True,
        "episodes"  : 4,
        "sessions"  : 3,
        "activities": {
            "hot_scroll"     : 2,
            "interest_dive"  : 0,
            "thread_continue": 1,
            "work_on"        : 0,
            "term_lookup"    : 0,
            "requested_watch": 0,
        },
        "rounds"  : 3,
        "findings": 2,
        "terms"   : 4,
        "hits"    : 2,
        "misses"  : 1,
    }
    assert data["week"][-2]["recorded"] and data["week"][-2]["sessions"] == 0
    assert len(data["week"]) == 7 and data["week"][0]["day"] == "2026-11-09"
    assert data["week"][0]["recorded"] is False
    assert "private-" not in str(data) and "chat.turns" not in str(data)
    assert (directory / "journal.json").read_bytes() == b"broken"
    (directory / "state.json").write_text(
        json.dumps({"stats": {data["today"]: {"episodes": "broken"}}})
    )
    with pytest.raises(ValueError, match="invalid daily count"):
        archive(tmp_path, now)


@pytest.mark.asyncio
async def test_site_serves_pages_and_recovers_after_read_failure(tmp_path):
    directory = tmp_path / "data/xiaoqing_life"
    directory.mkdir(parents=True)
    path = directory / "journal.json"
    path.write_text("broken", encoding="utf8")
    async with TestClient(TestServer(create_app(tmp_path))) as client:
        landing = await client.get("/")
        assert landing.status == 200 and landing.content_type == "text/html"
        assert (await client.get("/live")).status == 200
        assert (await client.get("/assets/club.webp")).content_type == "image/webp"
        assert (await client.get("/data/xiaoqing_life/state.json")).status == 404
        assert (await client.post("/api/archive")).status == 405
        assert (await client.get("/api/archive")).status == 503
        path.write_text("[]", encoding="utf8")
        response = await client.get("/api/archive")
        assert response.status == 200 and (await response.json())["journal"] == []


@pytest.mark.asyncio
async def test_travel_publishes_whole_days_and_serves_new_photos_without_restart(tmp_path):
    source = tmp_path / "image.png"
    Image.new("RGB", (64, 36), "green").save(source)
    folder = tmp_path / "data/xiaoqing_life/travel"
    day    = date(2026, 11, 18)
    photos = [(source, "午后"), (source, "入夜")]
    async with TestClient(TestServer(create_app(tmp_path))) as client:
        assert (await client.get("/travel")).status == 200
        seed = (await (await client.get("/api/travel")).json())[0]
        assert seed["city"] == "里斯本"
        assert (await client.get(seed["photos"][0]["src"])).content_type == "image/webp"
        assert not publish(folder, date.fromisoformat(seed["date"]), "地区", "重复首站", photos)
        with pytest.raises(FileNotFoundError):
            publish(folder, day, "地区", "城市", [photos[0], (tmp_path / "missing", "第二幅")])
        assert list(folder.iterdir()) == []
        assert await (await client.get("/api/travel")).json() == [seed]
        assert publish(folder, day, "地区", "城市", photos)
        assert not publish(folder, day, "其他地区", "重复当天", photos[:1])
        first, second = await (await client.get("/api/travel")).json()
        assert (first["date"], first["city"], second) == (day.isoformat(), "城市", seed)
        assert [p["caption"] for p in first["photos"]] == ["午后", "入夜"]
        for photo in first["photos"]:
            response = await client.get(photo["src"])
            assert response.content_type == "image/webp"
            with Image.open(BytesIO(await response.read())) as decoded:
                assert decoded.size == (photo["width"], photo["height"]) == (64, 36)
        assert (await client.get(f"/travel-media/{day}/entry.json")).status == 404
