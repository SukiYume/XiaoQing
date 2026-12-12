"""整次上网：假 HTTP + 假模型端到端，成功落地以及各条失败路径。"""

from __future__ import annotations

import asyncio
import json
import random
from pathlib import Path
from typing import Any

import pytest

from plugins.xiaoqing_life import lifecycle as lc
from plugins.xiaoqing_life import wind_down
from plugins.xiaoqing_life.activity import SessionDeps
from plugins.xiaoqing_life.config import LifeConfig
from plugins.xiaoqing_life.planner import HOT_SCROLL, TERM_LOOKUP, THREAD, Decision
from plugins.xiaoqing_life.session import run_session
from plugins.xiaoqing_life.sources.base import SourceError
from plugins.xiaoqing_life.stores import LifeStore, reserve_llm_call, roll_day
from tests.helpers.settings_snapshot import FakeAI
from tests.helpers.xiaoqing_life_test_support import (
    FakeFetcher,
    at,
    bili_reply,
    bili_video,
    comments_payload,
    make_cfg,
    new_store,
    popular_payload,
)
from tests.helpers.xiaoqing_life_test_support import life_store as life_store

MOMENT = at(14, 0)
NOW    = MOMENT.timestamp()

DIGEST = {
    "looked_at": [
        {
            "item"    : "i1",
            "reaction": "猫猫好可爱，想养",
            "feeling" : "like",
            "share"   : True,
            "topics"  : ["猫"],
            "cues"    : ["撸猫", "铲屎官"],
        },
        {"item": "i2", "reaction": "显卡太贵了", "feeling": "dislike", "topics": ["装机"]},
    ],
    "terms": [
        {
            "term"   : "哈基米",
            "meaning": "对猫咪的爱称",
            "usage"  : "看到猫时感叹",
            "tone"   : "夸",
            "quote"  : "哈基米这也太可爱",
            "refs"   : ["c1.1"],
        },
        {"term": "凭空词", "meaning": "编的", "quote": "不存在的摘录", "refs": ["c1.1"]},
    ],
    "expressions": [
        {
            "situation": "当想夸可爱时",
            "pattern"  : "X基础，Y不基础",
            "kind"     : "phrase",
            "quote"    : "猫猫基础",
            "refs"     : ["c1.2"],
        }
    ],
    "meme_pictures": [],
    "thread"       : {
        "action"    : "open",
        "title"     : "猫为什么爱纸箱",
        "cues"      : ["猫抓板"],
        "why"       : "好奇",
        "done_when" : "知道猫爱钻纸箱的原因",
        "kind"      : "fact",
        "next_query": "猫 纸箱 原因",
        "note"      : "",
        "refs"      : ["i1"],
    },
}


def _fetch(**extra: Any) -> FakeFetcher:
    routes: dict[str, Any] = {
        "/popular"   : popular_payload(bili_video(1, "猫猫的一天"), bili_video(2, "新显卡评测")),
        "/reply/main": lambda params: (
            comments_payload(
                bili_reply("哈基米这也太可爱了吧", sub=("哈基米！",)),
                bili_reply("这就是传说中的猫猫基础"),
            )
            if params["oid"] == "1"
            else comments_payload(bili_reply("价格劝退"))
        ),
    }
    routes.update(extra)
    return FakeFetcher(routes)


def _deps(fetch: FakeFetcher, ai: FakeAI, **kw: Any) -> SessionDeps:
    return SessionDeps(
        fetch    = fetch,
        complete = ai.complete_text,
        rng      = random.Random(1),
        now      = lambda: MOMENT,
        persona  = "你是小青。",
        **kw,
    )


def _hot() -> Decision:
    return Decision(HOT_SCROLL, "best_score", {"source": "bili_popular"})


async def test_successful_session_lands_everything_with_evidence(tmp_path):
    store, ai = new_store(tmp_path), FakeAI(DIGEST)
    outcome = await run_session(store, make_cfg(), _hot(), _deps(_fetch(), ai))

    assert (outcome.status, outcome.episodes, outcome.terms) == ("ok", 2, 1)
    assert len(ai.calls) == 1 and ai.calls[0][0] == "reasoning"
    assert [e["item_id"] for e in store.episodes] == ["bili:1", "bili:2"]
    first = store.episodes[0]
    assert (first["activity"], first["feeling"], first["share"]) == (HOT_SCROLL, "like", True)
    assert first["term_keys"] == ["哈基米"] and first["title"] == "猫猫的一天"
    # 词条只收有真实摘录的那个，且来源是它出现的条目
    assert list(store.terms) == ["哈基米"] and store.terms["哈基米"]["sources"] == ["bili:1"]
    assert store.terms["哈基米"]["status"] == "candidate"
    assert store.expressions[0]["pattern"] == "X基础，Y不基础"
    assert (
        store.interests["猫"]["stage"] == "tentative"
        and store.interests["装机"]["evidence"][0]["delta"] == -1
    )
    assert store.threads[0]["title"] == "猫为什么爱纸箱" and store.threads[0]["status"] == "open"
    # 朋友聊到哪些词时她会想起这条（cues）只跟着经历和小课题，不当兴趣证据、不长好奇边界
    assert first["cues"] == ["撸猫", "铲屎官"] and store.threads[0]["cues"] == ["猫抓板"]
    assert not {"撸猫", "铲屎官", "猫抓板"} & store.interests.keys()
    assert set(store.seen) == {"bili:1", "bili:2"}
    state = store.state
    assert (state["sessions_today"], state["llm_calls_today"], state["day"]) == (1, 1, "2026-11-05")
    assert state["last_decision"]["choice"] == HOT_SCROLL and state["current"]["start"] == NOW
    assert state["activity_log"][0]["start"] == NOW and state["recent"][-1]["choice"] == HOT_SCROLL
    # 当天的经历数，和其中话题落在核心兴趣（种子兴趣）上的条数
    assert state["stats"]["2026-11-05"]["experience"] == 2
    # 重启后仍在
    again = new_store(tmp_path)
    assert len(again.episodes) == 2 and again.state["llm_calls_today"] == 1
    # 直接送进模型的材料里没有链接
    assert "http" not in ai.calls[0][1][1]["content"]


async def test_second_run_with_only_seen_items_makes_no_model_call(tmp_path):
    store, ai = new_store(tmp_path), FakeAI(DIGEST)
    await run_session(store, make_cfg(), _hot(), _deps(_fetch(), ai))
    outcome = await run_session(store, make_cfg(), _hot(), _deps(_fetch(), ai))
    assert outcome.reason == "all_seen" and len(ai.calls) == 1
    assert len(store.episodes) == 2 and store.state["llm_calls_today"] == 1


async def test_hot_scroll_falls_back_to_the_next_enabled_source(tmp_path):
    store, ai = new_store(tmp_path), FakeAI({"looked_at": []})
    # 真实知乎热榜标题：时政内容整条不交给模型。
    blocked = "反中乱港分子黄之锋再判 10 年，哪些信息值得关注？带来哪些警示？"
    fetch   = _fetch(
        **{
            "/popular" : SourceError("x", "Timeout"),
            "hot-lists": {
                "data": [
                    {
                        "target": {
                            "id"     : 5,
                            "title"  : "C罗官宣从葡萄牙国家队正式退役，如何评价此事？",
                            "excerpt": "e",
                        },
                        "detail_text": "9 万热度",
                    },
                    {"target": {"id": 6, "title": blocked}, "detail_text": "10 万热度"},
                ]
            },
        }
    )
    outcome = await run_session(store, make_cfg(), _hot(), _deps(fetch, ai))
    assert outcome.status == "ok" and outcome.items == 1
    assert set(store.seen) == {"zhihu_hot:5"}
    assert blocked not in str(ai.calls)


@pytest.mark.parametrize("reply", [RuntimeError("boom"), "不是 json", ""])
async def test_model_failure_or_garbage_yields_no_learning_but_burns_budget(tmp_path, reply: Any):
    store, ai = new_store(tmp_path), FakeAI(reply)
    outcome = await run_session(store, make_cfg(), _hot(), _deps(_fetch(), ai))
    assert outcome.status == "failed"
    assert (
        store.episodes == []
        and store.terms == {}
        and store.expressions == []
        and store.threads == []
    )
    assert store.seen == {}  # 没消化成功的条目不算看过
    assert store.state["llm_calls_today"] == 1 and store.state["last_failure_at"] == NOW


async def test_exhausted_daily_model_budget_makes_no_call(tmp_path):
    store, ai = new_store(tmp_path), FakeAI(DIGEST)
    outcome = await run_session(
        store, make_cfg(max_llm_calls_per_day=0), _hot(), _deps(_fetch(), ai)
    )
    assert outcome.status == "skipped" and ai.calls == [] and store.episodes == []


def _thread_store(tmp_path: Path, **thread: Any) -> LifeStore:
    store = new_store(tmp_path)
    store.threads.append(
        {
            "id"          : "t1",
            "title"       : "猫为什么爱纸箱",
            "why"         : "好奇",
            "next_query"  : "猫 纸箱",
            "kind"        : "practice",  # 走 B站搜索
            "status"      : "open",
            "steps"       : 0,
            "empty_streak": 0,
            "notes"       : [],
            "takeaway"    : "",
            "created_at"  : NOW - 86400,
            "updated_at"  : NOW - 86400,
            **thread,
        }
    )
    return store


def _continue() -> Decision:
    return Decision(THREAD, "best_score", {"thread_id": "t1", "query": "猫 纸箱"})


def _search(*videos: dict[str, Any]) -> dict[str, Any]:
    return {"/search/type": {"code": 0, "data": {"result": list(videos)}}}


def _video(aid: int, title: str) -> dict[str, Any]:
    return {"id": aid, "bvid": f"BV{aid}", "title": title, "description": "简介", "play": 10}


async def test_research_reading_becomes_a_cited_finding_in_the_evening_dossier(tmp_path):
    store = _thread_store(tmp_path, steps=2, topic="猫咪")
    digest = {
        "looked_at": [
            {"item": "i1", "reaction": "原来猫喜欢躲着", "feeling": "like", "topics": ["猫"]}
        ],
        "findings": [{"text": "纸箱让猫有安全感", "quote": "猫咪为什么爱钻纸箱", "refs": ["i1"]}],
        "status"  : "progress",
        "next"    : {"action": "stop"},
    }
    fetch = FakeFetcher(
        {**_search(_video(7, "猫咪为什么爱钻纸箱")), "/reply/main": comments_payload()}
    )
    await run_session(
        store, make_cfg(thread_max_steps=3), _continue(), _deps(fetch, FakeAI(digest))
    )
    thread = store.threads[0]
    assert thread["steps"] == 3 and thread["status"] == "reviewing"
    assert thread["notes"][0]["episode_id"] == store.episodes[0]["id"]
    episode_id = store.episodes[0]["id"]
    reflection = FakeAI(
        {
            "diary": {
                "date"       : "2026-11-05",
                "text"       : "今天查了猫的习惯。",
                "episode_ids": [episode_id],
            },
            "work"   : {"action": "start", "topic": "猫咪", "title": "猫咪观察手记", "form": "notes"},
            "threads": [
                {
                    "id"         : "t1",
                    "action"     : "done",
                    "takeaway"   : "纸箱让猫有安全感",
                    "episode_ids": [episode_id],
                }
            ],
        }
    )
    night = await wind_down.run_wind_down(
        store,
        make_cfg(),
        at(23),
        reflection.complete_text,
        persona      = "",
        moment_line  = "",
        reasoning_ok = True,
    )
    assert night.done == 1
    reopened = new_store(tmp_path)
    assert reopened.learnings[0]["episode_ids"] == [episode_id]
    assert reopened.dossiers["猫咪"]["questions"][0]["takeaway"] == "纸箱让猫有安全感"

    # 已完成的小课题提供开题依据，下一次实际整理只能采纳带本课题来源的条目。
    from plugins.xiaoqing_life.commands import works_text
    from plugins.xiaoqing_life.planner import WORK_ON

    (work,) = reopened.works
    assert work["title"] in works_text(reopened)
    proposal = {
        "op"         : "add",
        "kind"       : "point",
        "text"       : "纸箱给猫咪安全感",
        "episode_ids": [episode_id],
    }
    editor = FakeAI(
        {
            "ops"   : [proposal, {**proposal, "text": "无来源的猜想", "episode_ids": ["missing"]}],
            "status": "done",
        }
    )
    await run_session(
        reopened,
        make_cfg(),
        Decision(WORK_ON, "整理手记", {"work_id": work["id"]}),
        _deps(_fetch(), editor),
    )
    (saved,) = new_store(tmp_path).works
    assert [entry["text"] for entry in saved["entries"]] == ["纸箱给猫咪安全感"]
    assert saved["status"] == "drafting" and saved["revisions"] == 1


async def test_term_lookup_verifies_slang_and_settles_the_queue(store):
    store.state["lookup_queue"] = ["哈基米", "普通词", "超时词", "第四个"]
    slang                       = {"title": "哈基米", "desc": "网络流行语", "abstract": "对猫咪的爱称。"}

    def baike(params):
        if params["bk_key"] == "超时词":
            raise SourceError("baike", "TimeoutError")
        return slang if params["bk_key"] == "哈基米" else {}

    ai       = FakeAI()
    decision = Decision(TERM_LOOKUP, "best_score", {"terms": ["哈基米", "普通词", "超时词"]})
    outcome  = await run_session(
        store, make_cfg(), decision, _deps(FakeFetcher({"Baike": baike}), ai)
    )
    assert outcome.terms == 1 and ai.calls == []  # 查词不调模型
    entry = store.terms["哈基米"]
    assert entry["status"] == "known" and entry["verified"] and entry["sources"] == ["baike:哈基米"]
    assert store.state["lookup_queue"] == ["超时词", "第四个"]  # 查不到丢弃，出错的留着
    assert store.episodes == []


async def test_logs_never_contain_external_text(tmp_path, caplog):
    canary = "CANARY_外部原文_8841"
    fetch  = FakeFetcher(
        {
            "/popular"   : popular_payload(bili_video(1, f"{canary}标题")),
            "/reply/main": comments_payload(bili_reply(f"{canary}评论")),
        }
    )
    digest = {"looked_at": [{"item": "i1", "reaction": f"想法{canary}", "feeling": "like"}]}
    store, ai = new_store(tmp_path), FakeAI(digest, RuntimeError(canary))
    with caplog.at_level("DEBUG"):
        await run_session(store, make_cfg(), _hot(), _deps(fetch, ai))
        down = FakeFetcher({"/popular": SourceError(canary, "Timeout")})
        await run_session(store, make_cfg(), _hot(), _deps(down, ai))
        failed = FakeFetcher(
            {
                "/popular"   : popular_payload(bili_video(2, "另一个")),
                "/reply/main": comments_payload(),
            }
        )
        await run_session(store, make_cfg(), _hot(), _deps(failed, ai))
    assert caplog.records
    assert all(canary not in record.getMessage() for record in caplog.records)


DAY        = lc.DAY
STORE_TIME = 1_800_000_000.0


async def test_state_survives_restart_and_writes_a_backup(store, tmp_path):
    await store.mutate(lambda s: s.episodes.append({"id": "e1", "at": STORE_TIME}))
    await store.mutate(lambda s: s.terms.update({"k": {"term": "k"}}))
    again = new_store(tmp_path)
    assert again.episodes == [{"id": "e1", "at": STORE_TIME}] and "k" in again.terms
    assert (tmp_path / "life" / "episodes.json.bak").exists()


async def test_corrupt_main_file_recovers_from_backup(store, tmp_path):
    await store.mutate(lambda s: s.episodes.append({"id": "e1", "at": STORE_TIME}))
    (tmp_path / "life" / "episodes.json").write_text("{not json", encoding="utf-8")
    assert new_store(tmp_path).episodes == [{"id": "e1", "at": STORE_TIME}]


def test_unreadable_files_are_quarantined_and_start_empty(tmp_path):
    folder = tmp_path / "life"
    folder.mkdir()
    (folder / "terms.json").write_text("garbage", encoding="utf-8")
    (folder / "episodes.json").write_text(json.dumps({"wrong": "type"}), encoding="utf-8")
    store = new_store(tmp_path)
    assert store.terms == {} and store.episodes == []
    assert (folder / "terms.json.corrupt").exists() and (folder / "episodes.json.corrupt").exists()
    assert store.state["llm_calls_today"] == 0


async def test_concurrent_mutations_serialize_and_readers_see_a_consistent_snapshot(
    store, tmp_path
):

    def add(n: int):
        return lambda s: s.episodes.append({"id": f"e{n}", "at": STORE_TIME + n})

    await asyncio.gather(*(store.mutate(add(n)) for n in range(25)))
    assert {row["id"] for row in store.episodes} == {f"e{n}" for n in range(25)}
    assert new_store(tmp_path).episodes == store.episodes


async def test_llm_budget_is_counted_before_the_call_and_resets_by_day(store, tmp_path):
    assert await reserve_llm_call(store, "2026-11-05", 2)
    assert await reserve_llm_call(store, "2026-11-05", 2)
    assert not await reserve_llm_call(store, "2026-11-05", 2)
    assert new_store(tmp_path).state["llm_calls_today"] == 2  # 重启不清零
    assert await reserve_llm_call(store, "2026-11-06", 2)  # 跨日重置
    assert store.state["llm_calls_today"] == 1
    state = {
        "day"                  : "2026-11-05",
        "sessions_today"       : 3,
        "llm_calls_today"      : 9,
        "watch_llm_calls_today": 4,
        "activity_log"         : [1],
    }
    roll_day(state, "2026-11-06")
    counts = state["sessions_today"], state["llm_calls_today"], state["watch_llm_calls_today"]
    assert counts == (0, 0, 0) and state["activity_log"] == [1]


def test_episodes_expire_unless_a_live_thread_cites_them():
    cfg      = LifeConfig()
    episodes = [
        {"id": "old", "at": STORE_TIME - 46 * DAY},
        {"id": "kept", "at": STORE_TIME - 46 * DAY},
        {"id": "new", "at": STORE_TIME - 44 * DAY},
    ]
    lc.prune_episodes(episodes, STORE_TIME, cfg, {"kept"})
    assert [e["id"] for e in episodes] == ["kept", "new"]
