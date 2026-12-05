"""定时任务执行、替换和关闭重试。"""

from datetime import datetime, timedelta

import pytest
import pytest_asyncio
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from core.scheduler import (
    ScheduledJobSpec,
    SchedulerManager,
)
from tests.helpers.asyncio_tools import wait_until


@pytest_asyncio.fixture
async def scheduler():
    """创建 SchedulerManager 实例"""
    manager = SchedulerManager()
    yield manager
    # 清理
    await manager.shutdown_async()


def _fire_now(manager: SchedulerManager, job_id: str) -> None:
    """把任务的下次运行时间改成现在并唤醒调度器，立即触发一次。"""

    scheduler = manager.scheduler
    assert scheduler is not None
    job = scheduler.get_job(job_id)
    assert job is not None
    job.modify(next_run_time=datetime.now(scheduler.timezone))
    scheduler.wakeup()


class TestSchedulerManagerInit:
    """SchedulerManager 初始化测试"""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("kwargs", "expected"),
        [
            pytest.param({}, "Asia/Shanghai", id="default"),
            pytest.param({"timezone": "UTC"}, "UTC", id="custom"),
        ],
    )
    async def test_initialization_timezone(self, kwargs, expected):
        """默认时区为 Asia/Shanghai，也可以自定义"""
        manager = SchedulerManager(**kwargs)
        assert manager.scheduler.running
        assert str(manager.scheduler.timezone) == expected
        await manager.shutdown_async()

    @pytest.mark.asyncio
    async def test_ensure_started_is_idempotent(self, monkeypatch):
        """重复 ensure_started 只启动一个调度器"""
        starts         = []
        original_start = AsyncIOScheduler.start

        def counting_start(scheduler, *args, **kwargs):
            starts.append(scheduler)
            return original_start(scheduler, *args, **kwargs)

        manager = SchedulerManager()
        manager.shutdown()
        monkeypatch.setattr(AsyncIOScheduler, "start", counting_start)

        for _ in range(10):
            manager.ensure_started()

        assert starts == [manager.scheduler]
        assert manager.scheduler.running is True
        manager.shutdown()

    @pytest.mark.asyncio
    async def test_shutdown_resets_scheduler_and_allows_lazy_restart(self):
        manager = SchedulerManager()
        first   = manager.scheduler

        manager.shutdown()

        assert manager.scheduler is None

        manager.ensure_started()
        assert manager.scheduler is not None
        assert manager.scheduler is not first
        assert manager.scheduler.running is True
        manager.shutdown()

    @pytest.mark.asyncio
    async def test_shutdown_failure_retains_scheduler_for_retry(self, monkeypatch):
        manager   = SchedulerManager()
        scheduler = manager.scheduler
        assert scheduler is not None
        # 私有排空不可用时走 APScheduler 公开 shutdown。
        original_shutdown = AsyncIOScheduler.shutdown
        calls             = 0

        def fail_once(instance, *args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("stop failed")
            return original_shutdown(instance, *args, **kwargs)

        monkeypatch.setattr(AsyncIOScheduler, "shutdown", fail_once)

        with pytest.raises(RuntimeError, match="stop failed"):
            manager.shutdown()

        assert manager.scheduler is scheduler
        assert scheduler.running is True

        await manager.shutdown_async()
        assert manager.scheduler is None
        assert scheduler.running is False
        assert calls == 2

    @pytest.mark.asyncio
    async def test_constructor_does_not_swallow_scheduler_start_failure(self, monkeypatch):
        def failing_start(instance, *args, **kwargs):
            raise RuntimeError("executor start failed")

        monkeypatch.setattr(AsyncIOScheduler, "start", failing_start)

        with pytest.raises(RuntimeError, match="executor start failed"):
            SchedulerManager()

    @pytest.mark.asyncio
    async def test_partially_started_scheduler_is_retained_for_cleanup(self, monkeypatch):
        manager = SchedulerManager()
        manager.shutdown()
        original_start = AsyncIOScheduler.start

        def fail_after_start(instance, *args, **kwargs):
            original_start(instance, *args, **kwargs)
            raise RuntimeError("partial start")

        monkeypatch.setattr(AsyncIOScheduler, "start", fail_after_start)

        with pytest.raises(RuntimeError, match="partial start"):
            manager.ensure_started()

        candidate = manager.scheduler
        assert candidate is not None
        assert candidate.running is True
        await manager.shutdown_async()
        assert candidate.running is False
        assert manager.scheduler is None


class TestRemoveJob:
    """remove_job 方法测试"""

    @pytest.mark.asyncio
    async def test_remove_existing_job(self, scheduler: SchedulerManager):
        """测试移除已存在的任务"""

        def dummy():
            pass

        scheduler.register_jobs([ScheduledJobSpec("to_remove", dummy, {"second": "*/1"})])
        assert any(job.id == "to_remove" for job in scheduler.scheduler.get_jobs())

        scheduler.remove_job("to_remove")
        scheduler.remove_job("to_remove")
        assert scheduler.scheduler.get_job("to_remove") is None


class TestJobExecution:
    """任务执行测试"""

    @pytest.mark.asyncio
    async def test_multiple_jobs_execute(self, scheduler: SchedulerManager):
        """测试多个任务执行"""
        results = {"a": 0, "b": 0}

        def job_a():
            results["a"] += 1

        def job_b():
            results["b"] += 1

        scheduler.register_jobs([ScheduledJobSpec("job_a", job_a, {"second": "*/1"})])
        scheduler.register_jobs([ScheduledJobSpec("job_b", job_b, {"second": "*/2"})])

        # 直接触发两个任务，不等 cron 到点
        fired_at = datetime.now(scheduler.scheduler.timezone)
        _fire_now(scheduler, "job_a")
        _fire_now(scheduler, "job_b")
        await wait_until(lambda: results["a"] >= 1 and results["b"] >= 1)
        # 执行后任务仍按 cron 留在调度器里，可以再次触发
        _fire_now(scheduler, "job_a")
        await wait_until(lambda: results["a"] >= 2)

        assert results["a"] >= 2
        assert results["b"] >= 1
        # 执行后按各自的 cron 节奏排下一次：a 每秒一次，b 每两秒一次
        next_a = scheduler.scheduler.get_job("job_a").next_run_time
        next_b = scheduler.scheduler.get_job("job_b").next_run_time
        assert fired_at < next_a <= fired_at + timedelta(seconds=2)
        assert fired_at < next_b <= fired_at + timedelta(seconds=3)
