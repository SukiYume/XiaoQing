"""追加节点经过 AI 解析、原子保存、提醒和撤销的完整链路。"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from plugins.pendo.core.exceptions import ItemVersionConflictException
from plugins.pendo.handlers.event import EventHandler
from plugins.pendo.models.item import EventItem
from plugins.pendo.services.ai_parser import AIParser, RateLimiter
from plugins.pendo.services.db import Database
from plugins.pendo.services.reminder import ReminderService


@pytest.fixture
def event_collection(tmp_path):
    db = Database(str(tmp_path / "append.db"))
    parser = AIParser(context=None, db=db)
    parser._rate_limiter = RateLimiter(max_calls=100)
    parser._call_llm = AsyncMock()
    handler = EventHandler(db=db, ai_parser=parser, reminder_service=Mock())
    collection_id = db.create_event_collection(
        {
            "id"            : "collection123",
            "owner_id"      : "u1",
            "kind"          : "multi_node",
            "title"         : "项目发布",
            "category"      : "工作",
            "timezone"      : "Asia/Shanghai",
            "start_time"    : "2030-05-01T10:00:00",
            "end_time"      : "2030-05-02T18:00:00",
            "reminder_rules": [{"offset_seconds": 3600}, {"offset_seconds": 0}],
        },
        [
            (
                "node1",
                EventItem(
                    owner_id       = "u1",
                    title          = "提审",
                    start_time     = "2030-05-01T10:00:00",
                    timezone       = "Asia/Shanghai",
                    event_index    = 1,
                    event_node_key = "m01",
                ),
            ),
            (
                "node2",
                EventItem(
                    owner_id       = "u1",
                    title          = "上线",
                    start_time     = "2030-05-02T18:00:00",
                    timezone       = "Asia/Shanghai",
                    event_index    = 2,
                    event_node_key = "m02",
                ),
            ),
        ],
    )
    yield db, parser, handler, collection_id
    db.cleanup()


@pytest.mark.parametrize("count,explicit", [(1, False), (2, True)])
def test_append_through_ai_preserves_nodes_and_can_undo(event_collection, count, explicit):
    db, parser, handler, collection_id = event_collection
    before   = [node.to_dict() for node in db.get_collection_events(collection_id, "u1")]
    original = db.get_event_collection(collection_id, "u1")
    payload  = {
        "add_nodes": [
            {"name": f"验收{i}", "time": f"2030-05-0{3 + i}T15:00:00", "notes": "带材料"}
            for i in range(count)
        ]
    }
    if explicit:
        payload["remind_offsets"] = ["提前30分钟"]
    parser._call_llm.return_value = json.dumps(payload)
    result                        = asyncio.run(handler.edit_event("u1", f"{collection_id} 添加验收节点"))
    assert result["status"] == "success"
    nodes = db.get_collection_events(collection_id, "u1")
    assert len(nodes) == 2 + count
    assert [node.to_dict() for node in nodes[:2]] == before
    for index, node in enumerate(nodes[2:], 3):
        assert node.event_index == index
        assert node.event_node_key == f"m{index:02d}"
        assert node.event_role == "multi_node_child"
        assert node.event_collection_id == collection_id
        assert node.category == "工作"
        assert node.notes == "带材料"
        assert node.start_time == f"2030-05-0{index}T07:00:00+00:00"
        offset_time = "06:30" if explicit else "06:00"
        assert node.remind_times == [f"2030-05-0{index}T{offset_time}:00+00:00", node.start_time]
        assert node.display_id in result["message"]
        assert (
            db.get_connection()
            .execute("SELECT COUNT(*) FROM reminder_logs WHERE item_id = ?", (node.id,))
            .fetchone()[0]
            == 2
        )
    collection = db.get_event_collection(collection_id, "u1")
    assert collection["title"] == original["title"]
    assert collection["end_time"] == nodes[-1].start_time
    assert collection["reminder_rules"] == original["reminder_rules"]
    assert db.undo_edit("u1")["status"] == "success"
    assert [node.to_dict() for node in db.get_collection_events(collection_id, "u1")] == before
    assert db.get_event_collection(collection_id, "u1")["end_time"] == original["end_time"]
    for node in nodes[2:]:
        assert db.get_item(node.id, "u1") is None
        assert (
            db.get_connection()
            .execute("SELECT COUNT(*) FROM reminder_logs WHERE item_id = ?", (node.id,))
            .fetchone()[0]
            == 0
        )
        assert (
            db.get_connection()
            .execute("SELECT COUNT(*) FROM items_fts WHERE id = ?", (node.id,))
            .fetchone()[0]
            == 0
        )


@pytest.mark.parametrize(
    "bad_node",
    [
        {"name": "缺时间"},
        {"name": "坏时间", "time": "invalid"},
        {"name": "", "time": "2030-05-03T15:00:00"},
        {"name": "倒序", "time": "2030-05-03T15:00:00", "end_time": "2030-05-03T14:00:00"},
    ],
)
def test_invalid_append_is_all_or_nothing(event_collection, bad_node):
    db, parser, handler, collection_id = event_collection
    before                        = db.get_event_collection(collection_id, "u1")
    parser._call_llm.return_value = json.dumps(
        {"add_nodes": [{"name": "有效", "time": "2030-05-03T15:00:00"}, bad_node]}
    )
    result = asyncio.run(handler.edit_event("u1", f"{collection_id} 添加两个节点"))
    assert result["status"] == "error"
    assert len(db.get_collection_events(collection_id, "u1")) == 2
    assert db.get_event_collection(collection_id, "u1") == before


def test_append_target_and_owner_are_checked(event_collection):
    db, parser, handler, collection_id = event_collection
    parser._call_llm.return_value = json.dumps(
        {"add_nodes": [{"name": "验收", "time": "2030-05-03T15:00:00"}]}
    )
    result = asyncio.run(handler.edit_event("u2", f"{collection_id} 添加节点"))
    assert result["status"] == "error"
    parser._call_llm.assert_not_awaited()
    result = asyncio.run(handler.edit_event("u1", "node1 添加节点"))
    assert result["status"] == "warning"
    assert len(db.get_collection_events(collection_id, "u1")) == 2


def test_append_transaction_rolls_back_and_checks_version(event_collection):
    db, _parser, _handler, collection_id = event_collection
    before = db.get_event_collection(collection_id, "u1")
    nodes  = [
        EventItem(id="new1", owner_id="u1", title="新节点", start_time="2030-05-03T15:00:00"),
        EventItem(id="new2", owner_id="u1", title="无效时间", start_time="invalid"),
    ]
    with pytest.raises(ValueError):
        db.update_event_collection(collection_id, {"title": "新标题"}, "u1", new_nodes=nodes)
    assert db.get_item("new1", "u1") is None
    assert db.get_event_collection(collection_id, "u1") == before
    with pytest.raises(ItemVersionConflictException):
        db.update_event_collection(
            collection_id, {}, "u1", new_nodes=nodes[:1], expected_version=99
        )
    assert len(db.get_collection_events(collection_id, "u1")) == 2


def test_undo_append_preserves_later_node_edit(event_collection):
    db, parser, handler, collection_id = event_collection
    parser._call_llm.return_value = json.dumps(
        {"add_nodes": [{"name": "验收", "time": "2030-05-03T15:00:00"}]}
    )
    asyncio.run(handler.edit_event("u1", f"{collection_id} 添加节点"))
    node = db.get_collection_events(collection_id, "u1")[-1]
    db.update_item(node.id, {"title": "验收更新"}, owner_id="u1")
    assert db.undo_edit("u1")["status"] == "error"
    assert db.get_item(node.id, "u1").title == "验收更新"


def test_append_and_metadata_change_undo_together(event_collection):
    db, parser, handler, collection_id = event_collection
    original                      = db.get_event_collection(collection_id, "u1")
    parser._call_llm.return_value = json.dumps(
        {
            "add_nodes": [{"name": "验收", "time": "2030-05-03T15:00:00"}],
            "title"    : "发布计划",
            "category" : "学习",
        }
    )
    result = asyncio.run(
        handler.edit_event("u1", f"{collection_id} 标题改为发布计划，分类改为学习，添加验收节点")
    )
    assert result["status"] == "success"
    assert db.get_event_collection(collection_id, "u1")["title"] == "发布计划"
    assert all(node.category == "学习" for node in db.get_collection_events(collection_id, "u1"))
    assert db.undo_edit("u1")["status"] == "success"
    assert db.get_event_collection(collection_id, "u1")["title"] == original["title"]
    assert len(db.get_collection_events(collection_id, "u1")) == 2


def test_multiple_appends_keep_unique_indices_and_undo_in_order(event_collection):
    db, parser, handler, collection_id = event_collection
    parser._call_llm.return_value = json.dumps(
        {"add_nodes": [{"name": "验收", "time": "2030-05-03T15:00:00"}]}
    )
    for _ in range(2):
        assert (
            asyncio.run(handler.edit_event("u1", f"{collection_id} 添加节点"))["status"]
            == "success"
        )
    assert [node.event_index for node in db.get_collection_events(collection_id, "u1")] == [
        1,
        2,
        3,
        4,
    ]
    assert db.undo_edit("u1")["status"] == "success"
    assert db.undo_edit("u1")["status"] == "success"
    assert len(db.get_collection_events(collection_id, "u1")) == 2


def test_recurring_collection_rejects_append(event_collection):
    db, parser, handler, _collection_id = event_collection
    db.create_event_collection(
        {"id": "recurring123", "owner_id": "u1", "kind": "recurring", "title": "例会"}
    )
    parser._call_llm.return_value = json.dumps(
        {"add_nodes": [{"name": "验收", "time": "2030-05-03T15:00:00"}]}
    )
    result = asyncio.run(handler.edit_event("u1", "recurring123 添加节点"))
    assert result["status"] == "warning"
    assert db.get_collection_events("recurring123", "u1") == []


def test_append_reminder_offset_crosses_dst_as_elapsed_time(event_collection):
    db, parser, handler, collection_id = event_collection
    db.update_event_collection(collection_id, {"timezone": "America/Los_Angeles"}, "u1")
    parser._call_llm.return_value = json.dumps(
        {
            "add_nodes"     : [{"name": "验收", "time": "2030-03-10T03:30:00"}],
            "remind_offsets": ["提前1小时"],
        }
    )
    result = asyncio.run(handler.edit_event("u1", f"{collection_id} 添加节点，提前1小时提醒"))
    assert result["status"] == "success"
    node = db.get_collection_events(collection_id, "u1")[-1]
    assert node.start_time == "2030-03-10T10:30:00+00:00"
    assert node.remind_times == ["2030-03-10T09:30:00+00:00", "2030-03-10T10:30:00+00:00"]


USER = "10001"


class _ScriptedAi:
    """模型边界替身：每次 `complete` 都返回最近一次 `say` 设定的 JSON 文本。"""

    def __init__(self) -> None:
        self.content: str | None = None

    async def complete(self, route, messages, **_kwargs):
        return SimpleNamespace(content=self.content)


@pytest.fixture
def events(db):
    ai = _ScriptedAi()
    parser = AIParser(context=SimpleNamespace(capabilities=SimpleNamespace(ai=ai)), db=db)
    parser._rate_limiter = RateLimiter(max_calls=1000)
    reminder = ReminderService(db)
    handler = EventHandler(db=db, ai_parser=parser, reminder_service=reminder)

    def say(payload: dict) -> None:
        ai.content = json.dumps(payload, ensure_ascii=False)

    return db, handler, reminder, say


def _add(handler, text: str) -> dict:
    return asyncio.run(handler.add_event(USER, text, SimpleNamespace(create_session=AsyncMock())))


def _edit(handler, item_id: str, changes: str) -> dict:
    return asyncio.run(handler.edit_event(USER, f"{item_id} {changes}"))


@pytest.mark.parametrize(
    "changes,llm",
    [
        ("标题改为产品说明会", {"title": "产品说明会"}),
        ("地点改到备注栏旁边的会议室", {"location": "备注栏旁边的会议室"}),
    ],
)
def test_edit_keeps_notes_when_words_only_look_like_note_directive(events, changes, llm):
    db, handler, _reminder, say = events
    say({"title": "周会", "start_time": "2031-05-01T10:00:00", "notes": "带电脑"})
    item_id = _add(handler, "2031年5月1日10点周会 备注带电脑")["item_id"]

    say(llm)
    assert _edit(handler, item_id, changes)["status"] == "success"

    assert db.get_item(item_id, USER).notes == "带电脑"


@pytest.mark.parametrize(
    "changes,expected",
    [
        ("备注为从北京南坐G123去会场", "从北京南坐G123去会场"),
        ("把备注改成记得带护照", "记得带护照"),
        ("改到2031-05-02 10:00，备注：带合同", "带合同"),
        ("说明改为先签到再入场", "先签到再入场"),
    ],
)
def test_edit_applies_real_note_directive(events, changes, expected):
    db, handler, _reminder, say = events
    say({"title": "周会", "start_time": "2031-05-01T10:00:00"})
    item_id = _add(handler, "2031年5月1日10点周会")["item_id"]

    say({})
    assert _edit(handler, item_id, changes)["status"] == "success"

    assert db.get_item(item_id, USER).notes == expected


def test_recurring_collection_edit_reaches_occurrences_and_undo_restores_them(events):
    db, handler, reminder, say = events
    payload = {
        "kind"      : "recurring",
        "title"     : "周会",
        "start_time": "2031-05-05T10:00",
        "location"  : "A101",
        "rrule"     : "FREQ=WEEKLY;COUNT=3",
    }
    context = SimpleNamespace(create_session=AsyncMock())
    recorded = asyncio.run(handler.handle(USER, "record " + json.dumps(payload), context))
    assert recorded["status"] == "success"
    collection_id = recorded["item_id"]
    # 单独改过地点的实例不跟着集合走。
    moved = db.get_collection_events(collection_id, USER)[2]
    say({"location": "线上"})
    assert _edit(handler, moved.id, "地点改到线上")["status"] == "success"

    say({"title": "例会", "location": "B202"})
    assert _edit(handler, collection_id, "标题改为例会，地点改到B202")["status"] == "success"

    children = db.get_collection_events(collection_id, USER)
    assert [(child.title, child.location) for child in children] == [
        ("例会", "B202"),
        ("例会", "B202"),
        ("例会", "线上"),
    ]
    message = reminder._build_reminder_message(children[0], children[0].remind_times[0])
    assert "📍 B202" in message
    assert "A101" not in message and "周会" not in message
    listing = asyncio.run(handler.list_events(USER, "2031-05"))["message"]
    assert "例会 🔄 @ B202" in listing
    assert "例会 · 例会" not in listing

    undone = db.undo_edit(USER)
    assert undone["status"] == "success"
    restored = db.get_collection_events(collection_id, USER)
    assert [(child.title, child.location) for child in restored] == [
        ("周会", "A101"),
        ("周会", "A101"),
        ("周会", "线上"),
    ]


def test_multi_node_collection_edit_keeps_node_names_and_notes(events):
    db, handler, _reminder, say = events
    say(
        {
            "title"     : "出差",
            "location"  : "杭州",
            "milestones": [
                {"name": "出发", "time": "2031-05-01T09:00:00"},
                {"name": "返程", "time": "2031-05-03T18:00:00"},
            ],
        }
    )
    collection_id = _add(handler, "出差")["item_id"]

    say({"title": "团建", "location": "苏州", "notes": "带身份证"})
    assert (
        _edit(handler, collection_id, "标题改为团建，地点改到苏州，备注：带身份证")["status"]
        == "success"
    )

    children = db.get_collection_events(collection_id, USER)
    assert [(child.title, child.location, child.notes or "") for child in children] == [
        ("出发", "苏州", ""),
        ("返程", "苏州", ""),
    ]


def test_edit_with_new_offsets_updates_rules_so_later_moves_keep_them(events):
    db, handler, _reminder, say = events
    say({"title": "评审", "start_time": "2031-05-01T10:00:00", "remind_offsets": ["提前1天"]})
    item_id = _add(handler, "评审 提前1天提醒")["item_id"]

    say({"start_time": "2031-05-02T15:00:00", "remind_offsets": ["提前2小时"]})
    assert _edit(handler, item_id, "改到5月2日15点，提前2小时提醒")["status"] == "success"
    item = db.get_item(item_id, USER)
    assert item.reminder_rules == [{"offset_seconds": 7200}, {"offset_seconds": 0}]
    assert item.remind_times == ["2031-05-02T05:00:00+00:00", "2031-05-02T07:00:00+00:00"]

    say({"start_time": "2031-05-03T15:00:00"})
    assert _edit(handler, item_id, "改到5月3日15点")["status"] == "success"
    assert db.get_item(item_id, USER).remind_times == [
        "2031-05-03T05:00:00+00:00",
        "2031-05-03T07:00:00+00:00",
    ]


def test_record_offsets_are_not_replaced_by_content_wording(events):
    db, handler, _reminder, _say = events
    payload = {
        "kind"          : "single",
        "title"         : "给王总打电话",
        "content"       : "提前1天提醒王总准备材料",
        "start_time"    : "2031-05-01T10:00",
        "remind_offsets": ["提前2小时"],
    }

    result = asyncio.run(handler.record_event(USER, json.dumps(payload, ensure_ascii=False), {}))

    assert db.get_item(result["item_id"], USER).reminder_rules == [
        {"offset_seconds": 7200},
        {"offset_seconds": 0},
    ]


def test_rrule_wins_over_milestones_without_stretching_each_occurrence(events):
    db, handler, _reminder, say = events
    say(
        {
            "title"     : "晨跑",
            "rrule"     : "FREQ=DAILY;COUNT=2",
            "milestones": [
                {"name": "第一天", "time": "2031-05-01T07:00:00"},
                {"name": "第二天", "time": "2031-05-02T07:00:00"},
            ],
        }
    )

    result = _add(handler, "每天7点晨跑两次")

    collection = db.get_event_collection(result["item_id"], USER)
    children   = db.get_collection_events(result["item_id"], USER)
    assert collection["kind"] == "recurring"
    assert [(child.start_time, child.end_time) for child in children] == [
        ("2031-04-30T23:00:00+00:00", None),
        ("2031-05-01T23:00:00+00:00", None),
    ]


def test_multi_node_conflict_checks_each_node_not_the_whole_span(events):
    _db, handler, _reminder, say = events
    say({"title": "牙医", "start_time": "2031-05-15T15:00:00"})
    _add(handler, "牙医")
    nodes = {
        "title"     : "基金申请",
        "milestones": [
            {"name": "注册截止", "time": "2031-05-01T09:00:00"},
            {"name": "材料提交", "time": "2031-06-01T09:00:00"},
        ],
    }

    say(nodes)
    assert _add(handler, "基金申请 5月1日注册截止 6月1日材料提交")["status"] == "success"

    nodes["title"]                 = "复查"
    nodes["milestones"][0]["time"] = "2031-05-15T15:30:00"
    say(nodes)
    assert _add(handler, "复查")["status"] == "need_confirm"


def test_recurrence_node_keys_stay_unique_within_a_day(events):
    db, handler, _reminder, say = events
    say(
        {
            "title"     : "吃药",
            "start_time": "2031-05-01T08:00:00",
            "rrule"     : "FREQ=DAILY;BYHOUR=8,20;COUNT=4",
        }
    )

    result = _add(handler, "每天8点和20点吃药")

    keys = [child.event_node_key for child in db.get_collection_events(result["item_id"], USER)]
    assert keys == ["20310501T0800", "20310501T2000", "20310502T0800", "20310502T2000"]


async def test_conflict_confirmation_creates_only_the_requested_occurrence(events):
    db, handler, _reminder, _say = events
    context = SimpleNamespace(create_session=AsyncMock())
    same_time = {"kind": "single", "start_time": "2031-05-05T10:00"}
    first     = await handler.handle(
        USER, "record " + json.dumps({**same_time, "title": "组会"}), context
    )
    assert first["status"] == "success"
    requested = {**same_time, "title": "报告", "remind_offsets": ["提前30分钟"]}
    pending   = await handler.handle(USER, "record " + json.dumps(requested), context)
    assert pending["status"] == "need_confirm"
    context.create_session.assert_awaited_once()
    assert len(db.get_all_items(USER, {"type": "event"})) == 1

    from plugins.pendo.main import _format_result

    outcome = _format_result(pending).command_outcome
    assert outcome.state == "incomplete"
    prefix = "/pendo event "
    assert outcome.confirmation_command.startswith(prefix)
    confirmed = await handler.handle(
        USER, outcome.confirmation_command.removeprefix(prefix), context
    )
    assert confirmed["status"] == "success"
    added = db.get_item(confirmed["item_id"], USER)
    assert added.title == requested["title"] and len(added.remind_times) == 2
    assert db.get_item(added.id, "other-owner") is None
