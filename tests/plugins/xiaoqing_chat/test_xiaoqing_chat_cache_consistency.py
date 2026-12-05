"""验证首次读取动作历史期间的追加和清除。"""

import asyncio

import pytest

from plugins.xiaoqing_chat.planning.action_history import ActionHistoryStore, ActionRecord


def _record(reason, ts):
    return ActionRecord(
        ts=ts, local_target="u1", action="reply", reasoning=reason, detail={}, executed=True
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["before_read", "append_during_read", "clear_during_read"])
async def test_action_history_preserves_changes_across_first_read(tmp_path, monkeypatch, when):
    chat_id = "g1"
    seed    = ActionHistoryStore()
    seed.bind(tmp_path)
    seed.append(chat_id, _record("persisted", 1.0))
    seed.flush(chat_id)

    store = ActionHistoryStore()
    store.bind(tmp_path)
    expected = ["persisted", "new-record"]
    if when == "before_read":
        store.append(chat_id, _record("new-record", 2.0))
    else:
        snapshot_ready = asyncio.Event()
        resume         = asyncio.Event()
        to_thread      = asyncio.to_thread

        async def hold_read_result(func, *args, **kwargs):
            value = await to_thread(func, *args, **kwargs)
            snapshot_ready.set()
            await resume.wait()
            return value

        with monkeypatch.context() as patch:
            patch.setattr(asyncio, "to_thread", hold_read_result)
            pending = asyncio.create_task(store.get_recent_async(chat_id))
            try:
                await asyncio.wait_for(snapshot_ready.wait(), 5)
                if when == "clear_during_read":
                    store.clear(chat_id)
                    expected = []
                else:
                    store.append(chat_id, _record("new-record", 2.0))
            finally:
                resume.set()
                seen = await asyncio.wait_for(pending, 5)
        assert [row.reasoning for row in seen] == expected

    store.flush(chat_id)
    reloaded = ActionHistoryStore()
    reloaded.bind(tmp_path)
    assert [row.reasoning for row in await reloaded.get_recent_async(chat_id)] == expected
