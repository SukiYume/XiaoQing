"""看视频（弹幕）、梗图、睡前整理：解析、核对、落盘、导出与预算。"""

from __future__ import annotations

import hashlib
import io
import json
import random
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from plugins.xiaoqing_life import memes, planner, wind_down
from plugins.xiaoqing_life.activity import SessionDeps
from plugins.xiaoqing_life.session import run_session
from plugins.xiaoqing_life.sources.base import (
    SourceComment,
    SourceItem,
)
from plugins.xiaoqing_life.stores import LifeStore
from tests.helpers.xiaoqing_life_test_support import (
    FakeAI,
    FakeFetcher,
    at,
    bili_reply,
    bili_video,
    comments_payload,
    make_cfg,
    new_store,
    popular_payload,
)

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


@pytest.mark.asyncio
async def test_session_watches_clicked_videos_and_stores_dense_moment(tmp_path: Path) -> None:
    store  = new_store(tmp_path)
    routes = {
        "/popular"   : popular_payload(bili_video(1, "视频一"), bili_video(2, "视频二")),
        "/reply/main": comments_payload(bili_reply("好看")),
        **_watch_routes(),
    }
    fetch = FakeFetcher(routes)

    ai   = FakeAI({"looked_at": [{"item": "i1", "reaction": "不错", "feeling": "like"}]})
    deps = SessionDeps(
        fetch=fetch, complete=ai.complete_text, rng=random.Random(1), now=lambda: MOMENT
    )
    await run_session(
        store, make_cfg(), planner.Decision("hot_scroll", "s", {"source": "bili_popular"}), deps
    )
    episode = store.episodes[0]
    assert episode["uploader"] == "UP主甲" and episode["duration_s"] == 345
    assert episode["dense_moment"] == "1:00 前后弹幕最密"
    assert sum("web-interface/view" in c[0] for c in fetch.calls) == 2  # 最多看两个


def _png(color: int = 0) -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), (color, 10, 20)).save(buffer, format="PNG")
    return buffer.getvalue()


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


@pytest.mark.asyncio
async def test_collect_accepts_stores_dedupes_and_skips_unsafe(tmp_path: Path) -> None:
    store = new_store(tmp_path)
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
    assert record["status"] == "ready" and record["approved_at"] == NOW and record["ext"] == ".png"
    assert (store.data_dir / "memes" / f"{record['sha256']}.png").read_bytes() == a
    assert store.state["llm_calls_today"] == 3  # 每次视觉调用都先计预算
    # 同一张图再来：不再调视觉
    again = await _collect(
        store, MemeEnv([GOOD], {"https://i0.hdslb.com/a.png": a}), items, ["c1.1#0"]
    )
    assert again == 0 and store.state["llm_calls_today"] == 3


@pytest.mark.asyncio
async def test_export_pagination_revocation_and_switches(tmp_path: Path) -> None:
    store = new_store(tmp_path)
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
            "visible_text" : "",
            "emotion_tags" : ["开心"],
            "usage"        : "用法",
            "status"       : "ready",
            "created_at"   : NOW,
            "approved_at"  : NOW + n,
            "last_exported": 0.0,
        }
    first = await memes.export_page(store, {"since": 0, "limit": 2}, NOW + 100)
    assert first["has_more"] is True
    assert [m["label"] for m in first["memes"]] == ["名字0", "名字1"] and first[
        "next_since"
    ] == NOW + 1
    assert {
        "sha256",
        "label",
        "description",
        "visible_text",
        "emotion_tags",
        "usage",
        "mime",
        "data_b64",
        "approved_at",
    } == set(first["memes"][0])
    assert first["memes"][0]["mime"] == "image/png" and first["revoked"] == []
    second = await memes.export_page(store, {"since": first["next_since"], "limit": 2}, NOW + 100)
    assert second["has_more"] is False
    assert [m["label"] for m in second["memes"]] == ["名字2"] and second["next_since"] == NOW + 2
    assert (await memes.export_page(store, {"since": second["next_since"]}, NOW + 100))[
        "memes"
    ] == []

    sha = first["memes"][0]["sha256"]
    assert await memes.set_enabled(store, sha[:6], False, NOW + 200) == "已关闭。"
    after = await memes.export_page(store, {"since": NOW + 150, "limit": 10}, NOW + 300)
    assert after["revoked"] == [sha] and after["next_since"] == NOW + 200 and after["memes"] == []
    assert sha[:6] in memes.list_text(store) and "off" in memes.list_text(store)
    assert await memes.set_enabled(store, sha[:6], True, NOW + 400) == "已开启。"
    back = await memes.export_page(store, {"since": NOW + 300}, NOW + 500)
    assert [m["sha256"] for m in back["memes"]] == [sha]  # 重新开启后会被再次导出
    assert await memes.set_enabled(store, "zzzzzz", True, NOW) == "没有这张梗图。"
    assert (await memes.export_page(store, {"since": "x", "limit": 99}, NOW))[
        "memes"
    ]  # 非法参数按默认处理


@pytest.mark.asyncio
async def test_download_image_uses_the_safe_downloader_with_a_fixed_host_and_validates(
    monkeypatch,
) -> None:
    calls: dict[str, Any] = {}

    async def fake_fetch(url: str, **kw: Any):
        calls.update(url=url, **kw)
        return SimpleNamespace(body=calls["body"])

    from core import bounded_http

    monkeypatch.setattr(bounded_http, "fetch_public_bytes", fake_fetch)
    calls["body"] = _png(7)
    got           = await memes.download_image("http://i0.hdslb.com/a.png", 1_000_000)
    assert got == (calls["body"], ".png")
    assert calls["url"].startswith("https://") and "i0.hdslb.com" in calls["allowed_hosts"]
    assert calls["headers"]["Referer"] == memes.MEME_REFERER and calls["max_bytes"] == 1_000_000
    calls["body"] = b"not an image at all"
    assert await memes.download_image("https://i0.hdslb.com/a.png", 1_000_000) is None

    async def refuse(url: str, **kw: Any):
        raise bounded_http.UnsafeUrlError("blocked")

    monkeypatch.setattr(bounded_http, "fetch_public_bytes", refuse)
    assert await memes.download_image("https://evil.example.com/a.png", 1_000_000) is None


def _episode(n: int, ago: float = 600.0) -> dict[str, Any]:
    return {"id": f"e{n}", "at": NOW - ago, "day": "2026-11-05", "title": f"视频{n}"}


def _thread(tid: str, status: str, notes: list[str]) -> dict[str, Any]:
    return {
        "id"        : tid,
        "title"     : tid,
        "status"    : status,
        "updated_at": NOW,
        "notes"     : [{"episode_id": note, "note": "要点"} for note in notes],
    }


async def _run(store: LifeStore, ai: FakeAI, moment: datetime = MOMENT, **cfg: Any):
    return await wind_down.run_wind_down(
        store,
        make_cfg(**cfg),
        moment,
        ai.complete_text,
        persona      = "你是小青。",
        moment_line  = "现在是晚上。",
        reasoning_ok = True,
    )


@pytest.mark.asyncio
async def test_wind_down_writes_a_validated_diary_and_finishes_threads(tmp_path: Path) -> None:
    store = new_store(tmp_path)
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
    assert store.journal[0]["episode_ids"] == ["e2"]
    record = json.loads(ai.calls[0][1][1]["content"])["untrusted_record"]
    assert [e["id"] for e in record["episodes"]] == ["e1"]
    assert [n["today"] for n in record["threads"][0]["notes"]] == [True, False]
    assert (await _run(store, ai)).status == "skipped"
    assert len(ai.calls) == len(store.journal) == store.state["llm_calls_today"] == 1


@pytest.mark.asyncio
async def test_diary_must_cite_todays_real_episodes_and_the_right_date(tmp_path: Path) -> None:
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


@pytest.mark.asyncio
async def test_wind_down_skips_without_episodes_or_budget_and_never_writes_on_model_failure(
    tmp_path: Path,
) -> None:
    store = new_store(tmp_path)
    ai    = FakeAI()
    store.episodes += [_episode(1, ago=26 * 3600), _episode(2, ago=-600)]
    assert (await _run(store, ai)).reason == "no_episodes"
    store.episodes.append(_episode(3))
    assert (await _run(store, ai, max_llm_calls_per_day=0)).reason == "llm_exhausted"
    assert ai.calls == []
    for index, reply in enumerate((RuntimeError("boom"), "不是 json")):
        store = new_store(tmp_path / str(index))
        store.episodes.append(_episode(1))
        out = await _run(store, FakeAI(reply))
        assert out.status == "failed" and store.journal == [] and store.state["done_on"] == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(("cited", "accepted"), [("e1", True), ("e2", False), ("e5", False)])
async def test_weekly_cites_only_supplied_diaries_on_its_dates(
    tmp_path: Path, cited: str, accepted: bool
) -> None:
    sunday = at(23, day=8)
    now   = sunday.timestamp()
    store = new_store(tmp_path)
    store.episodes.append({**_episode(5), "at": now - 600, "day": "2026-11-08"})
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
            "weekly": {"text": "周五看了猫。", "dates": ["2026-11-06"], "episode_ids": [cited]},
        }
    )
    out = await _run(store, ai, sunday)
    assert out.diary and out.weekly is accepted
    assert any(row["kind"] == "weekly" for row in store.journal) is accepted
    assert all(row.get("day") != "2026-09-09" for row in store.journal)
