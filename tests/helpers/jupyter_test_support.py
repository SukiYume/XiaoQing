"""jupyter 插件测试共用的 jupyter_client 替身。

真实边界是第三方的 ``KernelManager``（启动、打断、关闭内核）和它给出的内核客户端（提交代码、
读取 iopub 消息）；插件的执行、取消、清理与输出整理都走真实代码。这里不在导入时加载任何
``plugins.jupyter`` 模块，调用方按自己的时机导入插件。
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from queue import Queue
from typing import Any
from unittest.mock import Mock

import pytest


class KernelBackend:
    """替换 ``KernelManager`` 类的工厂：每次启动内核产出一个替身，并记下来供测试查看。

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


def install_kernel_backend(
    monkeypatch: pytest.MonkeyPatch,
    factory: Callable[..., Any],
) -> None:
    """让插件认为 jupyter_client 可用，并用 ``factory`` 顶替第三方的 ``KernelManager`` 类。

    同时清掉插件缓存的依赖探测结果，使用例按这里装好的替身重新探测。
    """

    from plugins.jupyter import jupyter_manager
    from plugins.jupyter import main as jupyter_main

    monkeypatch.setattr(jupyter_manager, "JUPYTER_AVAILABLE", True)
    monkeypatch.setattr(jupyter_manager, "IMPORT_ERROR", None)
    monkeypatch.setattr(jupyter_manager, "KernelManager", factory)
    monkeypatch.setattr(jupyter_main, "_DEPENDENCY_PROBED", False)
