"""整理：摘录核对、说话人一致、重复只更新印证时间、改口替换、页面校验与回退、核对撤回、预算、遗忘期间的写入。"""

from __future__ import annotations

import asyncio
import json
import re
import time

import pytest

from core.runtime.identity import IdentityRegistry
from core.sdk.address import owner_scope
from plugins.xiaoqing_memory.commands import page_text
from plugins.xiaoqing_memory.config import MemoryConfig
from plugins.xiaoqing_memory.consolidate import pages as pages_mod
from plugins.xiaoqing_memory.consolidate.runner import (
    Deps,
    consolidate_scope,
    consolidate_self,
    extract_scope,
    prune_scope,
    rewrite_quiet_scope,
    verify_lines,
)
from plugins.xiaoqing_memory.model import GLOBAL, PAGE_LIMITS, Note, Page, PageLine
from plugins.xiaoqing_memory.ops import forget
from plugins.xiaoqing_memory.recall import live_page, recall
from tests.helpers import private_scope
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
from tests.helpers.xiaoqing_memory_test_support import memory_store as memory_store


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
        "about" : f"qq:{ALI}",
        "source": source,
        "quote" : quote or text,
        "text"  : text,
    }


@pytest.mark.unit
async def test_extract_checks_quotes_and_speakers(store):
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
    assert fact.subject == f"person:qq:{ALI}" and fact.quote == "下周三去杭州面试后端"
    assert (
        notes["群友会互相打气"].confidence == "reported"
        and notes["群友会互相打气"].data["speaker"] == "阿博"
    )
    assert counters["extract.rejected"] == 3
    assert store.scope_state(GROUP)["watermark"] == 3
    # 没有模型调用也能取用：新笔记按确定性规则追加进页面。
    page = store.page(GROUP, f"person:qq:{ALI}")
    assert page is not None and page.note_ids() == {fact.id}


@pytest.mark.unit
async def test_repeats_touch_and_changes_supersede_with_new_wording_and_usage(store):
    _seed(store, [((ALI, "阿梨"), "我住在苏州园区")])
    first = FakeModel(
        {
            "notes": [
                {
                    "kind"     : "person.fact",
                    "about"    : f"qq:{ALI}",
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
                    "about"    : f"qq:{ALI}",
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

    # 他不想再被提起：换成新的说法时用法跟着收紧；之后再改说法，用法也不会放松。
    async def change(note, said: str, ts: float, **wording):
        record(store, chat_user(GROUP), GROUP, events=[user_event(said, ALI, "阿梨", said, ts=ts)])
        item  = {"id": note.id, "source": f"e{store.scope_state(GROUP)['next_seq'] - 1}"}
        model = FakeModel({"changed": [{**item, "quote": said[:6], **wording}]})
        await consolidate_scope(store, CFG, deps(model), GROUP, force=True, rewrites=0)
        return next(later for later in store.notes(GROUP).values() if later.supersedes == note.id)

    avoided = await change(new, "搬家的事别再提了", T0 + 800, text="要搬家，别提", usage="avoid")
    latest = await change(
        avoided, "改成下下个月搬了", T0 + 900, text="下下个月搬去上海", usage="normal"
    )
    assert (avoided.usage, latest.usage, latest.text) == ("avoid", "avoid", "下下个月搬去上海")


@pytest.mark.unit
async def test_page_rewrite_validates_citations_and_trims_to_the_limit(store):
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
                    "about" : f"qq:{ALI}",
                    "text"  : "养了只猫叫豆包",
                    "source": "e1",
                    "quote" : "养了只猫叫豆包",
                },
                {
                    "kind"  : "person.fact",
                    "about" : f"qq:{ALI}",
                    "text"  : "数学系大三",
                    "source": "e2",
                    "quote" : "数学系大三",
                },
            ]
        },
        page_from_notes,
    )
    await consolidate_scope(store, CFG, deps(model), GROUP, force=True)
    page = store.page(GROUP, f"person:qq:{ALI}")
    assert page.brief == "数学系大三，养猫" and len(page.sections["stable"]) == 2
    notes = list(store.notes(GROUP).values())
    # 没有出处的行：整页作废。
    uncited = json.dumps(
        {"brief": "", "sections": {"stable": [{"text": "喜欢喝奶茶", "notes": []}]}}
    )
    assert (
        pages_mod.parse_page(
            uncited, subject=page.subject, scope=GROUP, notes=notes, old=page, now=T0
        )[1]
        == "uncited_line"
    )


@pytest.mark.unit
def test_page_over_the_limit_drops_its_least_important_oldest_lines():
    """模型写的页面超出字数上限时删行到放得下：别主动提的和办事习惯留着，先删“最近在忙”里最久没说起的。"""

    subject = f"person:qq:{ALI}"
    busy    = [
        Note(
            f"busy{day}", "person.fact", GROUP, subject, f"第{day}天在忙的事", observed_at=T0 + day
        )
        for day in range(8)
    ]
    hush = busy[0].with_changes(id="hush", text="挂科的事别提", usage="avoid", observed_at=T0 - 90)
    habit = busy[0].with_changes(id="habit", kind="person.pref", text="记账默认走微信")
    written = {
        "brief"   : "",
        "sections": {
            "avoid"  : [{"text": hush.text, "notes": ["hush"]}],
            "errands": [{"text": habit.text, "notes": ["habit"]}],
            # 模型把新的写在前面；该删哪行看依据是哪天说的，不看写在第几行。
            "recent": [
                {"text": f"{day}" * 120, "notes": [f"busy{day}"]} for day in reversed(range(8))
            ],
        },
    }
    page, reason = pages_mod.parse_page(
        json.dumps(written),
        subject = subject,
        scope   = GROUP,
        notes   = [*busy, hush, habit],
        old     = None,
        now     = T0 + 10,
    )
    assert page is not None and reason == "" and page.char_count() <= PAGE_LIMITS["person"]
    assert page.sections["avoid"] and page.sections["errands"]
    assert [line.note_ids for line in page.sections["recent"]] == [
        (f"busy{day}",) for day in reversed(range(1, 8))
    ]


@pytest.mark.unit
async def test_page_retains_supported_evidence_and_is_rewritten_after_pruning(store, temp_data_dir):
    subject = f"person:qq:{ALI}"
    fact    = Note(
        "n1", "person.fact", GROUP, subject, "喜欢星图", created_at=T0 - 6, observed_at=T0 - 6
    )
    dated = fact.with_changes(id="n2", text="昨日出差", data={"ends_at": T0 - 1})
    debt = fact.with_changes(
        id="n3", kind="work.task", text="还欠一次盘点", data={"status": "needs_user"}
    )
    done = debt.with_changes(id="n4", text="已记午饭", data={"status": "done"})
    misplaced = fact.with_changes(id="n5", text="收集旧地图")
    store.put_notes(GROUP, (fact, dated, debt, done, misplaced))
    original = Page(
        subject,
        GROUP,
        brief          = "出差买星图",
        brief_note_ids = ("n1", "n2"),
        sections       = {
            "work" : (PageLine("买了星图和午饭", ("n1", "n4")),),
            "avoid": (PageLine(misplaced.text, ("n5",)),),
        },
        updated_at     = T0,
        version        = 7,
        prompt_version = pages_mod.PROMPT_VERSION,
    )
    store.put_page(original)
    assert pages_mod.pending_subjects(store.notes(GROUP), store.pages(GROUP), GROUP, T0 + 1)
    view = live_page(original, store.notes(GROUP), GROUP, T0 + 1)
    assert view and view.note_ids() == {"n1", "n5"} and not view.brief
    assert "已记午饭" not in page_text(store, GROUP, str(ALI))
    prune_scope(store, CFG, GROUP, T0 + 1)
    restarted = new_store(temp_data_dir)
    assert pages_mod.pending_subjects(restarted.notes(GROUP), restarted.pages(GROUP), GROUP, T0 + 2)
    await rewrite_quiet_scope(restarted, CFG, deps(FakeModel()), GROUP, rewrites=0)
    fallback = restarted.page(GROUP, subject)
    assert fallback and fallback.sections["between_us"][0].note_ids == ("n3",)
    assert {"n1", "n3", "n5"} == fallback.note_ids()
    model = FakeModel(
        {
            "brief"      : "喜欢星图",
            "brief_notes": ["n1"],
            "sections"   : {
                "recent"    : [{"text": "收集旧地图", "notes": ["n5"]}],
                "between_us": [{"text": "还欠一次盘点", "notes": ["n3"]}],
            },
        }
    )
    await rewrite_quiet_scope(restarted, CFG, deps(model), GROUP, rewrites=1)
    final = restarted.page(GROUP, subject)
    assert final and final.version > 7 and final.brief == fact.text
    assert not pages_mod.pending_subjects(
        restarted.notes(GROUP), restarted.pages(GROUP), GROUP, T0 + 3
    )


@pytest.mark.unit
def test_self_page_waits_for_a_brief_and_takes_what_was_said_in_three_weeks():
    note = Note(
        "n1",
        "self.story",
        GLOBAL,
        "self",
        "听过太阳风的声音",
        created_at  = T0 - 2,
        observed_at = T0 - 2,
    )
    page = Page(
        "self",
        GLOBAL,
        sections       = {"stories": (PageLine(note.text, (note.id,)),)},
        updated_at     = T0,
        prompt_version = pages_mod.PROMPT_VERSION,
    )
    assert pages_mod.self_pending({note.id: note}, page, T0 + 1) == 1
    assert (
        pages_mod.self_pending({note.id: note.with_changes(status="retracted")}, page, T0 + 1) == 0
    )
    # 近况按说的时间算三周：三周前说的、这几天才记下的不再进自我页。
    said = Note(
        "n2",
        "self.state",
        GLOBAL,
        "self",
        "在赶期中报告",
        created_at  = T0 - 2 * 86400,
        observed_at = T0 - 22 * 86400,
    )
    assert pages_mod.self_pending({said.id: said}, None, T0) == 0


@pytest.mark.unit
async def test_verify_retracts_unsupported_line(store):
    _seed(store, [((ALI, "阿梨"), "我室友养了只猫")])
    model = FakeModel(
        {
            "notes": [
                {
                    "kind"  : "person.fact",
                    "about" : f"qq:{ALI}",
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
            subject  = f"person:qq:{ALI}",
            scope    = GROUP,
            sections = {"stable": (PageLine("自己养了只猫", (note.id,)),)},
        )
    )
    checker = FakeModel({"results": [{"line": "L1", "verdict": "unsupported", "rewrite": ""}]})
    counters = await verify_lines(store, CFG, deps(checker), calls=1)
    assert counters["verify.unsupported"] == 1
    assert store.note(GROUP, note.id).status == "retracted"
    assert store.page(GROUP, f"person:qq:{ALI}").sections["stable"] == ()
    out = recall(
        store,
        CFG,
        {"purpose": "reply", "speaker": {"user_id": ALI}, "text": "猫"},
        caller = "xiaoqing_chat",
        scope  = GROUP,
        zone   = ZONE,
        now    = T0 + 3600,
    )
    assert "猫" not in out["blocks"]["speaker"]


def _page_with_line(store, note, text: str, section: str = "stable") -> None:
    store.put_page(
        Page(
            subject  = f"person:qq:{ALI}",
            scope    = GROUP,
            sections = {section: (PageLine(text, (note.id,)),)},
        )
    )


async def _one_note(store, said: str, text: str, quote: str):
    _seed(store, [((BO, "阿波"), "你那个是什么"), ((ALI, "阿梨"), said)])
    model = FakeModel(
        {
            "notes": [
                {
                    "kind"  : "person.fact",
                    "about" : f"qq:{ALI}",
                    "text"  : text,
                    "source": "e2",
                    "quote" : quote,
                }
            ]
        }
    )
    await consolidate_scope(store, CFG, deps(model), GROUP, force=True, rewrites=0)
    return next(iter(store.notes(GROUP).values()))


@pytest.mark.unit
async def test_partly_supported_line_corrects_its_single_note_and_sees_context(store):
    note = await _one_note(store, "健身卡", "办了一张年卡", "健身卡")
    _page_with_line(store, note, "办了一张健身年卡")
    checker = FakeModel(
        {"results": [{"line": "L1", "verdict": "partly", "rewrite": "有一张健身卡"}]}
    )
    await verify_lines(store, CFG, deps(checker), calls=1)
    sent = json.loads(checker.calls[0][1]["content"])
    # 原话带日期和星期，换算出来的具体日期才核对得了。
    assert re.fullmatch(r"\[\d\d-\d\d 周. \d\d:\d\d\] 阿梨：健身卡", sent[0]["original"][0])
    assert sent[0]["before"][0].endswith("阿波：你那个是什么")
    assert store.note(GROUP, note.id).text == "有一张健身卡"
    assert store.page(GROUP, f"person:qq:{ALI}").sections["stable"][0].text == "有一张健身卡"


@pytest.mark.unit
async def test_unreadable_model_output_keeps_the_batch_for_a_retry(store):
    """模型的输出读不出对象时这一批不算整理过；下一次给出能读的结果，照常写出笔记。"""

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


@pytest.mark.unit
async def test_batch_that_never_parses_is_let_go_after_a_few_tries(store):
    """同一批连着读不出来：前两次留着重试，第三次放过，后面的消息才整理得到。"""

    _seed(store, [((ALI, "阿梨"), "今天好累")])
    for expected in (0, 0, 1):
        counters = await consolidate_scope(
            store, CFG, deps(FakeModel("不是 JSON")), GROUP, force=True
        )
        assert counters["extract.unparsed"] == 1
        assert store.scope_state(GROUP)["watermark"] == expected
    assert counters["extract.abandoned"] == 1


@pytest.mark.unit
async def test_budget_is_reserved_before_calls_and_failures_keep_watermark(store):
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


@pytest.mark.unit
async def test_errands_teach_his_own_words_and_the_habit_follows_him_into_private(store):
    """从办事里记的是发起人自己说的话：办理结果给模型看、不能当出处，她的回复不给；请求在聊天里
    已经有时不再抄一遍。群里办事时他说的习惯，回到和他的私聊里也记得。"""

    request = "订了周五去成都的高铁，以后行程按时间排序"
    result  = "办成了；/trip add 周五 成都 --group 车次"
    record(
        store, chat_user(GROUP), GROUP, events=[user_event(request, ALI, "阿梨", "m1")], now=T0 + 5
    )
    record(
        store,
        agent_user(GROUP),
        GROUP,
        events=[
            task_event(
                f"原话：{request}\n回复：默认按车次分组",
                ALI,
                "阿梨",
                "t1",
                task_id = "t1",
                request = request,
                result  = result,
            )
        ],
        now=T0 + 10,
    )

    def learned(text: str, source: str, quote: str, kind: str = "person.pref") -> dict:
        return {"kind": kind, "about": f"qq:{ALI}", "text": text, "source": source, "quote": quote}

    model = FakeModel(
        {
            "notes": [
                learned("周五去成都", "e1", "订了周五去成都的高铁", "person.fact"),
                learned("行程按时间排序", "e2", "以后行程按时间排序"),
                learned("按车次分组", "e2", "默认按车次分组"),
                learned("行程按车次归类", "e2", "--group 车次"),
            ]
        }
    )
    await consolidate_scope(store, CFG, deps(model), GROUP, force=True, rewrites=0)
    kinds = {note.text: note.kind for note in store.notes(GROUP).values()}
    assert kinds["周五去成都"] == "person.fact"
    assert kinds["行程按时间排序"] == "person.pref"
    assert "按车次分组" not in kinds and "行程按车次归类" not in kinds
    shown = model.calls[0][1]["content"]
    assert shown.count(request) == 1 and result in shown and "默认按车次分组" not in shown

    payload = {"purpose": "reply", "speaker": {"user_id": ALI, "name": "阿梨"}, "text": "在吗"}
    private = recall(
        store,
        CFG,
        payload,
        caller = "xiaoqing_chat",
        scope  = private_scope(ALI),
        zone   = ZONE,
        now    = T0 + 7200,
    )
    assert "行程按时间排序（在群里说的）" in private["blocks"]["speaker"]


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


async def test_scope_cleared_while_the_self_page_is_being_written_stays_cleared(store):
    """自我页正写到一半，一个会话被清空：照它的自我记录写的内容不会随模型的输出写回来。"""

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
                ("gone", "在私聊里讲的往事", private_scope(7)),
                ("kept", "在别处讲的往事", private_scope(8)),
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

    await asyncio.to_thread(store.forget_scope, private_scope(7))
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
                subject     = f"person:qq:{ALI}",
                text        = "养了一只橘猫",
                created_at  = T0,
                observed_at = T0,
            )
        ],
    )


_REVISED = "其实养的是两只橘猫"


@pytest.mark.parametrize(
    ("answer", "target"),
    [
        ({"same": [{"id": "old", "source": "e1", "quote": _REVISED}]}, "old"),
        (
            {"changed": [{"id": "old", "source": "e1", "quote": _REVISED, "text": _REVISED}]},
            "old",
        ),
        (
            {"changed": [{"id": "old", "source": "e1", "quote": _REVISED, "text": _REVISED}]},
            f"qq:{ALI}",
        ),
        ({"notes": [_extracted(_REVISED)]}, f"qq:{ALI}"),
    ],
)
async def test_nothing_derived_from_forgotten_input_is_written_after_the_model_returns(
    store, answer: dict, target: str
):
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

    await asyncio.to_thread(forget, store, GROUP, target)
    model.release.set()
    await running

    assert store.notes(GROUP) == {}


@pytest.mark.unit
async def test_messages_from_before_a_person_was_forgotten_do_not_bring_him_back(store):
    """忘掉一个人时还没整理的旧消息，之后整理到也不再记成关于他的事；他之后说的照常记。"""

    _old_fact(store)
    _seed(store, [((ALI, "阿梨"), _REVISED)])
    forget(store, GROUP, f"qq:{ALI}")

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


@pytest.mark.parametrize("scope", [GROUP, private_scope(ALI)])
async def test_linking_accounts_keeps_the_moment_a_person_was_forgotten(store, scope):
    """副账号被忘掉后再绑定：忘掉之前说的话，合并后也不会重新记成主账号的事。"""

    event = user_event(_REVISED, ALI, "阿梨", "before", ts=T0)
    record(store, chat_user(scope), scope, events=[event], now=T0 + 100)
    forget(store, scope, f"qq:{ALI}")
    links = IdentityRegistry(store.data_dir.parent / "identity.sqlite3", {})
    hooks = {"memory": store.migrate_owner}
    _, code = links.command("tg:9", "link", "", hooks, None)
    links.command(f"qq:{ALI}", "link", code + " --merge", hooks, None)

    target = owner_scope("tg:9") if scope != GROUP else GROUP
    model  = FakeModel({"notes": [{**_extracted(_REVISED), "about": "tg:9"}]})
    await extract_scope(store, CFG, deps(model), target, force=True)
    assert store.notes(target) == {}


async def test_linking_accounts_leaves_a_pruned_original_unresolved(store):
    """合并私聊时，笔记引用的原话已经过了保留期，在主账号的私聊里也查不到，不会指到另一条消息上。"""

    source = private_scope(ALI)
    events = [
        user_event("我在杭州上过学", ALI, "阿梨", "old", ts=T0 - 400 * 86400),
        user_event("今天下雨了", ALI, "阿梨", "new", ts=T0),
    ]
    record(store, chat_user(source), source, events=events, now=T0 + 100)
    model = FakeModel({"notes": [_extracted("我在杭州上过学")]})
    await extract_scope(store, CFG, deps(model), source, force=True)
    assert store.events.prune(source, keep_days=30, now=T0 + 100) == {1}
    links = IdentityRegistry(store.data_dir.parent / "identity.sqlite3", {})
    hooks = {"memory": store.migrate_owner}
    _, code = links.command("tg:9", "link", "", hooks, None)
    links.command(f"qq:{ALI}", "link", code + " --merge", hooks, None)

    target = owner_scope("tg:9")
    (note,) = store.notes(target).values()
    (cited,) = note.sources
    assert cited["scope"] == target and store.events.get(target, cited["seq"]) is None
    assert [event.text for event in store.events.events(target)] == ["今天下雨了"]
