"""定时任务的启动注册与关闭。"""

import asyncio
import inspect
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import wraps
from typing import Any

from apscheduler.jobstores.base import JobLookupError
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger

from core.shared.constants import DEFAULT_CONFIG_TIMEZONE
from core.shared.lifecycle import to_thread_owned


@dataclass(frozen=True, slots=True)
class ScheduledJobSpec:
    """插件清单中的 Cron 任务。"""

    job_id     : str
    func       : Callable[..., Any]
    cron       : Mapping[str, Any]
    description: str | None = None


class SchedulerManager:
    def __init__(self, timezone: str = DEFAULT_CONFIG_TIMEZONE) -> None:
        self.timezone                           = timezone
        self.scheduler: AsyncIOScheduler | None = None
        self._shutdown_timeout_seconds          = 5.0
        self._closing                           = False
        self._jobs: set[asyncio.Task[Any]]      = set()
        # 只有当前线程已有事件循环时才立即初始化，否则延迟到首次使用。
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        self.ensure_started()

    def ensure_started(self) -> AsyncIOScheduler:
        if self._closing:
            raise RuntimeError("scheduler shutdown is incomplete")
        if self.scheduler is None:
            scheduler = AsyncIOScheduler(timezone=self.timezone)
            try:
                scheduler.start()
            finally:
                # 部分启动也必须保留实例，供应用启动回滚回收。
                if scheduler.running:
                    self.scheduler = scheduler

        if self.scheduler is None:
            raise RuntimeError("scheduler failed to start")
        return self.scheduler

    def _tracked(self, func: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(func)
        async def run(*args: Any, **kwargs: Any) -> Any:
            task = asyncio.current_task()
            if self._closing or task is None:
                return None
            self._jobs.add(task)
            try:
                if inspect.iscoroutinefunction(func):
                    return await func(*args, **kwargs)
                return await to_thread_owned(func, *args, **kwargs)
            finally:
                self._jobs.discard(task)

        return run

    def _begin_shutdown(self, wait: bool) -> None:
        if self.scheduler is not None and not self._closing:
            if self.scheduler.running:
                self.scheduler.shutdown(wait=wait)
            self._closing = True

    async def shutdown_async(self, *, wait: bool = True) -> None:
        self._begin_shutdown(wait)
        # APScheduler 在所属循环下一轮执行 shutdown 并取消活跃作业。
        await asyncio.sleep(0)
        if self._jobs:
            await asyncio.wait(tuple(self._jobs), timeout=self._shutdown_timeout_seconds)
        self.shutdown(wait=wait)

    def shutdown(self, *, wait: bool = True) -> None:
        self._begin_shutdown(wait)
        if self._jobs:
            raise RuntimeError("scheduled jobs are still running")
        self.scheduler = None
        self._closing  = False

    def register_jobs(self, jobs: Iterable[ScheduledJobSpec]) -> None:
        """启动时登记清单任务。失败只撤掉本次成功登记的任务，保留已有日程。"""
        scheduler          = self.ensure_started()
        created: list[str] = []
        try:
            for job in jobs:
                cron = {"timezone": scheduler.timezone, **job.cron}
                scheduler.add_job(
                    self._tracked(job.func),
                    trigger            = CronTrigger(**cron),
                    id                 = job.job_id,
                    name               = job.description or job.job_id,
                    coalesce           = True,
                    max_instances      = 1,
                    misfire_grace_time = 60,
                )
                created.append(job.job_id)
        except BaseException:
            for job_id in created:
                scheduler.remove_job(job_id)
            raise

    def add_date_job(self, job_id: str, func: Callable[..., Any], run_at: float) -> None:
        """在 Unix 秒 ``run_at`` 跑一次的任务；同 ID 的旧任务被替换，时刻已过时立刻跑。"""

        scheduler = self.ensure_started()
        trigger = DateTrigger(run_date=datetime.fromtimestamp(run_at, UTC))
        scheduler.add_job(
            self._tracked(func),
            trigger            = trigger,
            id                 = job_id,
            misfire_grace_time = None,
            name               = job_id,
            replace_existing   = True,
        )

    def remove_job(self, job_id: str) -> None:
        if not self.scheduler:
            return
        try:
            self.scheduler.remove_job(job_id)
        except JobLookupError:
            return
