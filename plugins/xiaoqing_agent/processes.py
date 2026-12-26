"""一个任务的后台进程：启动、把输出写进日志、整棵进程树回收。

``process`` 工具（``tools.py``）启动、查看和停止它们；任务结束时 ``runtime`` 调用 ``ProcessTable.stop_all``，
后台进程不会比启动它的任务活得更久。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import BinaryIO

from core.shared.lifecycle import await_owned
from core.shared.process_tree import ProcessTree, start_process

# 一个任务最多同时运行这么多个后台进程。
MAX_RUNNING = 4
# 一个后台进程的日志最多这么多字节，写满就终止整棵进程树：失控的输出不会占满磁盘。
MAX_LOG_BYTES = 8 * 1024 * 1024
# 命令退出后最多等这么多秒，让管道里剩下的输出写完日志；这时进程树已经终止，正常会立即读到头。
_DRAIN_SECONDS = 5.0


class BackgroundProcess:
    """一个后台进程：合并后的 stdout 和 stderr 原样写进 ``log``，``output`` 是已经打开的这份日志。

    命令一退出，它留下的整棵进程树随即终止：``running`` 为假时，树里已经没有进程在跑。
    """

    def __init__(self, proc_id: str, tree: ProcessTree, log: Path, output: BinaryIO) -> None:
        self.proc_id              = proc_id
        self.log                  = log
        self.failure              = ""  # 日志记不下去的原因，整棵进程树因此被终止
        self.stopped              = False  # 还在运行时被停止，不是自己退出的
        self._tree                = tree
        self._started             = time.monotonic()
        self._ended: float | None = None
        self._recorder            = asyncio.create_task(self._record(output))
        self._watcher             = asyncio.create_task(self._watch())

    @property
    def pid(self) -> int:
        return self._tree.process.pid

    @property
    def exit_code(self) -> int | None:
        return self._tree.process.returncode

    @property
    def running(self) -> bool:
        return self._ended is None

    @property
    def elapsed(self) -> float:
        return (time.monotonic() if self._ended is None else self._ended) - self._started

    async def _record(self, output: BinaryIO) -> None:
        """输出读到一块写一块，直到读到头；日志写满或写不进去时终止进程树，余下的读出来丢掉，管道才能关闭。"""

        pipe = self._tree.process.stdout
        assert pipe is not None
        room = MAX_LOG_BYTES
        try:
            with output:
                while not self.failure and (chunk := await pipe.read(65536)):
                    output.write(chunk[:room])
                    output.flush()
                    if len(chunk) > room:
                        self.failure = "日志到了大小上限"
                    room -= len(chunk)
        except OSError as exc:
            self.failure = f"日志写入失败：{exc}"
        if self.failure:
            self._tree.kill()
            while await pipe.read(65536):
                pass

    async def _watch(self) -> None:
        await self._tree.wait_exit()
        self._tree.kill()
        self._ended = time.monotonic()

    async def wait(self, seconds: float) -> None:
        """最多等 ``seconds`` 秒，命令一退出就返回。"""

        await asyncio.wait({self._watcher}, timeout=seconds)
        if not self.running:
            await asyncio.wait({self._recorder}, timeout=_DRAIN_SECONDS)

    async def stop(self) -> None:
        """终止整棵进程树，等命令退出、日志写完并关闭。"""

        self.stopped = self.stopped or self.running
        await self._tree.terminate()
        tasks = (self._recorder, self._watcher)
        await asyncio.wait(tasks, timeout=_DRAIN_SECONDS)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


class ProcessTable:
    """一个任务启动过的后台进程，按启动顺序；停止和退出的也留着，供查看状态。"""

    def __init__(self) -> None:
        self.by_id: dict[str, BackgroundProcess] = {}

    async def start(
        self, task_id: str, argv: Sequence[str], *, cwd: Path, env: Mapping[str, str], log_dir: Path
    ) -> BackgroundProcess:
        """启动一个后台进程并登记；中途取消时也先登记好，``stop_all`` 一定收得到它。

        日志先打开再启动命令，打不开时抛出 ``OSError``，什么都不启动。
        """

        proc_id = f"{task_id}-{len(self.by_id) + 1:02d}"
        log     = log_dir / f"{proc_id}.log"
        await asyncio.to_thread(log_dir.mkdir, parents=True, exist_ok=True)

        async def launch() -> BackgroundProcess:
            output = log.open("wb")
            try:
                tree = await start_process(argv, cwd=cwd, env=env, merge_stderr=True)
            except BaseException:
                output.close()
                raise
            self.by_id[proc_id] = BackgroundProcess(proc_id, tree, log, output)
            return self.by_id[proc_id]

        return await await_owned(launch())

    async def stop_all(self) -> None:
        """回收全部后台进程树；可以重复调用。"""

        await asyncio.gather(*(process.stop() for process in self.by_id.values()))
