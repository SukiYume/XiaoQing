"""管理隔离 Jupyter 内核、输出预算、取消恢复和资源回收。"""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from queue import Empty as QueueEmpty
from typing import Any, ClassVar

from core.shared.image_validation import (
    ImageValidationError,
    ImageValidationLimits,
    validate_image_bytes,
)
from core.shared.lifecycle import await_owned, to_thread_owned
from core.shared.log import LogEvent, log_scope
from core.shared.text import bounded_external_text

from .jupyter_config import (
    AUTO_SHUTDOWN_TIMEOUT,
    CHECK_INTERVAL,
    DEFAULT_TIMEOUT,
    KERNEL_START_TIMEOUT,
    MAX_IMAGE_BYTES,
    MAX_IMAGE_PIXELS,
    MAX_IMAGES,
    MAX_KERNEL_INSTANCES,
    MAX_OUTPUT_BYTES,
    MAX_OUTPUT_LENGTH,
    MAX_TOTAL_IMAGE_BYTES,
)

_TRUNCATION_SUFFIX = "\n…（输出已截断）"


@dataclass(slots=True)
class ExecutionResult:
    """一次内核执行的内存结果；图片必须是已验证 PNG 字节。

    ``failure`` 是执行器自身出的异常（不是用户代码报错）：插件入口记审计日志，并把 ``error``
    换成公开错误说明（原因、类型、位置和 request id），异常消息不展示。
    """

    success       : bool = True
    stdout        : str  = ""
    stderr        : str  = ""
    result        : str  = ""
    images        : list[bytes] = field(default_factory=list)
    error         : str                  = ""
    execution_time: float                = 0.0
    failure       : BaseException | None = None

    def format_output(self) -> str:
        """合并标准流、表达式结果和错误，并严格限制最终字符数。"""

        parts: list[str] = []
        if self.stdout:
            parts.append(self.stdout.strip())
        if self.result and self.result != "None":
            parts.append(f">>> {self.result}")
        if self.stderr:
            parts.append(f"⚠️ {self.stderr.strip()}")
        if self.error:
            parts.append(f"❌ {self.error}")
        if self.execution_time > 0:
            parts.append(f"\n⏱️ {self.execution_time:.2f}s")

        output = "\n".join(parts) if parts else "(无输出)"
        return bounded_external_text(
            output, max_chars=MAX_OUTPUT_LENGTH, suffix=_TRUNCATION_SUFFIX, strip=False
        )


log = logging.getLogger(__name__)

_PNG_FORMAT_EXTENSIONS = {"PNG": ".png"}

# 可选依赖允许安装后重试，因此失败状态不是永久缓存。
JUPYTER_AVAILABLE         = False
IMPORT_ERROR : str | None = None
KernelManager: Any | None = None
_IMPORT_LOCK              = threading.Lock()


def validate_png_bytes(image_data: bytes) -> bool:
    """通过共享图片边界完整解码一张有界、非动画 PNG。"""

    try:
        validate_image_bytes(
            image_data,
            limits=ImageValidationLimits(
                max_bytes=MAX_IMAGE_BYTES, max_pixels=MAX_IMAGE_PIXELS, max_frames=1
            ),
            format_extensions = _PNG_FORMAT_EXTENSIONS,
            expected_format   = "PNG",
            allow_animation   = False,
        )
    except ImageValidationError:
        return False
    return True


@dataclass(slots=True)
class _OutputBudget:
    """在 stdout、stderr、表达式结果和 traceback 之间共享字节预算。"""

    used_bytes: int = 0

    def append(
        self, result: ExecutionResult, field: str, value: object, separator: str = ""
    ) -> bool:
        remaining = MAX_OUTPUT_BYTES - self.used_bytes
        # 多看一个 UTF-8 字符，区分恰好用完和确实溢出；只把完整字符写进结果。
        text = bounded_external_text(
            separator + str(value or ""),
            max_chars = remaining + 4,
            max_bytes = remaining + 4,
            suffix    = "",
            strip     = False,
        )
        encoded = text.encode("utf-8")
        kept = encoded[:remaining].decode("utf-8", errors="ignore")
        setattr(result, field, getattr(result, field) + kept)
        self.used_bytes += len(kept.encode("utf-8"))
        if len(encoded) <= remaining:
            return False
        result.success = False
        result.error   = f"输出超过 {MAX_OUTPUT_BYTES} 字节安全上限，已中断内核"
        return True


@dataclass(slots=True)
class _ExecutionState:
    """一次执行的进度；取消时据此判断内核停在哪一步、要不要中断。

    ``msg_id`` 和 ``settled`` 由线程里的提交、读取写入，取消清理在这些线程结束后才读它们。
    """

    kernel_was_running: bool
    msg_id            : str | None = None
    # 已看到本次执行的 idle 消息，或中断恢复已经走完：内核不再被这次执行占用。
    settled: bool = False


def lazy_import_jupyter() -> None:
    """线程安全地惰性导入唯一实际使用的同步 KernelManager。"""

    global IMPORT_ERROR, JUPYTER_AVAILABLE, KernelManager
    with _IMPORT_LOCK:
        if JUPYTER_AVAILABLE and KernelManager is not None:
            return
        try:
            from jupyter_client import KernelManager as imported_manager
        except ImportError as exc:
            JUPYTER_AVAILABLE = False
            IMPORT_ERROR      = str(exc)
            KernelManager     = None
            return
        KernelManager     = imported_manager
        IMPORT_ERROR      = None
        JUPYTER_AVAILABLE = True


class JupyterKernelManager:
    _instances            : ClassVar[dict[str, JupyterKernelManager]] = {}
    _quarantined_instances: ClassVar[set[JupyterKernelManager]]       = set()
    _instances_lock                                                   = threading.Lock()

    def __init__(self) -> None:
        self._km: Any | None           = None
        self._kc: Any | None           = None
        self._started_at: float | None = None
        self._execution_count          = 0
        self._execute_lock             = asyncio.Lock()
        self._lifecycle_lock           = threading.RLock()
        # 无法确认内核已退出时为 True：内核和客户端留着，只供再次尝试关闭。
        self._broken = False

        # 自动关闭相关
        self._last_activity                            = 0.0
        self._shutdown_task: asyncio.Task[None] | None = None
        self._loop: asyncio.AbstractEventLoop | None   = None

    @classmethod
    def get_instance(cls, owner_key: str) -> JupyterKernelManager:
        with cls._instances_lock:
            instance = cls._instances.get(owner_key)
            if instance is None or instance._broken:
                registered = set(cls._instances.values()) | cls._quarantined_instances
                if owner_key not in cls._instances and len(registered) >= MAX_KERNEL_INSTANCES:
                    raise RuntimeError("Jupyter kernel instance limit reached")
                instance = cls._instances[owner_key] = cls()
            return instance

    @classmethod
    def _unregister_locked(cls, instance: JupyterKernelManager) -> None:
        """从活动注册表摘掉实例；调用方必须持有 ``_instances_lock``。"""

        for key in [key for key, value in cls._instances.items() if value is instance]:
            cls._instances.pop(key, None)

    @classmethod
    async def shutdown_all_async(cls) -> None:
        with cls._instances_lock:
            instances = list(dict.fromkeys([*cls._instances.values(), *cls._quarantined_instances]))
            cls._instances.clear()
            cls._quarantined_instances.clear()
        tasks = [instance._shutdown_task for instance in instances if instance._shutdown_task]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        results = await asyncio.gather(
            *(
                asyncio.to_thread(instance.shutdown_kernel, False, evict_instance=False)
                for instance in instances
            ),
            return_exceptions=True,
        )
        failures = [result for result in results if isinstance(result, BaseException)]
        if failures:
            for failure in failures:
                log.error(LogEvent("kernel.shutdown_all", status="error", error=failure))
            raise RuntimeError(f"{len(failures)} Jupyter kernel cleanup operation(s) failed")

    @property
    def is_running(self) -> bool:
        """检查内核是否运行中"""
        with self._lifecycle_lock:
            return not self._broken and self._km is not None and self._alive(self._km) is True

    @staticmethod
    def _alive(km: Any) -> bool | None:
        """内核进程是否还在；问不出来时返回 None。"""

        try:
            return bool(km.is_alive())
        except Exception:
            return None

    @classmethod
    def _release_kernel(cls, km: Any, kc: Any) -> str:
        """关通道、关内核、清资源，没退出再强杀；确认退出返回空串，否则返回各步的错误类型。"""

        errors: list[str] = []

        def attempt(stage: str, step: Callable[[], Any]) -> bool:
            try:
                step()
            except Exception as exc:
                errors.append(f"{stage}:{type(exc).__name__}")
                return False
            return True

        if kc is not None:
            attempt("stop_channels", kc.stop_channels)
        if km is None:
            return ""
        requested = attempt("shutdown_kernel", lambda: km.shutdown_kernel(now=True))
        attempt("cleanup_resources", lambda: km.cleanup_resources(restart=False))
        alive = cls._alive(km)
        if alive is False or (alive is None and requested):
            return ""

        # 清理都在工作线程里运行，provisioner 的协程接口就地限时跑完。
        attempt(
            "provisioner.kill",
            lambda: asyncio.run(asyncio.wait_for(km.provisioner.kill(restart=False), 5)),
        )
        deadline = time.monotonic() + 2.0
        while cls._alive(km) is not False:
            if time.monotonic() >= deadline:
                return ", ".join(errors) or "kernel is still alive"
            time.sleep(0.05)
        return ""

    def _mark_broken(self, km: Any, kc: Any) -> None:
        self._broken = True
        self._km     = km
        self._kc     = kc
        with self._instances_lock:
            self._unregister_locked(self)
            self._quarantined_instances.add(self)
        log.error(
            LogEvent("kernel.cleanup", status="quarantined", reason_code="cleanup_incomplete")
        )

    async def _check_idleness_loop(self) -> None:
        """后台任务：每隔 ``CHECK_INTERVAL`` 在没有执行占用时检查空闲时间，超时就关闭内核。"""

        # 监视器由某个请求首次启动，之后服务这个内核的所有请求，日志不属于任何一个。
        with log_scope(None):
            while await asyncio.to_thread(lambda: self.is_running):
                await asyncio.sleep(CHECK_INTERVAL)
                async with self._execute_lock:
                    # is_running 要拿线程锁并探测内核进程；启动、重启持锁期间不能卡住事件循环。
                    if not await asyncio.to_thread(lambda: self.is_running):
                        break
                    if time.monotonic() - self._last_activity > AUTO_SHUTDOWN_TIMEOUT:
                        log.info(LogEvent("kernel.idle_shutdown", status="started"))
                        await to_thread_owned(self.shutdown_kernel, False)
                        break

    def ensure_idle_monitor(self) -> None:
        self._loop = asyncio.get_running_loop()
        if self._shutdown_task is None or self._shutdown_task.done():
            self._shutdown_task = asyncio.create_task(self._check_idleness_loop())

    def get_status(self) -> dict[str, Any]:
        """获取内核状态"""
        with self._lifecycle_lock:
            if not self.is_running:
                return {"running": False, "message": "内核未启动"}
            uptime = time.monotonic() - self._started_at if self._started_at else 0.0
            return {
                "running": True,
                "message": f"内核运行中 (已执行 {self._execution_count} 次, 运行 {uptime:.0f}s)",
            }

    def start_kernel(self, kernel_name: str = "python3") -> None:
        """启动内核；已经在运行时直接返回。"""
        with self._lifecycle_lock:
            if self._broken:
                raise RuntimeError("Jupyter manager 已隔离，必须重新获取实例")

            lazy_import_jupyter()
            factory = KernelManager
            if not JUPYTER_AVAILABLE or factory is None:
                raise ImportError(f"Jupyter 依赖未加载: {IMPORT_ERROR}")
            if self.is_running:
                return

            stale_km, stale_kc = self._km, self._kc
            self._km = self._kc = None
            if left := self._release_kernel(stale_km, stale_kc):
                self._mark_broken(stale_km, stale_kc)
                raise RuntimeError(f"旧 Jupyter kernel 无法确认退出；实例已隔离。{left}")

            km: Any | None = None
            kc: Any | None = None
            deadline       = time.monotonic() + KERNEL_START_TIMEOUT
            try:
                km = factory(kernel_name=kernel_name)
                km.start_kernel()
                kc = km.client()
                kc.start_channels()
                kc.wait_for_ready(timeout=deadline - time.monotonic())
                self._initialize_matplotlib(kc, deadline)
            except Exception as exc:
                if left := self._release_kernel(km, kc):
                    self._mark_broken(km, kc)
                raise RuntimeError(f"启动内核失败: {exc}; cleanup: {left or 'done'}") from exc

            # ready 与内联后端初始化全部成功后，才发布可复用实例。
            self._km              = km
            self._kc              = kc
            self._started_at      = time.monotonic()
            self._execution_count = 0
            self._last_activity   = time.monotonic()

    @staticmethod
    def _initialize_matplotlib(kc: Any, deadline: float) -> None:
        """在发布内核前等待可选 matplotlib 初始化消息完整收敛，最晚等到启动期限 ``deadline``。"""

        init_code = """
import warnings
warnings.filterwarnings('ignore')

try:
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    plt.ioff()

    try:
        from IPython import get_ipython
        ipython = get_ipython()
        if ipython:
            ipython.run_line_magic('matplotlib', 'inline')
    except Exception:
        pass
except ImportError:
    pass
"""
        msg_id = str(kc.execute(init_code))
        while time.monotonic() < deadline:
            try:
                message = kc.get_iopub_msg(timeout=0.2)
            except (TimeoutError, QueueEmpty):
                continue
            if JupyterKernelManager._is_matching_idle(message, msg_id):
                return
        raise TimeoutError("Jupyter kernel initialization did not become idle")

    def shutdown_kernel(
        self, cancel_idle_task: bool = True, *, evict_instance: bool = True
    ) -> None:
        """关闭内核"""
        with self._lifecycle_lock:
            if cancel_idle_task and self._shutdown_task and not self._shutdown_task.done():
                task = self._shutdown_task
                if self._loop and self._loop.is_running():
                    self._loop.call_soon_threadsafe(task.cancel)
                else:
                    task.cancel()
            self._shutdown_task = None
            self._loop          = None

            km, kc = self._km, self._kc
            self._km = self._kc = None
            self._started_at      = None
            self._execution_count = 0
            if left := self._release_kernel(km, kc):
                self._mark_broken(km, kc)
                raise RuntimeError(f"无法确认 Jupyter kernel 已退出: {left}")
            with self._instances_lock:
                if evict_instance:
                    self._unregister_locked(self)
                self._quarantined_instances.discard(self)

    def restart_kernel(self) -> None:
        """重启内核"""
        with self._lifecycle_lock:
            kernel_name = "python3" if self._km is None else self._km.kernel_name
            self.shutdown_kernel(cancel_idle_task=False, evict_instance=False)
            self.start_kernel(kernel_name)

    def interrupt_kernel(self) -> None:
        """中断当前执行中的代码，避免超时后继续占用内核状态。"""
        with self._lifecycle_lock:
            if self._km is not None and self.is_running:
                self._km.interrupt_kernel()

    @staticmethod
    def _is_matching_idle(message: dict[str, Any], msg_id: str) -> bool:
        return bool(
            message["msg_type"] == "status"
            and message["content"].get("execution_state") == "idle"
            and message["parent_header"].get("msg_id") == msg_id
        )

    def _require_client(self) -> Any:
        client = self._kc
        if client is None:
            raise RuntimeError("Jupyter kernel client is unavailable")
        return client

    def _submit(self, client: Any, code: str, state: _ExecutionState) -> None:
        state.msg_id = str(client.execute(code))

    def _read_iopub(self, client: Any, state: _ExecutionState, timeout: float) -> dict[str, Any]:
        message: dict[str, Any] = client.get_iopub_msg(timeout)
        if self._is_matching_idle(message, str(state.msg_id)):
            state.settled = True
        return message

    async def _shutdown_logged(self, operation: str, audit_id: str) -> None:
        """关闭内核；确认不了退出时实例已被隔离，这里只记日志。"""

        try:
            await to_thread_owned(self.shutdown_kernel)
        except Exception as exc:
            log.error(LogEvent(operation, status="quarantined", job_id=audit_id, error=exc))

    async def _recover(self, state: _ExecutionState, audit_id: str) -> None:
        """中断本次执行并让内核回到可用状态；调用方被取消时也等恢复走完。"""

        try:
            await await_owned(self._interrupt_and_recover(str(state.msg_id), audit_id))
        finally:
            state.settled = True

    async def _cancel_cleanup(self, state: _ExecutionState, audit_id: str) -> None:
        """调用方被取消后收尾：还没提交代码时只关掉这次新启动的内核，否则中断恢复。"""

        if state.settled:
            return
        if state.msg_id is not None:
            await self._recover(state, audit_id)
        elif not state.kernel_was_running and self.is_running:
            await self._shutdown_logged("cancel.new_kernel_shutdown", audit_id)

    def _process_data_message(
        self,
        data: dict[str, Any],
        result: ExecutionResult,
        budget: _OutputBudget,
        total_image_bytes: int,
        *,
        include_text: bool,
    ) -> tuple[int, bool]:
        if "image/png" in data and len(result.images) < MAX_IMAGES:
            image = self._decode_image(data["image/png"])
            if image is not None:
                if total_image_bytes + len(image) > MAX_TOTAL_IMAGE_BYTES:
                    result.error   = f"图片输出超过 {MAX_TOTAL_IMAGE_BYTES} 字节安全上限，已中断内核"
                    result.success = False
                    return total_image_bytes, True
                result.images.append(image)
                total_image_bytes += len(image)
        exceeded = (
            include_text
            and "text/plain" in data
            and budget.append(result, "result", data["text/plain"], "\n" if result.result else "")
        )
        return total_image_bytes, exceeded

    def _process_iopub_message(
        self,
        message: dict[str, Any],
        msg_id: str,
        result: ExecutionResult,
        budget: _OutputBudget,
        total_image_bytes: int,
    ) -> tuple[str, int]:
        """只处理当前执行的内核消息，超出共享预算时通知调用方中断并恢复。"""
        if message["parent_header"].get("msg_id") != msg_id:
            return "continue", total_image_bytes
        kind     = message["msg_type"]
        content  = message["content"]
        exceeded = False
        if kind == "stream":
            exceeded = budget.append(result, content["name"], content["text"])
        elif kind in ("display_data", "execute_result"):
            data = content["data"]
            # display_data 有图片时，text/plain 只是该图的替代说明。
            include_text = kind == "execute_result" or "image/png" not in data
            total_image_bytes, exceeded = self._process_data_message(
                data, result, budget, total_image_bytes, include_text=include_text
            )
        elif kind == "error":
            result.success = False
            result.error   = ""
            for index, line in enumerate(content["traceback"]):
                if budget.append(result, "error", line, "\n" if index else ""):
                    exceeded = True
                    break
        elif kind == "status" and content.get("execution_state") == "idle":
            return "idle", total_image_bytes
        return ("limit" if exceeded else "continue"), total_image_bytes

    async def _collect_execution_messages(
        self,
        state: _ExecutionState,
        client: Any,
        result: ExecutionResult,
        timeout: float,
        started_at: float,
        audit_id: str,
    ) -> None:
        budget            = _OutputBudget()
        total_image_bytes = 0
        deadline          = started_at + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                result.error   = f"执行超时 ({timeout}s)"
                result.success = False
                await self._recover(state, audit_id)
                return
            try:
                message = await to_thread_owned(
                    self._read_iopub, client, state, min(remaining, 0.25)
                )
            except (TimeoutError, QueueEmpty):
                continue
            # PNG 解码与完整校验（单张最多 2000 万像素）放在工作线程里执行。
            action, total_image_bytes = await asyncio.to_thread(
                self._process_iopub_message,
                message,
                str(state.msg_id),
                result,
                budget,
                total_image_bytes,
            )
            if action == "continue":
                continue
            if action == "limit":
                await self._recover(state, audit_id)
            return

    async def execute(
        self, code: str, timeout: float = DEFAULT_TIMEOUT, *, audit_id: str = ""
    ) -> ExecutionResult:
        """执行代码，并在外部取消返回前收敛底层 kernel 工作。"""
        async with self._execute_lock:
            state = _ExecutionState(
                kernel_was_running=await asyncio.to_thread(lambda: self.is_running)
            )
            result     = ExecutionResult()
            started_at = time.monotonic()

            try:
                if not state.kernel_was_running:
                    await to_thread_owned(self.start_kernel)
                self._last_activity = time.monotonic()
                self.ensure_idle_monitor()
                started_at = time.monotonic()
                client     = self._require_client()
                await to_thread_owned(self._submit, client, code, state)
                await self._collect_execution_messages(
                    state, client, result, timeout, started_at, audit_id
                )
                self._execution_count += 1
            except asyncio.CancelledError:
                await await_owned(self._cancel_cleanup(state, audit_id))
                raise
            except Exception as exc:
                # 提交状态不确定：已知消息 ID 就中断恢复，否则直接关闭内核。
                if state.msg_id is not None:
                    await self._recover(state, audit_id)
                elif await asyncio.to_thread(lambda: self.is_running):
                    await self._shutdown_logged("execute.containment", audit_id)
                result.success = False
                result.failure = exc

            self._last_activity   = time.monotonic()
            result.execution_time = time.monotonic() - started_at
            return result

    async def _interrupt_and_recover(self, msg_id: str, audit_id: str) -> None:
        """中断内核并等本次执行的 idle 消息；等不到就重启，重启失败就关闭内核。"""

        try:
            await asyncio.to_thread(self.interrupt_kernel)
        except Exception as exc:
            log.error(LogEvent("kernel.interrupt", status="error", job_id=audit_id, error=exc))
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            try:
                message = await asyncio.to_thread(self._require_client().get_iopub_msg, 0.2)
            except (TimeoutError, QueueEmpty):
                continue
            except Exception:
                break
            if self._is_matching_idle(message, msg_id):
                return
        try:
            await asyncio.to_thread(self.restart_kernel)
        except Exception as exc:
            log.error(LogEvent("interrupt.restart", status="error", job_id=audit_id, error=exc))
            await self._shutdown_logged("interrupt.shutdown", audit_id)

    @staticmethod
    def _decode_image(base64_data: str) -> bytes | None:
        """在内存中严格解码一个有界 PNG。"""

        try:
            if len(base64_data) > ((MAX_IMAGE_BYTES + 2) // 3) * 4:
                return None
            image_data = base64.b64decode(base64_data, validate=True)
            return image_data if validate_png_bytes(image_data) else None
        except (ValueError, binascii.Error):
            return None
