"""
AI 对话插件 (Coze API)
提供与 AI 的对话功能
"""

import asyncio
import hashlib
import logging
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp

from core.sdk.interfaces import OwnerMigration, PluginContextProtocol
from core.sdk.message import PluginRequest
from core.sdk.plugin_base import Segments, load_json, run_sync, segments, write_json
from core.sdk.public_errors import log_public_error
from core.shared.atomic_store import keyed_path_lock
from core.shared.bounded_http import (
    JSON_MIME_POLICY,
    BodyLimits,
    BoundedHttpError,
    HttpStatusError,
    JsonLimits,
    aiohttp_request_bounded,
    parse_bounded_json,
)
from core.shared.lifecycle import DeferredCancellation, await_owned, await_owned_task
from core.shared.log import LogEvent
from core.shared.text import has_control_characters

log = logging.getLogger(__name__)

# ============================================================
# 常量配置
# ============================================================

COZE_API_URL               = "https://api.coze.com/v3/chat"
COZE_RETRIEVE_URL          = f"{COZE_API_URL}/retrieve"
COZE_MESSAGES_URL          = f"{COZE_API_URL}/message/list"
COZE_CANCEL_URL            = f"{COZE_API_URL}/cancel"
REQUEST_TIMEOUT            = 30  # 秒
POLL_INTERVAL_SECONDS      = 1.0
_CANCEL_TIMEOUT_SECONDS    = 3.0
MAX_QUERY_LENGTH           = 2000  # 最大查询长度
MAX_CONFIG_STRING_LENGTH   = 4096
MAX_DAILY_QUOTA            = 1_000_000
DEFAULT_DAILY_USER_LIMIT   = 20
DEFAULT_DAILY_GLOBAL_LIMIT = 100
_CHAT_STATUSES             = frozenset(
    {"created", "in_progress", "completed", "failed", "requires_action", "canceled"}
)
_PENDING_CHAT_STATUSES = frozenset({"created", "in_progress"})
_API_SEMAPHORE         = asyncio.Semaphore(2)
_COZE_BODY_LIMITS = BodyLimits(max_wire_bytes=2 * 1024 * 1024, max_decoded_bytes=4 * 1024 * 1024)
_COZE_JSON_LIMITS = JsonLimits(max_bytes=_COZE_BODY_LIMITS.max_decoded_bytes)
_QUOTA_LOCK     = asyncio.Lock()
_QUOTA_FILENAME = "chat_quota.json"

HELP_TEXT = """
💬 AI 对话助手

与 Coze 智能体进行单轮对话。

用法
/chat <问题>

别名
/gpt <问题>
/ai <问题>

帮助
/chat help

每位用户和全局调用量均受每日额度限制；远端失败不会消耗额度。
""".strip()


_ACTIVE: Counter[tuple[Path, str]] = Counter()


def migrate_owner(migration: OwnerMigration, *, context: PluginContextProtocol) -> int:
    path = _quota_path(context)
    migration.hold_async(_QUOTA_LOCK)
    if _ACTIVE[path, migration.alias]:
        raise ValueError("对话额度正在结算，请稍后再绑定。")
    migration.locks.enter_context(keyed_path_lock(path))
    usage      = _read_usage(path, _business_date(context))
    users      = usage["users"]
    count: int = users.pop(migration.alias, 0)
    if count and migration.merge:
        users[migration.primary] = users.get(migration.primary, 0) + count
        migration.json(path, usage)
    return count


class ChatQuotaExceeded(RuntimeError):
    """无法预留当日对话额度。"""


def _config_string(value: Any, *, allow_empty: bool = False) -> str | None:
    """验证会进入请求头、请求体或代理参数的配置字符串。"""

    if not isinstance(value, str) or value != value.strip():
        return None
    if not value:
        return "" if allow_empty else None
    if len(value) > MAX_CONFIG_STRING_LENGTH or has_control_characters(value):
        return None
    return value


def _quota_limit(config: Mapping[str, Any], key: str, default: int) -> int:
    """读取有界正整数配额，拒绝布尔值和隐式数值转换。"""

    value = config.get(key, default)
    if type(value) is not int or not 1 <= value <= MAX_DAILY_QUOTA:
        log.error(LogEvent("config.invalid", setting=key))
        raise ValueError(f"{key} 必须是 1 到 {MAX_DAILY_QUOTA} 的整数")
    return value


def _business_date(context: PluginContextProtocol) -> str:
    """从 Core 的配置时钟读取业务日期，避免插件再次解析全局时区。"""

    today: str = context.now().date().isoformat()
    return today


@dataclass(slots=True)
class _QuotaReservation:
    path  : Path
    window: str
    actor : str
    active: bool = True

    def commit(self) -> None:
        self.active = False
        key         = self.path, self.actor
        _ACTIVE[key] -= 1
        if not _ACTIVE[key]:
            del _ACTIVE[key]

    async def rollback(self) -> None:
        async with _QUOTA_LOCK:
            try:
                await run_sync(_rollback_quota_file, self.path, self.window, self.actor)
            finally:
                # 只有拿到状态锁后才结束预留，避免等待锁时取消导致额度永久泄漏。
                self.commit()


def _quota_path(context: PluginContextProtocol) -> Path:
    return context.data_dir / _QUOTA_FILENAME


def _read_usage(path: Path, window: str) -> dict[str, Any]:
    """读当日额度；文件不存在或是别的日期时从零开始，内容读不懂时抛错而不是把额度清零。"""

    usage = load_json(path, raise_on_error=True)
    return usage if usage.get("window") == window else {"window": window, "users": {}, "total": 0}


def _reserve_quota_file(
    path: Path, window: str, actor: str, per_user_limit: int, global_limit: int
) -> None:
    with keyed_path_lock(path):
        usage       = _read_usage(path, window)
        users       = usage["users"]
        actor_count = users.get(actor, 0)
        if actor_count >= per_user_limit or usage["total"] >= global_limit:
            raise ChatQuotaExceeded
        users[actor] = actor_count + 1
        usage["total"] += 1
        write_json(path, usage)


def _rollback_quota_file(path: Path, window: str, actor: str) -> None:
    with keyed_path_lock(path):
        usage       = _read_usage(path, window)
        users       = usage["users"]
        actor_count = users.get(actor, 0)
        if actor_count == 0:
            return
        if actor_count == 1:
            del users[actor]
        else:
            users[actor] = actor_count - 1
        usage["total"] -= 1
        write_json(path, usage)


async def _reserve_quota(
    context: PluginContextProtocol, *, actor: str, per_user_limit: int, global_limit: int
) -> _QuotaReservation:
    window = _business_date(context)
    path   = _quota_path(context)
    async with _QUOTA_LOCK:
        pending = asyncio.create_task(
            run_sync(_reserve_quota_file, path, window, actor, per_user_limit, global_limit)
        )
        cancellation = DeferredCancellation()
        await await_owned_task(pending, cancellation)
        if cancellation.error is not None:
            # 成功预留后尚未交给调用方，当前事务负责补偿，锁覆盖真实写入。
            rollback = asyncio.create_task(run_sync(_rollback_quota_file, path, window, actor))
            await await_owned_task(rollback, cancellation)
            cancellation.raise_if_requested()
    _ACTIVE[path, actor] += 1
    return _QuotaReservation(path, window, actor)


def _config_error(config: Mapping[str, Any]) -> str | None:
    """验证密钥、Bot ID 和可选代理配置；不合格时记一条日志，并返回给用户看的说明。"""

    if not config:
        log.warning(LogEvent("config.missing"))
        return "插件配置为空，请在 secrets.json 中配置 chat 插件"
    for setting in ("token", "bot_id"):
        if _config_string(config.get(setting)) is None:
            log.error(LogEvent("config.invalid", setting=setting))
            return f"{setting} 必须是非空、无控制字符的字符串"
    if _config_string(config.get("proxy", ""), allow_empty=True) is None:
        log.error(LogEvent("config.invalid", setting="proxy"))
        return "proxy 必须是无控制字符的字符串"
    return None


# ============================================================
# API 调用
# ============================================================


def _time_left(deadline: float) -> float:
    """整轮对话预算的剩余秒数；用完时抛 ``TimeoutError``。"""

    remaining = deadline - asyncio.get_running_loop().time()
    if remaining <= 0:
        raise TimeoutError
    return min(REQUEST_TIMEOUT, remaining)


async def _request_coze_json(
    context: PluginContextProtocol,
    config: Mapping[str, Any],
    method: str,
    url: str,
    *,
    timeout: float,
    **request_kwargs: Any,
) -> dict[str, Any] | None:
    """发送一次有界 Coze JSON 请求；``timeout`` 同时约束 aiohttp 和整次调用，HTTP 与业务错误记日志后返回 ``None``。"""

    if config.get("proxy"):
        request_kwargs["proxy"] = config["proxy"]
    headers = {
        "Authorization": f"Bearer {config['token']}",
        "Content-Type" : "application/json",
        "Accept"       : "application/json",
    }
    try:
        async with asyncio.timeout(timeout):
            response = await aiohttp_request_bounded(
                context.http_session,
                method,
                url,
                limits         = _COZE_BODY_LIMITS,
                mime_policy    = JSON_MIME_POLICY,
                headers        = headers,
                request_kwargs = {**request_kwargs, "timeout": timeout},
            )
            payload = parse_bounded_json(response, limits=_COZE_JSON_LIMITS)
    except HttpStatusError as exc:
        log.warning(LogEvent("coze.http_error", status=exc.status))
        return None

    if not isinstance(payload, dict):
        raise ValueError("Coze API 响应必须是 JSON 对象")
    code = payload.get("code", 0)
    if type(code) is not int or code != 0:
        safe_code = code if type(code) is int else "invalid"
        log.warning(LogEvent("coze.business_error", code=safe_code))
        return None
    return payload


def _coze_identifier(value: Any) -> str | None:
    """只接收 Coze 当前使用的有界 ASCII 标识符。"""

    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 256
        or not value.isascii()
        or not all(char.isalnum() or char in "_-" for char in value)
    ):
        return None
    return value


def _chat_state(payload: Mapping[str, Any]) -> tuple[str, str, str] | None:
    """从 v3 对话响应中提取受限的对话 ID、会话 ID 和状态。"""

    data = payload.get("data")
    if not isinstance(data, Mapping):
        return None

    chat_id         = _coze_identifier(data.get("id"))
    conversation_id = _coze_identifier(data.get("conversation_id"))
    if chat_id is None or conversation_id is None:
        return None

    raw_status = data.get("status")
    if not isinstance(raw_status, str):
        return None
    status = raw_status.casefold()
    if status not in _CHAT_STATUSES:
        return None
    return chat_id, conversation_id, status


async def _cancel_chat(
    context: PluginContextProtocol, config: Mapping[str, Any], chat_id: str, conversation_id: str
) -> None:
    """超时后尽力取消远端任务，取消失败不覆盖原始超时结果。"""

    try:
        await _request_coze_json(
            context,
            config,
            "POST",
            COZE_CANCEL_URL,
            timeout = _CANCEL_TIMEOUT_SECONDS,
            params  = {"conversation_id": conversation_id, "chat_id": chat_id},
        )
    except (aiohttp.ClientError, TimeoutError, BoundedHttpError) as exc:
        log.warning(LogEvent("coze.cancel_failed", error=exc))
    except Exception as exc:
        log_public_error(context, exc, component="chat.coze_cancel")


async def _poll_coze_chat(
    context: PluginContextProtocol,
    config: Mapping[str, Any],
    state: tuple[str, str, str],
    deadline: float,
) -> tuple[str, str, str] | None:
    """按官方 v3 非流式流程轮询，直到进入终态或超时。"""

    chat_id, conversation_id, status = state
    while status in _PENDING_CHAT_STATUSES:
        await asyncio.sleep(min(POLL_INTERVAL_SECONDS, _time_left(deadline)))
        response = await _request_coze_json(
            context,
            config,
            "GET",
            COZE_RETRIEVE_URL,
            timeout = _time_left(deadline),
            params  = {"conversation_id": conversation_id, "chat_id": chat_id},
        )
        if response is None:
            return None
        next_state = _chat_state(response)
        if next_state is None or next_state[:2] != (chat_id, conversation_id):
            log.warning(LogEvent("coze.state_invalid", stage="poll"))
            return None
        chat_id, conversation_id, status = next_state
    return chat_id, conversation_id, status


async def call_coze_api(
    query: str, config: Mapping[str, Any], context: PluginContextProtocol, actor_id: str
) -> list[Any] | None:
    """通过 Coze v3 创建对话、轮询完成状态并读取回答消息。"""

    user_id = hashlib.sha256(f"{config['bot_id']}:{actor_id}".encode()).hexdigest()[:32]
    payload = {
        "bot_id" : config["bot_id"],
        "user_id": user_id,
        "stream" : False,
        # Coze v3 的非流式轮询和消息列表接口要求保存本轮历史；不传
        # conversation_id，因此各条 /chat 命令仍是彼此隔离的单轮对话。
        "auto_save_history"  : True,
        "additional_messages": [{"role": "user", "content": query, "content_type": "text"}],
    }

    state: tuple[str, str, str] | None = None
    try:
        async with _API_SEMAPHORE:
            deadline = asyncio.get_running_loop().time() + REQUEST_TIMEOUT
            created  = await _request_coze_json(
                context,
                config,
                "POST",
                COZE_API_URL,
                timeout = _time_left(deadline),
                json    = payload,
            )
            if created is None:
                return None

            state = _chat_state(created)
            if state is None:
                log.warning(LogEvent("coze.state_invalid", stage="create"))
                return None
            state = await _poll_coze_chat(context, config, state, deadline)
            if state is None:
                return None
            chat_id, conversation_id, status = state

            if status != "completed":
                log.warning(LogEvent("coze.chat_incomplete", status=status))
                return None

            response = await _request_coze_json(
                context,
                config,
                "GET",
                COZE_MESSAGES_URL,
                timeout = _time_left(deadline),
                params  = {"conversation_id": conversation_id, "chat_id": chat_id},
            )
            if response is None:
                return None
            messages = response.get("data")
            if not isinstance(messages, list):
                log.warning(LogEvent("coze.messages_invalid"))
                return None
            log.info(LogEvent("coze.done", message_count=len(messages)))
            return messages

    except (TimeoutError, asyncio.CancelledError) as exc:
        if state is not None and state[2] in _PENDING_CHAT_STATUSES:
            await await_owned(_cancel_chat(context, config, state[0], state[1]))
        if isinstance(exc, asyncio.CancelledError):
            raise
        log.warning(LogEvent("coze.timeout", timeout_s=REQUEST_TIMEOUT))
        return None
    except (aiohttp.ClientError, BoundedHttpError) as exc:
        log.warning(LogEvent("coze.request_failed", error=exc))
        return None
    except Exception as exc:
        log_public_error(context, exc, component="chat.coze_api")
        return None


def _extract_answer(messages: list[Any]) -> str | None:
    """返回第一条非空文本答案；忽略畸形或非答案消息。"""

    for message in messages:
        if not isinstance(message, Mapping) or message.get("type") != "answer":
            continue
        content = message.get("content")
        if isinstance(content, str) and (answer := content.strip()):
            log.debug(LogEvent("answer.extracted", answer_length=len(answer)))
            return answer

    # 不记录服务端提供的消息类型或正文，避免外部文本注入日志。
    log.warning(LogEvent("answer.missing", message_count=len(messages)))
    return None


# ============================================================
# 命令处理
# ============================================================


async def _run_chat_query(query: str, context: PluginContextProtocol) -> Segments:
    """按用户主体预留额度，收到答案后提交，失败或取消时回滚。"""

    actor_id = context.principal.person_id
    if not actor_id:
        return segments("❌ 无法确认用户身份，不能使用每日对话额度")
    if len(query) > MAX_QUERY_LENGTH:
        return segments(f"❌ 查询内容过长（{len(query)} 字符），最多支持 {MAX_QUERY_LENGTH} 字符")
    settings = context.get_settings_snapshot()
    config   = settings.plugin_secrets("chat")
    if error := _config_error(config):
        return segments(f"❌ 配置错误: {error}")

    quota_config = settings.plugin_config("chat")
    try:
        per_user_limit = _quota_limit(quota_config, "daily_user_limit", DEFAULT_DAILY_USER_LIMIT)
        global_limit = _quota_limit(quota_config, "daily_global_limit", DEFAULT_DAILY_GLOBAL_LIMIT)
    except ValueError as exc:
        return segments(f"❌ 配置错误: {exc}")

    log.info(LogEvent("query.accepted", query_length=len(query)))
    try:
        reservation = await _reserve_quota(
            context, actor=actor_id, per_user_limit=per_user_limit, global_limit=global_limit
        )
    except ChatQuotaExceeded:
        return segments("❌ 今日 AI 对话额度已用完")

    try:
        messages = await call_coze_api(query, config, context, actor_id)
        if messages is None:
            return segments("❌ AI 对话失败，请稍后重试")

        answer = _extract_answer(messages)
        if answer is None:
            return segments("❌ 未能获取到有效回答")

        reservation.commit()
        return segments(answer)
    finally:
        if reservation.active:
            await await_owned(reservation.rollback())


async def handle(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    """处理框架命令；`command` 保留为统一插件入口契约。"""
    query = request.args.strip()
    if not query:
        return segments("💬 请输入要对话的内容\n\n用法: /chat <你的问题>")

    # help 是公开子命令：精确调用显示帮助，后接参数则明确报错，不能把
    # 清单中的非法示例继续发送到远端并消耗额度。
    query_parts = query.split(maxsplit=1)
    if query_parts[0].casefold() in {"help", "帮助"}:
        if len(query_parts) == 1:
            return segments(HELP_TEXT)
        return segments("❌ help 子命令不接受额外参数\n用法: /chat help")

    return await _run_chat_query(query, context)


async def reply(text: str, context: PluginContextProtocol) -> list[dict[str, Any]]:
    """供 smalltalk 声明调用的最小服务入口，不暴露命令或任意回调名。"""

    query = text.strip()
    if not query:
        return segments("💬 请输入要对话的内容")
    return await _run_chat_query(query, context)
