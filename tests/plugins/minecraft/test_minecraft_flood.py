"""Minecraft 日志洪泛、投递确认和公平调度契约。"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio

from core.app import XiaoQingApp
from core.interfaces import DeliveryTarget
from core.onebot import OneBotActionCancelledAfterCommit
from plugins.minecraft import main as mc_main
from plugins.minecraft.connection import ConnectionManager, McConnection
from plugins.minecraft.log_monitor import LogBatch, PlayerEvent, PlayerEventType
from tests.helpers.assertions import text_segments_text


def _event(index: int, *, message: str | None = None) -> PlayerEvent:
    return PlayerEvent(
        PlayerEventType.CHAT,
        f"Player{index % 100}",
        message if message is not None else f"message-{index}",
    )


def _batch(
    events: list[PlayerEvent],
    *,
    cursor: int               = 0,
    matched_total: int | None = None,
    dropped_events: int       = 0,
    skipped_bytes: int        = 0,
    skipped_lines: int | None = 0,
) -> LogBatch:
    return LogBatch(
        events         = events,
        matched_total  = len(events) if matched_total is None else matched_total,
        dropped_events = dropped_events,
        skipped_bytes  = skipped_bytes,
        skipped_lines  = skipped_lines,
        cursor_before  = cursor,
        cursor_after   = cursor + 1,
        file_identity  = "1:1",
    )


class _StaticMonitor:
    """轮询不移动游标；只有 commit 成功才进入下一批。"""

    def __init__(self, batches: list[LogBatch]) -> None:
        self.batches                            = batches
        self.index                              = 0
        self.calls                              = 0
        self.committed: list[LogBatch]          = []
        self.commit_result                      = True
        self.poll_error: BaseException | None   = None
        self.commit_error: BaseException | None = None
        # 轮询在工作线程里阻塞：进入时置位 polling，等 poll_gate 放行。
        self.poll_gate: threading.Event | None = None
        self.polling                           = threading.Event()

    def check_updates(self) -> LogBatch:
        self.calls += 1
        if self.poll_gate is not None:
            self.polling.set()
            self.poll_gate.wait(timeout=10)
        if self.poll_error is not None:
            raise self.poll_error
        if self.index >= len(self.batches):
            return LogBatch(events=[])
        return self.batches[self.index]

    def commit(self, batch: LogBatch) -> bool:
        if self.commit_error is not None:
            raise self.commit_error
        if not self.commit_result or self.index >= len(self.batches):
            return False
        if batch is not self.batches[self.index]:
            return False
        self.committed.append(batch)
        self.index += 1
        return True


def _connection(
    target_id: int,
    monitor: _StaticMonitor,
    *,
    kind: str = "private",
    host: str = "mc.example",
    port: int = 25575,
) -> McConnection:
    target = DeliveryTarget(cast(Any, kind), target_id)
    return McConnection(
        host        = host,
        port        = port,
        target      = target,
        log_monitor = cast(Any, monitor),
    )


def _message_text(action: dict[str, Any]) -> str:
    return text_segments_text(action["params"]["message"])


@pytest.fixture(autouse=True)
def reset_minecraft_runtime(monkeypatch: pytest.MonkeyPatch) -> ConnectionManager:
    manager = ConnectionManager()
    monkeypatch.setattr(mc_main, "_manager", manager)
    monkeypatch.setattr(mc_main, "_schedule_lock", asyncio.Lock())
    mc_main._event_buckets.clear()  # noqa: SLF001
    mc_main._delivery_cursor = 0  # noqa: SLF001
    yield manager
    mc_main._event_buckets.clear()  # noqa: SLF001


@pytest_asyncio.fixture
async def run_tick(temp_app_root):
    app = XiaoQingApp(temp_app_root)

    async def run(context):
        targets   = getattr(getattr(context, "principal", None), "delivery_targets", ())
        principal = app.identity_service.issue(
            kind="scheduled_system", schedule_delivery="targeted", delivery_targets=targets
        )
        result = await mc_main.scheduled(SimpleNamespace(principal=principal))
        app.ws_client = SimpleNamespace(
            credentials_trusted=True, connected=lambda: True, send_action=context.send_action
        )
        await app._deliver_schedule_result(result, "minecraft", principal, "mc-tick")

    yield run
    await app.scheduler.shutdown_async()


@pytest.mark.asyncio
async def test_thousand_events_produce_one_bounded_action_with_exact_drop_count(
    run_tick,
    reset_minecraft_runtime: ConnectionManager,
) -> None:
    events = [_event(index) for index in range(1000)]
    monitor = _StaticMonitor([_batch(events, matched_total=1000)])
    await reset_minecraft_runtime.replace_connection(_connection(1, monitor))
    context = SimpleNamespace(send_action=AsyncMock(return_value=True))

    await run_tick(context)

    context.send_action.assert_awaited_once()
    text = _message_text(context.send_action.await_args.args[0])
    assert "另有 988 条 MC 事件" in text
    assert len(text) <= mc_main.MC_MAX_ACTION_CHARS
    assert len(text.encode("utf-8")) <= mc_main.MC_MAX_ACTION_BYTES
    assert monitor.committed


@pytest.mark.asyncio
async def test_small_batch_preserves_event_order(
    run_tick,
    reset_minecraft_runtime: ConnectionManager,
) -> None:
    monitor = _StaticMonitor([_batch([_event(1), _event(2), _event(3)])])
    await reset_minecraft_runtime.replace_connection(_connection(1, monitor))
    context = SimpleNamespace(send_action=AsyncMock(return_value=True))

    await run_tick(context)

    text = _message_text(context.send_action.await_args.args[0])
    assert text.index("message-1") < text.index("message-2") < text.index("message-3")
    assert "折叠/丢弃" not in text


@pytest.mark.asyncio
async def test_sustained_flood_uses_cross_tick_target_bucket(
    run_tick,
    reset_minecraft_runtime: ConnectionManager,
) -> None:
    flood   = [_event(index) for index in range(1000)]
    monitor = _StaticMonitor(
        [_batch(flood, cursor=index, matched_total=1000) for index in range(3)]
    )
    await reset_minecraft_runtime.replace_connection(_connection(1, monitor))
    context = SimpleNamespace(send_action=AsyncMock(return_value=True))

    await run_tick(context)
    await run_tick(context)
    await run_tick(context)

    texts = [_message_text(call.args[0]) for call in context.send_action.await_args_list]
    assert "message-0" in texts[0]
    assert "message-0" in texts[1]
    assert "message-0" not in texts[2]
    assert "另有 1000 条 MC 事件" in texts[2]
    assert len(mc_main._event_buckets) == 1  # noqa: SLF001


@pytest.mark.asyncio
async def test_global_limit_rotates_targets_without_cross_target_summary(
    run_tick,
    reset_minecraft_runtime: ConnectionManager,
) -> None:
    monitors: list[_StaticMonitor] = []
    for index in range(10):
        monitor = _StaticMonitor([_batch([_event(index)])])
        monitors.append(monitor)
        await reset_minecraft_runtime.replace_connection(
            _connection(100 + index, monitor, port=25575 + index)
        )
    context = SimpleNamespace(send_action=AsyncMock(return_value=True))

    await run_tick(context)
    first_targets = {
        call.args[0]["params"]["user_id"] for call in context.send_action.await_args_list
    }
    context.send_action.reset_mock()
    await run_tick(context)
    second_targets = {
        call.args[0]["params"]["user_id"] for call in context.send_action.await_args_list
    }

    assert first_targets == set(range(100, 105))
    assert second_targets == set(range(105, 110))
    assert all(len(monitor.committed) == 1 for monitor in monitors)
    assert all(
        "个连接" not in _message_text(call.args[0]) for call in context.send_action.await_args_list
    )


@pytest.mark.asyncio
async def test_send_failures_and_unknown_outcomes_use_distinct_cursor_policies(
    run_tick,
    reset_minecraft_runtime: ConnectionManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monitors: dict[int, _StaticMonitor] = {}
    for target in range(1, 6):
        monitor          = _StaticMonitor([_batch([_event(target)])])
        monitors[target] = monitor
        await reset_minecraft_runtime.replace_connection(
            _connection(target, monitor, port=25575 + target)
        )
    monkeypatch.setattr(mc_main, "MC_SEND_TIMEOUT_SECONDS", 0.01)
    delivered: list[int] = []

    async def send_action(action: dict[str, Any]) -> bool:
        target = int(action["params"]["user_id"])
        if target == 1:
            raise RuntimeError("OneBot down")
        if target == 2:
            try:
                await asyncio.sleep(1)
            except asyncio.CancelledError as exc:
                raise OneBotActionCancelledAfterCommit("frame written") from exc
        if target == 5:
            await asyncio.sleep(1)
        if target == 3:
            return False
        delivered.append(target)
        return True

    await run_tick(SimpleNamespace(send_action=send_action))

    assert delivered == [4]
    assert monitors[4].committed
    assert monitors[2].committed
    assert all(not monitors[target].committed for target in (1, 3, 5))
    assert all(
        mc_main._event_buckets[
            mc_main._server_bucket_key(  # noqa: SLF001
                reset_minecraft_runtime.get_connection(DeliveryTarget("private", target))
            )
        ].tokens
        == mc_main.MC_EVENT_BUCKET_CAPACITY
        for target in (1, 3, 5)
    )
    timeout_bucket = mc_main._event_buckets[
        mc_main._server_bucket_key(  # noqa: SLF001
            reset_minecraft_runtime.get_connection(DeliveryTarget("private", 2))
        )
    ]
    assert timeout_bucket.tokens < mc_main.MC_EVENT_BUCKET_CAPACITY


@pytest.mark.asyncio
async def test_long_unicode_events_fit_dual_action_budgets(
    run_tick,
    reset_minecraft_runtime: ConnectionManager,
) -> None:
    events = [_event(index, message="🧱" * 1000) for index in range(20)]
    monitor = _StaticMonitor([_batch(events, matched_total=20)])
    await reset_minecraft_runtime.replace_connection(_connection(1, monitor))
    context = SimpleNamespace(send_action=AsyncMock(return_value=True))

    await run_tick(context)

    text = _message_text(context.send_action.await_args.args[0])
    assert len(text) <= mc_main.MC_MAX_ACTION_CHARS
    assert len(text.encode("utf-8")) <= mc_main.MC_MAX_ACTION_BYTES
    assert "折叠/丢弃" in text


@pytest.mark.asyncio
async def test_empty_batch_commits_cursor_without_sending(
    run_tick,
    reset_minecraft_runtime: ConnectionManager,
) -> None:
    empty   = _batch([])
    monitor = _StaticMonitor([empty])
    await reset_minecraft_runtime.replace_connection(_connection(1, monitor))
    context = SimpleNamespace(send_action=AsyncMock(return_value=True))

    await run_tick(context)

    context.send_action.assert_not_awaited()
    assert monitor.committed == [empty]


@pytest.mark.asyncio
async def test_commit_exception_does_not_fail_other_delivery(
    run_tick,
    reset_minecraft_runtime: ConnectionManager,
) -> None:
    failing              = _StaticMonitor([_batch([_event(1)])])
    failing.commit_error = OSError("state disk full")
    healthy              = _StaticMonitor([_batch([_event(2)])])
    await reset_minecraft_runtime.replace_connection(_connection(1, failing))
    await reset_minecraft_runtime.replace_connection(_connection(2, healthy, port=25576))
    context = SimpleNamespace(send_action=AsyncMock(return_value=True))

    await run_tick(context)

    assert context.send_action.await_count == 2
    assert failing.committed == []
    assert healthy.committed


@pytest.mark.asyncio
async def test_poll_exception_does_not_block_healthy_monitor(
    run_tick,
    reset_minecraft_runtime: ConnectionManager,
) -> None:
    failing            = _StaticMonitor([_batch([_event(1)])])
    failing.poll_error = OSError("read failed")
    healthy            = _StaticMonitor([_batch([_event(2)])])
    await reset_minecraft_runtime.replace_connection(_connection(1, failing))
    await reset_minecraft_runtime.replace_connection(_connection(2, healthy, port=25576))
    context = SimpleNamespace(send_action=AsyncMock(return_value=True))

    await run_tick(context)

    context.send_action.assert_awaited_once()
    assert healthy.committed


@pytest.mark.asyncio
async def test_group_target_builds_group_action(
    run_tick,
    reset_minecraft_runtime: ConnectionManager,
) -> None:
    monitor = _StaticMonitor([_batch([_event(1)])])
    await reset_minecraft_runtime.replace_connection(_connection(88, monitor, kind="group"))
    context = SimpleNamespace(
        send_action=AsyncMock(return_value=True),
        principal=SimpleNamespace(delivery_targets=(DeliveryTarget("group", 88),)),
    )

    await run_tick(context)

    action = context.send_action.await_args.args[0]
    assert action["action"] == "send_group_msg"
    assert action["params"]["group_id"] == 88


@pytest.mark.asyncio
async def test_group_outside_schedule_targets_is_not_polled(
    run_tick,
    reset_minecraft_runtime: ConnectionManager,
) -> None:
    monitor = _StaticMonitor([_batch([_event(1)])])
    await reset_minecraft_runtime.replace_connection(_connection(89, monitor, kind="group"))
    context = SimpleNamespace(
        send_action=AsyncMock(return_value=True),
        principal=SimpleNamespace(delivery_targets=(DeliveryTarget("group", 88),)),
    )

    await run_tick(context)

    context.send_action.assert_not_awaited()
    assert monitor.calls == 0
    assert not monitor.committed


@pytest.mark.asyncio
async def test_skipped_line_summary_handles_unknown_count(
    run_tick,
    reset_minecraft_runtime: ConnectionManager,
) -> None:
    monitor = _StaticMonitor([_batch([], skipped_bytes=9_999_999, skipped_lines=None)])
    await reset_minecraft_runtime.replace_connection(_connection(1, monitor))
    context = SimpleNamespace(send_action=AsyncMock(return_value=True))

    await run_tick(context)

    text = _message_text(context.send_action.await_args.args[0])
    assert "9999999 字节" in text
    assert "行数未知" in text


@pytest.mark.asyncio
async def test_unsettled_target_waits_while_another_server_can_deliver(
    run_tick,
    reset_minecraft_runtime: ConnectionManager,
) -> None:
    first = _StaticMonitor([_batch([_event(1)])])
    await reset_minecraft_runtime.replace_connection(_connection(1, first))
    entered = asyncio.Event()
    release = asyncio.Event()

    async def delayed_send(_action):
        entered.set()
        await release.wait()
        return True

    sending = asyncio.create_task(run_tick(SimpleNamespace(send_action=delayed_send)))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        second = _StaticMonitor([_batch([_event(2)])])
        await reset_minecraft_runtime.replace_connection(_connection(2, second))
        await run_tick(SimpleNamespace(send_action=AsyncMock(return_value=True)))
        assert first.calls == 1 and not first.committed
        assert len(second.committed) == 1
    finally:
        release.set()
        await sending
    assert len(first.committed) == 1


@pytest.mark.asyncio
async def test_stale_rate_buckets_are_pruned(
    run_tick,
    reset_minecraft_runtime: ConnectionManager,
) -> None:
    monitor = _StaticMonitor([_batch([])])
    conn    = _connection(1, monitor)
    await reset_minecraft_runtime.replace_connection(conn)
    stale_key                         = ("old", 1, "private", 99)
    mc_main._event_buckets[stale_key] = mc_main._EventTokenBucket()  # noqa: SLF001

    await run_tick(SimpleNamespace(send_action=AsyncMock(return_value=True)))

    assert stale_key not in mc_main._event_buckets  # noqa: SLF001


@pytest.mark.asyncio
async def test_empty_manager_and_connection_without_monitor_do_nothing(
    run_tick,
    reset_minecraft_runtime: ConnectionManager,
) -> None:
    context = SimpleNamespace(send_action=AsyncMock(return_value=True))
    await run_tick(context)
    await reset_minecraft_runtime.replace_connection(
        McConnection(
            host   = "mc.example",
            port   = 25575,
            target = DeliveryTarget("private", 1),
        )
    )
    await run_tick(context)
    context.send_action.assert_not_awaited()


@pytest.mark.asyncio
async def test_rejected_cursor_commit_is_contained(
    run_tick,
    reset_minecraft_runtime: ConnectionManager,
) -> None:
    monitor               = _StaticMonitor([_batch([_event(1)])])
    monitor.commit_result = False
    await reset_minecraft_runtime.replace_connection(_connection(1, monitor))
    context = SimpleNamespace(send_action=AsyncMock(return_value=True))
    await run_tick(context)
    context.send_action.assert_awaited_once()
    assert monitor.committed == []


@pytest.mark.asyncio
async def test_send_and_poll_cancellation_propagate(
    run_tick,
    reset_minecraft_runtime: ConnectionManager,
) -> None:
    monitor = _StaticMonitor([_batch([_event(1)])])
    await reset_minecraft_runtime.replace_connection(_connection(1, monitor))

    sending = asyncio.Event()

    async def pending_send(_action):
        sending.set()
        await asyncio.Event().wait()

    tick = asyncio.create_task(run_tick(SimpleNamespace(send_action=pending_send)))
    await asyncio.wait_for(sending.wait(), 2)
    tick.cancel()
    with pytest.raises(asyncio.CancelledError):
        await tick
    assert not monitor.committed
    monitor.polling.clear()

    # 轮询阻塞在工作线程里时取消整个定时任务：取消向外传播，不会继续投递。
    gate              = threading.Event()
    monitor.poll_gate = gate
    context = SimpleNamespace(send_action=AsyncMock(return_value=True))
    task = asyncio.create_task(run_tick(context))
    assert await asyncio.to_thread(monitor.polling.wait, 10)
    task.cancel()
    gate.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    context.send_action.assert_not_awaited()
    assert not mc_main._schedule_lock.locked()  # noqa: SLF001


def test_token_bucket_refill_take_and_refund_are_bounded() -> None:
    bucket = mc_main._EventTokenBucket(tokens=2.5, updated_at=10.0)
    assert bucket.take(10, now=12.0) == 3
    assert bucket.tokens == pytest.approx(0.5)
    bucket.refund(100)
    assert bucket.tokens == mc_main.MC_EVENT_BUCKET_CAPACITY
    assert bucket.take(-1, now=12.0) == 0


@pytest.mark.parametrize(
    "event, marker",
    [
        (PlayerEvent(PlayerEventType.CHAT, "A", "hi"), "[MC] A: hi"),
        (PlayerEvent(PlayerEventType.JOIN, "A"), "加入了游戏"),
        (PlayerEvent(PlayerEventType.LEAVE, "A"), "离开了游戏"),
        (PlayerEvent(PlayerEventType.DEATH, "A", "fell"), "💀 A fell"),
        (PlayerEvent(PlayerEventType.ADVANCEMENT, "A", "Stone Age"), "获得成就"),
    ],
)
def test_event_formatting_covers_every_event_type(event: PlayerEvent, marker: str) -> None:
    assert marker in mc_main._format_event_message(event)
