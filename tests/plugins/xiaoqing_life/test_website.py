"""观测站用的作息、日期和只读数据边界。"""

import json
from datetime import date, datetime
from io import BytesIO
from zoneinfo import ZoneInfo

import pytest
from PIL import Image
from starlette.testclient import TestClient

from core.sdk.web import public_site
from plugins.xiaoqing_life.travel import publish
from plugins.xiaoqing_life.website import archive, create_app, live_status

ZONE = ZoneInfo("Asia/Shanghai")


def test_live_session_expires_and_keeps_query_private(tmp_path):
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


def test_live_lists_the_routine_as_the_card_reads_it(tmp_path):
    """直播间页的作息表：人设卡〔作息〕的每个时段按解析好的字段给出，卡上各种写法页面不用再认一遍。"""

    (tmp_path / "config").mkdir()
    (tmp_path / "config/persona.md").write_text(
        "## 她\n学生\n## 作息〔作息〕\n- 每天 23:00~07:00 ±20 睡觉(睡)\n- 工作日 8:00-11:50 上课（忙）\n"
        "- 周六、周日 15:00至16:00 打游戏\n",
        encoding="utf8",
    )
    (tmp_path / "config/config.json").write_text('{"persona_file":"persona.md"}', encoding="utf8")
    assert live_status(tmp_path, datetime(2026, 11, 13, 20, tzinfo=ZONE))["routine"] == [
        {
            "days"        : "每天",
            "start"       : "23:00",
            "end"         : "07:00",
            "drift"       : 20,
            "activity"    : "睡觉",
            "availability": "asleep",
        },
        {
            "days"        : "工作日",
            "start"       : "08:00",
            "end"         : "11:50",
            "drift"       : 0,
            "activity"    : "上课",
            "availability": "busy",
        },
        {
            "days"        : "周六、周日",
            "start"       : "15:00",
            "end"         : "16:00",
            "drift"       : 0,
            "activity"    : "打游戏",
            "availability": "free",
        },
    ]


def test_archive_filters_future_and_private_fields_without_writing(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config/config.json").write_text(
        '{"plugins":{"xiaoqing_life":{"episode_keep_days":30}}}', encoding="utf8"
    )
    directory = tmp_path / "data/xiaoqing_life"
    directory.mkdir(parents=True)
    now = datetime(2026, 11, 16, 2, tzinfo=ZONE)
    at      = now.timestamp()
    episode = {
        "title"     : "观测笔记",
        "at"        : at,
        "share"     : True,
        "reaction"  : "很安静",
        "gist"      : "",
        "thread_id" : "",
        "chat_topic": "private-topic",
    }
    # 研究时为小课题读到的（带 thread_id）是小课题的材料，不进足迹
    research = {**episode, "title": "查资料读到的", "thread_id": "t1"}
    rows     = [episode, {**episode, "at": at + 1}, {**episode, "share": False}, research]
    (directory / "episodes.json").write_text(json.dumps(rows), encoding="utf8")
    events  = [{"at": "12:10", "text": "食堂的面坨了"}]
    journal = json.dumps(
        [
            {"kind": "weekly", "at": at, "week": "2026-W46", "text": "周末整理"},
            {
                "kind"       : "diary",
                "at"         : at - 60,
                "day"        : "2026-11-15",
                "text"       : "面坨了。",
                "episode_ids": [],
                "events"     : events,
            },
        ]
    )
    (directory / "journal.json").write_text(journal, encoding="utf8")
    (directory / "state.json").write_text(
        json.dumps(
            {
                "stats": {
                    # 计数留两周，统计页只取最近七个生活日
                    "2026-11-05": {"episodes": 9},
                    "2026-11-14": {},
                    # 查资料读到的材料算进 episodes，不算经历
                    "2026-11-15": {
                        "session.hot_scroll"      : 2,
                        "session.thread_continue" : 1,
                        "episodes"                : 4,
                        "experience"              : 3,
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
    assert data["episodes"][0]["day"] == "2026-11-15", "凌晨 5 点前的经历算前一个生活日"
    # 日记带着它写到的当天的小事，周记没有。
    assert data["journal"] == [
        {"date": "2026-W46", "kind": "weekly", "text": "周末整理", "events": []},
        {"date": "2026-11-15", "kind": "diary", "text": "面坨了。", "events": events},
    ]
    assert data["week"][-1] == {
        "day"        : "2026-11-15",
        "recorded"   : True,
        "experiences": 3,
        "sessions"   : 3,
        "activities" : {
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
    # 记录日历铺多长跟着经历的保留天数走。
    assert data["keep_days"] == 30
    assert "private-" not in str(data) and "chat.turns" not in str(data)
    assert (directory / "journal.json").read_text(encoding="utf8") == journal


def test_site_serves_pages_and_recovers_after_read_failure(tmp_path):
    directory = tmp_path / "data/xiaoqing_life"
    directory.mkdir(parents=True)
    path = directory / "journal.json"
    path.write_text("broken", encoding="utf8")
    with TestClient(public_site(create_app(tmp_path))) as client:
        landing = client.get("/")
        assert landing.status_code == 200 and landing.headers["content-type"].startswith(
            "text/html"
        )
        assert client.get("/live").status_code == 200
        assert client.get("/assets/club.webp").headers["content-type"] == "image/webp"
        script = client.get("/assets/station.js")
        assert script.headers["Cache-Control"] == "no-cache"
        assert client.get("/data/xiaoqing_life/state.json").status_code == 404
        assert client.post("/api/archive").status_code == 405
        assert client.get("/api/archive").status_code == 503
        path.write_text("[]", encoding="utf8")
        response = client.get("/api/archive")
        assert response.status_code == 200 and response.json()["journal"] == []


def test_travel_publishes_whole_days_and_serves_new_photos_without_restart(tmp_path):
    source = tmp_path / "image.png"
    Image.new("RGB", (64, 36), "green").save(source)
    folder = tmp_path / "data/xiaoqing_life/travel"
    day    = date(2026, 11, 18)
    photos = [(source, "午后"), (source, "入夜")]
    with TestClient(public_site(create_app(tmp_path))) as client:
        assert client.get("/travel").status_code == 200
        seed = (client.get("/api/travel").json())[0]
        assert seed["city"] == "里斯本"
        assert client.get(seed["photos"][0]["src"]).headers["content-type"] == "image/webp"
        assert not publish(folder, date.fromisoformat(seed["date"]), "地区", "重复首站", photos)
        with pytest.raises(FileNotFoundError):
            publish(folder, day, "地区", "城市", [photos[0], (tmp_path / "missing", "第二幅")])
        assert list(folder.iterdir()) == []
        assert client.get("/api/travel").json() == [seed]
        assert publish(folder, day, "地区", "城市", photos)
        assert not publish(folder, day, "其他地区", "重复当天", photos[:1])
        first, second = client.get("/api/travel").json()
        assert (first["date"], first["city"], second) == (day.isoformat(), "城市", seed)
        assert [p["caption"] for p in first["photos"]] == ["午后", "入夜"]
        for photo in first["photos"]:
            response = client.get(photo["src"])
            assert response.headers["content-type"] == "image/webp"
            with Image.open(BytesIO(response.content)) as decoded:
                assert decoded.size == (photo["width"], photo["height"]) == (64, 36)
        assert client.get(f"/travel-media/{day}/entry.json").status_code == 404
