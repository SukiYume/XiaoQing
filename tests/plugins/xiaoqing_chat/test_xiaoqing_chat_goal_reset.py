"""目标同步、重置和记录。"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import logging
import time
from pathlib import Path

import pytest

import tests.helpers.xiaoqing_chat_test_support as _fixture_support
from core.atomic_store import AtomicJsonStore
from core.interfaces import ForgetOutcome
from core.router import command_access, resolve_catalog_invocation
from plugins.xiaoqing_chat import main as xiaoqing_chat
from plugins.xiaoqing_chat.commands import handle_internal
from plugins.xiaoqing_chat.memory.client import push_pending
from plugins.xiaoqing_chat.memory.vector_store import VectorDoc
from plugins.xiaoqing_chat.runtime_state import bound_state
from tests.helpers.assertions import logged_events
from tests.helpers.command_catalog_test_support import shipped_commands
from tests.helpers.filesystem_faults import fail_next_write
from tests.helpers.xiaoqing_chat_memory_test_support import MemoryHarness
from tests.helpers.xiaoqing_chat_test_support import set_context_principal, write_memory_snapshot

mock_context       = _fixture_support.mock_context
sample_group_event = _fixture_support.sample_group_event


@pytest.mark.asyncio
async def test_handle_internal_reset_removes_per_chat_files_and_atomic_backups(
    mock_context, sample_group_event, tmp_path, caplog
):
    """重置后不得从旁路缓存或原子备份恢复旧会话。"""
    from core.plugin_base import write_json

    chat_id               = "g67890"
    mock_context.data_dir = tmp_path

    json_paths = [
        tmp_path / f"{chat_id}.json",
        tmp_path / "goal_state" / f"{chat_id}.json",
        tmp_path / "heartflow" / f"{chat_id}.json",
        tmp_path / "action_history" / f"{chat_id}.json",
        tmp_path / "pfc_state" / f"{chat_id}.json",
    ]
    for path in json_paths:
        write_json(path, {"old": "conversation"})
        write_json(path, {"new": "conversation"})
        assert path.with_name(f"{path.name}.bak").exists()

    caplog.set_level(logging.INFO, logger="plugins.xiaoqing_chat")
    root    = shipped_commands("xiaoqing_chat", xiaoqing_chat.handle)[0].catalog
    confirm = resolve_catalog_invocation(root, "重置 确认").node
    set_context_principal(mock_context, sample_group_event, group_role="member")
    assert command_access(confirm, mock_context.principal) == "group_admin"
    set_context_principal(mock_context, sample_group_event, group_role="admin")
    assert command_access(confirm, mock_context.principal) is None

    state                        = bound_state(mock_context)
    task                         = asyncio.create_task(asyncio.Event().wait())
    state.persist_tasks[chat_id] = task
    try:
        prompt = await handle_internal("重置", "", sample_group_event, mock_context)
        assert "/xc 重置 确认" in prompt[0]["data"]["text"]
        assert all(path.exists() for path in json_paths) and not task.done()
        assert not logged_events(caplog, "session.reset")
        result = await handle_internal("重置", "确认", sample_group_event, mock_context)
        assert result[0]["data"]["text"].startswith("✅")
        assert task.cancelled() and chat_id not in state.persist_tasks
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    (audit,) = logged_events(caplog, "session.reset")
    assert audit.fields["scope"] == "group"
    assert audit.fields["operator_user_id"] == sample_group_event["user_id"]
    for path in json_paths:
        assert not path.exists()
        assert not path.with_name(f"{path.name}.bak").exists()

    assert not (tmp_path / "pfc_state" / f"{chat_id}.json").exists()


@pytest.mark.asyncio
async def test_a_reset_whose_shared_file_write_fails_reports_it_and_clears_everything_on_retry(
    mock_context, tmp_path, monkeypatch
):
    """重置一个群时，几个会话共用的一个文件整份写回、磁盘报错一次：``main.forget`` 抛出（Core 据此记下
    这个范围没清成、之后重试，重置的人看到的也是没清成）。重试一次就清干净：每个主文件和 ``.bak`` 里都
    没有这个群的旧原文和条目。"""
    from plugins.xiaoqing_chat.life.push_log import Push

    chat_id               = "g67890"
    mock_context.data_dir = tmp_path
    documents             = []
    for n in range(2):
        documents.append(VectorDoc(f"topic{n}", f"旧原文{n}", {"chat_id": chat_id}))
        write_memory_snapshot(tmp_path, *documents)
    state = bound_state(mock_context)
    for n in range(2):  # 每份写两次：.bak 里也是旧内容
        state.proactive_state.record(
            chat_id, ts=time.time() + n, day="d", shared_life_ids=[f"旧原文{n}"]
        )
        state.push_log.append(
            chat_id, Push(ts=time.time() + n, source="rss", local_id=f"p{n}", text=f"旧原文{n}")
        )
        state.bw_recorder.set_last_time(chat_id, 100.0 + n)
        state.bw_tracker_store.set_tracker(chat_id, f"expr{n}")

    shared_file = "memory.docs.json"
    failed      = fail_next_write(monkeypatch, shared_file)
    with pytest.raises(OSError):
        await xiaoqing_chat.forget(chat_id, mock_context)
    assert failed
    await xiaoqing_chat.forget(chat_id, mock_context)

    on_disk = {path: path.read_text("utf-8") for path in tmp_path.rglob("*.json*")}
    assert any(path.name.startswith(shared_file) for path in on_disk)
    assert [path for path, text in on_disk.items() if "旧原文" in text or chat_id in text] == []


def _legacy_files(data_dir: Path, chat_id: str) -> list[Path]:
    """停用功能给一个会话写过的文件；两个会话的人物资料都有同一个人（1001）的一份。"""

    digest = hashlib.sha256(chat_id.encode("utf-8")).hexdigest()
    return [
        data_dir / "person_profiles" / chat_id / "1001.json",
        data_dir / "hippo_memorizer" / f"{chat_id}.json",
        data_dir / "thinking_back" / f"{chat_id}.jsonl",
        data_dir / "plan_reply_log" / f"{chat_id}.jsonl",
        data_dir / "fact_extraction" / f"{digest}.json",
        data_dir / "life" / "open_loops" / f"{chat_id}.json",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("chat_id, other", [("u1001", "g2001"), ("g2001", "u1001")])
@pytest.mark.parametrize("backup_only", [False, True])
async def test_reset_clears_only_this_chats_legacy_files(
    mock_context, tmp_path, chat_id, other, backup_only
):
    """旧文件按会话删掉，连同备份和临时文件；共用的自我陈述按来源会话删，代际标记换新后留着。"""

    mock_context.data_dir = tmp_path
    timeline              = AtomicJsonStore(tmp_path / "life" / "self_timeline.json")
    outbox                = AtomicJsonStore(tmp_path / "memory_outbox.json")
    kept                  = [{"chat_id": other, "shared": False}, {"text": "没有会话"}]
    for path in (*_legacy_files(tmp_path, chat_id), *_legacy_files(tmp_path, other)):
        AtomicJsonStore(path).write_with_backup(["旧资料"])
    timeline.write_with_backup(
        [{"chat_id": chat_id, "shared": True}, {"chat_id": chat_id, "shared": False}, *kept]
    )
    outbox.write_with_backup({"version": 1, "chats": {}, "migrated": {chat_id: {}, other: {}}})
    profiles = tmp_path / "person_profiles" / chat_id
    (profiles / ".1001.json.abcd").write_text("旧资料", encoding="utf-8")
    (profiles / ".generation").write_text("1", encoding="utf-8")
    if backup_only:
        timeline.path.unlink()
        for path in _legacy_files(tmp_path, chat_id):
            path.unlink()

    for _ in range(2):
        await xiaoqing_chat.forget(chat_id, mock_context)

    assert [path.name for path in profiles.iterdir()] == [".generation"]
    assert (profiles / ".generation").read_text("utf-8") not in ("", "1")
    for path in _legacy_files(tmp_path, chat_id):
        assert not path.exists() and not AtomicJsonStore(path).backup_path.exists()
    for path in _legacy_files(tmp_path, other):
        assert path.exists() and AtomicJsonStore(path).backup_path.exists()
    assert not (tmp_path / "person_profiles" / other / ".generation").exists()
    assert timeline.read(None) == kept
    assert outbox.read(None)["migrated"] == {other: {}}
    for store in (timeline, outbox):
        assert store.path.read_bytes() == store.backup_path.read_bytes()


@pytest.mark.asyncio
async def test_handle_internal_reset_clears_review_policy_and_sessions_for_current_chat(
    mock_context, sample_group_event, tmp_path
):
    from plugins.xiaoqing_chat.memory.person_profile import historical_review_note

    chat_id = "g67890"
    mock_context.data_dir = tmp_path
    policy = AtomicJsonStore(tmp_path / "review_sessions" / "policies" / f"{chat_id}.json")
    sessions = AtomicJsonStore(tmp_path / "review_sessions" / "sessions.json")
    policy.write_with_backup({"strategy_note": "旧策略备注"})
    sessions.write_with_backup(
        {
            "active"     : {"first": {"chat_id": chat_id}, "other": {"chat_id": "g2"}},
            "last_closed": {f"{chat_id}:goal": 1},
        }
    )
    assert "旧策略备注" in historical_review_note(tmp_path, chat_id)

    set_context_principal(mock_context, sample_group_event, group_role="admin")
    result = await handle_internal("重置", "确认", sample_group_event, mock_context)

    assert result[0]["data"]["text"].startswith("✅")

    assert historical_review_note(tmp_path, chat_id) == ""
    assert not policy.path.exists() and not policy.backup_path.exists()
    for path in (sessions.path, sessions.backup_path):
        assert json.loads(path.read_text(encoding="utf-8")) == {
            "active"     : {"other": {"chat_id": "g2"}},
            "last_closed": {},
        }


@pytest.mark.asyncio
async def test_private_chat_retries_memory_and_resumes_after_scoped_reset(
    mock_context, sample_private_event, tmp_path, caplog
):
    caplog.set_level(logging.INFO, logger="plugins.xiaoqing_chat")
    set_context_principal(mock_context, sample_private_event)
    scope   = mock_context.principal.scope
    state   = bound_state(mock_context)
    harness = MemoryHarness(tmp_path)
    service = harness.service(scope)
    state.memory_store.append("g67890", role="user", name="甲", content="群消息")

    async def forget():
        await xiaoqing_chat.forget(scope, mock_context)
        if not available:
            return ForgetOutcome(failed=("xiaoqing_memory",), unloaded=("offline",))
        harness.store.forget_scope(scope)
        return ForgetOutcome()

    async def push():
        await push_pending(mock_context, state, scope, bot_name="小青")

    def say(text, *, bot=False):
        state.memory_store.append(
            scope,
            role          = "assistant" if bot else "user",
            name          = "小青" if bot else "甲",
            content       = text,
            local_id      = "reply" if bot else "msg",
            user_id       = None if bot else 12345,
            source_plugin = "xiaoqing_chat" if bot else "",
        )

    available = False
    record    = service.record

    async def record_when_available(payload):
        if not available:
            raise ConnectionError("合成服务暂不可用")
        return await record(payload)

    service.record            = record_when_available
    mock_context.capabilities = dataclasses.replace(
        mock_context.capabilities, memory=service, scope_forget=forget
    )
    say("旧问题")
    await push()
    assert not harness.store.events.events(scope)
    available = True
    say("旧回答", bot=True)
    await push()
    await push()
    events = harness.store.events.events(scope)
    assert [event.text for event in events] == ["旧问题", "旧回答"]
    assert events[-1].origin == "self"

    available = False
    result    = await handle_internal("重置", "", sample_private_event, mock_context)
    text      = result[0]["data"]["text"]
    assert "xiaoqing_memory" in text and "offline" not in text and "✅" not in text
    assert not state.memory_store.get(scope)
    available = True
    result    = await handle_internal("重置", "", sample_private_event, mock_context)
    assert result[0]["data"]["text"].startswith("✅")
    assert logged_events(caplog, "session.reset")[-1].fields["scope"] == "private"
    assert not harness.store.events.events(scope)
    assert state.memory_store.get("g67890")[0].content == "群消息"
    say("新问题")
    await push()
    assert [event.text for event in harness.store.events.events(scope)] == ["新问题"]
