"""整理：摘录核对、说话人一致、重复只更新印证时间、改口替换、页面校验与回退、核对撤回、预算、遗忘期间的写入。"""

from __future__ import annotations

import asyncio
import json
import re
import time

import pytest

from plugins.xiaoqing_memory.config import MemoryConfig
from plugins.xiaoqing_memory.consolidate import pages as pages_mod
from plugins.xiaoqing_memory.consolidate.runner import (
    Deps,
    consolidate_scope,
    consolidate_self,
    extract_scope,
    verify_lines,
)
from plugins.xiaoqing_memory.forget import forget
from plugins.xiaoqing_memory.model import GLOBAL, PAGE_LIMITS, Note, Page, PageLine
from plugins.xiaoqing_memory.recall import recall
from tests.helpers.xiaoqing_memory_test_support import (
    ALI,
    BO,
    CFG,
    GROUP,
    T0,
    ZONE,
    FakeModel,
    agent_user,
    bot_event,
    chat_user,
    deps,
    new_store,
    record,
    task_event,
    user_event,
)


def _seed(store, lines):
    events = []
    for index, (speaker, text) in enumerate(lines):
        if speaker == "bot":
            events.append(bot_event(text, f"k{index}", ts=T0 + index))
        else:
            user_id, name = speaker
            events.append(user_event(text, user_id, name, f"k{index}", ts=T0 + index))
    record(store, chat_user(GROUP), GROUP, events=events, now=T0 + 100)


def _extracted(text, source="e1", quote=None):
    return {
        "kind"  : "person.fact",
        "about" : ALI,
        "source": source,
        "quote" : quote or text,
        "text"  : text,
    }


@pytest.mark.asyncio
@pytest.mark.unit
async def test_extract_checks_quotes_and_speakers(temp_data_dir) -> None:
    store = new_store(temp_data_dir)
    _seed(
        store,
        [
            ((ALI, "阿梨"), "我下周三去杭州面试后端，有点慌"),
            ((BO, "阿博"), "阿梨肯定能过"),
            ("bot", "加油呀"),
        ],
    )
    notes = [
        _extracted(text, source, quote)
        for text, source, quote in (
            ("下周三去杭州面试后端岗", "e1", "下周三去杭州面试后端"),
            ("已经拿到 offer", "e1", "拿到offer了"),
            ("肯定能过", "e2", "阿梨肯定能过"),
            ("x", "e99", "x"),
        )
    ]
    notes.append(
        {"kind": "group.fact", "text": "群友会互相打气", "source": "e2", "quote": "肯定能过"}
    )
    model = FakeModel({"notes": notes})
    counters = await consolidate_scope(store, CFG, deps(model), GROUP, force=True, rewrites=0)
    notes = {note.text: note for note in store.notes(GROUP).values()}
    assert set(notes) == {"下周三去杭州面试后端岗", "群友会互相打气"}
    fact = notes["下周三去杭州面试后端岗"]
    assert fact.subject == f"person:{ALI}" and fact.quote == "下周三去杭州面试后端"
    assert (
        notes["群友会互相打气"].confidence == "reported"
        and notes["群友会互相打气"].data["speaker"] == "阿博"
    )
    assert counters["extract.rejected"] == 3
    assert store.scope_state(GROUP)["watermark"] == 3
    # 没有模型调用也能取用：新笔记按确定性规则追加进页面。
    page = store.page(GROUP, f"person:{ALI}")
    assert page is not None and page.note_ids() == {fact.id}


@pytest.mark.asyncio
@pytest.mark.unit
async def test_repeat_touches_and_single_value_attribute_supersedes(temp_data_dir) -> None:
    store = new_store(temp_data_dir)
    _seed(store, [((ALI, "阿梨"), "我住在苏州园区")])
    first = FakeModel(
        {
            "notes": [
                {
                    "kind"     : "person.fact",
                    "about"    : ALI,
                    "text"     : "住在苏州",
                    "attribute": "城市",
                    "source"   : "e1",
                    "quote"    : "住在苏州园区",
                }
            ]
        }
    )
    await consolidate_scope(store, CFG, deps(first), GROUP, force=True, rewrites=0)
    old_id = next(iter(store.notes(GROUP)))
    record(
        store,
        chat_user(GROUP),
        GROUP,
        events=[
            user_event("我还是住苏州园区那边", ALI, "阿梨", "k10", ts=T0 + 500),
            user_event("下个月搬去上海了", ALI, "阿梨", "k11", ts=T0 + 600),
        ],
        now=T0 + 700,
    )
    second = FakeModel(
        {
            "same" : [{"id": old_id, "source": "e2", "quote": "住苏州园区"}],
            "notes": [
                {
                    "kind"     : "person.fact",
                    "about"    : ALI,
                    "text"     : "下个月搬去上海",
                    "attribute": "城市",
                    "source"   : "e3",
                    "quote"    : "下个月搬去上海",
                }
            ],
        }
    )
    await consolidate_scope(store, CFG, deps(second), GROUP, force=True, rewrites=0)
    notes = store.notes(GROUP)
    old   = notes[old_id]
    new   = next(note for note in notes.values() if note.id != old_id)
    assert old.status == "superseded" and new.supersedes == old_id
    assert old.observed_at >= T0 + 500


@pytest.mark.asyncio
@pytest.mark.unit
async def test_page_rewrite_validates_citations_and_limits(temp_data_dir) -> None:
    store = new_store(temp_data_dir)
    _seed(store, [((ALI, "阿梨"), "我养了只猫叫豆包"), ((ALI, "阿梨"), "我是数学系大三的")])

    def good_page(ids):
        return {
            "names"      : ["阿梨"],
            "brief"      : "数学系大三，养猫",
            "brief_notes": ids,
            "sections"   : {
                "stable": [
                    {"text": "数学系大三", "notes": ids[:1]},
                    {"text": "养了只猫叫豆包", "notes": ids[1:]},
                ]
            },
        }

    def page_from_notes(messages):
        ids = re.findall(r'"id": "(n[0-9a-f]+)"', messages[1]["content"])
        return good_page(ids)

    model = FakeModel(
        {
            "notes": [
                {
                    "kind"  : "person.fact",
                    "about" : ALI,
                    "text"  : "养了只猫叫豆包",
                    "source": "e1",
                    "quote" : "养了只猫叫豆包",
                },
                {
                    "kind"  : "person.fact",
                    "about" : ALI,
                    "text"  : "数学系大三",
                    "source": "e2",
                    "quote" : "数学系大三",
                },
            ]
        },
        page_from_notes,
    )
    await consolidate_scope(store, CFG, deps(model), GROUP, force=True)
    page = store.page(GROUP, f"person:{ALI}")
    assert page.brief == "数学系大三，养猫" and len(page.sections["stable"]) == 2
    notes = list(store.notes(GROUP).values())
    # 没有出处的行、超长的页面：整页作废。
    uncited = json.dumps(
        {"brief": "", "sections": {"stable": [{"text": "喜欢喝奶茶", "notes": []}]}}
    )
    assert (
        pages_mod.parse_page(
            uncited, subject=page.subject, scope=GROUP, notes=notes, old=page, now=T0
        )[1]
        == "uncited_line"
    )
    lines = PAGE_LIMITS["person"] // 120 + 1
    long  = json.dumps(
        {
            "brief"   : "",
            "sections": {"stable": [{"text": "很" * 120, "notes": [notes[0].id]}] * lines},
        }
    )
    assert (
        pages_mod.parse_page(
            long, subject=page.subject, scope=GROUP, notes=notes, old=page, now=T0
        )[1]
        == "over_limit"
    )


@pytest.mark.asyncio
@pytest.mark.unit
async def test_verify_retracts_unsupported_line(temp_data_dir) -> None:
    store = new_store(temp_data_dir)
    _seed(store, [((ALI, "阿梨"), "我室友养了只猫")])
    model = FakeModel(
        {
            "notes": [
                {
                    "kind"  : "person.fact",
                    "about" : ALI,
                    "text"  : "养了只猫",
                    "source": "e1",
                    "quote" : "室友养了只猫",
                }
            ]
        }
    )
    await consolidate_scope(store, CFG, deps(model), GROUP, force=True, rewrites=0)
    note = next(iter(store.notes(GROUP).values()))
    store.put_page(
        Page(
            subject  = f"person:{ALI}",
            scope    = GROUP,
            sections = {"stable": (PageLine("自己养了只猫", (note.id,)),)},
        )
    )
    checker = FakeModel({"results": [{"line": "L1", "verdict": "unsupported", "rewrite": ""}]})
    counters = await verify_lines(store, CFG, deps(checker), calls=1, force=True)
    assert counters["verify.unsupported"] == 1
    assert store.note(GROUP, note.id).status == "retracted"
    assert store.page(GROUP, f"person:{ALI}").sections["stable"] == ()
    out = recall(
        store,
        CFG,
        {"purpose": "reply", "speaker": {"user_id": ALI}, "text": "猫"},
        caller = "xiaoqing_chat",
        scope  = GROUP,
        now    = T0 + 3600,
    )
    assert "猫" not in out["blocks"]["speaker"]


def _page_with_line(store, note, text: str, section: str = "stable") -> None:
    store.put_page(
        Page(
            subject  = f"person:{ALI}",
            scope    = GROUP,
            sections = {section: (PageLine(text, (note.id,)),)},
        )
    )


async def _one_note(store, said: str, text: str, quote: str):
    _seed(store, [((BO, "阿波"), "你那个是什么"), ((ALI, "阿梨"), said)])
    model = FakeModel(
        {
            "notes": [
                {"kind": "person.fact", "about": ALI, "text": text, "source": "e2", "quote": quote}
            ]
        }
    )
    await consolidate_scope(store, CFG, deps(model), GROUP, force=True, rewrites=0)
    return next(iter(store.notes(GROUP).values()))


@pytest.mark.asyncio
@pytest.mark.unit
async def test_partly_supported_line_corrects_its_single_note_and_sees_context(
    temp_data_dir,
) -> None:
    store = new_store(temp_data_dir)
    note  = await _one_note(store, "健身卡", "办了一张年卡", "健身卡")
    _page_with_line(store, note, "办了一张健身年卡")
    checker = FakeModel(
        {"results": [{"line": "L1", "verdict": "partly", "rewrite": "有一张健身卡"}]}
    )
    await verify_lines(store, CFG, deps(checker), calls=1, force=True)
    sent = json.loads(checker.calls[0][1]["content"])
    # 原话带日期和星期，换算出来的具体日期才核对得了。
    assert re.fullmatch(r"\[\d\d-\d\d 周. \d\d:\d\d\] 阿梨：健身卡", sent[0]["original"][0])
    assert sent[0]["before"][0].endswith("阿波：你那个是什么")
    assert store.note(GROUP, note.id).text == "有一张健身卡"
    assert store.page(GROUP, f"person:{ALI}").sections["stable"][0].text == "有一张健身卡"


@pytest.mark.asyncio
@pytest.mark.unit
async def test_unreadable_model_output_keeps_the_batch_for_a_retry(temp_data_dir) -> None:
    """模型的输出读不出对象时这一批不算整理过；下一次给出能读的结果，照常写出笔记。"""

    store = new_store(temp_data_dir)
    _seed(store, [((ALI, "阿梨"), "我下周去杭州面试")])
    garbled = FakeModel("这一批我看不出要记什么。")
    counters = await consolidate_scope(store, CFG, deps(garbled), GROUP, force=True)
    assert counters["extract.unparsed"] == 1
    assert store.scope_state(GROUP)["watermark"] == 0
    assert store.notes(GROUP) == {}

    working = FakeModel({"notes": [_extracted("下周去杭州面试")]})
    counters = await consolidate_scope(store, CFG, deps(working), GROUP, force=True)
    assert len(working.calls) >= 1 and counters["notes.added"] == 1
    assert store.scope_state(GROUP)["watermark"] == 1
    assert store.scope_state(GROUP)["unparsed"] is None


@pytest.mark.asyncio
@pytest.mark.unit
async def test_batch_that_never_parses_is_let_go_after_a_few_tries(temp_data_dir) -> None:
    """同一批连着读不出来：前两次留着重试，第三次放过，后面的消息才整理得到。"""

    store = new_store(temp_data_dir)
    _seed(store, [((ALI, "阿梨"), "今天好累")])
    for expected in (0, 0, 1):
        counters = await consolidate_scope(
            store, CFG, deps(FakeModel("不是 JSON")), GROUP, force=True
        )
        assert counters["extract.unparsed"] == 1
        assert store.scope_state(GROUP)["watermark"] == expected
    assert counters["extract.abandoned"] == 1


@pytest.mark.asyncio
@pytest.mark.unit
async def test_budget_is_reserved_before_calls_and_failures_keep_watermark(temp_data_dir) -> None:
    store = new_store(temp_data_dir)
    _seed(store, [((ALI, "阿梨"), "今天好累")])
    cfg = MemoryConfig(max_llm_calls_per_day=0)
    model    = FakeModel()
    counters = await consolidate_scope(store, cfg, deps(model), GROUP)
    assert model.calls == [] and counters["llm.budget_exhausted"] >= 1
    assert store.scope_state(GROUP)["watermark"] == 0
    broken   = FakeModel(RuntimeError("upstream down"))
    counters = await consolidate_scope(store, MemoryConfig(), deps(broken), GROUP)
    assert counters["extract.failed"] == 1 and store.scope_state(GROUP)["watermark"] == 0
    assert store.calls_used(deps(broken).day()) == 1


@pytest.mark.asyncio
@pytest.mark.unit
async def test_facts_learned_while_doing_an_errand_stay_facts(temp_data_dir) -> None:
    store = new_store(temp_data_dir)
    record(
        store,
        agent_user(GROUP),
        GROUP,
        events=[
            task_event("订了周五去成都的高铁，记账默认用微信", ALI, "阿梨", "t1", task_id="t1"),
        ],
        now=T0 + 10,
    )
    model = FakeModel(
        {
            "notes": [
                {
                    "kind"  : "person.fact",
                    "about" : ALI,
                    "text"  : "周五去成都",
                    "source": "e1",
                    "quote" : "订了周五去成都的高铁",
                },
                {
                    "kind"  : "person.pref",
                    "about" : ALI,
                    "text"  : "记账默认用微信",
                    "source": "e1",
                    "quote" : "记账默认用微信",
                },
            ]
        }
    )
    await consolidate_scope(store, CFG, deps(model), GROUP, force=True, rewrites=0)
    kinds = {note.text: note.kind for note in store.notes(GROUP).values()}
    assert kinds["周五去成都"] == "person.fact"
    assert kinds["记账默认用微信"] == "person.pref"


class _HeldModel:
    """模型调用停在半路，等测试放行后才返回预置的输出。"""

    def __init__(self, output: dict) -> None:
        self.output  = output
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def __call__(self, _messages) -> str:
        self.started.set()
        await self.release.wait()
        return json.dumps(self.output, ensure_ascii=False)


@pytest.mark.asyncio
async def test_scope_cleared_while_the_self_page_is_being_written_stays_cleared(
    temp_data_dir,
) -> None:
    """自我页正写到一半，一个会话被清空：照它的自我记录写的内容不会随模型的输出写回来。"""

    store = new_store(temp_data_dir)
    store.put_notes(
        GLOBAL,
        [
            Note(
                id          = note_id,
                kind        = "self.story",
                scope       = GLOBAL,
                subject     = "self",
                text        = text,
                data        = {"origin_scope": origin},
                created_at  = T0,
                observed_at = T0,
            )
            for note_id, text, origin in (
                ("gone", "在私聊里讲的往事", "u7"),
                ("kept", "在别处讲的往事", "u8"),
            )
        ],
    )
    model = _HeldModel(
        {
            "brief"      : "在私聊里讲的往事，在别处讲的往事",
            "brief_notes": ["gone", "kept"],
            "sections"   : {},
        }
    )
    running = asyncio.create_task(
        consolidate_self(
            store,
            CFG,
            Deps(complete=model, bot_name="小青", zone=ZONE, clock=lambda: T0),
            force=True,
        )
    )
    await model.started.wait()

    await asyncio.to_thread(forget, store, {"all": True}, scope="u7")
    model.release.set()
    await running

    assert store.note(GLOBAL, "gone") is None
    page = store.page(GLOBAL, "self")
    assert page is None or "私聊" not in json.dumps(page.to_json(), ensure_ascii=False)


def _old_fact(store) -> None:
    store.put_notes(
        GROUP,
        [
            Note(
                id          = "old",
                kind        = "person.fact",
                scope       = GROUP,
                subject     = f"person:{ALI}",
                text        = "养了一只橘猫",
                created_at  = T0,
                observed_at = T0,
            )
        ],
    )


_REVISED = "其实养的是两只橘猫"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "payload"),
    [
        ({"same": [{"id": "old", "source": "e1", "quote": _REVISED}]}, {"ids": ["old"]}),
        (
            {"changed": [{"id": "old", "source": "e1", "quote": _REVISED, "text": _REVISED}]},
            {"ids": ["old"]},
        ),
        (
            {"changed": [{"id": "old", "source": "e1", "quote": _REVISED, "text": _REVISED}]},
            {"user_id": ALI},
        ),
        ({"notes": [_extracted(_REVISED)]}, {"user_id": ALI}),
    ],
)
async def test_nothing_derived_from_forgotten_input_is_written_after_the_model_returns(
    temp_data_dir, answer: dict, payload: dict
) -> None:
    store = new_store(temp_data_dir)
    _old_fact(store)
    _seed(store, [((ALI, "阿梨"), _REVISED)])
    model   = _HeldModel(answer)
    running = asyncio.create_task(
        extract_scope(
            store,
            CFG,
            Deps(complete=model, bot_name="小青", zone=ZONE, clock=lambda: T0 + 200),
            GROUP,
            force=True,
        )
    )
    await model.started.wait()

    await asyncio.to_thread(forget, store, payload, scope=GROUP)
    model.release.set()
    await running

    assert store.notes(GROUP) == {}


@pytest.mark.asyncio
@pytest.mark.unit
async def test_messages_from_before_a_person_was_forgotten_do_not_bring_him_back(
    temp_data_dir,
) -> None:
    """忘掉一个人时还没整理的旧消息，之后整理到也不再记成关于他的事；他之后说的照常记。"""

    store = new_store(temp_data_dir)
    _old_fact(store)
    _seed(store, [((ALI, "阿梨"), _REVISED)])
    forget(store, {"user_id": ALI}, scope=GROUP)

    earlier = FakeModel({"notes": [_extracted(_REVISED)]})
    await extract_scope(store, CFG, deps(earlier), GROUP, force=True)
    assert store.notes(GROUP) == {}

    later = time.time() + 60
    record(
        store,
        chat_user(GROUP),
        GROUP,
        events=[user_event("我搬到杭州了", ALI, "阿梨", "after", ts=later)],
        now=later,
    )
    current = FakeModel({"notes": [_extracted("我搬到杭州了", "e2")]})
    await extract_scope(store, CFG, deps(current, clock=lambda: later + 10), GROUP, force=True)
    assert [note.text for note in store.notes(GROUP).values()] == ["我搬到杭州了"]
