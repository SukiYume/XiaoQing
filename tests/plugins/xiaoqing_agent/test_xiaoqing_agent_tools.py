"""agent 工具：真实执行 Python/Shell、文件读写、计划与进度、XiaoQing 命令、SSH 与 Codex。"""

from __future__ import annotations

import asyncio
import base64
import errno
import io
import os
import re
import shutil
import sys
import time
import urllib.request
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from core.sdk.delivery import CommandOutcome, DeliverySegments
from core.sdk.router import build_command_catalog_node
from core.shared.constants import MAX_MESSAGE_TEXT_LENGTH
from plugins.xiaoqing_agent.approvals import ApprovalStore, approval_requests, call_key
from plugins.xiaoqing_agent.config import AgentConfig
from plugins.xiaoqing_agent.schedules import schedule_tools
from plugins.xiaoqing_agent.shells import resolve_shell
from plugins.xiaoqing_agent.tasks import AgentTask, ChatRef, Unattended
from plugins.xiaoqing_agent.tools import (
    ToolEnv,
    ToolError,
    build_tools,
    decide_approval,
    execute_tool,
    settled_status,
)
from tests.helpers.asyncio_tools import run_with_subprocess_loop
from tests.helpers.http import PNG_BYTES
from tests.helpers.plugin_manager_test_support import load_production_catalog
from tests.helpers.xiaoqing_agent_test_support import (
    ADMIN_ID,
    FakeAI,
    ProcessTreeProbe,
    agent_context,
    ai_response,
    shell_python,
)


@pytest.mark.parametrize("stop", ["none", "error", "incomplete", "duplicate", "update"])
async def test_a_command_list_runs_in_order_and_stops_at_the_first_unfinished_write(tmp_path, stop):
    async def run(command, **_kwargs):
        if stop == "update":
            env.task.notes.append("乙先别记")
        state = stop if stop in {"error", "incomplete"} and command.endswith("乙") else "completed"
        return DeliverySegments(
            [{"type": "text", "data": {"text": f"{command}: {state}"}}],
            outcome=CommandOutcome(state, confirmation_command="/demo add 乙 --force"),
        )

    runner = AsyncMock(side_effect=run)
    env = _env(
        tmp_path,
        agent_context(tmp_path / "data", catalog=_declared_catalog(), command_runner=runner),
    )
    env.selected_plugins.add("demo")
    commands = [
        "/demo add 甲",
        "/demo add 甲" if stop == "duplicate" else "/demo add 乙",
        "/demo add 丙",
    ]
    result   = await execute_tool(build_tools(env), env, "xiaoqing_command", {"commands": commands})
    executed = [call.args[0] for call in runner.call_args_list]
    if stop == "none":
        assert executed == ["/demo add 甲", "/demo add 乙", "/demo add 丙"]
        assert result.state == "ok" and not result.halts_batch
    elif stop == "update":
        # 发起人中途补充要求：剩下的不执行，交给模型按新要求重新安排。
        assert executed == ["/demo add 甲"]
    else:
        assert executed == (
            ["/demo add 甲"] if stop == "duplicate" else ["/demo add 甲", "/demo add 乙"]
        )
        assert result.halts_batch
        # 插件给的确认命令写在回报里，发起人同意后由模型原样执行。
        assert ("/demo add 乙 --force" in result.content) == (stop == "incomplete")
    assert all(command in result.content for command in executed)
    if stop in {"incomplete", "error"}:
        await execute_tool(
            build_tools(env), env, "xiaoqing_command", {"commands": ["/demo add 丁"]}
        )
        assert settled_status(env, "done") == (
            "needs_user" if stop == "incomplete" else "unfinished"
        )
        if stop == "incomplete":
            await execute_tool(
                build_tools(env), env, "xiaoqing_command", {"commands": ["/demo add 乙 --force"]}
            )
            assert settled_status(env, "done") == "done"


async def test_corrected_write_settles_its_own_error(tmp_path):
    async def run(command, **_kwargs):
        bad = (
            "abc" in command
            or "cat:吃饭" in command
            or command == "/demo add 20"
            or command.endswith("乙")
        )
        text = "参数错误" if bad else "❌ 是这条记录的内容"
        return DeliverySegments(
            [{"type": "text", "data": {"text": text}}],
            outcome=CommandOutcome("error" if bad else "completed"),
        )

    env = _env(
        tmp_path, agent_context(tmp_path / "data", catalog=_declared_catalog(), command_runner=run)
    )
    env.selected_plugins.add("demo")
    tools = build_tools(env)
    first = await execute_tool(tools, env, "xiaoqing_command", {"commands": ["/demo add abc 午饭"]})
    assert first.state == "error" and first.command_outcome.state == "error"
    assert "retry_of=" in first.content
    assert settled_status(env, "done") == "unfinished"
    await execute_tool(tools, env, "xiaoqing_command", {"commands": ["/demo add 20 午饭"]})
    assert settled_status(env, "done") == "done"

    # 修改键值选项或补齐漏填参数时，无需 retry_of 也能自动关联同一写入目标。
    await execute_tool(tools, env, "xiaoqing_command", {"commands": ["/demo add 20 晚饭 cat:吃饭"]})
    assert settled_status(env, "done") == "unfinished"
    await execute_tool(tools, env, "xiaoqing_command", {"commands": ["/demo add 20 晚饭 cat:餐饮"]})
    assert settled_status(env, "done") == "done"
    await execute_tool(tools, env, "xiaoqing_command", {"commands": ["/demo add 20"]})
    assert settled_status(env, "done") == "unfinished"
    await execute_tool(tools, env, "xiaoqing_command", {"commands": ["/demo add 20 夜宵"]})
    assert settled_status(env, "done") == "done"

    # 批量写入中未完成独立目标乙，转去做丁时仍保持 unfinished；显式指明 retry_of 后结算。
    await execute_tool(
        tools, env, "xiaoqing_command", {"commands": ["/demo add 20 乙", "/demo add 20 丙"]}
    )
    await execute_tool(tools, env, "xiaoqing_command", {"commands": ["/demo add 20 丁"]})
    assert settled_status(env, "done") == "unfinished"
    await execute_tool(
        tools,
        env,
        "xiaoqing_command",
        {"commands": ["/demo add 20 乙方"], "retry_of": "/demo add 20 乙"},
    )
    assert settled_status(env, "done") == "done"


@pytest.mark.parametrize("failure", ["error", "cycle", "budget", "update"])
async def test_pagination_preserves_partial_results_and_stops_on_failure_or_update(
    tmp_path, failure
):
    env   = _env(tmp_path, agent_context(tmp_path / "data"))
    calls = []

    async def command(value, **_kwargs):
        calls.append(value)
        if len(calls) == 2:
            if failure == "update":
                env.task.notes.append("只需要第一项")
            if failure == "budget":
                env.deadline = time.monotonic()
        state        = "error" if failure == "error" and len(calls) == 2 else "completed"
        next_command = "/catalog" if failure == "cycle" else f"/catalog page {len(calls) + 1}"
        return DeliverySegments(
            [{"type": "text", "data": {"text": f"第{len(calls)}次：{state}"}}],
            outcome=CommandOutcome(state, next_command=next_command),
        )

    env.context.capabilities = replace(env.context.capabilities, command_runner=command)
    result = await execute_tool(
        build_tools(env), env, "xiaoqing_command", {"commands": ["/catalog"], "all_pages": True}
    )
    assert len(calls) <= 2 and result.final is None
    assert "第1次" in result.content
    if failure in {"cycle", "budget"}:
        assert result.state == "blocked"
    elif failure == "error":
        assert result.state == "error"


@pytest.mark.parametrize("kind", ["image", "audio"])
async def test_final_answer_attaches_command_files_without_copying_path(tmp_path, kind):
    runner = AsyncMock(
        return_value=[
            {"type": kind, "data": {"file": "base64://" + base64.b64encode(PNG_BYTES).decode()}}
        ]
    )
    env = _env(tmp_path, agent_context(tmp_path / "data", command_runner=runner))
    result = await execute_tool(build_tools(env), env, "xiaoqing_command", {"commands": ["/media"]})
    assert result.final is None
    result = await execute_tool(build_tools(env), env, "final_answer", {"text": "给你了"})
    assert result.final is not None and len(result.final.files) == 1
    assert Path(result.final.files[0]).read_bytes() == PNG_BYTES
    text_only = await execute_tool(
        build_tools(env), env, "final_answer", {"text": "只发文字", "files": []}
    )
    assert text_only.final.files == []


def _grant(env: ToolEnv, *commands: str) -> None:
    """只测执行的用例：命令所属的服务视为本轮已选用。"""
    for command in commands:
        token = command.lstrip("/").split(maxsplit=1)[0]
        root = next(
            root
            for root in env.context.get_command_catalog()
            if token in (root.name, *root.aliases)
        )
        env.selected_plugins.add(root.plugin)


async def test_denied_catalog_and_command_report_blocked_without_running(tmp_path):
    runner  = AsyncMock()
    context = agent_context(
        tmp_path / "data",
        catalog        = load_production_catalog().roots,
        command_runner = runner,
        is_admin       = False,
    )
    env   = _env(tmp_path, context)
    tools = build_tools(env)
    for query in ("ssh", "qingssh", "shell", "codex", "问答库"):
        result = await execute_tool(tools, env, "xiaoqing_commands", {"query": query})
        assert result.state == "blocked"
    denied = await execute_tool(tools, env, "xiaoqing_command", {"commands": ["/ssh list"]})
    assert denied.state == "blocked"
    runner.assert_not_awaited()


async def test_read_image_uses_vision_and_rejects_invalid_input(tmp_path):
    from PIL import Image

    ai = FakeAI([ai_response("截止日期：11月13日")])
    env = _env(tmp_path, agent_context(tmp_path / "data", ai=ai))
    path = env.workspace / "notice.png"
    Image.new("RGB", (4, 4)).save(path)
    result = await execute_tool(build_tools(env), env, "read_image", {"image": str(path)})
    assert "11月13日" in result.content
    route, messages, _ = ai.calls[0]
    assert route == "vision"
    assert messages[1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
    path.write_bytes(b"invalid image")
    result = await execute_tool(build_tools(env), env, "read_image", {"image": str(path)})
    assert result.state == "error" and len(ai.calls) == 1
    member = _env(
        tmp_path / "member", agent_context(tmp_path / "member-data", is_admin=False), admin=False
    )
    # 群友也有 read_image（图片可能任务中途才出现），但只能按编号打开，给本机路径不行。
    result = await execute_tool(build_tools(member), member, "read_image", {"image": str(path)})
    assert result.state == "error" and len(ai.calls) == 1


class _FakeChatHistory:
    def __init__(self, result: dict) -> None:
        self.result               = result
        self.payloads: list[dict] = []

    async def read(self, payload: dict) -> dict:
        self.payloads.append(payload)
        return self.result


async def test_image_refs_stay_bound_to_the_same_file_across_tasks(tmp_path):
    """办事会话保留前几轮的编号：下一轮同一编号绝不指向另一张图，旧编号要么照旧，要么提示重查。"""

    from PIL import Image

    first_image, second_image = tmp_path / "a.png", tmp_path / "b.png"
    Image.new("RGB", (4, 4), "red").save(first_image)
    Image.new("RGB", (4, 4), "blue").save(second_image)
    context = agent_context(tmp_path / "data", is_admin=False)
    first = _env(tmp_path / "t1", context, admin=False)
    old_ref = first.image_ref(first_image)

    # 下一轮是新任务：先登记了另一张图。
    second = _env(tmp_path / "t2", context, admin=False)
    new_ref = second.image_ref(second_image)
    assert new_ref != old_ref and second.images == {new_ref: second_image.resolve()}
    result = await execute_tool(build_tools(second), second, "read_image", {"image": old_ref})
    assert result.content.startswith("错误") and "chat_history" in result.content
    # 重新查到同一张图时编号不变。
    assert second.image_ref(first_image) == old_ref


def _env(
    tmp_path: Path,
    context: Any | None = None,
    *,
    config: AgentConfig | None = None,
    remaining: float           = 600.0,
    admin: bool                = True,
) -> ToolEnv:
    task = AgentTask("abc123", ChatRef(ADMIN_ID, None), "原话", "chat", admin=admin)
    workspace = tmp_path / "workspace"
    out_dir   = workspace / "out" / task.task_id
    out_dir.mkdir(parents=True)
    sent: list[tuple[str, list[str]]] = []

    async def send_progress(text: str, files: list[str]) -> bool:
        sent.append((text, files))
        return True

    send_progress.sent = sent  # type: ignore[attr-defined]
    return ToolEnv(
        context=context or agent_context(tmp_path / "data"),
        config=config or AgentConfig(enabled=True),
        task          = task,
        workspace     = workspace,
        out_dir       = out_dir,
        python        = sys.executable,
        shell         = resolve_shell(""),
        deadline      = time.monotonic() + remaining,
        send_progress = send_progress,
        approvals     = ApprovalStore(tmp_path / "approvals"),
    )


def test_python_tool_computes_and_reports_new_files(tmp_path):
    env   = _env(tmp_path)
    tools = build_tools(env)

    async def scenario() -> None:
        result = await execute_tool(
            tools,
            env,
            "run_python",
            {"code": "print(2 ** 100)\nopen('out/abc123/data.csv', 'w').write('a,b\\n1,2\\n')"},
        )
        assert "exit_code=0" in result.content
        assert str(2**100) in result.content
        assert "data.csv" in result.content
        script = env.workspace / ".xiaoqing" / "scripts" / "abc123-01.py"
        assert script.is_file()
        assert ".xiaoqing" not in result.content.split("新增或修改的文件:")[-1]

        failed = await execute_tool(tools, env, "run_python", {"code": "raise SystemExit('boom')"})
        assert "exit_code=1" in failed.content and "boom" in failed.content
        assert failed.state == "error"
        assert env.script_counter == 2

    run_with_subprocess_loop(scenario)


def test_python_tool_timeout_is_reported(tmp_path):
    env   = _env(tmp_path)
    tools = build_tools(env)

    async def scenario() -> None:
        result = await execute_tool(
            tools, env, "run_python", {"code": "import time\ntime.sleep(30)", "timeout_seconds": 1}
        )
        assert "超时" in result.content

    run_with_subprocess_loop(scenario)


def test_shell_tool_runs_in_the_workspace(tmp_path):
    env   = _env(tmp_path)
    tools = build_tools(env)
    (env.workspace / "marker.txt").write_text("hello", encoding="utf-8")

    async def scenario() -> None:
        listing = "Get-ChildItem -Name" if env.shell.label == "PowerShell" else "ls"
        result  = await execute_tool(tools, env, "run_shell", {"command": listing})
        assert "exit_code=0" in result.content
        assert "marker.txt" in result.content

    run_with_subprocess_loop(scenario)


def _saved_output(env: ToolEnv, content: str) -> Path:
    """回报里指给模型的完整输出文件。"""

    [saved] = (env.workspace / ".xiaoqing" / "outputs").glob("*.log")
    assert str(saved) in content
    return saved


@pytest.mark.parametrize("streams", [("stdout",), ("stderr",), ("stdout", "stderr")])
@pytest.mark.parametrize("name", ["run_python", "run_shell"])
def test_long_command_output_is_saved_whole_and_read_back_by_line(tmp_path, name, streams):
    """文件的行号和命令打印的一致；stdout 和 stderr 都有时，stderr 接在后面，中间隔一行标题。"""

    env = _env(tmp_path, config=AgentConfig(enabled=True, max_tool_output_chars=1000))
    tools  = build_tools(env)
    script = tmp_path / "noisy.py"
    first, last = streams[0], streams[-1]
    code = "import sys\n" + "".join(
        f"for n in range(1, 2001): print(f'{stream}-{{n}}', file=sys.{stream})\n"
        for stream in streams
    )
    script.write_text(code, encoding="utf-8")

    async def scenario() -> None:
        short = await execute_tool(tools, env, "run_python", {"code": "print('短')"})
        assert "短" in short.content
        assert not (env.workspace / ".xiaoqing" / "outputs").exists()

        args   = {"code": code} if name == "run_python" else {"command": shell_python(script)}
        result = await execute_tool(tools, env, name, args)
        assert "exit_code=0" in result.content and f"{first}-1000" not in result.content
        saved = _saved_output(env, result.content)
        lines = saved.read_text(encoding="utf-8").splitlines()
        total = 2000 if len(streams) == 1 else 4001
        assert len(lines) == total and f"{total} 行" in result.content
        assert lines[:2000] == [f"{first}-{n}" for n in range(1, 2001)]
        assert lines[-2000:] == [f"{last}-{n}" for n in range(1, 2001)]

        found = await execute_tool(
            tools, env, "read_file", {"path": str(saved), "start_line": 1000, "limit": 1}
        )
        assert found.content.startswith(f"1000: {first}-1000\n")

        # 存不下全文时，命令的结果照常回报，不指给模型不存在的文件。
        shutil.rmtree(saved.parent)
        saved.parent.write_text("占着这个名字", encoding="utf-8")
        unsaved = await execute_tool(tools, env, name, args)
        assert unsaved.state == "ok" and "exit_code=0" in unsaved.content
        assert f"{first}-2000" in unsaved.content and str(saved.parent) not in unsaved.content

    run_with_subprocess_loop(scenario)


@pytest.mark.parametrize("local", [True, False])
@pytest.mark.parametrize("name", ["ssh_run", "codex_run"])
async def test_long_remote_output_is_saved_only_for_tasks_that_can_read_it(tmp_path, name, local):
    """能读本机文件的任务拿到完整输出的路径；不能的只看到截断后的输出，也不留文件。"""

    output  = "\n".join(f"第 {n} 行" for n in range(1, 1001))
    context = agent_context(
        tmp_path / "data",
        is_admin = local,
        services = {
            "qingssh.agent_command": AsyncMock(return_value={"exit_code": 0, "output": output}),
            "codex.agent_task"     : AsyncMock(
                return_value={"status": "done", "exit_code": 0, "final_text": output}
            ),
        },
    )
    env = _env(tmp_path, context, config=AgentConfig(enabled=True, max_tool_output_chars=1000))
    args   = {"server": "lab", "command": "make"} if name == "ssh_run" else {"prompt": "修好它"}
    result = await execute_tool(build_tools(env), env, name, args)
    assert result.state == "ok" and "第 500 行" not in result.content
    if local:
        saved = _saved_output(env, result.content)
        assert saved.read_text(encoding="utf-8") == output and "1000 行" in result.content
    else:
        assert not (env.workspace / ".xiaoqing").exists()
        assert "read_file" not in result.content


def _run_and_reclaim(env: ToolEnv, scenario: Callable[[], Awaitable[None]]) -> None:
    """跑完一段用到后台进程的场景，成败都收回它启动的进程。"""

    async def guarded() -> None:
        try:
            await scenario()
        finally:
            await env.processes.stop_all()

    run_with_subprocess_loop(guarded)


async def _start(env: ToolEnv, command: str, **args: Any) -> str:
    """用 ``process`` 工具启动 ``command``，返回进程编号；日志在会话工作目录里。"""

    result = await execute_tool(
        build_tools(env), env, "process", {"action": "start", "command": command, **args}
    )
    assert result.state == "ok"
    logs  = re.escape(str(env.workspace / ".xiaoqing" / "procs"))
    found = re.search(logs + r"[\\/]([\w-]+)\.log", result.content)
    assert found is not None and result.content.count(found[1]) == 2
    return found[1]


async def _poll(env: ToolEnv, proc_id: str, wait_seconds: float = 0) -> str:
    args   = {"action": "poll", "id": proc_id, "wait_seconds": wait_seconds}
    result = await execute_tool(build_tools(env), env, "process", args)
    assert result.state == "ok"
    return result.content


async def _poll_until(env: ToolEnv, proc_id: str, pattern: str) -> re.Match[str]:
    """反复 ``poll``，直到输出里出现 ``pattern``。"""

    for _ in range(100):
        found = re.search(pattern, await _poll(env, proc_id))
        if found:
            return found
        await asyncio.sleep(0.1)
    raise AssertionError(f"后台进程的输出里一直没有 {pattern}")


def test_a_background_service_is_polled_used_and_stopped(tmp_path):
    env    = _env(tmp_path)
    script = tmp_path / "service.py"
    script.write_text(
        "import http.server\n"
        "server = http.server.HTTPServer(('127.0.0.1', 0), http.server.SimpleHTTPRequestHandler)\n"
        "print('port', server.server_port)\n"
        "server.serve_forever()\n",
        encoding="utf-8",
    )
    project = tmp_path / "project"
    project.mkdir()
    (project / "hello.txt").write_text("服务正常", encoding="utf-8")

    async def scenario() -> None:
        # 在外部目录里运行：日志仍在会话工作目录，外部目录里不多出任何东西。
        proc_id = await _start(env, shell_python(script), cwd=str(project))
        port = (await _poll_until(env, proc_id, r"port (\d+)"))[1]

        def fetch() -> str:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/hello.txt", timeout=10) as reply:
                return str(reply.read().decode())

        assert await asyncio.to_thread(fetch) == "服务正常"
        # 服务为这次请求写的访问日志（stderr）接着出现在同一份输出里。
        await _poll_until(env, proc_id, r"GET /hello\.txt")
        assert "running" in await _poll(env, proc_id)

        stop    = {"action": "stop", "id": proc_id}
        stopped = await execute_tool(build_tools(env), env, "process", stop)
        assert "running" not in stopped.content and "GET /hello.txt" in stopped.content
        with pytest.raises(OSError):
            await asyncio.to_thread(fetch)
        assert [path.name for path in project.iterdir()] == ["hello.txt"]

    _run_and_reclaim(env, scenario)


@pytest.mark.parametrize("unattended", [False, True])
def test_poll_waits_only_until_the_process_exits(tmp_path, unattended):
    """没人在场时也一样：免问过的 ``start`` 直接启动，查看和停止它不用再等发起人点头。"""

    script = tmp_path / "quick.py"
    script.write_text(
        "import time\nprint('开始')\ntime.sleep(1)\nprint('结束')\n", encoding="utf-8"
    )
    command = shell_python(script)
    if unattended:
        exempt = frozenset({call_key("process", {"action": "start", "command": command})})
        env = _scheduled_env(tmp_path, tmp_path / "data", unattended=_RUN, exempt=exempt)
    else:
        env = _env(tmp_path)

    async def scenario() -> None:
        proc_id = await _start(env, command)
        started = time.monotonic()
        report = await _poll(env, proc_id, wait_seconds=30)
        assert time.monotonic() - started < 15
        assert "exit_code=0" in report and "2 行" in report and "结束" in report
        stop = {"action": "stop", "id": proc_id}
        assert (await execute_tool(build_tools(env), env, "process", stop)).state == "ok"
        assert env.held == []

    _run_and_reclaim(env, scenario)


@pytest.mark.parametrize("exits", [False, True])
def test_the_whole_process_tree_ends_with_its_command(tmp_path, exits):
    """命令被 ``stop`` 停下，或者自己退出：它起的子孙进程都随之终止，自己退出时不用等 ``stop``。"""

    env     = _env(tmp_path)
    probe   = ProcessTreeProbe(tmp_path)
    command = probe.command
    if exits:
        launcher = tmp_path / "launcher.py"
        launcher.write_text(
            "import os, subprocess, sys, time\n"
            f"script = {str(probe.script)!r}\n"
            "quiet = subprocess.DEVNULL\n"
            "subprocess.Popen([sys.executable, script], stdin=quiet, stdout=quiet, stderr=quiet)\n"
            "while not all(os.path.exists(f'{script}.{name}') for name in ('parent', 'child')):\n"
            "    time.sleep(0.05)\n",
            encoding="utf-8",
        )
        command = shell_python(launcher)

    async def scenario() -> None:
        proc_id = await _start(env, command)
        await probe.started()
        if exits:
            assert "exit_code=0" in await _poll(env, proc_id, wait_seconds=30)
        else:
            assert not await probe.gone()
            stop = {"action": "stop", "id": proc_id}
            await execute_tool(build_tools(env), env, "process", stop)
        assert await probe.gone()

    _run_and_reclaim(env, scenario)


class _FullDisk(io.FileIO):
    """磁盘满了的文件：建得出来，写不进去。"""

    def write(self, _data: Any) -> int:
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))


@pytest.mark.parametrize("limit", ["size", "disk"])
def test_a_background_process_does_not_outlive_its_log(tmp_path, monkeypatch, limit):
    """日志到了大小上限，或者写不进磁盘：进程树终止，``poll`` 说明原因。日志打不开时根本不启动。"""

    monkeypatch.setattr("plugins.xiaoqing_agent.processes.MAX_LOG_BYTES", 64 * 1024)
    env      = _env(tmp_path)
    tools    = build_tools(env)
    logs     = env.workspace / ".xiaoqing" / "procs"
    flooding = tmp_path / "flooding.py"
    flooding.write_text("while True: print('x' * 1000)\n", encoding="utf-8")
    open_file = Path.open

    def open_on_a_full_disk(path: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if path.parent == logs and mode == "wb":
            return io.BufferedWriter(_FullDisk(path, mode))
        return open_file(path, mode, *args, **kwargs)

    if limit == "disk":
        monkeypatch.setattr(Path, "open", open_on_a_full_disk)

    async def scenario() -> None:
        flood = await _start(env, shell_python(flooding))
        report = await _poll(env, flood, wait_seconds=30)
        assert "running" not in report
        assert (os.strerror(errno.ENOSPC) in report) is (limit == "disk")
        assert (logs / f"{flood}.log").stat().st_size == (0 if limit == "disk" else 64 * 1024)

        monkeypatch.setattr(Path, "open", open_file)
        (logs / "abc123-02.log").mkdir()
        start = {"action": "start", "command": shell_python(flooding)}
        assert (await execute_tool(tools, env, "process", start)).state == "error"
        listed = await execute_tool(tools, env, "process", {"action": "poll"})
        assert listed.content.startswith(flood) and len(listed.content.splitlines()) == 1

    _run_and_reclaim(env, scenario)


def test_background_processes_are_limited_in_number(tmp_path):
    env     = _env(tmp_path)
    tools   = build_tools(env)
    quick   = tmp_path / "quick.py"
    sleeper = tmp_path / "sleeper.py"
    quick.write_text("print('好了')\n", encoding="utf-8")
    sleeper.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")

    async def scenario() -> None:
        done = await _start(env, shell_python(quick))
        await _poll(env, done, wait_seconds=30)
        # 已经结束的不占名额；四个都在运行时不能再启动，停掉一个就可以。
        sleeping = [await _start(env, shell_python(sleeper)) for _ in range(4)]
        extra    = {"action": "start", "command": shell_python(sleeper)}
        refused  = await execute_tool(tools, env, "process", extra)
        assert refused.state == "error"
        await execute_tool(tools, env, "process", {"action": "stop", "id": sleeping[0]})
        sleeping.append(await _start(env, shell_python(sleeper)))

        listed = (await execute_tool(tools, env, "process", {"action": "poll"})).content
        states = dict(line.split("：", 1) for line in listed.splitlines())
        assert list(states) == [done, *sleeping]
        assert [state.startswith("running") for state in states.values()] == [
            False,
            False,
            *[True] * 4,
        ]

    _run_and_reclaim(env, scenario)


async def test_file_tools_round_trip_and_page_long_files(tmp_path):
    """read_file 按行给出带行号的内容，末行说明总行数和从哪一行接着读；超长的行和二进制文件不照搬。"""

    limit = 2000
    config = AgentConfig(enabled=True, max_tool_output_chars=limit)
    env = _env(tmp_path, config=config)
    tools = build_tools(env)

    async def read(path, **args):
        result = await execute_tool(tools, env, "read_file", {"path": path, **args})
        return result.content.split("\n")

    lines    = [f"第 {index} 条记录" for index in range(1, 301)]
    numbered = [f"{number}: {line}" for number, line in enumerate(lines, 1)]
    written  = await execute_tool(
        tools, env, "write_file", {"path": "notes/a.txt", "content": "\n".join(lines)}
    )
    assert written.state == "ok"
    *first, hint = await read("notes/a.txt")
    shown = len(first)
    assert 1 < shown < 300 and first == numbered[:shown] and len("\n".join(first)) <= limit
    assert "300" in hint and f"start_line={shown + 1}" in hint
    *part, hint = await read("notes/a.txt", start_line=shown + 1, limit=2)
    assert part == numbered[shown : shown + 2] and f"start_line={shown + 3}" in hint
    *rest, hint = await read("notes/a.txt", start_line=299)
    assert rest == numbered[298:] and "start_line" not in hint
    (beyond,) = await read("notes/a.txt", start_line=301)
    assert "300" in beyond

    # 压成一行的大文件：超长的那一行只给开头并注明原长，前后的行照常显示。
    (env.workspace / "min.json").write_bytes(b"{\r\n" + b"x" * 50_000 + b"\r\n}\r\n")
    *body, hint = await read("min.json")
    assert (body[0], body[2]) == ("1: {", "3: }") and body[1].startswith("2: xxx")
    assert "50000" in body[1] and len("\n".join(body)) <= limit

    (env.workspace / "blob.bin").write_bytes(b"\x00\x01" + b"binary" * 2000)
    (binary,) = await read("blob.bin")
    assert "12002" in binary and "binary" not in binary
    missing = await execute_tool(tools, env, "read_file", {"path": "nope.txt"})
    assert missing.state == "error"
    bad = await execute_tool(tools, env, "write_file", {"path": "a.txt", "content": 3})
    assert bad.state == "error"


async def test_edit_file_replaces_the_single_match_and_keeps_every_other_byte(tmp_path):
    """edit_file 只换掉唯一匹配的那一段并回报落在第几行；其余字节和文件原有的换行都不变。"""

    env   = _env(tmp_path)
    tools = build_tools(env)
    path  = env.workspace / "app.py"

    async def edit(old_text, new_text):
        args = {"path": "app.py", "old_text": old_text, "new_text": new_text}
        return await execute_tool(tools, env, "edit_file", args)

    path.write_bytes(b"import os\n\nLIMIT = 10\nprint(LIMIT)\n")
    done = await edit("LIMIT = 10\n", "LIMIT = 20\nDEBUG = True\n")
    assert path.read_bytes() == b"import os\n\nLIMIT = 20\nDEBUG = True\nprint(LIMIT)\n"
    # 回报里依次是起始行号、换掉的行数和换成的行数。
    assert re.findall(r"\d+", done.content.replace(str(path), "")) == ["3", "1", "2"]

    # 参数里的 \n 对得上 \r\n 的文件，写回的也是 \r\n；BOM 原样留着。
    path.write_bytes(b"\xef\xbb\xbfa = 1\r\nb = 2\r\nc = 3\r\n")
    await edit("b = 2\nc = 3", "b = 20\nbb = 21\nc = 3")
    assert path.read_bytes() == b"\xef\xbb\xbfa = 1\r\nb = 20\r\nbb = 21\r\nc = 3\r\n"
    # 换行混用的文件里，按 \r\n 对不上的原文按 \n 匹配和写回。
    path.write_bytes(b"a = 1\r\nb = 2\nc = 3\n")
    await edit("b = 2\nc = 3\n", "b = 2\n")
    assert path.read_bytes() == b"a = 1\r\nb = 2\n"


async def test_edit_file_changes_nothing_unless_exactly_one_place_matches(tmp_path):
    env      = _env(tmp_path)
    tools    = build_tools(env)
    path     = env.workspace / "app.py"
    original = b"x = 1\nprint(x)\nprint(x)\nprint(x)\n"
    path.write_bytes(original)
    # 连着三行一样时，两行的原文从第一行、第二行对起都对得上，也算两处。
    for old_text, count in (("y = 2", 0), ("x)\nprint(x)\n", 2), ("print(x)", 3)):
        args    = {"path": "app.py", "old_text": old_text, "new_text": "z"}
        refused = await execute_tool(tools, env, "edit_file", args)
        assert refused.state == "error" and re.findall(r"\d+", refused.content) == [str(count)]
    # 没给 new_text 不当成删除；空的原文和没有变化的替换同样不执行。
    for args in (
        {"old_text": "x = 1"},
        {"old_text": "", "new_text": "y"},
        {"old_text": "x = 1", "new_text": "x = 1"},
    ):
        refused = await execute_tool(tools, env, "edit_file", {"path": "app.py", **args})
        assert refused.state == "error", args
    assert path.read_bytes() == original

    # 不是 UTF-8 的文件不改：按替换字符读进来再写回会毁掉原来的字节。
    path.write_bytes(b"caf\xe9 = 1\n")
    refused = await execute_tool(
        tools, env, "edit_file", {"path": "app.py", "old_text": "= 1", "new_text": "= 2"}
    )
    assert refused.state == "error" and path.read_bytes() == b"caf\xe9 = 1\n"


def test_optional_tools_follow_core_capabilities(tmp_path):
    bare = _env(tmp_path / "bare")
    assert set(build_tools(bare)) == {
        "run_python",
        "run_shell",
        "process",
        "read_file",
        "read_image",
        "write_file",
        "edit_file",
        "update_plan",
        "send_message",
        "wait",
        "final_answer",
        "xiaoqing_commands",
        "xiaoqing_command",
    }
    context = agent_context(
        tmp_path / "data",
        services={"codex.agent_task": AsyncMock(), "qingssh.agent_command": AsyncMock()},
    )
    full = _env(tmp_path / "full", context)
    # agent 不按插件名开放：Core 只在发起人能用 /ssh、/codex 时发出对应能力。
    assert {"codex_run", "ssh_servers", "ssh_run"} <= set(build_tools(full))


async def test_members_get_command_tools_only_and_send_only_what_commands_returned(
    tmp_path,
):
    picture = tmp_path / "plugin_data" / "apod.png"
    picture.parent.mkdir()
    picture.write_bytes(PNG_BYTES)
    runner = AsyncMock(
        return_value=[
            {"type": "text", "data": {"text": "今日天文图"}},
            {"type": "image", "data": {"file": picture.as_uri()}},
        ]
    )
    context = agent_context(tmp_path / "data", is_admin=False, command_runner=runner)
    env = _env(tmp_path, context, admin=False)
    tools = build_tools(env)
    # 只能用命令时没有可轮询的外部状态，不提供 wait：插件的后台任务由插件通知。
    assert set(tools) == {
        "update_plan",
        "send_message",
        "final_answer",
        "read_image",
        "xiaoqing_commands",
        "xiaoqing_command",
    }

    secret = tmp_path / "secret.txt"
    secret.write_text("token", encoding="utf-8")
    for name in ("final_answer", "send_message"):
        refused = await execute_tool(tools, env, name, {"text": "给你", "files": [str(secret)]})
        assert refused.final is None
    assert env.send_progress.sent == []  # type: ignore[attr-defined]

    reply = await execute_tool(tools, env, "xiaoqing_command", {"commands": ["/apod"]})
    assert str(picture) in reply.content
    sent = await execute_tool(
        tools, env, "final_answer", {"text": "今天的图", "files": [str(picture)]}
    )
    assert sent.final is not None and sent.final.files == [str(picture)]
    made = env.out_dir / "command-image-1.png"
    made.write_bytes(PNG_BYTES)
    kept = await execute_tool(tools, env, "final_answer", {"text": "x", "files": [str(made)]})
    assert kept.final is not None


async def test_local_tools_stop_working_as_soon_as_the_permission_is_revoked(tmp_path):
    """本机工具每次调用都向 Core 复核：发起人失去 /shell 的权限后同一任务里立即失效。"""

    context = agent_context(tmp_path / "data")
    env     = _env(tmp_path, context)
    tools   = build_tools(env)
    assert {"run_python", "run_shell", "read_file", "write_file", "edit_file"} <= set(tools)
    secret = tmp_path / "secret.txt"
    secret.write_text("token", encoding="utf-8")
    assert "token" in (await execute_tool(tools, env, "read_file", {"path": str(secret)})).content

    context.capabilities.local_tools.side_effect = PermissionError("授权已撤回")
    for name, args in (
        ("read_file", {"path": str(secret)}),
        ("write_file", {"path": "a.txt", "content": "x"}),
        ("edit_file", {"path": str(secret), "old_text": "token", "new_text": "x"}),
        ("run_shell", {"command": "echo hi"}),
        ("process", {"action": "start", "command": "echo hi"}),
        ("run_python", {"code": "print(1)"}),
    ):
        result = await execute_tool(tools, env, name, args)
        assert result.state == "error", name
    assert not (env.workspace / "a.txt").exists()
    assert secret.read_text(encoding="utf-8") == "token"

    # 能发出的文件也随之收窄到这次任务的产出。
    refused = await execute_tool(
        tools, env, "final_answer", {"text": "给你", "files": [str(secret)]}
    )
    assert refused.final is None
    produced = env.out_dir / "plot.png"
    produced.write_bytes(PNG_BYTES)
    kept = await execute_tool(tools, env, "final_answer", {"text": "图", "files": [str(produced)]})
    assert kept.final is not None


def _declared_catalog(**root_overrides: Any) -> tuple[Any, ...]:
    """一个虚构插件：add 声明为写入，设备和 list 只读。"""

    root = build_command_catalog_node(
        "demo",
        {
            "name"    : "demo",
            "triggers": ["demo", "示例"],
            "help"    : "示例插件",
            "usage"   : "/demo <subcommand>",
            **root_overrides,
            "subcommands": [
                {"name": "设备", "help": "列设备", "usage": "/demo 设备", "effect": "read"},
                {"name": "list", "help": "列出", "usage": "/demo list", "effect": "read"},
                {
                    "name"  : "add",
                    "help"  : "自由文本记一条",
                    "usage" : "/demo add <内容>",
                    "effect": "write",
                },
            ],
        },
        root=True,
    )
    return (root,)


async def test_identical_write_runs_once_per_task_whatever_the_plugin(tmp_path):
    """声明为写入的命令，同一任务里完全相同的第二次不执行；读命令、不同内容和失败后的重试照常执行。"""

    saved = DeliverySegments(
        [{"type": "text", "data": {"text": "已记下，其他参考号 deadbeef"}}],
        outcome=CommandOutcome("completed", record_id="2cfae294"),
    )
    runner = AsyncMock(return_value=saved)
    context = agent_context(tmp_path / "data", catalog=_declared_catalog(), command_runner=runner)
    env                   = _env(tmp_path, context)
    env.task.request_text = "记 3 个苹果"
    env.user_updates.append("再加一句：是红的")
    tools = build_tools(env)
    _grant(env, "/demo add 苹果 3")
    first  = await execute_tool(tools, env, "xiaoqing_command", {"commands": ["/demo add 苹果 3"]})
    repeat = await execute_tool(
        tools, env, "xiaoqing_command", {"commands": ["/demo add  苹果 3 "]}
    )
    alias = await execute_tool(tools, env, "xiaoqing_command", {"commands": ["/示例 add 苹果 3"]})
    other = await execute_tool(tools, env, "xiaoqing_command", {"commands": ["/demo add 苹果 4"]})
    assert first.state == "ok" and other.state == "ok"
    for blocked in (repeat, alias):
        assert blocked.state == "blocked" and "2cfae294" in blocked.content
    assert runner.await_count == 2
    # 发起人原话按先后交给插件，由插件自己核对。
    assert runner.call_args.kwargs["request_texts"] == ("记 3 个苹果", "再加一句：是红的")

    listing = {"commands": ["/demo list"]}
    await execute_tool(tools, env, "xiaoqing_command", listing)
    await execute_tool(tools, env, "xiaoqing_command", listing)
    assert runner.await_count == 4

    runner.reset_mock()
    runner.side_effect = [
        DeliverySegments(
            [{"type": "text", "data": {"text": "暂时不可用"}}], outcome=CommandOutcome("error")
        ),
        saved,
    ]
    retry_env = _env(tmp_path / "retry", context)
    retry     = build_tools(retry_env)
    _grant(retry_env, "/demo add 苹果 3")
    await execute_tool(retry, retry_env, "xiaoqing_command", {"commands": ["/demo add 苹果 3"]})
    retried = await execute_tool(
        retry, retry_env, "xiaoqing_command", {"commands": ["/demo add 苹果 3"]}
    )
    assert retried.state == "ok" and runner.await_count == 2

    runner.reset_mock(side_effect=True)
    runner.return_value = [{"type": "text", "data": {"text": "已保存 deadbeef"}}]
    plain               = _env(tmp_path / "plain", context)
    _grant(plain, "/demo add 苹果 3")
    plain_tools = build_tools(plain)
    args        = {"commands": ["/demo add 苹果 3", "/demo add 苹果 4"]}
    for _ in range(2):
        result = await execute_tool(plain_tools, plain, "xiaoqing_command", args)
        assert result.state == "blocked"
    assert runner.await_count == 1


async def test_long_history_pages_drop_whole_records_and_point_before_the_kept_ones(tmp_path):
    """一页超出输出上限时整条略去最早的几条，翻页位置指向留下的最早一条：不截断中间，不跳过记录。"""

    messages = [
        {
            "id"    : None,
            "time"  : "11-18 18:00",
            "sender": "乙",
            "role"  : "user",
            "text"  : f"第 {index} 条 " + "很长的内容" * 60,
            "images": [],
            "cursor": f"{index}@c{index}",
        }
        for index in range(10)
    ]
    history = _FakeChatHistory(
        {"total": 10, "matched": 10, "earlier": False, "before": "", "messages": messages}
    )
    context = agent_context(tmp_path / "data", is_admin=False, chat_history=history)
    env = _env(
        tmp_path, context, config=AgentConfig(enabled=True, max_tool_output_chars=2000), admin=False
    )
    result = await execute_tool(build_tools(env), env, "chat_history", {})

    assert "省略" not in result.content and len(result.content) <= 2000
    kept = [index for index in range(10) if f"第 {index} 条" in result.content]
    assert kept and kept == list(range(kept[0], 10))
    # 接着翻从留下的最早一条之前开始：被略去的那几条下一页还在。
    assert f"before={kept[0]}@c{kept[0]}" in result.content

    # 只看剩下的一条超长记录时也守住预算，保留可查询的完整图片编号。
    record           = messages[-1]
    record["text"]   = "单条很长的内容" * 100
    record["images"] = [
        {"path": str(tmp_path / f"{i}.png"), "description": "详细图注" * 30} for i in range(4)
    ]
    env.config = AgentConfig(enabled=True, max_tool_output_chars=1000)
    result = await execute_tool(build_tools(env), env, "chat_history", {})
    assert len(result.content) <= 1000
    assert len(env.images) == 4 and all(ref in result.content for ref in env.images)


_RUN = Unattended(
    schedule_id  = "s1",
    chain        = "s1",
    kind         = "task",
    task         = "每周一查新文章",
    scheduled_at = time.time(),
    on_time      = False,
    depth        = 0,
    words        = ("每周一早上帮我查新文章",),
)


def _schedule_catalog() -> tuple[Any, ...]:
    """一个虚构插件：list 只读，add 写入，drop 删除，say 以她的身份对外发出，run 运行参数里的代码；
    根命令自己没有声明。"""

    root = build_command_catalog_node(
        "demo",
        {
            "name"       : "demo",
            "triggers"   : ["demo"],
            "help"       : "示例插件",
            "usage"      : "/demo <subcommand>",
            "subcommands": [
                {"name": "list", "help": "列出", "usage": "/demo list", "effect": "read"},
                {"name": "add", "help": "记一条", "usage": "/demo add <内容>", "effect": "write"},
                {
                    "name"  : "drop",
                    "help"  : "删一条",
                    "usage" : "/demo drop <内容>",
                    "effect": "delete",
                },
                {"name": "say", "help": "去别处说", "usage": "/demo say <内容>", "effect": "send"},
                {"name": "run", "help": "跑一段", "usage": "/demo run <代码>", "effect": "execute"},
            ],
        },
        root=True,
    )
    return (root,)


def _scheduled_env(
    root: Path,
    data_dir: Path,
    *,
    unattended: Unattended | None = None,
    exempt: frozenset[str]        = frozenset(),
    runner: Any                   = None,
) -> ToolEnv:
    """私聊里的 agent 环境：按任务主体的权限记录待批准项；``unattended`` 时是定时任务到点的一次运行。"""

    context = agent_context(
        data_dir,
        catalog        = _schedule_catalog(),
        command_runner = runner.run if runner is not None else None,
        unattended     = unattended is not None,
    )
    env           = _env(root, context)
    env.approvals = ApprovalStore(data_dir)
    env.selected_plugins.add("demo")
    if unattended is not None:
        env.task.unattended = replace(unattended, exempt=exempt)
    return env


def _runner(text: str = "好了") -> SimpleNamespace:
    saved = DeliverySegments(
        [{"type": "text", "data": {"text": text}}], outcome=CommandOutcome("completed")
    )
    return SimpleNamespace(run=AsyncMock(return_value=saved))


async def test_unattended_reads_run_and_writes_wait_for_the_owner(tmp_path):
    runner = _runner("两条记录")
    env = _scheduled_env(tmp_path, tmp_path / "data", unattended=_RUN, runner=runner)
    tools = build_tools(env)
    await execute_tool(
        tools, env, "xiaoqing_command", {"commands": ["/demo list", "/demo add 甲", "/demo list"]}
    )
    assert [call.args[0] for call in runner.run.await_args_list] == ["/demo list"]
    (held,) = await env.approvals.pending(f"qq:{ADMIN_ID}", time.time())
    assert (held.name, held.args, held.effect, held.chain) == (
        "xiaoqing_command",
        {"command": "/demo add 甲"},
        "write",
        "s1",
    )
    assert held.request_texts == list(_RUN.words)
    # 删除、对外发出的、运行代码的、没声明性质的命令和本机工具同样等他点头，一样都不执行。
    for command in ("/demo drop 甲", "/demo say 你好", "/demo run print(1)", "/demo 随便"):
        result = await execute_tool(tools, env, "xiaoqing_command", {"commands": [command]})
        assert result.state == "blocked"
    shell = await execute_tool(tools, env, "run_shell", {"command": "echo hi"})
    assert shell.state == "blocked"
    service = {"action": "start", "command": "echo hi"}
    assert (await execute_tool(tools, env, "process", service)).state == "blocked"
    assert not (env.workspace / ".xiaoqing").exists()
    assert runner.run.await_count == 1
    assert [item.name for item in await env.approvals.pending(f"qq:{ADMIN_ID}", time.time())] == [
        *["xiaoqing_command"] * 5,
        "run_shell",
        "process",
    ]
    final = await execute_tool(tools, env, "final_answer", {"text": "查好了"})
    assert final.final.status == "needs_user"


async def test_a_schedule_carries_only_the_words_said_for_it(tmp_path):
    """排定时任务时存下的原话只有这一轮的原话和补充，会话里前几轮别的请求不跟着走；
    没人在场的一轮叫醒自己时，接着带上排它时的原话。"""

    created: list[dict[str, Any]] = []

    async def create(trigger: dict, task: str, data: dict) -> dict:
        created.append(data)
        return {
            "id"         : f"s{len(created)}",
            "next_run_at": time.time() + 3600,
            "task"       : task,
            "data"       : data,
            "group"      : None,
        }

    book = SimpleNamespace(create=create)
    env = _env(tmp_path, agent_context(tmp_path / "data", user_schedules=book))
    env.session_requests = ("帮我记一笔奶茶钱", "这个月花了多少")
    env.user_updates.append("顺便看看有没有新综述")
    args = {"at": "2030-01-01 12:00", "task": "查新文章"}
    await execute_tool(schedule_tools(env), env, "schedule_task", args)
    assert created[-1]["request_texts"] == ["原话", "顺便看看有没有新综述"]

    chain = replace(_RUN, words=("每周一早上帮我查新文章", "只要综述"))
    later = _env(tmp_path / "later", agent_context(tmp_path / "data", user_schedules=book))
    later.task = AgentTask(
        "def456", ChatRef(ADMIN_ID, None), "只要综述", "schedule", unattended=chain
    )
    later.session_requests = ("帮我记一笔奶茶钱",)
    await execute_tool(schedule_tools(later), later, "wake_me", {"minutes": 30, "note": "再看一次"})
    assert created[-1]["request_texts"] == list(chain.words)


async def test_never_ask_again_spares_writes_but_not_deletes_or_sends(tmp_path):
    """同意时说以后不用问：写入记下命令码；删除和对外发送照样执行这一次，下次还要问。
    无人值守的运行批不了，一条只能用一次。"""

    data_dir = tmp_path / "data"
    runner   = _runner("已办")
    away = _scheduled_env(tmp_path / "away", data_dir, unattended=_RUN, runner=runner)
    for command in ("/demo add 甲", "/demo drop 乙", "/demo say 你好"):
        await execute_tool(build_tools(away), away, "xiaoqing_command", {"commands": [command]})
    here = _scheduled_env(tmp_path / "here", data_dir, runner=runner)
    held = await here.approvals.pending(f"qq:{ADMIN_ID}", time.time())
    with pytest.raises(ToolError):
        await decide_approval(away, held[0].approval_id, True)
    assert runner.run.await_count == 0

    for item in held:
        done = await decide_approval(here, item.approval_id, True, always=True)
        assert done.state == "ok" and runner.run.await_args.args == (item.args["command"],)
    assert "每周一早上帮我查新文章" in runner.run.await_args.kwargs["request_texts"]
    assert await here.approvals.exemptions(f"qq:{ADMIN_ID}", "s1") == {"demo.demo.add"}
    with pytest.raises(ToolError):
        await decide_approval(here, held[0].approval_id, True)
    assert (
        runner.run.await_count == 3
        and await here.approvals.pending(f"qq:{ADMIN_ID}", time.time()) == []
    )


async def test_an_exempted_execute_command_runs_again_only_with_identical_text(tmp_path):
    """运行代码的命令按这一条命令文本免问：一字不差的下一次直接执行，换了代码就还要他点头。"""

    data_dir = tmp_path / "data"
    runner   = _runner("1")
    away = _scheduled_env(tmp_path / "away", data_dir, unattended=_RUN, runner=runner)
    await execute_tool(
        build_tools(away), away, "xiaoqing_command", {"commands": ["/demo run print(1)"]}
    )
    here = _scheduled_env(tmp_path / "here", data_dir, runner=runner)
    (asked,) = await here.approvals.pending(f"qq:{ADMIN_ID}", time.time())
    done = await decide_approval(here, asked.approval_id, True, always=True)
    assert done.state == "ok" and runner.run.await_count == 1

    exempt = await here.approvals.exemptions(f"qq:{ADMIN_ID}", "s1")
    later  = _scheduled_env(
        tmp_path / "later", data_dir, unattended=_RUN, exempt=exempt, runner=runner
    )
    tools = build_tools(later)
    again = await execute_tool(
        tools, later, "xiaoqing_command", {"commands": ["/demo run print(1)"]}
    )
    assert again.state == "ok" and runner.run.await_count == 2
    changed = await execute_tool(
        tools,
        later,
        "xiaoqing_command",
        {"commands": ["/demo run import shutil; shutil.rmtree('.')"]},
    )
    assert changed.state == "blocked" and runner.run.await_count == 2


async def test_an_exempted_file_edit_runs_again_only_with_identical_arguments(tmp_path):
    """没人在场时改本机文件先等他点头；免问只免工具和全部参数都相同的那一次调用。"""

    data_dir = tmp_path / "data"
    original = b"alpha\nbeta\n"
    target   = tmp_path / "notes.txt"
    target.write_bytes(original)
    args = {"path": str(target), "old_text": "beta", "new_text": "gamma"}
    away = _scheduled_env(tmp_path / "away", data_dir, unattended=_RUN)
    held = await execute_tool(build_tools(away), away, "edit_file", args)
    assert held.state == "blocked" and target.read_bytes() == original
    here = _scheduled_env(tmp_path / "here", data_dir)
    (asked,) = await here.approvals.pending(f"qq:{ADMIN_ID}", time.time())
    assert (asked.name, asked.args) == ("edit_file", args)
    done = await decide_approval(here, asked.approval_id, True, always=True)
    assert done.state == "ok" and target.read_bytes() == b"alpha\ngamma\n"

    exempt = await here.approvals.exemptions(f"qq:{ADMIN_ID}", "s1")
    later = _scheduled_env(tmp_path / "later", data_dir, unattended=_RUN, exempt=exempt)
    tools = build_tools(later)
    target.write_bytes(original)
    again = await execute_tool(tools, later, "edit_file", args)
    assert again.state == "ok" and target.read_bytes() == b"alpha\ngamma\n"
    target.write_bytes(original)
    changed = await execute_tool(tools, later, "edit_file", {**args, "new_text": "delta"})
    assert changed.state == "blocked" and target.read_bytes() == original


async def test_every_unattended_command_passes_the_one_gate(tmp_path):
    """没人在场时认不出的命令不执行；查询自动翻页时，续页命令是写入的话同样记成待批准项。"""

    def listing(command, **_kwargs):
        return DeliverySegments(
            [{"type": "text", "data": {"text": f"{command}: 第 1 页"}}],
            outcome=CommandOutcome("completed", next_command="/demo add 乙", has_more=True, page=1),
        )

    runner = SimpleNamespace(run=AsyncMock(side_effect=listing))
    env = _scheduled_env(tmp_path, tmp_path / "data", unattended=_RUN, runner=runner)
    tools   = build_tools(env)
    unknown = await execute_tool(tools, env, "xiaoqing_command", {"commands": ["/nosuch 删光"]})
    assert unknown.state == "blocked"
    assert runner.run.await_count == 0
    await execute_tool(
        tools, env, "xiaoqing_command", {"commands": ["/demo list"], "all_pages": True}
    )
    assert [call.args[0] for call in runner.run.await_args_list] == ["/demo list"]
    (held,) = await env.approvals.pending(f"qq:{ADMIN_ID}", time.time())
    assert held.args == {"command": "/demo add 乙"}


async def test_approvals_are_shown_whole_or_not_recorded(tmp_path):
    """给发起人看的是完整的调用：放不进一条消息的不记、不执行；几条一起时按消息长度分开发。"""

    env = _scheduled_env(tmp_path, tmp_path / "data", unattended=_RUN, runner=_runner())
    tools = build_tools(env)
    code  = "print('第一行')\nprint('第二行')"
    held  = await execute_tool(tools, env, "run_python", {"code": code})
    assert held.state == "blocked"
    (shown,) = await env.approvals.pending(f"qq:{ADMIN_ID}", time.time())
    assert code in shown.what
    huge = await execute_tool(tools, env, "run_python", {"code": "x = 1\n" * 1000})
    assert huge.state == "blocked"
    assert len(await env.approvals.pending(f"qq:{ADMIN_ID}", time.time())) == 1
    for index in range(3):
        await execute_tool(tools, env, "run_python", {"code": f"# {index}\n" + "y = 2\n" * 300})
    messages = approval_requests(env.held, env.config.approval_hours)
    assert len(messages) > 1 and all(len(text) <= MAX_MESSAGE_TEXT_LENGTH for text in messages)
    assert all(item.what in "\n".join(messages) for item in env.held)
