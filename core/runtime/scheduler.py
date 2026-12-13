"""定时任务的启动注册与关闭。"""

import asyncio
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import wraps
from typing import Any

from apscheduler.jobstores.base import JobLookupError
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger

from core.shared.constants import DEFAULT_CONFIG_TIMEZONE

# 停机时等正在跑的任务退出的期限。
_SHUTDOWN_TIMEOUT_SECONDS = 5.0


@dataclass(frozen=True, slots=True)
class ScheduledJobSpec:
    """插件清单中的 Cron 任务。"""

    job_id     : str
    func       : Callable[..., Awaitable[Any]]
    cron       : Mapping[str, Any]
    description: str | None = None


class SchedulerManager:
    def __init__(self, timezone: str = DEFAULT_CONFIG_TIMEZONE) -> None:
        self.timezone                           = timezone
        self.scheduler: AsyncIOScheduler | None = None
        self._jobs: set[asyncio.Task[Any]]      = set()

    def ensure_started(self) -> AsyncIOScheduler:
        if self.scheduler is None:
            scheduler = AsyncIOScheduler(timezone=self.timezone)
            scheduler.start()
            self.scheduler = scheduler
        return self.scheduler

    def _tracked(self, func: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        """登记正在跑的任务，停机时等它们退出。"""

        @wraps(func)
        async def run(*args: Any, **kwargs: Any) -> Any:
            task = asyncio.current_task()
            assert task is not None
            self._jobs.add(task)
            try:
                return await func(*args, **kwargs)
            finally:
                self._jobs.discard(task)

        return run

    def shutdown(self) -> None:
        scheduler, self.scheduler = self.scheduler, None
        if scheduler is not None and scheduler.running:
            scheduler.shutdown()

    async def shutdown_async(self) -> None:
        """停调度器，并等正在跑的任务退出；超过期限还没退出的报错。"""

        self.shutdown()
        # APScheduler 在所属循环下一轮取消活跃作业。
        await asyncio.sleep(0)
        if self._jobs:
            await asyncio.wait(tuple(self._jobs), timeout=_SHUTDOWN_TIMEOUT_SECONDS)
        if self._jobs:
            raise RuntimeError("scheduled jobs are still running")

    def register_jobs(self, jobs: Iterable[ScheduledJobSpec]) -> None:
        """登记插件清单里的 Cron 任务。"""

        scheduler = self.ensure_started()
        for job in jobs:
            scheduler.add_job(
                self._tracked(job.func),
                trigger            = CronTrigger(**{"timezone": scheduler.timezone, **job.cron}),
                id                 = job.job_id,
                name               = job.description or job.job_id,
                coalesce           = True,
                max_instances      = 1,
                misfire_grace_time = 60,
            )

    def add_date_job(self, job_id: str, func: Callable[..., Awaitable[Any]], run_at: float) -> None:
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
