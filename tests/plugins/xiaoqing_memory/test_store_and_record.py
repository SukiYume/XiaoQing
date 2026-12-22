"""事件追加、换月、末行损坏、幂等键、重置代际；写入时对每类笔记的本地核对（含承诺说好的时刻）；
隐去已存下的内容。"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from core.shared.text import REDACTED
from plugins.xiaoqing_memory.model import GLOBAL, Note, Page, PageLine
from plugins.xiaoqing_memory.scopes import (
    AGENT,
    CHAT,
    LIFE,
    Caller,
    ScopeError,
    may_change_note,
    note_scope_for,
    note_visible,
    request_scope,
)
from plugins.xiaoqing_memory.store import MemoryStore
from tests.helpers import group_scope, private_scope
from tests.helpers.filesystem_faults import fail_next_write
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
from tests.helpers.xiaoqing_memory_test_support import memory_store as memory_store


@pytest.mark.unit
def test_events_append_dedupe_and_survive_restart(store):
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
def test_month_rollover_and_corrupt_tail_line(store):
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
    assert files == ["2026-10.jsonl", "2026-11.jsonl"]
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
def test_wrong_writer_and_origin_are_rejected(store):
    out = record(
        store,
        agent_user(private_scope(7)),
        private_scope(7),
        events=[user_event("x", 7, "七", "a")],
    )
    assert out["seqs"] == [None] and out["rejected"][0]["reason"] == "event_kind"
    bad_origin = dict(user_event("x", 7, "七", "b"), origin="web")
    out = record(store, chat_user(private_scope(7)), private_scope(7), events=[bad_origin])
    assert out["rejected"][0]["reason"] == "event_origin"
    out = record(store, life_system(), GLOBAL, events=[user_event("x", 7, "七", "c")])
    assert out["rejected"][0]["reason"] == "event_kind"


@pytest.mark.unit
def test_self_notes_need_her_own_delivered_words(store):
    caller = chat_user(private_scope(7))
    record(
        store,
        caller,
        private_scope(7),
        events=[
            user_event("你在干嘛", 7, "七", private_scope(1)),
            bot_event("刚下课，在食堂排队", "b1"),
        ],
    )
    ok = record(
        store,
        caller,
        private_scope(7),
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
            {
                "op"     : "add",
                "kind"   : "self.plan",
                "text"   : "晚上去自习",
                "sources": [{"key": private_scope(1)}],
            },
        ],
    )
    said = store.note(private_scope(7), ok["ids"][0])
    assert said is not None and said.data["origin_scope"] == private_scope(7)
    # 承诺只留在原范围，不能记进 global。
    assert ok["ids"][1] is None and ok["rejected"][0]["reason"] == "scope_not_allowed"
    # 出处是对方的话，不是她自己说的。
    assert ok["ids"][2] is None and ok["rejected"][1]["reason"] == "source_not_self"
    dup = record(
        store,
        caller,
        private_scope(7),
        ops=[
            {
                "op"     : "add",
                "kind"   : "self.state",
                "text"   : "在食堂排队呢",
                "hours"  : 2,
                "sources": [{"key": "b1"}],
            }
        ],
    )
    assert dup["ids"] == [ok["ids"][0]]


@pytest.mark.unit
def test_her_words_in_a_private_chat_stay_there_and_group_ones_are_shared(store):
    state = {"op": "add", "kind": "self.state", "hours": 2, "scope": "global"}
    for scope, text in ((private_scope(7), "已下载好透射光谱数据"), (GROUP, "在图书馆")):
        record(store, chat_user(scope), scope, events=[bot_event(text, f"b-{scope}")])
    private = record(
        store,
        chat_user(private_scope(7)),
        private_scope(7),
        ops=[
            {**state, "text": "已下载好透射光谱数据", "sources": [{"key": f"b-{private_scope(7)}"}]}
        ],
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
        chat_user(private_scope(7)),
        private_scope(7),
        ops=[
            {
                **state,
                "scope"  : "",
                "text"   : "已下载好透射光谱数据",
                "sources": [{"key": f"b-{private_scope(7)}"}],
            }
        ],
    )
    said = store.note(private_scope(7), kept["ids"][0])
    assert said is not None
    assert [
        reader
        for reader in (private_scope(7), private_scope(8), GROUP)
        if note_visible(said, reader)
    ] == [private_scope(7)]
    # 群里说的照旧记进 global，各处都看得到
    shared = store.note(GLOBAL, group["ids"][0])
    assert shared is not None and shared.data["origin_scope"] == GROUP
    assert all(
        note_visible(shared, reader)
        for reader in (private_scope(7), private_scope(8), group_scope(301))
    )


@pytest.mark.unit
def test_promise_keeps_a_due_moment_only_within_its_lifetime(store):
    caller = chat_user(private_scope(7))
    record(store, caller, private_scope(7), events=[bot_event("周五前把讲义整理好发你", "b1")])

    def promise(text: str, due_at: float, hours: float = 12) -> Note:
        op  = {"op": "add", "kind": "self.promise", "text": text, "hours": hours}
        out = record(
            store,
            caller,
            private_scope(7),
            ops=[{**op, "sources": [{"key": "b1"}], "data": {"due_at": due_at}}],
        )
        note = store.note(private_scope(7), out["ids"][0])
        assert note is not None
        return note

    friday = promise("周五前把讲义发给对方", T0 + 3 * 86400)
    assert friday.data["due_at"] == T0 + 3 * 86400
    assert friday.expires_at == T0 + 4 * 86400, "说好的时刻过后再留一天，才来得及提起"
    for text, due_at in (("借对方的书还回去", T0 - 60), ("给对方寄明信片", T0 + 8 * 86400)):
        assert "due_at" not in promise(text, due_at).data, "已经过了或者超出承诺能活的时长的不算数"


@pytest.mark.unit
def test_loops_require_the_speaker_and_move_when_the_time_changes(store):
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
            }
        ],
    )
    assert moved["ids"][0] != loop_id
    assert store.note(GROUP, loop_id).data["due_at"] == due
    assert store.note(GROUP, moved["ids"][0]).data["due_at"] == due + 86400
    # 说明是同一件事改了时间：这一条跟着新时间走，保留期限和问起的进度从头算；时间不合理时不改。
    asked = {"loop": "asked", "asked_at": T0}
    record(store, caller, GROUP, ops=[{"op": "update", "id": loop_id, "data": asked}])
    later = due + 3 * 86400
    record(
        store,
        caller,
        GROUP,
        ops=[{"op": "update", "id": loop_id, "text": "改期的面试", "data": {"due_at": later}}],
    )
    note = store.note(GROUP, loop_id)
    assert (note.text, note.data["due_at"], note.data["loop"]) == ("改期的面试", later, "open")
    assert note.expires_at == later + 7 * 86400
    too_far = record(
        store,
        caller,
        GROUP,
        ops=[{"op": "update", "id": loop_id, "data": {"due_at": T0 + 90 * 86400}}],
    )
    assert too_far["rejected"][0]["reason"] == "loop_fields"
    assert store.note(GROUP, loop_id).data["due_at"] == later
    closed = record(store, caller, GROUP, ops=[{"op": "close", "id": loop_id, "status": "done"}])
    assert closed["ids"] == [loop_id] and store.note(GROUP, loop_id).status == "done"
    # 别的群不能结束这个群的话头。
    other = record(
        store, chat_user(group_scope(301)), group_scope(301), ops=[{"op": "close", "id": loop_id}]
    )
    assert other["rejected"][0]["reason"] == "not_found"


@pytest.mark.unit
def test_task_event_leaves_a_work_note_about_the_initiator(store):
    out = record(
        store,
        agent_user(private_scope(7)),
        private_scope(7),
        events=[
            task_event(
                "原话：记一笔午饭 25 元\n结果：已记账",
                7,
                "七",
                "task:t1",
                task_id = "t1",
                status  = "done",
                summary = "帮他记了一笔午饭 25 元",
            )
        ],
    )
    assert out["seqs"] == [1]
    notes = [note for note in store.notes(private_scope(7)).values() if note.kind == "work.task"]
    assert len(notes) == 1 and notes[0].subject == "person:qq:7" and notes[0].origin == "tool"
    assert notes[0].text == "帮他记了一笔午饭 25 元"


@pytest.mark.unit
def test_task_receipt_recovers_after_a_partial_write(store, temp_data_dir, monkeypatch):
    event = task_event("已记账", 7, "七", "task:t1", task_id="t1", status="done")
    failed = fail_next_write(monkeypatch, "u-2-qq-g4.json", containing="work.task")
    with pytest.raises(OSError, match="disk hiccup"):
        record(store, agent_user(private_scope(7)), private_scope(7), events=[event])
    assert failed and not store.notes(private_scope(7))

    for target in (store, new_store(temp_data_dir)):
        assert record(target, agent_user(private_scope(7)), private_scope(7), events=[event])[
            "seqs"
        ] == [None]
        [note] = target.notes(private_scope(7)).values()
        assert note.sources[0]["seq"] == 1 and note.data["status"] == "done"


@pytest.mark.unit
def test_redact_hides_a_value_everywhere_in_the_scope(store, temp_data_dir):
    """请求带 ``redact`` 时，这个范围里已经存下的事件、笔记（连附加字段）和页面里的这段内容都被隐去，
    这次一起提交的也是；别的范围不动，重启后读到的也是隐去后的。"""

    scope = private_scope(7)
    token = "tok-9f3a7c51d2"
    asked = f"把签到口令设成 {token}"
    early = T0 - 40 * 86400
    record(
        store,
        chat_user(scope),
        scope,
        events=[user_event(asked, 7, "七", "m1", ts=early)],
        now=early,
    )
    done = task_event(
        f"原话：{asked}\n执行：\n- /demo set {token} → 已保存",
        7,
        "七",
        "task:t1",
        task_id = "t1",
        status  = "done",
        summary = f"{asked}（办成了）",
        request = asked,
    )
    record(store, agent_user(scope), scope, events=[done])
    record(
        store, chat_user(GROUP), GROUP, events=[user_event(f"有人贴了 {token}", ALI, "阿梨", "g1")]
    )
    [receipt] = store.notes(scope).values()
    fields = {"archived_text": f"当时说口令是 {token}"}
    store.put_notes(scope, [Note("old", "episode", scope, "self", "聊过签到的事", data=fields)])
    store.put_page(
        Page(
            subject  = "person:qq:7",
            scope    = scope,
            sections = {"between_us": (PageLine(f"让你把口令设成 {token}", (receipt.id,)),)},
        )
    )

    again = task_event(f"原话：再确认一下 {token}", 7, "七", "task:t2", task_id="t2", status="done")
    out = record(store, agent_user(scope), scope, events=[again], redact=[token])
    assert out["redacted"] == 5 and out["seqs"] == [3]
    for target in (store, new_store(temp_data_dir)):
        saved = json.dumps(
            [
                *(event.to_json() for event in target.events.events(scope)),
                *(note.to_json() for note in target.notes(scope).values()),
                *(page.to_json() for page in target.pages(scope).values()),
            ],
            ensure_ascii=False,
        )
        assert token not in saved and REDACTED in saved
        assert [event.seq for event in target.events.events(scope)] == [1, 2, 3]
    assert token in store.events.events(GROUP)[0].text

    for shape in (token, ["短"], [7]):
        assert record(store, agent_user(scope), scope, redact=shape) == {"error": "bad_redact"}
    assert record(store, life_system(), GLOBAL, redact=[token]) == {"error": "bad_redact"}


@pytest.mark.unit
def test_life_notes_are_global_upserts_with_web_origin(store):
    op = {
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
def test_forget_scope_bumps_generation_and_drops_shared_self_notes(store):
    caller = chat_user(group_scope(7))
    record(store, caller, group_scope(7), events=[bot_event("在宿舍躺着", "b1")])
    out = record(
        store,
        caller,
        group_scope(7),
        ops=[
            {
                "op"     : "add",
                "kind"   : "self.state",
                "text"   : "在宿舍躺着",
                "scope"  : "global",
                "sources": [{"key": "b1"}],
            }
        ],
    )
    record(store, chat_user(group_scope(8)), group_scope(8), events=[bot_event("在图书馆", "c1")])
    keep = record(
        store,
        chat_user(group_scope(8)),
        group_scope(8),
        ops=[
            {
                "op"     : "add",
                "kind"   : "self.state",
                "text"   : "在图书馆",
                "scope"  : "global",
                "sources": [{"key": "c1"}],
            }
        ],
    )
    assert store.forget_scope(group_scope(7)) == 1
    assert store.events.events(group_scope(7)) == []
    assert store.note(GLOBAL, out["ids"][0]) is None
    assert store.note(GLOBAL, keep["ids"][0]) is not None
    # 数据目录里哪个文件都找不到被忘掉的内容
    assert all(
        "在宿舍躺着" not in path.read_text("utf-8")
        for path in store.data_dir.rglob("*")
        if path.is_file()
    )
    # 重置后的新消息继续编号，旧键可以重新写入。
    assert record(store, caller, group_scope(7), events=[bot_event("在宿舍躺着", "b1")])[
        "seqs"
    ] == [2]


def test_forget_scope_scrubs_what_the_self_page_wrote_from_its_shared_notes(store):
    """清空会话时，自我页上照它的自我记录写的行和简介一起去掉，哪怕这句还引用着别处的笔记。"""

    ids = []
    for scope, text, key in (
        (group_scope(7), "在宿舍躺着", "b1"),
        (group_scope(8), "在图书馆", "c1"),
    ):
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
            sections       = {"recent": (PageLine("在宿舍躺着", (gone,)), PageLine("在图书馆", (kept,)))},
        )
    )

    store.forget_scope(group_scope(7))

    page = store.page(GLOBAL, "self")
    assert page is not None
    assert page.brief == "" and page.note_ids() == {kept}
    assert [line.text for _, _, line in page.lines()] == ["在图书馆"]


def _note(scope: str, *, kind: str = "person.fact", subject: str = "person:qq:7") -> Note:
    return Note(id="n1", kind=kind, scope=scope, subject=subject, text="t")


@pytest.mark.unit
@pytest.mark.parametrize(
    ("caller", "kind", "principal", "requested", "expected"),
    [
        (CHAT, "user", group_scope(1), "", group_scope(1)),
        (CHAT, "user", group_scope(1), group_scope(1), group_scope(1)),
        (CHAT, "user", group_scope(1), group_scope(2), ScopeError),
        (CHAT, "user", private_scope(7), "global", ScopeError),
        (CHAT, "system", "", group_scope(5), group_scope(5)),
        (CHAT, "system", "", "global", ScopeError),
        (CHAT, "system", "", "bad", ScopeError),
        (AGENT, "user", private_scope(7), "", private_scope(7)),
        (AGENT, "user", private_scope(7), private_scope(8), ScopeError),
        (LIFE, "system", "", "", "global"),
        (LIFE, "user", group_scope(1), "global", "global"),
        (LIFE, "system", "", group_scope(1), ScopeError),
        ("shell", "user", private_scope(7), private_scope(7), ScopeError),
    ],
)
def test_request_scope_matrix(caller, kind, principal, requested, expected):
    who     = Caller(caller, kind, principal)
    payload = {"scope": requested}
    if expected is ScopeError:
        with pytest.raises(ScopeError):
            request_scope(payload, who)
    else:
        assert request_scope(payload, who) == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    ("caller", "event_kind", "allowed"),
    [
        (CHAT, "message", True),
        (CHAT, "task", False),
        (AGENT, "task", True),
        (AGENT, "message", False),
        (LIFE, "message", False),
        (LIFE, "task", False),
    ],
)
def test_event_writers(store, caller, event_kind, allowed):
    event = user_event("x", 7, "七", "k") | {"kind": event_kind, "origin": "tool"}
    out = record(store, Caller(caller, "user", private_scope(7)), private_scope(7), events=[event])
    assert all(item["reason"] != "event_kind" for item in out["rejected"]) is allowed


@pytest.mark.unit
@pytest.mark.parametrize(
    ("caller", "kind", "allowed"),
    [
        (CHAT, "self.state", True),
        (CHAT, "self.promise", True),
        (CHAT, "person.loop", True),
        (CHAT, "person.fact", False),
        (CHAT, "episode", False),
        (AGENT, "person.pref", False),
        (AGENT, "self.state", False),
        (LIFE, "episode", True),
        (LIFE, "world.learning", True),
        (LIFE, "self.state", False),
    ],
)
def test_note_writers(store, caller, kind, allowed):
    op = {"op": "add", "kind": kind, "text": "x"}
    out = record(store, Caller(caller, "system", ""), private_scope(7), ops=[op])
    assert all(item["reason"] != "op_kind" for item in out["rejected"]) is allowed


@pytest.mark.unit
def test_only_chat_self_state_said_in_a_group_goes_global_and_life_always_global():
    group, private = Caller(CHAT, "user", group_scope(1)), Caller(CHAT, "user", private_scope(7))
    assert note_scope_for(group, "self.state", group_scope(1), "global") == "global"
    assert note_scope_for(group, "self.promise", group_scope(1), "global") is None
    assert note_scope_for(private, "self.state", private_scope(7), "global") is None, (
        "私聊里说的留在私聊"
    )
    assert note_scope_for(private, "person.loop", private_scope(7), group_scope(1)) is None
    assert note_scope_for(private, "self.plan", private_scope(7), None) == private_scope(7)
    assert (
        note_scope_for(Caller(LIFE, "system", ""), "episode", "global", group_scope(1)) == "global"
    )


@pytest.mark.unit
def test_changes_limited_to_writable_kinds_in_scope():
    chat = Caller(CHAT, "user", group_scope(1))
    assert may_change_note(chat, _note(group_scope(1), kind="person.loop"), group_scope(1))
    assert not may_change_note(chat, _note(group_scope(2), kind="person.loop"), group_scope(1))
    assert not may_change_note(chat, _note(group_scope(1), kind="person.fact"), group_scope(1))
    assert may_change_note(chat, _note("global", kind="self.state", subject="self"), group_scope(1))
    assert not may_change_note(
        Caller(AGENT, "user", group_scope(1)),
        _note(group_scope(1), kind="person.loop"),
        group_scope(1),
    )
