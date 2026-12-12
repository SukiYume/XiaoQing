"""插件基础工具：消息段构建、同步函数卸载与有界并发、递主动素材、
配置取值、JSON 读写与长消息拆分。

所有插件应该从这个模块导入基础功能。
"""

import asyncio
import base64
import inspect
import io
import logging
import math
import re
from collections.abc import Awaitable, Iterable
from pathlib import Path
from typing import Any, TypeVar, cast, overload
from urllib.parse import unquote, urlparse

from core.sdk.address import PeerId, channel_name
from core.sdk.execution import offload_plugin_sync as run_sync
from core.sdk.interfaces import DeliveryTarget, PluginContextProtocol
from core.sdk.types import CanonicalAction, CanonicalSegment
from core.shared.atomic_store import AtomicJsonStore, atomic_write_bytes, atomic_write_text
from core.shared.constants import DEFAULT_BOT_NAME, MAX_MESSAGE_TEXT_LENGTH
from core.shared.log import LogEvent

# 类型别名
Segments = list[dict[str, Any]]
Event    = dict[str, Any]
T        = TypeVar("T")

logger = logging.getLogger(__name__)

# ============================================================
# 消息段构建
# ============================================================


def text(content: str) -> dict[str, Any]:
    """创建文本消息段"""
    return {"type": "text", "data": {"text": content}}


def _to_file_uri(file_path: str) -> str:
    """将本地文件路径转换为标准 file:// URI"""
    path = Path(file_path)
    return (path if path.is_absolute() else path.resolve()).as_uri()


def file_uri_to_path(value: str) -> Path | None:
    """把 ``file://`` URI 还原成本地路径；不是 file URI 时返回 ``None``。

    兼容常见写法：``file:///C:/x``、``file://C:/x``、``file://localhost/x`` 和 UNC
    ``file://server/share/x``。
    """

    parsed = urlparse(str(value or "").strip())
    if parsed.scheme.lower() != "file":
        return None
    host = unquote(parsed.netloc or "")
    path = unquote(parsed.path or "")
    if host.lower() == "localhost":
        host = ""
    if re.fullmatch(r"[A-Za-z]:", host) or (host and not path):
        path, host = host + path, ""
    if host:
        path = f"//{host}{path}"
    if re.match(r"^/[A-Za-z]:", path):
        path = path[1:]
    return Path(path) if path else None


def image(file_path: str) -> dict[str, Any]:
    """创建图片消息段（本地文件）"""
    return {"type": "image", "data": {"file": _to_file_uri(file_path)}}


def emoji(file_path: str, *, summary: str = "") -> dict[str, Any]:
    """创建带摘要的表情图片段。"""
    data: dict[str, Any] = {"file": _to_file_uri(file_path)}
    summary_text         = str(summary or "").strip()
    if summary_text:
        data["summary"] = summary_text
    return {"type": "emoji", "data": data}


def image_url(url: str) -> dict[str, Any]:
    """创建图片消息段（网络URL）"""
    return {"type": "image", "data": {"file": url}}


def sticker(sticker_id: str | int) -> dict[str, Any]:
    """创建内置表情段"""
    return {"type": "sticker", "data": {"format": "builtin", "id": str(sticker_id)}}


def audio(file_path: str) -> dict[str, Any]:
    """创建语音消息段（本地文件）"""
    return {"type": "audio", "data": {"file": _to_file_uri(file_path)}}


def qr_image(content: str) -> dict[str, Any]:
    """把一段文字做成二维码 PNG，返回 ``base64://`` 图片消息段。

    二维码库用到时才导入，缺少时抛 ``ImportError``，由调用方换成自己的提示。内容可能是登录
    凭据的一部分：这里不记日志，调用方也不应记录它。
    """

    import qrcode

    output = io.BytesIO()
    qrcode.make(content, box_size=6, border=4).save(output, format="PNG")
    return {
        "type": "image",
        "data": {"file": "base64://" + base64.b64encode(output.getvalue()).decode()},
    }


def segments(payload: Any) -> Segments:
    """将文本或段列表转换为标准消息段。"""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, str):
        return [text(payload)]
    return []


def build_action(
    segs: Segments, user_id: PeerId | None, group_id: PeerId | None, channel_id: str | None = None
) -> CanonicalAction | None:
    target_id = group_id if group_id is not None else user_id
    if not segs or target_id is None:
        return None
    channel = channel_name(channel_id)
    return CanonicalAction(
        channel_id=channel,
        kind="send_message",
        target=DeliveryTarget("group" if group_id is not None else "private", target_id, channel),
        segments=[CanonicalSegment.model_validate(segment) for segment in segs],
    )


async def send_sensitive_private(
    context: Any, recipient: PeerId, message: list[dict[str, Any]], channel_id: str | None = None
) -> bool | None:
    """给一个人私聊发敏感内容（登录二维码、验证提示）：动作带敏感标记，不进日志和聊天上下文。

    返回适配器明确给出的成败；结果不明是 ``None``，发送本身抛错算失败。
    """

    try:
        channel = channel_name(channel_id or getattr(context, "current_channel_id", None))
        action  = build_action(message, recipient, None, channel)
        if action is None:
            return False
        action.sensitive = True
        result           = await context.send_action(action)
        return result if result is True or result is False else None
    except Exception as exc:
        logger.warning(LogEvent("sensitive_private.send_failed", error=exc))
        return False


def build_file_upload(
    path: str,
    name: str,
    user_id: PeerId,
    group_id: PeerId | None = None,
    channel_id: str | None  = None,
) -> CanonicalAction:
    channel = channel_name(channel_id)
    target  = (
        DeliveryTarget("group", group_id, channel)
        if group_id is not None
        else DeliveryTarget("private", user_id, channel)
    )
    return CanonicalAction(
        channel_id=channel, kind="upload_file", target=target, file_path=path, file_name=name
    )


# ============================================================
# 异步工具
# ============================================================


async def gather_bounded(awaitables: Iterable[Awaitable[T]], *, limit: int) -> list[T]:
    """并发等待一组任务，同时把实际运行数限制在 ``limit`` 内。

    按输入顺序返回结果。首个错误或取消会终止并回收所有同批任务。
    这个 helper 只收敛插件反复实现的信号量包装，不负责吞掉或重排业务错误。
    """

    if type(limit) is not int or limit < 1:
        raise ValueError("limit must be a positive integer")

    pending               = list(awaitables)
    queue                 = enumerate(pending)
    results: dict[int, T] = {}
    failed                = False

    async def worker() -> None:
        nonlocal failed
        try:
            while not failed:
                current = next(queue, None)
                if current is None:
                    return
                index, operation = current
                results[index] = await operation
        except BaseException:
            failed = True
            raise

    tasks = [asyncio.create_task(worker()) for _ in range(min(limit, len(pending)))]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for _, unused in queue:
            if inspect.iscoroutine(unused):
                unused.close()
    return [results[i] for i in range(len(pending))]


# ============================================================
# 主动素材
# ============================================================

# 递或撤一条素材最多等几秒：账本只读写一个小文件，超时按没做成，来源插件照常运行。
COMPANION_TIMEOUT_SECONDS = 5.0


def has_companion(context: PluginContextProtocol) -> bool:
    companion = context.capabilities.companion
    return companion is not None and companion.available()


async def _call_companion(
    context: Any, method: str, payload: dict[str, Any], **fields: Any
) -> dict[str, Any] | None:
    """调用账本的开放服务 ``companion.<method>``，返回账本的回答；``fields`` 是日志里另带的字段。

    载荷写错时账本回 ``{"error": 说明}``，记一条警告（``companion.<method>_rejected``）后原样返回。
    没有声明、账本插件不在、超时或出错时是 ``None``（记一条 INFO，``companion.<method>_unavailable``），
    调用方照常运行，和没有账本时一样。
    """

    companion = getattr(getattr(context, "capabilities", None), "companion", None)
    if companion is None:
        return None
    try:
        result: dict[str, Any] | None = await asyncio.wait_for(
            getattr(companion, method)(payload), COMPANION_TIMEOUT_SECONDS
        )
    except Exception as exc:
        logger.info(LogEvent(f"companion.{method}_unavailable", **fields, error=exc))
        return None
    if result is not None and "error" in result:
        logger.warning(LogEvent(f"companion.{method}_rejected", **fields, reason=result["error"]))
    return result


async def offer_material(context: Any, payload: dict[str, Any]) -> dict[str, Any] | None:
    """把一件可以主动说的事递进 xiaoqing_companion 的账本，返回账本的回答。

    插件要在 ``plugin.json`` 的 ``uses_services`` 里声明 ``companion.offer``，载荷字段见
    xiaoqing_companion 的 README。收下是 ``{"accepted": True, "id": 编号}``；没收是
    ``{"accepted": False, "reason": ...}``（账本关着、重复、过期、到了上限），这是正常结果，不记日志。
    载荷写错、账本不可用时的处理见 ``_call_companion``，日志带着素材的 ``kind``。
    """

    return await _call_companion(context, "offer", payload, kind=payload.get("kind"))


async def retract_material(context: Any, payload: dict[str, Any]) -> dict[str, Any] | None:
    """撤回自己递进账本、还没被认领的一条素材（来源里这件事删了或改了，不该再说），返回账本的回答。

    插件要在 ``uses_services`` 里声明 ``companion.retract``；载荷是 ``{"scope", "dedupe_key"}``，回答是
    ``{"retracted": 撤掉的条数}``，聊天正在发的那条不撤。载荷写错、账本不可用时的处理和
    ``offer_material`` 一样，见 ``_call_companion``。
    """

    return await _call_companion(context, "retract", payload)


# ============================================================
# 配置取值
# ============================================================


def config_bool(value: Any, default: bool) -> bool:
    """配置里的开关：只认真正的布尔值，其他类型（包括 0/1 和字符串）一律用默认值。"""
    return value if isinstance(value, bool) else default


def config_int(value: Any, default: int, *, minimum: int, maximum: int) -> int:
    """配置里的整数：只认整数（布尔值不算），夹到 ``[minimum, maximum]``；其他类型用默认值。"""
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return min(maximum, max(minimum, value))


def config_float(value: Any, default: float, *, minimum: float, maximum: float) -> float:
    """配置里的小数：认整数和浮点数（布尔值不算），夹到范围内；其他类型和 NaN、无穷用默认值。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    if isinstance(value, float) and not math.isfinite(value):
        return default
    return float(min(maximum, max(minimum, value)))


def resolve_bot_name(value: object) -> str:
    """配置里的 ``bot_name``：去掉首尾空白；为空或没配时用 ``DEFAULT_BOT_NAME``。"""
    return str(value or "").strip() or DEFAULT_BOT_NAME


# ============================================================
# 文件工具
# ============================================================


@overload
def load_json(
    path: Path, default: None = None, *, raise_on_error: bool = False
) -> dict[str, Any]: ...


@overload
def load_json(path: Path, default: T, *, raise_on_error: bool = False) -> T: ...


def load_json(
    path: Path, default: T | None = None, *, raise_on_error: bool = False
) -> T | dict[str, Any]:
    """加载 JSON 文件"""
    fallback: T | dict[str, Any] = default if default is not None else {}
    return cast(
        T | dict[str, Any], AtomicJsonStore(path).read(fallback, raise_on_error=raise_on_error)
    )


def write_json(path: Path, data: Any) -> None:
    """写入 JSON 文件"""
    AtomicJsonStore(path).write(data)


# ============================================================
# 消息分段（长消息自动拆分）
# ============================================================


def split_message_segments(
    segs: Segments, max_length: int = MAX_MESSAGE_TEXT_LENGTH
) -> list[Segments]:
    """将过长文本拆成有界消息，同时保留混合消息段的顺序和唯一性。

    文本优先在当前长度范围内的最后一个换行符后切分，找不到换行符时按字符
    强制切分。图片、语音等非文本段不会复制或丢弃，而是按原顺序附着在相邻
    文本块中。所有文本拼回后与输入严格一致，包括边界处的换行符。

    """
    if type(max_length) is not int or max_length <= 0:
        raise ValueError("max_length must be a positive integer")
    if not segs:
        return [segs]

    chunks: list[Segments] = [[]]
    available              = max_length
    for segment in segs:
        data = (
            segment.get("data")
            if isinstance(segment, dict) and segment.get("type") == "text"
            else None
        )
        if (
            not isinstance(data, dict)
            or not isinstance(remaining := data.get("text"), str)
            or not remaining
        ):
            chunks[-1].append(segment)
            continue
        while remaining:
            if available == 0:
                chunks.append([])
                available = max_length
            end = len(remaining)
            if end > available:
                end = remaining.rfind("\n", 0, available) + 1 or available
            part = (
                segment
                if remaining is data["text"] and end == len(remaining)
                else {**segment, "data": {**data, "text": remaining[:end]}}
            )
            chunks[-1].append(part)
            available -= end
            remaining = remaining[end:]
            if remaining:
                available = 0
    return [segs] if len(chunks) == 1 else chunks


__all__ = [
    # 消息段
    "text",
    "image",
    "emoji",
    "image_url",
    "sticker",
    "audio",
    "qr_image",
    "segments",
    "build_action",
    "send_sensitive_private",
    "split_message_segments",
    "file_uri_to_path",
    # 异步工具
    "run_sync",
    "gather_bounded",
    # 主动素材
    "has_companion",
    "offer_material",
    "retract_material",
    # 配置取值
    "config_bool",
    "config_int",
    "config_float",
    "resolve_bot_name",
    # 文件工具
    "load_json",
    "atomic_write_bytes",
    "atomic_write_text",
    "write_json",
    # 类型
    "Segments",
    "Event",
    "PluginContextProtocol",
]
