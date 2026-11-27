"""事件追加、换月、末行损坏、幂等键、重置代际；写入时对每类笔记的本地核对（含承诺说好的时刻）。"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from plugins.xiaoqing_memory.events import month_of
from plugins.xiaoqing_memory.model import GLOBAL, Note, Page, PageLine
from plugins.xiaoqing_memory.scopes import note_visible
from plugins.xiaoqing_memory.store import MemoryStore
from tests.helpers.xiaoqing_memory_test_support import (
    ALI,
    BO,
    GROUP,
    T0,
    agent_user,
    bot_event,
    chat_user,
    life_system,
    new_store,
    record,
    task_event,
    user_event,
)


@pytest.mark.unit
def test_events_append_dedupe_and_survive_restart(temp_data_dir) -> None:
    store  = new_store(temp_data_dir)
    caller = chat_user(GROUP)
    first  = record(
        store, caller, GROUP, events=[user_event("你好", ALI, "阿梨", "k1"), bot_event("嗨", "k2")]
    )
    assert first["seqs"] == [1, 2]
    again = record(
        store,
        caller,
        GROUP,
        events=[user_event("你好", ALI, "阿梨", "k1"), user_event("在吗", BO, "阿博", "k3")],
    )
    assert again["seqs"] == [None, 3]
    reopened = MemoryStore(store.data_dir)
    assert [event.seq for event in reopened.events.events(GROUP)] == [1, 2, 3]
    assert reopened.events.by_key(GROUP, "k3").text == "在吗"
    # 重启后继续编号，不重用。
    assert record(reopened, caller, GROUP, events=[bot_event("在", "k4")])["seqs"] == [4]


@pytest.mark.unit
def test_month_rollover_and_corrupt_tail_line(temp_data_dir) -> None:
    store  = new_store(temp_data_dir)
    caller = chat_user(GROUP)
    october = datetime(2026, 10, 31, 23, 0, tzinfo=UTC).timestamp()
    november = datetime(2026, 11, 1, 1, 0, tzinfo=UTC).timestamp()
    record(
        store,
        caller,
        GROUP,
        events=[user_event("十月", ALI, "阿梨", "a", ts=october)],
        now=november,
    )
    record(
        store,
        caller,
        GROUP,
        events=[user_event("十一月", ALI, "阿梨", "b", ts=november)],
        now=november,
    )
    files = sorted(path.name for path in (store.data_dir / "events" / GROUP).glob("*.jsonl"))
    assert files == [f"{month_of(october)}.jsonl", f"{month_of(november)}.jsonl"]
    path = store.data_dir / "events" / GROUP / files[-1]
    with path.open("a", encoding="utf-8") as handle:
        handle.write('{"seq": 99, "text": "写到一半')
    reopened = MemoryStore(store.data_dir)
    assert [event.text for event in reopened.events.events(GROUP)] == ["十月", "十一月"]
    record(reopened, caller, GROUP, events=[bot_event("续上", "c", ts=november)], now=november)
    lines = path.read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[-1])["text"] == "续上"
    assert [event.text for event in MemoryStore(store.data_dir).events.events(GROUP)][-1] == "续上"


@pytest.mark.unit
def test_wrong_writer_and_origin_are_rejected(temp_data_dir) -> None:
    store = new_store(temp_data_dir)
    out = record(store, agent_user("u7"), "u7", events=[user_event("x", 7, "七", "a")])
    assert out["seqs"] == [None] and out["rejected"][0]["reason"] == "event_kind"
    bad_origin = dict(user_event("x", 7, "七", "b"), origin="web")
    out = record(store, chat_user("u7"), "u7", events=[bad_origin])
    assert out["rejected"][0]["reason"] == "event_origin"
    out = record(store, life_system(), GLOBAL, events=[user_event("x", 7, "七", "c")])
    assert out["rejected"][0]["reason"] == "event_kind"


@pytest.mark.unit
def test_self_notes_need_her_own_delivered_words(temp_data_dir) -> None:
    store  = new_store(temp_data_dir)
    caller = chat_user("u7")
    record(
        store,
        caller,
        "u7",
        events=[user_event("你在干嘛", 7, "七", "u1"), bot_event("刚下课，在食堂排队", "b1")],
    )
    ok = record(
        store,
        caller,
        "u7",
        ops=[
            {
                "op"     : "add",
                "kind"   : "self.state",
                "text"   : "在食堂排队",
                "hours"  : 2,
                "sources": [{"key": "b1"}],
            },
            {
                "op"     : "add",
                "kind"   : "self.promise",
                "text"   : "晚点把笔记发你",
                "hours"  : 24,
                "scope"  : "global",
                "sources": [{"key": "b1"}],
                "data"   : {"counterpart": "七"},
            },
            {"op": "add", "kind": "self.plan", "text": "晚上去自习", "sources": [{"key": "u1"}]},
        ],
    )
    said = store.note("u7", ok["ids"][0])
    assert said is not None and said.data["origin_scope"] == "u7"
    # 承诺只留在原范围，不能记进 global。
    assert ok["ids"][1] is None and ok["rejected"][0]["reason"] == "scope_not_allowed"
    # 出处是对方的话，不是她自己说的。
    assert ok["ids"][2] is None and ok["rejected"][1]["reason"] == "source_not_self"
    dup = record(
        store,
        caller,
        "u7",
        ops=[
            {
                "op"     : "add",
                "kind"   : "self.state",
                "text"   : "在食堂排队呢",
                "hours"  : 2,
                "sources": [{"key": "b1"}],
            },
        ],
    )
    assert dup["ids"] == [ok["ids"][0]]


@pytest.mark.unit
def test_her_words_in_a_private_chat_stay_there_and_group_ones_are_shared(temp_data_dir) -> None:
    store = new_store(temp_data_dir)
    state = {"op": "add", "kind": "self.state", "hours": 2, "scope": "global"}
    for scope, text in (("u7", "已下载好透射光谱数据"), (GROUP, "在图书馆")):
        record(store, chat_user(scope), scope, events=[bot_event(text, f"b-{scope}")])
    private = record(
        store,
        chat_user("u7"),
        "u7",
        ops=[{**state, "text": "已下载好透射光谱数据", "sources": [{"key": "b-u7"}]}],
    )
    group = record(
        store,
        chat_user(GROUP),
        GROUP,
        ops=[{**state, "text": "在图书馆", "sources": [{"key": f"b-{GROUP}"}]}],
    )

    # 私聊里说的不能记进 global，只记在这个私聊、只在这里看得到
    assert private["rejected"][0]["reason"] == "scope_not_allowed"
    kept = record(
        store,
        chat_user("u7"),
        "u7",
        ops=[{**state, "scope": "", "text": "已下载好透射光谱数据", "sources": [{"key": "b-u7"}]}],
    )
    said = store.note("u7", kept["ids"][0])
    assert said is not None
    assert [reader for reader in ("u7", "u8", GROUP) if note_visible(said, reader)] == ["u7"]
    # 群里说的照旧记进 global，各处都看得到
    shared = store.note(GLOBAL, group["ids"][0])
    assert shared is not None and shared.data["origin_scope"] == GROUP
    assert all(note_visible(shared, reader) for reader in ("u7", "u8", "g301"))


@pytest.mark.unit
def test_promise_keeps_a_due_moment_only_within_its_lifetime(temp_data_dir) -> None:
    store  = new_store(temp_data_dir)
    caller = chat_user("u7")
    record(store, caller, "u7", events=[bot_event("周五前把讲义整理好发你", "b1")])

    def promise(text: str, due_at: float, hours: float = 12) -> Note:
        op  = {"op": "add", "kind": "self.promise", "text": text, "hours": hours}
        out = record(
            store,
            caller,
            "u7",
            ops=[{**op, "sources": [{"key": "b1"}], "data": {"due_at": due_at}}],
        )
        note = store.note("u7", out["ids"][0])
        assert note is not None
        return note

    friday = promise("周五前把讲义发给对方", T0 + 3 * 86400)
    assert friday.data["due_at"] == T0 + 3 * 86400
    assert friday.expires_at == T0 + 4 * 86400, "说好的时刻过后再留一天，才来得及提起"
    for text, due_at in (("借对方的书还回去", T0 - 60), ("给对方寄明信片", T0 + 8 * 86400)):
        assert "due_at" not in promise(text, due_at).data, "已经过了或者超出承诺能活的时长的不算数"


@pytest.mark.unit
def test_loops_require_the_speaker_and_merge_reschedules(temp_data_dir) -> None:
    store  = new_store(temp_data_dir)
    caller = chat_user(GROUP)
    record(
        store,
        caller,
        GROUP,
        events=[user_event("周五面试好慌", ALI, "阿梨", "m1"), bot_event("加油", "m2")],
    )
    due = T0 + 2 * 86400
    out = record(
        store,
        caller,
        GROUP,
        ops=[
            {
                "op"     : "add",
                "kind"   : "person.loop",
                "text"   : "周五的面试",
                "data"   : {"user_id": ALI, "due_at": due},
                "sources": [{"key": "m2"}],
            },
            {
                "op"  : "add",
                "kind": "person.loop",
                "text": "周五的面试",
                "data": {"user_id": BO, "due_at": due},
            },
        ],
    )
    loop_id = out["ids"][0]
    assert loop_id and out["rejected"][0]["reason"] == "speaker_not_in_dialogue"
    moved = record(
        store,
        caller,
        GROUP,
        ops=[
            {
                "op"  : "add",
                "kind": "person.loop",
                "text": "周五的面试",
                "data": {"user_id": ALI, "due_at": due + 86400},
            },
        ],
    )
    assert moved["ids"] == [loop_id]
    assert store.note(GROUP, loop_id).data["due_at"] == due + 86400
    closed = record(store, caller, GROUP, ops=[{"op": "close", "id": loop_id, "status": "done"}])
    assert closed["ids"] == [loop_id] and store.note(GROUP, loop_id).status == "done"
    # 别的群不能结束这个群的话头。
    other = record(store, chat_user("g301"), "g301", ops=[{"op": "close", "id": loop_id}])
    assert other["rejected"][0]["reason"] == "not_found"


@pytest.mark.unit
def test_task_event_leaves_a_work_note_about_the_initiator(temp_data_dir) -> None:
    store = new_store(temp_data_dir)
    out   = record(
        store,
        agent_user("u7"),
        "u7",
        events=[
            task_event(
                "原话：记一笔午饭 25 元\n结果：已记账",
                7,
                "七",
                "task:t1",
                task_id = "t1",
                status  = "done",
                summary = "帮他记了一笔午饭 25 元",
            ),
        ],
    )
    assert out["seqs"] == [1]
    notes = [note for note in store.notes("u7").values() if note.kind == "work.task"]
    assert len(notes) == 1 and notes[0].subject == "person:7" and notes[0].origin == "tool"
    assert notes[0].text == "帮他记了一笔午饭 25 元"


@pytest.mark.unit
def test_life_notes_are_global_upserts_with_web_origin(temp_data_dir) -> None:
    store = new_store(temp_data_dir)
    op    = {
        "op"       : "add",
        "kind"     : "episode",
        "key"      : "ep1",
        "text"     : "看了一个讲猎户座星云怎么拍的视频",
        "data"     : {"title": "猎户座", "topics": ["天文摄影"]},
        "keep_days": 30,
    }
    first = record(store, life_system(), GLOBAL, ops=[op])
    again = record(
        store, life_system(), GLOBAL, ops=[dict(op, text="看了猎户座星云拍摄教程，三脚架要稳")]
    )
    assert first["ids"] == again["ids"]
    note = store.note(GLOBAL, first["ids"][0])
    assert note.origin == "web" and note.text.endswith("三脚架要稳")


@pytest.mark.unit
def test_import_is_idempotent_and_marked_legacy(temp_data_dir) -> None:
    store = new_store(temp_data_dir)
    op    = {
        "op"         : "import",
        "kind"       : "person.fact",
        "key"        : "person:old:1",
        "subject"    : f"person:{ALI}",
        "text"       : "在准备考研",
        "data"       : {"name": "阿梨"},
        "observed_at": T0 - 86400,
    }
    first = record(store, chat_user(GROUP), GROUP, ops=[op])
    again = record(store, chat_user(GROUP), GROUP, ops=[op])
    assert first["ids"] == again["ids"]
    note = store.note(GROUP, first["ids"][0])
    assert note.confidence == "legacy" and note.subject == f"person:{ALI}"
    refused = record(store, agent_user("u7"), "u7", ops=[op])
    assert refused["rejected"][0]["reason"] == "op_kind"


@pytest.mark.unit
def test_forget_scope_bumps_generation_and_drops_shared_self_notes(temp_data_dir) -> None:
    store  = new_store(temp_data_dir)
    caller = chat_user("g7")
    record(store, caller, "g7", events=[bot_event("在宿舍躺着", "b1")])
    out = record(
        store,
        caller,
        "g7",
        ops=[
            {
                "op"     : "add",
                "kind"   : "self.state",
                "text"   : "在宿舍躺着",
                "scope"  : "global",
                "sources": [{"key": "b1"}],
            },
        ],
    )
    record(store, chat_user("g8"), "g8", events=[bot_event("在图书馆", "c1")])
    keep = record(
        store,
        chat_user("g8"),
        "g8",
        ops=[
            {
                "op"     : "add",
                "kind"   : "self.state",
                "text"   : "在图书馆",
                "scope"  : "global",
                "sources": [{"key": "c1"}],
            },
        ],
    )
    assert store.forget_scope("g7") == 1
    assert store.events.events("g7") == []
    assert store.note(GLOBAL, out["ids"][0]) is None
    assert store.note(GLOBAL, keep["ids"][0]) is not None
    # 几个范围共用的文件，备份也是清空后的这一份：删掉的自我记录不留在 .bak 里
    for name in ("notes/global.json", "pages/global.json", "state.json"):
        shared = store.data_dir / name
        assert shared.with_name(f"{shared.name}.bak").read_bytes() == shared.read_bytes()
    # 重置后的新消息继续编号，旧键可以重新写入。
    assert record(store, caller, "g7", events=[bot_event("在宿舍躺着", "b1")])["seqs"] == [2]


def test_forget_scope_scrubs_what_the_self_page_wrote_from_its_shared_notes(temp_data_dir) -> None:
    """清空会话时，自我页上照它的自我记录写的行和简介一起去掉，哪怕这句还引用着别处的笔记。"""

    store = new_store(temp_data_dir)
    ids   = []
    for scope, text, key in (("g7", "在宿舍躺着", "b1"), ("g8", "在图书馆", "c1")):
        caller = chat_user(scope)
        record(store, caller, scope, events=[bot_event(text, key)])
        out = record(
            store,
            caller,
            scope,
            ops=[
                {
                    "op"     : "add",
                    "kind"   : "self.state",
                    "text"   : text,
                    "scope"  : "global",
                    "sources": [{"key": key}],
                }
            ],
        )
        ids.append(out["ids"][0])
    gone, kept = ids
    store.put_page(
        Page(
            subject        = "self",
            scope          = GLOBAL,
            brief          = "白天在图书馆，晚上在宿舍躺着",
            brief_note_ids = (gone, kept),
            sections       = {
                "recent": (
                    PageLine("在宿舍躺着", (gone,)),
                    PageLine("在图书馆", (kept,)),
                )
            },
        )
    )

    store.forget_scope("g7")

    page = store.page(GLOBAL, "self")
    assert page is not None
    assert page.brief == "" and page.note_ids() == {kept}
    assert [line.text for _, _, line in page.lines()] == ["在图书馆"]
