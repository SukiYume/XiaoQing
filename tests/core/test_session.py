"""会话数据、空闲超时与跨任务事务。"""

from __future__ import annotations

import asyncio
from unittest.mock import Mock

import pytest

from core.sdk.session import SessionManager
from core.shared.lifecycle import AsyncKeyedLockPool


@pytest.fixture
def session_manager() -> SessionManager:
    """创建会话管理器"""
    return SessionManager(default_timeout=300.0)


@pytest.fixture
def session_clock(monkeypatch):
    clock                   = Mock()
    clock.time.return_value = 100.0
    monkeypatch.setattr("core.sdk.session.time", clock)
    return clock.time


class TestSessionManager:
    """SessionManager 类测试"""

    async def test_session_isolation_by_group(self, session_manager: SessionManager):
        # 用户在群 A 的会话
        await session_manager.create(
            user_id=12345, group_id=100, plugin_name="game_a", initial_data={"score": 10}
        )

        # 同一用户在群 B 的会话
        await session_manager.create(
            user_id=12345, group_id=200, plugin_name="game_b", initial_data={"score": 20}
        )

        # 验证隔离
        retrieved_a = await session_manager.get(12345, 100)
        retrieved_b = await session_manager.get(12345, 200)

        assert retrieved_a.get("score") == 10
        assert retrieved_b.get("score") == 20
        assert retrieved_a.plugin_name == "game_a"
        assert retrieved_b.plugin_name == "game_b"
        await session_manager.create(12345, None, "private_game")
        assert (await session_manager.get(12345, None)).plugin_name == "private_game"
        assert (await session_manager.get(12345, 100)).plugin_name == "game_a"

    async def test_cleanup_expired(self, session_manager: SessionManager, session_clock):

        # 创建一个即将过期的会话
        await session_manager.create(user_id=1, group_id=None, plugin_name="test", timeout=0.01)

        # 创建一个不会过期的会话
        await session_manager.create(user_id=2, group_id=None, plugin_name="test", timeout=300.0)

        # 等待第一个过期
        session_clock.return_value += 1

        # 清理
        cleaned = await session_manager.cleanup_expired()
        assert cleaned == 1

        # 验证
        assert await session_manager.get(1, None) is None
        assert await session_manager.get(2, None) is not None


class TestSessionTimeout:
    """测试会话超时机制"""

    async def test_only_get_renews_idle_timeout(self, session_clock):
        manager = SessionManager(default_timeout=10)
        created = await manager.create(1, None, "test")
        session_clock.return_value += 8
        assert await manager.exists(1, None)
        assert (await manager.peek(1, None)).updated_at == created.updated_at
        refreshed = await manager.get(1, None)
        assert refreshed.updated_at == session_clock.return_value
        assert refreshed.version == created.version
        refreshed.updated_at = 0
        refreshed.version    = 5
        session_clock.return_value += 8
        stored = await manager.peek(1, None)
        assert stored.updated_at != refreshed.updated_at
        assert stored.version == created.version
        session_clock.return_value += 3
        assert await manager.get(1, None) is None

    async def test_update_keeps_different_session_keys_parallel(self):
        manager = SessionManager()
        await manager.create(1, 1, "test")
        await manager.create(2, 2, "test")
        both_entered = asyncio.Event()
        release      = asyncio.Event()
        active       = 0
        max_active   = 0

        async def slow_update(_session):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            if active == 2:
                both_entered.set()
            await release.wait()
            active -= 1

        first  = asyncio.create_task(manager.update(1, 1, slow_update))
        second = asyncio.create_task(manager.update(2, 2, slow_update))
        await both_entered.wait()
        assert max_active == 2
        release.set()
        await asyncio.gather(first, second)

    async def test_cleanup_waits_for_active_transaction_then_keeps_refreshed_session(
        self, session_clock
    ):
        manager = SessionManager(default_timeout=0.01)
        await manager.create(1, 1, "test")
        entered = asyncio.Event()
        release = asyncio.Event()

        async def slow_update(_session):
            entered.set()
            await release.wait()

        update_task = asyncio.create_task(manager.update(1, 1, slow_update))
        await entered.wait()
        session_clock.return_value += 1
        cleanup_task = asyncio.create_task(manager.cleanup_expired())
        await asyncio.sleep(0)
        assert not cleanup_task.done()

        release.set()
        await update_task
        assert await cleanup_task == 0
        assert await manager.exists(1, 1) is True

    async def test_update_allows_handler_to_end_its_own_session(self):
        manager = SessionManager()
        await manager.create(1, 1, "test")

        async def end_session(_session):
            return await manager.delete(1, 1)

        assert await manager.update(1, 1, end_session) is True
        assert await manager.exists(1, 1) is False


class TestSessionTransactions:
    """隔离的会话快照，以及真正的更新事务（提交、回滚、取消、重入）。"""

    async def test_create_and_get_return_detached_snapshots(self):
        manager = SessionManager()
        initial = {"nested": {"values": [1]}}

        created = await manager.create(1, None, "test", initial)
        initial["nested"]["values"].append(2)
        created.data["nested"]["values"].append(3)

        first = await manager.get(1, None)
        assert first is not None
        assert first.data == {"nested": {"values": [1]}}
        first.data["nested"]["values"].append(4)

        second = await manager.peek(1, None)
        assert second is not None
        assert second.data == {"nested": {"values": [1]}}
        assert second.session_id == created.session_id

        all_sessions = await manager.get_all_sessions("test")
        all_sessions[0].data["nested"]["values"].append(5)
        assert (await manager.peek(1, None)).data == {"nested": {"values": [1]}}

    async def test_exception_and_base_exception_roll_back_value_and_metadata(self):
        class StopTransaction(BaseException):
            pass

        manager = SessionManager()
        await manager.create(1, 2, "test", {"value": 1})
        original = await manager.peek(1, 2)
        assert original is not None

        async def fail_with_exception(session):
            session.set("value", 2)
            session.state = "changed"
            raise ValueError("rollback")

        with pytest.raises(ValueError, match="rollback"):
            await manager.update(1, 2, fail_with_exception)
        assert await manager.peek(1, 2) == original

        async def fail_with_base_exception(session):
            session.clear()
            raise StopTransaction

        with pytest.raises(StopTransaction):
            await manager.update(1, 2, fail_with_base_exception)
        assert await manager.peek(1, 2) == original

    async def test_swallowed_callback_cancellation_still_rolls_back_and_propagates(self):
        manager = SessionManager()
        await manager.create(1, 2, "test", {"value": 1})
        original = await manager.peek(1, 2)
        entered  = asyncio.Event()
        blocker  = asyncio.Event()

        async def swallow_cancel(session):
            session.set("value", 2)
            entered.set()
            try:
                await blocker.wait()
            except asyncio.CancelledError:
                session.set("value", 3)
                return "must-not-commit"

        task = asyncio.create_task(manager.update(1, 2, swallow_cancel))
        await entered.wait()
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=1)
        assert await manager.peek(1, 2) == original

    async def test_success_commits_once_and_detaches_retained_callback_reference(self):
        manager = SessionManager()
        await manager.create(1, 2, "test", {"nested": {"values": []}})
        original = await manager.peek(1, 2)
        assert original is not None
        retained = []

        async def mutate(session):
            retained.append(session)
            session.state = "paused"
            session.set("first", True)
            session.set("second", True)
            session.data["nested"]["values"].append("committed")
            session.version     = 9999
            session.user_id     = 999
            session.group_id    = 999
            session.plugin_name = "forged-plugin"
            session.session_id  = "forged"
            return "ok"

        assert await manager.update(1, 2, mutate) == "ok"
        committed = await manager.peek(1, 2)
        assert committed is not None and committed.state == "paused"
        assert committed.version == original.version + 1
        # Windows 时钟可能在一次事务内落在同一刻度；版本递增才是提交顺序。
        assert committed.updated_at >= original.updated_at
        assert committed.created_at == original.created_at
        assert committed.user_id == "1"
        assert committed.group_id == "2"
        assert committed.plugin_name == "test"
        assert committed.session_id == original.session_id

        retained[0].data["nested"]["values"].append("late mutation")
        assert (await manager.peek(1, 2)).data["nested"]["values"] == ["committed"]

    async def test_custom_copy_hooks_cannot_bypass_snapshot_or_rollback_isolation(self):
        class Sticky:
            def __init__(self):
                self.value = 1

            def __deepcopy__(self, _memo):
                return self

        manager = SessionManager()
        with pytest.raises(TypeError, match="session data values"):
            await manager.create(1, 2, "test", {"sticky": Sticky()})
        assert await manager.peek(1, 2) is None

        await manager.create(1, 2, "test", {"value": 1})
        original = await manager.peek(1, 2)

        def inject_custom_value(session):
            session.data["sticky"] = Sticky()

        with pytest.raises(TypeError, match="session data values"):
            await manager.update(1, 2, inject_custom_value)
        assert await manager.peek(1, 2) == original

    async def test_same_task_reentrant_operations_use_staged_view(self):
        manager          = SessionManager()
        original_created = await manager.create(1, 2, "old", {"value": 1})
        staged_ids       = []

        async def replace(session):
            session.data["value"] = 2
            visible               = await manager.get(1, 2)
            assert visible is not None and visible.data["value"] == 2
            visible.data["value"] = 999
            assert (await manager.peek(1, 2)).data["value"] == 2
            assert await manager.exists(1, 2) is True

            assert await manager.delete(1, 2) is True
            assert await manager.delete(1, 2) is False
            assert await manager.get(1, 2) is None
            assert await manager.peek(1, 2) is None
            assert await manager.exists(1, 2) is False

            replacement = await manager.create("1", "2", " new ", {"value": 3})
            staged_ids.append(replacement.session_id)
            replacement.data["value"] = 999
            staged                    = await manager.get(1, 2)
            assert staged is not None
            assert staged.plugin_name == "new"
            assert staged.data["value"] == 3

        await manager.update(1, 2, replace)
        committed = await manager.peek(1, 2)
        assert committed is not None
        assert committed.data["value"] == 3
        assert committed.session_id == staged_ids[0]
        assert committed.session_id != original_created.session_id

    async def test_staged_delete_and_replace_roll_back_on_failure(self):
        manager = SessionManager()
        await manager.create(1, 2, "old", {"value": 1})
        original = await manager.peek(1, 2)

        async def delete_then_fail(_session):
            assert await manager.delete(1, 2) is True
            assert await manager.exists(1, 2) is False
            raise RuntimeError("after delete")

        with pytest.raises(RuntimeError, match="after delete"):
            await manager.update(1, 2, delete_then_fail)
        assert await manager.peek(1, 2) == original

        async def replace_then_fail(_session):
            assert await manager.delete(1, 2) is True
            replacement = await manager.create(1, 2, "new", {"value": 2})
            assert replacement.session_id != original.session_id
            raise RuntimeError("after replace")

        with pytest.raises(RuntimeError, match="after replace"):
            await manager.update(1, 2, replace_then_fail)
        assert await manager.peek(1, 2) == original

    async def test_staged_delete_rolls_back_on_swallowed_cancellation(self):
        manager = SessionManager()
        await manager.create(1, 2, "test", {"value": 1})
        original = await manager.peek(1, 2)
        entered  = asyncio.Event()

        async def delete_then_swallow(_session):
            await manager.delete(1, 2)
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return "swallowed"

        task = asyncio.create_task(manager.update(1, 2, delete_then_swallow))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=1)
        assert await manager.peek(1, 2) == original

    async def test_cross_key_callbacks_fail_fast_instead_of_deadlocking(self):
        manager = SessionManager()
        await manager.create(1, 10, "test", {"value": "first"})
        await manager.create(2, 20, "test", {"value": "second"})
        originals     = (await manager.peek(1, 10), await manager.peek(2, 20))
        both_entered  = asyncio.Event()
        entered_count = 0

        async def cross_update(_session, target_user, target_group):
            nonlocal entered_count
            entered_count += 1
            if entered_count == 2:
                both_entered.set()
            await both_entered.wait()
            await manager.update(
                target_user, target_group, lambda target: target.set("cross", True)
            )

        tasks = (
            asyncio.create_task(
                manager.update(1, 10, lambda session: cross_update(session, 2, 20))
            ),
            asyncio.create_task(
                manager.update(2, 20, lambda session: cross_update(session, 1, 10))
            ),
        )
        results = await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=1)

        assert all(isinstance(result, RuntimeError) for result in results)
        assert all("different session key" in str(result) for result in results)
        assert await manager.peek(1, 10) == originals[0]
        assert await manager.peek(2, 20) == originals[1]

    async def test_precreated_task_is_reclaimed_and_never_becomes_transaction_owner(self):
        manager = SessionManager()
        await manager.create(1, 2, "test", {"value": 1})
        original      = await manager.peek(1, 2)
        child_tasks   = []
        child_started = asyncio.Event()

        async def child():
            child_started.set()
            await asyncio.Event().wait()

        async def return_scheduled_task(session):
            session.data["value"] = 2
            task                  = asyncio.create_task(child())
            child_tasks.append(task)
            await child_started.wait()
            return task

        with pytest.raises(TypeError, match="scheduled Task or Future"):
            await manager.update(1, 2, return_scheduled_task)
        assert child_tasks[0].cancelled()
        assert await manager.peek(1, 2) == original

    async def test_pending_cancellation_before_sync_callback_cannot_commit(self):
        manager = SessionManager()
        await manager.create(1, 2, "test", {"value": 1})
        original = await manager.peek(1, 2)

        task = asyncio.current_task()
        assert task is not None
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await manager.update(1, 2, lambda session: session.set("value", 2))

        assert await manager.peek(1, 2) == original

    async def test_child_task_does_not_inherit_transaction_and_waits_for_commit(self):
        manager = SessionManager()
        await manager.create(1, 2, "test", {"value": 1})
        child_tasks = []

        async def transaction(session):
            session.data["value"] = 2
            child                 = asyncio.create_task(manager.peek(1, 2))
            child_tasks.append(child)
            await asyncio.sleep(0)
            assert child.done() is False

        await manager.update(1, 2, transaction)
        observed = await asyncio.wait_for(child_tasks[0], timeout=1)
        assert observed is not None
        assert observed.data["value"] == 2

    async def test_repeated_cancellation_cleans_registry_and_key_lock(self):
        manager = SessionManager()
        await manager.create(1, 2, "test", {"value": 1})
        entered        = asyncio.Event()
        cancelled_once = asyncio.Event()

        async def stubborn(session):
            session.data["value"] = 2
            entered.set()
            for _ in range(2):
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    cancelled_once.set()
            return "swallowed twice"

        task = asyncio.create_task(manager.update(1, 2, stubborn))
        await entered.wait()
        task.cancel()
        await cancelled_once.wait()
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=1)
        committed = await manager.peek(1, 2)
        assert committed is not None and committed.data["value"] == 1

    async def test_identity_is_normalized_and_invalid_identity_is_rejected(self):
        manager = SessionManager()
        created = await manager.create("123", "456", " plugin ")
        assert created.user_id == "123"
        assert created.group_id == "456"
        assert created.plugin_name == "plugin"

        with pytest.raises(TypeError):
            await manager.create(True, None, "test")
        with pytest.raises(ValueError):
            await manager.create("", None, "test")
        with pytest.raises(ValueError):
            await manager.create(1, None, "   ")


async def test_high_cardinality_keys_are_removed_after_use():
    pool = AsyncKeyedLockPool(max_keys=500)

    async def use(index: int) -> None:
        async with pool.hold(f"owner:{index}"):
            await asyncio.sleep(0)

    await asyncio.gather(*(use(index) for index in range(400)))
    assert pool.active_key_count == 0


async def test_same_key_is_strictly_serialized():
    pool   = AsyncKeyedLockPool()
    active = 0
    peak   = 0

    async def use() -> None:
        nonlocal active, peak
        async with pool.hold("same"):
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.001)
            active -= 1

    await asyncio.gather(*(use() for _ in range(20)))
    assert peak == 1
    assert pool.active_key_count == 0


async def test_cancelled_waiter_does_not_leak_key():
    pool    = AsyncKeyedLockPool()
    entered = asyncio.Event()
    release = asyncio.Event()

    async def owner() -> None:
        async with pool.hold("key"):
            entered.set()
            await release.wait()

    async def waiter() -> None:
        async with pool.hold("key"):
            pass

    owner_task = asyncio.create_task(owner())
    await entered.wait()
    waiter_task = asyncio.create_task(waiter())
    await asyncio.sleep(0)
    waiter_task.cancel()
    await asyncio.gather(waiter_task, return_exceptions=True)
    release.set()
    await owner_task
    assert pool.active_key_count == 0


async def test_key_length_and_pool_capacity_are_bounded():
    pool = AsyncKeyedLockPool(max_keys=1, max_key_length=4)
    with pytest.raises(ValueError):
        async with pool.hold("12345"):
            pass

    async with pool.hold("one"):
        with pytest.raises(RuntimeError, match="capacity"):
            async with pool.hold("two"):
                pass


async def test_same_task_can_reenter_without_releasing_to_waiter():
    pool           = AsyncKeyedLockPool()
    inner_entered  = asyncio.Event()
    release_outer  = asyncio.Event()
    waiter_entered = asyncio.Event()

    async def owner() -> None:
        async with pool.hold((1, None)):
            async with pool.hold((1, None)):
                inner_entered.set()
            await release_outer.wait()

    async def waiter() -> None:
        async with pool.hold((1, None)):
            waiter_entered.set()

    owner_task = asyncio.create_task(owner())
    await inner_entered.wait()
    waiter_task = asyncio.create_task(waiter())
    await asyncio.sleep(0)
    assert waiter_entered.is_set() is False

    release_outer.set()
    await asyncio.gather(owner_task, waiter_task)
    assert waiter_entered.is_set()
    assert pool.active_key_count == 0


async def test_unhashable_key_is_rejected_without_allocating_entry():
    pool = AsyncKeyedLockPool()

    with pytest.raises(ValueError, match="hashable"):
        async with pool.hold(["not", "hashable"]):  # type: ignore[arg-type]
            pass

    assert pool.active_key_count == 0
