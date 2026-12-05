# pyright: reportConstantRedefinition=false
"""复核消息来源和命令权限，按网址、会话、命令与闲聊顺序分发。"""

from __future__ import annotations

import asyncio
import functools
import logging
import math
import random
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from pydantic import ValidationError

from . import constants
from .bounded_http import UnsafeUrlError, validate_public_url
from .capabilities import AppIdentityService
from .delivery import CommandOutcome, DeliveryReceipt, DeliverySegments
from .interfaces import (
    COMMAND_REQUEST_TEXTS_EVENT_KEY,
    COMMAND_RUNNER_EVENT_KEY,
    ContextFactory,
    PluginPrincipal,
    command_request_texts,
)
from .log import LogEvent, MetricsCollector, current_request_id, log_scope, new_request_id
from .message import (
    PluginRequest,
    TextCommandContext,
    ValidatedInboundEvent,
    compile_bot_name_pattern,
    configured_command_prefixes,
    parse_text_command_context,
    require_plugin_segments,
    scan_message,
)
from .models import OneBotEvent
from .plugin_base import has_control_characters, segments
from .plugin_base import text as text_segment
from .plugin_execution import (
    PluginExecutionClosed,
    PluginExecutionOverloaded,
    PluginExecutionTimeout,
    PluginExecutionUnavailable,
    invoke_loaded_plugin,
)
from .public_errors import log_public_error, public_error_response
from .router import (
    CommandCatalogNode,
    CommandRouter,
    command_access,
    resolve_catalog_invocation,
)

if TYPE_CHECKING:
    from .app import XiaoQingApp
    from .plugin_manager import PluginManager
    from .session import Session, SessionManager

logger = logging.getLogger(__name__)

# “未知命令”提示里回显用户输入的命令词时最多显示的字数。
_UNKNOWN_COMMAND_PREVIEW_CHARS = 20


_EXECUTION_REFUSALS = (PluginExecutionClosed, PluginExecutionTimeout, PluginExecutionUnavailable)


class AdjustableSemaphore:
    """运行中的 Codex 作业保留已占名额，配置变动只影响后续准入。"""

    def __init__(self, capacity: int) -> None:
        self.in_use   = 0
        self._changed = asyncio.Event()
        self.resize(capacity)

    def resize(self, capacity: int) -> None:
        if type(capacity) is not int or capacity <= 0:
            raise ValueError("capacity must be a positive integer")
        self.capacity = capacity
        self._changed.set()

    def over_capacity(self) -> bool:
        return self.in_use > self.capacity

    def locked(self) -> bool:
        return self.in_use >= self.capacity

    async def acquire(self) -> bool:
        while self.locked():
            self._changed.clear()
            await self._changed.wait()
        self.in_use += 1
        return True

    def release(self) -> None:
        if not self.in_use:
            raise ValueError("semaphore released too many times")
        self.in_use -= 1
        self._changed.set()


class _SessionGenerationChanged(Exception):
    """会话代次失效时回滚事务。"""


async def _clear_failed_session(
    plugin: Any,
    manager: SessionManager,
    user_id: int,
    group_id: int | None,
    generation: tuple[str, str],
    close_callback: Callable[[Session], Awaitable[None]],
) -> None:
    """以会话代次为条件清除失败事务。门控已关闭时，仅删除仍属同一代次的会话。"""

    async def clear(session: Session, *, run_hook: bool) -> bool:
        if (session.plugin_name, session.session_id) != generation:
            raise _SessionGenerationChanged
        if run_hook:
            await close_callback(session)
        return await manager.delete(user_id, group_id)

    async def update(run_hook: bool) -> bool | None:
        return await manager.update(user_id, group_id, functools.partial(clear, run_hook=run_hook))

    try:
        try:
            await invoke_loaded_plugin(plugin, functools.partial(update, True))
        except _EXECUTION_REFUSALS:
            await update(False)
    except _SessionGenerationChanged:
        pass


_CQ_AT_RE = re.compile(r"\[CQ:at,qq=(\d{1,20}|all)\]")


def _split_cq_mentions(text: str) -> tuple[str, list[dict[str, Any]]]:
    """把命令文本里的 ``[CQ:at,qq=…]`` 拆成 at 段，路由文本与真实消息一样不含 @。"""

    mentions = [{"type": "at", "data": {"qq": qq}} for qq in _CQ_AT_RE.findall(text)]
    if not mentions:
        return text, []
    return " ".join(_CQ_AT_RE.sub(" ", text).split()), mentions


def _refusal_text(node: CommandCatalogNode, refusal: str, *, is_private: bool, runner: bool) -> str:
    """``command_access`` 拒绝时的回复；agent 代为执行时说清只能在哪里用，免得模型换别名反复重试。"""

    if refusal == "context":
        if not runner:
            return "当前会话类型不支持此命令"
        allowed = "私聊" if "private" in node.contexts else "群聊"
        current = "私聊" if is_private else "群聊"
        return f"/{' '.join(node.path)} 只能在{allowed}里使用，当前是{current}，这里不能执行。"
    if refusal == "group_admin":
        return "需要当前群管理员或群主权限"
    return "权限不足"


def _execution_refusal_reply(
    exc: BaseException, request_id: str, *, subject: str
) -> list[dict[str, Any]]:
    """插件执行门拒绝或超时时的回复：说是哪种状态，带上这一轮的 request id，对得上那条 WARNING。"""

    if isinstance(exc, PluginExecutionTimeout):
        state = "执行超时"
    elif isinstance(exc, PluginExecutionClosed):
        state = "正在重载或已卸载"
    elif isinstance(exc, PluginExecutionOverloaded):
        state = "繁忙"
    else:
        state = "当前不可用"
    text = f"⚠️ {subject}{state}，请稍后重试（request_id：{request_id}）"
    return [text_segment(text)]


@dataclass
class MessageContext:
    """消息上下文，封装消息相关的所有信息"""

    request_id: str  # 请求追踪 ID
    text      : str  # 原始文本
    command   : TextCommandContext
    user_id   : int | None
    group_id  : int | None
    is_private: bool
    event     : dict[str, Any]  # 原始事件
    is_empty  : bool = False  # 无文本、媒体或 @；仅允许活跃会话消费
    # 在锁内复核会话身份，过期消息不能进入替换后的会话。
    cached_session: Session | None = None


class MessageParser:
    """解析消息事件并构建 MessageContext"""

    def __init__(self, config_provider: XiaoQingApp) -> None:
        config                 = config_provider.config
        self._cached_bot_name  = config.get("bot_name", "")
        self._cached_prefixes  = configured_command_prefixes(config)
        self._bot_name_pattern = compile_bot_name_pattern(self._cached_bot_name)

    def parse(
        self,
        event: dict[str, Any],
        *,
        allow_empty_session_input: bool = False,
    ) -> MessageContext | None:
        """解析消息事件，构建消息上下文"""
        self_id      = str(event.get("self_id", "") or "")
        message_scan = scan_message(
            event.get("message"),
            self_id     = self_id,
            raw_message = str(event.get("raw_message", "") or ""),
        )
        text     = message_scan.text.strip()
        user_id  = event.get("user_id")
        group_id = event.get("group_id")

        is_empty = not text and not message_scan.has_media and not message_scan.is_at_me
        if is_empty and not allow_empty_session_input:
            return None

        # 忽略来自自己的消息，防止循环触发
        if self_id and user_id and str(user_id) == self_id:
            return None

        parsed = parse_text_command_context(
            text,
            event,
            bot_name         = self._cached_bot_name,
            prefixes         = self._cached_prefixes,
            self_id          = self_id,
            bot_name_pattern = self._bot_name_pattern,
            message_scan     = message_scan,
        )

        return MessageContext(
            request_id = current_request_id() or new_request_id(),
            text       = text,
            command    = parsed,
            user_id    = user_id,
            group_id   = group_id,
            is_private = group_id is None,
            event      = event,
            is_empty   = is_empty,
        )


class Dispatcher:
    """将已校验的消息按会话、命令和插件能力分发。"""

    def __init__(
        self,
        router: CommandRouter,
        config_provider: XiaoQingApp,
        plugin_registry: PluginManager,
        identity_service: AppIdentityService,
        build_context: ContextFactory,
        semaphore: asyncio.Semaphore,
        session_manager: SessionManager | None = None,
        metrics: MetricsCollector | None       = None,
    ) -> None:
        self.router           = router
        self.config_provider  = config_provider
        self.plugin_registry  = plugin_registry
        self.identity_service = identity_service
        self.build_context    = build_context
        self.semaphore        = semaphore
        self.session_manager  = session_manager
        self.metrics          = metrics
        self.parser           = MessageParser(config_provider)

        # 静音管理：{group_id: unmute_time}
        self._muted_groups: dict[int, float] = {}

    async def handle_event(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        if event.get("post_type") != "message":
            return []
        if not isinstance(event, ValidatedInboundEvent):
            try:
                event = ValidatedInboundEvent(OneBotEvent.model_validate(event).model_dump())
            except ValidationError as exc:
                logger.warning(LogEvent("event.invalid", error=exc))
                return []
        self._prune_expired_mutes()
        async with self.semaphore:
            ctx = self.parser.parse(event, allow_empty_session_input=True)
            if ctx is None:
                return []
            with log_scope(ctx.request_id):
                return await self._route_message(ctx)

    def mute_group(self, group_id: int, duration_minutes: float) -> None:
        if type(group_id) is not int or group_id <= 0:
            raise ValueError("group_id must be a positive integer")
        if (
            isinstance(duration_minutes, bool)
            or not isinstance(duration_minutes, (int, float))
            or not math.isfinite(float(duration_minutes))
            or duration_minutes <= 0
        ):
            raise ValueError("duration_minutes must be a positive finite number")
        duration = float(duration_minutes)
        now      = time.time()
        self._prune_expired_mutes(now)
        unmute_time                  = now + duration * constants.SECONDS_PER_MINUTE
        self._muted_groups[group_id] = unmute_time
        logger.info(LogEvent("group.muted", group_id=group_id, minutes=round(duration, 1)))

    def unmute_group(self, group_id: int) -> bool:
        """解除群静音"""
        return self._muted_groups.pop(group_id, None) is not None

    def is_muted(self, group_id: int | None) -> bool:
        """检查群是否在静音中"""
        if group_id is None:
            return False  # 私聊不受静音影响
        self._prune_expired_mutes()
        return group_id in self._muted_groups

    def get_mute_remaining(self, group_id: int) -> float:
        """获取剩余静音时间（分钟）"""
        return (
            max(0, self._muted_groups.get(group_id, 0) - time.time()) / constants.SECONDS_PER_MINUTE
        )

    def _prune_expired_mutes(self, now: float | None = None) -> None:
        current = time.time() if now is None else now
        for group_id, expires in tuple(self._muted_groups.items()):
            if expires <= current:
                del self._muted_groups[group_id]

    async def _route_message(self, ctx: MessageContext) -> list[dict[str, Any]]:
        command = ctx.command
        logger.info(
            LogEvent(
                "message.received",
                user_id        = ctx.user_id,
                group_id       = ctx.group_id,
                text_length    = len(ctx.text),
                command_prefix = command.has_command_prefix,
                url_only       = command.is_url_only,
            )
        )
        if (
            self.session_manager is not None
            and ctx.user_id is not None
            and not command.is_only_bot_name
        ):
            ctx.cached_session = await self.session_manager.peek(ctx.user_id, ctx.group_id)
        if ctx.is_empty and ctx.cached_session is None:
            return []
        config    = self.config_provider.config
        addressed = (
            ctx.is_private
            or command.has_prefix
            or not config.get("require_bot_name_in_group", True)
        )
        addressed = addressed or ctx.cached_session is not None
        resolved  = (
            self.router.resolve(command.clean_text)
            if addressed and not (command.is_url_only or command.is_only_bot_name)
            else None
        )
        provider = self._get_smalltalk_provider()
        # 聊天观察排除命令、网址和交互会话的内容。
        if not (
            command.is_url_only or command.has_command_prefix or resolved or ctx.cached_session
        ):
            await self._call_provider(provider, "observe_message", ctx)
        if not addressed and (command.is_url_only or provider != "xiaoqing_chat"):
            return []
        if command.is_url_only:
            if self.is_muted(ctx.group_id) or self._is_blocked_url_target(
                command.clean_text.strip()
            ):
                return []
            return await self._call_provider("url_parser", "handle", ctx) or []
        if command.is_only_bot_name:
            return await self._dispatch_to_provider(
                ctx, "call_bot_name_only", random.choice(constants.DEFAULT_BOT_NAME_RESPONSES_LIST)
            )
        if ctx.cached_session is not None:
            reply = await self._try_handle_session(ctx)
            if reply is not None:
                return reply
        if resolved:
            return await self._execute_command(resolved, ctx) or []
        if command.has_command_prefix and command.clean_text[:1].isalpha():
            word = self._truncate_text(
                command.clean_text.split()[0], max_len=_UNKNOWN_COMMAND_PREVIEW_CHARS
            )
            logger.info(LogEvent("command.unknown", command=word))
            return [text_segment(f"❓ 未知命令: /{word}\n💡 输入 /help 查看可用命令")]
        if self.is_muted(ctx.group_id):
            return []
        return await self._dispatch_to_provider(ctx, "handle_smalltalk")

    def _principal_for_event(self, ctx: MessageContext) -> PluginPrincipal:
        return self.identity_service.issue_user_principal(
            ctx.event, user_id=ctx.user_id, group_id=ctx.group_id, is_private=ctx.is_private
        )

    def _build_event_context(self, plugin_name: str, ctx: MessageContext) -> Any:
        return self.build_context(
            plugin_name,
            ctx.user_id,
            ctx.group_id,
            ctx.request_id,
            self._principal_for_event(ctx),
        )

    async def _execute_command(
        self,
        resolved: tuple[Any, str],
        ctx: MessageContext,
        *,
        session_manager: SessionManager | None = None,
    ) -> list[dict[str, Any]] | None:
        """``session_manager`` 替换插件 Context 的会话空间，供命令执行器隔离交互会话。"""
        spec, args = resolved
        logger.info(
            LogEvent(
                "command.matched",
                plugin       = spec.plugin,
                command_name = spec.name,
                args_length  = len(args),
            )
        )

        context = self._build_event_context(spec.plugin, ctx)
        if session_manager is not None:
            context.session_manager = session_manager
        request_texts = command_request_texts(ctx.event)
        if request_texts:
            context.request_texts = request_texts
        invocation                 = resolve_catalog_invocation(spec.catalog, args)
        context.command_invocation = invocation
        refusal                    = command_access(invocation.node, context.principal)
        if refusal is not None:
            logger.info(LogEvent("command.refused", node=invocation.node.code, reason_code=refusal))
            text = _refusal_text(
                invocation.node,
                refusal,
                is_private = ctx.is_private,
                runner     = bool(ctx.event.get(COMMAND_RUNNER_EVENT_KEY)),
            )
            return [text_segment(text)]
        if spec.max_args_length is not None and len(args) > spec.max_args_length:
            return segments(f"命令参数不能超过 {spec.max_args_length} 个字符")
        if has_control_characters(args, allow_formatting_whitespace=True, include_c1=True):
            return segments("命令参数不能包含不可显示的控制字符")
        request = PluginRequest(
            command=spec.name, args=args, text=ctx.command.clean_text, event=ctx.event
        )
        start_time = time.perf_counter()
        try:
            result = require_plugin_segments(
                await invoke_loaded_plugin(spec, functools.partial(spec.handler, request, context))
            )
            failed = False
        except _EXECUTION_REFUSALS as exc:
            logger.warning(LogEvent("command.unavailable", error=exc))
            return _execution_refusal_reply(exc, ctx.request_id, subject="插件")
        except Exception as exc:
            failed = True
            result = public_error_response(
                context, exc, component=f"dispatcher.command.{spec.plugin}.{spec.name}"
            )
        if self.metrics:
            await self.metrics.record_plugin_execution(
                spec.plugin, spec.name, time.perf_counter() - start_time, is_error=failed
            )
        return result

    async def run_command_text(
        self,
        command_text: str,
        *,
        user_id: int,
        group_id: int | None,
        request_id: str | None,
        excluded_plugins: frozenset[str] = frozenset(),
        caller_plugin: str               = "",
        group_role: str                  = "unknown",
        sender_name: str                 = "",
        operation_id: str                = "",
        request_texts: tuple[str, ...]   = (),
    ) -> list[dict[str, Any]]:
        """使用发起人的身份执行命令，将本次交互隔离在临时会话空间内。"""
        text     = str(command_text or "").strip()
        prefixes = configured_command_prefixes(self.config_provider.config)
        used     = next((prefix for prefix in prefixes if text.startswith(prefix)), prefixes[0])
        text     = text.removeprefix(used).lstrip()
        text, mention_segments = _split_cq_mentions(text)
        if not text:
            return [text_segment("命令为空")]
        resolved = self.router.resolve(text)
        if resolved is None:
            safe_cmd = Dispatcher._truncate_text(
                text.split()[0], max_len=_UNKNOWN_COMMAND_PREVIEW_CHARS
            )
            return [text_segment(f"❓ 未知命令: /{safe_cmd}")]
        spec, _args = resolved
        if spec.plugin in excluded_plugins:
            return [text_segment(f"不能从这里调用 /{spec.name}")]

        is_private = group_id is None

        # 事件正文保留命令前缀，与用户直接发送时一致；插件会据此区分命令与会话输入。
        raw_text               = f"{used}{text}"
        sender: dict[str, Any] = {"user_id": user_id}
        if sender_name:
            sender["nickname"] = sender_name
        if not is_private and group_role in {"owner", "admin", "member"}:
            sender["role"] = group_role
        event: dict[str, Any] = {
            "post_type"             : "message",
            "message_type"          : "private" if is_private else "group",
            "user_id"               : user_id,
            "message"               : [text_segment(raw_text), *mention_segments],
            "raw_message"           : raw_text,
            "sender"                : sender,
            COMMAND_RUNNER_EVENT_KEY: caller_plugin or "core",
        }
        if request_texts:
            event[COMMAND_REQUEST_TEXTS_EVENT_KEY] = list(request_texts)
        if group_id is not None:
            event["group_id"] = group_id
        command = TextCommandContext(
            clean_text         = text,
            is_at_me           = False,
            has_bot_name       = False,
            has_command_prefix = True,
            has_prefix         = True,
            is_only_bot_name   = False,
            is_url_only        = False,
        )
        ctx = MessageContext(
            request_id = f"{request_id or 'core'}.command.{operation_id or new_request_id()}",
            text       = raw_text,
            command    = command,
            user_id    = user_id,
            group_id   = group_id,
            is_private = is_private,
            event      = event,
        )
        # 命令在一次性的会话空间里执行：插件看不到用户正在进行的交互，命令新开的会话
        # 也不会替换用户原有会话或接走用户之后的消息。
        from .session import SessionManager

        sandbox = SessionManager()
        with log_scope(ctx.request_id):
            result = await self._execute_command(resolved, ctx, session_manager=sandbox) or []
            opened = await sandbox.peek(user_id, group_id)
            if opened is not None:
                logger.info(LogEvent("command_runner.session_discarded", plugin=opened.plugin_name))
                await self._close_runner_session(opened, ctx, sandbox)
        if opened is not None:
            note = text_segment(
                "（这条命令停在了等待回复的交互步骤，操作没有完成，会话已结束。请改用一次性写法，比如补全参数或使用跳过确认的选项；需要发起人决定的，先把情况告诉发起人。）"
            )
            receipt       = getattr(result, "delivery_receipt", None)
            prior_outcome = getattr(result, "command_outcome", None)
            result        = DeliverySegments(
                [*result, note],
                receipt if isinstance(receipt, DeliveryReceipt) else None,
                outcome=CommandOutcome(
                    "incomplete",
                    confirmation_command=(
                        prior_outcome.confirmation_command
                        if isinstance(prior_outcome, CommandOutcome)
                        else ""
                    ),
                ),
            )
        return result

    async def _close_runner_session(
        self,
        opened: Session,
        ctx: MessageContext,
        sandbox: SessionManager,
    ) -> None:
        """结束命令执行器里新开的会话：和用户发“退出”一样先交给插件的 ``close_session``
        收回连接、后台任务等资源，再删除会话。"""

        user_id                 = cast(int, ctx.user_id)
        plugin                  = self.plugin_registry.get(opened.plugin_name)
        context                 = self._build_event_context(opened.plugin_name, ctx)
        context.session_manager = sandbox
        component               = f"dispatcher.runner_session_close.{opened.plugin_name}"
        try:
            await invoke_loaded_plugin(
                plugin,
                functools.partial(self._close_plugin_session, plugin, ctx, context, opened),
            )
        except Exception as exc:
            log_public_error(context, exc, component=component)
        finally:
            await sandbox.delete(user_id, ctx.group_id)

    async def _close_plugin_session(
        self,
        plugin: Any,
        ctx: MessageContext,
        context: Any,
        session: Session,
    ) -> None:
        """交给插件的 ``close_session`` 收回连接、后台任务等资源；插件出错只记录，会话照常结束。"""

        hook = getattr(getattr(plugin, "module", None), "close_session", None)
        if hook is None:
            return
        try:
            request = PluginRequest(
                text=ctx.command.clean_text, event=ctx.event, active_session=session
            )
            await hook(request, context)
        except Exception as exc:
            log_public_error(
                context, exc, component=f"dispatcher.session_close.{session.plugin_name}"
            )

    def _session_still_usable(self, plugin_name: str, principal: PluginPrincipal) -> bool:
        roots = tuple(
            root for root in self.router.get_command_catalog() if root.plugin == plugin_name
        )
        return not roots or any(command_access(root, principal) is None for root in roots)

    async def _try_handle_session(self, ctx: MessageContext) -> list[dict[str, Any]] | None:
        session_manager = self.session_manager
        user_id         = ctx.user_id
        if session_manager is None or user_id is None:
            return None
        observed = ctx.cached_session or await session_manager.peek(user_id, ctx.group_id)
        if observed is None:
            return None
        plugin  = self.plugin_registry.get(observed.plugin_name)
        context = self._build_event_context(observed.plugin_name, ctx)

        close = functools.partial(self._close_plugin_session, plugin, ctx, context)

        async def handle_active_session(session: Session) -> list[dict[str, Any]] | None:
            """先取得插件执行配额，再获取单会话锁。"""

            if (
                session.session_id != observed.session_id
                or session.plugin_name != observed.plugin_name
            ):
                raise _SessionGenerationChanged

            denied = not self._session_still_usable(
                observed.plugin_name, self._principal_for_event(ctx)
            )
            if denied or ctx.text.strip().lower() in constants.EXIT_COMMANDS_SET:
                await close(session)
                await session_manager.delete(user_id, ctx.group_id)
                message = "你在这里已经不能再用这个功能，会话已关闭" if denied else "已退出当前对话"
                return [text_segment(message)]
            hook = getattr(getattr(plugin, "module", None), "handle_session", None)
            if hook is None:
                return None
            request = PluginRequest(
                text=ctx.command.clean_text, event=ctx.event, active_session=session
            )
            return cast(list[dict[str, Any]] | None, await hook(request, context))

        async def run_transaction() -> list[dict[str, Any]] | None:
            return await session_manager.update(user_id, ctx.group_id, handle_active_session)

        try:
            result = await invoke_loaded_plugin(plugin, run_transaction)
        except _SessionGenerationChanged:
            return None
        except _EXECUTION_REFUSALS as exc:
            logger.warning(LogEvent("session.unavailable", error=exc))
            return _execution_refusal_reply(exc, ctx.request_id, subject="会话插件")
        except Exception as exc:
            # 事务先回滚，再向用户返回错误。
            response = public_error_response(
                context,
                exc,
                component=f"dispatcher.session.{observed.plugin_name}",
            )

            await _clear_failed_session(
                plugin,
                session_manager,
                user_id,
                ctx.group_id,
                (observed.plugin_name, observed.session_id),
                close,
            )
            return response
        if result is None:
            return None
        try:
            return require_plugin_segments(result)
        except TypeError:
            logger.warning(LogEvent("session.invalid_result"))
            return None

    @staticmethod
    def _is_blocked_url_target(url: str) -> bool:
        try:
            validate_public_url(url)
        except UnsafeUrlError:
            return True
        return False

    async def _dispatch_to_provider(
        self,
        ctx: MessageContext,
        method_name: str,
        default_response: str | None = None,
    ) -> list[dict[str, Any]]:
        provider = self._get_smalltalk_provider()
        # 有状态的人格插件自行决定静默，只有第三方提供者才回落到通用闲聊。
        providers = (
            (provider,) if provider in {"smalltalk", "xiaoqing_chat"} else (provider, "smalltalk")
        )
        for name in providers:
            reply = await self._call_provider(name, method_name, ctx)
            if reply is not None:
                return reply
        return [text_segment(default_response)] if default_response else []

    async def _call_provider(
        self,
        provider: str,
        method_name: str,
        ctx: MessageContext,
    ) -> list[dict[str, Any]] | None:
        plugin = self.plugin_registry.get(provider)
        if not plugin or not hasattr(plugin.module, method_name):
            return None

        context = None
        try:
            context = self._build_event_context(provider, ctx)
            method  = getattr(plugin.module, method_name)

            request = PluginRequest(text=ctx.command.clean_text, event=ctx.event)
            result = await invoke_loaded_plugin(plugin, functools.partial(method, request, context))
            return (
                []
                if result is None and method_name == "observe_message"
                else require_plugin_segments(result)
            )
        except _EXECUTION_REFUSALS as exc:
            logger.warning(
                LogEvent("provider.unavailable", method=method_name, plugin=provider, error=exc)
            )
            return None
        except Exception as exc:
            log_public_error(
                context or ctx,
                exc,
                component="dispatcher.provider",
            )
            return None

    def _get_smalltalk_provider(self) -> str:
        """获取配置的闲聊提供者"""
        plugins_config = self.config_provider.config.get("plugins", {})
        if not isinstance(plugins_config, Mapping):
            return "smalltalk"
        provider = plugins_config.get("smalltalk_provider", "smalltalk")
        return provider if isinstance(provider, str) and provider else "smalltalk"

    @staticmethod
    def _truncate_text(text: str, max_len: int) -> str:
        """把过长的文本截短后用于回复里的回显。"""
        if len(text) > max_len:
            return text[:max_len] + "..."
        return text
