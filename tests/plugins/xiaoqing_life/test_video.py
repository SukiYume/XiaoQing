"""看视频：链接解析、挑段、字幕区间、多模态证据、预算与留给别的活动的次数、终止与清理、/life watch 与本地解码。

外网、收费模型和解码子进程由可控依赖代替（真实解码一条单独跑，需要本机 ffmpeg）。
"""

from __future__ import annotations

import asyncio
import json
import shutil
import threading
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import ClientSession

from core.ai import AIRequestError
from core.atomic_store import AtomicJsonStore
from core.message import PluginRequest
from core.process_tree import run_process
from plugins.xiaoqing_life import digest, main, video, video_commands
from plugins.xiaoqing_life.fetching import open_items
from plugins.xiaoqing_life.sources import media_http, subtitle
from plugins.xiaoqing_life.sources import video as media
from plugins.xiaoqing_life.sources.base import SourceComment, SourceError
from plugins.xiaoqing_life.sources.bilibili import aid_of, bvid_of
from plugins.xiaoqing_life.sources.deep import depth_of
from tests.helpers.asyncio_tools import run_with_subprocess_loop
from tests.helpers.filesystem_faults import fail_next_write
from tests.helpers.xiaoqing_life_test_support import (
    FakeAI,
    FakeFetcher,
    at,
    install_fake_media,
    make_cfg,
    make_context,
)

BV             = "BV1Poyaz8Ep4"
LINK           = f"https://www.bilibili.com/video/{BV}/"
pytestmark     = pytest.mark.asyncio
REAL_READ_BODY = subtitle.read_body  # 走真实字幕轨道读取的用例要换回它
# 读完 /life watch 后她自己的整理：感受、那句原话和触动她的一刻都引用第一段语音转写（a1.1）。
FEEL = {
    "summary"  : "讲木星观测",
    "reaction" : "木星条纹好清楚",
    "feeling"  : "like",
    "quote"    : "木星条纹。",
    "refs"     : ["a1.1"],
    "topics"   : ["木星"],
    "resonance": {
        "emotion": "震撼",
        "why"    : "隔着那么远还看得见条纹",
        "quote"  : "木星条纹",
        "refs"   : ["a1.1"],
    },
}


def fetcher():
    return FakeFetcher(
        {
            "/web-interface/view": {
                "code": 0,
                "data": {
                    "bvid" : BV,
                    "aid"  : 17,
                    "title": "观察木星",
                    "desc" : "望远镜拍摄笔记",
                    "owner": {"name": "拍星星"},
                    "pages": [
                        {"cid": 101, "duration": 600, "part": "原理"},
                        {"cid": 102, "duration": 120, "part": "实拍"},
                    ],
                },
            }
        }
    )


def context(tmp_path, ai=None):
    return make_context(
        tmp_path,
        ai   = ai,
        life = {
            "ai": {
                "routes": {
                    "reasoning"    : ["m"],
                    "vision"       : ["m"],
                    "transcription": ["a"],
                }
            }
        },
    )


@pytest.mark.parametrize(
    "args",
    [
        f"{BV} -1 20",
        f"{BV} 0 301",
        f"{BV} nan 20",
        f"{BV} 5 5",
        f"{BV} nan all",
        f"{BV} -1 all",
        f"{BV} all 300",
        f"{BV} 300",
        f"{LINK}?p=0",
        "https://evil.example/video/" + BV,
        "https://www.bilibili.com@evil.example/" + BV,
    ],
)
async def test_request_rejects_invalid_scope(args):
    with pytest.raises(ValueError):
        media.parse_request(args)


async def test_resolve_parts_av_and_short_link(monkeypatch):
    f    = fetcher()
    item = await media.resolve(f, media.parse_request(LINK + "?p=2 15 90"), ())
    assert item.cid == 102 and item.duration_s == 120 and "P2" in item.title
    assert bvid_of(item) == BV and aid_of(item) == "17"
    assert media.parse_request(BV).end == 300
    # 没给开始秒的 all 接着上次没读完的地方；给了开始秒就从那里重新读
    assert media.parse_request(BV + " all") == media.VideoRequest(BV, 0, None, resume=True)
    assert media.parse_request(BV + " 301 ALL") == media.VideoRequest(BV, 301, None)
    item = await media.resolve(f, media.parse_request("av17"), ())
    assert item.cid == 101 and f.calls[-1][1] == {"aid": "17"}
    monkeypatch.setattr(media, "fetch_public_redirect", AsyncMock(return_value=LINK + "?p=2"))
    assert (await media.resolve(f, media.parse_request("https://b23.tv/abc"), ())).cid == 102
    with pytest.raises(SourceError, match="part_not_found"):
        await media.resolve(f, media.parse_request(LINK + "?p=3"), ())
    with pytest.raises(ValueError, match="时长"):
        await media.resolve(f, media.parse_request(LINK + "?p=2 120 130"), ())


async def test_captions_in_keeps_lines_overlapping_any_window_up_to_the_limit(monkeypatch):
    rows = [
        {"from": 1, "to": 2, "content": "区间外"},
        {"from": 9, "to": 11, "content": "起点交叠"},
        {"from": 12, "to": 15, "content": "完整语句"},
        {"from": 20, "to": 21, "content": "区间外"},
        {"from": 99, "to": 101, "content": "第二段"},
    ]
    result, partial = media.captions_in(rows, [(10, 20), (100, 110)], ())
    assert [r["text"] for r in result] == ["起点交叠", "完整语句", "第二段"] and not partial
    monkeypatch.setattr(media, "MAX_CAPTION_CHARS", 4)
    result, partial = media.captions_in(rows, [(10, 20)], ())
    assert len(result) == 1 and partial


async def test_plan_windows_watches_opening_reactions_and_ending():
    # 短片：几段加起来比整片长，从头看到尾。
    assert video.plan_windows(200, [50], 4, 90) == [(0.0, 200.0)]
    # 长片：开头、评论点名的时刻（重要的在前）、弹幕最密处、结尾；开头里的时刻不另开一段。
    windows = video.plan_windows(6969, [700, 60, 5950], 4, 90)
    assert windows == [(0.0, 90.0), (670.0, 760.0), (5920.0, 6010.0), (6879.0, 6969.0)]
    # 两段时不留结尾；没有足够的时刻就均匀补段，段与段互不重叠。
    assert video.plan_windows(6000, [3000], 2, 90) == [(0.0, 90.0), (2970.0, 3060.0)]
    spread = video.plan_windows(6000, [], 4, 90)
    assert len(spread) == 4 and spread[0] == (0.0, 90.0) and spread[-1] == (5910.0, 6000.0)
    assert all(a[1] <= b[0] for a, b in zip(spread, spread[1:], strict=False))


async def test_comment_times_reads_minute_and_hour_marks_in_comments_and_replies():
    item = replace(
        media.SourceItem("bili:1:2", "bili_video", "t", "", LINK, 0, (), duration_s=7000),
        comments=(
            SourceComment("c1.1", "1:39:46 这里哭死", 9, replies=("12:30 也是",)),
            SourceComment("c1.2", "99:99 不算，2:00:00 超出时长", 3),
        ),
    )
    assert video.comment_times(item) == [5986.0, 750.0]


@pytest.fixture
def fake_media(monkeypatch):
    install_fake_media(monkeypatch)


async def test_reader_multimodal_evidence_budget_and_reserve(tmp_path, monkeypatch, fake_media):
    ai = FakeAI("画面中出现望远镜。", "木星及其卫星。", "木星表面条纹。")
    ai.transcribe = AsyncMock(return_value="望远镜正在对准木星。镜头慢慢拉近。")
    ctx    = context(tmp_path, ai)
    store  = main.get_runtime(ctx).store
    item   = await media.resolve(fetcher(), media.parse_request(LINK + "?p=2"), ())
    reader = video.VideoReader(ctx, store, make_cfg(), fetcher(), lambda: at(14))
    result = await reader.read(item, [(0, 120)], frames=12)
    # 12 张截图每 4 张描述一次；120 秒的语音一次转写。
    assert len(result.video["frames"]) == 3 and len(result.video["audio"]) == 1
    assert store.state["llm_calls_today"] == 4
    assert depth_of(result) == "watched" and result.video["complete"]
    assert result.video["seen"] == "从头看到了尾，听了台词，画面是隔一会儿截一张看的"
    view = digest.material([result])["items"][0]["video"]
    assert [row["id"] for row in view["speech"]] == ["a1.1", "a1.2"]
    assert view["seen"] == result.video["seen"] and "frames_wanted" not in view
    # 转写可以当那句原话引用，不能当词条和表达的依据。
    texts = digest.ref_texts([result])
    assert texts["a1.1"] == "望远镜正在对准木星。" and "a1.1" not in digest.exact_texts(texts)
    assert not list(store.data_dir.glob("video-*"))

    monkeypatch.setattr(
        subtitle, "read_body", AsyncMock(return_value=[{"from": 0, "to": 20, "content": "字幕"}])
    )
    ai.transcribe.reset_mock()
    result = await reader.read(item, [(0, 20)], frames=4)
    assert result.video["captions"] and not result.video["audio"]
    assert [p.text for p in result.passages if p.kind == "subtitle"] == ["字幕"]
    ai.transcribe.assert_not_called()
    # 给别的活动留的次数用完时只剩字幕。
    cfg   = make_cfg()
    spare = video.VideoReader(
        ctx, store, cfg, fetcher(), lambda: at(14), keep=cfg.max_llm_calls_per_day
    )
    result = await spare.read(item, [(0, 20)], frames=4)
    assert result.video["captions"] and not result.video["frames"]
    assert any("预算" in s for s in result.video["notes"])


async def test_reader_fetches_subtitles_once_and_hears_only_the_quiet_windows(
    tmp_path, monkeypatch, fake_media
):
    ai = FakeAI("开头画面。", "后段画面。")
    ai.transcribe = AsyncMock(return_value="后段的台词。")
    monkeypatch.setattr(
        subtitle, "read_body", AsyncMock(return_value=[{"from": 5, "to": 9, "content": "开头字幕"}])
    )
    ctx    = context(tmp_path, ai)
    store  = main.get_runtime(ctx).store
    item   = await media.resolve(fetcher(), media.parse_request(BV), ())
    reader = video.VideoReader(ctx, store, make_cfg(), fetcher(), lambda: at(14))
    result = await reader.read(item, [(0, 60), (300, 360)], frames=4)
    subtitle.read_body.assert_awaited_once()
    assert [(r["start"], r["end"]) for r in result.video["audio"]] == [(300, 360)]
    assert result.video["seen"].startswith("跳着看了2段，一共2分钟（全片10分钟）")
    assert "读取区间 0:00–1:00、5:00–6:00" in result.video["coverage"]


async def test_partial_failures_timeout_and_cancel_cleanup(tmp_path, monkeypatch, fake_media):
    ctx = context(tmp_path, FakeAI("采样画面显示星空。"))
    ctx.capabilities.ai.transcribe = AsyncMock(side_effect=AIRequestError("authentication"))
    store  = main.get_runtime(ctx).store
    item   = await media.resolve(fetcher(), media.parse_request(BV), ())
    reader = video.VideoReader(ctx, store, make_cfg(), fetcher(), lambda: at(14))
    result = await reader.read(item, [(0, 20)], frames=4)
    assert result.video["frames"] and not result.video["audio"] and result.video["notes"]
    entered = asyncio.Event()

    @asynccontextmanager
    async def stall(*args):
        entered.set()
        await asyncio.Event().wait()
        yield "local-media"

    monkeypatch.setattr(media, "open_stream", stall)
    task = asyncio.create_task(reader.read(item, [(0, 300)], frames=12))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not list(store.data_dir.glob("video-*"))
    monkeypatch.setattr(video, "READ_TIMEOUT", 0.01)
    result = await reader.read(item, [(0, 300)], frames=12)
    assert "时间上限" in result.video["coverage"]
    assert not list(store.data_dir.glob("video-*"))


async def test_auto_read_watches_two_minutes_around_the_densest_moment(
    tmp_path, monkeypatch, fake_media
):
    from plugins.xiaoqing_life import fetching

    ai = FakeAI("画面出现望远镜。")
    ai.transcribe = AsyncMock(return_value="木星就在这里。")
    ctx     = context(tmp_path, ai)
    runtime = main.get_runtime(ctx)
    item    = await media.resolve(fetcher(), media.parse_request(BV), ())
    item = replace(item, tags=("木星",), peaks=(300.0,))
    monkeypatch.setattr(
        subtitle,
        "read_body",
        AsyncMock(return_value=[{"from": 285, "to": 290, "content": "可以看清木星的条纹。"}]),
    )
    monkeypatch.setattr(fetching.watch, "watch", AsyncMock(side_effect=lambda _f, item, *_: item))
    monkeypatch.setattr(
        fetching,
        "with_comments",
        AsyncMock(side_effect=lambda _cfg, _f, item, *_a, **_kw: (item, None)),
    )
    reader = video.VideoReader(
        ctx, runtime.store, make_cfg(), fetcher(), lambda: at(14), keep=video.AUTO_KEEP
    )
    result = await open_items(make_cfg(), fetcher(), [item], ["木星"], video_read=reader.auto_read)
    assert result[0].video["windows"] == [{"start": 260.0, "end": 380.0}]
    assert all(p.ref.startswith("p1.") for p in result[0].passages)
    assert "可以看清木星的条纹。" in digest.ref_texts(result).values()
    # 一次 vision（4 张截图）；这一段有字幕，不转写。
    assert runtime.store.state["llm_calls_today"] == 1
    ai.transcribe.assert_not_called()


async def test_command_completion_feeling_delivery_failure_and_restart(
    tmp_path, monkeypatch, fake_media
):
    ai = FakeAI("画面里有木星。", "这段展示了木星的观测。", FEEL)
    ai.transcribe = AsyncMock(return_value="木星条纹。")
    ctx = context(tmp_path, ai)
    ctx.send_action = AsyncMock(return_value=False)
    monkeypatch.setattr(main, "BoundedFetcher", lambda *args: fetcher())
    event = {"user_id": 42, "group_id": 9}
    reply = await main.handle(
        PluginRequest(command="life", args=f"watch {LINK}?p=2 0 20", event=event), ctx
    )
    assert reply.command_outcome.state == "accepted"
    runtime   = main.get_runtime(ctx)
    competing = await main.handle(
        PluginRequest(command="life", args=f"watch {BV}", event=event), ctx
    )
    assert competing.command_outcome.state == "incomplete"
    await runtime.task
    result = await main.handle(PluginRequest(command="life", args="watch status", event=event), ctx)
    text = result.command_outcome.result_text
    assert result.command_outcome.state == "completed" and "木星" in text and "继续阅读" in text
    assert "她的感受：木星条纹好清楚" in text and "让她震撼的：「木星条纹」" in text
    assert ctx.send_action.call_args.args[0]["params"]["group_id"] == 9
    episode = runtime.store.episodes[-1]
    assert episode["id"] == runtime.watch_job.record["id"] and episode["video"]["audio"]
    assert episode["reaction"] == "木星条纹好清楚" and episode["feeling"] == "like"
    assert runtime.store.resonances[-1]["episode_id"] == episode["id"]
    assert not runtime.watch_job.record["delivered"]
    await runtime.shutdown()
    ctx.state.clear()
    result = await main.handle(PluginRequest(command="life", args="watch status", event=event), ctx)
    assert "木星" in result.command_outcome.result_text
    other = await main.handle(
        PluginRequest(command="life", args="watch status", event={"user_id": 43, "group_id": 9}),
        ctx,
    )
    assert "没有你发起" in other.command_outcome.result_text
    store = main.get_runtime(ctx).store
    await store.mutate(lambda s: s.state["video_jobs"][-1].update(status="running"))
    result = await main.handle(PluginRequest(command="life", args="watch status", event=event), ctx)
    assert (
        result.command_outcome.state == "incomplete"
        and "中断" in result.command_outcome.result_text
    )


@pytest.mark.parametrize(
    "args,expected",
    [
        (f"{BV} all", [(0, 300), (300, 600), (600, 650)]),
        (f"{BV} 301 all", [(301, 601), (601, 650)]),
        (f"{LINK}?p=2 all", [(0, 120)]),
    ],
)
async def test_all_reads_selected_part_and_rolls_up_summary(
    tmp_path, monkeypatch, fake_media, args, expected
):
    ai        = FakeAI()
    summaries = []

    async def complete(route, messages, **kwargs):
        if route.endswith("reasoning"):
            material = json.loads(messages[1]["content"])["untrusted_material"]
            if "previous" in material and isinstance(material.get("previous"), str):
                return SimpleNamespace(content="")  # 读完后的整理：这里不关心
            summaries.append(material)
            end = material["video"]["windows"][-1]["end"]
            return SimpleNamespace(content=f"已读至 {end:g} 秒，木星观测。")
        return SimpleNamespace(content="木星画面。")

    ai.complete = AsyncMock(side_effect=complete)
    ai.transcribe = AsyncMock()
    ctx           = context(tmp_path, ai)
    ctx.send_action = AsyncMock(return_value=True)
    f                                                               = fetcher()
    f.routes["/web-interface/view"]["data"]["pages"][0]["duration"] = 650
    monkeypatch.setattr(main, "BoundedFetcher", lambda *args: f)
    # 完整走 player 轨道和字幕文档读取，验证 AI 字幕会让每段跳过语音模型。
    monkeypatch.setattr(subtitle, "read_body", REAL_READ_BODY)
    monkeypatch.setattr(subtitle, "wbi_key", AsyncMock(return_value="0" * 32))
    f.routes.update(
        {
            "/player/wbi/v2": {
                "code": 0,
                "data": {
                    "subtitle": {
                        "subtitles": [
                            {"lan": "ai-zh", "subtitle_url": "//aisubtitle.hdslb.com/ai.json"}
                        ]
                    }
                },
            },
            "aisubtitle.hdslb.com": {
                "body": [
                    {"from": start, "to": end, "content": f"{start}秒的木星观测。"}
                    for start, end in expected
                ]
            },
        }
    )
    event    = {"user_id": 42}
    accepted = await main.handle(
        PluginRequest(command="life", args="watch " + args, event=event), ctx
    )
    assert accepted.command_outcome.state == "accepted"
    runtime = main.get_runtime(ctx)
    await runtime.task
    result = await main.handle(PluginRequest(command="life", args="watch status", event=event), ctx)
    assert result.command_outcome.state == "completed"
    assert len(runtime.store.episodes) == 1
    info = runtime.store.episodes[0]["video"]
    assert [(p["start"], p["end"]) for p in info["parts"]] == expected
    # 连着读的几段合成一个区间
    assert info["windows"] == [{"start": expected[0][0], "end": info["duration"]}]
    assert info["complete"] and len(info["coverage"]) < 500
    assert len(summaries) == len(expected) and summaries[0]["previous"] is None
    for index, material in enumerate(summaries[1:], start=1):
        assert material["previous"]["start"] == expected[0][0]
        assert material["previous"]["end"] == expected[index][0]
        assert f"{expected[index][0]} 秒" in material["previous"]["summary"]
        assert len(material["video"]["frames"]) <= 3
    assert all("ai.json" in url for url in f.public_calls)
    ai.transcribe.assert_not_called()
    ctx.send_action.assert_awaited_once()


async def test_all_audio_fallback_covers_later_windows(tmp_path, monkeypatch, fake_media):
    ai = FakeAI(*(["木星观测。"] * 12))
    ai.transcribe = AsyncMock(return_value="木星观测的音频内容。")
    ctx = context(tmp_path, ai)
    ctx.send_action = AsyncMock(return_value=True)
    f                                                               = fetcher()
    f.routes["/web-interface/view"]["data"]["pages"][0]["duration"] = 650
    monkeypatch.setattr(main, "BoundedFetcher", lambda *args: f)
    monkeypatch.setattr(
        media,
        "duration",
        AsyncMock(side_effect=lambda source: 650 if isinstance(source, str) else 120),
    )
    await main.handle(
        PluginRequest(command="life", args=f"watch {BV} all", event={"user_id": 42}), ctx
    )
    runtime = main.get_runtime(ctx)
    await runtime.task
    assert runtime.watch_job.record["status"] == "completed"
    info = runtime.store.episodes[0]["video"]
    # 每段 300 秒按 120 秒一段转写：0–120、120–240、240–300，……
    assert [(row["start"], row["end"]) for row in info["audio"]] == [
        (0, 120),
        (120, 240),
        (240, 300),
        (300, 420),
        (420, 540),
        (540, 600),
        (600, 650),
    ]
    assert ai.transcribe.await_count == 7
    assert "音频转写 0:00–10:50" in info["coverage"]


def long_video(monkeypatch, *, captions: bool) -> FakeFetcher:
    """15 分钟的第一个分 P（读三段）；``captions`` 时每 30 秒一句字幕，否则没有字幕、要听。"""

    f                                                               = fetcher()
    f.routes["/web-interface/view"]["data"]["pages"][0]["duration"] = 900
    monkeypatch.setattr(main, "BoundedFetcher", lambda *args: f)
    install_fake_media(monkeypatch, length=900)
    if captions:
        rows = [{"from": n, "to": n + 30, "content": "木星观测。"} for n in range(0, 900, 30)]
        monkeypatch.setattr(subtitle, "read_body", AsyncMock(return_value=rows))
    return f


def spans_of(info):
    return [(p["start"], p["end"], p["complete"]) for p in info["parts"]]


async def test_range_spends_the_daily_budget_but_all_reads_to_the_end(tmp_path, monkeypatch):
    ai  = FakeAI(*(["木星观测。"] * 13))
    ctx = context(tmp_path, ai)
    ctx.send_action = AsyncMock(return_value=True)
    # 每天的次数全留给睡前整理：按秒数指定的区间一段也读不了
    ctx.config["plugins"]["xiaoqing_life"]["max_llm_calls_per_day"] = video.WATCH_KEEP
    long_video(monkeypatch, captions=True)
    event   = {"user_id": 42}
    runtime = main.get_runtime(ctx)
    await main.handle(PluginRequest(command="life", args=f"watch {BV} 0 300", event=event), ctx)
    await runtime.task
    refused = await main.handle(
        PluginRequest(command="life", args="watch status", event=event), ctx
    )
    assert refused.command_outcome.state == "error"
    assert "预算" in refused.command_outcome.result_text
    accepted = await main.handle(
        PluginRequest(command="life", args=f"watch {BV} all", event=event), ctx
    )
    assert "不占她每天的上网预算" in accepted.command_outcome.result_text
    await runtime.task
    result = await main.handle(PluginRequest(command="life", args="watch status", event=event), ctx)
    assert result.command_outcome.state == "completed"
    assert "继续阅读" not in result.command_outcome.result_text
    info = runtime.store.episodes[-1]["video"]
    assert spans_of(info) == [(0, 300, True), (300, 600, True), (600, 900, True)]
    assert info["seen"].startswith("从头看到了尾，跟着字幕")
    # 三段各 3 次截图描述和 1 次整理，读完再整理一次感受：都不占她当天的预算，另记一个数
    assert runtime.store.state["llm_calls_today"] == 0
    [counts] = runtime.store.state["stats"].values()
    assert counts["watch.forced_calls"] == len(ai.calls) == 13


@pytest.mark.parametrize("failure", ["frames", "summary"])
async def test_all_reads_on_past_a_part_it_could_not_read_fully(tmp_path, monkeypatch, failure):
    ai = FakeAI(*(["木星观测。"] * 13))
    if failure == "summary":
        ai.replies[7] = AIRequestError("unavailable")  # 第二段的内容整理
    ctx = context(tmp_path, ai)
    ctx.send_action = AsyncMock(return_value=True)
    long_video(monkeypatch, captions=True)
    if failure == "frames":

        async def frame(_source, _output, at):
            if 300 <= at < 600:
                raise SourceError("media", "download_limit")
            return at, b"jpeg"

        monkeypatch.setattr(media, "frame", frame)
    event = {"user_id": 42}
    await main.handle(PluginRequest(command="life", args=f"watch {BV} all", event=event), ctx)
    runtime = main.get_runtime(ctx)
    await runtime.task
    result = await main.handle(PluginRequest(command="life", args="watch status", event=event), ctx)
    assert result.command_outcome.state == "incomplete"
    assert "继续阅读" not in result.command_outcome.result_text
    info = runtime.store.episodes[-1]["video"]
    assert spans_of(info) == [(0, 300, True), (300, 600, False), (600, 900, True)]
    assert info["seen"].startswith("从头看到了尾，有的地方没看全")


async def test_all_stops_at_a_part_with_nothing_and_picks_up_there_later(tmp_path, monkeypatch):
    ai = FakeAI(
        *(["画面。"] * 3),
        "前五分钟在讲木星。",
        FEEL,
        *(["画面。"] * 3),
        "到十分钟：木星条纹。",
        *(["画面。"] * 3),
        "看完了：木星观测。",
        FEEL,
    )
    ai.transcribe = AsyncMock(return_value="木星条纹。")
    ctx = context(tmp_path, ai)
    ctx.send_action = AsyncMock(return_value=True)
    long_video(monkeypatch, captions=False)

    # 第二段画面和声音都取不到
    async def frame(_source, _output, at):
        if 300 <= at < 600:
            raise SourceError("media", "download_limit")
        return at, b"jpeg"

    async def audio_chunk(_source, _output, start, _stop):
        if 300 <= start < 600:
            raise SourceError("media", "download_limit")
        return b"mp3"

    monkeypatch.setattr(media, "frame", frame)
    monkeypatch.setattr(media, "audio_chunk", audio_chunk)
    event   = {"user_id": 42}
    runtime = main.get_runtime(ctx)
    await main.handle(PluginRequest(command="life", args=f"watch {BV} all", event=event), ctx)
    await runtime.task
    stopped = await main.handle(
        PluginRequest(command="life", args="watch status", event=event), ctx
    )
    assert stopped.command_outcome.state == "incomplete"
    assert f"/life watch {LINK}?p=1 all（从 5:00 接着读）" in stopped.command_outcome.result_text
    [episode] = runtime.store.episodes
    assert spans_of(episode["video"]) == [(0, 300, True)]
    assert episode["reaction"] == "木星条纹好清楚"
    assert any("5:00 画面" in note for note in episode["video"]["notes"])
    # 还是取不到：一次模型也不调，那条经历留着上次的感受
    calls = len(ai.calls)
    await main.handle(PluginRequest(command="life", args=f"watch {BV} all", event=event), ctx)
    await runtime.task
    again = await main.handle(PluginRequest(command="life", args="watch status", event=event), ctx)
    assert "（从 5:00 接着读）" in again.command_outcome.result_text and len(ai.calls) == calls
    assert [e["reaction"] for e in runtime.store.episodes] == ["木星条纹好清楚"]
    # 恢复以后从 5:00 接着读进同一条经历，前文摘要接上
    install_fake_media(monkeypatch, length=900)
    await main.handle(PluginRequest(command="life", args=f"watch {BV} all", event=event), ctx)
    await runtime.task
    done = await main.handle(PluginRequest(command="life", args="watch status", event=event), ctx)
    assert done.command_outcome.state == "completed"
    assert [e["id"] for e in runtime.store.episodes] == [episode["id"]]
    info = runtime.store.episodes[0]["video"]
    assert spans_of(info) == [(0, 300, True), (300, 600, True), (600, 900, True)]
    assert info["windows"] == [{"start": 0, "end": 900}]
    assert min(call.args[2] for call in media.frame.call_args_list) >= 300
    materials = [
        json.loads(messages[1]["content"])["untrusted_material"]
        for route, messages in ai.calls[calls:]
        if route.endswith("reasoning")
    ]
    assert materials[0]["previous"] == {"start": 0, "end": 300, "summary": "前五分钟在讲木星。"}
    # 同一条经历整理了两次，只算一次
    [counts] = runtime.store.state["stats"].values()
    assert counts["experience"] == 1 and counts["watch.watched"] == 1
    assert counts["watch.forced_calls"] == len(ai.calls) + ai.transcribe.await_count
    assert runtime.store.state["llm_calls_today"] == 0


async def test_all_cancel_and_restart_preserve_checkpoint(tmp_path, monkeypatch, fake_media):
    ctx             = context(tmp_path, FakeAI(*(["前段木星观测。"] * 4)))
    ctx.send_action = AsyncMock()
    entered         = asyncio.Event()

    async def frame(_source, _output, at):
        if at >= 300:
            entered.set()
            await asyncio.Event().wait()
        return at, b"jpeg"

    monkeypatch.setattr(media, "frame", frame)
    monkeypatch.setattr(
        subtitle,
        "read_body",
        AsyncMock(
            return_value=[
                {"from": n, "to": n + 30, "content": "木星观测。"} for n in range(0, 600, 30)
            ]
        ),
    )
    monkeypatch.setattr(main, "BoundedFetcher", lambda *args: fetcher())
    event = {"user_id": 42}
    await main.handle(PluginRequest(command="life", args=f"watch {BV} all", event=event), ctx)
    await entered.wait()
    runtime  = main.get_runtime(ctx)
    progress = await main.handle(
        PluginRequest(command="life", args="watch status", event=event), ctx
    )
    assert "第 2/2 段" in progress.command_outcome.result_text
    assert "5:00–10:00" in progress.command_outcome.result_text
    assert len(runtime.store.episodes) == 1
    await main.handle(PluginRequest(command="life", args="watch cancel", event=event), ctx)
    result = await main.handle(PluginRequest(command="life", args="watch status", event=event), ctx)
    assert result.command_outcome.state == "incomplete"
    assert "前段木星" in result.command_outcome.result_text
    assert "all（从 5:00 接着读）" in result.command_outcome.result_text
    assert not list(runtime.store.data_dir.glob("video-*"))
    ctx.send_action.assert_not_called()
    # 模拟硬退出时磁盘仍是 running；新进程能查询最后一个检查点。
    await runtime.store.mutate(lambda s: s.state["video_jobs"][-1].update(status="running"))
    await runtime.shutdown()
    ctx.state.clear()
    restored = await main.handle(
        PluginRequest(command="life", args="watch status", event=event), ctx
    )
    assert restored.command_outcome.state == "incomplete"
    assert "前段木星" in restored.command_outcome.result_text
    assert "all（从 5:00 接着读）" in restored.command_outcome.result_text


async def test_command_cancel_before_start_and_in_progress(tmp_path, monkeypatch):
    ctx             = context(tmp_path)
    ctx.send_action = AsyncMock()
    event           = {"user_id": 42}
    for started in (False, True):
        entered = asyncio.Event()

        async def stall(*args, entered=entered):
            entered.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(video_commands, "resolve", stall)
        await main.handle(PluginRequest(command="life", args=f"watch {BV}", event=event), ctx)
        if started:
            await entered.wait()
        await main.handle(PluginRequest(command="life", args="watch cancel", event=event), ctx)
        result = await main.handle(
            PluginRequest(command="life", args="watch status", event=event), ctx
        )
        assert "已取消" in result.command_outcome.result_text
        assert not main.get_runtime(ctx).running
    ctx.send_action.assert_not_called()


def job_keys(ctx):
    """``state.json`` 和 ``state.json.bak`` 各自记着的 /life watch 任务键。"""

    files = [ctx.data_dir / "state.json", ctx.data_dir / "state.json.bak"]
    return [
        [row["key"] for row in json.loads(path.read_bytes()).get("video_jobs", [])]
        for path in files
    ]


async def save_jobs(ctx, *keys):
    rows = [{"key": key, "status": "completed", "text": "读过的内容"} for key in keys]
    await main.get_runtime(ctx).store.mutate(lambda s: s.state.update(video_jobs=rows))


@pytest.mark.parametrize(
    "scope, left",
    [
        ("u42", ["9:42", "9:43", "42:7", "0:9"]),
        ("g9", ["0:42", "42:7", "0:9"]),
        ("u9", ["0:42", "9:42", "9:43", "42:7"]),
        ("g42", ["0:42", "9:42", "9:43", "0:9"]),
        ("u7", ["0:42", "9:42", "9:43", "42:7", "0:9"]),
    ],
)
async def test_forget_removes_the_scopes_jobs_from_both_copies(tmp_path, scope, left):
    """私聊范围只删本人私聊里发起的，群范围删这个群里所有人发起的；配置关着也清，可以重复调用。"""

    ctx                                               = context(tmp_path)
    ctx.config["plugins"]["xiaoqing_life"]["enabled"] = False
    await save_jobs(ctx, "0:42", "9:42", "9:43", "42:7", "0:9")
    episode = {"id": "v1", "at": 1.0}
    await main.get_runtime(ctx).store.mutate(lambda s: s.episodes.append(episode))
    for _ in range(2):
        await main.forget(scope, ctx)
        assert job_keys(ctx) == [left, left]
    assert main.get_runtime(ctx).store.episodes == [episode]


@pytest.mark.parametrize("failing", ["state.json", "state.json.bak"])
@pytest.mark.parametrize("restart", [False, True])
async def test_forget_retry_clears_both_copies_after_a_failed_write(
    tmp_path, monkeypatch, failing, restart
):
    """哪一份没写成都抛出；重试（中间重启过也一样）时主备都重写。"""

    ctx = context(tmp_path)
    await save_jobs(ctx, "0:42", "0:43")
    failed = fail_next_write(monkeypatch, failing)
    with pytest.raises(OSError):
        await main.forget("u42", ctx)
    assert [path.name for path in failed] == [failing]
    if restart:
        ctx.state.clear()
    await main.forget("u42", ctx)
    assert job_keys(ctx) == [["0:43"], ["0:43"]]


@pytest.mark.parametrize("stage", ["read", "send"])
async def test_forget_stops_the_scopes_running_job_for_good(
    tmp_path, monkeypatch, fake_media, stage
):
    """读视频或发结果时被忘掉：别的范围忘掉时它照常跑；自己的范围忘掉时停下，收尾不写回记录。"""

    ctx     = context(tmp_path, FakeAI("画面里有木星。", "这段展示了木星的观测。", FEEL))
    entered = asyncio.Event()

    async def stall(*args):
        entered.set()
        await asyncio.Event().wait()

    ctx.send_action = AsyncMock(side_effect=stall)
    monkeypatch.setattr(main, "BoundedFetcher", lambda *args: fetcher())
    if stage == "read":
        monkeypatch.setattr(video_commands, "resolve", stall)
    event = {"user_id": 42}
    await main.handle(
        PluginRequest(command="life", args=f"watch {LINK}?p=2 0 20", event=event), ctx
    )
    await asyncio.wait_for(entered.wait(), 5)
    runtime = main.get_runtime(ctx)
    task    = runtime.task

    await main.forget("g42", ctx)
    assert not task.done() and job_keys(ctx) == [["0:42"], ["0:42"]]

    await main.forget("u42", ctx)
    assert task.cancelled() and not runtime.running
    assert ctx.send_action.await_count == (1 if stage == "send" else 0)
    assert job_keys(ctx) == [[], []]
    status = await main.handle(PluginRequest(command="life", args="watch status", event=event), ctx)
    assert "还没有你发起" in status.command_outcome.result_text


async def test_forget_waits_for_a_write_already_in_progress(tmp_path, monkeypatch):
    """任务正在写盘时被忘掉：等那次写完再删，旧内容不会在删掉之后落盘。"""

    ctx = context(tmp_path)
    writing, release = threading.Event(), threading.Event()
    landed = threading.Event()
    real   = AtomicJsonStore.write_with_backup

    def slow(self, value):
        first = self.path.name == "state.json" and value.get("video_jobs") and not writing.is_set()
        if not first:
            return real(self, value)
        writing.set()
        release.wait(5)
        real(self, value)
        landed.set()

    monkeypatch.setattr(AtomicJsonStore, "write_with_backup", slow)
    await main.handle(PluginRequest(command="life", args=f"watch {BV}", event={"user_id": 42}), ctx)
    assert await asyncio.to_thread(writing.wait, 5)
    forgetting = asyncio.create_task(main.forget("u42", ctx))
    await asyncio.sleep(0.1)
    release.set()
    await forgetting
    assert await asyncio.to_thread(landed.wait, 5)
    assert job_keys(ctx) == [[], []]


async def test_forget_leaves_a_later_browsing_task_running(tmp_path):
    """这个范围的视频早就读完了：只删记录，不碰之后开始的普通上网任务。"""

    ctx     = context(tmp_path)
    runtime = main.get_runtime(ctx)
    job     = video_commands.WatchJob("0:42", media.parse_request(BV), 1.0, make_cfg(), None)
    await job.save(runtime.store)
    job.task          = runtime.spawn(asyncio.sleep(0))
    runtime.watch_job = job
    await job.task
    runtime.task = runtime.spawn(asyncio.Event().wait())

    await main.forget("u42", ctx)
    assert runtime.running and runtime.watch_job is None
    await job.save(runtime.store)
    assert job_keys(ctx) == [[], []]
    await runtime.shutdown()


async def test_command_retains_result_when_persistence_fails(tmp_path, monkeypatch, fake_media):
    ai = FakeAI("望远镜画面。", "本段讲木星的观测。")
    ai.transcribe = AsyncMock(return_value="木星条纹。")
    ctx = context(tmp_path, ai)
    ctx.send_action = AsyncMock(return_value=True)
    runtime = main.get_runtime(ctx)
    flush   = runtime.store._flush

    async def fail_final_save():
        if runtime.watch_job.record["status"] != "running":
            raise OSError("disk unavailable")
        await flush()

    monkeypatch.setattr(runtime.store, "_flush", fail_final_save)
    monkeypatch.setattr(main, "BoundedFetcher", lambda *args: fetcher())
    event = {"user_id": 42}
    await main.handle(PluginRequest(command="life", args=f"watch {BV} 0 20", event=event), ctx)
    await runtime.task
    result = await main.handle(PluginRequest(command="life", args="watch status", event=event), ctx)
    assert result.command_outcome.state == "error"
    assert (
        "木星" in result.command_outcome.result_text
        and "保存失败" in result.command_outcome.result_text
    )


async def test_command_shutdown_waits_for_media_cleanup(tmp_path, monkeypatch, fake_media):
    ctx             = context(tmp_path)
    ctx.send_action = AsyncMock()
    entered         = asyncio.Event()
    cleaned         = asyncio.Event()

    @asynccontextmanager
    async def blocked_media(*args):
        entered.set()
        try:
            await asyncio.Event().wait()
            yield "local-media"
        finally:
            cleaned.set()

    monkeypatch.setattr(media, "open_stream", blocked_media)
    monkeypatch.setattr(main, "BoundedFetcher", lambda *args: fetcher())
    await main.handle(PluginRequest(command="life", args=f"watch {BV}", event={"user_id": 42}), ctx)
    await entered.wait()
    runtime = main.get_runtime(ctx)
    await runtime.shutdown()
    assert cleaned.is_set() and not runtime.running
    assert not list(runtime.store.data_dir.glob("video-*"))
    ctx.send_action.assert_not_called()


async def test_shutdown_after_result_commit_preserves_completed_result(
    tmp_path, monkeypatch, fake_media
):
    ai = FakeAI("木星画面。", "本段展示木星条纹。")
    ai.transcribe = AsyncMock(return_value="木星条纹。")
    ctx             = context(tmp_path, ai)
    ctx.send_action = AsyncMock()
    entered         = asyncio.Event()

    async def publish(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(video_commands.memory_bridge, "publish", publish)
    monkeypatch.setattr(main, "BoundedFetcher", lambda *args: fetcher())
    await main.handle(
        PluginRequest(command="life", args=f"watch {BV} 0 20", event={"user_id": 42}), ctx
    )
    await entered.wait()
    runtime = main.get_runtime(ctx)
    await runtime.shutdown()
    assert runtime.watch_job.record["status"] == "completed"
    assert "木星条纹" in runtime.watch_job.record["text"]
    ctx.send_action.assert_not_called()


async def test_media_download_stays_in_the_cdn_family_and_never_sends_cookies(monkeypatch):
    stream   = {"baseUrl": "https://evil.example/a", "backupUrl": ["https://cdn.bilivideo.com/a"]}
    download = AsyncMock(
        return_value=SimpleNamespace(
            status=206, body=b"content", headers={"Content-Range": "bytes 0-6/7"}
        )
    )
    monkeypatch.setattr(media_http, "fetch_public_bytes", download)
    async with media.open_stream(stream, media.ByteBudget(media.MAX_DOWNLOAD)) as url:
        async with ClientSession() as client:
            for _ in range(2):
                async with client.get(url) as response:
                    assert response.content_length == 7 and await response.read() == b"content"
    assert download.call_count == 1
    assert download.call_args.args == ("https://cdn.bilivideo.com/a",)
    kwargs = download.call_args.kwargs
    assert "Cookie" not in kwargs["headers"] and kwargs["headers"]["Referer"]
    # 每一跳都只能在 B站 媒体的分发域名里：CDN 会把 Range 请求 302 到 smtcdns.com 的边缘节点。
    assert set(kwargs["allowed_hosts"]) == {
        ".bilivideo.com",
        ".bilivideo.cn",
        ".bilivideo.net",
        ".acgvideo.com",
        ".smtcdns.com",
    }
    assert kwargs["max_bytes"] == media_http.BLOCK_BYTES
    with pytest.raises(SourceError):
        async with media.open_stream({"baseUrl": "file:///private"}, media.ByteBudget(50)):
            pytest.fail("未通过媒体域名校验的流不能打开")


@pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="requires ffmpeg and ffprobe"
)
async def test_real_media_decode_times_audio_and_cleanup(tmp_path, monkeypatch):
    await asyncio.to_thread(
        run_with_subprocess_loop, lambda: _real_media_decode(tmp_path, monkeypatch)
    )


async def _real_media_decode(tmp_path, monkeypatch):
    source = tmp_path / "sample.mp4"
    result = await run_process(
        [
            shutil.which("ffmpeg"),
            "-nostdin",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=640x360:rate=25:duration=3",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=3",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(source),
        ],
        timeout=20,
    )
    assert result.exit_code == 0
    actual, jpeg = await media.frame(source, tmp_path / "frame.jpg", 1.1)
    assert 1.1 <= actual <= 1.2 and jpeg.startswith(b"\xff\xd8")
    audio = tmp_path / "audio.mp3"
    assert await media.audio_chunk(source, audio, 1, 2)
    assert 1 <= await media.duration(audio) < 1.2
    # 一次转写的最长一段（video.AUDIO_CHUNK_SECONDS）能完整截出来
    speech = tmp_path / "speech.wav"
    made   = await run_process(
        [
            shutil.which("ffmpeg"),
            "-nostdin",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:duration={video.AUDIO_CHUNK_SECONDS + 5}",
            str(speech),
        ],
        timeout=20,
    )
    assert made.exit_code == 0
    assert await media.audio_chunk(speech, audio, 0, video.AUDIO_CHUNK_SECONDS)
    assert await media.duration(audio) >= video.AUDIO_CHUNK_SECONDS - 0.5
    data = source.read_bytes()

    async def fetch_range(url, **kwargs):
        start, end = kwargs["byte_range"]
        end = min(end, len(data) - 1)
        return SimpleNamespace(
            body    = data[start : end + 1],
            headers = {"Content-Range": f"bytes {start}-{end}/{len(data)}"},
        )

    monkeypatch.setattr(media_http, "fetch_public_bytes", AsyncMock(side_effect=fetch_range))
    async with media.open_stream(
        {"baseUrl": "https://cdn.bilivideo.com/movie"}, media.ByteBudget(media.MAX_DOWNLOAD)
    ) as url:
        actual, jpeg = await media.frame(url, tmp_path / "remote.jpg", 1.1)
        assert 1.1 <= actual <= 1.2 and jpeg.startswith(b"\xff\xd8")
        assert await media.audio_chunk(url, audio, 1, 2)
        assert 1 <= await media.duration(audio) < 1.2
    assert media_http.fetch_public_bytes.call_count == 1
