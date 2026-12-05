# 验证聊天关闭等待后台工作终结并完成最终持久化。
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from plugins.xiaoqing_chat import main
from plugins.xiaoqing_chat.memory.memory import MemoryStore
from plugins.xiaoqing_chat.planning.pfc_state import PFCConversationState, PFCStateStore
from plugins.xiaoqing_chat.runtime_state import bound_state
from plugins.xiaoqing_chat.task_scheduler import spawn_bg_task


@pytest.mark.asyncio
async def test_shutdown_flushes_memory_and_pfc_before_cancelling_pending_tasks(tmp_path) -> None:
    context = SimpleNamespace(data_dir=tmp_path)
    state = bound_state(context)
    state.memory_store.append("g1", role="user", name="user", content="before shutdown")
    state.memory_store.append("g2", role="user", name="other", content="another chat")
    state.pfc_state_store.set_state(
        "g1", PFCConversationState(chat_id="g1", goal_list=[{"goal": "persist on shutdown"}])
    )
    seen_on_cancel: dict[str, object] = {}

    async def pending_work():
        try:
            await asyncio.sleep(30)
        finally:
            # 被取消的这一刻，磁盘上已经有关闭前的聊天记录和规划状态；后台任务也已不再接收新任务。
            seen_on_cancel["memory"] = [m.content for m in MemoryStore(tmp_path).get("g1")]
            reloaded                 = PFCStateStore()
            reloaded.bind(tmp_path)
            seen_on_cancel["pfc"]       = reloaded.get("g1").goal_list
            seen_on_cancel["accepting"] = state.can_add_bg_task()

    spawn_bg_task(context, pending_work(), name="pending")
    [task] = state.background_tasks()
    await asyncio.sleep(0)

    await main.shutdown(context)

    assert task.cancelled()
    assert [message.content for message in MemoryStore(tmp_path).get("g2")] == ["another chat"]
    assert seen_on_cancel == {
        "memory"   : ["before shutdown"],
        "pfc"      : [{"goal": "persist on shutdown"}],
        "accepting": False,
    }


@pytest.mark.asyncio
async def test_shutdown_reports_live_cleanup(tmp_path):
    context = SimpleNamespace(data_dir=tmp_path)
    state = bound_state(context)
    stubborn = SimpleNamespace(cancels=0, finish=False)

    async def ignores_cancellation():
        while True:
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                stubborn.cancels += 1
                if stubborn.finish:
                    raise

    spawn_bg_task(context, ignores_cancellation(), name="stubborn")
    [task] = state.background_tasks()
    await asyncio.sleep(0)
    try:
        with pytest.raises(TimeoutError, match="still running"):
            await main.shutdown(context)
        assert stubborn.cancels == 1
    finally:
        stubborn.finish = True
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_shutdown_cancels_sleeping_work_and_flushes_within_shared_budget(tmp_path):
    context = SimpleNamespace(data_dir=tmp_path)
    memory = bound_state(context).memory_store
    memory.append("g1", role="user", name="user", content="before shutdown")
    started = asyncio.Event()

    async def delayed_work():
        try:
            started.set()
            await asyncio.sleep(30)
        finally:
            memory.append("g1", role="assistant", name="bot", content="cleanup complete")

    spawn_bg_task(context, delayed_work(), name="delayed")
    [task] = bound_state(context).background_tasks()
    await started.wait()
    try:
        await asyncio.wait_for(main.shutdown(context), timeout=2)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()
    assert [message.content for message in MemoryStore(tmp_path).get("g1")] == [
        "before shutdown",
        "cleanup complete",
    ]
