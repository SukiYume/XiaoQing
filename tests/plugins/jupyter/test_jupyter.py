"""jupyter 插件的代码提取、内核管理器执行/取消/输出边界和 REPL 会话测试。"""

import asyncio
import base64
import json
import logging
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from queue import Empty as QueueEmpty
from queue import Queue
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from core.sdk.interfaces import PluginPrincipal
from core.sdk.message import PluginRequest
from core.sdk.session import Session
from plugins.jupyter import jupyter_manager as manager_module
from plugins.jupyter import main as jupyter
from plugins.jupyter import main as jupyter_main
from plugins.jupyter.jupyter_config import (
    MAX_CODE_BYTES,
    MAX_CODE_CHARS,
    MAX_REPL_LINE_CHARS,
    MAX_REPL_LINES,
)
from plugins.jupyter.jupyter_manager import JupyterKernelManager
from tests.helpers.assertions import logged_events, redacted_field, text_segments_text
from tests.helpers.http import image_bytes


class KernelBackend:
    """替换第三方 ``KernelManager`` 类的工厂：每次启动内核产出一个替身，并记下来供测试查看。

    responder 和 block_start 在测试里改写，之后产出的内核按它们行事。
    """

    def __init__(self) -> None:
        self.kernels: list[Mock]                                         = []
        self.responder: Callable[[str], list[dict[str, Any]]] | None     = None
        self.block_start: tuple[threading.Event, threading.Event] | None = None

    def __call__(self, **_kwargs):
        kernel = Mock(alive=False, shutdown_calls=0, shutdown_fails=None, kernel_name="python3")
        client          = kernel.client.return_value
        client.executed = []
        messages        = Queue()

        def execute(code):
            client.executed.append(code)
            msg_id = str(len(client.executed))
            if len(client.executed) > 1 and self.responder:
                for message in self.responder(code):
                    messages.put({**message, "parent_header": {"msg_id": msg_id}})
            messages.put(
                {
                    "msg_type"     : "status",
                    "content"      : {"execution_state": "idle"},
                    "parent_header": {"msg_id": msg_id},
                }
            )
            return msg_id

        def start():
            kernel.alive = True
            if self.block_start:
                entered, release = self.block_start
                entered.set()
                assert release.wait(2)

        def shutdown(now):
            assert now is True
            kernel.shutdown_calls += 1
            if kernel.shutdown_fails:
                raise RuntimeError(kernel.shutdown_fails)
            kernel.alive = False

        client.execute.side_effect = execute
        client.get_iopub_msg.side_effect = lambda timeout: messages.get(timeout=timeout)
        kernel.is_alive.side_effect        = lambda: kernel.alive
        kernel.start_kernel.side_effect    = start
        kernel.shutdown_kernel.side_effect = shutdown
        self.kernels.append(kernel)
        return kernel


@pytest.fixture
async def kernel_backend(monkeypatch: pytest.MonkeyPatch):
    """依赖可用，内核由替身承担；用例结束时关掉全部内核并清空实例注册表。"""

    from plugins.jupyter import jupyter_manager

    manager_class = jupyter_manager.JupyterKernelManager
    backend       = KernelBackend()
    monkeypatch.setattr(jupyter_manager, "JUPYTER_AVAILABLE", True)
    monkeypatch.setattr(jupyter_manager, "IMPORT_ERROR", None)
    monkeypatch.setattr(jupyter_manager, "KernelManager", backend)
    monkeypatch.setattr(jupyter_main, "_DEPENDENCY_PROBED", False)
    with manager_class._instances_lock:  # noqa: SLF001 - 隔离其他用例留下的全局注册表。
        manager_class._instances.clear()  # noqa: SLF001
        manager_class._quarantined_instances.clear()  # noqa: SLF001
    yield backend
    for kernel in backend.kernels:
        kernel.shutdown_fails = None
    await manager_class.shutdown_all_async()


async def _stop_idle_monitor(manager: object) -> None:
    """取消执行时登记的空闲监视器，避免它在用例结束后继续挂着。"""

    task = getattr(manager, "_shutdown_task", None)
    if task is not None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


class TestJupyterExecution:
    """代码提取、内核隔离、执行取消与输出边界。"""

    def test_extract_code_and_timeout_preserves_code_after_single_delimiter(self):
        from plugins.jupyter.main import extract_code_and_timeout

        code, timeout = extract_code_and_timeout("  -t 12     print('kept')  ")

        assert timeout == 12.0
        assert code == "    print('kept')  "

    async def test_kernel_manager_instances_are_user_isolated(self, tmp_path):
        """同一用户复用实例，不同用户实例隔离"""
        from plugins.jupyter.jupyter_manager import JupyterKernelManager

        await JupyterKernelManager.shutdown_all_async()
        manager_a1 = JupyterKernelManager.get_instance("user-1")
        manager_a2 = JupyterKernelManager.get_instance("user-1")
        manager_b  = JupyterKernelManager.get_instance("user-2")

        assert manager_a1 is manager_a2
        assert manager_a1 is not manager_b
        await JupyterKernelManager.shutdown_all_async()

    async def test_execute_timeout_interrupts_running_kernel(self, tmp_path):
        manager = JupyterKernelManager()
        kernel = manager._km = Mock()
        client = manager._kc = Mock()
        client.execute.return_value = "timeout"

        def read(timeout):
            if kernel.interrupt_kernel.called:
                return {
                    "parent_header": {"msg_id": "timeout"},
                    "msg_type"     : "status",
                    "content"      : {"execution_state": "idle"},
                }
            raise QueueEmpty

        client.get_iopub_msg.side_effect = read
        result = await manager.execute("print(42)", timeout=0.01)
        assert not result.success and "超时" in result.error
        kernel.interrupt_kernel.assert_called_once()
        await _stop_idle_monitor(manager)

    async def test_cancel_during_timeout_recovery_waits_for_it_without_restarting(self, tmp_path):
        manager = JupyterKernelManager()
        kernel = manager._km = Mock()
        client = manager._kc = Mock()
        entered, release = threading.Event(), threading.Event()
        client.execute.return_value = "slow"

        def interrupt():
            entered.set()
            assert release.wait(3)

        def read(timeout):
            if kernel.interrupt_kernel.called:
                return {
                    "parent_header": {"msg_id": "slow"},
                    "msg_type"     : "status",
                    "content"      : {"execution_state": "idle"},
                }
            raise QueueEmpty

        kernel.interrupt_kernel.side_effect = interrupt
        client.get_iopub_msg.side_effect    = read
        task = asyncio.create_task(manager.execute("while True: pass", timeout=0.01))
        assert await asyncio.to_thread(entered.wait, 2)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2)

        kernel.interrupt_kernel.assert_called_once()
        kernel.shutdown_kernel.assert_not_called()
        await _stop_idle_monitor(manager)

    async def test_cancel_during_kernel_start_waits_then_shuts_down(self, tmp_path, kernel_backend):
        from plugins.jupyter.jupyter_manager import JupyterKernelManager

        manager       = JupyterKernelManager()
        start_entered = threading.Event()
        release_start = threading.Event()
        # 屏障放在第三方内核的启动调用里：内核已经起来，启动线程还没返回。
        kernel_backend.block_start = (start_entered, release_start)

        execution = asyncio.create_task(manager.execute("1 + 1"))
        assert await asyncio.to_thread(start_entered.wait, 1)
        execution.cancel()
        await asyncio.sleep(0)
        assert not execution.done()

        release_start.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(execution, timeout=2)

        (kernel,) = kernel_backend.kernels
        assert kernel.shutdown_calls == 1
        assert kernel.alive is False
        assert not {
            task.get_name()
            for task in asyncio.all_tasks()
            if not task.done() and task.get_name().startswith("jupyter-")
        }

    @pytest.mark.parametrize("blocked", ["submit", "read"])
    async def test_cancel_waits_for_active_io_before_interrupt_and_recovery(
        self, tmp_path, blocked
    ):
        manager     = JupyterKernelManager()
        manager._km = Mock()
        client = manager._kc = Mock()
        entered, release = threading.Event(), threading.Event()
        read_lock = threading.Lock()
        idle      = {"msg_type": "status", "content": {"execution_state": "idle"}}
        partial   = {"msg_type": "stream", "content": {"name": "stdout", "text": "partial"}}
        messages  = iter([partial, idle] if blocked == "read" else [idle])

        def pause():
            entered.set()
            assert release.wait(3)

        def submit(_code):
            if blocked == "submit":
                pause()
            return "owned"

        def read(timeout):
            # 恢复读取必须等上一次读取线程完全退出；互斥失败说明两者发生重叠。
            assert read_lock.acquire(blocking=False)
            try:
                message = next(messages)
                if message is partial:
                    pause()
                return {**message, "parent_header": {"msg_id": "owned"}}
            finally:
                read_lock.release()

        client.execute.side_effect       = submit
        client.get_iopub_msg.side_effect = read
        task                             = asyncio.create_task(manager.execute("print(42)"))
        assert await asyncio.to_thread(entered.wait, 2)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2)
        manager._km.interrupt_kernel.assert_called_once()
        assert client.get_iopub_msg.call_count == (2 if blocked == "read" else 1)
        assert not any(
            t.get_name().startswith("jupyter-") for t in asyncio.all_tasks() if not t.done()
        )
        await _stop_idle_monitor(manager)

    async def test_execute_filters_iopub_messages_by_parent_msg_id(self, tmp_path):
        manager     = JupyterKernelManager()
        manager._km = Mock()
        client = manager._kc = Mock()
        client.execute.return_value = "owned"
        messages                    = [
            ("other", "stream", {"name": "stdout", "text": "ignored"}),
            ("owned", "stream", {"name": "stdout", "text": "kept"}),
            ("owned", "status", {"execution_state": "idle"}),
        ]
        client.get_iopub_msg.side_effect = [
            {"msg_type": kind, "content": body, "parent_header": {"msg_id": parent}}
            for parent, kind, body in messages
        ]
        result = await manager.execute("print('hello')", timeout=1)
        assert result.success and result.stdout == "kept" and result.images == []
        await _stop_idle_monitor(manager)

    @pytest.mark.parametrize("overflow", ["stderr", "traceback"])
    async def test_text_streams_share_utf8_budget(
        self, tmp_path, kernel_backend, monkeypatch, overflow
    ):
        monkeypatch.setattr(manager_module, "MAX_OUTPUT_BYTES", 10)
        first = {"msg_type": "stream", "content": {"name": "stdout", "text": "星空"}}
        last  = (
            {"msg_type": "error", "content": {"traceback": ["private detail"]}}
            if overflow == "traceback"
            else {"msg_type": "stream", "content": {"name": "stderr", "text": "地球"}}
        )
        kernel_backend.responder = lambda _: [first, last]
        manager                  = JupyterKernelManager.get_instance("test")
        result = await manager.execute("print(1)", timeout=1)
        assert not result.success and result.error == "输出超过 10 字节安全上限，已中断内核"
        assert result.stdout == "星空"
        assert result.stderr == ("地" if overflow == "stderr" else "")
        assert kernel_backend.kernels[0].interrupt_kernel.call_count == 1

    async def test_total_image_budget_is_shared_across_messages(
        self, tmp_path, kernel_backend, monkeypatch
    ):
        png = image_bytes(size=(1, 1))
        limit = 2 * len(png)
        monkeypatch.setattr(manager_module, "MAX_TOTAL_IMAGE_BYTES", limit)
        data                     = {"image/png": base64.b64encode(png).decode("ascii")}
        kernel_backend.responder = lambda _: (
            [{"msg_type": "display_data", "content": {"data": data}}] * 3
        )
        manager = JupyterKernelManager.get_instance("test")
        result = await manager.execute("display(plot)", timeout=1)
        assert result.images == [png, png] and not result.success
        assert result.error == f"图片输出超过 {limit} 字节安全上限，已中断内核"
        assert kernel_backend.kernels[0].interrupt_kernel.call_count == 1

    @pytest.mark.parametrize(
        "pixels, excess, accepted", [(6, 0, True), (6, 1, False), (5, 0, False)]
    )
    async def test_single_image_byte_and_pixel_limits(
        self, tmp_path, kernel_backend, monkeypatch, pixels, excess, accepted
    ):
        image = image_bytes(size=(3, 2))
        monkeypatch.setattr(manager_module, "MAX_IMAGE_BYTES", len(image) - excess)
        monkeypatch.setattr(manager_module, "MAX_IMAGE_PIXELS", pixels)
        data                     = {"image/png": base64.b64encode(image).decode("ascii")}
        kernel_backend.responder = lambda _: [
            {"msg_type": "display_data", "content": {"data": data}}
        ]
        result = await JupyterKernelManager.get_instance("test").execute("display(plot)", timeout=1)
        assert result.images == ([image] if accepted else [])

    async def test_execute_handler_returns_validated_png_as_inline_segment(
        self, tmp_path, kernel_backend
    ):
        from plugins.jupyter import main as jupyter_main

        png = image_bytes(size=(1, 1))
        kernel_backend.responder = lambda _code: [
            {
                "msg_type": "display_data",
                "content" : {"data": {"image/png": base64.b64encode(png).decode("ascii")}},
            }
        ]
        context = SimpleNamespace(
            data_dir=tmp_path / "jupyter",
            principal=PluginPrincipal(kind="user", user_id=1, group_id=2),
            request_id="request-1",
        )

        response = await jupyter_main.handle(
            PluginRequest(command="jupyter", args="print('image')"), context
        )

        image_segments = [segment for segment in response if segment["type"] == "image"]
        assert image_segments == [
            {"type": "image", "data": {"file": "base64://" + base64.b64encode(png).decode("ascii")}}
        ]

    async def test_repl_preserves_indentation_and_multiline_input(self, tmp_path):
        from plugins.jupyter import main as jupyter_main

        session = Session(
            user_id     = 1,
            group_id    = 2,
            plugin_name = "jupyter",
            data        = {"code_buffer": [], "execution_count": 0},
        )
        context = SimpleNamespace(end_session=lambda: asyncio.sleep(0), data_dir=tmp_path)

        await jupyter_main.handle_session(
            PluginRequest(text="for i in range(2):\n    print(i)", active_session=session), context
        )

        assert session.get("code_buffer") == ["for i in range(2):", "    print(i)"]

    async def test_repl_rejects_foreign_session_before_reading_its_state(self, tmp_path):
        from plugins.jupyter import main as jupyter_main

        class ForeignSession:
            plugin_name = "another_plugin"

            def get(self, *_args):
                raise AssertionError("foreign session state must not be read")

        context = SimpleNamespace(
            get_session=lambda: asyncio.sleep(0, result=ForeignSession()), data_dir=tmp_path
        )

        response = await jupyter_main._start_repl_session(context)
        assert "其他插件" in text_segments_text(response)


def _session(lines: list[str] | None = None, execution_count: int = 0) -> Session:
    return Session(
        user_id     = 1,
        group_id    = 2,
        plugin_name = "jupyter",
        data        = {"code_buffer": lines or [], "execution_count": execution_count},
    )


class ReplContext:
    def __init__(self, tmp_path: Path, existing: object | None = None) -> None:
        self.data_dir = tmp_path
        self.principal = PluginPrincipal(kind="user", user_id=1, group_id=2)
        self.request_id                                      = "req-jupyter-contract"
        self.existing                                        = existing
        self.created: tuple[dict[str, object], float] | None = None

    async def get_session(self) -> object | None:
        return self.existing

    async def create_session(self, *, initial_data: dict[str, object], timeout: float) -> None:
        self.created = (initial_data, timeout)


@pytest.mark.parametrize(
    "code",
    ["x" * (MAX_CODE_CHARS + 1), "界" * (MAX_CODE_BYTES // 3 + 1)],
    ids=["characters", "utf8-bytes"],
)
async def test_oversized_code_is_rejected_before_starting_kernel(tmp_path, kernel_backend, code):
    reply = await jupyter.handle(PluginRequest(command="jupyter", args=code), ReplContext(tmp_path))
    assert "代码不能超过" in text_segments_text(reply)
    assert kernel_backend.kernels == []


@pytest.mark.parametrize(
    ("lines", "count", "action", "reason"),
    [
        ([], 0, "run", "缓冲区为空"),
        (["x"] * MAX_REPL_LINES, 0, "extra", "行"),
        ([], 0, "x" * (MAX_REPL_LINE_CHARS + 1), "单行不能超过"),
        (["pass"], 0, "x\x00", "控制字符"),
        (["界" * 3000] * 3, 0, "界" * 3000, "代码不能超过"),
    ],
)
async def test_repl_limit_preserves_session_buffer(tmp_path, lines, count, action, reason):
    session = _session(lines, count)
    reply   = await jupyter.handle_session(
        PluginRequest(text=action, active_session=session), ReplContext(tmp_path)
    )
    assert reason in text_segments_text(reply)
    assert session.get("code_buffer") == lines
    assert session.get("execution_count") == count


CODE_CANARY = "JUPYTER_CODE_CANARY"


JUPYTER_ERROR_CANARY = "PRIVATE_EXCEPTION_CANARY"


async def test_jupyter_code_is_executed_but_only_fingerprinted_in_logs(
    kernel_backend, caplog, tmp_path
):
    credential_name = "to" + "ken"
    code            = (
        f'{credential_name} = "{CODE_CANARY}"\n'
        r'path = "C:\private\analysis.ipynb"'
        "\nprint(token)"
    )
    kernel_backend.responder = lambda _code: [
        {"msg_type": "stream", "content": {"name": "stdout", "text": "ok"}}
    ]
    context = SimpleNamespace(
        data_dir=tmp_path,
        principal=PluginPrincipal(kind="user", user_id=1, is_private=True),
        request_id="req-jupyter",
    )

    with caplog.at_level(logging.INFO):
        response = await jupyter_main._handle_execute(code, context)

    logged = caplog.text
    events = logged_events(caplog, "execute")
    assert kernel_backend.kernels[0].client().executed[-1] == code
    assert "ok" in text_segments_text(response)
    assert code not in logged
    assert CODE_CANARY not in logged
    assert "analysis.ipynb" not in logged
    assert [event.fields["status"] for event in events] == ["started", "succeeded"]
    assert all(event.fields["payload"] == redacted_field(code) for event in events)


async def test_real_kernel_restarts_with_clean_state(tmp_path, monkeypatch):
    for key in (
        "JUPYTER_CONFIG_DIR",
        "JUPYTER_RUNTIME_DIR",
        "JUPYTER_DATA_DIR",
        "IPYTHONDIR",
        "MPLCONFIGDIR",
    ):
        folder = tmp_path / key
        folder.mkdir()
        monkeypatch.setenv(key, str(folder))
    monkeypatch.setenv("JUPYTER_NO_CONFIG", "1")
    monkeypatch.setenv("JUPYTER_PATH", str(tmp_path))
    kernel = tmp_path / "kernels" / "xq-test"
    kernel.mkdir(parents=True)
    spec = {
        "argv"        : [sys.executable, "-m", "ipykernel_launcher", "-f", "{connection_file}"],
        "display_name": "XQ test",
        "language"    : "python",
    }
    (kernel / "kernel.json").write_text(json.dumps(spec), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    manager = JupyterKernelManager()
    try:
        await asyncio.to_thread(manager.start_kernel, "xq-test")
        saved = await manager.execute("marker = 42\nprint(marker)")
        assert saved.success and saved.stdout.strip() == "42"
        interrupted = await manager.execute("import time; time.sleep(10)", timeout=0.4)
        assert not interrupted.success and "超时" in interrupted.error
        resumed = await manager.execute("print(6 * 7)")
        assert resumed.success and resumed.stdout.strip() == "42"
        await asyncio.to_thread(manager.restart_kernel)
        fresh = await manager.execute("print('marker' in globals())")
        assert fresh.success and fresh.stdout.strip() == "False"
    finally:
        await asyncio.to_thread(manager.shutdown_kernel)
    assert not manager.is_running


async def test_shutdown_quarantines_a_live_kernel_until_cleanup_succeeds(tmp_path, kernel_backend):
    manager = JupyterKernelManager.get_instance("owner")
    await asyncio.to_thread(manager.start_kernel)
    (kernel,) = kernel_backend.kernels
    kernel.shutdown_fails = "still active"
    try:
        with pytest.raises(RuntimeError, match="无法确认"):
            await asyncio.to_thread(manager.shutdown_kernel)
        assert kernel.is_alive()
        with pytest.raises(RuntimeError):
            await asyncio.to_thread(manager.start_kernel)
        assert JupyterKernelManager.get_instance("owner") is not manager
    finally:
        kernel.shutdown_fails = None
        await JupyterKernelManager.shutdown_all_async()
    assert not kernel.is_alive()


async def test_repl_keeps_buffer_on_failure_and_executes_after_correction(tmp_path, kernel_backend):
    from plugins.jupyter import main as jupyter

    context                  = ReplContext(tmp_path)
    kernel_backend.responder = lambda code: (
        [
            {
                "msg_type": "error",
                "content" : {"ename": "NameError", "evalue": "missing", "traceback": []},
            }
        ]
        if "missing" in code
        else [{"msg_type": "stream", "content": {"name": "stdout", "text": "42"}}]
    )

    async def command(name, args):
        return text_segments_text(
            await jupyter.handle(PluginRequest(command=name, args=args), context)
        )

    async def enter(line):
        request = PluginRequest(text=line, active_session=context.existing)
        return text_segments_text(await jupyter.handle_session(request, context))

    await jupyter.init(context)
    assert "未启动" in await command("jupyter_kernel", "")
    assert "已启动" in await command("jupyter_kernel", "start")
    assert "已启动" in await command("jupyter", "repl")
    assert context.created[0] == {"code_buffer": [], "execution_count": 0}
    context.existing = _session()
    await enter("print(missing)")
    assert "print(missing)" in await command("jupyter", "repl")
    assert "已保留" in await enter("run")
    assert "print(missing)" in await enter("show")
    assert "已清空" in await enter("clear")
    assert "为空" in await enter("run")
    await enter("value = 6 * 7\nprint(value)")
    result = await enter("run")
    assert "#1" in result and "42" in result
    assert (
        context.existing.get("code_buffer") == [] and context.existing.get("execution_count") == 1
    )
    assert "运行中" in await command("jupyter_kernel", "status")
    assert "已重启" in await command("jupyter_kernel", "restart")
    assert "已关闭" in await command("jupyter_kernel", "shutdown")
    assert "未启动" in await command("jupyter_kernel", "status")
    await jupyter.shutdown(context)
