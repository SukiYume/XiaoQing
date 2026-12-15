"""取用：私聊的事不进群、群里本人说的能带进私聊、“在做的事”、到期话头和到期的承诺、预算、agent 拿不到
网页来源的内容。"""

from __future__ import annotations

import asyncio

import pytest

from plugins.xiaoqing_memory.consolidate.runner import consolidate_scope
from plugins.xiaoqing_memory.model import Note, Page, PageLine
from plugins.xiaoqing_memory.ops import forget
from plugins.xiaoqing_memory.recall import recall
from plugins.xiaoqing_memory.render import day_text
from plugins.xiaoqing_memory.store import MemoryStore
from tests.helpers import group_scope, private_scope
from tests.helpers.xiaoqing_memory_test_support import (
    ALI,
    BO,
    CFG,
    GROUP,
    T0,
    ZONE,
    FakeModel,
    bot_event,
    chat_user,
    deps,
    record,
    user_event,
)
from tests.helpers.xiaoqing_memory_test_support import memory_store as memory_store

pytestmark = pytest.mark.unit

DAY = 86400.0


def _fact(note_id: str, scope: str, user_id: int, text: str, **extra) -> Note:
    return Note(
        id          = note_id,
        kind        = extra.pop("kind", "person.fact"),
        scope       = scope,
        subject     = f"person:qq:{user_id}",
        text        = text,
        data        = {"name": extra.pop("name", "阿梨"), **extra.pop("data", {})},
        created_at  = T0,
        observed_at = T0,
        **extra,
    )


def _ask(store: MemoryStore, scope: str, speaker: int, text: str, **extra) -> dict:
    payload = {
        "purpose": "reply",
        "speaker": {"user_id": speaker, "name": "阿梨"},
        "text"   : text,
        **extra,
    }
    return recall(store, CFG, payload, caller="xiaoqing_chat", scope=scope, zone=ZONE, now=T0 + 600)


def test_private_fact_never_reaches_the_group(store):
    store.put_notes(
        private_scope(ALI), [_fact("secret", private_scope(ALI), ALI, "私下说在偷偷准备转专业")]
    )
    group = _ask(store, GROUP, ALI, "最近在忙啥")
    assert "转专业" not in str(group["blocks"])
    private = _ask(store, private_scope(ALI), ALI, "最近在忙啥")
    assert "转专业" in private["blocks"]["speaker"]


def test_own_public_words_follow_into_private_but_not_others(store):
    store.put_notes(
        GROUP,
        [
            _fact("own", GROUP, ALI, "在准备秋招，投的后端"),
            _fact("told", GROUP, ALI, "听说她要搬家", confidence="reported"),
            _fact("bo", GROUP, BO, "养了一只橘猫", name="阿博"),
            *(
                _fact(
                    f"loop{user}",
                    GROUP,
                    user,
                    text,
                    kind = "person.loop",
                    data = {"person_id": f"qq:{user}", "due_at": T0 + 3 * DAY, "loop": "open"},
                )
                for user, text in ((ALI, "周六考科目二"), (BO, "周日去看牙"))
            ),
        ],
    )
    store.put_page(
        Page(
            subject        = f"person:qq:{ALI}",
            scope          = GROUP,
            brief          = "群里的阿梨",
            brief_note_ids = ("own",),
            sections       = {
                "stable": (
                    PageLine("在准备秋招，投后端岗", ("own",)),
                    PageLine("可能要搬家", ("told",)),
                )
            },
        )
    )
    private = _ask(store, private_scope(ALI), ALI, "秋招好难")
    assert "秋招" in private["blocks"]["speaker"]
    # 私聊里读到的群里的事标出是在群里说的；在群里读同一页不标。
    assert "在准备秋招，投后端岗（在群里说的）" in private["blocks"]["speaker"]
    assert "周六考科目二（在群里说的）" in private["blocks"]["speaker"]
    assert "在群里说的" not in _ask(store, GROUP, ALI, "秋招好难")["blocks"]["speaker"]
    assert "搬家" not in str(private["blocks"])
    assert "橘猫" not in str(private["blocks"]) and "看牙" not in str(private["blocks"])
    # 别人的私聊和别的群看不到。
    for scope, user in ((private_scope(BO), BO), (group_scope(301), ALI)):
        assert "秋招" not in str(_ask(store, scope, user, "秋招好难")["blocks"])
        assert "科目二" not in str(_ask(store, scope, user, "秋招好难")["blocks"])


def test_forgotten_note_takes_its_page_lines_and_brief_with_it(store):
    """删掉一条笔记后，页面上照它写的那一行和简介都不再出现；别的行照常。"""

    store.put_notes(
        GROUP,
        [_fact("major", GROUP, ALI, "在准备转专业"), _fact("cat", GROUP, ALI, "养了一只橘猫")],
    )
    store.put_page(
        Page(
            subject        = f"person:qq:{ALI}",
            scope          = GROUP,
            brief          = "在准备转专业的阿梨",
            brief_note_ids = ("major",),
            sections       = {
                "stable": (PageLine("在准备转专业", ("major",)), PageLine("养了只橘猫", ("cat",)))
            },
        )
    )
    assert "转专业" in _ask(store, GROUP, ALI, "在吗")["blocks"]["speaker"]

    assert forget(store, GROUP, "major") == 1

    block = _ask(store, GROUP, ALI, "在吗")["blocks"]["speaker"]
    assert "转专业" not in block
    assert "橘猫" in block
    page = store.page(GROUP, f"person:qq:{ALI}")
    assert page is not None and page.brief == "" and page.note_ids() == {"cat"}


def test_a_loop_is_coming_up_then_asked_about_then_answered(store):
    """他提过的有时间点的事：日子没到时跟在他的页面里（回复和办事都给）；页面上写着同一件事时以后说的
    为准；过了日子换成“顺口问”，问过以后他再说话是“对方在答”。"""

    caller = chat_user(GROUP)
    record(
        store, caller, GROUP, events=[user_event("后天数电考试", ALI, "阿梨", "m1")], now=T0 - DAY
    )
    due = T0 + 2 * DAY
    out = record(
        store,
        caller,
        GROUP,
        ops=[
            {
                "op"  : "add",
                "kind": "person.loop",
                "text": "数电考试",
                "data": {"user_id": ALI, "due_at": due},
            }
        ],
        now=T0 + 60,
    )
    loop_id = out["ids"][0]

    def ask(purpose: str, speaker: int, now: float) -> dict:
        payload = {"purpose": purpose, "speaker": {"user_id": speaker}, "text": "复习好烦"}
        by      = "xiaoqing_agent" if purpose == "task" else "xiaoqing_chat"
        return recall(store, CFG, payload, caller=by, scope=GROUP, zone=ZONE, now=now)

    for purpose in ("reply", "task"):
        assert f"{day_text(due, ZONE)} 数电考试" in ask(purpose, ALI, T0 + 120)["blocks"]["speaker"]
    assert ask("reply", ALI, T0 + 120)["due"] is None
    assert "数电" not in str(ask("reply", BO, T0 + 120)["blocks"])
    store.put_notes(
        GROUP,
        [
            _fact("exam", GROUP, ALI, "数电考试就在后天", data={"ends_at": due + 3600}),
            _fact("once", GROUP, ALI, "数电考试挂过一次"),
            _fact("score", GROUP, ALI, "数电考试的分数别提", usage="avoid"),
        ],
    )
    store.put_page(
        Page(
            subject  = f"person:qq:{ALI}",
            scope    = GROUP,
            sections = {
                "stable": (PageLine("数电考试挂过一次", ("once",)),),
                "recent": (PageLine("数电考试就在后天", ("exam",)),),
                "avoid" : (PageLine("数电考试的分数别提", ("score",)),),
            },
        )
    )
    # 页面上带日子的那行和这条话头出自同一句话：页面写得更全，留页面的。
    block = ask("reply", ALI, T0 + 120)["blocks"]["speaker"]
    assert "就在后天" in block and day_text(due, ZONE) not in block
    # 他后来说改了时间：页面还没重写，以改过的为准；不带日子的行和别主动提的行照旧。
    later = due + DAY
    moved = {"op": "update", "id": loop_id, "data": {"due_at": later}}
    record(store, caller, GROUP, ops=[moved], now=T0 + 300)
    block = ask("reply", ALI, T0 + 600)["blocks"]["speaker"]
    assert f"{day_text(later, ZONE)} 数电考试" in block and "就在后天" not in block
    assert "挂过一次" in block and "分数别提" in block

    asked = ask("reply", ALI, later + 3600)["due"]
    assert asked["id"] == loop_id and asked["mode"] == "ask"
    record(
        store,
        caller,
        GROUP,
        ops=[{"op": "update", "id": loop_id, "data": {"loop": "asked", "asked_at": later + 3600}}],
        now=later + 3600,
    )
    assert ask("reply", ALI, later + 7200)["due"]["mode"] == "review"


def test_work_section_is_given_for_replies_proactive_contact_and_tasks(store):
    store.put_notes(
        GROUP,
        [
            _fact("thesis", GROUP, ALI, "在写矮星系的论文，月底投 ApJ", kind="person.work"),
            _fact("cat", GROUP, ALI, "养了一只橘猫"),
        ],
    )
    store.put_notes(
        private_scope(ALI),
        [
            _fact(
                "server",
                private_scope(ALI),
                ALI,
                "私下说在用实验室的 gpu3 跑模拟",
                kind="person.work",
            )
        ],
    )
    store.put_page(
        Page(
            subject  = f"person:qq:{ALI}",
            scope    = GROUP,
            sections = {
                "stable": (PageLine("养了只橘猫", ("cat",)),),
                "work"  : (PageLine("在写矮星系的论文，月底投 ApJ", ("thesis",)),),
            },
        )
    )
    group_notes = {
        "pipeline": ("group.work", "大家一起在整理巡天数据的处理脚本"),
        "proposal": ("group.work", "在合写望远镜时间的申请书"),
        "script"  : ("group.work", "一起在调观测脚本的定标参数"),
        "dinner"  : ("group.fact", "周五晚上约了火锅聚餐"),
        "nickname": ("group.fact", "群里管望远镜叫老伙计"),
    }
    store.put_notes(
        GROUP,
        [
            Note(
                id          = note_id,
                kind        = kind,
                scope       = GROUP,
                subject     = f"group:{GROUP}",
                text        = text,
                confidence  = "reported",
                created_at  = T0,
                observed_at = T0,
            )
            for note_id, (kind, text) in group_notes.items()
        ],
    )
    # 群页上纯工作、纯闲聊、工作和闲聊写在同一行的各一行；pipeline 是页面之后刚记下的。
    store.put_page(
        Page(
            subject  = f"group:{GROUP}",
            scope    = GROUP,
            sections = {
                "work"  : (PageLine("合写望远镜时间申请书", ("proposal",)),),
                "jokes" : (PageLine("管望远镜叫“老伙计”", ("nickname",)),),
                "recent": (PageLine("调观测脚本定标；周五火锅聚餐", ("script", "dinner")),),
            },
        )
    )

    def ask(purpose: str, scope: str, caller: str = "xiaoqing_chat") -> dict:
        payload = {"purpose": purpose, "speaker": {"user_id": ALI, "name": "阿梨"}, "text": "在吗"}
        return recall(store, CFG, payload, caller=caller, scope=scope, zone=ZONE, now=T0 + 600)

    reply = ask("reply", GROUP)["blocks"]
    assert "[在做的事] 在写矮星系的论文，月底投 ApJ" in reply["speaker"]
    assert "大家一起在整理巡天数据的处理脚本" in reply["group"]
    assert "老伙计" in reply["group"] and "调观测脚本定标；周五火锅聚餐" in reply["group"]
    assert "gpu3" not in str(reply), "私聊里说的在做的事不进群"
    assert "在写矮星系的论文" in ask("proactive", GROUP)["blocks"]["speaker"]
    # 他在群里公开说的在做的事带进和他本人的私聊；私聊里说的只在私聊
    private = ask("proactive", private_scope(ALI))["blocks"]["speaker"]
    assert "在写矮星系的论文，月底投 ApJ（在群里说的）" in private and "gpu3" in private
    # 群里办事时，同一条这个群一起在做的事也交给 agent；纯闲聊的行不给，和闲聊写在同一行的工作
    # 只给那条笔记的原文。私聊办事没有群的块
    group_task = ask("task", GROUP, caller="xiaoqing_agent")["blocks"]["group"]
    assert "大家一起在整理巡天数据的处理脚本" in group_task
    assert "合写望远镜时间申请书" in group_task
    assert "\n- 一起在调观测脚本的定标参数" in group_task
    assert "老伙计" not in group_task and "火锅" not in group_task
    task = ask("task", private_scope(ALI), caller="xiaoqing_agent")["blocks"]
    assert "在写矮星系的论文" in task["speaker"] and "gpu3" in task["speaker"]
    assert task["group"] == ""
    assert "gpu3" not in str(ask("reply", private_scope(BO))["blocks"]), "别人的私聊看不到"


@pytest.mark.parametrize("scope", [private_scope(7), GROUP])
def test_task_recall_requires_clean_sources_for_notes_lines_and_briefs(store, scope):
    personal = scope == private_scope(7)
    subject  = "person:qq:7" if personal else f"group:{GROUP}"
    section  = "stable" if personal else "work"
    kind     = "person.pref" if personal else "group.work"
    notes    = [
        Note(
            id          = key,
            kind        = kind,
            scope       = scope,
            subject     = subject,
            text        = text,
            origin      = origin,
            sources     = sources,
            observed_at = T0,
            created_at  = T0,
        )
        for key, text, origin, sources in (
            ("ok", "订阅期刊", "user", ()),
            ("direct", "网页原文", "web", ()),
            ("derived", "网页衍生记录", "derived", ({"type": "external", "origin": "web"},)),
        )
    ]
    store.put_notes(scope, notes)
    store.put_page(
        Page(
            subject        = subject,
            scope          = scope,
            brief          = "混合来源简介",
            brief_note_ids = ("ok", "derived"),
            sections       = {
                section: (
                    PageLine("订阅期刊", ("ok",)),
                    PageLine("混合来源页面行", ("ok", "direct")),
                )
            },
        )
    )
    result = recall(
        store,
        CFG,
        {"purpose": "task", "speaker": {"user_id": 7}},
        caller = "xiaoqing_agent",
        scope  = scope,
        zone   = ZONE,
        now    = T0,
    )
    text = str(result["blocks"])
    assert "订阅期刊" in text
    for hidden in ("网页原文", "网页衍生记录", "混合来源简介", "混合来源页面行"):
        assert hidden not in text


def test_unconsolidated_events_show_up_as_hits_outside_the_window(store):
    caller = chat_user(GROUP)
    record(
        store,
        caller,
        GROUP,
        events=[
            user_event("我们宿舍楼下新开了一家螺蛳粉店", BO, "阿博", "e1", ts=T0 - 7200),
            user_event("今天好冷", ALI, "阿梨", "e2", ts=T0 - 60),
        ],
    )
    out = _ask(store, GROUP, ALI, "螺蛳粉店在哪来着", recent=["今天好冷"])
    assert "螺蛳粉" in out["blocks"]["hits"] and "阿博" in out["blocks"]["hits"]
    inside = _ask(store, GROUP, ALI, "螺蛳粉店在哪来着", recent=["我们宿舍楼下新开了一家螺蛳粉店"])
    assert "螺蛳粉" not in inside["blocks"]["hits"]


def _seed(store, scope: str) -> None:
    record(
        store,
        chat_user(scope),
        scope,
        events=[
            user_event("芙莉莲二期第五集看了没，打斗太帅了", ALI, "阿梨", "k1", ts=T0),
            user_event("我和室友又吵起来了，烦死", BO, "阿博", "k2", ts=T0 + 1),
            bot_event("【地震快讯】某地发生3级地震", "k3", ts=T0 + 2),
        ],
        now=T0 + 10,
    )


_TOPICS = {
    "notes" : [],
    "topics": [
        {
            "topic": "芙莉莲二期",
            # 超长的关键词整个不要，不截成半个词。
            "keywords": ["新番", "打斗场面超级无敌帅", "打斗", "第五集", "多余"],
            "usage"   : "normal",
            "source"  : "e1",
        },
        {"topic": "和室友吵架", "keywords": ["室友"], "usage": "avoid", "source": "e2"},
        {"topic": "编号不对", "keywords": [], "usage": "normal", "source": "e99"},
        {"topic": "x", "keywords": [], "usage": "normal", "source": "e1"},
        # 机器人推送的内容不是群友在聊的。
        {"topic": "地震快讯", "keywords": ["地震"], "usage": "normal", "source": "e3"},
    ],
}


@pytest.mark.unit
def test_group_topics_keep_scope_and_freshness_until_forgotten(store):
    _seed(store, GROUP)
    counters = asyncio.run(
        consolidate_scope(store, CFG, deps(FakeModel(_TOPICS)), GROUP, force=True, rewrites=0)
    )
    kept = store.scope_state(GROUP)["topics"]
    assert [(row["topic"], row["usage"]) for row in kept] == [
        ("芙莉莲二期", "normal"),
        ("和室友吵架", "avoid"),
    ]
    assert kept[0]["keywords"] == ["新番", "打斗", "第五集"] and kept[0]["at"] == T0
    assert counters["topics.heard"] == 2 and counters["extract.rejected"] == 3

    payload = {"purpose": "reply", "text": "在吗", "speaker": {"user_id": ALI, "name": "阿梨"}}
    result  = recall(
        store, CFG, payload, caller="xiaoqing_chat", scope=GROUP, zone=ZONE, now=T0 + DAY
    )
    assert result["topics"] == [{"topic": "芙莉莲二期", "keywords": ["新番", "打斗", "第五集"]}]
    stale = recall(
        store, CFG, payload, caller="xiaoqing_chat", scope=GROUP, zone=ZONE, now=T0 + 4 * DAY
    )
    assert stale["topics"] == []
    # 她主动开口时拿到的是这个群还记着的全部话题词（过了两三天的也在），私聊照样没有
    speaking = {"purpose": "proactive"}
    later    = recall(
        store, CFG, speaking, caller="xiaoqing_chat", scope=GROUP, zone=ZONE, now=T0 + 4 * DAY
    )
    assert later["topics"] == [{"topic": "芙莉莲二期", "keywords": ["新番", "打斗", "第五集"]}]
    alone = recall(
        store,
        CFG,
        speaking,
        caller = "xiaoqing_chat",
        scope  = private_scope(ALI),
        zone   = ZONE,
        now    = T0 + DAY,
    )
    assert "topics" not in alone
    private = recall(
        store,
        CFG,
        payload,
        caller = "xiaoqing_chat",
        scope  = private_scope(ALI),
        zone   = ZONE,
        now    = T0 + DAY,
    )
    assert "topics" not in private
    task = recall(
        store,
        CFG,
        {**payload, "purpose": "task"},
        caller = "xiaoqing_agent",
        scope  = GROUP,
        zone   = ZONE,
        now    = T0,
    )
    assert "topics" not in task

    store.forget_scope(GROUP)
    assert store.scope_state(GROUP)["topics"] == []


@pytest.mark.unit
def test_private_chats_never_produce_topic_words(store):
    _seed(store, private_scope(ALI))
    model = FakeModel(_TOPICS)
    asyncio.run(
        consolidate_scope(store, CFG, deps(model), private_scope(ALI), force=True, rewrites=0)
    )
    assert "topics" not in model.calls[0][0]["content"]
    assert not store.scope_state(private_scope(ALI)).get("topics")
