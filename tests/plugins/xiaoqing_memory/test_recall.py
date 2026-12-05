"""取用：私聊的事不进群、群里本人说的能带进私聊、“在做的事”、到期话头和到期的承诺、预算、agent 拿不到
网页来源的内容。"""

from __future__ import annotations

import pytest

from plugins.xiaoqing_memory.forget import forget
from plugins.xiaoqing_memory.model import Note, Page, PageLine
from plugins.xiaoqing_memory.recall import recall
from plugins.xiaoqing_memory.store import MemoryStore
from tests.helpers.xiaoqing_memory_test_support import (
    ALI,
    BO,
    CFG,
    GROUP,
    T0,
    chat_user,
    new_store,
    record,
    user_event,
)

pytestmark = pytest.mark.unit


def _fact(note_id: str, scope: str, user_id: int, text: str, **extra) -> Note:
    return Note(
        id          = note_id,
        kind        = extra.pop("kind", "person.fact"),
        scope       = scope,
        subject     = f"person:{user_id}",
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
    return recall(store, CFG, payload, caller="xiaoqing_chat", scope=scope, now=T0 + 600)


def test_private_fact_never_reaches_the_group(temp_data_dir) -> None:
    store = new_store(temp_data_dir)
    store.put_notes(f"u{ALI}", [_fact("secret", f"u{ALI}", ALI, "私下说在偷偷准备转专业")])
    group = _ask(store, GROUP, ALI, "最近在忙啥")
    assert "转专业" not in str(group["blocks"])
    private = _ask(store, f"u{ALI}", ALI, "最近在忙啥")
    assert "转专业" in private["blocks"]["speaker"]


def test_own_public_words_follow_into_private_but_not_others(temp_data_dir) -> None:
    store = new_store(temp_data_dir)
    store.put_notes(
        GROUP,
        [
            _fact("own", GROUP, ALI, "在准备秋招，投的后端"),
            _fact("told", GROUP, ALI, "听说她要搬家", confidence="reported"),
            _fact("bo", GROUP, BO, "养了一只橘猫", name="阿博"),
        ],
    )
    store.put_page(
        Page(
            subject        = f"person:{ALI}",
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
    private = _ask(store, f"u{ALI}", ALI, "秋招好难")
    assert "秋招" in private["blocks"]["speaker"]
    # 私聊里读到的群里的事标出是在群里说的；在群里读同一页不标。
    assert "在准备秋招，投后端岗（在群里说的）" in private["blocks"]["speaker"]
    assert "在群里说的" not in _ask(store, GROUP, ALI, "秋招好难")["blocks"]["speaker"]
    assert "搬家" not in str(private["blocks"])
    assert "橘猫" not in str(private["blocks"])
    # 别人的私聊看不到。
    assert "秋招" not in str(_ask(store, f"u{BO}", BO, "秋招好难")["blocks"])


def test_forgotten_note_takes_its_page_lines_and_brief_with_it(temp_data_dir) -> None:
    """删掉一条笔记后，页面上照它写的那一行和简介都不再出现；别的行照常。"""

    store = new_store(temp_data_dir)
    store.put_notes(
        GROUP,
        [
            _fact("major", GROUP, ALI, "在准备转专业"),
            _fact("cat", GROUP, ALI, "养了一只橘猫"),
        ],
    )
    store.put_page(
        Page(
            subject        = f"person:{ALI}",
            scope          = GROUP,
            brief          = "在准备转专业的阿梨",
            brief_note_ids = ("major",),
            sections       = {
                "stable": (
                    PageLine("在准备转专业", ("major",)),
                    PageLine("养了只橘猫", ("cat",)),
                )
            },
        )
    )
    assert "转专业" in _ask(store, GROUP, ALI, "在吗")["blocks"]["speaker"]

    assert forget(store, {"ids": ["major"]}, scope=GROUP)["removed"] == 1

    block = _ask(store, GROUP, ALI, "在吗")["blocks"]["speaker"]
    assert "转专业" not in block
    assert "橘猫" in block
    page = store.page(GROUP, f"person:{ALI}")
    assert page is not None and page.brief == "" and page.note_ids() == {"cat"}


def test_due_loop_ask_then_review(temp_data_dir) -> None:
    store  = new_store(temp_data_dir)
    caller = chat_user(GROUP)
    record(
        store, caller, GROUP, events=[user_event("明天数电考试", ALI, "阿梨", "m1")], now=T0 - 86400
    )
    out = record(
        store,
        caller,
        GROUP,
        ops=[
            {
                "op"  : "add",
                "kind": "person.loop",
                "text": "数电考试",
                "data": {"user_id": ALI, "due_at": T0 - 3600},
            },
        ],
        now=T0 - 86400,
    )
    loop_id = out["ids"][0]
    due     = _ask(store, GROUP, ALI, "终于考完了")["due"]
    assert due["id"] == loop_id and due["mode"] == "ask"
    assert _ask(store, GROUP, BO, "终于考完了")["due"] is None
    record(
        store,
        caller,
        GROUP,
        ops=[{"op": "update", "id": loop_id, "data": {"loop": "asked", "asked_at": T0}}],
    )
    assert _ask(store, GROUP, ALI, "还行吧")["due"]["mode"] == "review"


def test_work_section_is_given_for_replies_proactive_contact_and_tasks(temp_data_dir) -> None:
    store = new_store(temp_data_dir)
    store.put_notes(
        GROUP,
        [
            _fact("thesis", GROUP, ALI, "在写矮星系的论文，月底投 ApJ", kind="person.work"),
            _fact("cat", GROUP, ALI, "养了一只橘猫"),
        ],
    )
    store.put_notes(
        f"u{ALI}",
        [_fact("server", f"u{ALI}", ALI, "私下说在用实验室的 gpu3 跑模拟", kind="person.work")],
    )
    store.put_page(
        Page(
            subject  = f"person:{ALI}",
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
                subject     = "group:300",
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
            subject  = "group:300",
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
        return recall(store, CFG, payload, caller=caller, scope=scope, now=T0 + 600)

    reply = ask("reply", GROUP)["blocks"]
    assert "[在做的事] 在写矮星系的论文，月底投 ApJ" in reply["speaker"]
    assert "大家一起在整理巡天数据的处理脚本" in reply["group"]
    assert "老伙计" in reply["group"] and "调观测脚本定标；周五火锅聚餐" in reply["group"]
    assert "gpu3" not in str(reply), "私聊里说的在做的事不进群"
    assert "在写矮星系的论文" in ask("proactive", GROUP)["blocks"]["speaker"]
    # 他在群里公开说的在做的事带进和他本人的私聊；私聊里说的只在私聊
    private = ask("proactive", f"u{ALI}")["blocks"]["speaker"]
    assert "在写矮星系的论文，月底投 ApJ（在群里说的）" in private and "gpu3" in private
    # 群里办事时，同一条这个群一起在做的事也交给 agent；纯闲聊的行不给，和闲聊写在同一行的工作
    # 只给那条笔记的原文。私聊办事没有群的块
    group_task = ask("task", GROUP, caller="xiaoqing_agent")["blocks"]["group"]
    assert "大家一起在整理巡天数据的处理脚本" in group_task
    assert "合写望远镜时间申请书" in group_task
    assert "\n- 一起在调观测脚本的定标参数" in group_task
    assert "老伙计" not in group_task and "火锅" not in group_task
    task = ask("task", f"u{ALI}", caller="xiaoqing_agent")["blocks"]
    assert "在写矮星系的论文" in task["speaker"] and "gpu3" in task["speaker"]
    assert task["group"] == ""
    assert "gpu3" not in str(ask("reply", f"u{BO}")["blocks"]), "别人的私聊看不到"


@pytest.mark.parametrize("scope", ["u7", GROUP])
def test_task_recall_requires_clean_sources_for_notes_lines_and_briefs(temp_data_dir, scope):
    store    = new_store(temp_data_dir)
    personal = scope == "u7"
    subject  = "person:7" if personal else "group:300"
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
        now    = T0,
    )
    text = str(result["blocks"])
    assert "订阅期刊" in text
    for hidden in ("网页原文", "网页衍生记录", "混合来源简介", "混合来源页面行"):
        assert hidden not in text


def test_unconsolidated_events_show_up_as_hits_outside_the_window(temp_data_dir) -> None:
    store  = new_store(temp_data_dir)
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
