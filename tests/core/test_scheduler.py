"""定时任务登记、执行和关闭。"""

from datetime import datetime, timedelta

import pytest

from core.runtime.scheduler import ScheduledJobSpec, SchedulerManager
from tests.helpers.asyncio_tools import wait_until


@pytest.fixture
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


class TestSchedulerManagerLifecycle:
    """SchedulerManager 启停测试"""

    @pytest.mark.parametrize(
        ("kwargs", "expected"),
        [
            pytest.param({}, "Asia/Shanghai", id="default"),
            pytest.param({"timezone": "UTC"}, "UTC", id="custom"),
        ],
    )
    async def test_timezone_and_shutdown(self, kwargs, expected):
        """默认时区为 Asia/Shanghai，也可以自定义；重复 ensure_started 返回同一个调度器"""
        manager   = SchedulerManager(**kwargs)
        scheduler = manager.ensure_started()
        assert manager.ensure_started() is scheduler
        assert scheduler.running
        assert str(scheduler.timezone) == expected

        await manager.shutdown_async()

        assert manager.scheduler is None
        assert not scheduler.running


class TestRemoveJob:
    """remove_job 方法测试"""

    async def test_remove_existing_job(self, scheduler: SchedulerManager):

        async def dummy():
            pass

        scheduler.register_jobs([ScheduledJobSpec("to_remove", dummy, {"second": "*/1"})])
        assert any(job.id == "to_remove" for job in scheduler.scheduler.get_jobs())

        scheduler.remove_job("to_remove")
        scheduler.remove_job("to_remove")
        assert scheduler.scheduler.get_job("to_remove") is None


class TestJobExecution:
    """任务执行测试"""

    async def test_multiple_jobs_execute(self, scheduler: SchedulerManager):
        results = {"a": 0, "b": 0}

        async def job_a():
            results["a"] += 1

        async def job_b():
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
