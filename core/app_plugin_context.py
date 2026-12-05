"""负责插件上下文、能力签发、服务调用和范围清理。"""

from __future__ import annotations

import asyncio
import functools
import logging
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

from .ai import (
    AIModelInfo,
    complete_configured_route,
    list_configured_models,
    transcribe_configured_route,
)
from .atomic_store import AtomicJsonStore
from .capabilities import (
    AGENT_OWNER_METHODS,
    AIService,
    OneBotMediaService,
    SecretAdminService,
    WebPersonService,
    agent_turn_methods,
    call_onebot_action,
    call_text_service,
    create_travel_postcard,
    notify_ledger_switch,
    notify_urgent_offer,
    owner_methods,
    read_day_summary,
    read_person_summary,
    read_scope_summary,
    require_permission,
    tool_methods,
)
from .context import PluginContext, plugin_view
from .interfaces import (
    COMPANION_METHODS,
    MAX_COMMAND_REQUEST_TEXT_CHARS,
    MAX_COMMAND_REQUEST_TEXTS,
    MEMORY_METHODS,
    ForgetOutcome,
    PluginCapabilities,
    PluginPrincipal,
    PluginSettingsSnapshot,
)
from .lifecycle import LazyAsyncLock
from .log import LogEvent, log_scope, new_request_id
from .plugin_execution import invoke_loaded_plugin
from .router import command_access
from .user_schedules import JOB_PREFIX

if TYPE_CHECKING:
    from .app import XiaoQingApp
    from .config import ConfigSnapshot

logger = logging.getLogger(__name__)


def _scheduled_action_allowed(principal: PluginPrincipal, action: Mapping[str, Any]) -> bool:
    """定时任务每次发送前按声明的投递模式检查动作。"""

    mode = principal.schedule_delivery or "broadcast"
    if mode == "silent":
        return False
    action_name = action.get("action")
    params      = action.get("params")
    if not isinstance(params, Mapping):
        return False
    if action_name == "send_group_msg":
        group_id = params.get("group_id")
        return type(group_id) is int and any(
            target.group_id == group_id for target in principal.delivery_targets
        )
    if action_name == "send_private_msg":
        user_id = params.get("user_id")
        return mode == "targeted" and type(user_id) is int and user_id > 0
    return False


# 未加载且存有数据、超时或失败的清理任务记入磁盘。插件重新加载或定时重试时恢复。
FORGET_PENDING_FILE = "forget_pending.json"


FORGET_RETRY_JOB = "core.forget_retry"


FORGET_TIMEOUT_SECONDS = 10.0  # 一个插件清一个范围最多等几秒，超时按没清成


FORGET_RETRY_SECONDS = 300.0  # 加载着的插件有没清成的范围时，隔多久重试一次


class PluginContextFactory:
    """创建插件上下文，按其清单与签发主体绑定服务，并管理待重试的遗忘请求。"""

    def __init__(self, app: XiaoQingApp) -> None:
        self.app                                          = app
        self._settings: dict[str, PluginSettingsSnapshot] = {}
        self._forget_lock                                 = LazyAsyncLock()

    def build(
        self,
        plugin_name: str,
        plugin_dir: Path,
        data_dir: Path,
        state: dict[str, Any],
        user_id: int | None                   = None,
        group_id: int | None                  = None,
        request_id: str | None                = None,
        principal: PluginPrincipal | None     = None,
        declared_capabilities: frozenset[str] = frozenset(),
        uses_services: frozenset[str]         = frozenset(),
    ) -> Any:
        """构建插件上下文"""
        if principal is None:
            if user_id is not None:
                principal = self.app.identity_service.issue_user_principal(
                    {},
                    user_id    = user_id,
                    group_id   = group_id,
                    is_private = group_id is None,
                )
            else:
                principal = self.app.identity_service.issue(
                    kind     = "lifecycle",
                    group_id = group_id,
                )
        elif not self.app.identity_service.owns(principal):
            raise PermissionError("plugin context principal was not issued by this application")
        if principal.kind == "user":
            try:
                identifiers = tuple(
                    None if value is None else int(value) for value in (user_id, group_id)
                )
            except (TypeError, ValueError) as exc:
                raise PermissionError("invalid user principal identifiers") from exc
            if identifiers != (principal.user_id, principal.group_id):
                raise PermissionError("plugin context identifiers do not match its principal")

        async def send_action(action: dict[str, Any]) -> bool | None:
            if principal.kind == "scheduled_system" and not _scheduled_action_allowed(
                principal, action
            ):
                logger.warning(
                    LogEvent(
                        "schedule.action_rejected",
                        plugin = plugin_name,
                        mode   = principal.schedule_delivery or "broadcast",
                        action = action.get("action") if isinstance(action, Mapping) else None,
                    )
                )
                return False
            return await self.app._send_action(
                self.app._tag_action_source(action, plugin_name),
                wait_ws_seconds=2.0,
            )

        plugin_settings = self.settings(plugin_name)
        capabilities    = self._build_plugin_capabilities(
            plugin_name,
            principal,
            request_id,
            declared_capabilities = declared_capabilities,
            uses_services         = uses_services,
        )
        return PluginContext(
            config=plugin_settings.config,
            secrets=plugin_settings.secrets,
            plugin_name=plugin_name,
            plugin_dir=plugin_dir,
            data_dir=data_dir,
            runtime_root=self.app.root,
            http_session=self.app.http_session,
            send_action=send_action,
            get_command_catalog=self.app.router.get_command_catalog,
            list_plugins=self.app.plugin_manager.list_plugins,
            metrics=self.app.metrics,
            session_manager=self.app.session_manager,
            current_user_id=user_id,
            current_group_id=group_id,
            mute_control=self.app.dispatcher,
            settings_reader=lambda: self.settings(plugin_name),
            secret_reader=lambda path: self.app.config_manager.get_plugin_secret(plugin_name, path),
            secret_writer=lambda path, value: self.app.config_manager.set_plugin_secret(
                plugin_name, path, value
            ),
            secret_deleter=lambda path: self.app.config_manager.delete_plugin_secret(
                plugin_name, path
            ),
            principal    = principal,
            capabilities = capabilities,
            request_id   = request_id,
            state        = state,
        )

    async def _invoke_declared_service(
        self,
        payload: object,
        *,
        caller_plugin: str,
        service_name: str,
        principal: PluginPrincipal,
        request_id: str | None,
        granted_capabilities: frozenset[str] = frozenset(),
    ) -> Any:
        if not self.app.identity_service.owns(principal):
            raise PermissionError("plugin service principal was not issued by this application")
        loaded, service = self.app.plugin_manager.resolve_service(
            caller_plugin        = caller_plugin,
            service_name         = service_name,
            granted_capabilities = granted_capabilities,
        )
        target_context = self.app.plugin_manager.build_context(
            service.owner, principal.user_id, principal.group_id, request_id, principal
        )

        return await invoke_loaded_plugin(
            loaded, functools.partial(service.callback, payload, target_context)
        )

    def _codex_arxiv_authorized(self, principal: PluginPrincipal) -> bool:
        """定时推荐由系统发起；用户触发时和 ``/codex`` 同权限。"""

        if principal.is_system:
            return self.app.identity_service.owns(principal)
        return self._may_use_command(principal, "codex.codex")

    def _agent_user_authorized(self, principal: PluginPrincipal) -> bool:
        """agent 只替真实发消息的用户做事；能做什么由下面各项能力对应的命令权限决定。"""

        return principal.kind == "user" and self.app.identity_service.owns(principal)

    def _may_use_command(self, principal: PluginPrincipal, code: str) -> bool:
        """此人此刻在这里能不能用某条已发布命令。

        和命令执行同一处判断（``command_access``），Bot 管理员身份按当前配置；Core 发出的
        能力（agent 的本机工具、SSH、Codex，密钥管理，QQ 操作，arXiv 的 Codex 摘要）都由对应命令的
        plugin.json 声明决定，每次调用前复核。
        """

        if not self._agent_user_authorized(principal):
            return False
        for root in self.app.router.get_command_catalog():
            for node in root.walk():
                if node.code == code:
                    return (
                        command_access(
                            node,
                            principal,
                            is_bot_admin=self.app.identity_service.is_admin(principal.user_id),
                        )
                        is None
                    )
        return False

    async def _run_agent_command(
        self,
        caller_plugin: str,
        principal: PluginPrincipal,
        request_id: str | None,
        /,
        command_text: str,
        *,
        sender_name: str               = "",
        operation_id: str              = "",
        request_texts: tuple[str, ...] = (),
    ) -> list[dict[str, Any]]:
        if not self._agent_user_authorized(principal):
            raise PermissionError("agent capability requires a user principal")
        if (
            not isinstance(command_text, str)
            or not command_text.strip()
            or len(command_text.strip()) > 4000
        ):
            raise ValueError("command text must contain 1-4000 characters")
        if operation_id and (
            not isinstance(operation_id, str)
            or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", operation_id)
        ):
            raise ValueError("invalid operation id")
        if not isinstance(request_texts, (tuple, list)) or any(
            not isinstance(t, str) for t in request_texts
        ):
            raise ValueError("request texts must be a sequence of strings")
        texts = tuple(
            t.strip()[:MAX_COMMAND_REQUEST_TEXT_CHARS] for t in request_texts if t.strip()
        )
        return await self.app.dispatcher.run_command_text(
            command_text.strip(),
            user_id          = cast(int, principal.user_id),
            group_id         = principal.group_id,
            request_id       = request_id,
            excluded_plugins = frozenset({caller_plugin}),
            caller_plugin    = caller_plugin,
            group_role       = principal.group_role,
            sender_name      = " ".join(str(sender_name or "").split())[:64],
            operation_id     = operation_id,
            request_texts    = texts[-MAX_COMMAND_REQUEST_TEXTS:],
        )

    async def _read_as_person(
        self,
        caller_plugin: str,
        request_id: str | None,
        service_name: str,
        user_id: int,
    ) -> Any:
        """以 ``user_id`` 此刻在私聊里的无人值守主体调用一条只读服务：所有者插件按主体给他本人的那份。

        账本汇总状态快照时调用方多是聊天的定时任务（系统主体），手里没有这个人的主体。
        """

        return await self._invoke_declared_service(
            caller_plugin = caller_plugin,
            service_name  = service_name,
            principal     = self.app.identity_service.issue_unattended_principal(user_id),
            request_id    = request_id,
            payload       = {},
        )

    async def _run_as_web_person(
        self,
        plugin_name: str,
        declared_capabilities: frozenset[str],
        uses_services: frozenset[str],
        user_id: int,
        work: Callable[[PluginCapabilities], Awaitable[Any]],
    ) -> Any:
        """Pendo Web 登录的 ``user_id``：签发他此刻在私聊里的当面主体，按它算出插件的能力交给 ``work``。

        主体和他此刻亲自私聊她时签发的一样（Bot 管理员身份按当前配置），能力也就和他私聊里发一条命令时
        这个插件拿到的相同。网页那边断开时 ``work`` 照样做完：写入做到一半不能停。
        """

        request_id = new_request_id()
        with log_scope(request_id):
            principal = self.app.identity_service.issue_user_principal(
                {}, user_id=user_id, group_id=None, is_private=True
            )
            capabilities = self._build_plugin_capabilities(
                plugin_name,
                principal,
                request_id,
                declared_capabilities = declared_capabilities,
                uses_services         = uses_services,
            )
            return await asyncio.shield(work(capabilities))

    async def _enqueue_codex_arxiv_summary(
        self,
        caller_plugin: str,
        principal: PluginPrincipal,
        request_id: str | None,
        /,
        *,
        date: str,
        links: list[str],
    ) -> str:
        if not self._codex_arxiv_authorized(principal):
            raise PermissionError("Codex arXiv capability is no longer authorized")
        if not isinstance(date, str) or not date.strip():
            raise ValueError("arXiv summary date is required")
        if (
            not isinstance(links, list)
            or not links
            or any(not isinstance(link, str) or not link.strip() for link in links)
        ):
            raise ValueError("arXiv summary links must be non-empty strings")
        return cast(
            str,
            await self._invoke_declared_service(
                caller_plugin        = caller_plugin,
                service_name         = "codex.enqueue_arxiv_summary",
                principal            = principal,
                request_id           = request_id,
                payload              = {"date": date.strip(), "links": list(links)},
                granted_capabilities = frozenset({"codex_arxiv_summary"}),
            ),
        )

    def _build_plugin_capabilities(
        self,
        plugin_name: str,
        principal: PluginPrincipal,
        request_id: str | None = None,
        *,
        declared_capabilities: frozenset[str] = frozenset(),
        uses_services: frozenset[str]         = frozenset(),
    ) -> PluginCapabilities:
        if not self.app.identity_service.owns(principal):
            raise PermissionError("plugin context principal was not issued by this application")
        user                    = principal.kind == "user"
        granted: dict[str, Any] = {
            "is_bot_admin": user and self.app.identity_service.is_admin(principal.user_id),
            "is_system"   : principal.is_system,
        }

        async def dispatch(name: str, payload: object, /) -> Any:
            return await self._invoke_declared_service(
                payload,
                caller_plugin = plugin_name,
                service_name  = name,
                principal     = principal,
                request_id    = request_id,
            )

        def declared(name: str) -> Callable[[object], Awaitable[Any]]:
            return functools.partial(dispatch, name)

        def permit(code: str) -> Callable[[], bool]:
            return functools.partial(self._may_use_command, principal, code)

        # Core 能力按插件清单和当前身份签发；特权操作在调用时再读取实时权限。
        secrets, qq = permit("bot_core.set_secret"), permit("xiaoqing_chat.qq")
        if "secret_admin" in declared_capabilities and secrets():
            granted["secret_admin"] = SecretAdminService(
                secrets,
                lambda: self.app.config_manager.snapshot().secrets,
                self.app.config_manager.update_secret,
            )
        if "onebot_actions" in declared_capabilities and qq():
            granted["onebot_actions"] = functools.partial(
                call_onebot_action, qq, self.app._request_onebot_action
            )
        if "onebot_media" in declared_capabilities:
            granted["onebot_media"] = OneBotMediaService(self.app._request_onebot_action)
        if user and "inbound_backlog" in declared_capabilities:
            granted["inbound_backlog"] = functools.partial(
                self.app.inbound_backlog.waiting, principal.user_id, principal.group_id
            )
        if "web_person" in declared_capabilities:
            run = functools.partial(
                self._run_as_web_person,
                plugin_name,
                declared_capabilities - {"web_person"},
                uses_services,
            )
            granted["web_person"] = WebPersonService(asyncio.get_running_loop(), run)

        # 声明式服务固定发起插件、会话和主体，接收方始终获得自己插件的上下文。
        services = PluginContext.bind_services(plugin_name, principal, uses_services, dispatch)
        granted["services"] = services
        granted.update(self._service_groups(services))
        for service, field, adapter in (
            ("chat.ledger_switched", "chat_ledger_switched", notify_ledger_switch),
            ("chat.urgent_offer", "chat_urgent_offer", notify_urgent_offer),
            ("pendo.day_summary", "pendo_day_summary", read_day_summary),
            ("voice.synthesize_text", "voice_synthesis", call_text_service),
            ("chat.reply", "chat_reply", call_text_service),
        ):
            if service in uses_services:
                granted[field] = functools.partial(adapter, declared(service))
        for service, field in (
            ("arxiv.feedback", "paper_feedback_for"),
            ("agent.summary", "agent_summary_for"),
        ):
            if service in uses_services:
                read = functools.partial(self._read_as_person, plugin_name, request_id, service)
                granted[field] = functools.partial(read_person_summary, read)
        if "codex.enqueue_arxiv_summary" in uses_services and self._codex_arxiv_authorized(
            principal
        ):
            granted["codex_arxiv_summary"] = functools.partial(
                self._enqueue_codex_arxiv_summary, plugin_name, principal, request_id
            )
        if principal.is_system and "codex.travel_postcards" in uses_services:
            granted["travel_postcards"] = functools.partial(
                create_travel_postcard, declared("codex.travel_postcards")
            )

        if user:
            authorized = functools.partial(self._agent_user_authorized, principal)
            if "agent.handle_turn" in uses_services:
                calls = {
                    method: declared(f"agent.{method}")
                    for method in ("handle_turn", "report_delivery", "schedules")
                    if f"agent.{method}" in uses_services
                }
                granted["agent_turn"] = agent_turn_methods(authorized, calls)
            if "user_schedules" in declared_capabilities and principal.is_private:
                owner = cast(int, principal.user_id)
                # 私聊所有者已由不可变主体签发；三个方法固定同一个所有者。
                granted["user_schedules"] = SimpleNamespace(
                    create  = functools.partial(self.app._create_user_schedule, owner),
                    entries = functools.partial(self.app._list_user_schedules, owner),
                    cancel  = functools.partial(self.app._cancel_user_schedule, owner),
                )
            for service, field, code, tool in (
                ("codex.agent_task", "codex_agent", "codex.codex", "codex"),
                ("qingssh.agent_command", "ssh_agent", "qingssh.ssh", "ssh"),
            ):
                check = permit(code)
                if service in uses_services and check():
                    granted[field] = tool_methods(tool, check, declared(service))
            local = permit("shell.shell")
            if "local_tools" in declared_capabilities and local():
                granted["local_tools"] = functools.partial(require_permission, local)
            if "command_runner" in declared_capabilities:
                granted["command_runner"] = functools.partial(
                    self._run_agent_command, plugin_name, principal, request_id
                )
            owner_calls = {
                m: declared(f"agent.{m}")
                for m in AGENT_OWNER_METHODS
                if f"agent.{m}" in uses_services
            }
            if owner_calls and principal.is_private and not principal.unattended:
                granted["agent_owner"] = owner_methods(authorized, owner_calls)
            for service, field in (
                ("arxiv.feedback", "paper_feedback"),
                ("chat.rhythm", "chat_rhythm"),
            ):
                if service in uses_services:
                    granted[field] = functools.partial(read_scope_summary, declared(service))
            resetting = permit(
                "xiaoqing_chat.xc.reset"
                if principal.is_private
                else "xiaoqing_chat.xc.reset.confirm"
            )
            if "forget_scope" in declared_capabilities and resetting():

                async def forget() -> ForgetOutcome:
                    require_permission(resetting)
                    return await self.forget_scope(principal.scope)

                granted["scope_forget"] = forget

        granted["ai"] = self._plugin_ai(plugin_name)
        return PluginCapabilities(**granted)

    @staticmethod
    def _service_groups(services: Mapping[str, Callable[..., Awaitable[Any]]]) -> dict[str, Any]:
        groups: dict[str, Any] = {}
        for field, prefix, names in (
            ("memory", "memory", MEMORY_METHODS),
            ("companion", "companion", COMPANION_METHODS),
            ("life_context", "life", ("turn_context", "export_memes")),
        ):
            methods = {
                name: services[f"{prefix}.{name}"]
                for name in names
                if f"{prefix}.{name}" in services
            }
            if methods:
                groups[field] = SimpleNamespace(**methods)
        return groups

    def _plugin_ai(self, plugin_name: str) -> AIService:
        async def call_ai(route: Callable[..., Awaitable[Any]], **request: Any) -> Any:
            session = self.app.http_session
            if session is None or session.closed:
                raise RuntimeError("shared HTTP session is unavailable")
            snapshot = self.app.config_manager.snapshot()
            return await route(
                session     = session,
                config      = snapshot.config,
                secrets     = snapshot.secrets,
                plugin_name = plugin_name,
                **request,
            )

        def list_ai_models(
            *,
            route_name: str,
            required_modalities: tuple[str, ...] = ("text",),
        ) -> tuple[AIModelInfo, ...]:
            snapshot = self.app.config_manager.snapshot()
            return cast(
                tuple[AIModelInfo, ...],
                list_configured_models(
                    config              = snapshot.config,
                    secrets             = snapshot.secrets,
                    plugin_name         = plugin_name,
                    route_name          = route_name,
                    required_modalities = required_modalities,
                ),
            )

        return AIService(
            functools.partial(call_ai, complete_configured_route),
            list_ai_models,
            functools.partial(call_ai, transcribe_configured_route),
        )

    def settings(
        self,
        plugin_name: str,
        snapshot: ConfigSnapshot | None = None,
    ) -> PluginSettingsSnapshot:
        """配置和密钥取自同一代快照，并且只暴露给当前插件。"""
        source = self.app.config_manager.snapshot() if snapshot is None else snapshot
        cached = self._settings.get(plugin_name)
        if cached is not None and cached.revision == source.revision:
            return cached
        settings = PluginSettingsSnapshot(
            config=plugin_view(plugin_name, source.config),
            secrets=plugin_view(plugin_name, source.secrets, secrets=True),
            revision       = source.revision,
            config_status  = source.config_status.value,
            secrets_status = source.secrets_status.value,
        )
        self._settings[plugin_name] = settings
        return settings

    def _forget_pending(self) -> dict[str, list[str]]:
        """还欠着没清的范围：``{插件名: [范围, ...]}``。"""

        data: Any = AtomicJsonStore(self.app.plugin_manager.data_root / FORGET_PENDING_FILE).read(
            {}
        )
        pending = data.get("pending") if isinstance(data, dict) else None
        return {
            str(name): [str(scope) for scope in scopes]
            for name, scopes in (pending.items() if isinstance(pending, dict) else ())
            if isinstance(scopes, list) and scopes
        }

    async def forget_scope(self, scope: str) -> ForgetOutcome:
        """忘掉 ``scope``，返回这次还没清成、已记下的插件名。"""

        self.app.scheduled_settlements.forget(scope)
        if scope.startswith("u"):
            removed = await asyncio.to_thread(self.app.user_schedules.remove_owner, int(scope[1:]))
            for schedule_id in removed:
                self.app.scheduler.remove_job(f"{JOB_PREFIX}{schedule_id}")
        plugins = self.app.plugin_manager
        # 磁盘上声明了 forget 的插件和它的数据目录里有没有东西；没加载、也没存过数据的没有东西可忘
        on_disk = await asyncio.to_thread(
            lambda: {
                name: plugins.has_plugin_data(name) for name in plugins.plugins_declaring_forget()
            }
        )
        names = {
            name for name, stored in on_disk.items() if stored or plugins.get(name) is not None
        }
        names.update(
            name
            for name in plugins.list_plugins()
            if (loaded := plugins.get(name)) is not None and loaded.definition.forget
        )
        unloaded = tuple(sorted(name for name in names if plugins.get(name) is None))
        missed   = await self._run_forgets([(name, scope) for name in sorted(names)])
        failed   = tuple(name for name, _scope in missed if name not in unloaded)
        logger.info(
            LogEvent(
                "forget.scope",
                scope    = scope,
                plugins  = len(names),
                failed   = len(failed),
                unloaded = len(unloaded),
            )
        )
        return ForgetOutcome(failed=failed, unloaded=unloaded)

    async def _forget_one(self, name: str, scope: str) -> bool:
        """让插件 ``name`` 清掉 ``scope``；它没加载、出错、超时或正在关闭时返回 ``False``。"""

        loaded = self.app.plugin_manager.get(name)
        if loaded is None or loaded.definition.forget is None:
            return False
        callback = getattr(loaded.module, loaded.definition.forget)
        context  = self.app.plugin_manager.build_context(
            name, principal=self.app.identity_service.issue(kind="lifecycle")
        )
        try:
            await asyncio.wait_for(
                invoke_loaded_plugin(loaded, functools.partial(callback, scope, context)),
                FORGET_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            logger.warning(LogEvent("forget.failed", plugin=name, scope=scope, error=exc))
            return False
        return True

    async def _run_forgets(self, targets: list[tuple[str, str]]) -> list[tuple[str, str]]:
        """``(插件名, 范围)`` 逐个同时去清（没加载的不调用，按没清成算），把结果记进待清表；返回没清成的。

        没清成的里有加载着的插件时，排好 ``FORGET_RETRY_SECONDS`` 秒后的重试。
        """

        cleared = await asyncio.gather(*(self._forget_one(name, scope) for name, scope in targets))
        failed = [target for target, ok in zip(targets, cleared, strict=True) if not ok]
        async with self._forget_lock.get():
            pending = self._forget_pending()
            for (name, scope), ok in zip(targets, cleared, strict=True):
                owed          = [item for item in pending.get(name, []) if item != scope]
                pending[name] = owed if ok else [*owed, scope]
            kept = {name: scopes for name, scopes in sorted(pending.items()) if scopes}
            # 备份写成同一份：清成了的范围不留在上一代的 .bak 里
            await asyncio.to_thread(
                AtomicJsonStore(
                    self.app.plugin_manager.data_root / FORGET_PENDING_FILE
                ).write_with_backup,
                {"version": 1, "pending": kept},
            )
        if any(self.app.plugin_manager.get(name) is not None for name, _scope in failed):
            self.app.scheduler.add_date_job(
                FORGET_RETRY_JOB, self.retry_forgets, time.time() + FORGET_RETRY_SECONDS
            )
        return failed

    async def retry_forgets(self) -> None:
        """待清表里加载着的插件各项再试一次；没加载的留在表里，等它加载时再试。"""

        with log_scope(new_request_id()):
            targets = [
                (name, scope)
                for name, scopes in self._forget_pending().items()
                if self.app.plugin_manager.get(name) is not None
                for scope in scopes
            ]
            if targets:
                failed = await self._run_forgets(targets)
                logger.info(LogEvent("forget.retried", count=len(targets), failed=len(failed)))

    def queue_forget_retry(self) -> None:
        if any(self.app.plugin_manager.get(name) is not None for name in self._forget_pending()):
            self.app.scheduler.add_date_job(FORGET_RETRY_JOB, self.retry_forgets, time.time())
