"""插件基础工具：消息段构建、外部文本清洗与预览截断、摘录核对、同步函数卸载与有界并发、递主动素材、
配置取值、JSON 读写与长消息拆分。

所有插件应该从这个模块导入基础功能。
"""

import asyncio
import base64
import inspect
import io
import json
import logging
import math
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, TypeVar, cast, overload
from urllib.parse import unquote, urlparse

from .atomic_store import AtomicJsonStore, atomic_write_bytes, atomic_write_text
from .constants import DEFAULT_BOT_NAME, MAX_MESSAGE_TEXT_LENGTH
from .interfaces import CompanionCapability, PluginContextProtocol
from .log import LogEvent
from .plugin_execution import offload_plugin_sync

# 类型别名
Segments = list[dict[str, Any]]
Event    = dict[str, Any]
T        = TypeVar("T")

logger = logging.getLogger(__name__)

_EXTERNAL_ANSI_PATTERN = re.compile(r"(?:\x1b\][^\x07]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~])")
# 与 ``has_control_characters(allow_formatting_whitespace=True, include_c1=True)`` 判定的是
# 同一组字符：这里用来替换，那边用来拒绝。
_EXTERNAL_CONTROL_PATTERN = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_WHITESPACE_PATTERN       = re.compile(r"\s+")


def has_control_characters(
    value: str,
    *,
    allow_formatting_whitespace: bool = False,
    include_c1: bool                  = False,
) -> bool:
    """判断文本是否含有调用方策略禁止的 C0、DEL 或 C1 控制字符。

    普通命令和 HTTP 字段默认拒绝 C0 与 DEL；允许正文排版时可放行制表、换行和回车，
    需要覆盖完整不可见控制区时再显式启用 C1，避免各插件复制略有差异的 ``ord`` 判定。
    """

    allowed = "\t\n\r" if allow_formatting_whitespace else ""
    for character in value:
        codepoint = ord(character)
        if codepoint < 32 and character not in allowed:
            return True
        if codepoint == 127 or include_c1 and 128 <= codepoint <= 159:
            return True
    return False


def _utf8_prefix(value: str, max_bytes: int) -> str:
    if len(value.encode("utf-8")) <= max_bytes:
        return value
    low, high = 0, len(value)
    while low < high:
        middle = (low + high + 1) // 2
        if len(value[:middle].encode("utf-8")) <= max_bytes:
            low = middle
        else:
            high = middle - 1
    return value[:low]


def _normalize_external_text(value: str, *, strip_ansi: bool, strip: bool) -> str:
    normalized = value.replace("\r\n", "\n").replace("\r", "\n")
    if strip_ansi:
        normalized = _EXTERNAL_ANSI_PATTERN.sub("", normalized)
    normalized = _EXTERNAL_CONTROL_PATTERN.sub(" ", normalized)
    normalized = normalized.encode("utf-8", errors="replace").decode("utf-8")
    return normalized.strip() if strip else normalized


def bounded_external_text(
    value: object,
    *,
    max_chars: int,
    max_bytes: int | None = None,
    default: str          = "",
    suffix: str           = "…",
    strip_ansi: bool      = True,
    strip: bool           = True,
    truncate: bool        = True,
) -> str:
    """Turn an untrusted scalar into visible text under character and UTF-8 budgets.

    Containers, booleans and non-finite floats are rejected instead of stringified.
    ANSI terminal sequences and C0/C1 controls are removed before either budget is
    measured. ``max_bytes`` defaults to ``max_chars * 4``, the UTF-8 worst case, so
    only a tighter byte budget needs to be passed. Set ``truncate=False`` for
    protocol fields where a partial value would be misleading. Those fields fall
    back to ``default`` instead.
    """

    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars <= 0:
        raise ValueError("max_chars must be a positive integer")
    if max_bytes is None:
        max_bytes = max_chars * 4
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
        raise ValueError("max_bytes must be a positive integer")
    if not isinstance(default, str) or not isinstance(suffix, str):
        raise TypeError("default and suffix must be strings")

    fallback = _normalize_external_text(default, strip_ansi=strip_ansi, strip=strip)
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        candidate = fallback
    elif isinstance(value, float) and not math.isfinite(value):
        candidate = fallback
    else:
        candidate = _normalize_external_text(str(value), strip_ansi=strip_ansi, strip=strip)
        if not candidate:
            candidate = fallback

    if len(candidate) <= max_chars and len(candidate.encode("utf-8")) <= max_bytes:
        return candidate
    if not truncate:
        candidate = fallback
        if len(candidate) <= max_chars and len(candidate.encode("utf-8")) <= max_bytes:
            return candidate

    bounded_suffix = _normalize_external_text(suffix, strip_ansi=True, strip=False)
    bounded_suffix = _utf8_prefix(bounded_suffix[:max_chars], max_bytes)
    char_budget    = max(0, max_chars - len(bounded_suffix))
    byte_budget    = max(0, max_bytes - len(bounded_suffix.encode("utf-8")))
    prefix         = _utf8_prefix(candidate[:char_budget], byte_budget)
    return prefix + bounded_suffix


def head_tail_preview(text: str, max_chars: int, *, marker: str) -> str:
    """Keep a bounded text preview with a marker between its head and tail."""

    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    remaining = max_chars - len(marker)
    if remaining <= 0:
        return text[:max_chars]
    head = (remaining + 1) // 2
    tail = remaining - head
    return text[:head] + marker + (text[-tail:] if tail else "")


def quote_in(quote: object, source: object) -> bool:
    """模型给的摘录是不是原文里一字不改的连续片段：去掉全部空白后比较，空摘录不算。

    记忆整理核对笔记的出处、agent 核对发起人对待批准项的回答，都用这一处。
    """

    needle = _WHITESPACE_PATTERN.sub("", str(quote or ""))
    return bool(needle) and needle in _WHITESPACE_PATTERN.sub("", str(source or ""))


# ============================================================
# 消息段构建
# ============================================================


def text(content: str) -> dict[str, Any]:
    """创建文本消息段"""
    return {"type": "text", "data": {"text": content}}


def _to_file_uri(file_path: str) -> str:
    """将本地文件路径转换为标准 file:// URI"""
    p = Path(file_path)
    if not p.is_absolute():
        p = p.resolve()
    return p.as_uri()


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
    """创建表情图片消息段。

    内部使用显式 `emoji` 段，发送到 OneBot 时再降级为兼容的 `image`
    + `sub_type=emoji`，避免在插件内部把表情包和普通图片折叠成同一语义。
    """
    data: dict[str, Any] = {"file": _to_file_uri(file_path)}
    summary_text         = str(summary or "").strip()
    if summary_text:
        data["summary"] = summary_text
    return {"type": "emoji", "data": data}


def image_url(url: str) -> dict[str, Any]:
    """创建图片消息段（网络URL）"""
    return {"type": "image", "data": {"file": url}}


def face(face_id: str | int) -> dict[str, Any]:
    """创建 QQ face 消息段"""
    return {"type": "face", "data": {"id": str(face_id)}}


def record(file_path: str) -> dict[str, Any]:
    """创建语音消息段（本地文件）"""
    return {"type": "record", "data": {"file": _to_file_uri(file_path)}}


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


def requester_user_id(context: Any, event: Mapping[str, Any]) -> int | None:
    """发起这条命令的用户 ID：先取 ``context.current_user_id``，没有再取事件里的 ``user_id``。

    不是正整数时返回 ``None``，由调用方决定怎么拒绝。
    """

    value = getattr(context, "current_user_id", None) or event.get("user_id")
    return value if type(value) is int and value > 0 else None


def segments(payload: Any) -> Segments:
    """
    将任意返回值转换为标准消息段列表。

    支持:
    - str: 转换为单个文本消息段
    - list: 直接返回
    - None: 返回空列表
    """
    if payload is None:
        return []
    if isinstance(payload, list):
        return payload
    if isinstance(payload, str):
        return [text(payload)]
    return []


def build_action(
    segs: Segments, user_id: int | None, group_id: int | None
) -> dict[str, Any] | None:
    """
    构建 OneBot action。

    根据 group_id 或 user_id 决定发送群消息还是私聊消息。
    """
    if not segs:
        return None
    if group_id is not None:
        return {"action": "send_group_msg", "params": {"group_id": group_id, "message": segs}}
    if user_id is not None:
        return {"action": "send_private_msg", "params": {"user_id": user_id, "message": segs}}
    return None


# ============================================================
# 异步工具
# ============================================================


async def run_sync(func: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """
    通过当前插件的有界执行 bulkhead 运行同步阻塞函数。

    用于包装 requests 等同步库的调用，避免阻塞事件循环，同时保留
    每插件并发/排队上限、跨插件公平性和卸载隔离语义。
    """
    return cast(T, await offload_plugin_sync(func, *args, **kwargs))


async def gather_bounded(
    awaitables: Iterable[Awaitable[T]],
    *,
    limit: int,
) -> list[T]:
    """并发等待一组任务，同时把实际运行数限制在 ``limit`` 内。

    调用方仍然得到与 ``asyncio.gather`` 相同的输入顺序和异常传播语义；
    这个 helper 只收敛插件反复实现的信号量包装，不负责吞掉或重排业务错误。
    """

    if type(limit) is not int or limit < 1:
        raise ValueError("limit must be a positive integer")

    semaphore = asyncio.Semaphore(limit)
    pending   = list(awaitables)

    async def bounded(awaitable: Awaitable[T]) -> T:
        async with semaphore:
            return await awaitable

    try:
        results = await asyncio.gather(*(bounded(awaitable) for awaitable in pending))
    except BaseException:
        # 输入协程归本函数所有：取消或失败时还在排队、从未启动的协程直接关闭，
        # 避免 "coroutine was never awaited" 警告和闭包引用被长期保留。
        for awaitable in pending:
            if inspect.iscoroutine(awaitable) and (
                inspect.getcoroutinestate(awaitable) == inspect.CORO_CREATED
            ):
                awaitable.close()
        raise
    return list(results)


# ============================================================
# 主动素材
# ============================================================

# 递或撤一条素材最多等几秒：账本只读写一个小文件，超时按没做成，来源插件照常运行。
COMPANION_TIMEOUT_SECONDS = 5.0
# 账本服务 companion.* 的提供方（core.models 的服务表里写定的所有者）。
COMPANION_PLUGIN = "xiaoqing_companion"


def has_companion(context: Any) -> bool:
    """此刻有没有账本可递：调用方声明了账本服务，账本插件也已加载（装了、启用了；没启用的插件不加载）。

    为假时没有账本，``offer_material`` 一定返回 ``None``。为真时 ``offer_material`` 返回 ``None`` 是账本在、
    这次没答上来（超时、出错、熔断），要等之后再递的来源据此区分两种情况。
    """

    capabilities = getattr(context, "capabilities", None)
    if getattr(capabilities, "companion", None) is None:
        return False
    return COMPANION_PLUGIN in context.list_plugins()


async def _call_companion(
    context: Any, method: str, payload: dict[str, Any], **fields: Any
) -> dict[str, Any] | None:
    """调用账本的开放服务 ``companion.<method>``，返回账本的回答；``fields`` 是日志里另带的字段。

    载荷写错时账本回 ``{"error": 说明}``，记一条警告（``companion.<method>_rejected``）后原样返回。
    没有声明、账本插件不在、超时或出错时是 ``None``（记一条 INFO，``companion.<method>_unavailable``），
    调用方照常运行，和没有账本时一样。
    """

    companion: CompanionCapability | None = getattr(
        getattr(context, "capabilities", None), "companion", None
    )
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
    number = float(value)
    if not math.isfinite(number):
        return default
    return min(maximum, max(minimum, number))


def resolve_bot_name(value: object) -> str:
    """配置里的 ``bot_name``：去掉首尾空白；为空或没配时用 ``DEFAULT_BOT_NAME``。"""
    return str(value or "").strip() or DEFAULT_BOT_NAME


# ============================================================
# 文件工具
# ============================================================


def ensure_dir(path: Path) -> None:
    """确保目录存在"""
    path.mkdir(parents=True, exist_ok=True)


@overload
def load_json(
    path: Path,
    default: None = None,
    *,
    raise_on_error: bool = False,
) -> dict[str, Any]: ...


@overload
def load_json(
    path: Path,
    default: T,
    *,
    raise_on_error: bool = False,
) -> T: ...


def load_json(
    path: Path,
    default: T | None = None,
    *,
    raise_on_error: bool = False,
) -> T | dict[str, Any]:
    """加载 JSON 文件"""
    fallback: T | dict[str, Any] = default if default is not None else {}
    try:
        return cast(
            T | dict[str, Any],
            AtomicJsonStore(path).read(fallback, raise_on_error=raise_on_error),
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        logger.error(LogEvent("json.parse_failed", file=path.name, error=exc))
        raise


def write_json(path: Path, data: Any) -> None:
    """写入 JSON 文件"""
    AtomicJsonStore(path).write(data)


# ============================================================
# 消息分段（长消息自动拆分）
# ============================================================


def split_message_segments(
    segs: Segments,
    max_length: int = MAX_MESSAGE_TEXT_LENGTH,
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

    total_len = sum(
        len(text)
        for seg in segs
        if isinstance(seg, dict)
        and seg.get("type") == "text"
        and isinstance(text := seg.get("data", {}).get("text"), str)
    )
    if total_len <= max_length:
        return [segs]

    chunks : list[Segments] = []
    current: Segments       = []
    current_text_length     = 0

    def flush() -> None:
        nonlocal current, current_text_length
        if current:
            chunks.append(current)
        current             = []
        current_text_length = 0

    for segment in segs:
        data = (
            segment.get("data")
            if isinstance(segment, dict) and segment.get("type") == "text"
            else None
        )
        # 非文本段与空文本段原样附着到当前块
        if not isinstance(data, dict) or not isinstance(text := data.get("text"), str) or not text:
            current.append(segment)
            continue

        remaining = text
        while remaining:
            if current_text_length >= max_length:
                flush()
            available = max_length - current_text_length
            if len(remaining) <= available:
                split_at = len(remaining)
            else:
                newline  = remaining.rfind("\n", 0, available)
                split_at = newline + 1 if newline >= 0 else available

            piece = remaining[:split_at]
            current.append({**segment, "data": {**data, "text": piece}})
            current_text_length += len(piece)
            remaining = remaining[split_at:]
            if remaining:
                flush()

    flush()
    return chunks or [segs]


__all__ = [
    # 消息段
    "text",
    "image",
    "emoji",
    "image_url",
    "face",
    "record",
    "qr_image",
    "requester_user_id",
    "segments",
    "build_action",
    "split_message_segments",
    "head_tail_preview",
    "file_uri_to_path",
    # 外部文本
    "bounded_external_text",
    "has_control_characters",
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
    "ensure_dir",
    "load_json",
    "atomic_write_bytes",
    "atomic_write_text",
    "write_json",
    # 类型
    "Segments",
    "Event",
    "PluginContextProtocol",
]
