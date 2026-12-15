"""Codex 测试的合成上下文、假 Codex CLI 和管理器等待。"""

from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from plugins.codex import main as codex_main
from plugins.codex import manager as codex_manager_module
from plugins.codex.manager import CodexQueueManager
from tests.helpers.http import PNG_BYTES
from tests.helpers.plugin_manager_test_support import shipped_commands
from tests.helpers.settings_snapshot import plugin_test_context

# 假 Codex CLI：按 ``codex exec`` 的参数、stdin 提示、``--json`` 事件流和 ``-o`` 结果文件工作。
# CONTROL 换成测试的控制目录：每次执行先把参数、提示、续接和报告的 thread、提示里指定的产物目录记进
# calls/；任务行（提示第一行）带 block 时等 release 文件出现或进程被终止，60 秒没等到就以 97 退出；
# 最后按 reply.json 交回文字、退出码，给了图片名时把 image.png 存进产物目录。
FAKE_CODEX = """
import json, os, shutil, sys, time, uuid
control = CONTROL
args    = sys.argv[1:]
prompt  = sys.stdin.buffer.read().decode('utf-8')
resumed = args[args.index('resume') + 1] if 'resume' in args else None
thread  = resumed or 'thread-' + uuid.uuid4().hex[:8]
named   = [line.rsplit(': ', 1)[-1] for line in prompt.splitlines()]
folder  = next((path for path in named if os.path.isabs(path) and os.path.isdir(path)), None)
call    = {'args': args, 'prompt': prompt, 'resumed': resumed, 'thread': thread, 'artifact_dir': folder}
record  = os.path.join(control, 'calls', f'{time.time_ns()}-{os.getpid()}.json')
with open(record + '.tmp', 'w', encoding='utf-8') as file:
    json.dump(call, file)
os.replace(record + '.tmp', record)
deadline = time.monotonic() + 60
while 'block' in prompt.partition('\\n')[0] and not os.path.exists(os.path.join(control, 'release')):
    if time.monotonic() > deadline:
        sys.exit(97)
    time.sleep(0.02)
with open(os.path.join(control, 'reply.json'), encoding='utf-8') as file:
    reply = json.load(file)
if reply['image']:
    shutil.copyfile(os.path.join(control, 'image.png'), os.path.join(folder, reply['image']))
with open(args[args.index('-o') + 1], 'w', encoding='utf-8') as file:
    file.write(reply['text'])
print(json.dumps({'type': 'thread.started', 'thread_id': thread}), flush=True)
print(json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': reply['text']}}), flush=True)
sys.exit(reply['exit_code'])
"""


def valid_arxiv_summary(date: str, link: str, text: str = "summary") -> str:
    return (
        f"## {date}\n\n"
        f"1. [Example Paper Title]({link})\n\n"
        "   > Radio, Survey\n\n"
        f"   {text} 第一段。\n\n"
        f"   {text} 第二段。"
    )


def codex_context(tmp_path, **options):
    config = {
        "default_cwd"        : str(tmp_path / "default-cwd"),
        "allowed_cwd_roots"  : [str(tmp_path)],
        "max_parallel_jobs"  : 2,
        "job_timeout_seconds": 30,
        **options,
    }
    catalog = tuple(spec.catalog for spec in shipped_commands("codex", codex_main.handle))
    return plugin_test_context(
        tmp_path,
        "codex",
        config              = {"plugins": {"codex": config}},
        data_dir            = tmp_path / "plugin-data",
        get_command_catalog = lambda: catalog,
    )


def spawn_script_as_codex(monkeypatch: pytest.MonkeyPatch, script: str) -> list[Any]:
    """用一段 Python 脚本代替 Codex 程序，其余参数（``-o <文件>`` 等）照原样放进 ``sys.argv``。"""

    real_spawn          = asyncio.create_subprocess_exec
    launched: list[Any] = []

    async def spawn(*args: Any, **kwargs: Any) -> Any:
        process = await real_spawn(sys.executable, "-u", "-c", script, *args[1:], **kwargs)
        launched.append(process)
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    return launched


@dataclass(frozen=True)
class CodexCall:
    """假 Codex 的一次执行：收到的参数和提示、续接与报告的 thread、提示里指定的产物目录。"""

    args        : list[str]
    prompt      : str
    resumed     : str | None
    thread      : str
    artifact_dir: str | None

    @property
    def task(self) -> str:
        """提示的第一行；测试交给它的任务都只有一行。"""

        return self.prompt.partition("\n")[0]


class FakeCodex:
    """让 Codex 插件启动 ``FAKE_CODEX`` 子进程，测试经控制目录设定回复、放行等待的执行、读出每次执行。"""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, control: Path) -> None:
        self.control = control
        (control / "calls").mkdir(parents=True)
        (control / "image.png").write_bytes(PNG_BYTES)
        self.reply("done")
        self.launched = spawn_script_as_codex(
            monkeypatch, FAKE_CODEX.replace("CONTROL", repr(str(control)))
        )

    def reply(self, text: str, *, exit_code: int = 0, image: str | None = None) -> None:
        """之后交回结果的执行都用这段文字和退出码；给了 ``image`` 时还以这个名字存一张图进产物目录。"""

        settings = {"text": text, "exit_code": exit_code, "image": image}
        (self.control / "reply.json").write_text(json.dumps(settings), encoding="utf-8")

    def release(self) -> None:
        """放行正在等的执行；之后任务行带 block 的执行也不再等。"""

        (self.control / "release").touch()

    def calls(self) -> list[CodexCall]:
        """按开始先后列出每次执行。"""

        records = sorted((self.control / "calls").glob("*.json"))
        return [CodexCall(**json.loads(path.read_text(encoding="utf-8"))) for path in records]


async def wait_manager_idle(manager: CodexQueueManager) -> None:
    """等 manager 当前的 worker 都结束，不扩张生产 Manager 接口；15 秒没结束算卡住。"""

    async with asyncio.timeout(15):
        while True:
            async with manager.lock:
                tasks = [task for task in manager.workers.values() if not task.done()]
            if not tasks:
                return
            await asyncio.gather(*tasks, return_exceptions=True)


def reset_manager_singleton() -> None:
    """清掉 manager 的进程级单例并重建它的锁：每个测试在自己的事件循环里重新创建。"""

    codex_manager_module._MANAGER      = None
    codex_manager_module._MANAGER_LOCK = asyncio.Lock()
