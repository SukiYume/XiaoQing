# 验证后台任务登记、异常观察和关闭回收。
import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from plugins.xiaoqing_chat import task_scheduler
from plugins.xiaoqing_chat.planning.action_history import ActionHistoryStore, ActionRecord
from plugins.xiaoqing_chat.planning.pfc_state import PFCConversationState, PFCStateStore
from plugins.xiaoqing_chat.runtime_state import ChatRuntimeState, bound_state, get_state


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "task_name",
    [
        "daily_life:today",
        "expression_learn:g1",
        "reflection:g1",
        "review_push:g1",
    ],
)
async def test_expensive_per_chat_background_jobs_are_singleflight(task_name):
    state   = get_state()
    context = SimpleNamespace()
    gate    = asyncio.Event()
    started = 0

    async def blocked_job() -> None:
        nonlocal started
        started += 1
        await gate.wait()

    try:
        task_scheduler.spawn_bg_task(context, blocked_job(), name=task_name)
        task_scheduler.spawn_bg_task(context, blocked_job(), name=task_name)
        await asyncio.sleep(0)

        assert started == 1
        assert len(state.background_tasks()) == 1
    finally:
        gate.set()
        tasks = state.background_tasks()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
async def test_background_task_registry_rejects_work_above_global_capacity():
    state    = get_state()
    capacity = ChatRuntimeState._MAX_BACKGROUND_TASKS
    context  = SimpleNamespace()
    gate     = asyncio.Event()
    started  = 0

    async def blocked_job() -> None:
        nonlocal started
        started += 1
        await gate.wait()

    try:
        for index in range(capacity + 1):
            task_scheduler.spawn_bg_task(context, blocked_job(), name=f"facts:g{index}")
        await asyncio.sleep(0)

        assert started == capacity
        assert len(state.background_tasks()) == capacity
    finally:
        gate.set()
        tasks = state.background_tasks()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


async def _never_started() -> None:
    return None


def _reject_task_creation(captured):
    def reject(coro):
        captured.append(coro)
        raise RuntimeError("event loop is closing")

    return reject


def test_spawn_background_task_closes_coroutine_when_create_task_fails():
    state    = get_state()
    context  = SimpleNamespace()
    captured = []
    coro     = _never_started()
    try:
        with patch(
            "plugins.xiaoqing_chat.task_scheduler.asyncio.create_task",
            side_effect=_reject_task_creation(captured),
        ):
            task_scheduler.spawn_bg_task(context, coro, name="facts:g1")

        assert captured == [coro]
        assert coro.cr_frame is None
        assert state.background_tasks() == set()
    finally:
        coro.close()


@pytest.mark.parametrize(
    "schedule",
    [
        lambda context, runtime: task_scheduler.schedule_memory_persist(
            context, runtime, chat_id="g1"
        ),
        lambda context, runtime: task_scheduler.schedule_action_history_flush(
            context, runtime, chat_id="g1"
        ),
        lambda context, runtime: task_scheduler.schedule_media_registry_flush(context, runtime),
    ],
    ids=[
        "memory-persist",
        "action-history-flush",
        "media-registry-flush",
    ],
)
def test_persistence_schedulers_close_coroutine_when_create_task_fails(schedule):
    state   = get_state()
    runtime = SimpleNamespace(
        cfg=SimpleNamespace(
            io_persist_debounce_seconds=0.0,
        )
    )
    context  = SimpleNamespace()
    captured = []
    task_scheduler._action_flush_tasks.clear()
    task_scheduler._media_registry_flush_tasks.clear()
    try:
        with patch(
            "plugins.xiaoqing_chat.task_scheduler.asyncio.create_task",
            side_effect=_reject_task_creation(captured),
        ):
            schedule(context, runtime)

        assert len(captured) == 1
        assert captured[0].cr_frame is None
        assert state.persist_tasks == {}
        assert state.background_tasks() == set()
        assert task_scheduler._action_flush_tasks == {}
        assert task_scheduler._media_registry_flush_tasks == {}
    finally:
        for coro in captured:
            coro.close()
        task_scheduler._action_flush_tasks.clear()
        task_scheduler._media_registry_flush_tasks.clear()


def _dirty_action_history(state) -> None:
    state.action_history.append(
        "g1",
        ActionRecord(
            ts           = 1.0,
            local_target = "t",
            action       = "reply",
            reasoning    = "ok",
            detail       = {},
            executed     = True,
        ),
    )


async def _action_history_on_disk(data_dir) -> list[str]:
    reloaded = ActionHistoryStore()
    reloaded.bind(data_dir)
    return [record.action for record in await reloaded.get_recent_async("g1")]


def _dirty_pfc_state(state) -> None:
    state.pfc_state_store.set_state(
        "g1", PFCConversationState(chat_id="g1", goal_list=[{"goal": "persist"}])
    )


async def _pfc_state_on_disk(data_dir) -> list[dict]:
    reloaded = PFCStateStore()
    reloaded.bind(data_dir)
    return reloaded.get("g1").goal_list


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind, dirty, on_disk, persisted",
    [
        ("action_history", _dirty_action_history, _action_history_on_disk, ["reply"]),
        ("pfc_state", _dirty_pfc_state, _pfc_state_on_disk, [{"goal": "persist"}]),
        ("media_registry", lambda state: None, None, None),
    ],
    ids=["action-history", "pfc-state", "media-registry"],
)
async def test_debounced_flush_replaces_pending_task(tmp_path, kind, dirty, on_disk, persisted):
    context = SimpleNamespace(data_dir=tmp_path)
    state = bound_state(context)
    runtime = SimpleNamespace(cfg=SimpleNamespace(io_persist_debounce_seconds=0.01))
    dirty(state)
    schedule = getattr(task_scheduler, f"schedule_{kind}_flush")
    kwargs   = {} if kind == "media_registry" else {"chat_id": "g1"}
    tasks    = []

    def schedule_once():
        schedule(context, runtime, **kwargs)
        [task] = state.background_tasks() - set(tasks)
        tasks.append(task)

    try:
        schedule_once()
        schedule_once()
        first, second = tasks
        assert first.cancelling() > 0
        await asyncio.wait_for(second, timeout=5)
        await asyncio.gather(first, return_exceptions=True)
        assert first.cancelled() and not second.cancelled()
        if kind == "media_registry":
            assert task_scheduler._media_registry_flush_tasks == {}
        else:
            registry = getattr(
                task_scheduler,
                "_action_flush_tasks" if kind == "action_history" else "_pfc_state_flush_tasks",
            )
            assert "g1" not in registry
            assert await on_disk(tmp_path) == persisted
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
