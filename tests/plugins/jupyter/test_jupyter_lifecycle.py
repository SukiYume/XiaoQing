from __future__ import annotations

import asyncio
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.interfaces import PluginPrincipal
from core.message import PluginRequest
from plugins.jupyter import jupyter_manager as manager_module
from plugins.jupyter import main as jupyter_main
from plugins.jupyter.jupyter_config import MAX_KERNEL_INSTANCES
from plugins.jupyter.jupyter_manager import JupyterKernelManager
from tests.helpers.jupyter_test_support import FakeKernel as BackendKernel


class FakeClient:
    def __init__(self, *, fail_start: bool = False, fail_ready: bool = False) -> None:
        self.fail_start = fail_start
        self.fail_ready = fail_ready
        self.started    = False
        self.stop_calls = 0

    def start_channels(self) -> None:
        self.started = True
        if self.fail_start:
            raise RuntimeError("start_channels failed")

    def wait_for_ready(self, timeout: float) -> None:
        assert timeout == 30
        if self.fail_ready:
            raise TimeoutError("kernel not ready")

    def stop_channels(self) -> None:
        self.stop_calls += 1

    def execute(self, _code: str) -> str:
        return "init-message"

    def get_iopub_msg(self, timeout: float) -> dict[str, Any]:
        del timeout
        return {
            "msg_type"     : "status",
            "content"      : {"execution_state": "idle"},
            "parent_header": {"msg_id": "init-message"},
        }


class FakeKernel:
    kernel_name = "python3"

    def __init__(
        self,
        client: FakeClient | None = None,
        *,
        fail_start: bool                                            = False,
        fail_client: bool                                           = False,
        fail_shutdown: bool                                         = False,
        block_start: tuple[threading.Event, threading.Event] | None = None,
    ) -> None:
        self.client_instance = client or FakeClient()
        self.fail_start      = fail_start
        self.fail_client     = fail_client
        self.fail_shutdown   = fail_shutdown
        self.block_start     = block_start
        self.alive           = False
        self.shutdown_calls  = 0
        self.cleanup_calls   = 0

    def start_kernel(self) -> None:
        self.alive = True
        if self.block_start is not None:
            entered, release = self.block_start
            entered.set()
            assert release.wait(timeout=2)
        if self.fail_start:
            raise RuntimeError("start_kernel failed")

    def client(self) -> FakeClient:
        if self.fail_client:
            raise RuntimeError("client failed")
        return self.client_instance

    def is_alive(self) -> bool:
        return self.alive

    def shutdown_kernel(self, now: bool = False) -> None:
        assert now is True
        self.shutdown_calls += 1
        if self.fail_shutdown:
            raise RuntimeError("shutdown failed")
        self.alive = False

    def cleanup_resources(self, restart: bool = False) -> None:
        assert restart is False
        self.cleanup_calls += 1


def _unexpected_kernel_factory(**_kwargs: Any) -> None:
    raise AssertionError("测试没有安装内核替身，不应启动真实内核")


@pytest.fixture(autouse=True)
def isolated_registry(monkeypatch: pytest.MonkeyPatch):
    with JupyterKernelManager._instances_lock:  # noqa: SLF001 - lifecycle isolation.
        previous_instances   = dict(JupyterKernelManager._instances)
        previous_quarantined = set(JupyterKernelManager._quarantined_instances)
        JupyterKernelManager._instances.clear()  # noqa: SLF001
        JupyterKernelManager._quarantined_instances.clear()  # noqa: SLF001
    monkeypatch.setattr(manager_module, "JUPYTER_AVAILABLE", True)
    monkeypatch.setattr(manager_module, "IMPORT_ERROR", None)
    # 内核类是第三方边界：默认换成一个会报错的工厂，需要启动内核的测试自己装替身，绝不拉起真实内核。
    monkeypatch.setattr(manager_module, "KernelManager", _unexpected_kernel_factory)
    monkeypatch.setattr(jupyter_main, "_DEPENDENCY_PROBED", False)
    yield
    with JupyterKernelManager._instances_lock:
        owned = (
            set(JupyterKernelManager._instances.values())
            | JupyterKernelManager._quarantined_instances
        )
    try:
        for instance in owned:
            instance.shutdown_kernel()
    finally:
        with JupyterKernelManager._instances_lock:
            JupyterKernelManager._instances.clear()
            JupyterKernelManager._instances.update(previous_instances)
            JupyterKernelManager._quarantined_instances.clear()
            JupyterKernelManager._quarantined_instances.update(previous_quarantined)


@pytest.mark.parametrize(
    ("stage", "client_kwargs", "kernel_kwargs"),
    [
        ("start", {}, {"fail_start": True}),
        ("client", {}, {"fail_client": True}),
        ("channels", {"fail_start": True}, {}),
        ("ready", {"fail_ready": True}, {}),
    ],
)
def test_every_post_construction_start_failure_rolls_back_all_resources(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
    client_kwargs: dict[str, bool],
    kernel_kwargs: dict[str, bool],
) -> None:
    client = FakeClient(**client_kwargs)
    kernel = FakeKernel(client, **kernel_kwargs)
    monkeypatch.setattr(manager_module, "KernelManager", lambda **_kwargs: kernel)
    manager = JupyterKernelManager(tmp_path)

    with pytest.raises(RuntimeError, match="启动内核失败"):
        manager.start_kernel()

    assert manager._km is None  # noqa: SLF001
    assert manager._kc is None  # noqa: SLF001
    assert kernel.shutdown_calls == 1
    assert kernel.cleanup_calls == 1
    if stage in {"channels", "ready"}:
        assert client.stop_calls == 1
    else:
        assert client.stop_calls == 0
    assert manager.broken is False
    assert manager.last_cleanup_report is not None
    assert manager.last_cleanup_report.orphan_confirmed_absent is True


def test_kernel_manager_constructor_failure_leaves_clean_retryable_instance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        manager_module,
        "KernelManager",
        lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("constructor failed")),
    )
    manager = JupyterKernelManager(tmp_path)

    with pytest.raises(RuntimeError, match="constructor failed"):
        manager.start_kernel()

    assert manager._km is None and manager._kc is None  # noqa: SLF001
    assert manager.broken is False
    assert manager.last_cleanup_report is not None
    assert manager.last_cleanup_report.orphan_confirmed_absent is True


def test_failed_start_can_retry_on_the_same_manager(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = FakeKernel(fail_start=True)
    second  = FakeKernel()
    kernels = iter((first, second))
    monkeypatch.setattr(manager_module, "KernelManager", lambda **_kwargs: next(kernels))
    manager = JupyterKernelManager(tmp_path)

    with pytest.raises(RuntimeError):
        manager.start_kernel()
    assert manager.start_kernel() is True

    assert manager.is_running is True
    assert manager._km is second  # noqa: SLF001


def test_start_does_not_publish_partial_kernel_before_ready(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered = threading.Event()
    release = threading.Event()
    kernel = FakeKernel(block_start=(entered, release))
    monkeypatch.setattr(manager_module, "KernelManager", lambda **_kwargs: kernel)
    manager = JupyterKernelManager(tmp_path)

    worker = threading.Thread(target=manager.start_kernel)
    worker.start()
    assert entered.wait(timeout=1)
    assert manager._km is None and manager._kc is None  # noqa: SLF001
    release.set()
    worker.join(timeout=2)

    assert not worker.is_alive()
    assert manager._km is kernel  # noqa: SLF001


def test_concurrent_start_creates_exactly_one_kernel(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[FakeKernel] = []

    def factory(**_kwargs: Any) -> FakeKernel:
        kernel         = FakeKernel()
        original_start = kernel.start_kernel

        def delayed_start() -> None:
            time.sleep(0.03)
            original_start()

        kernel.start_kernel = delayed_start  # type: ignore[method-assign]
        created.append(kernel)
        return kernel

    monkeypatch.setattr(manager_module, "KernelManager", factory)
    manager = JupyterKernelManager(tmp_path)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _index: manager.start_kernel(), range(4)))

    assert results == [True, True, True, True]
    assert len(created) == 1


def test_shutdown_continues_after_channel_failure(
    tmp_path: Path,
) -> None:
    class BrokenClient(FakeClient):
        def stop_channels(self) -> None:
            self.stop_calls += 1
            raise RuntimeError("channel cleanup failed")

    client       = BrokenClient()
    kernel       = FakeKernel(client)
    kernel.alive = True
    manager      = JupyterKernelManager(tmp_path)
    manager._km  = kernel  # noqa: SLF001
    manager._kc  = client  # noqa: SLF001

    manager.shutdown_kernel()

    assert client.stop_calls == 1
    assert kernel.shutdown_calls == 1
    assert kernel.cleanup_calls == 1
    assert manager._km is None and manager._kc is None  # noqa: SLF001
    assert manager.last_cleanup_report is not None
    assert manager.last_cleanup_report.channels_stopped is False


def test_shutdown_failure_uses_provisioner_kill_fallback(
    tmp_path: Path,
) -> None:
    kernel = FakeKernel(fail_shutdown=True)
    kernel.alive = True

    class Provisioner:
        def __init__(self) -> None:
            self.calls = 0

        async def kill(self, restart: bool = False) -> None:
            assert restart is False
            self.calls += 1
            kernel.alive = False

    provisioner        = Provisioner()
    kernel.provisioner = provisioner  # type: ignore[attr-defined]
    manager            = JupyterKernelManager(tmp_path)
    manager._km        = kernel  # noqa: SLF001
    manager._kc        = kernel.client_instance  # noqa: SLF001

    manager.shutdown_kernel()

    assert provisioner.calls == 1
    assert manager.last_cleanup_report is not None
    assert manager.last_cleanup_report.orphan_confirmed_absent is True
    assert "provisioner.kill" in manager.last_cleanup_report.fallback_methods


def test_successful_shutdown_evicts_registered_instance(tmp_path: Path) -> None:
    owner        = "user-1"
    manager      = JupyterKernelManager.get_instance(tmp_path, owner)
    kernel       = FakeKernel()
    kernel.alive = True
    manager._km  = kernel  # noqa: SLF001
    manager._kc  = kernel.client_instance  # noqa: SLF001

    manager.shutdown_kernel()

    replacement = JupyterKernelManager.get_instance(tmp_path, owner)
    assert replacement is not manager
    assert manager.is_running is False


def test_restart_keeps_registered_manager_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner            = "user-1"
    manager          = JupyterKernelManager.get_instance(tmp_path, owner)
    old_kernel       = FakeKernel()
    old_kernel.alive = True
    manager._km      = old_kernel  # noqa: SLF001
    manager._kc      = old_kernel.client_instance  # noqa: SLF001
    new_kernel       = FakeKernel()
    monkeypatch.setattr(manager_module, "KernelManager", lambda **_kwargs: new_kernel)

    manager.restart_kernel()

    assert JupyterKernelManager.get_instance(tmp_path, owner) is manager
    assert old_kernel.alive is False
    assert new_kernel.alive is True


@pytest.mark.asyncio
async def test_shutdown_all_async_reports_a_kernel_that_will_not_stop_and_keeps_it_quarantined(
    tmp_path: Path,
) -> None:
    """关不掉的内核让关闭报错，并留在隔离名单里等下次清理；关得掉的照常移除。"""

    JupyterKernelManager.get_instance(tmp_path / "a", "user-1")
    stuck_manager = JupyterKernelManager.get_instance(tmp_path / "b", "user-2")
    stuck = FakeKernel(fail_shutdown=True)
    stuck.alive = True

    class Provisioner:
        process = SimpleNamespace(kill=lambda: (_ for _ in ()).throw(RuntimeError("kill failed")))

        def kill(self, restart: bool = False) -> None:
            del restart
            raise RuntimeError("provisioner kill failed")

    def private_kill() -> None:
        raise RuntimeError("private kill failed")

    stuck.provisioner  = Provisioner()  # type: ignore[attr-defined]
    stuck._kill_kernel = private_kill  # type: ignore[attr-defined]
    stuck_manager._km  = stuck  # noqa: SLF001
    stuck_manager._kc  = stuck.client_instance  # noqa: SLF001

    try:
        with pytest.raises(RuntimeError, match="1 Jupyter kernel cleanup"):
            await JupyterKernelManager.shutdown_all_async()

        assert JupyterKernelManager._instances == {}  # noqa: SLF001
        assert JupyterKernelManager._quarantined_instances == {stuck_manager}  # noqa: SLF001
    finally:
        stuck.fail_shutdown = False
        stuck_manager.shutdown_kernel()


def test_unconfirmed_orphan_marks_instance_broken_and_evicts_registry(
    tmp_path: Path,
) -> None:
    owner   = "user-1"
    manager = JupyterKernelManager.get_instance(tmp_path, owner)
    kernel = FakeKernel(fail_shutdown=True)
    kernel.alive = True

    class Provisioner:
        process = SimpleNamespace(kill=lambda: (_ for _ in ()).throw(RuntimeError("kill failed")))

        def kill(self, restart: bool = False) -> None:
            del restart
            raise RuntimeError("provisioner kill failed")

    kernel.provisioner = Provisioner()  # type: ignore[attr-defined]

    def private_kill() -> None:
        raise RuntimeError("private kill failed")

    kernel._kill_kernel = private_kill  # type: ignore[attr-defined]
    manager._km         = kernel  # noqa: SLF001
    manager._kc         = kernel.client_instance  # noqa: SLF001

    try:
        with pytest.raises(RuntimeError, match="无法确认"):
            manager.shutdown_kernel()

        assert manager.broken is True
        assert manager in JupyterKernelManager._quarantined_instances  # noqa: SLF001
        replacement = JupyterKernelManager.get_instance(tmp_path, owner)
        assert replacement is not manager
        assert replacement.broken is False
    finally:
        kernel.fail_shutdown = False
        manager.shutdown_kernel()


def test_shutdown_waits_for_inflight_start_then_leaves_no_kernel(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered = threading.Event()
    release = threading.Event()
    kernel = FakeKernel(block_start=(entered, release))
    monkeypatch.setattr(manager_module, "KernelManager", lambda **_kwargs: kernel)
    manager = JupyterKernelManager(tmp_path)

    start_thread = threading.Thread(target=manager.start_kernel)
    stop_thread = threading.Thread(target=manager.shutdown_kernel)
    start_thread.start()
    assert entered.wait(timeout=1)
    stop_thread.start()
    time.sleep(0.03)
    assert stop_thread.is_alive()
    release.set()
    start_thread.join(timeout=2)
    stop_thread.join(timeout=2)

    assert not start_thread.is_alive() and not stop_thread.is_alive()
    assert manager.is_running is False
    assert kernel.alive is False
    assert manager._km is None and manager._kc is None  # noqa: SLF001


@pytest.mark.asyncio
async def test_kernel_shutdown_command_does_not_claim_success_when_unconfirmed(
    tmp_path: Path,
) -> None:
    kernel = FakeKernel(fail_shutdown=True)
    kernel.alive = True
    manager      = JupyterKernelManager.get_instance(tmp_path, "user:1:group:2")
    manager._km  = kernel  # noqa: SLF001
    manager._kc  = kernel.client_instance  # noqa: SLF001
    context      = SimpleNamespace(
        data_dir=tmp_path,
        principal=PluginPrincipal(kind="user", user_id=1, group_id=2),
    )

    try:
        response = await jupyter_main.handle(
            PluginRequest(command="jupyter_kernel", args="shutdown", event={}), context
        )
    finally:
        kernel.fail_shutdown = False

    text = response[0]["data"]["text"]
    assert "无法确认" in text
    assert "内核已关闭" not in text
    assert manager.broken is True


@pytest.mark.asyncio
async def test_jupyter_status_keeps_loop_responsive(tmp_path):
    manager = JupyterKernelManager.get_instance(tmp_path, "user:1:private")
    acquired, release = (threading.Event(), threading.Event())

    def hold():
        with manager._lifecycle_lock:
            acquired.set()
            release.wait(3)

    thread = threading.Thread(target=hold)
    thread.start()
    assert await asyncio.to_thread(acquired.wait, 3)
    context = SimpleNamespace(
        data_dir=tmp_path, principal=PluginPrincipal(kind="user", user_id=1, is_private=True)
    )
    task = asyncio.create_task(jupyter_main._handle_kernel("status", context))
    try:
        await asyncio.sleep(0.02)
        assert not task.done()
    finally:
        release.set()
        await task
        thread.join()


def _alive_kernel(**extra: Any) -> SimpleNamespace:
    values = {
        "is_alive"        : lambda: True,
        "interrupt_kernel": lambda: None,
        "kernel_name"     : "python3",
        **extra,
    }
    return SimpleNamespace(**values)


def test_instance_registry_has_a_hard_process_bound(tmp_path: Path) -> None:
    for index in range(MAX_KERNEL_INSTANCES):
        JupyterKernelManager.get_instance(tmp_path / str(index), f"user-{index}")

    with pytest.raises(RuntimeError, match="instance limit"):
        JupyterKernelManager.get_instance(tmp_path / "overflow", "overflow")


@pytest.mark.asyncio
async def test_async_shutdown_cancels_idle_monitor_before_kernel_cleanup(tmp_path: Path) -> None:
    manager = JupyterKernelManager.get_instance(tmp_path, "user-1")
    kernel = BackendKernel(alive=True)
    manager._km            = kernel  # noqa: SLF001
    idle_task              = asyncio.create_task(asyncio.Event().wait())
    manager._shutdown_task = idle_task  # noqa: SLF001

    await JupyterKernelManager.shutdown_all_async()

    assert idle_task.cancelled()
    assert kernel.shutdown_calls == 1
    assert manager.is_running is False


def test_cleanup_retries_resource_cleanup_after_force_kill() -> None:
    alive         = True
    cleanup_calls = 0

    def is_alive() -> bool:
        return alive

    def shutdown_kernel(**_kwargs: Any) -> None:
        raise RuntimeError("shutdown failed")

    def cleanup_resources(**_kwargs: Any) -> None:
        nonlocal cleanup_calls
        cleanup_calls += 1
        raise RuntimeError("cleanup failed")

    def kill(**_kwargs: Any) -> None:
        nonlocal alive
        alive = False

    kernel = SimpleNamespace(
        is_alive          = is_alive,
        shutdown_kernel   = shutdown_kernel,
        cleanup_resources = cleanup_resources,
        provisioner=SimpleNamespace(kill=kill),
    )
    report = JupyterKernelManager._cleanup_kernel_resources(
        kernel,
        None,
        context="force-kill",
    )
    assert report.orphan_confirmed_absent is True
    assert cleanup_calls == 2
    assert "cleanup_resources_after_kill:RuntimeError" in report.errors


def test_status_reports_running_kernel_metadata(tmp_path: Path) -> None:
    manager = JupyterKernelManager(tmp_path)
    manager._km = _alive_kernel(kernel_name="python-test")  # noqa: SLF001
    manager._started_at      = manager_module.time.monotonic() - 3  # noqa: SLF001
    manager._execution_count = 4  # noqa: SLF001
    status                   = manager.get_status()
    assert status["running"] is True
    assert status["kernel_name"] == "python-test"
    assert status["execution_count"] == 4


def test_start_rejects_broken_or_unavailable_manager(tmp_path: Path, monkeypatch) -> None:
    manager         = JupyterKernelManager(tmp_path)
    manager._broken = True  # noqa: SLF001
    with pytest.raises(RuntimeError, match="已隔离"):
        manager.start_kernel()

    manager._broken = False  # noqa: SLF001
    # jupyter_client 是第三方依赖：让它的导入真实失败，走惰性导入的失败分支。
    monkeypatch.setitem(sys.modules, "jupyter_client", None)
    manager_module.JUPYTER_AVAILABLE = False
    manager_module.KernelManager     = None
    with pytest.raises(ImportError, match="依赖未加载"):
        manager.start_kernel()


def test_start_returns_immediately_for_live_kernel(tmp_path: Path) -> None:
    manager                          = JupyterKernelManager(tmp_path)
    manager._km                      = _alive_kernel()  # noqa: SLF001
    manager_module.JUPYTER_AVAILABLE = True
    manager_module.KernelManager     = lambda **_kwargs: (_ for _ in ()).throw(
        AssertionError("factory must not run")
    )
    assert manager.start_kernel() is True


def test_stale_resources_are_cleaned_before_new_kernel(tmp_path: Path) -> None:
    manager = JupyterKernelManager(tmp_path)
    stale   = SimpleNamespace(
        is_alive          = lambda: False,
        shutdown_kernel   = lambda **_kwargs: None,
        cleanup_resources = lambda **_kwargs: None,
    )
    manager._km = stale  # noqa: SLF001
    manager._kc = SimpleNamespace(stop_channels=lambda: None)  # noqa: SLF001

    class Client:
        def start_channels(self) -> None:
            return None

        def wait_for_ready(self, timeout: float) -> None:
            assert timeout == 30

        def execute(self, _code: str) -> str:
            return "init"

        def get_iopub_msg(self, timeout: float) -> dict[str, object]:
            return {
                "msg_type"     : "status",
                "content"      : {"execution_state": "idle"},
                "parent_header": {"msg_id": "init"},
            }

    kernel = SimpleNamespace(
        kernel_name  = "python3",
        start_kernel = lambda: None,
        client       = lambda: Client(),
        is_alive     = lambda: True,
    )
    manager_module.JUPYTER_AVAILABLE = True
    manager_module.KernelManager     = lambda **_kwargs: kernel

    assert manager.start_kernel() is True
    assert manager._km is kernel  # noqa: SLF001


def test_unconfirmed_stale_resources_quarantine_manager(tmp_path: Path) -> None:
    manager     = JupyterKernelManager(tmp_path)
    kernel      = SimpleNamespace()
    manager._km = kernel
    try:
        with pytest.raises(RuntimeError, match="旧 Jupyter kernel"):
            manager.start_kernel()
        assert manager.broken is True
    finally:
        kernel.is_alive = lambda: False
        manager.shutdown_kernel()


@pytest.mark.asyncio
async def test_idle_loop_closes_expired_kernel(tmp_path: Path, monkeypatch) -> None:
    manager = JupyterKernelManager(tmp_path)
    kernel = BackendKernel(alive=True)
    manager._km            = kernel  # noqa: SLF001
    manager._last_activity = 0  # noqa: SLF001

    async def no_wait(_seconds: float) -> None:
        return None

    monkeypatch.setattr(manager_module.asyncio, "sleep", no_wait)
    monkeypatch.setattr(manager_module.time, "monotonic", lambda: 1_000.0)
    await manager._check_idleness_loop()
    assert kernel.shutdown_calls == 1
    assert manager._km is None  # noqa: SLF001


@pytest.mark.asyncio
async def test_idle_loop_does_not_shutdown_an_active_execution(
    tmp_path: Path,
    monkeypatch,
) -> None:
    manager = JupyterKernelManager(tmp_path)
    kernel = BackendKernel(alive=True)
    manager._km            = kernel  # noqa: SLF001
    manager._last_activity = 0  # noqa: SLF001

    monkeypatch.setattr(manager_module.time, "monotonic", lambda: 1_000.0)

    await manager._execute_lock.acquire()  # noqa: SLF001 - 模拟仍在执行的长任务。
    shutdown_check = asyncio.create_task(manager._shutdown_if_expired())  # noqa: SLF001
    try:
        await asyncio.sleep(0)
        assert shutdown_check.done() is False
        manager._last_activity = 1_000.0  # noqa: SLF001 - 执行结束时刷新活动时间。
    finally:
        manager._execute_lock.release()  # noqa: SLF001

    assert await shutdown_check is False
    assert kernel.shutdown_calls == 0
    assert manager.is_running is True


@pytest.mark.asyncio
async def test_execute_contains_invalid_message_id_and_submit_failure(tmp_path: Path) -> None:
    def running_manager(path: Path) -> JupyterKernelManager:
        manager = JupyterKernelManager(path)
        alive   = True

        def shutdown_kernel(**_kwargs: Any) -> None:
            nonlocal alive
            alive = False

        manager._km = SimpleNamespace(  # noqa: SLF001
            is_alive          = lambda: alive,
            interrupt_kernel  = lambda: None,
            shutdown_kernel   = shutdown_kernel,
            cleanup_resources = lambda **_kwargs: None,
        )
        return manager

    manager = running_manager(tmp_path / "invalid-id")
    manager._kc = SimpleNamespace(execute=lambda _code: 123)  # noqa: SLF001
    result = await manager.execute("print(1)")
    assert result.success is False
    assert isinstance(result.failure, RuntimeError)
    assert manager.is_running is False
    await asyncio.sleep(0)  # 让关闭内核时取消的空闲监视器收尾。

    manager     = running_manager(tmp_path / "submit-error")
    manager._kc = SimpleNamespace(  # noqa: SLF001
        execute=lambda _code: (_ for _ in ()).throw(RuntimeError("private submit detail"))
    )
    result = await manager.execute("print(2)")
    assert result.success is False
    assert isinstance(result.failure, RuntimeError)
    assert "private submit detail" not in result.format_output()
    assert manager.is_running is False
    await asyncio.sleep(0)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ("restarted", "shutdown", "quarantined"))
async def test_interrupt_recovery_fallback_outcomes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    outcome: str,
) -> None:
    manager = JupyterKernelManager(tmp_path)
    kernel  = BackendKernel(
        alive=True, shutdown_fails="shutdown failed" if outcome == "quarantined" else None
    )
    manager._km = kernel
    manager._kc = SimpleNamespace(  # noqa: SLF001
        get_iopub_msg=lambda _timeout: (_ for _ in ()).throw(RuntimeError("read failed"))
    )

    def start_replacement(**_kwargs: Any) -> BackendKernel:
        if outcome != "restarted":
            raise RuntimeError("restart failed")
        return BackendKernel()

    monkeypatch.setattr(manager_module, "KernelManager", start_replacement)
    try:
        assert await manager._recover_after_interrupt("msg", audit_id="audit") == outcome
    finally:
        kernel.shutdown_fails = None
        manager.shutdown_kernel()


@pytest.mark.asyncio
async def test_failed_interrupt_still_runs_recovery(tmp_path: Path, monkeypatch) -> None:
    manager = JupyterKernelManager(tmp_path)
    manager._km = BackendKernel(alive=True, interrupt_fails="interrupt failed")  # noqa: SLF001
    manager._kc = SimpleNamespace(  # noqa: SLF001
        get_iopub_msg=lambda _timeout: (_ for _ in ()).throw(RuntimeError("read failed"))
    )
    monkeypatch.setattr(manager_module, "KernelManager", lambda **_kwargs: BackendKernel())
    assert await manager._interrupt_and_recover("msg", "audit") == "restarted"
