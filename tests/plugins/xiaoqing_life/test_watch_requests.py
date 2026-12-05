"""朋友请她看视频：聊天里发来链接 → 登记并说清现在能不能看 → 作息允许时去看（挑段、听、看、整理）→
回话交给聊天侧、回执后不再给；看过的、排着队的、没看成的各自照实说。另有看完留下的触动和心得如何回到聊天。

从公开入口进入：``main.turn_context``（reply / followups / told / proactive）、``main.scheduled_tick``、
``run_wind_down``、``run_session``。替身只在边界上：B站 接口（假取材）、视频媒体、模型和时钟。
"""

from __future__ import annotations

import json
import random
from dataclasses import replace
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock

import pytest

from core.message import PluginRequest
from plugins.xiaoqing_life import commands, main, memory_bridge, watch_requests
from plugins.xiaoqing_life.activity import SessionDeps
from plugins.xiaoqing_life.digest import Resonance
from plugins.xiaoqing_life.planner import HOT_SCROLL, Decision
from plugins.xiaoqing_life.resonance import add as add_resonance
from plugins.xiaoqing_life.session import run_session
from plugins.xiaoqing_life.wind_down import run_wind_down
from tests.helpers.xiaoqing_life_test_support import (
    FakeAI,
    FakeFetcher,
    at,
    bili_reply,
    bili_video,
    comments_payload,
    fixed_clock,
    install_fake_media,
    make_cfg,
    make_context,
    new_store,
    popular_payload,
    write_persona_card,
)

pytestmark = pytest.mark.asyncio

BV       = "BV1Poyaz8Ep4"
LINK     = f"https://www.bilibili.com/video/{BV}/"
DURATION = 6000
LINE     = "说完了，去吧。"
# 看完后的整理：感受、那句原话、触动她的一刻和视频里人物的说话方式都引用语音转写。
DIGEST = {
    "summary"  : "一条鲸鱼在人类消失后一直等着",
    "reaction" : "最后那句让我心里一揪",
    "feeling"  : "like",
    "quote"    : LINE,
    "refs"     : ["a1.3"],
    "topics"   : ["离别"],
    "share"    : True,
    "resonance": {
        "emotion": "感动",
        "why"    : "明明舍不得还是让对方走",
        "quote"  : LINE,
        "refs"   : ["a1.3"],
        "trait"  : "坦白不舍也尊重对方",
        "carry"  : "舍不得朋友时好好说出来",
        "share"  : True,
    },
    "styles": [
        {
            "who"      : "大肥鱼",
            "situation": "当舍不得别人离开时",
            "pattern"  : "先说真心话，再催对方去",
            "quote"    : LINE,
            "refs"     : ["a1.3"],
        }
    ],
    "terms"      : [{"term": "去吧", "meaning": "放手", "quote": LINE, "refs": ["a1.3"]}],
    "expressions": [],
}
DANMAKU = "".join(f'<d p="{1500 + n % 20},1">泪目</d>' for n in range(30))


def fetcher(**view: Any) -> FakeFetcher:
    """一个 100 分钟的视频：详情、标签、弹幕（25:00 前后最密）、热评（评论点名 50:12）。"""

    return FakeFetcher(
        {
            "/web-interface/view": {
                "code": 0,
                "data": {
                    "bvid" : BV,
                    "aid"  : 17,
                    "title": "人类消失后的大肥鱼",
                    "desc" : "一条鲸鱼等了三百年",
                    "owner": {"name": "奶糕"},
                    "pages": [{"cid": 101, "duration": DURATION, "part": ""}],
                    **view,
                },
            },
            "/tag/archive/tags": {"code": 0, "data": [{"tag_name": "治愈"}]},
            "/dm/list.so"      : f"<i>{DANMAKU}</i>".encode(),
            "/reply/main"      : comments_payload(
                bili_reply("50:12 这里哭死", like=99, sub=("泪目了",)), bili_reply("一定要看完")
            ),
        }
    )


def setup(tmp_path, monkeypatch, *, hour: int = 14, replies: tuple[Any, ...] = (), **life: Any):
    """带视觉和转写模型的上下文：6 段各一次截图描述，然后是整理；转写每段都听到同几句话。"""

    ai = FakeAI(*(replies or (*(f"画面{n}" for n in range(1, 7)), DIGEST)))
    ai.transcribe = AsyncMock(return_value=f"我好想你。直说吧。{LINE}")
    ctx = make_context(
        tmp_path,
        ai   = ai,
        life = {
            "ai": {"routes": {"reasoning": ["m"], "vision": ["m"], "transcription": ["a"]}},
            **life,
        },
    )
    # 人设卡里没写〔作息〕：00:30–08:00 睡觉，其余时间有空。
    write_persona_card(ctx, tmp_path / "card", ())
    install_fake_media(monkeypatch, length=DURATION)
    monkeypatch.setattr(main, "BoundedFetcher", lambda *args: fetcher())
    runtime       = main.get_runtime(ctx)
    runtime.clock = fixed_clock(at(hour))
    return ctx, runtime


def ask(link: str = LINK, *, text: str = "你看一下这个视频呗", **extra: Any) -> dict[str, Any]:
    return {
        "version"    : 1,
        "mode"       : "reply",
        "text"       : text,
        "video_links": [link] if link else [],
        "followup"   : True,
        "is_private" : True,
        **extra,
    }


async def test_video_sent_in_chat_is_watched_now_then_handed_back_once(tmp_path, monkeypatch):
    ctx, runtime = setup(tmp_path, monkeypatch)
    response = await main.turn_context(ask(), ctx)
    watch    = response["watch"]
    assert watch["status"] == "now" and watch["id"]
    assert (
        "已经点开开始看了" in response["life_lines"]
        and "看完你会自己回来" in response["life_lines"]
    )
    await runtime.task
    store   = runtime.store
    request = watch_requests.get(store.state, watch["id"])
    episode = next(e for e in store.episodes if e["id"] == request["episode_id"])
    assert request["status"] == "done" and episode["activity"] == "requested_watch"
    # 按真实看完的时间结束：聊天侧不会再听到“这会儿正在看”。
    assert store.state["current"] == {} and store.state["last_session_end"] == at(14).timestamp()
    # 开头、弹幕最密的 25:00 前后、评论点名的 50:12、结尾，再均匀补两段，各 120 秒（从那一刻往前留 40 秒）。
    assert [(w["start"], w["end"]) for w in episode["video"]["windows"]] == [
        (0.0, 120.0),
        (960.0, 1080.0),
        (1460.0, 1580.0),
        (1960.0, 2080.0),
        (2972.0, 3092.0),
        (5880.0, 6000.0),
    ]
    assert episode["reaction"] == "最后那句让我心里一揪" and episode["highlight"] == LINE
    assert episode["highlight_from"] == "transcript" and episode["share"]
    assert episode["resonance"]["emotion"] == "感动"
    assert episode["resonance"]["trait"] == "坦白不舍也尊重对方"
    assert store.resonances[-1]["episode_id"] == episode["id"]
    # 视频里人物的说话方式记成 voice 类表达；转写不能当词条的依据。
    voice = [e for e in store.expressions if e["kind"] == "voice"]
    assert voice and voice[0]["who"] == "大肥鱼" and voice[0]["example"] == LINE
    assert "去吧" not in store.terms
    assert store.interests["离别"]["evidence"]
    # 6 次截图描述 + 6 次转写 + 1 次整理，都占看视频的那份预算，她自己上网的那份一次没动。
    assert (store.state["watch_llm_calls_today"], store.state["llm_calls_today"]) == (13, 0)

    handed = await main.turn_context({"version": 1, "mode": "followups"}, ctx)
    line   = handed["followups"][0]["line"]
    assert handed["followups"][0]["id"] == watch["id"]
    assert "你答应看的那个视频看完了" in line and "跳着看了6段" in line and LINE in line
    assert "你想学的：坦白不舍也尊重对方" in line
    # 交出去以后等回执：隔一阵才会再给；回执后不再给。
    assert await main.turn_context({"version": 1, "mode": "followups"}, ctx) is None
    told = await main.turn_context({"version": 1, "mode": "told", "told_ids": [watch["id"]]}, ctx)
    assert told["told"] == [watch["id"]]
    assert watch_requests.get(store.state, watch["id"])["status"] == "told"


async def test_asleep_request_waits_in_the_queue_and_the_tick_picks_it_up(tmp_path, monkeypatch):
    ctx, runtime = setup(tmp_path, monkeypatch, hour=3, session_probability=0)
    response = await main.turn_context(ask(), ctx)
    assert response["watch"]["status"] == "asleep" and "醒了再看" in response["life_lines"]
    assert not runtime.running
    again = await main.turn_context(ask(), ctx)
    assert again["watch"] == {"id": response["watch"]["id"], "status": "pending"}
    assert "已经答应看了，还排着队" in again["life_lines"]
    # 醒来后的定时检查：朋友请她看的视频不掷骰子（session_probability 为 0 也去看）。
    runtime.clock = fixed_clock(at(10))
    await main.scheduled_tick(ctx)
    assert runtime.running
    await runtime.task
    assert watch_requests.get(runtime.store.state, response["watch"]["id"])["status"] == "done"


async def test_this_chats_earlier_requests_are_reported_and_answered_when_asked(
    tmp_path, monkeypatch
):
    ctx, runtime = setup(tmp_path, monkeypatch)
    response   = await main.turn_context(ask(), ctx)
    request_id = response["watch"]["id"]
    await runtime.task
    quiet = await main.turn_context(ask("", text="今天好冷", watch_ids=[request_id]), ctx)
    assert "你答应看的那个视频看完了" in quiet["life_lines"]
    assert "不用急着说" in quiet["life_lines"] and quiet["watch_told"] == []
    asked = await main.turn_context(ask("", text="那个视频你看完了吗", watch_ids=[request_id]), ctx)
    assert asked["watch_told"] == [request_id] and LINE in asked["life_lines"]
    # 她当场说了：回执由聊天侧在下一次取回话时发；在那之前这个请求还在，没有标成说过。
    assert watch_requests.get(runtime.store.state, request_id)["status"] == "done"
    # 同一个链接再发来：认出这几天专门看过。
    seen = await main.turn_context(ask(), ctx)
    assert seen["watch"]["status"] == "watched" and "之前专门看过" in seen["life_lines"]


async def test_watch_that_cannot_happen_is_explained_in_the_followup(tmp_path, monkeypatch):
    ctx, runtime = setup(tmp_path, monkeypatch, blocked_keywords=["鲸鱼"])
    response = await main.turn_context(ask(), ctx)
    await runtime.task
    request = watch_requests.get(runtime.store.state, response["watch"]["id"])
    assert request["status"] == "failed" and request["reason"] == "blocked_topic"
    assert not runtime.store.episodes and runtime.store.state["watch_llm_calls_today"] == 0
    handed = await main.turn_context({"version": 1, "mode": "followups"}, ctx)
    assert "没看成：这个视频你不想看" in handed["followups"][0]["line"]


async def test_queue_cap_daily_cap_and_unrecognized_links(tmp_path, monkeypatch):
    ctx, _ = setup(tmp_path, monkeypatch, hour=3)
    links = [
        f"https://www.bilibili.com/video/BV1Poyaz8Ep{n}/"
        for n in range(watch_requests.MAX_QUEUED + 1)
    ]
    for link in links[:-1]:
        assert (await main.turn_context(ask(link), ctx))["watch"]["status"] == "asleep"
    full = await main.turn_context(ask(links[-1]), ctx)
    assert full["watch"]["status"] == "full" and "排了好几个" in full["life_lines"]
    # 认不出来的链接什么也不登记
    other = await main.turn_context(ask("https://example.com/video/1"), ctx)
    assert other is None or other["watch"] is None
    # 今天开看的已经够数：醒着也排到明天
    ctx2, runtime2 = setup(tmp_path / "b", monkeypatch, max_watch_requests_per_day=0)
    capped = await main.turn_context(ask(), ctx2)
    assert capped["watch"]["status"] == "requests_exhausted"
    assert "这个明天看" in capped["life_lines"] and not runtime2.running


async def test_a_full_day_of_friends_videos_leaves_her_own_day_alone(tmp_path, monkeypatch):
    # 一天只开看一个、她自己一天只上一次网：看完朋友的视频，她自己的上网次数和模型预算都还在
    ctx, runtime = setup(
        tmp_path, monkeypatch, max_watch_requests_per_day=1, max_sessions_per_day=1
    )
    await main.turn_context(ask(), ctx)
    await runtime.task
    state = runtime.store.state
    assert (state["sessions_today"], state["llm_calls_today"]) == (0, 0)
    stats = "".join(
        seg["data"]["text"]
        for seg in await main.handle(PluginRequest(command="life", args="stats", event={}), ctx)
    )
    assert "watch.llm_calls=13" in stats  # /life stats 里两份预算分开记
    ran = "".join(
        seg["data"]["text"]
        for seg in await main.handle(PluginRequest(command="life", args="run", event={}), ctx)
    )
    assert "已安排一次上网" in ran
    await runtime.task


async def test_her_own_spent_budget_does_not_cut_a_friends_video_short(tmp_path, monkeypatch):
    ctx, runtime = setup(tmp_path, monkeypatch)
    cfg = make_cfg()
    runtime.store.state.update(day="2026-11-05", llm_calls_today=cfg.max_llm_calls_per_day)
    response = await main.turn_context(ask(), ctx)
    assert response["watch"]["status"] == "now"
    await runtime.task
    request = watch_requests.get(runtime.store.state, response["watch"]["id"])
    episode = next(e for e in runtime.store.episodes if e["id"] == request["episode_id"])
    assert len(episode["video"]["windows"]) == cfg.watch_windows  # 照样挑满 6 段
    assert runtime.store.state["llm_calls_today"] == cfg.max_llm_calls_per_day


async def test_once_the_watch_budget_is_spent_new_videos_wait_for_tomorrow(tmp_path, monkeypatch):
    # 看视频的预算只够看一个
    ctx, runtime = setup(tmp_path, monkeypatch, max_watch_llm_calls_per_day=13)
    await main.turn_context(ask(), ctx)
    await runtime.task
    ai     = ctx.capabilities.ai
    before = (len(ai.calls), ai.transcribe.await_count)
    later  = await main.turn_context(ask("https://www.bilibili.com/video/BV1Poyaz8Ep5/"), ctx)
    assert later["watch"]["status"] == "llm_exhausted" and "明天再看" in later["life_lines"]
    assert not runtime.running and (len(ai.calls), ai.transcribe.await_count) == before
    assert watch_requests.get(runtime.store.state, later["watch"]["id"])["status"] == "queued"


async def test_watch_cut_off_by_a_restart_is_watched_again(tmp_path, monkeypatch):
    ctx, runtime = setup(tmp_path, monkeypatch, hour=3, session_probability=0)
    request_id = (await main.turn_context(ask(), ctx))["watch"]["id"]
    # 看到一半进程退出：磁盘上这条还是“正在看”
    await runtime.store.mutate(lambda s: watch_requests.start(s.state, request_id, "2026-11-05"))
    await runtime.shutdown()
    ctx.state.clear()
    runtime       = main.get_runtime(ctx)
    runtime.clock = fixed_clock(at(10))
    assert watch_requests.get(runtime.store.state, request_id)["status"] == "queued"
    again = await main.turn_context(ask(), ctx)
    assert again["watch"]["status"] == "pending" and "还排着队" in again["life_lines"]
    await main.scheduled_tick(ctx)
    await runtime.task
    assert watch_requests.get(runtime.store.state, request_id)["status"] == "done"


async def test_another_part_of_a_video_she_watched_is_a_new_request(tmp_path, monkeypatch):
    ctx, runtime = setup(tmp_path, monkeypatch, hour=3)
    _episode(runtime.store, at(2).timestamp(), url=f"{LINK}?p=10")
    other = await main.turn_context(ask(f"{LINK}?p=1"), ctx)
    assert other["watch"]["status"] == "asleep" and "之前专门看过" not in other["life_lines"]
    same = await main.turn_context(ask(f"{LINK}?p=10"), ctx)
    assert same["watch"]["status"] == "watched" and "之前专门看过" in same["life_lines"]


async def test_settled_requests_go_first_when_the_list_is_full():
    state = {}
    first, _ = watch_requests.register(state, LINK, 0.0)  # 最早登记、还在排队
    for n in range(watch_requests.MAX_KEPT):
        row, _ = watch_requests.register(
            state, f"https://www.bilibili.com/video/BV1Poyaz8E{n:02d}/", float(n + 1)
        )
        watch_requests.finish(state, row["id"], "e")
        watch_requests.mark_told(state, [row["id"]])
    watch_requests.prune(state, float(watch_requests.MAX_KEPT + 1))
    rows = state["watch_requests"]
    assert len(rows) == watch_requests.MAX_KEPT and rows[0]["id"] == first["id"]
    assert rows[0]["status"] == "queued"


def _episode(store, at_time: float, **extra: Any) -> dict[str, Any]:
    episode = {
        "id"          : "e1",
        "at"          : at_time,
        "item_id"     : "bili:17:101",
        "source"      : "bili_video",
        "title"       : "人类消失后的大肥鱼",
        "url"         : LINK,
        "uploader"    : "奶糕",
        "gist"        : "一条鲸鱼在等",
        "reaction"    : "好哭",
        "feeling"     : "like",
        "share"       : True,
        "topics"      : ["离别"],
        "cues"        : [],
        "activity"    : "requested_watch",
        "highlight"   : "",
        "auto"        : False,
        "term_keys"   : [],
        "dense_moment": "",
        **extra,
    }
    store.episodes.append(episode)
    return episode


async def _keep_at_bedtime(store, day: int, felt: dict[str, Any], prompts: list[str]) -> Any:
    """11 月 ``day`` 日睡前整理：日记写那条经历，从那次触动里留下“舍不得的时候说出来”；交给模型的记录记进
    ``prompts``。"""

    keep  = {"text": "舍不得的时候说出来", "from": [felt["id"]]}
    diary = {
        "date"       : f"2026-11-{day:02d}",
        "text"       : "看了视频，好哭",
        "episode_ids": [felt["episode_id"]],
    }
    reply = json.dumps({"diary": diary, "threads": [], "keep": keep}, ensure_ascii=False)

    async def complete(route, messages):
        prompts.append(messages[1]["content"])
        return reply

    return await run_wind_down(
        store, make_cfg(), at(23, day=day), complete, persona="", moment_line="", reasoning_ok=True
    )


async def test_what_stirred_her_reaches_replies_bedtime_and_sharing(tmp_path):
    ctx = make_context(tmp_path)
    write_persona_card(ctx, tmp_path / "card", ())
    runtime = main.get_runtime(ctx)
    store   = runtime.store
    now     = at(14).timestamp()
    episode = _episode(store, now - 3600)
    felt    = Resonance(
        item_id    = "bili:17:101",
        emotion    = "心疼",
        why        = "明明舍不得还是让对方走",
        quote      = LINE,
        quote_from = "transcript",
        at         = "50:12",
        trait      = "坦白不舍",
        carry      = "舍不得朋友时好好说出来",
        share      = True,
    )
    add_resonance(store.resonances, felt, episode, now - 3600)
    runtime.clock = fixed_clock(at(14))
    # 主动开口：两天内的经历那一行带着触动她的那一刻，感觉照她自己说的。
    shared = await main.turn_context({"version": 1, "mode": "proactive"}, ctx)
    line   = next(c["line"] for c in shared["share_candidates"] if c["episode_id"] == "e1")
    assert "有一刻让你心疼：明明舍不得还是让对方走（视频里有人说「说完了，去吧。」）" in line
    # 两天以后经历不在候选里了，这一刻还能拿出来讲（至多一周）。
    runtime.clock = fixed_clock(at(14) + timedelta(days=3))
    later = await main.turn_context({"version": 1, "mode": "proactive"}, ctx)
    assert [c["episode_id"] for c in later["share_candidates"]] == [
        f"resonance:{store.resonances[-1]['id']}"
    ]
    # 聊到相关的话题时想起来；6 小时内不再给同一条。
    talk  = {"version": 1, "mode": "reply", "text": "又到离别的季节了，舍不得", "is_private": True}
    first = await main.turn_context(talk, ctx)
    assert "看「人类消失后的大肥鱼」时有一刻让你心疼" in first["life_lines"]
    second = await main.turn_context(talk, ctx)
    assert second is None or "有一刻让你" not in second["life_lines"]
    # 冷却过后被问到近况：话题对不上也给一周内的那一次，问的是不是这种感觉由聊天侧判断。
    runtime.clock = fixed_clock(at(14) + timedelta(days=3, hours=7))
    asked        = {"version": 1, "mode": "reply", "text": "你最近都看了些什么", "is_private": True}
    recent_lines = (await main.turn_context(asked, ctx))["life_lines"]
    assert (
        "有一刻让你心疼：明明舍不得还是让对方走（视频里有人说「说完了，去吧。」）" in recent_lines
    )

    # 睡前整理：她从今天的触动里留下一点。第一次留下的只是存着的念头，不交给聊天。
    prompts: list[str] = []
    result             = await _keep_at_bedtime(store, 5, store.resonances[-1], prompts)
    assert result.details["growth"] == 1 and store.growth[0]["text"] == "舍不得的时候说出来"
    assert store.resonances[-1]["reflected"] and "resonances_today" in prompts[-1]
    chat          = {"version": 1, "mode": "reply", "text": "食堂二楼的饺子还行", "is_private": True}
    runtime.clock = fixed_clock(at(23, 30))
    assert "舍不得的时候说出来" not in str(await main.turn_context(chat, ctx))
    assert "念头（只留下过一天，还没生效）：舍不得的时候说出来" in commands.resonance_text(
        store, at(23, 30)
    )
    # 第二天另一个视频又触动了她，睡前看得到前一天留下的那一点，又留下同一个意思：成了心得。
    other = _episode(store, at(14, 0, 6).timestamp(), id="e2", item_id="bili:17:102", title="雨天")
    add_resonance(store.resonances, replace(felt, item_id="bili:17:102"), other, other["at"])
    await _keep_at_bedtime(store, 6, store.resonances[-1], prompts)
    assert '"kept_before": ["舍不得的时候说出来"]' in prompts[-1]
    assert "心得：舍不得的时候说出来" in commands.resonance_text(store, at(23, 30, 6))
    # 心得是她现在待人的样子：每轮都单独给（heart_notes），话题对不对得上都在，用不用由聊天侧判断；
    # 无关的闲聊里没有别的生活素材，life_lines 是空的，只计 chat.heart、不计 chat.life。
    runtime.clock = fixed_clock(at(23, 30, 6))
    before        = dict(store.state["stats"]["2026-11-06"])
    for _ in range(2):
        answer = await main.turn_context(chat, ctx)
        assert answer["life_lines"] == ""
        assert (
            "你这阵子心里记着：舍不得的时候说出来（看「雨天」以后留下的）" in answer["heart_notes"]
        )
    counts = store.state["stats"]["2026-11-06"]
    assert counts["chat.heart"] - before.get("chat.heart", 0) == 2
    assert counts.get("chat.life", 0) == before.get("chat.life", 0)


async def test_memory_note_says_how_much_she_watched_and_what_stirred_her():
    cfg     = make_cfg()
    partial = {
        "id"       : "e1",
        "at"       : 1.0,
        "title"    : "大肥鱼",
        "source"   : "bili_video",
        "reaction" : "好哭",
        "video"    : {"duration": 6000, "windows": [{"start": 0, "end": 90}]},
        "resonance": {"emotion": "感动", "why": "舍不得还放手"},
    }
    assert (
        memory_bridge.episode_op(partial, cfg)["text"]
        == "在B站看了一部分「大肥鱼」：好哭；有一刻让她感动：舍不得还放手"
    )
    whole = {**partial, "video": {"duration": 90, "windows": [{"start": 0, "end": 90}]}}
    whole.pop("resonance")
    assert memory_bridge.episode_op(whole, cfg)["text"] == "在B站看完了「大肥鱼」：好哭"


async def test_browsing_records_a_moment_that_stirred_her(tmp_path):
    store = new_store(tmp_path)
    fetch = FakeFetcher(
        {
            "/popular"   : popular_payload(bili_video(1, "退役导盲犬的最后一天")),
            "/reply/main": comments_payload(bili_reply("它到最后还在等主人回家")),
        }
    )
    digest = {
        "looked_at": [{"item": "i1", "reaction": "看哭了", "feeling": "like", "topics": ["狗"]}],
        "resonance": {
            "emotion": "心疼",
            "why"    : "等了一辈子也不怪人",
            "quote"  : "还在等主人回家",
            "refs"   : ["c1.1"],
            "carry"  : "回家早一点",
        },
    }
    ai = FakeAI(digest)

    deps = SessionDeps(
        fetch=fetch, complete=ai.complete_text, rng=random.Random(1), now=lambda: at(14)
    )
    decision = Decision(HOT_SCROLL, "forced", {}, {"source": "bili_popular"})
    await run_session(store, make_cfg(), decision, deps)
    episode = store.episodes[0]
    assert (
        episode["resonance"]["quote"] == "还在等主人回家"
        and episode["resonance"]["quote_from"] == "comment"
    )
    assert store.resonances[0]["carry"] == "回家早一点"
