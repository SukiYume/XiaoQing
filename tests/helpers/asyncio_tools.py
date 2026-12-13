"""核心并发测试共享的异步控制工具。"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable, Coroutine
from typing import Any


def run_with_subprocess_loop(coroutine_factory: Callable[[], Coroutine[Any, Any, Any]]) -> None:
    """真实子进程需要 Proactor 循环；测试默认的 Selector 循环在 Windows 上不支持子进程。"""

    factory = asyncio.ProactorEventLoop if sys.platform == "win32" else asyncio.new_event_loop
    with asyncio.Runner(loop_factory=factory) as runner:
        runner.run(coroutine_factory())


async def wait_until(condition: Callable[[], bool], timeout: float = 5.0) -> None:
    """等待异步状态变更，用于缺少可等待事件的传输和任务接口。"""
    loop     = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not condition():
        if loop.time() >= deadline:
            raise AssertionError("condition was not reached in time")
        await asyncio.sleep(0.005)


class BlockingConcurrencyProbe:
    """在释放事件前阻塞调用，并记录观察到的最大并发数。"""

    def __init__(self, entered: asyncio.Event, release: asyncio.Event) -> None:
        self.entered        = entered
        self.release        = release
        self.active         = 0
        self.maximum_active = 0

    async def run(self, *_args: Any) -> list[Any]:
        self.active += 1
        self.maximum_active = max(self.maximum_active, self.active)
        self.entered.set()
        try:
            await self.release.wait()
        finally:
            self.active -= 1
        return []
