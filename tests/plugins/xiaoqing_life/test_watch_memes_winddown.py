"""看视频（弹幕）、梗图、睡前整理：解析、核对、落盘、导出与预算。"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest

from core.sdk.persona import day_key
from core.shared.bounded_http import UnsafeUrlError
from plugins.xiaoqing_life import memes, planner, wind_down
from plugins.xiaoqing_life.session import run_session
from plugins.xiaoqing_life.sources.base import SourceComment, SourceItem
from plugins.xiaoqing_life.stores import LifeStore
from tests.helpers.http import image_bytes
from tests.helpers.settings_snapshot import FakeAI
from tests.helpers.xiaoqing_life_test_support import (
    FakeFetcher,
    at,
    bili_reply,
    bili_video,
    comments_payload,
    episode_row,
    make_cfg,
    new_store,
    popular_payload,
    session_deps,
    thread_row,
)
from tests.helpers.xiaoqing_life_test_support import life_store as life_store

MOMENT = at(23, 0)
NOW    = MOMENT.timestamp()
DAY    = 86400.0


def _watch_routes(cid: int = 99) -> dict[str, Any]:
    xml = "<i>" + "".join(f'<d p="{65 + n},1">前方高能</d>' for n in range(5)) + "</i>"
    return {
        "/web-interface/view": {
            "code": 0,
            "data": {
                "desc"    : "详细简介 https://x.com",
                "owner"   : {"name": "UP主甲"},
                "duration": 345,
                "cid"     : cid,
            },
        },
        "/tag/archive/tags": {"code": 0, "data": [{"tag_name": "天文"}, {"tag_name": "摄影"}]},
        "/dm/list.so"      : xml.encode(),
    }


async def test_session_watches_clicked_videos_and_tells_her_the_dense_moment(store):
    routes = {
        "/popular"   : popular_payload(bili_video(1, "视频一"), bili_video(2, "视频二")),
        "/reply/main": comments_payload(bili_reply("好看")),
        **_watch_routes(),
    }
    fetch = FakeFetcher(routes)

    ai       = FakeAI({"looked_at": [{"item": "i1", "reaction": "不错", "feeling": "like"}]})
    decision = planner.Decision("hot_scroll", "s", {"source": "bili_popular", "zone": "0"})
    await run_session(
        store, make_cfg(), decision, session_deps(store, fetch, ai.complete_text, lambda: MOMENT)
    )
    episode = store.episodes[0]
    assert episode["uploader"] == "UP主甲"
    material = json.loads(ai.calls[0][1][1]["content"])["untrusted_material"]["items"]
    assert "1:00" in material[0]["dense_moment"]  # 弹幕挤在 65–69 秒
    assert sum("web-interface/view" in c[0] for c in fetch.calls) == 2  # 最多看两个


def _png(color: int = 0) -> bytes:
    return image_bytes("PNG", (color, 10, 20), size=(8, 8))


def _meme_items(*pictures: str) -> list[SourceItem]:
    comment = SourceComment("c1.1", "这表情太绝了", 3, tuple(pictures))
    return [SourceItem("bili:1", "bili_popular", "视频", "", "u", 1, (), (comment,))]


GOOD = {
    "is_reaction_meme": True,
    "safe_for_group"  : True,
    "label"           : "点赞认可",
    "description"     : "动漫女孩竖起大拇指",
    "visible_text"    : "",
    "emotion_tags"    : ["认可", "开心", "赞", "多余"],
    "usage"           : "夸人的时候发",
}


class MemeEnv:
    def __init__(self, verdicts: list[Any], images: dict[str, bytes]) -> None:
        self.verdicts, self.images = list(verdicts), images
        self.downloads: list[str] = []
        self.vision_calls         = 0

    async def download(self, url: str, max_bytes: int) -> tuple[bytes, str] | None:
        self.downloads.append(url)
        data = self.images.get(url)
        return None if data is None else (data, ".png")

    async def vision(self, messages: list[dict[str, Any]]) -> str:
        self.vision_calls += 1
        assert messages[1]["content"][1]["image_url"]["url"].startswith("data:image/")
        verdict = self.verdicts.pop(0)
        return verdict if isinstance(verdict, str) else json.dumps(verdict)


async def _collect(
    store: LifeStore, env: MemeEnv, items: list[SourceItem], refs: list[str], **cfg: Any
) -> int:
    picks = [(r, "像反应图") for r in refs]
    return await memes.collect(
        store,
        make_cfg(**cfg),
        items,
        picks,
        download = env.download,
        vision   = env.vision,
        day      = "2026-11-05",
        now      = lambda: NOW,
    )


async def test_collect_accepts_stores_dedupes_and_skips_unsafe(store):
    a, b, c = _png(1), _png(2), _png(3)
    items = _meme_items(
        "https://i0.hdslb.com/a.png",
        "https://i0.hdslb.com/b.png",
        "https://i0.hdslb.com/c.png",
        "https://i0.hdslb.com/a.png",
    )
    env = MemeEnv(
        [GOOD, {**GOOD, "safe_for_group": False}, "不是 json"],
        {
            "https://i0.hdslb.com/a.png": a,
            "https://i0.hdslb.com/b.png": b,
            "https://i0.hdslb.com/c.png": c,
        },
    )
    added = await _collect(
        store,
        env,
        items,
        ["c1.1#0", "c1.1#1", "c1.1#2", "c1.1#3", "c9.9#0"],
        max_vision_per_session=4,
    )
    assert added == 1 and env.vision_calls == 3 and len(store.memes) == 1
    [record] = store.memes.values()
    assert record["status"] == "ready" and record["ext"] == ".png"
    assert (record["label"], record["usage"]) == ("点赞认可", "夸人的时候发")
    assert (store.data_dir / "memes" / f"{record['sha256']}.png").read_bytes() == a
    assert store.state["llm_calls_today"] == 3  # 每次视觉调用都先计预算
    # 同一张图再来：不再调视觉
    again = await _collect(
        store, MemeEnv([GOOD], {"https://i0.hdslb.com/a.png": a}), items, ["c1.1#0"]
    )
    assert again == 0 and store.state["llm_calls_today"] == 3


@pytest.mark.parametrize(
    "verdict",
    [
        {"usage": ""},
        {"usage": "开心时发"},
        {"usage": "想表达开心的心情时使用"},
        {"usage": "表达开心或认可回应时发"},
        {"emotion_tags": ["竖起大拇指的动漫女孩"]},
        {"emotion_tags": []},
        {"is_reaction_meme": False},
    ],
)
async def test_a_picture_that_cannot_say_when_to_use_it_is_not_kept(store, verdict):
    """没写什么时候发、用法只是把情绪词重复一遍，或者没有情绪的图，不收。"""

    url = "https://i0.hdslb.com/a.png"
    env = MemeEnv([{**GOOD, **verdict}], {url: _png(1)})
    assert await _collect(store, env, _meme_items(url), ["c1.1#0"]) == 0
    assert env.vision_calls == 1 and store.memes == {}


async def test_export_pagination_revocation_and_switches(store):
    shas = []
    for n in range(3):
        payload = _png(40 + n)
        sha     = hashlib.sha256(payload).hexdigest()
        (store.data_dir / "memes").mkdir(parents=True, exist_ok=True)
        (store.data_dir / "memes" / f"{sha}.png").write_bytes(payload)
        store.memes[sha] = {
            "sha256"       : sha,
            "ext"          : ".png",
            "label"        : f"名字{n}",
            "description"  : "描述",
            "visible_text" : "图上的字",
            "emotion_tags" : ["开心"],
            "usage"        : "开心的时候发",
            "status"       : "ready",
            "created_at"   : NOW,
            "export_cursor": NOW + n,
            "last_exported": 0.0,
        }
        shas.append(sha)
    first = await memes.export_page(store, {"since": 0, "limit": 2}, NOW + 100)
    assert first["has_more"] is True
    assert [m["label"] for m in first["memes"]] == ["名字0", "名字1"] and first[
        "next_since"
    ] == NOW + 1
    exported = first["memes"][0]
    assert exported["mime"] == "image/png" and first["revoked"] == []
    # 名字、画面、图上的字、情绪和用法都随图导出，聊天那边据此给候选起名和排先后。
    assert {key: exported[key] for key in exported if key not in ("mime", "data_b64")} == {
        "label"       : "名字0",
        "description" : "描述",
        "visible_text": "图上的字",
        "emotion_tags": ["开心"],
        "usage"       : "开心的时候发",
    }
    second = await memes.export_page(store, {"since": first["next_since"], "limit": 2}, NOW + 100)
    assert second["has_more"] is False
    assert [m["label"] for m in second["memes"]] == ["名字2"] and second["next_since"] == NOW + 2
    assert (await memes.export_page(store, {"since": second["next_since"]}, NOW + 100))[
        "memes"
    ] == []

    sha = shas[0]  # 名字0
    assert (await memes.set_enabled(store, sha[:6], False, NOW + 200)).state == "completed"
    after = await memes.export_page(store, {"since": NOW + 150, "limit": 10}, NOW + 300)
    assert after["revoked"] == [sha] and after["next_since"] == NOW + 200 and after["memes"] == []
    assert sha[:6] in memes.list_text(store) and "off" in memes.list_text(store)
    assert (await memes.set_enabled(store, sha[:6], True, NOW + 400)).state == "completed"
    back = await memes.export_page(store, {"since": NOW + 300}, NOW + 500)
    assert [m["label"] for m in back["memes"]] == ["名字0"]  # 重新开启后会被再次导出
    assert (await memes.set_enabled(store, "zzzzzz", True, NOW)).state == "error"
    assert (await memes.export_page(store, {"since": "x", "limit": 99}, NOW))[
        "memes"
    ]  # 非法参数按默认处理


async def test_download_image_uses_the_safe_downloader_with_a_fixed_host_and_validates(
    monkeypatch,
):
    calls: dict[str, Any] = {}

    async def fake_fetch(url: str, **kw: Any):
        calls.update(url=url, **kw)
        return SimpleNamespace(body=calls["body"])

    monkeypatch.setattr(memes, "fetch_public_bytes", fake_fetch)
    calls["body"] = _png(7)
    got           = await memes.download_image("http://i0.hdslb.com/a.png", 1_000_000)
    assert got == (calls["body"], ".png")
    assert calls["url"].startswith("https://") and "i0.hdslb.com" in calls["allowed_hosts"]
    assert calls["headers"]["Referer"] == memes.MEME_REFERER and calls["max_bytes"] == 1_000_000
    calls["body"] = b"not an image at all"
    assert await memes.download_image("https://i0.hdslb.com/a.png", 1_000_000) is None

    async def refuse(url: str, **kw: Any):
        raise UnsafeUrlError("blocked")

    monkeypatch.setattr(memes, "fetch_public_bytes", refuse)
    assert await memes.download_image("https://evil.example.com/a.png", 1_000_000) is None


def _episode(n: int, ago: float = 600.0) -> dict[str, Any]:
    return episode_row(id=f"e{n}", at=NOW - ago, title=f"视频{n}", item_id=f"bili:{n}")


def _thread(tid: str, status: str, notes: list[str]) -> dict[str, Any]:
    return thread_row(
        id         = tid,
        title      = tid,
        status     = status,
        updated_at = NOW,
        notes      = [{"episode_id": note, "note": "要点"} for note in notes],
    )


# 聊天插件交来的 11 月 5 日身上发生的小事（``chat.day`` 的 ``events``）。
HAPPENED = [
    {"at": "12:10", "text": "食堂的面坨了", "detail": "排队排了一刻钟"},
    {"at": "20:40", "text": "社团调好了寻星镜", "detail": "对着楼顶的水箱校的"},
]


async def _run(
    store: LifeStore,
    ai: FakeAI,
    moment: datetime = MOMENT,
    happened: Any    = (),
    day: str         = "",
    **cfg: Any,
):
    """整理 ``day`` 这一天；没给就是 ``moment`` 所在的那一天。"""

    return await wind_down.run_wind_down(
        store,
        make_cfg(**cfg),
        moment,
        ai.complete_text,
        day          = day or day_key(moment),
        persona      = "你是小青。",
        moment_line  = "现在是晚上。",
        reasoning_ok = True,
        happened     = happened,
    )


async def test_wind_down_writes_a_validated_diary_and_finishes_threads(store):
    store.episodes += [_episode(1), {**_episode(2), "thread_id": "t1"}]
    store.threads += [
        _thread("t1", "reviewing", ["e2", "old"]),
        _thread("t2", "open", []),
        _thread("t3", "reviewing", ["e1"]),
    ]
    ai = FakeAI(
        {
            "diary"  : {"date": "2026-11-05", "text": "查到了锅具的用法。", "episode_ids": ["e2"]},
            "threads": [
                {"id": "t1", "action": "done", "takeaway": "查明白了", "episode_ids": ["e2"]},
                {"id": "t2", "action": "drop"},
                {
                    "id"         : "t3",
                    "action"     : "done",
                    "takeaway"   : "猜测",
                    "episode_ids": ["e1", "missing"],
                },
            ],
        }
    )
    result = await _run(store, ai)
    assert (result.status, result.diary, result.done, result.dropped) == ("ok", True, 1, 1)
    assert [t["status"] for t in store.threads] == ["done", "dropped", "reviewing"]
    assert store.learnings[0]["confidence"] == "hypothesis"
    assert (store.journal[0]["episode_ids"], store.journal[0]["events"]) == (["e2"], [])
    record = json.loads(ai.calls[0][1][1]["content"])["untrusted_record"]
    assert [e["id"] for e in record["episodes"]] == ["e1"]
    assert [n["today"] for n in record["threads"][0]["notes"]] == [True, False]
    assert (await _run(store, ai)).status == "skipped"
    assert len(ai.calls) == len(store.journal) == store.state["llm_calls_today"] == 1


async def test_diary_must_cite_todays_real_episodes_and_the_right_date(tmp_path):
    for index, diary in enumerate(
        (
            {"date": "2026-11-04", "text": "日期不对", "episode_ids": ["e1"]},
            {"date": "2026-11-05", "text": "引用不存在", "episode_ids": ["e9"]},
            {"date": "2026-11-05", "text": "没有引用", "episode_ids": []},
            {"date": "2026-11-05", "text": "", "episode_ids": ["e1"]},
            {"date": "2026-11-05", "text": "含屏蔽词 自定义词", "episode_ids": ["e1"]},
        )
    ):
        store = new_store(tmp_path / str(index))
        store.episodes.append(_episode(1))
        result = await _run(store, FakeAI({"diary": diary}), blocked_keywords=["自定义词"])
        assert result.status == "failed" and result.reason == "diary_invalid"
        assert store.state["done_on"] == {} and store.journal == [] and store.state["diary"] == {}
        assert store.state["llm_calls_today"] == 1  # 失败也计预算


async def test_a_day_without_going_online_still_gets_a_diary_from_her_offline_day(tmp_path):
    """没上网的一天：日记写聊天插件交来的线下的小事，引用的小事随日记存下；引用了没有的小事就不算数。"""

    store = new_store(tmp_path / "written")
    diary = {"date": "2026-11-05", "text": "面坨了，寻星镜倒是调好了。", "event_ids": ["d2"]}
    ai    = FakeAI({"diary": diary})
    out = await _run(store, ai, happened=HAPPENED)
    assert (out.status, out.diary) == ("ok", True)
    assert store.journal[0]["events"] == [{"at": "20:40", "text": "社团调好了寻星镜"}]
    assert store.journal[0]["episode_ids"] == [] and store.state["done_on"]["wind_down"]
    record = json.loads(ai.calls[0][1][1]["content"])["untrusted_record"]
    assert [(e["id"], e["text"]) for e in record["day_events"]] == [
        ("d1", "食堂的面坨了"),
        ("d2", "社团调好了寻星镜"),
    ]
    assert record["episodes"] == []

    store   = new_store(tmp_path / "invented")
    made_up = {"date": "2026-11-05", "text": "去看了流星雨。", "event_ids": ["d3"]}
    assert (await _run(store, FakeAI({"diary": made_up}), happened=HAPPENED)).reason == (
        "diary_invalid"
    )
    assert store.journal == []


async def test_a_missed_day_is_written_once_from_that_days_material(tmp_path):
    """第二天补前一天的日记：给她看的是那一天刷到的和那一天的小事，日记记在那一天，模型调用算在今天；
    只补这一次，没写成也不再补。"""

    morning = at(10, 30, day=6)
    later    = {**_episode(2), "at": morning.timestamp() - 600}
    diary    = {"date": "2026-11-05", "text": "面坨了。", "episode_ids": ["e1"], "event_ids": ["d1"]}
    attempts = {"written": FakeAI({"diary": diary}), "failed": FakeAI(RuntimeError("boom"))}
    for name, ai in attempts.items():
        store = new_store(tmp_path / name)
        store.episodes += [_episode(1), later]
        first = await _run(store, ai, morning, happened=HAPPENED, day="2026-11-05")
        again = await _run(store, ai, morning, happened=HAPPENED, day="2026-11-05")
        assert (first.diary, again.status) == (name == "written", "skipped")
        assert [row["day"] for row in store.journal] == ["2026-11-05"] * first.diary
        record = json.loads(ai.calls[0][1][1]["content"])["untrusted_record"]
        assert record["date"] == "2026-11-05" and [e["id"] for e in record["episodes"]] == ["e1"]
        assert len(ai.calls) == 1
        assert (store.state["day"], store.state["llm_calls_today"]) == ("2026-11-06", 1)


async def test_wind_down_skips_an_empty_day_or_budget_and_never_writes_on_model_failure(
    tmp_path,
):
    store = new_store(tmp_path)
    ai    = FakeAI()
    store.episodes += [_episode(1, ago=26 * 3600), _episode(2, ago=-600)]
    assert (await _run(store, ai)).reason == "nothing_today"
    store.episodes.append(_episode(3))
    assert (await _run(store, ai, max_llm_calls_per_day=0)).reason == "llm_exhausted"
    assert ai.calls == []
    for index, reply in enumerate((RuntimeError("boom"), "不是 json")):
        store = new_store(tmp_path / str(index))
        store.episodes.append(_episode(1))
        out = await _run(store, FakeAI(reply))
        assert out.status == "failed" and store.journal == [] and store.state["done_on"] == {}


@pytest.mark.parametrize(
    ("dates", "cited", "accepted"),
    [
        (["2026-11-06"], "e1", True),
        (["2026-11-06"], "e2", False),
        (["2026-11-06"], "e5", False),
        # 周记写在周日睡前，这一周包括今天：今天的日记和它引用的经历同样可以引用
        (["2026-11-06", "2026-11-08"], "e5", True),
        (["2026-11-06", "2026-11-09"], "e1", False),
    ],
)
async def test_weekly_cites_only_this_weeks_diaries_on_its_dates(
    tmp_path, dates: list[str], cited: str, accepted: bool
):
    sunday = at(23, day=8)
    now   = sunday.timestamp()
    store = new_store(tmp_path)
    store.episodes.append({**_episode(5), "at": now - 600})
    for offset, date, ref in [
        (60, "2026-09-09", "old"),
        (2, "2026-11-06", "e1"),
        (1, "2026-11-07", "e2"),
    ]:
        store.journal.append(
            {
                "kind"       : "diary",
                "at"         : now - offset * DAY,
                "day"        : date,
                "text"       : date,
                "episode_ids": [ref],
            }
        )
    ai = FakeAI(
        {
            "diary" : {"date": "2026-11-08", "text": "今天看了视频。", "episode_ids": ["e5"]},
            "weekly": {"text": "周五看了猫。", "dates": dates, "episode_ids": [cited]},
        }
    )
    out = await _run(store, ai, sunday)
    assert out.diary and out.weekly is accepted
    assert any(row["kind"] == "weekly" for row in store.journal) is accepted
    assert all(row.get("day") != "2026-09-09" for row in store.journal)
