import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from plugins.xiaoqing_chat.config.config import XiaoQingChatConfig
from plugins.xiaoqing_chat.context_builder import expression_context
from plugins.xiaoqing_chat.expression.bw_expression_learner import _build_dialogue
from plugins.xiaoqing_chat.expression.bw_expression_store import ExpressionRecord, ExpressionStore
from plugins.xiaoqing_chat.expression.bw_jargon_store import JargonRecord, JargonStore
from plugins.xiaoqing_chat.expression.bw_message_recorder import MessageRecorder
from plugins.xiaoqing_chat.expression.bw_reflect_tracker import ReflectTrackerStore
from plugins.xiaoqing_chat.memory.memory import StoredMessage


def test_expression_store_load_save_roundtrip(tmp_path):
    store = ExpressionStore()
    store.bind(tmp_path)
    store.save(
        [
            ExpressionRecord(
                expression_id    = "exp-1",
                chat_id          = "chat-1",
                situation        = "s1",
                style            = "st1",
                content_list     = ["hello", "world"],
                count            = 3,
                last_active_time = 123.0,
                checked          = True,
                rejected         = False,
                modified_by      = "user",
            )
        ]
    )

    reloaded = ExpressionStore()
    reloaded.bind(tmp_path)
    items = reloaded.load()

    assert len(items) == 1
    assert items[0].expression_id == "exp-1"
    assert items[0].chat_id == "chat-1"
    assert items[0].content_list == ["hello", "world"]
    assert items[0].checked is True
    assert items[0].modified_by == "user"


def test_expression_store_keeps_record_with_malformed_scalar_fields(tmp_path):
    path = tmp_path / "bw_learner" / "expressions.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            [
                {
                    "expression_id"   : "exp-bad-fields",
                    "chat_id"         : "chat-1",
                    "situation"       : "situation",
                    "style"           : "style",
                    "content_list"    : ["example"],
                    "count"           : "not-an-int",
                    "last_active_time": "nan",
                    "checked"         : "false",
                    "rejected"        : 1,
                }
            ]
        ),
        encoding="utf-8",
    )
    store = ExpressionStore()
    store.bind(tmp_path)

    record = store.load()[0]

    assert record.expression_id == "exp-bad-fields"
    assert record.count == 1
    assert record.last_active_time == 0.0
    assert record.checked is False
    assert record.rejected is False


def test_jargon_store_load_save_roundtrip(tmp_path):
    store = JargonStore()
    store.bind(tmp_path)
    store.save(
        [
            JargonRecord(
                content              = "梗",
                meaning              = "meaning",
                raw_content          = ["a", "b"],
                chat_id_counts       = [["chat-1", 2]],
                count                = 2,
                confirmed            = True,
                last_inference_count = 1,
                updated_at           = 456.0,
            )
        ]
    )

    reloaded = JargonStore()
    reloaded.bind(tmp_path)
    items = reloaded.load()

    assert set(items.keys()) == {"梗"}
    rec = items["梗"]
    assert rec.meaning == "meaning"
    assert rec.raw_content == ["a", "b"]
    assert rec.chat_id_counts == [["chat-1", 2]]
    assert rec.confirmed is True


def test_jargon_store_normalizes_malformed_record_fields(tmp_path):
    path = tmp_path / "bw_learner" / "jargon.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            [
                {
                    "content"             : "坏字段也保留条目",
                    "raw_content"         : "不能拆成字符",
                    "chat_id_counts"      : ["bad", ["chat-1", "2"], ["", 9]],
                    "is_global"           : True,  # 旧版本的全局标记：忽略，不报错
                    "count"               : "not-an-int",
                    "is_jargon"           : "false",
                    "is_complete"         : 1,  # 旧字段名被忽略
                    "last_inference_count": -3,
                    "updated_at"          : "not-a-time",
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    store = JargonStore()
    store.bind(tmp_path)

    record = store.load()[JargonStore.key_for("坏字段也保留条目")]

    assert record.raw_content == []
    assert record.chat_id_counts == [["chat-1", 2]]
    assert record.scope_chat_id == ""
    assert not record.visible_to("chat-1")
    assert record.count == 0
    assert record.confirmed is False
    assert record.last_inference_count == 0
    assert record.updated_at > 0


def test_jargon_records_without_a_chat_stay_invisible_and_survive_read_modify_write(tmp_path):
    path = tmp_path / "bw_learner" / "jargon.json"
    path.parent.mkdir(parents=True)
    legacy = {
        "content"       : "旧词条",
        "meaning"       : "没有会话的旧释义",
        "raw_content"   : ["旧上下文"],
        "chat_id_counts": [["chat-9", 4]],
        "count"         : 4,
        "confirmed"     : True,
        "is_global"     : False,
        "updated_at"    : 5.0,
    }
    path.write_text(
        json.dumps(
            [
                legacy,
                {
                    "content"      : "本群词条",
                    "scope_chat_id": "chat-1",
                    "meaning"      : "本群释义",
                    "count"        : 1,
                },
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    store = JargonStore()
    store.bind(tmp_path)
    items      = store.load()
    legacy_key = JargonStore.key_for("旧词条")

    assert not items[legacy_key].visible_to("chat-1")
    assert items[JargonStore.key_for("本群词条", "chat-1")].visible_to("chat-1")

    items[JargonStore.key_for("本群词条", "chat-1")].count += 1
    store.save(items)
    reloaded = JargonStore()
    reloaded.bind(tmp_path)
    after = reloaded.load()

    kept = after[legacy_key]
    assert (kept.meaning, kept.raw_content, kept.chat_id_counts) == (
        "没有会话的旧释义",
        ["旧上下文"],
        [["chat-9", 4]],
    )
    assert (kept.count, kept.confirmed, kept.updated_at, kept.scope_chat_id) == (4, True, 5.0, "")
    assert after[JargonStore.key_for("本群词条", "chat-1")].count == 2

    reloaded.clear("chat-1")
    assert set(reloaded.load()) == {legacy_key}


def test_jargon_store_merges_concurrent_incremental_updates(tmp_path):
    seed = JargonStore()
    seed.bind(tmp_path)
    seed.save(
        [
            JargonRecord(
                content        = "梗",
                scope_chat_id  = "chat-1",
                raw_content    = ["base"],
                chat_id_counts = [["chat-1", 1]],
                count          = 1,
                updated_at     = 1.0,
            )
        ]
    )
    first  = JargonStore()
    second = JargonStore()
    first.bind(tmp_path)
    second.bind(tmp_path)
    first_items  = first.load()
    second_items = second.load()
    key          = JargonStore.key_for("梗", "chat-1")

    first_items[key].count += 1
    first_items[key].raw_content.append("first")
    first_items[key].chat_id_counts = [["chat-1", 2]]
    first_items[key].updated_at = 2.0
    second_items[key].count += 1
    second_items[key].raw_content.append("second")
    second_items[key].chat_id_counts = [["chat-1", 2]]
    second_items[key].updated_at = 3.0

    first.save(list(first_items.values()))
    second.save(list(second_items.values()))

    reloaded = JargonStore()
    reloaded.bind(tmp_path)
    merged = reloaded.load()[key]
    assert merged.count == 3
    assert merged.raw_content == ["base", "first", "second"]
    assert merged.chat_id_counts == [["chat-1", 3]]
    assert merged.updated_at == 3.0


def test_jargon_store_same_directory_rebind_keeps_merge_baseline(tmp_path):
    store = JargonStore()
    store.bind(tmp_path)
    store.save([JargonRecord(content="梗", scope_chat_id="chat-1", count=1)])
    items = store.load()
    store.bind(tmp_path)
    items[JargonStore.key_for("梗", "chat-1")].count += 1

    concurrent = JargonStore()
    concurrent.bind(tmp_path)
    concurrent_items = concurrent.load()
    concurrent_items[JargonStore.key_for("梗", "chat-1")].count += 1
    concurrent.save(list(concurrent_items.values()))
    store.save(list(items.values()))

    reloaded = JargonStore()
    reloaded.bind(tmp_path)
    assert reloaded.load()[JargonStore.key_for("梗", "chat-1")].count == 3


def test_reflect_tracker_store_persistence(tmp_path):
    store = ReflectTrackerStore()
    store.bind(tmp_path)
    store.set_tracker("chat-1", "exp-1")

    reloaded = ReflectTrackerStore()
    reloaded.bind(tmp_path)
    [state] = reloaded.get_trackers("chat-1")

    assert state.operator_chat_id == "chat-1"
    assert state.expression_id == "exp-1"
    assert state.created_time > 0


def test_message_recorder_persistence(tmp_path):
    recorder = MessageRecorder()
    recorder.bind(tmp_path)
    recorder.set_last_time("chat-1", 789.5)

    reloaded = MessageRecorder()
    reloaded.bind(tmp_path)

    assert reloaded.get_last_time("chat-1") == 789.5


def test_message_recorder_malformed_file_fallback_then_persist(tmp_path):
    learner_dir = tmp_path / "bw_learner"
    learner_dir.mkdir(parents=True, exist_ok=True)
    (learner_dir / "message_recorder.json").write_text("{not-json", encoding="utf-8")

    recorder = MessageRecorder()
    recorder.bind(tmp_path)

    assert recorder.get_last_time("chat-2") == 0.0

    path = learner_dir / "message_recorder.json"
    with pytest.raises(ValueError):
        recorder.set_last_time("chat-2", 42.0)
    assert path.read_text(encoding="utf-8") == "{not-json"
    path.with_suffix(".json.bak").write_text(
        json.dumps({"last_extraction_time": {"chat-1": 18.0}}), encoding="utf-8"
    )
    recorder.set_last_time("chat-2", 42.0)
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "last_extraction_time": {"chat-1": 18.0, "chat-2": 42.0}
    }


def test_message_recorder_rebind_does_not_leak_previous_root_cache(tmp_path):
    first_root  = tmp_path / "first"
    second_root = tmp_path / "second"
    recorder    = MessageRecorder()
    recorder.bind(first_root)
    recorder.set_last_time("chat-1", 12.5)

    recorder.bind(second_root)
    assert recorder.get_last_time("chat-1") == 0.0

    recorder.bind(first_root)
    assert recorder.get_last_time("chat-1") == 12.5


def test_message_recorder_repairs_invalid_timestamp_values(tmp_path):
    learner_dir = tmp_path / "bw_learner"
    learner_dir.mkdir(parents=True)
    (learner_dir / "message_recorder.json").write_text(
        json.dumps(
            {
                "last_extraction_time": {
                    "nan"     : "NaN",
                    "infinite": "Infinity",
                    "negative": -1,
                    "valid"   : 9.5,
                }
            }
        ),
        encoding="utf-8",
    )

    recorder = MessageRecorder()
    recorder.bind(tmp_path)

    assert recorder.get_last_time("nan") == 0.0
    assert recorder.get_last_time("infinite") == 0.0
    assert recorder.get_last_time("negative") == 0.0
    assert recorder.get_last_time("valid") == 9.5


def test_message_recorder_uses_one_normalized_chat_key(tmp_path):
    recorder = MessageRecorder()
    recorder.bind(tmp_path)

    assert recorder.try_begin(" chat-1 ") is True
    assert recorder.try_begin("chat-1") is False
    recorder.end(" chat-1 ")
    assert recorder.try_begin("chat-1") is True
    recorder.end("chat-1")


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["expression", "jargon"])
async def test_shared_store_interleaved_snapshots_keep_both_chats(tmp_path, kind):
    store = ExpressionStore() if kind == "expression" else JargonStore()
    store.bind(tmp_path)
    loaded = asyncio.Event()
    saved  = asyncio.Event()

    async def worker(chat):
        items = store.load()
        if chat == "gA":
            loaded.set()
            await saved.wait()
        else:
            await loaded.wait()
        if kind == "expression":
            items.append(ExpressionRecord(chat, chat, "s", "t"))
        else:
            items[chat] = JargonRecord(chat, scope_chat_id=chat)
        await asyncio.to_thread(store.save, items)
        await asyncio.to_thread(store.save, items)
        if chat == "gB":
            saved.set()

    await asyncio.gather(worker("gA"), worker("gB"))
    saved_items = store.load()
    chats       = (
        {item.chat_id for item in saved_items}
        if kind == "expression"
        else {item.scope_chat_id for item in saved_items.values()}
    )
    assert chats == {"gA", "gB"}


def test_expression_block_requires_checked_records_when_approval_required(tmp_path):
    checked = ExpressionRecord(
        expression_id    = "checked",
        chat_id          = "g1",
        situation        = "表示惊讶时",
        style            = "短促地说一句我去",
        checked          = True,
        rejected         = False,
        count            = 1,
        last_active_time = 10.0,
    )
    unchecked = ExpressionRecord(
        expression_id    = "unchecked",
        chat_id          = "g1",
        situation        = "听到离谱事情时",
        style            = "好家伙",
        checked          = False,
        rejected         = False,
        count            = 99,
        last_active_time = 99.0,
    )
    state = SimpleNamespace(bw_expr_store=MagicMock())
    state.bw_expr_store.load.return_value = [unchecked, checked]
    runtime = SimpleNamespace(cfg=XiaoQingChatConfig())

    block = expression_context(runtime, state, tmp_path, "g1")

    assert "短促地说一句我去" in block
    assert "好家伙" not in block


def test_expression_learning_dialogue_excludes_assistant_messages():
    dialogue, source_ids = _build_dialogue(
        [
            StoredMessage(role="assistant", name="小青", content="好家伙，又来了", ts=1.0),
            StoredMessage(
                role    = "user",
                name    = "群友",
                user_id = 123456,
                content = "这不比卖烤鸭香",
                ts      = 2.0,
            ),
        ],
    )

    assert "这不比卖烤鸭香" in dialogue
    assert "好家伙，又来了" not in dialogue
    assert "你(小青)" not in dialogue
    assert source_ids == {"t2"}


def test_expression_reflector_can_build_operator_review_action(tmp_path):
    import asyncio

    from plugins.xiaoqing_chat.expression.bw_expression_reflector import maybe_ask_for_reflection

    sent_actions = []
    context      = SimpleNamespace(
        data_dir    = tmp_path,
        send_action = lambda action: sent_actions.append(action),
    )
    expr_store                   = MagicMock()
    expr_store.load.return_value = [
        ExpressionRecord(
            expression_id    = "e1",
            chat_id          = "g1",
            situation        = "吐槽离谱事情时",
            style            = "短促地说一句好家伙",
            checked          = False,
            rejected         = False,
            count            = 5,
            last_active_time = 10.0,
        )
    ]
    tracker_store = MagicMock()

    async def send_action(action):
        sent_actions.append(action)

    context.send_action = send_action

    sent = asyncio.run(
        maybe_ask_for_reflection(
            context              = context,
            expr_store           = expr_store,
            tracker_store        = tracker_store,
            operator_user_id     = 123,
            operator_group_id    = 456,
            min_interval_seconds = 0,
            ask_per_check        = 1,
        )
    )

    assert sent == 1
    assert sent_actions[0]["action"] == "send_group_msg"
    assert sent_actions[0]["params"]["group_id"] == 456
