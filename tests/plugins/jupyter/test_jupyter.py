"""jupyter 插件的代码提取、内核管理器执行/取消/输出边界和 REPL 会话测试。"""

import asyncio
import base64
import logging
import struct
import sys
import threading
import zlib
from pathlib import Path
from queue import Empty as QueueEmpty
from types import ModuleType, SimpleNamespace

import pytest
import pytest_asyncio

from core.interfaces import PluginPrincipal
from core.message import PluginRequest
from core.session import Session
from plugins.jupyter import jupyter_manager as manager_module
from plugins.jupyter import main as jupyter
from plugins.jupyter import main as jupyter_main
from plugins.jupyter.jupyter_config import (
    MAX_CODE_BYTES,
    MAX_CODE_CHARS,
    MAX_REPL_EXECUTIONS,
    MAX_REPL_LINE_CHARS,
    MAX_REPL_LINES,
    REPL_SESSION_TIMEOUT,
)
from plugins.jupyter.jupyter_manager import JupyterKernelManager
from plugins.jupyter.jupyter_models import ExecutionResult
from tests.helpers.assertions import (
    logged_events,
    public_error_reply,
    redacted_field,
    text_segments_text,
)
from tests.helpers.jupyter_test_support import (
    FakeKernel,
    FakeKernelClient,
    KernelBackend,
    install_kernel_backend,
)
from tests.helpers.payloads import png_chunk as _png_chunk
from tests.helpers.payloads import valid_png as _valid_png


@pytest_asyncio.fixture
async def kernel_backend(monkeypatch: pytest.MonkeyPatch):
    """依赖可用，内核由替身承担；用例结束时关掉全部内核并清空实例注册表。"""

    from plugins.jupyter import jupyter_manager

    manager_class = jupyter_manager.JupyterKernelManager
    backend       = KernelBackend()
    install_kernel_backend(monkeypatch, backend)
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


def _grayscale_png(width: int, height: int) -> bytes:
    """构造 1 位灰度 PNG：像素数可以很大，而文件只有几 KiB。"""

    header   = struct.pack(">IIBBBBB", width, height, 1, 0, 0, 0, 0)
    scanline = b"\x00" * (1 + (width + 7) // 8)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", header)
        + _png_chunk(b"IDAT", zlib.compress(scanline * height))
        + _png_chunk(b"IEND", b"")
    )


def _png_of_exact_size(size: int) -> bytes:
    """在合法 PNG 的 IEND 前塞一个私有辅助块，凑出恰好 ``size`` 字节的合法 PNG。"""

    base    = _valid_png()
    padding = size - len(base) - 12
    return base[:-12] + _png_chunk(b"prVt", b"x" * padding) + base[-12:]


class TestJupyterExecution:
    """代码提取、内核隔离、执行取消与输出边界。"""

    def test_extract_code_and_timeout_does_not_damage_inline_t_literal(self):
        """`-t` 只应作为前置参数处理，不应误伤代码中的字符串"""
        from plugins.jupyter.main import extract_code_and_timeout

        code, timeout = extract_code_and_timeout('-t 12 print("-t 3 should stay")')

        assert timeout == 12.0
        assert code == 'print("-t 3 should stay")'

    def test_extract_code_and_timeout_supports_long_option(self):
        """支持 `--timeout` 前置参数"""
        from plugins.jupyter.main import extract_code_and_timeout

        code, timeout = extract_code_and_timeout("--timeout 7 print('ok')")

        assert timeout == 7.0
        assert code == "print('ok')"

    def test_extract_code_and_timeout_preserves_code_after_single_delimiter(self):
        from plugins.jupyter.main import extract_code_and_timeout

        code, timeout = extract_code_and_timeout("  -t 12     print('kept')  ")

        assert timeout == 12.0
        assert code == "    print('kept')  "

    @pytest.mark.parametrize(
        "args",
        (
            "--timeout=999999 print('too large')",
            "--timeout=0 print('zero')",
            "--timeout nope print('invalid')",
            "--timeout",
        ),
    )
    def test_extract_code_and_timeout_rejects_invalid_values(self, args):
        from plugins.jupyter.main import JupyterCommandError, extract_code_and_timeout

        with pytest.raises(JupyterCommandError):
            extract_code_and_timeout(args)

    @pytest.mark.asyncio
    async def test_kernel_manager_instances_are_user_isolated(self, tmp_path):
        """同一用户复用实例，不同用户实例隔离"""
        from plugins.jupyter.jupyter_manager import JupyterKernelManager

        data_dir = tmp_path / "jupyter"
        await JupyterKernelManager.shutdown_all_async()
        manager_a1 = JupyterKernelManager.get_instance(data_dir, "user-1")
        manager_a2 = JupyterKernelManager.get_instance(data_dir, "user-1")
        manager_b  = JupyterKernelManager.get_instance(data_dir, "user-2")

        assert manager_a1 is manager_a2
        assert manager_a1 is not manager_b
        await JupyterKernelManager.shutdown_all_async()

    @pytest.mark.asyncio
    async def test_kernel_manager_instances_are_workspace_isolated(self, tmp_path):
        from plugins.jupyter.jupyter_manager import JupyterKernelManager

        await JupyterKernelManager.shutdown_all_async()
        manager_a = JupyterKernelManager.get_instance(tmp_path / "ws-a", "user-1")
        manager_b = JupyterKernelManager.get_instance(tmp_path / "ws-b", "user-1")

        assert manager_a is not manager_b
        await JupyterKernelManager.shutdown_all_async()

    @pytest.mark.asyncio
    async def test_execute_timeout_interrupts_running_kernel(self, tmp_path):
        from plugins.jupyter.jupyter_manager import JupyterKernelManager

        manager = JupyterKernelManager(tmp_path / "jupyter")

        class _FakeKernelManager:
            def __init__(self):
                self.interrupted = False

            def is_alive(self):
                return True

            def interrupt_kernel(self):
                self.interrupted = True

        class _FakeKernelClient:
            def execute(self, _code):
                return "msg-1"

            def get_iopub_msg(self, timeout):
                raise QueueEmpty()

        fake_km     = _FakeKernelManager()
        manager._km = fake_km
        manager._kc = _FakeKernelClient()

        result = await manager.execute("print('hello')", timeout=0.01)

        assert result.success is False
        assert "超时" in result.error
        assert fake_km.interrupted is True

    @pytest.mark.asyncio
    async def test_cancel_during_kernel_start_waits_then_shuts_down(self, tmp_path, kernel_backend):
        from plugins.jupyter.jupyter_manager import JupyterKernelManager

        manager       = JupyterKernelManager(tmp_path / "jupyter")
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
        assert manager._km is None and manager._kc is None
        assert not {
            task.get_name()
            for task in asyncio.all_tasks()
            if not task.done() and task.get_name().startswith("jupyter-")
        }

    @pytest.mark.asyncio
    async def test_cancel_during_submit_waits_interrupts_and_survives_repeat_cancel(self, tmp_path):
        from plugins.jupyter.jupyter_manager import JupyterKernelManager

        manager        = JupyterKernelManager(tmp_path / "jupyter")
        submit_entered = threading.Event()
        release_submit = threading.Event()

        class _FakeKernelManager:
            def __init__(self):
                self.interrupt_calls = 0

            def is_alive(self):
                return True

            def interrupt_kernel(self):
                self.interrupt_calls += 1

        class _FakeKernelClient:
            def execute(self, _code):
                submit_entered.set()
                assert release_submit.wait(timeout=2)
                return "msg-cancel"

            def get_iopub_msg(self, _timeout):
                return {
                    "msg_type"     : "status",
                    "content"      : {"execution_state": "idle"},
                    "parent_header": {"msg_id": "msg-cancel"},
                }

        fake_km     = _FakeKernelManager()
        manager._km = fake_km
        manager._kc = _FakeKernelClient()

        execution = asyncio.create_task(manager.execute("1 + 1"))
        assert await asyncio.to_thread(submit_entered.wait, 1)
        execution.cancel()
        await asyncio.sleep(0)
        execution.cancel()
        await asyncio.sleep(0)
        assert not execution.done()

        release_submit.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(execution, timeout=2)

        assert fake_km.interrupt_calls == 1
        assert not {
            task.get_name()
            for task in asyncio.all_tasks()
            if not task.done() and task.get_name().startswith("jupyter-")
        }
        await _stop_idle_monitor(manager)

    @pytest.mark.asyncio
    async def test_cancel_during_read_drains_reader_before_recovery(self, tmp_path):
        from plugins.jupyter.jupyter_manager import JupyterKernelManager

        manager      = JupyterKernelManager(tmp_path / "jupyter")
        read_entered = threading.Event()
        release_read = threading.Event()
        reader_lock  = threading.Lock()

        class _FakeKernelManager:
            def __init__(self):
                self.interrupt_calls = 0

            def is_alive(self):
                return True

            def interrupt_kernel(self):
                self.interrupt_calls += 1

        class _FakeKernelClient:
            def __init__(self):
                self.read_calls         = 0
                self.active_readers     = 0
                self.max_active_readers = 0

            def execute(self, _code):
                return "msg-cancel"

            def get_iopub_msg(self, _timeout):
                with reader_lock:
                    self.read_calls += 1
                    call = self.read_calls
                    self.active_readers += 1
                    self.max_active_readers = max(self.max_active_readers, self.active_readers)
                try:
                    if call == 1:
                        read_entered.set()
                        assert release_read.wait(timeout=2)
                        return {
                            "msg_type"     : "stream",
                            "content"      : {"name": "stdout", "text": "partial"},
                            "parent_header": {"msg_id": "msg-cancel"},
                        }
                    return {
                        "msg_type"     : "status",
                        "content"      : {"execution_state": "idle"},
                        "parent_header": {"msg_id": "msg-cancel"},
                    }
                finally:
                    with reader_lock:
                        self.active_readers -= 1

        fake_km     = _FakeKernelManager()
        fake_kc     = _FakeKernelClient()
        manager._km = fake_km
        manager._kc = fake_kc

        execution = asyncio.create_task(manager.execute("print('partial')"))
        assert await asyncio.to_thread(read_entered.wait, 1)
        execution.cancel()
        await asyncio.sleep(0)
        assert not execution.done()

        release_read.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(execution, timeout=2)

        assert fake_km.interrupt_calls == 1
        assert fake_kc.read_calls == 2
        assert fake_kc.max_active_readers == 1
        assert not {
            task.get_name()
            for task in asyncio.all_tasks()
            if not task.done() and task.get_name().startswith("jupyter-")
        }
        await _stop_idle_monitor(manager)

    @pytest.mark.asyncio
    async def test_execute_filters_iopub_messages_by_parent_msg_id(self, tmp_path):
        from plugins.jupyter.jupyter_manager import JupyterKernelManager

        manager = JupyterKernelManager(tmp_path / "jupyter")

        class _FakeKernelManager:
            def is_alive(self):
                return True

        class _FakeKernelClient:
            def __init__(self):
                self.messages = [
                    {
                        "msg_type"     : "stream",
                        "content"      : {"name": "stdout", "text": "ignored"},
                        "parent_header": {"msg_id": "other-msg"},
                    },
                    {
                        "msg_type"     : "stream",
                        "content"      : {"name": "stdout", "text": "kept"},
                        "parent_header": {"msg_id": "msg-1"},
                    },
                    {
                        "msg_type"     : "status",
                        "content"      : {"execution_state": "idle"},
                        "parent_header": {"msg_id": "msg-1"},
                    },
                ]

            def execute(self, _code):
                return "msg-1"

            def get_iopub_msg(self, timeout):
                return self.messages.pop(0)

        manager._km = _FakeKernelManager()
        manager._kc = _FakeKernelClient()

        result = await manager.execute("print('hello')", timeout=1)

        assert result.success is True
        assert result.stdout == "kept"
        assert result.images == []

    @pytest.mark.asyncio
    async def test_execute_interrupts_when_text_output_exceeds_memory_limit(self, tmp_path):
        from plugins.jupyter.jupyter_config import MAX_OUTPUT_BYTES
        from plugins.jupyter.jupyter_manager import JupyterKernelManager

        manager = JupyterKernelManager(tmp_path / "jupyter")

        class _FakeKernelManager:
            def __init__(self):
                self.interrupted = False

            def is_alive(self):
                return True

            def interrupt_kernel(self):
                self.interrupted = True

        class _FakeKernelClient:
            def __init__(self):
                self.messages = [
                    {
                        "msg_type"     : "stream",
                        "content"      : {"name": "stdout", "text": "x" * (MAX_OUTPUT_BYTES + 1)},
                        "parent_header": {"msg_id": "msg-1"},
                    },
                    {
                        "msg_type"     : "status",
                        "content"      : {"execution_state": "idle"},
                        "parent_header": {"msg_id": "msg-1"},
                    },
                ]

            def execute(self, _code):
                return "msg-1"

            def get_iopub_msg(self, timeout):
                return self.messages.pop(0)

        fake_km     = _FakeKernelManager()
        manager._km = fake_km
        manager._kc = _FakeKernelClient()

        result = await manager.execute("print('large')", timeout=1)

        assert result.success is False
        assert len(result.stdout.encode("utf-8")) <= MAX_OUTPUT_BYTES
        assert "安全上限" in result.error
        assert fake_km.interrupted is True

    @pytest.mark.asyncio
    async def test_oversized_traceback_is_replaced_by_fixed_limit_error(self, tmp_path):
        from plugins.jupyter.jupyter_config import MAX_OUTPUT_BYTES
        from plugins.jupyter.jupyter_manager import JupyterKernelManager

        manager     = JupyterKernelManager(tmp_path / "jupyter")
        manager._km = SimpleNamespace(
            is_alive         = lambda: True,
            interrupt_kernel = lambda: None,
        )
        messages = [
            {
                "msg_type"     : "error",
                "content"      : {"traceback": ["secret" * MAX_OUTPUT_BYTES]},
                "parent_header": {"msg_id": "msg-1"},
            },
            {
                "msg_type"     : "status",
                "content"      : {"execution_state": "idle"},
                "parent_header": {"msg_id": "msg-1"},
            },
        ]
        manager._kc = SimpleNamespace(
            execute       = lambda _code: "msg-1",
            get_iopub_msg = lambda _timeout: messages.pop(0),
        )

        result = await manager.execute("raise RuntimeError", timeout=1)

        assert result.success is False
        assert result.error == f"输出超过 {MAX_OUTPUT_BYTES} 字节安全上限，已中断内核"
        assert "secret" not in result.error

    def test_total_image_budget_is_shared_across_messages(self, tmp_path):
        from plugins.jupyter.jupyter_config import MAX_IMAGE_BYTES, MAX_TOTAL_IMAGE_BYTES
        from plugins.jupyter.jupyter_manager import JupyterKernelManager, _OutputBudget
        from plugins.jupyter.jupyter_models import ExecutionResult

        manager = JupyterKernelManager(tmp_path / "jupyter")
        image   = _png_of_exact_size(MAX_IMAGE_BYTES)
        encoded = base64.b64encode(image).decode("ascii")
        result  = ExecutionResult()
        budget  = _OutputBudget()
        total   = 0

        for _ in range(MAX_TOTAL_IMAGE_BYTES // MAX_IMAGE_BYTES):
            total, exceeded = manager._process_data_message(
                {"image/png": encoded},
                result,
                budget,
                total,
                include_text=False,
            )
            assert exceeded is False
        total, exceeded = manager._process_data_message(
            {"image/png": encoded},
            result,
            budget,
            total,
            include_text=False,
        )

        assert exceeded is True
        assert total == MAX_TOTAL_IMAGE_BYTES
        assert len(result.images) == 2
        assert "图片输出超过" in result.error

    def test_image_decode_rejects_size_and_pixel_bombs(self, tmp_path):
        from plugins.jupyter.jupyter_config import MAX_IMAGE_BYTES, MAX_IMAGE_PIXELS
        from plugins.jupyter.jupyter_manager import JupyterKernelManager

        manager   = JupyterKernelManager(tmp_path / "jupyter")
        oversized = "A" * ((((MAX_IMAGE_BYTES + 2) // 3) * 4) + 4)
        assert manager._decode_image(oversized) is None

        png     = _valid_png(3, 2)
        encoded = base64.b64encode(png).decode("ascii")
        assert manager._decode_image(encoded) == png

        side         = int(MAX_IMAGE_PIXELS**0.5)
        within_limit = _grayscale_png(side, side)
        assert side * side <= MAX_IMAGE_PIXELS
        assert manager._decode_image(base64.b64encode(within_limit).decode("ascii")) == within_limit
        over_limit = _grayscale_png(side + 1, side + 1)
        assert (side + 1) * (side + 1) > MAX_IMAGE_PIXELS
        assert manager._decode_image(base64.b64encode(over_limit).decode("ascii")) is None

    @pytest.mark.parametrize("mutation", ("crc", "trailing", "missing_iend"))
    def test_image_decode_rejects_structurally_invalid_png(self, tmp_path, mutation):
        from plugins.jupyter.jupyter_manager import JupyterKernelManager

        png = _valid_png()
        if mutation == "crc":
            damaged = bytearray(png)
            damaged[-1] ^= 1
            png = bytes(damaged)
        elif mutation == "trailing":
            png += b"trailing"
        else:
            png = png[: -len(_png_chunk(b"IEND", b""))]

        manager = JupyterKernelManager(tmp_path / "jupyter")
        assert manager._decode_image(base64.b64encode(png).decode("ascii")) is None
        assert manager._decode_image(None) is None

    @pytest.mark.asyncio
    async def test_execute_handler_returns_validated_png_as_inline_segment(
        self,
        tmp_path,
        kernel_backend,
    ):
        from plugins.jupyter import main as jupyter_main

        png                      = _valid_png()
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
            PluginRequest(command="jupyter", args="print('image')", event={}), context
        )

        image_segments = [segment for segment in response if segment["type"] == "image"]
        assert image_segments == [
            {
                "type": "image",
                "data": {"file": "base64://" + base64.b64encode(png).decode("ascii")},
            }
        ]

    @pytest.mark.asyncio
    async def test_manual_kernel_start_can_register_idle_monitor(self, tmp_path):
        from plugins.jupyter.jupyter_manager import JupyterKernelManager

        manager = JupyterKernelManager(tmp_path / "jupyter")
        manager._km = SimpleNamespace(is_alive=lambda: True)
        manager.ensure_idle_monitor()

        assert manager._shutdown_task is not None
        manager._shutdown_task.cancel()
        await asyncio.gather(manager._shutdown_task, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_help_does_not_require_optional_dependency(self, monkeypatch, tmp_path):
        from plugins.jupyter import jupyter_manager
        from plugins.jupyter import main as jupyter_main

        monkeypatch.setitem(sys.modules, "jupyter_client", None)
        monkeypatch.setattr(jupyter_manager, "JUPYTER_AVAILABLE", False)
        monkeypatch.setattr(jupyter_manager, "IMPORT_ERROR", None)
        monkeypatch.setattr(jupyter_manager, "KernelManager", None)
        monkeypatch.setattr(jupyter_main, "_DEPENDENCY_PROBED", False)
        context = SimpleNamespace(data_dir=tmp_path)

        main_help = await jupyter_main.handle(
            PluginRequest(command="jupyter", args="help", event={}), context
        )
        kernel_help = await jupyter_main.handle(
            PluginRequest(command="jupyter_kernel", args="help", event={}), context
        )

        assert "Jupyter" in text_segments_text(main_help)
        assert "内核" in text_segments_text(kernel_help)
        # 依赖探测一旦运行，缺失的 jupyter_client 会留下导入错误；帮助命令不应触发探测。
        assert jupyter_manager.IMPORT_ERROR is None

    @pytest.mark.asyncio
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
            PluginRequest(
                text="for i in range(2):\n    print(i)", event={}, active_session=session
            ),
            context,
        )

        assert session.get("code_buffer") == ["for i in range(2):", "    print(i)"]

    @pytest.mark.asyncio
    async def test_repl_rejects_foreign_session_before_reading_its_state(self, tmp_path):
        from plugins.jupyter import main as jupyter_main

        class ForeignSession:
            plugin_name = "another_plugin"

            def get(self, *_args):
                raise AssertionError("foreign session state must not be read")

        context = SimpleNamespace(
            get_session=lambda: asyncio.sleep(0, result=ForeignSession()),
            data_dir=tmp_path,
        )

        response = await jupyter_main._start_repl_session(context)
        assert "其他插件" in text_segments_text(response)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("success", (True, False))
    async def test_repl_execution_updates_state_only_after_success(
        self,
        tmp_path,
        kernel_backend,
        success,
    ):
        from plugins.jupyter import main as jupyter_main

        kernel_backend.responder = lambda _code: (
            [] if success else [{"msg_type": "error", "content": {"traceback": ["code failed"]}}]
        )
        original_lines = ["for i in range(2):", "    print(i)"]
        session        = Session(
            user_id     = 1,
            group_id    = 2,
            plugin_name = "jupyter",
            data        = {"code_buffer": list(original_lines), "execution_count": 7},
        )
        context = SimpleNamespace(
            data_dir=tmp_path,
            principal=PluginPrincipal(kind="user", user_id=1, group_id=2),
            request_id  = "req-repl",
            end_session = lambda: asyncio.sleep(0),
        )

        response = await jupyter_main.handle_session(
            PluginRequest(text="run", event={}, active_session=session), context
        )

        (kernel,) = kernel_backend.kernels
        assert kernel.client_instance.executed[-1] == "for i in range(2):\n    print(i)"
        assert session.get("code_buffer") == ([] if success else original_lines)
        assert session.get("execution_count") == (8 if success else 7)
        assert ("执行完成" if success else "缓冲区已保留") in text_segments_text(response)


def _session(
    lines: list[str] | object | None = None,
    execution_count: object          = 0,
    *,
    plugin_name: str = "jupyter",
) -> Session:
    return Session(
        user_id     = 1,
        group_id    = 2,
        plugin_name = plugin_name,
        data        = {
            "code_buffer"    : [] if lines is None else lines,
            "execution_count": execution_count,
        },
    )


class ReplContext:
    def __init__(self, tmp_path: Path, existing: object | None = None) -> None:
        self.data_dir = tmp_path
        self.principal = PluginPrincipal(kind="user", user_id=1, group_id=2)
        self.request_id                                      = "req-jupyter-contract"
        self.existing                                        = existing
        self.created: tuple[dict[str, object], float] | None = None
        self.end_calls                                       = 0

    async def get_session(self) -> object | None:
        return self.existing

    async def create_session(self, *, initial_data: dict[str, object], timeout: float) -> None:
        self.created = (initial_data, timeout)

    async def end_session(self) -> bool:
        self.end_calls += 1
        return True


def _remove_optional_dependency(monkeypatch: pytest.MonkeyPatch) -> None:
    """让 jupyter_client 的导入真实失败，并清掉插件已缓存的探测结果。"""

    monkeypatch.setitem(sys.modules, "jupyter_client", None)
    monkeypatch.setattr(manager_module, "JUPYTER_AVAILABLE", False)
    monkeypatch.setattr(manager_module, "IMPORT_ERROR", None)
    monkeypatch.setattr(manager_module, "KernelManager", None)
    monkeypatch.setattr(jupyter, "_DEPENDENCY_PROBED", False)


def test_execution_result_formats_all_fields_and_exactly_truncates() -> None:
    result = ExecutionResult(
        stdout         = " out ",
        stderr         = " warn ",
        result         = "42",
        error          = "failed",
        execution_time = 1.25,
    )
    rendered = result.format_output()
    assert "out" in rendered
    assert ">>> 42" in rendered
    assert "warn" in rendered
    assert "failed" in rendered
    assert "1.25s" in rendered

    oversized = ExecutionResult(stdout="x" * 10_000).format_output()
    assert len(oversized) == 2_000
    assert oversized.endswith("（输出已截断）")
    assert "⏱️" not in ExecutionResult(execution_time=float("nan")).format_output()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "expected"),
    (("start", "已启动"), ("restart", "已重启"), ("shutdown", "已关闭")),
)
async def test_kernel_lifecycle_actions_have_precise_success_messages(
    tmp_path: Path,
    kernel_backend: KernelBackend,
    action: str,
    expected: str,
) -> None:
    manager = JupyterKernelManager.get_instance(tmp_path, "user:1:group:2")
    if action != "start":
        manager.start_kernel()

    response = await jupyter.handle(
        PluginRequest(command="jupyter_kernel", args=action, event={}), ReplContext(tmp_path)
    )

    assert expected in text_segments_text(response)
    kernels = kernel_backend.kernels
    if action == "start":
        assert [kernel.alive for kernel in kernels] == [True]
        assert manager._shutdown_task is not None  # noqa: SLF001 - 启动后登记了空闲监视器。
    elif action == "restart":
        assert [kernel.alive for kernel in kernels] == [False, True]
        assert manager._shutdown_task is not None  # noqa: SLF001
    else:
        assert [kernel.alive for kernel in kernels] == [False]
        assert manager._shutdown_task is None  # noqa: SLF001 - 关闭后不再登记监视器。


@pytest.mark.asyncio
@pytest.mark.parametrize(("running", "marker"), ((True, "🟢"), (False, "⚫")))
async def test_kernel_status_marker_matches_state(
    tmp_path: Path,
    kernel_backend: KernelBackend,
    running: bool,
    marker: str,
) -> None:
    if running:
        JupyterKernelManager.get_instance(tmp_path, "user:1:group:2").start_kernel()
    response = await jupyter.handle(
        PluginRequest(command="jupyter_kernel", args="status", event={}), ReplContext(tmp_path)
    )
    assert text_segments_text(response).startswith(marker)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "action",
    ("start", "shutdown"),
)
async def test_failed_kernel_start_and_shutdown_have_distinct_outcomes(
    tmp_path: Path,
    kernel_backend: KernelBackend,
    action: str,
) -> None:
    request = PluginRequest(command="jupyter_kernel", args=action, event={})
    if action == "start":
        kernel_backend.fail_start = "private lifecycle detail"
        with pytest.raises(RuntimeError, match="启动内核失败"):
            await jupyter.handle(request, ReplContext(tmp_path))
        return
    JupyterKernelManager.get_instance(tmp_path, "user:1:group:2").start_kernel()
    kernel_backend.kernels[0].shutdown_fails = "private lifecycle detail"
    response = await jupyter.handle(request, ReplContext(tmp_path))
    assert "无法确认" in text_segments_text(response)
    assert "private lifecycle detail" not in text_segments_text(response)


@pytest.mark.asyncio
async def test_start_repl_creates_minimal_bounded_session(tmp_path: Path, kernel_backend) -> None:
    context = ReplContext(tmp_path)
    response = await jupyter.handle(PluginRequest(command="jupyter", args="repl"), context)
    assert context.created == (
        {"code_buffer": [], "execution_count": 0},
        REPL_SESSION_TIMEOUT,
    )
    assert "已启动" in text_segments_text(response)


@pytest.mark.asyncio
async def test_start_repl_reuses_valid_session_without_replacing_it(
    tmp_path: Path, kernel_backend
) -> None:
    existing = _session([f"line-{index}" for index in range(7)])
    context  = ReplContext(tmp_path, existing)
    response = await jupyter.handle(PluginRequest(command="jupyter", args="repl"), context)
    assert context.created is None
    assert "line-2" in text_segments_text(response)
    assert "line-0" not in text_segments_text(response)


@pytest.mark.asyncio
async def test_start_repl_discards_only_invalid_jupyter_session(
    tmp_path: Path, kernel_backend
) -> None:
    context = ReplContext(tmp_path, _session("corrupt"))
    response = await jupyter.handle(PluginRequest(command="jupyter", args="repl"), context)
    assert context.end_calls == 1
    assert context.created is not None
    assert "已启动" in text_segments_text(response)


@pytest.mark.asyncio
async def test_handle_session_management_actions_and_invalid_state(tmp_path: Path) -> None:
    context = ReplContext(tmp_path)
    session = _session(["print(1)"])

    assert "当前缓冲区" in text_segments_text(
        await jupyter.handle_session(
            PluginRequest(text="show", event={}, active_session=session), context
        )
    )
    assert "REPL 帮助" in text_segments_text(
        await jupyter.handle_session(
            PluginRequest(text="help", event={}, active_session=session), context
        )
    )
    assert "已清空" in text_segments_text(
        await jupyter.handle_session(
            PluginRequest(text="clear", event={}, active_session=session), context
        )
    )
    assert "缓冲区为空" in text_segments_text(
        await jupyter.handle_session(
            PluginRequest(text="show", event={}, active_session=session), context
        )
    )

    corrupt  = _session("corrupt")
    response = await jupyter.handle_session(
        PluginRequest(text="show", event={}, active_session=corrupt), context
    )
    assert context.end_calls == 1
    assert "状态无效" in text_segments_text(response)


@pytest.mark.asyncio
async def test_repl_reserved_word_with_leading_space_is_appended_as_code(tmp_path: Path) -> None:
    context = ReplContext(tmp_path)
    session = _session([])

    response = await jupyter.handle_session(
        PluginRequest(text=" run", event={}, active_session=session), context
    )

    assert "已添加" in text_segments_text(response)
    assert session.get("code_buffer") == [" run"]


@pytest.mark.asyncio
async def test_handle_session_returns_boundary_error_without_mutating_buffer(
    tmp_path: Path,
) -> None:
    context  = ReplContext(tmp_path)
    session  = _session([])
    response = await jupyter.handle_session(
        PluginRequest(text="x" * (MAX_REPL_LINE_CHARS + 1), event={}, active_session=session),
        context,
    )
    assert "单行不能超过" in text_segments_text(response)
    assert session.get("code_buffer") == []


@pytest.mark.asyncio
async def test_top_level_handle_dependency_and_input_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kernel_backend: KernelBackend,
) -> None:
    context = ReplContext(tmp_path)
    _remove_optional_dependency(monkeypatch)
    assert "依赖不可用" in text_segments_text(
        await jupyter.handle(PluginRequest(command="jupyter", args="print(1)", event={}), context)
    )
    assert "依赖不可用" in text_segments_text(
        await jupyter.handle(
            PluginRequest(command="jupyter_kernel", args="status", event={}), context
        )
    )

    monkeypatch.setattr(manager_module, "JUPYTER_AVAILABLE", True)
    monkeypatch.setattr(manager_module, "KernelManager", kernel_backend)
    assert "timeout" in text_segments_text(
        await jupyter.handle(PluginRequest(command="jupyter", args="-t nope", event={}), context)
    )
    assert "未知内核操作" in text_segments_text(
        await jupyter.handle(
            PluginRequest(command="jupyter_kernel", args="destroy", event={}), context
        )
    )


@pytest.mark.asyncio
async def test_top_level_handle_routes_repl_and_execute(
    tmp_path: Path,
    kernel_backend: KernelBackend,
) -> None:
    context                  = ReplContext(tmp_path)
    kernel_backend.responder = lambda code: [
        {"msg_type": "stream", "content": {"name": "stdout", "text": code}}
    ]
    assert "REPL 已启动" in text_segments_text(
        await jupyter.handle(PluginRequest(command="jupyter", args="repl", event={}), context)
    )
    assert "print(1)" in text_segments_text(
        await jupyter.handle(PluginRequest(command="jupyter", args="print(1)", event={}), context)
    )


@pytest.mark.asyncio
async def test_shutdown_skips_missing_dependency_and_reports_cleanup_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kernel_backend: KernelBackend,
) -> None:
    _remove_optional_dependency(monkeypatch)
    assert await jupyter.shutdown(None) is None
    assert kernel_backend.kernels == []

    monkeypatch.setattr(manager_module, "JUPYTER_AVAILABLE", True)
    monkeypatch.setattr(manager_module, "KernelManager", kernel_backend)
    JupyterKernelManager.get_instance(tmp_path, "user:1:group:2").start_kernel()
    kernel_backend.kernels[0].shutdown_fails = "private shutdown detail"
    with pytest.raises(RuntimeError, match="1 Jupyter kernel cleanup"):
        await jupyter.shutdown(None)
    assert kernel_backend.kernels[0].shutdown_calls == 1


@pytest.mark.asyncio
async def test_shutdown_success_cleans_up_registered_kernels_once(
    tmp_path: Path,
    kernel_backend: KernelBackend,
) -> None:
    JupyterKernelManager.get_instance(tmp_path, "user:1:group:2").start_kernel()

    await jupyter.shutdown(None)

    kernel = kernel_backend.kernels[0]
    assert kernel.shutdown_calls == 1
    assert kernel.alive is False
    assert JupyterKernelManager._instances == {}  # noqa: SLF001


@pytest.mark.asyncio
async def test_missing_dependency_probe_is_cached_until_plugin_init(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _remove_optional_dependency(monkeypatch)
    assert jupyter._dependencies_available() is False

    # 依赖随后装好，探测结果在插件重新 init 之前保持不变。
    installed               = ModuleType("jupyter_client")
    installed.KernelManager = KernelBackend()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "jupyter_client", installed)
    assert jupyter._dependencies_available() is False

    await jupyter.init(None)
    assert jupyter._dependencies_available() is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "code",
    ["x" * (MAX_CODE_CHARS + 1), "界" * (MAX_CODE_BYTES // 3 + 1)],
    ids=["characters", "utf8-bytes"],
)
async def test_oversized_code_is_rejected_before_starting_kernel(tmp_path, kernel_backend, code):
    reply = await jupyter.handle(PluginRequest(command="jupyter", args=code), ReplContext(tmp_path))
    assert "代码不能超过" in text_segments_text(reply)
    assert kernel_backend.kernels == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("lines", "count", "action", "reason"),
    [
        ([], 0, "run", "缓冲区为空"),
        (["print(1)"], MAX_REPL_EXECUTIONS, "run", "计数已达上限"),
        (["x"] * MAX_REPL_LINES, 0, "extra", "行"),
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


@pytest_asyncio.fixture
async def kernel_client(monkeypatch: pytest.MonkeyPatch):
    """依赖可用，内核由替身承担；用例结束时关掉全部内核。"""

    client = FakeKernelClient()
    install_kernel_backend(monkeypatch, lambda **_kwargs: FakeKernel(client))
    await JupyterKernelManager.shutdown_all_async()
    yield client
    await JupyterKernelManager.shutdown_all_async()


@pytest.mark.asyncio
async def test_jupyter_code_is_executed_but_only_fingerprinted_in_logs(
    kernel_client: FakeKernelClient,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    credential_name = "to" + "ken"
    code            = (
        f'{credential_name} = "{CODE_CANARY}"\n'
        r'path = "C:\private\analysis.ipynb"'
        "\nprint(token)"
    )
    kernel_client.responder = lambda _code: [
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
    assert kernel_client.executed[-1] == code
    assert "ok" in text_segments_text(response)
    assert code not in logged
    assert CODE_CANARY not in logged
    assert "analysis.ipynb" not in logged
    assert [event.fields["status"] for event in events] == ["started", "succeeded"]
    assert all(event.fields["payload"] == redacted_field(code) for event in events)


@pytest.mark.asyncio
async def test_jupyter_exception_body_stays_out_of_logs_and_public_response(
    kernel_client: FakeKernelClient,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    code                      = f'raise RuntimeError("{CODE_CANARY}")'
    detail                    = f"{JUPYTER_ERROR_CANARY} C:\\private\\kernel.json"
    kernel_client.fail_submit = detail
    context                   = SimpleNamespace(
        data_dir=tmp_path,
        principal=PluginPrincipal(kind="user", user_id=1, is_private=True),
        request_id="req-jupyter-error",
    )

    with caplog.at_level(logging.INFO):
        response = await jupyter_main._handle_execute(code, context)

    logged      = "\n".join(record.getMessage() for record in caplog.records)
    public_text = text_segments_text(response)
    assert public_error_reply(public_text)["request_id"] == "req-jupyter-error"
    assert detail not in public_text
    assert JUPYTER_ERROR_CANARY not in public_text
    assert CODE_CANARY not in logged
    assert JUPYTER_ERROR_CANARY not in logged
    assert "kernel.json" not in logged
    # 执行器异常留一条终态审计（异常类型和代码指纹），回复里的说明另记一条 public_error。
    events = logged_events(caplog, "execute")
    assert [event.fields["status"] for event in events] == ["started", "error"]
    assert events[-1].fields["error"] == "RuntimeError"
    assert events[-1].fields["payload"] == redacted_field(code)
    assert [event.fields["component"] for event in logged_events(caplog, "public_error")] == [
        "jupyter.execute"
    ]
