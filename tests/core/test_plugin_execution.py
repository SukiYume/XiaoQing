"""清单指定的插件并发、排队、超时、取消和关闭行为。"""

from __future__ import annotations

import asyncio
import threading

import pytest

from core.plugin_execution import (
    PluginCallbackFatalError,
    PluginExecutionClosed,
    PluginExecutionGate,
    PluginExecutionOverloaded,
    PluginExecutionPolicy,
    PluginExecutionTimeout,
    PluginExecutionUnavailable,
    PluginSyncBroker,
    offload_plugin_sync,
)
from tests.helpers.asyncio_tools import BlockingConcurrencyProbe, wait_until


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "limit", "expected"), [("sequential", 4, 1), ("parallel", 1, 1), ("parallel", 4, 2)]
)
async def test_gate_bounds_parallel_plugin_callbacks(mode, limit, expected):
    gate = PluginExecutionGate(
        mode, policy=PluginExecutionPolicy(timeout_seconds=None, parallel_limit=limit)
    )
    probe = BlockingConcurrencyProbe(asyncio.Event(), asyncio.Event())
    calls = [asyncio.create_task(gate.run(probe.run)) for _ in range(2)]
    try:
        await wait_until(lambda: gate.admitted_operations == 2 and probe.active == expected)
    finally:
        probe.release.set()
        await asyncio.gather(*calls)
    assert probe.maximum_active == expected


@pytest.mark.asyncio
async def test_close_cancels_active_and_queued_work_then_rejects_new_work():
    gate    = PluginExecutionGate("sequential")
    entered = asyncio.Event()

    async def never_finishes() -> None:
        entered.set()
        await asyncio.wait_for(asyncio.Event().wait(), timeout=10)

    active = asyncio.create_task(gate.run(never_finishes))
    await asyncio.wait_for(entered.wait(), timeout=10)
    queued = asyncio.create_task(gate.run(never_finishes))
    await asyncio.sleep(0)

    await gate.close()

    assert active.cancelled()
    assert queued.cancelled()
    with pytest.raises(PluginExecutionClosed):
        await gate.run(lambda: asyncio.sleep(0))


@pytest.mark.asyncio
async def test_callback_completion_does_not_consume_same_turn_caller_cancellation():
    gate   = PluginExecutionGate("sequential")
    caller = None

    async def completes_while_cancelled():
        # 回调完成与调用方取消发生在同一轮，调用方必须观察到取消。
        caller.cancel()
        return "completed"

    caller = asyncio.create_task(gate.run(completes_while_cancelled))
    with pytest.raises(asyncio.CancelledError):
        await caller
    assert caller.cancelled()
    assert (await gate.close()).drained


@pytest.mark.asyncio
async def test_timeout_quarantines_callback_that_ignores_cancellation():
    gate = PluginExecutionGate(
        "sequential",
        policy=PluginExecutionPolicy(timeout_seconds=0.1),
    )
    ignored_cancel = asyncio.Event()
    release        = asyncio.Event()
    finished       = asyncio.Event()

    async def ignores_cancel() -> None:
        try:
            await asyncio.wait_for(asyncio.Event().wait(), timeout=10)
        except asyncio.CancelledError:
            ignored_cancel.set()
            await asyncio.wait_for(release.wait(), timeout=10)
        finally:
            finished.set()

    with pytest.raises(PluginExecutionTimeout):
        await gate.run(ignores_cancel)
    await asyncio.wait_for(ignored_cancel.wait(), timeout=10)
    await asyncio.sleep(0.02)
    with pytest.raises(PluginExecutionUnavailable):
        await gate.run(lambda: asyncio.sleep(0))

    release.set()
    await asyncio.wait_for(finished.wait(), timeout=10)
    await asyncio.sleep(0)
    await gate.run(lambda: asyncio.sleep(0))


@pytest.mark.asyncio
async def test_sync_callbacks_use_bounded_shared_executor():
    started    = threading.Event()
    release    = threading.Event()
    active     = 0
    max_active = 0
    lock       = threading.Lock()

    def blocking_callback() -> None:
        nonlocal active, max_active
        with lock:
            active += 1
            max_active = max(max_active, active)
            if active == 4:
                started.set()
        release.wait(timeout=1)
        with lock:
            active -= 1

    tasks = [asyncio.create_task(offload_plugin_sync(blocking_callback)) for _ in range(5)]
    await asyncio.to_thread(started.wait, 1)
    assert max_active == 4
    release.set()
    await asyncio.gather(*tasks)


@pytest.mark.asyncio
async def test_sync_timeout_tracks_real_future_and_close_reports_undrained_work():
    gate = PluginExecutionGate(
        "sequential",
        plugin_name = "blocking-sync",
        policy      = PluginExecutionPolicy(
            timeout_seconds       = 0.1,
            drain_timeout_seconds = 0.1,
        ),
    )
    started                 = threading.Event()
    release                 = threading.Event()
    finished                = threading.Event()
    side_effects: list[str] = []

    def blocking_callback() -> None:
        started.set()
        release.wait(timeout=2)
        side_effects.append("finished")
        finished.set()

    async def operation() -> None:
        await offload_plugin_sync(blocking_callback)

    with pytest.raises(PluginExecutionTimeout):
        await gate.run(operation)
    assert started.is_set()
    assert gate.pending_sync_callbacks == 1
    await asyncio.sleep(0.02)
    with pytest.raises(PluginExecutionUnavailable):
        await gate.run(lambda: asyncio.sleep(0))

    first_close = await gate.close()
    assert first_close.drained is False
    assert first_close.pending_callbacks == 1
    assert side_effects == []

    release.set()
    assert await asyncio.to_thread(finished.wait, 1)
    await asyncio.sleep(0)
    second_close = await gate.close()

    assert second_close.drained is True
    assert second_close.pending_callbacks == 0
    assert side_effects == ["finished"]


@pytest.mark.asyncio
async def test_cancelled_sync_callback_poison_blocks_sequential_overlap_until_thread_ends():
    gate = PluginExecutionGate(
        "sequential",
        policy=PluginExecutionPolicy(
            timeout_seconds       = None,
            drain_timeout_seconds = 0.01,
        ),
    )
    started  = threading.Event()
    release  = threading.Event()
    finished = threading.Event()

    def blocking_callback() -> None:
        started.set()
        release.wait(timeout=2)
        finished.set()

    running = asyncio.create_task(gate.run(lambda: offload_plugin_sync(blocking_callback)))
    assert await asyncio.to_thread(started.wait, 1)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running

    with pytest.raises(PluginExecutionUnavailable):
        await gate.run(lambda: asyncio.sleep(0))
    assert gate.pending_sync_callbacks == 1

    release.set()
    assert await asyncio.to_thread(finished.wait, 1)
    await asyncio.sleep(0)
    assert gate.pending_sync_callbacks == 0
    assert await gate.run(lambda: asyncio.sleep(0, result="safe")) == "safe"


@pytest.mark.asyncio
async def test_gate_admission_queue_overflow_is_fast_and_bounded() -> None:
    gate = PluginExecutionGate(
        "parallel",
        plugin_name = "bounded",
        policy      = PluginExecutionPolicy(
            timeout_seconds       = None,
            parallel_limit        = 1,
            admission_queue_limit = 1,
        ),
    )
    entered = asyncio.Event()
    release = asyncio.Event()
    calls   = 0

    async def blocking() -> None:
        nonlocal calls
        calls += 1
        entered.set()
        await asyncio.wait_for(release.wait(), timeout=10)

    first = asyncio.create_task(gate.run(blocking))
    await asyncio.wait_for(entered.wait(), timeout=10)
    second = asyncio.create_task(gate.run(blocking))
    await wait_until(lambda: gate.admitted_operations == 2, timeout=10)

    with pytest.raises(PluginExecutionOverloaded):
        await gate.run(blocking)
    assert gate.admitted_operations == 2
    assert calls == 1

    release.set()
    await asyncio.gather(first, second)


@pytest.mark.asyncio
async def test_global_sync_queue_limit_bounds_many_plugin_backlog() -> None:
    broker = PluginSyncBroker(max_workers=1, global_queue_limit=1)
    policy = PluginExecutionPolicy(timeout_seconds=None)
    gates = [
        PluginExecutionGate("parallel", plugin_name=name, policy=policy, sync_broker=broker)
        for name in ("a", "b", "c")
    ]
    started        = threading.Event()
    release        = threading.Event()
    rejected_calls = 0

    def blocking() -> None:
        started.set()
        release.wait(timeout=2)

    def rejected() -> None:
        nonlocal rejected_calls
        rejected_calls += 1

    running = asyncio.create_task(gates[0].run(lambda: offload_plugin_sync(blocking)))
    queued: asyncio.Task[None] | None = None
    try:
        assert await asyncio.to_thread(started.wait, 1)
        queued = asyncio.create_task(gates[1].run(lambda: offload_plugin_sync(blocking)))
        await wait_until(lambda: broker.queued_callbacks == 1, timeout=10)
        with pytest.raises(PluginExecutionOverloaded):
            await gates[2].run(lambda: offload_plugin_sync(rejected))
        assert broker.queued_callbacks == 1
        assert rejected_calls == 0
    finally:
        release.set()
        await asyncio.gather(running, *([queued] if queued else []), return_exceptions=True)
        for gate in gates:
            await gate.close()
        await broker.close(timeout_seconds=1)


@pytest.mark.asyncio
async def test_cancelled_queued_sync_callback_never_runs_or_accumulates_work() -> None:
    broker = PluginSyncBroker(max_workers=1, global_queue_limit=1)
    policy = PluginExecutionPolicy(
        timeout_seconds = None,
        parallel_limit  = 3,
    )
    gate = PluginExecutionGate("parallel", plugin_name="cancel", policy=policy, sync_broker=broker)
    started          = threading.Event()
    release          = threading.Event()
    calls: list[str] = []

    def blocking() -> None:
        started.set()
        release.wait(timeout=2)

    def record(label: str) -> None:
        calls.append(label)

    first = asyncio.create_task(gate.run(lambda: offload_plugin_sync(blocking)))
    second: asyncio.Task[None] | None = None
    third : asyncio.Task[None] | None = None
    try:
        assert await asyncio.to_thread(started.wait, 1)
        second = asyncio.create_task(gate.run(lambda: offload_plugin_sync(record, "cancelled")))
        await wait_until(lambda: broker.queued_callbacks == 1, timeout=10)
        second.cancel()
        with pytest.raises(asyncio.CancelledError):
            await second
        await wait_until(lambda: not broker.queued_callbacks, timeout=10)

        with pytest.raises(PluginExecutionOverloaded):
            await gate.run(lambda: offload_plugin_sync(record, "overflow"))
        release.set()
        await wait_until(lambda: broker.drained, timeout=10)
        third = asyncio.create_task(gate.run(lambda: offload_plugin_sync(record, "third")))
        await asyncio.gather(first, third)
        assert calls == ["third"]
    finally:
        release.set()
        await asyncio.gather(
            first,
            *([second] if second else []),
            *([third] if third else []),
            return_exceptions=True,
        )
        await gate.close()
        await broker.close(timeout_seconds=1)


@pytest.mark.asyncio
async def test_queued_sync_timeout_never_executes_late_side_effect() -> None:
    broker = PluginSyncBroker(max_workers=1, global_queue_limit=4)
    gate_a = PluginExecutionGate(
        "parallel",
        plugin_name="blocker",
        policy=PluginExecutionPolicy(timeout_seconds=None),
        sync_broker=broker,
    )
    gate_b = PluginExecutionGate(
        "parallel",
        plugin_name="times-out",
        policy=PluginExecutionPolicy(timeout_seconds=0.02),
        sync_broker=broker,
    )
    started    = threading.Event()
    release    = threading.Event()
    late_calls = 0

    def blocking() -> None:
        started.set()
        release.wait(timeout=2)

    def late_side_effect() -> None:
        nonlocal late_calls
        late_calls += 1

    running = asyncio.create_task(gate_a.run(lambda: offload_plugin_sync(blocking)))
    try:
        assert await asyncio.to_thread(started.wait, 1)
        with pytest.raises(PluginExecutionTimeout):
            await gate_b.run(lambda: offload_plugin_sync(late_side_effect))
        assert broker.queued_callbacks == 0
        release.set()
        await running
        await asyncio.sleep(0.02)
        assert late_calls == 0
    finally:
        release.set()
        await asyncio.gather(running, return_exceptions=True)
        await gate_a.close()
        await gate_b.close()
        await broker.close(timeout_seconds=1)


@pytest.mark.asyncio
async def test_running_sync_timeout_retains_own_slot_without_blocking_other_plugin() -> None:
    broker = PluginSyncBroker(max_workers=2, global_queue_limit=4)
    gate_a = PluginExecutionGate(
        "parallel",
        plugin_name="slow",
        policy=PluginExecutionPolicy(timeout_seconds=0.02, drain_timeout_seconds=0.01),
        sync_broker=broker,
    )
    gate_b = PluginExecutionGate(
        "parallel",
        plugin_name="healthy",
        policy=PluginExecutionPolicy(timeout_seconds=None),
        sync_broker=broker,
    )
    started = threading.Event()
    release = threading.Event()

    def blocking() -> None:
        started.set()
        release.wait(timeout=2)

    try:
        with pytest.raises(PluginExecutionTimeout):
            await gate_a.run(lambda: offload_plugin_sync(blocking))
        assert started.is_set()
        assert gate_a.pending_sync_callbacks == 1
        assert broker.running_callbacks == 1
        assert await gate_a.run(lambda: asyncio.sleep(0, result="available")) == "available"
        assert (
            await asyncio.wait_for(
                gate_b.run(lambda: offload_plugin_sync(lambda: "healthy")),
                timeout=0.5,
            )
            == "healthy"
        )
    finally:
        release.set()
        await wait_until(lambda: not gate_a.pending_sync_callbacks, timeout=10)
        await gate_a.close()
        await gate_b.close()
        await broker.close(timeout_seconds=1)


@pytest.mark.asyncio
async def test_closed_gate_allows_sync_lifecycle_callback_but_rejects_detached_scope() -> None:
    broker = PluginSyncBroker(max_workers=2, global_queue_limit=4)
    gate = PluginExecutionGate(
        "parallel",
        plugin_name="lifecycle",
        policy=PluginExecutionPolicy(timeout_seconds=None),
        sync_broker=broker,
    )
    child_release = asyncio.Event()

    async def spawn_detached() -> asyncio.Task[str]:
        async def child() -> str:
            await asyncio.wait_for(child_release.wait(), timeout=10)
            return await offload_plugin_sync(lambda: "too-late")

        return asyncio.create_task(child())

    child = await gate.run(spawn_detached)
    await gate.close()
    assert (
        await gate.run(
            lambda: offload_plugin_sync(lambda: "shutdown"),
            allow_closed=True,
        )
        == "shutdown"
    )
    child_release.set()
    with pytest.raises(PluginExecutionClosed):
        await child
    assert (await gate.close()).drained is True
    await broker.close(timeout_seconds=1)


@pytest.mark.asyncio
async def test_many_plugin_gates_share_fixed_broker_thread_bound() -> None:
    prefix = "shared-broker-bound-test"

    def broker_threads() -> list[threading.Thread]:
        return [thread for thread in threading.enumerate() if thread.name.startswith(prefix)]

    broker = PluginSyncBroker(max_workers=4, global_queue_limit=32, thread_name_prefix=prefix)
    policy = PluginExecutionPolicy(timeout_seconds=None)
    gates = [
        PluginExecutionGate(
            "parallel",
            plugin_name = f"plugin-{index}",
            policy      = policy,
            sync_broker = broker,
        )
        for index in range(20)
    ]
    release      = threading.Event()
    started      = 0
    started_lock = threading.Lock()
    four_started = threading.Event()

    def blocking() -> None:
        nonlocal started
        with started_lock:
            started += 1
            if started == 4:
                four_started.set()
        release.wait(timeout=2)

    tasks = [asyncio.create_task(gate.run(lambda: offload_plugin_sync(blocking))) for gate in gates]
    try:
        assert await asyncio.to_thread(four_started.wait, 1)
        assert broker.running_callbacks == 4
        assert len(broker_threads()) == 4
        assert broker.queued_callbacks <= 32
    finally:
        release.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        for gate in gates:
            await gate.close()
        result = await broker.close(timeout_seconds=1)
        assert result.drained is True
    assert started == 20
    for thread in broker_threads():
        await asyncio.to_thread(thread.join, 1)
    assert broker_threads() == []


@pytest.mark.asyncio
async def test_sync_fatal_reaches_the_plugin_caller() -> None:
    gate = PluginExecutionGate("parallel", policy=PluginExecutionPolicy(timeout_seconds=None))
    expected = SystemExit("immediate fatal")

    def fatal() -> None:
        raise expected

    with pytest.raises(PluginCallbackFatalError) as captured:
        await gate.run(lambda: offload_plugin_sync(fatal))
    assert captured.value.original is expected


@pytest.mark.asyncio
async def test_timed_out_broker_close_auto_shuts_executor_after_late_callback() -> None:
    broker = PluginSyncBroker(max_workers=1, global_queue_limit=4)
    gate = PluginExecutionGate(
        "parallel",
        plugin_name="late-broker-close",
        policy=PluginExecutionPolicy(timeout_seconds=None),
        sync_broker=broker,
    )
    worker  = []
    started = threading.Event()
    release = threading.Event()

    def blocking() -> str:
        worker.append(threading.current_thread())
        started.set()
        release.wait(timeout=2)
        return "done"

    task = asyncio.create_task(gate.run(lambda: offload_plugin_sync(blocking)))
    assert await asyncio.to_thread(started.wait, 1)

    first_close = await broker.close(timeout_seconds=0)
    assert first_close.drained is False
    release.set()
    assert await task == "done"

    await wait_until(lambda: broker.drained and not worker[0].is_alive())
    assert (await broker.close(timeout_seconds=0)).drained is True
    assert (await gate.close()).drained is True


@pytest.mark.asyncio
async def test_gate_close_physically_cancels_queued_sync_job_before_worker_release() -> None:
    broker = PluginSyncBroker(max_workers=1, global_queue_limit=4)
    gate = PluginExecutionGate(
        "parallel",
        plugin_name = "close-queued",
        policy      = PluginExecutionPolicy(
            timeout_seconds       = None,
            parallel_limit        = 3,
            drain_timeout_seconds = 0.01,
        ),
        sync_broker=broker,
    )
    started             = threading.Event()
    release             = threading.Event()
    queued_side_effects = 0

    def blocking() -> None:
        started.set()
        release.wait(timeout=2)

    def queued_callback() -> None:
        nonlocal queued_side_effects
        queued_side_effects += 1

    running = asyncio.create_task(gate.run(lambda: offload_plugin_sync(blocking)))
    queued: asyncio.Task[None] | None = None
    try:
        assert await asyncio.to_thread(started.wait, 1)
        queued = asyncio.create_task(gate.run(lambda: offload_plugin_sync(queued_callback)))
        await wait_until(lambda: broker.queued_callbacks == 1, timeout=10)

        first_close = await gate.close(timeout_seconds=0.01)
        assert first_close.drained is False
        assert broker.queued_callbacks == 0
        assert queued.cancelled()

        release.set()
        await asyncio.gather(running, return_exceptions=True)
        assert (await gate.close(timeout_seconds=1)).drained is True
        assert queued_side_effects == 0
    finally:
        release.set()
        await asyncio.gather(
            running,
            *([queued] if queued is not None else []),
            return_exceptions=True,
        )
        await broker.close(timeout_seconds=1)
