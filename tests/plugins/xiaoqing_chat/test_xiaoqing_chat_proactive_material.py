"""主动开口手里的东西：推送全文和配图、当天小事的细节、前几次说过的话和有没有人接、这个群聊到才去搜的事、
群的账本里递来的素材（说出后报给账本，三小时过完按这期间别人说的话再报一次接了还是推开；起草期间账本
关了时不发）。

整段流程从定时任务的处理函数进入（现场搭建在 ``xiaoqing_chat_test_support`` 里）：真实的聊天记录、
推送记录、统一记忆、主动素材账本和投递回执，边界上只有剧本模型、网上生活能力和假时钟。
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image

import tests.helpers.xiaoqing_chat_test_support as _fixture_support
from core.ai import AICompletionResult
from plugins.xiaoqing_chat import main as chat_main
from plugins.xiaoqing_chat.config.config import XiaoQingChatConfig
from plugins.xiaoqing_chat.life import online, proactive, push_log
from plugins.xiaoqing_chat.life.daily_life import DayEvent, DayRecord, day_key
from plugins.xiaoqing_chat.life.proactive_state import ProactiveRecord
from plugins.xiaoqing_chat.life.push_log import Push, PushLogStore
from plugins.xiaoqing_chat.llm.gateway import LLMError
from plugins.xiaoqing_chat.memory.memory import StoredMessage
from plugins.xiaoqing_chat.runtime_state import ChatRuntime, ChatRuntimeState
from plugins.xiaoqing_chat.utils.wall_clock import local_datetime
from plugins.xiaoqing_companion import ledger as companion_ledger
from plugins.xiaoqing_memory.model import Note
from plugins.xiaoqing_memory.scopes import group_subject
from tests.helpers.assertions import logged_events
from tests.helpers.companion_test_support import CompanionHarness
from tests.helpers.xiaoqing_chat_memory_test_support import MemoryHarness, put_history
from tests.helpers.xiaoqing_chat_test_support import (
    HOUR,
    NOW,
    SCENE_IDS,
    bot_message,
    commit,
    deliver,
    group_run,
    settle_chat_background,
)

mock_context        = _fixture_support.mock_context
clock               = _fixture_support.clock
no_swallowed_errors = _fixture_support.no_swallowed_errors


def _user(text: str, ts: float, name: str = "阿梨") -> StoredMessage:
    return StoredMessage(role="user", name=name, ts=ts, user_id=77, content=text)


def _runtime() -> ChatRuntime:
    return ChatRuntime(XiaoQingChatConfig.model_validate({"proactive": {"enabled": True}}), [])


class _Vision:
    """识图路由的替身（经 ``secrets["_ai"]`` 递进去）：记下每次调用，答一段文字或抛错。"""

    def __init__(self, answer: str | Exception) -> None:
        self.answer                      = answer
        self.calls: list[dict[str, Any]] = []

    async def complete(self, route: str, messages: list[dict[str, Any]], **kwargs: Any) -> Any:
        self.calls.append({"route": route, "messages": messages, **kwargs})
        if isinstance(self.answer, Exception):
            raise self.answer
        return AICompletionResult(
            response={"choices": [{"message": {"content": self.answer}, "finish_reason": "stop"}]},
            profile="vision",
            provider="scripted",
            model="scripted-vision",
            finish_reason="stop",
            attempts=1,
        )


# ---- 推送记录 ---------------------------------------------------------------------------------


def test_image_paths_take_only_local_files() -> None:
    message = [
        {"type": "image", "data": {"file": "file:///C:/data/apod/a%20b.jpg"}},
        {"type": "text", "data": {"text": "标题"}},
        {"type": "image", "data": {"file": "file:///tmp/quake.jpg"}},
        {"type": "image", "data": {"file": "https://example.com/x.jpg"}},
        {"type": "image", "data": {"file": "base64://AAAA"}},
    ]
    assert push_log.image_paths(message) == ("C:/data/apod/a b.jpg", "/tmp/quake.jpg")
    assert push_log.image_paths("纯文本") == () and push_log.image_paths(None) == ()


def test_push_log_keeps_recent_full_text_per_chat_and_survives_reload(tmp_path) -> None:
    store = PushLogStore()
    store.bind(tmp_path)
    store.append("g1", Push(ts=NOW - 40 * HOUR, source="apod", local_id="m0", text="前天的图"))
    for n in range(1, 9):
        store.append(
            "g1", Push(ts=NOW - (9 - n) * 60, source="codex", local_id=f"m{n}", text="长文" * 2000)
        )
    store.append("g2", Push(ts=NOW, source="github", local_id="m1", text="别的群"))
    again = PushLogStore()
    again.bind(tmp_path)
    kept = again.since("g1", 0.0)
    assert [p.local_id for p in kept] == [f"m{n}" for n in range(3, 9)]  # 每个会话留最近 6 条
    assert len(kept[0].text) == push_log.MAX_TEXT_CHARS
    assert [p.local_id for p in again.since("g1", NOW - 3 * 60)] == ["m7", "m8"]
    assert [p.text for p in again.since("g2", 0.0)] == ["别的群"]
    again.set_image_note("g1", kept[-1], "图上是一片星系")
    reloaded = PushLogStore()
    reloaded.bind(tmp_path)
    assert reloaded.since("g1", 0.0)[-1].image_note == "图上是一片星系"


@pytest.mark.asyncio
async def test_looking_at_a_push_image_goes_through_the_vision_route(tmp_path) -> None:
    picture = tmp_path / "apod.png"
    Image.new("RGB", (2400, 1200), "navy").save(picture)
    push = Push(ts=NOW, source="apod", local_id="m1", text="NGC 206", images=(str(picture),))
    llm    = _runtime().cfg.llm_config("vision")
    vision = _Vision("画面是一片 斜着的星系\n右上偏亮")
    note = await push_log.look_at_images(push, secrets={"_ai": vision}, llm=llm)
    assert note == "画面是一片 斜着的星系 右上偏亮"
    (call,) = vision.calls
    assert call["route"] == "vision" and call["required_modalities"] == ("text", "image")
    _, image = call["messages"][0]["content"]
    assert image["image_url"]["url"].startswith("data:image/jpeg;base64,")
    # 图没了、不是图片或模型不可用：当作没有图
    unused = _Vision("不该被问")
    for broken in (
        Push(ts=NOW, source="apod", local_id="m2", text="x", images=(str(tmp_path / "gone.jpg"),)),
        Push(ts=NOW, source="apod", local_id="m3", text="x"),
    ):
        assert await push_log.look_at_images(broken, secrets={"_ai": unused}, llm=llm) == ""
    assert unused.calls == []
    down = _Vision(LLMError("down"))
    assert await push_log.look_at_images(push, secrets={"_ai": down}, llm=llm) == ""


@pytest.mark.asyncio
async def test_push_notices_give_full_text_and_what_the_picture_shows(
    mock_context, tmp_path
) -> None:
    picture = tmp_path / "apod.png"
    Image.new("RGB", (64, 48), "navy").save(picture)

    def pushes(state: ChatRuntimeState) -> None:
        state.push_log.append(
            "g42", Push(ts=NOW - 8 * HOUR, source="github", local_id="m1", text="昨晚的趋势")
        )
        state.push_log.append(
            "g42",
            Push(
                ts       = NOW - 3 * HOUR,
                source   = "apod",
                local_id = "m2",
                text     = "NGC 206 and the Star Clouds of Andromeda\n" + "正文" * 300,
                images   = (str(picture),),
            ),
        )

    history = [
        _user("晚上吃啥", NOW - 9 * HOUR),
        bot_message("NGC 206…（内容较长，只记下开头）", NOW - 3 * HOUR, source="apod"),
    ]
    run = await group_run(
        mock_context,
        tmp_path,
        history,
        reply                    = '{"decision":"skip"}',
        vision                   = "一片斜着的星系，右上偏亮",
        seed                     = pushes,
        retry_after_skip_minutes = 0,
    )
    material = run.draft_material()
    assert "（apod 推送）NGC 206 and the Star Clouds of Andromeda" in material
    assert "昨晚的趋势" not in material  # 六小时前的不算
    assert (
        "正文正文" in material and material.count("只记下开头") == 1
    )  # 推送给全文，只有聊天记录里是截断的
    assert "配图里看到的：一片斜着的星系，右上偏亮" in material
    assert len(run.model.calls_of("vision")) == 1

    # 下一次起草：同样的推送材料，图不再看一遍，看到的内容存在推送记录里。
    assert await chat_main.scheduled_proactive(mock_context) == []
    assert run.model.calls_of("reply")[1].messages[1]["content"] == material
    assert len(run.model.calls_of("vision")) == 1, "图只看一遍，看到的内容存进推送记录"
    assert (
        run.state.push_log.since("g42", NOW - 4 * HOUR)[-1].image_note == "一片斜着的星系，右上偏亮"
    )

    # 她接过话之后的推送才算
    spoken = [
        *history[:1],
        history[1],
        bot_message("这张好看", NOW - 2.5 * HOUR),
        _user("确实", NOW - 2 * HOUR),
    ]
    run = await group_run(
        mock_context, tmp_path, spoken, reply='{"decision":"skip"}', vision="不该被问", seed=pushes
    )
    assert "（apod 推送）" not in run.draft_material() and run.model.calls_of("vision") == []


# ---- 前几次主动说的话 -------------------------------------------------------------------------


def test_feedback_block_shows_who_picked_up_each_earlier_line() -> None:
    record = ProactiveRecord(
        recent=(
            (NOW - 5 * 86400, "太久以前的"),
            (NOW - 50 * HOUR, "聊天记录翻不到的那句"),
            (NOW - 26 * HOUR, "昨天分享的歌单"),
            (NOW - 4 * HOUR, "今天说的作业"),
        )
    )
    history = [
        _user("早", NOW - 30 * HOUR),
        bot_message("昨天分享的歌单", NOW - 26 * HOUR),
        _user("隔了半天才说话", NOW - 20 * HOUR),
        bot_message("今天说的作业", NOW - 4 * HOUR),
        _user(
            "都有什么作业呀，说来听听，是不是又拖到最后一天才写的那种", NOW - 4 * HOUR + 30, "鱼丸"
        ),
    ]
    block = proactive.feedback_block(record, history, now=NOW)
    lines = block.splitlines()
    assert lines[0] == proactive._FEEDBACK_HEADER and len(lines) == 4
    assert "太久以前的" not in block
    assert lines[1].endswith("聊天记录翻不到的那句")  # 记录已经翻不到：只列原话
    assert lines[2].endswith("昨天分享的歌单（没人接）")
    assert "今天说的作业（鱼丸接了：都有什么作业呀" in lines[3] and len(lines[3]) < 90
    assert proactive.feedback_block(ProactiveRecord(), history, now=NOW) == ""


def test_spoken_lines_are_recorded_and_capped(tmp_path) -> None:
    state = ChatRuntimeState()
    state.proactive_state.bind(tmp_path)
    for n in range(7):
        state.proactive_state.record("g1", ts=NOW + n, day="d", text=f"第{n}句" + "长" * 300)
    state.proactive_state.record("g1", ts=NOW + 9, day="d")  # 没带原话的不记
    again = ChatRuntimeState()
    again.proactive_state.bind(tmp_path)
    recent = again.proactive_state.get("g1").recent
    assert [text[:3] for _, text in recent] == ["第2句", "第3句", "第4句", "第5句", "第6句"]
    assert all(len(text) == 200 for _, text in recent) and recent[-1][0] == NOW + 6


# ---- 候选 -------------------------------------------------------------------------------------


class _Life:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows                           = rows
        self.requests: list[dict[str, Any]] = []

    async def turn_context(self, payload: dict[str, Any]) -> Any:
        self.requests.append(payload)
        return {"version": 1, "share_candidates": self.rows}


@pytest.mark.asyncio
async def test_share_candidates_carry_the_groups_topics_and_the_heard_here_mark() -> None:
    rows = [
        {"episode_id": f"e{n}", "line": "讲" * 900, "topics": ["猫"], "heard_here": n == 0}
        for n in range(8)
    ]
    life = _Life(rows)
    context = SimpleNamespace(capabilities=SimpleNamespace(life_context=life))
    topics = [{"topic": f"话题{n}", "keywords": []} for n in range(25)]
    found  = await online.fetch_share_candidates(
        context, _runtime(), exclude_ids=["e9"], topics=topics
    )
    assert [c["episode_id"] for c in found] == [f"e{n}" for n in range(6)]
    assert [c["heard_here"] for c in found[:2]] == [True, False] and len(found[0]["line"]) == 700
    request = life.requests[0]
    assert request["mode"] == "proactive" and request["is_private"] is False
    assert len(request["topics"]) == 20 and request["exclude_ids"] == ["e9"]
    # 私聊不带话题词
    await online.fetch_share_candidates(context, _runtime(), exclude_ids=[])
    assert "topics" not in life.requests[1] and "is_private" not in life.requests[1]


# ---- 起草时她看到的全部材料 -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_group_draft_sees_everything_she_has_and_the_line_is_remembered(
    mock_context, tmp_path
) -> None:
    history = [
        *[_user(f"第{n}句群聊", NOW - 30 * HOUR + n) for n in range(30)],
        bot_message("昨天分享的歌单", NOW - 26 * HOUR),
        _user("NapCat 删库了", NOW - 5 * HOUR, "鱼丸"),
        bot_message("APOD 开头…（内容较长，只记下开头）", NOW - 2 * HOUR, source="apod"),
    ]
    moment  = local_datetime(NOW)
    minute  = moment.hour * 60 + moment.minute
    harness = MemoryHarness(tmp_path / "memory")
    harness.store.put_notes(
        "g42",
        [
            Note(
                id          = "ngroup",
                kind        = "group.fact",
                scope       = "g42",
                subject     = group_subject("g42"),
                text        = "这个群常聊的：QQ 机器人、显卡",
                created_at  = NOW,
                observed_at = NOW,
            )
        ],
    )
    topics = [{"topic": "NapCat 删库", "keywords": ["NapCat"]}]
    harness.store.update_scope(
        "g42", topics=[{**topic, "usage": "normal", "at": NOW} for topic in topics]
    )

    def seed(state: ChatRuntimeState) -> None:
        state.daily_life.save(
            DayRecord(
                day    = day_key(moment),
                events = (
                    DayEvent(max(0, minute - 30), "午饭打了糖醋里脊", "排到我正好是最后一份"),
                    DayEvent(min(1439, minute + 60), "晚上去社团", "还没发生"),
                ),
            ),
            now=moment,
        )
        state.push_log.append(
            "g42",
            Push(ts=NOW - 2 * HOUR, source="apod", local_id="m9", text="APOD 全文" + "x" * 500),
        )
        state.proactive_state.record(
            "g42", ts=NOW - 26 * HOUR, day="2020-01-01", text="昨天分享的歌单"
        )

    life = _Life(
        [
            {
                "episode_id": "e7",
                "line"      : "今天 07:44 在B站搜东西，点开了「后路」（听群里在聊「NapCat 删库」才去搜的），评论区有一句：「给AI配刹车」",
                "topics"    : ["QQ机器人"],
                "heard_here": True,
            }
        ]
    )
    draft = "鱼丸 上次说的 NapCat，我搜到个留后路的 https://b23.tv/x"
    run   = await group_run(
        mock_context,
        tmp_path,
        history,
        reply   = '{"decision":"send","text":"' + draft + '","life_ref":1}',
        checker = '{"decision":"send","reason":"有出处"}',
        life    = life,
        harness = harness,
        seed    = seed,
        config  = {"life": {"enable_daily_life": True}},
    )
    assert run.delivery is not None
    assert life.requests[0]["topics"] == topics and life.requests[0]["is_private"] is False
    material = run.draft_material()
    assert "1. 今天 07:44 在B站搜东西" in material and "「给AI配刹车」" in material
    assert "- " in material and "午饭打了糖醋里脊（排到我正好是最后一份）" in material
    assert "晚上去社团" not in material
    assert "这个群常聊的：QQ 机器人、显卡" in material
    assert "（apod 推送）APOD 全文xxxx" in material and material.count("只记下开头") == 1
    assert "昨天分享的歌单（没人接）" in material
    assert "第0句群聊" in material, "最近群聊给到四十条，看得到更早聊过什么"
    judged = run.model.calls_of("checker")[0].messages[1]["content"]
    assert f"她准备发：{draft}\n\n她自报这句话说到了：上网看到的事第1件。" in judged
    await commit(run)
    record = run.state.proactive_state.get("g42")
    assert record.shared_life_ids == ("e7",)
    assert [text for _, text in record.recent] == ["昨天分享的歌单", draft]


# ---- 群的账本里递来的素材 ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_group_offers_reach_the_draft_and_the_judge_and_are_spoken_once_delivered(
    mock_context, tmp_path
) -> None:
    companion = CompanionHarness(tmp_path / "companion", "g42")
    meeting   = await companion.offer(
        "g42",
        "组会改到周四",
        source = "calendar_demo",
        detail = "原定周三的组会改到周四下午 3 点，地点不变",
        due_at = NOW + 2 * 86400,
    )
    deadline = await companion.offer("g42", "望远镜申请截止")
    draft    = "组会挪到周四下午三点了，别跑空，明天我也去"
    harness  = MemoryHarness(tmp_path / "memory")
    run      = await group_run(
        mock_context,
        tmp_path,
        [_user("晚上吃啥", NOW - 3 * HOUR)],
        reply     = '{"decision":"send","text":"' + draft + '","offer_refs":[1]}',
        checker   = '{"decision":"send","reason":"有出处"}',
        reasoning = '{"self":[{"kind":"plan","text":"周四下午去组会","hours":24}]}',
        harness   = harness,
        companion = companion,
        config    = {"life": {"enable_self_timeline": True}},
    )
    assert run.delivery is not None
    material = run.draft_material()
    assert "1. 组会改到周四（来自 calendar_demo，时间：" in material
    assert "原定周三的组会改到周四下午 3 点，地点不变" in material
    assert "2. 望远镜申请截止（来自 mail_demo）" in material and "offer_refs" in material
    judged = run.model.calls_of("checker")[0].messages[1]["content"]
    assert judged.startswith(f"{material}\n\n她准备发：{draft}\n\n"), (
        "自检看到的就是起草时的那份素材原文"
    )
    assert "她自报这句话说到了：递来的事「组会改到周四」。" in judged
    assert [offer["id"] for offer in companion.ledger("g42")["inbox"]] == [meeting, deadline]

    await commit(run)
    book = companion.ledger("g42")
    assert [offer["id"] for offer in book["inbox"]] == [deadline]
    assert [said["id"] for said in book["spoken"]] == [meeting]
    assert book["outcomes"]["calendar_demo"]["reply_needed"] == {
        "spoken"  : 1,
        "engaged" : 0,
        "declined": 0,
    }
    # 带着素材起草的这条不交给生活记录抽取
    assert run.model.calls_of("reasoning") == []
    assert harness.notes("global", "g42", kinds=("self.plan",)) == []


def _reaction_checker(answers: list[dict[str, dict[str, str]] | Exception | None]) -> Any:
    """checker 路由的替身：发送前自检一律放行；判断别人说的话对素材的态度时，第 n 次按 ``answers[n]``（用完
    后重复最后一个）作答。是异常时抛出，是 None 时回一句读不懂的话；否则是“别人说的一句话 → 这句对哪件事
    （按标题）是什么态度”：交来的材料里有的按先后逐句看，同一件事以后说的为准，哪句都没说到的那件是无关。"""

    asked: list[int] = []

    def checker(call: Any) -> str:
        if "说到的事：" not in call.text:
            return '{"decision":"send","reason":"x"}'
        answer = answers[min(len(asked), len(answers) - 1)]
        asked.append(1)
        if isinstance(answer, Exception):
            raise answer
        if answer is None:
            return "看不太出来"
        material = call.messages[-1]["content"]
        listed = re.findall(r"^(\d+)\. (.+)$", material, flags=re.MULTILINE)
        stances = dict.fromkeys((title for _n, title in listed), "unrelated")
        for line in sorted((line for line in answer if line in material), key=material.index):
            stances.update(answer[line])
        return json.dumps({n: stances[title] for n, title in listed}, ensure_ascii=False)

    return checker


def _asked(run: Any) -> list[Any]:
    """checker 被问别人说的话对素材是什么态度的那几次。"""

    return [call for call in run.model.calls_of("checker") if "说到的事：" in call.text]


@pytest.mark.asyncio
@pytest.mark.parametrize(("reply_after", "engaged"), [(2 * HOUR, 1), (4 * HOUR, 0)])
async def test_spoken_offers_count_as_engaged_only_for_a_reply_within_three_hours(
    mock_context, tmp_path, clock, reply_after, engaged
) -> None:
    """三小时的窗口关上后结算：窗口里有人说了话的问一次 checker；窗口里没人说话的（这句在窗口之后）不问
    模型，直接结算。结局只报一次，结算后不再问。"""

    companion = CompanionHarness(tmp_path / "companion", "g42")
    await companion.offer("g42", "组会改到周四")
    run = await group_run(
        mock_context,
        tmp_path,
        [_user("晚上吃啥", NOW - 3 * HOUR)],
        reply     = '{"decision":"send","text":"组会改到周四了","offer_refs":[1]}',
        checker   = _reaction_checker([{"收到": {"组会改到周四": "engaged"}}]),
        companion = companion,
    )
    await commit(run)

    clock.advance(reply_after)
    put_history(run.state, "g42", [_user("收到", clock.now)])
    clock.advance(HOUR + 20 * 60)
    assert await chat_main.scheduled_proactive(mock_context) == []
    counts = companion.ledger("g42")["outcomes"]["mail_demo"]["reply_needed"]
    assert counts == {"spoken": 1, "engaged": engaged, "declined": 0}
    assert len(_asked(run)) == engaged
    assert run.state.proactive_state.get("g42").spoken_offers == ()
    # 结局只报一次：之后的检查不再报，也不再问
    clock.advance(HOUR)
    await chat_main.scheduled_proactive(mock_context)
    assert companion.ledger("g42")["outcomes"]["mail_demo"]["reply_needed"] == counts
    assert len(_asked(run)) == engaged


async def _brief_and_paper(mock_context, tmp_path, checker: Any) -> tuple[Any, CompanionHarness]:
    """一条群消息里同时说了两件账本素材（来自两个插件）：今天的简报和一篇论文，投递确认。"""

    companion = CompanionHarness(tmp_path / f"companion{next(SCENE_IDS)}", "g42")
    await companion.offer("g42", "今天的简报", source="brief_demo")
    await companion.offer("g42", "星系团综述", source="arxiv_demo")
    run = await group_run(
        mock_context,
        tmp_path,
        [_user("晚上吃啥", NOW - 3 * HOUR)],
        reply     = '{"decision":"send","text":"今天的简报到了，还有篇星系团综述","offer_refs":[1,2]}',
        checker   = checker,
        companion = companion,
    )
    await commit(run)
    return run, companion


def _outcomes(companion: CompanionHarness) -> dict[str, tuple[int, int]]:
    """两个来源各自的（有人接, 被推开）次数。"""

    groups = companion.ledger("g42")["outcomes"]
    return {
        source: (
            groups[source]["reply_needed"]["engaged"],
            groups[source]["reply_needed"]["declined"],
        )
        for source in ("brief_demo", "arxiv_demo")
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("said", "brief", "paper"),
    [
        (
            {"两个都挺有用，谢啦": {"今天的简报": "engaged", "星系团综述": "engaged"}},
            (1, 0),
            (1, 0),
        ),
        ({"这些都别再发了": {"今天的简报": "declined", "星系团综述": "declined"}}, (0, 1), (0, 1)),
        ({"晚上去哪吃": {}}, (0, 0), (0, 0)),
        (
            {"简报收到，论文少发": {"今天的简报": "engaged", "星系团综述": "declined"}},
            (1, 0),
            (0, 1),
        ),
        (
            {"等我开完会": {}, "那篇论文少发，这类我不看": {"星系团综述": "declined"}},
            (0, 0),
            (0, 1),
        ),
        (
            {"好的": {"星系团综述": "engaged"}, "以后别发这类了": {"星系团综述": "declined"}},
            (0, 0),
            (0, 1),
        ),
        (
            {"简报收到了": {"今天的简报": "engaged"}, "论文这类少发": {"星系团综述": "declined"}},
            (1, 0),
            (0, 1),
        ),
    ],
    ids=[
        "both_engaged",
        "both_declined",
        "unrelated",
        "one_line_each",
        "later_line",
        "changed_mind",
        "two_lines_each",
    ],
)
async def test_each_offer_said_in_one_message_gets_its_own_reaction(
    mock_context, tmp_path, clock, said, brief, paper
) -> None:
    """说出后三小时的窗口关上以后，窗口里别人说的话（``said`` 的几句，按先后）一起交给 checker 逐件判断
    一次是接了、推开还是无关：接了的那件报有人接，推开的报推开，无关的都不报；一件的反馈不连带另一件，
    同一件以最后表明的为准，下一次两个来源递来的事按各自的结局排。窗口还开着时不问、不结算；结局只报
    一次，结算后不再问。"""

    run, companion = await _brief_and_paper(mock_context, tmp_path, _reaction_checker([said]))
    for line in said:
        clock.advance(HOUR)
        put_history(run.state, "g42", [_user(line, clock.now)])
    clock.advance(10 * 60)
    assert await chat_main.scheduled_proactive(mock_context) == []
    assert _asked(run) == [], "窗口还开着：后面的话可能还没说"
    assert len(run.state.proactive_state.get("g42").spoken_offers) == 1

    clock.advance(NOW + 3 * HOUR + 10 * 60 - clock.now)  # 窗口关上后的第一次检查
    assert await chat_main.scheduled_proactive(mock_context) == []
    assert _outcomes(companion) == {"brief_demo": brief, "arxiv_demo": paper}
    (asked,) = _asked(run)
    heard = [asked.text.index(f"阿梨：{line}") for line in said]
    assert heard == sorted(heard) and "今天的简报到了" in asked.text, "按先后、带说话人"
    assert run.state.proactive_state.get("g42").spoken_offers == ()
    clock.advance(HOUR)
    await chat_main.scheduled_proactive(mock_context)
    assert _outcomes(companion) == {"brief_demo": brief, "arxiv_demo": paper}
    assert len(_asked(run)) == 1

    # 下一次：论文先递来、简报后递来，按各自那一组的结局排
    await companion.offer("g42", "又一篇综述", source="arxiv_demo")
    await companion.offer("g42", "明天的简报", source="brief_demo")
    material = await companion.service().material({"scope": "g42"})
    if brief != paper:
        assert [offer["source"] for offer in material["offers"]] == ["brief_demo", "arxiv_demo"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [LLMError("checker is down"), None])
async def test_a_reaction_that_cannot_be_judged_waits_and_after_the_retry_limit_counts_as_unrelated(
    mock_context, tmp_path, clock, failure
) -> None:
    """窗口关上后判断不了（模型不可用或回答读不懂）时这次不结算，下次检查再问，判断出来再报；窗口关上后
    再过三小时还判断不了的按无关结算，什么也不报。"""

    later = {"简报收到": {"今天的简报": "engaged"}}
    run, companion = await _brief_and_paper(
        mock_context, tmp_path, _reaction_checker([failure, later])
    )
    clock.advance(HOUR)
    put_history(run.state, "g42", [_user("简报收到", clock.now)])
    clock.advance(2 * HOUR + 10 * 60)
    await chat_main.scheduled_proactive(mock_context)
    assert _outcomes(companion) == {"brief_demo": (0, 0), "arxiv_demo": (0, 0)}
    assert len(run.state.proactive_state.get("g42").spoken_offers) == 1, "留着下次再问"
    clock.advance(20 * 60)
    await chat_main.scheduled_proactive(mock_context)
    assert _outcomes(companion) == {"brief_demo": (1, 0), "arxiv_demo": (0, 0)}
    assert run.state.proactive_state.get("g42").spoken_offers == ()

    run, companion = await _brief_and_paper(mock_context, tmp_path, _reaction_checker([failure]))
    clock.advance(HOUR)
    put_history(run.state, "g42", [_user("简报收到", clock.now)])
    clock.advance(2 * HOUR + 10 * 60)
    for _ in range(3):  # 说出后 3、4、5 小时多：窗口关上了，还没到上限
        await chat_main.scheduled_proactive(mock_context)
        assert len(run.state.proactive_state.get("g42").spoken_offers) == 1
        clock.advance(HOUR)
    await chat_main.scheduled_proactive(mock_context)
    assert _outcomes(companion) == {"brief_demo": (0, 0), "arxiv_demo": (0, 0)}
    assert run.state.proactive_state.get("g42").spoken_offers == ()
    assert len(_asked(run)) == 4


async def _spoken_and_answered(mock_context, tmp_path, *, said_ago: float, checker: Any) -> Any:
    """``said_ago`` 秒前她在群里说过一件账本素材，半小时后有人接了一句；跑一次定时检查（起草时她选择不说）。"""

    companion = CompanionHarness(tmp_path / f"companion{next(SCENE_IDS)}", "g42")
    meeting   = await companion.offer("g42", "组会改到周四")
    said_at   = NOW - said_ago

    def seed(state: Any) -> None:
        state.proactive_state.record(
            "g42",
            ts     = said_at,
            day    = "2020-01-01",
            text   = "组会改到周四了",
            offers = [(meeting, "组会改到周四")],
        )

    return await group_run(
        mock_context,
        tmp_path,
        [bot_message("组会改到周四了", said_at), _user("收到，谢谢", said_at + 1800)],
        reply     = '{"decision":"skip"}',
        checker   = checker,
        companion = companion,
        seed      = seed,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "verdict",
    [
        "engaged",
        {"态度": "engaged"},
        ["engaged"],
        None,
        LLMError("checker is down"),
        RuntimeError("checker went odd"),
    ],
    ids=["string", "object", "list", "missing", "down", "raises"],
)
async def test_a_reaction_of_the_wrong_type_waits_and_never_holds_up_the_sessions_draft(
    mock_context, tmp_path, caplog, verdict
) -> None:
    """判断别人说的话的态度的模型回了合法 JSON，但那件的态度是对象、列表或者没给，或者模型不可用：和读不懂
    一样，窗口关上之后这次不结算、下次再问，窗口关上再过三小时按无关结算。判断那一步抛出别的异常时记一条
    带会话键的错误日志、这次不结算。窗口还开着时不问模型。哪种情况下这个会话当轮都照样往下看开不开口、
    起草。"""

    def checker(call: Any) -> str:
        if "说到的事：" not in call.text:
            return '{"decision":"send","reason":"x"}'
        if isinstance(verdict, Exception):
            raise verdict
        return json.dumps({} if verdict is None else {"1": verdict}, ensure_ascii=False)

    readable = verdict == "engaged"
    raises   = isinstance(verdict, Exception) and not isinstance(verdict, LLMError)
    for said_ago in (HOUR, 5 * HOUR, 7 * HOUR):
        run = await _spoken_and_answered(mock_context, tmp_path, said_ago=said_ago, checker=checker)
        closed  = said_ago > 3 * HOUR
        settled = closed and (readable or (said_ago > 6 * HOUR and not raises))
        assert len(_asked(run)) == int(closed)
        assert len(run.state.proactive_state.get("g42").spoken_offers) == int(not settled)
        if closed:  # 隔了五、七小时，间隔和安静程度都满足：结算没成也照常起草
            assert len(run.model.calls_of("reply")) == 1
        errors = [event.fields["component"] for event in logged_events(caplog, "public_error")]
        assert errors == (["xiaoqing_chat.proactive.settle.g42"] if closed and raises else [])
        caplog.clear()  # 这条错误日志是预期的，不算被吞掉的异常
        await settle_chat_background(mock_context, run.model)


@pytest.mark.asyncio
async def test_a_reaction_judged_across_a_reset_leaves_no_entry_for_the_group(
    mock_context, tmp_path
) -> None:
    """判断别人说的话的态度的模型还没回话时群被 ``/xc 重置``：旧的判断结果回来以后，主动状态文件（主文件
    和 ``.bak``）里也没有这个群的条目。"""

    async def checker(call: Any) -> str:
        if "说到的事：" not in call.text:
            return '{"decision":"send","reason":"x"}'
        await chat_main.forget("g42", mock_context)
        return '{"1":"engaged"}'

    run = await _spoken_and_answered(mock_context, tmp_path, said_ago=5 * HOUR, checker=checker)
    assert len(_asked(run)) == 1
    await settle_chat_background(mock_context, run.model)
    main_file = mock_context.data_dir / "life" / "proactive_state.json"
    for path in (main_file, main_file.with_name(f"{main_file.name}.bak")):
        assert "g42" not in (json.loads(path.read_text("utf-8")) if path.exists() else {})


@pytest.mark.asyncio
@pytest.mark.parametrize("offered", [True, False])
async def test_a_group_draft_made_with_ledger_material_is_dropped_when_the_ledger_goes_off(
    mock_context, tmp_path, offered
) -> None:
    """群里开口本身不看账本；交出之后、发出之前账本关了时，带着账本素材起草的这一稿不交给传输，也不算
    试过；起草材料里没有账本素材的照发。"""

    companion = CompanionHarness(tmp_path / "companion", "g42")
    if offered:
        await companion.offer("g42", "组会改到周四")
    run = await group_run(
        mock_context,
        tmp_path,
        [_user("晚上吃啥", NOW - 3 * HOUR)],
        reply     = '{"decision":"send","text":"组会改到周四了","offer_refs":[1]}',
        checker   = '{"decision":"send","reason":"x"}',
        companion = companion,
    )
    assert run.delivery is not None and ("组会改到周四" in run.draft_material()) is offered
    companion_ledger.switch(companion.context.data_dir / "ledgers", "g42", False, time.time())
    assert bool(await deliver(mock_context, run.delivery)) is not offered
    record = run.state.proactive_state.get("g42")
    assert record.last_attempt_ts == 0 and record.count == int(not offered)
    await settle_chat_background(mock_context, run.model)


class _ReportDown:
    """账本能力的替身：回报结局时像插件正在重载一样抛错，其余照常转给真的账本。"""

    def __init__(self, inner: Any) -> None:
        self.inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    async def report_outcome(self, payload: dict[str, Any]) -> Any:
        raise RuntimeError("companion is reloading")


@pytest.mark.asyncio
async def test_a_spoken_report_that_failed_is_retried_and_the_offer_is_not_drafted_again(
    mock_context, tmp_path, clock
) -> None:
    companion = CompanionHarness(tmp_path / "companion", "g42")
    meeting   = await companion.offer("g42", "组会改到周四")
    run       = await group_run(
        mock_context,
        tmp_path,
        [_user("晚上吃啥", NOW - 3 * HOUR)],
        reply     = '{"decision":"send","text":"组会改到周四了","offer_refs":[1]}',
        checker   = '{"decision":"send","reason":"x"}',
        companion = companion,
    )
    working = mock_context.capabilities.companion
    mock_context.capabilities = replace(mock_context.capabilities, companion=_ReportDown(working))
    await commit(run)
    assert [offer["id"] for offer in companion.ledger("g42")["inbox"]] == [meeting]

    # 账本里它还在收件箱，但这个会话记着已经说过：不再交给起草
    record = run.state.proactive_state.get("g42")
    assert await proactive.ledger_offers(mock_context, "g42", record) == []

    # 下一次检查补报说过，之后再报也只算一次；窗口还开着，有人说了话也不问、结局还等着
    mock_context.capabilities = replace(mock_context.capabilities, companion=working)
    put_history(run.state, "g42", [_user("收到", clock.now + 60)])
    for _ in range(2):
        clock.advance(20 * 60)
        await chat_main.scheduled_proactive(mock_context)
    book = companion.ledger("g42")
    assert book["inbox"] == [] and [said["id"] for said in book["spoken"]] == [meeting]
    assert book["outcomes"]["mail_demo"]["reply_needed"] == {
        "spoken"  : 1,
        "engaged" : 0,
        "declined": 0,
    }
    assert _asked(run) == [] and len(run.state.proactive_state.get("g42").spoken_offers) == 1


@pytest.mark.asyncio
async def test_group_with_its_ledger_off_drafts_from_exactly_the_same_material(
    mock_context, tmp_path
) -> None:
    history = [_user("晚上吃啥", NOW - 3 * HOUR)]
    absent = await group_run(mock_context, tmp_path, history, reply='{"decision":"skip"}')
    companion = CompanionHarness(tmp_path / "companion", "u77")
    await companion.offer("u77", "导师回信了")
    off = await group_run(
        mock_context, tmp_path, history, reply='{"decision":"skip"}', companion=companion
    )
    (group_call,) = [
        call
        for call in off.model.calls_of("reply")
        if "群里已经安静了" in call.messages[1]["content"]
    ]
    assert group_call.messages == absent.model.calls_of("reply")[0].messages


def test_draft_text_keeps_a_link_and_drops_markers() -> None:
    link = "https://www.bilibili.com/video/BV1aKHG6VE9b"
    text = proactive.parse_draft(
        '{"decision":"send","text":"“[表情]评论说给AI配刹车，比给它能干更实在 ' + link + '”"}'
    )
    assert text == f"评论说给AI配刹车，比给它能干更实在 {link}"
    assert len(proactive.clean_text("长" * 500)) == 300
    assert proactive.parse_draft('{"decision":"skip","reason":"没想说的"}') == ""
