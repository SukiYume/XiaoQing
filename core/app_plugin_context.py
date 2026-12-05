"""负责插件上下文、能力签发、服务调用和范围清理。"""

from __future__ import annotations

import asyncio
import functools
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from .ai import (
    AICompletionResult,
    AIModelInfo,
    complete_configured_route,
    list_configured_models,
    transcribe_configured_route,
)
from .atomic_store import AtomicJsonStore
from .capabilities import (
    AGENT_OWNER_METHODS,
    COMPANION_METHODS,
    MEMORY_METHODS,
    AgentOwnerService,
    AgentTurnService,
    AIService,
    ChatHistoryService,
    ChatReplyService,
    CodexAgentTaskService,
    CodexArxivSummaryService,
    CommandRunnerService,
    CompanionService,
    ConfigSubscriptionService,
    InboundBacklogService,
    LedgerSwitchedService,
    LifeContextService,
    LocalToolsService,
    MemoryService,
    OneBotActionsService,
    OneBotMediaService,
    PendoDaySummaryService,
    PersonSummaryService,
    ScopeForgetService,
    ScopeSummaryService,
    SecretAdminService,
    SSHAgentCommandService,
    TravelPostcardsService,
    UrgentOfferService,
    UserSchedulesService,
    VoiceSynthesisService,
    WebPersonService,
)
from .context import PluginContext, _scoped_plugin_config, _scoped_plugin_secrets
from .interfaces import (
    ForgetOutcome,
    PluginCapabilities,
    PluginPrincipal,
    PluginSettingsSnapshot,
)
from .log import LogEvent, log_scope, new_request_id
from .plugin_execution import invoke_loaded_plugin
from .router import command_access
from .user_schedules import JOB_PREFIX

if TYPE_CHECKING:
    import asyncio

    import aiohttp

    from .capabilities import AppIdentityService
    from .config import ConfigManager, ConfigSnapshot
    from .dispatcher import Dispatcher
    from .inbound_backlog import InboundBacklog
    from .metrics import MetricsCollector
    from .plugin_manager import PluginManager
    from .router import CommandRouter
    from .session import SessionManager

if TYPE_CHECKING:
    from .capabilities import AppIdentityService
    from .lifecycle import LazyAsyncLock
    from .plugin_manager import PluginManager
    from .scheduled_settlements import ScheduledSettlements
    from .scheduler import SchedulerManager
    from .user_schedules import UserScheduleBook

logger = logging.getLogger(__name__)


_SHELL_COMMAND = "shell.shell"


_SSH_COMMAND = "qingssh.ssh"


_CODEX_COMMAND = "codex.codex"


_SET_SECRET_COMMAND = "bot_core.set_secret"


_QQ_COMMAND = "xiaoqing_chat.qq"


_RESET_COMMAND = "xiaoqing_chat.xc.reset"


_RESET_CONFIRM_COMMAND = "xiaoqing_chat.xc.reset.confirm"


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
        if type(group_id) is not int or group_id <= 0:
            return False
        return any(
            target.kind == "group" and target.target_id == group_id
            for target in principal.delivery_targets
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


class AppPluginContextMixin:
    """集中管理插件可见配置、身份能力和声明式跨插件服务。"""

    if TYPE_CHECKING:
        root                           : Path
        config_manager                 : ConfigManager
        identity_service               : AppIdentityService
        http_session                   : aiohttp.ClientSession | None
        router                         : CommandRouter
        plugin_manager                 : PluginManager
        metrics                        : MetricsCollector
        session_manager                : SessionManager
        dispatcher                     : Dispatcher
        inbound_backlog                : InboundBacklog
        _plugin_settings_cache         : dict[tuple[str, int], PluginSettingsSnapshot]
        _plugin_settings_cache_revision: int | None

        async def _send_action(
            self,
            action: dict[str, Any],
            wait_ws_seconds: float = 0.0,
        ) -> bool | None: ...
        @staticmethod
        def _tag_action_source(
            action: dict[str, Any],
            plugin_name: str,
        ) -> dict[str, Any]: ...
        async def _request_onebot_action(
            self,
            action_name: str,
            params: dict[str, Any],
        ) -> dict[str, Any] | None: ...
        def reload_config(self) -> None: ...
        def _reload_plugins(self) -> asyncio.Task[bool] | None: ...
        async def _create_user_schedule(
            self,
            owner: int,
            trigger: Mapping[str, Any],
            task: str,
            data: Mapping[str, Any],
        ) -> dict[str, Any]: ...
        async def _list_user_schedules(self, owner: int) -> list[dict[str, Any]]: ...
        async def _cancel_user_schedule(self, owner: int, schedule_id: str) -> bool: ...

        scheduler            : SchedulerManager
        scheduled_settlements: ScheduledSettlements
        user_schedules       : UserScheduleBook
        _forget_lock         : LazyAsyncLock

    def _build_plugin_context(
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
                principal = self.identity_service.issue_user_principal(
                    {},
                    user_id    = user_id,
                    group_id   = group_id,
                    is_private = group_id is None,
                )
            else:
                principal = self.identity_service.issue(
                    kind     = "lifecycle",
                    group_id = group_id,
                )
        elif not self.identity_service.owns(principal):
            raise PermissionError("plugin context principal was not issued by this application")
        if principal.kind == "user":
            try:
                context_user_id   = int(user_id) if user_id is not None else None
                principal_user_id = (
                    int(principal.user_id) if principal.user_id is not None else None
                )
                context_group_id   = int(group_id) if group_id is not None else None
                principal_group_id = (
                    int(principal.group_id) if principal.group_id is not None else None
                )
            except (TypeError, ValueError) as exc:
                raise PermissionError("invalid user principal identifiers") from exc
            if (context_user_id, context_group_id) != (
                principal_user_id,
                principal_group_id,
            ):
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
            return await self._send_action(
                self._tag_action_source(action, plugin_name),
                wait_ws_seconds=2.0,
            )

        plugin_settings = self._plugin_settings_snapshot(plugin_name)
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
            runtime_root=self.root,
            http_session=self.http_session,
            send_action=send_action,
            reload_config=self.reload_config,
            reload_plugins=self._reload_plugins,
            get_command_catalog=self.router.get_command_catalog,
            list_plugins=self.plugin_manager.list_plugins,
            metrics=self.metrics,
            session_manager=self.session_manager,
            current_user_id=user_id,
            current_group_id=group_id,
            mute_control=self.dispatcher,
            settings_reader=lambda: self._plugin_settings_snapshot(plugin_name),
            secret_reader=lambda path: self.config_manager.get_plugin_secret(plugin_name, path),
            secret_writer=lambda path, value: self.config_manager.set_plugin_secret(
                plugin_name, path, value
            ),
            secret_deleter=lambda path: self.config_manager.delete_plugin_secret(plugin_name, path),
            principal=principal,
            capabilities=capabilities,
            request_id=request_id,
            state=state,
        )

    async def _invoke_declared_service(
        self,
        *,
        caller_plugin: str,
        service_name: str,
        principal: PluginPrincipal,
        request_id: str | None,
        payload: object,
        granted_capabilities: frozenset[str] = frozenset(),
    ) -> Any:
        if not self.identity_service.owns(principal):
            raise PermissionError("plugin service principal was not issued by this application")
        loaded, service = self.plugin_manager.resolve_service(
            caller_plugin        = caller_plugin,
            service_name         = service_name,
            granted_capabilities = granted_capabilities,
        )
        user_id        = principal.user_id if principal.kind == "user" else None
        group_id       = principal.group_id if principal.kind == "user" else None
        target_context = self.plugin_manager.build_context(
            service.owner,
            user_id,
            group_id,
            request_id,
            principal,
        )

        return await invoke_loaded_plugin(
            loaded,
            functools.partial(service.callback, payload, target_context),
        )

    def _codex_arxiv_authorized(self, principal: PluginPrincipal) -> bool:
        """定时推荐由系统发起；用户触发时和 ``/codex`` 同权限。"""

        if principal.is_system:
            return self.identity_service.owns(principal)
        return self._may_use_command(principal, _CODEX_COMMAND)

    def _agent_user_authorized(self, principal: PluginPrincipal) -> bool:
        """agent 只替真实发消息的用户做事；能做什么由下面各项能力对应的命令权限决定。"""

        return (
            self.identity_service.owns(principal)
            and principal.kind == "user"
            and principal.user_id is not None
        )

    def _may_use_command(self, principal: PluginPrincipal, code: str) -> bool:
        """此人此刻在这里能不能用某条已发布命令。

        和命令执行同一处判断（``command_access``），Bot 管理员身份按当前配置；Core 发出的
        能力（agent 的本机工具、SSH、Codex，密钥管理，QQ 操作，arXiv 的 Codex 摘要）都由对应命令的
        plugin.json 声明决定，每次调用前复核。
        """

        if not self._agent_user_authorized(principal):
            return False
        node = next(
            (
                node
                for root in self.router.get_command_catalog()
                for node in root.walk()
                if node.code == code
            ),
            None,
        )
        return (
            node is not None
            and command_access(
                node, principal, is_bot_admin=self.identity_service.is_admin(principal.user_id)
            )
            is None
        )

    async def _run_agent_command(
        self,
        command_text: str,
        *,
        sender_name: str               = "",
        operation_id: str              = "",
        request_texts: tuple[str, ...] = (),
        caller_plugin: str,
        principal: PluginPrincipal,
        request_id: str | None,
    ) -> list[dict[str, Any]]:
        if not self._agent_user_authorized(principal):
            raise PermissionError("agent capability requires a user principal")
        return await self.dispatcher.run_command_text(
            command_text,
            user_id          = cast(int, principal.user_id),
            group_id         = principal.group_id,
            request_id       = request_id,
            excluded_plugins = frozenset({caller_plugin}),
            caller_plugin    = caller_plugin,
            group_role       = principal.group_role,
            sender_name      = sender_name,
            operation_id     = operation_id,
            request_texts    = request_texts,
        )

    def _declared_service_caller(
        self,
        plugin_name: str,
        principal: PluginPrincipal,
        request_id: str | None,
        service_name: str,
    ) -> Callable[[object], Awaitable[Any]]:
        """这个插件、这个主体调用一条已声明服务的函数：载荷进去，服务的返回值出来。"""

        async def invoke(payload: object) -> Any:
            return await self._invoke_declared_service(
                caller_plugin = plugin_name,
                service_name  = service_name,
                principal     = principal,
                request_id    = request_id,
                payload       = payload,
            )

        return invoke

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
            principal     = self.identity_service.issue_unattended_principal(user_id),
            request_id    = request_id,
            payload       = {},
        )

    def _build_life_capabilities(
        self,
        plugin_name: str,
        principal: PluginPrincipal,
        request_id: str | None,
        *,
        uses_services: frozenset[str],
    ) -> dict[str, Any]:
        """网上生活只关于小青自己，不按用户身份门控，系统主体（定时任务）也可用。"""

        if "life.turn_context" not in uses_services:
            return {}

        declared = functools.partial(
            self._declared_service_caller, plugin_name, principal, request_id
        )

        export = declared("life.export_memes") if "life.export_memes" in uses_services else None
        return {"life_context": LifeContextService(declared("life.turn_context"), export)}

    def _build_memory_capabilities(
        self,
        plugin_name: str,
        principal: PluginPrincipal,
        request_id: str | None,
        *,
        uses_services: frozenset[str],
    ) -> dict[str, Any]:
        """统一记忆：声明了哪项才给哪项；系统主体（定时任务）也可用。

        调用方名字和用户主体所在的会话（群聊 ``g<群号>``，私聊 ``u<QQ号>``）由这里写进载荷，
        调用方不能自己声明；系统主体的范围为空，由记忆插件按调用方的规则判断。
        """

        methods = {
            method: f"memory.{method}"
            for method in MEMORY_METHODS
            if f"memory.{method}" in uses_services
        }
        if not methods:
            return {}

        declared = functools.partial(
            self._declared_service_caller, plugin_name, principal, request_id
        )

        return {
            "memory": MemoryService(
                plugin_name,
                "user" if principal.kind == "user" else "system",
                principal.scope,
                {method: declared(name) for method, name in methods.items()},
            )
        }

    def _build_companion_capabilities(
        self,
        plugin_name: str,
        principal: PluginPrincipal,
        request_id: str | None,
        *,
        uses_services: frozenset[str],
    ) -> dict[str, Any]:
        """主动素材的账本：声明了哪项才给哪项，系统主体（定时任务）也可用；调用方名字由这里写进载荷。

        账本插件另有 ``chat_ledger_switched``：开关一本账之后告诉聊天，范围和状态在载荷里；``chat_urgent_offer``：
        收下一条高优或快到期的素材后告诉聊天，范围和编号在载荷里；``pendo_day_summary``：按范围取私聊对象
        今天的日程负荷；``paper_feedback_for`` 和 ``agent_summary_for``：按范围取私聊对象的论文反馈和 agent 的
        条数，以他的无人值守主体调用（``_read_as_person``）。
        """

        declared = functools.partial(
            self._declared_service_caller, plugin_name, principal, request_id
        )
        person  = functools.partial(self._read_as_person, plugin_name, request_id)
        methods = {
            method: declared(f"companion.{method}")
            for method in COMPANION_METHODS
            if f"companion.{method}" in uses_services
        }
        granted: dict[str, Any] = (
            {"companion": CompanionService(plugin_name, methods)} if methods else {}
        )
        if "chat.ledger_switched" in uses_services:
            granted["chat_ledger_switched"] = LedgerSwitchedService(
                declared("chat.ledger_switched")
            )
        if "chat.urgent_offer" in uses_services:
            granted["chat_urgent_offer"] = UrgentOfferService(declared("chat.urgent_offer"))
        if "pendo.day_summary" in uses_services:
            granted["pendo_day_summary"] = PendoDaySummaryService(declared("pendo.day_summary"))
        for service, field in (
            ("arxiv.feedback", "paper_feedback_for"),
            ("agent.summary", "agent_summary_for"),
        ):
            if service in uses_services:
                granted[field] = PersonSummaryService(functools.partial(person, service))
        return granted

    def _build_agent_capabilities(
        self,
        plugin_name: str,
        principal: PluginPrincipal,
        request_id: str | None,
        *,
        declared_capabilities: frozenset[str],
        uses_services: frozenset[str],
    ) -> dict[str, Any]:
        """agent 能力和对应命令同一套权限，每次调用都重新确认。

        对话入口和命令执行签发给每个用户，命令照常按各自声明的权限与场景检查，和本人
        直接发送时一样；本机代码执行与文件读写跟随 ``/shell``，SSH 跟随 ``/ssh``，Codex
        跟随 ``/codex``，都按这几条命令在 plugin.json 里的声明判断。私聊里的用户主体（包括
        定时任务到点时签发的无人值守主体）另有他本人的定时任务（``user_schedules``）。
        """

        if not self._agent_user_authorized(principal):
            return {}
        authorized = functools.partial(self._agent_user_authorized, principal)
        local      = functools.partial(self._may_use_command, principal, _SHELL_COMMAND)
        ssh        = functools.partial(self._may_use_command, principal, _SSH_COMMAND)
        codex      = functools.partial(self._may_use_command, principal, _CODEX_COMMAND)

        declared = functools.partial(
            self._declared_service_caller, plugin_name, principal, request_id
        )

        granted: dict[str, Any] = {}
        if "agent.handle_turn" in uses_services:
            granted["agent_turn"] = AgentTurnService(
                authorized,
                declared("agent.handle_turn"),
                declared("agent.report_delivery")
                if "agent.report_delivery" in uses_services
                else None,
                declared("agent.schedules") if "agent.schedules" in uses_services else None,
            )
        if "user_schedules" in declared_capabilities and principal.is_private:
            owner                     = cast(int, principal.user_id)
            granted["user_schedules"] = UserSchedulesService(
                authorized,
                functools.partial(self._create_user_schedule, owner),
                functools.partial(self._list_user_schedules, owner),
                functools.partial(self._cancel_user_schedule, owner),
            )
        if "codex.agent_task" in uses_services and codex():
            granted["codex_agent"] = CodexAgentTaskService(codex, declared("codex.agent_task"))
        if "qingssh.agent_command" in uses_services and ssh():
            granted["ssh_agent"] = SSHAgentCommandService(ssh, declared("qingssh.agent_command"))
        if "chat.history" in uses_services:
            granted["chat_history"] = ChatHistoryService(principal.scope, declared("chat.history"))
        if "local_tools" in declared_capabilities and local():
            granted["local_tools"] = LocalToolsService(local)
        if "command_runner" in declared_capabilities:
            granted["command_runner"] = CommandRunnerService(
                authorized,
                functools.partial(
                    self._run_agent_command,
                    caller_plugin = plugin_name,
                    principal     = principal,
                    request_id    = request_id,
                ),
            )
        # 他自己的 agent 状态只给他本人当面的私聊主体：无人值守的主体看不到、也批不了待批准项。
        owner_methods = {
            method: declared(f"agent.{method}")
            for method in AGENT_OWNER_METHODS
            if f"agent.{method}" in uses_services
        }
        if owner_methods and principal.is_private and not principal.unattended:
            granted["agent_owner"] = AgentOwnerService(authorized, owner_methods)
        return granted

    def _build_scope_capabilities(
        self,
        plugin_name: str,
        principal: PluginPrincipal,
        request_id: str | None,
        *,
        declared_capabilities: frozenset[str],
        uses_services: frozenset[str],
    ) -> dict[str, Any]:
        """用户主体所在范围的两行摘要和忘掉这个范围：只签发给用户主体，范围按主体定。

        论文反馈和节律的范围由所有者插件按服务上下文里的主体判断；忘掉的范围是 ``principal.scope``，
        权限和 ``/xc 重置``（群里是 ``/xc 重置 确认``）相同，签发和每次调用前都复核。
        """

        if not self._agent_user_authorized(principal):
            return {}
        declared = functools.partial(
            self._declared_service_caller, plugin_name, principal, request_id
        )
        granted: dict[str, Any] = {}
        if "arxiv.feedback" in uses_services:
            granted["paper_feedback"] = ScopeSummaryService(declared("arxiv.feedback"))
        if "chat.rhythm" in uses_services:
            granted["chat_rhythm"] = ScopeSummaryService(declared("chat.rhythm"))
        reset     = _RESET_COMMAND if principal.is_private else _RESET_CONFIRM_COMMAND
        resetting = functools.partial(self._may_use_command, principal, reset)
        if "forget_scope" in declared_capabilities and resetting():
            granted["scope_forget"] = ScopeForgetService(
                resetting, functools.partial(self._forget_scope, principal.scope)
            )
        return granted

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
            principal = self.identity_service.issue_user_principal(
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
        *,
        caller_plugin: str,
        principal: PluginPrincipal,
        request_id: str | None,
        date: str,
        links: list[str],
    ) -> str:
        if not self._codex_arxiv_authorized(principal):
            raise PermissionError("Codex arXiv capability is no longer authorized")
        return cast(
            str,
            await self._invoke_declared_service(
                caller_plugin        = caller_plugin,
                service_name         = "codex.enqueue_arxiv_summary",
                principal            = principal,
                request_id           = request_id,
                payload              = {"date": date, "links": links},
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
        is_system    = principal.is_system and self.identity_service.owns(principal)
        is_bot_admin = (
            principal.kind == "user"
            and self.identity_service.owns(principal)
            and self.identity_service.is_admin(principal.user_id)
        )
        secret_admin       = None
        may_manage_secrets = functools.partial(
            self._may_use_command, principal, _SET_SECRET_COMMAND
        )
        if "secret_admin" in declared_capabilities and may_manage_secrets():
            secret_admin = SecretAdminService(
                _authorized = may_manage_secrets,
                _snapshot   = lambda: self.config_manager.snapshot().secrets,
                _writer     = self.config_manager.update_secret,
            )

        onebot_media = None
        if "onebot_media" in declared_capabilities:
            onebot_media = OneBotMediaService(self._request_onebot_action)

        onebot_actions = None
        may_operate_qq = functools.partial(self._may_use_command, principal, _QQ_COMMAND)
        if "onebot_actions" in declared_capabilities and may_operate_qq():
            onebot_actions = OneBotActionsService(may_operate_qq, self._request_onebot_action)

        inbound_backlog = None
        if "inbound_backlog" in declared_capabilities and principal.kind == "user":
            inbound_backlog = InboundBacklogService(
                functools.partial(
                    self.inbound_backlog.waiting, principal.user_id, principal.group_id
                )
            )

        config_subscription = None
        if "config_subscription" in declared_capabilities:

            def subscribe(
                callback: Callable[[Mapping[str, Any]], Any],
            ) -> Callable[[], None]:
                def relay(snapshot: ConfigSnapshot) -> Any:
                    return callback(_scoped_plugin_config(plugin_name, snapshot.config))

                return cast(Callable[[], None], self.config_manager.on_reload(relay))

            config_subscription = ConfigSubscriptionService(subscribe)

        # 网页上登录的人：能力在每次调用时按他的身份重算，不含这一项本身。
        web_person = None
        if "web_person" in declared_capabilities:
            web_person = WebPersonService(
                asyncio.get_running_loop(),
                functools.partial(
                    self._run_as_web_person,
                    plugin_name,
                    declared_capabilities - {"web_person"},
                    uses_services,
                ),
            )

        codex_arxiv_summary = None
        if "codex.enqueue_arxiv_summary" in uses_services and self._codex_arxiv_authorized(
            principal
        ):
            codex_arxiv_summary = CodexArxivSummaryService(
                _authorized = lambda: self._codex_arxiv_authorized(principal),
                _enqueue    = functools.partial(
                    self._enqueue_codex_arxiv_summary,
                    caller_plugin = plugin_name,
                    principal     = principal,
                    request_id    = request_id,
                ),
            )

        travel_postcards = None
        if is_system and "codex.travel_postcards" in uses_services:
            travel_postcards = TravelPostcardsService(
                self._declared_service_caller(
                    plugin_name, principal, request_id, "codex.travel_postcards"
                )
            )

        declared = functools.partial(
            self._declared_service_caller, plugin_name, principal, request_id
        )
        voice_synthesis = (
            VoiceSynthesisService(declared("voice.synthesize_text"))
            if "voice.synthesize_text" in uses_services
            else None
        )
        chat_reply = (
            ChatReplyService(declared("chat.reply")) if "chat.reply" in uses_services else None
        )

        async def complete_ai_route(**request: Any) -> AICompletionResult:
            """用当前原子配置快照执行插件自己的 AI route；调用参数原样交给 ``ai.py``。"""

            session = self.http_session
            if session is None or session.closed:
                raise RuntimeError("shared HTTP session is unavailable")
            snapshot = self.config_manager.snapshot()
            return await complete_configured_route(
                session     = session,
                config      = snapshot.config,
                secrets     = snapshot.secrets,
                plugin_name = plugin_name,
                **request,
            )

        async def transcribe_ai_route(**request: Any) -> str:
            session = self.http_session
            if session is None or session.closed:
                raise RuntimeError("shared HTTP session is unavailable")
            snapshot = self.config_manager.snapshot()
            return await transcribe_configured_route(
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
            snapshot = self.config_manager.snapshot()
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

        return PluginCapabilities(
            is_bot_admin        = is_bot_admin,
            is_system           = is_system,
            secret_admin        = secret_admin,
            onebot_media        = onebot_media,
            onebot_actions      = onebot_actions,
            inbound_backlog     = inbound_backlog,
            config_subscription = config_subscription,
            codex_arxiv_summary = codex_arxiv_summary,
            travel_postcards    = travel_postcards,
            voice_synthesis     = voice_synthesis,
            chat_reply          = chat_reply,
            web_person          = web_person,
            ai                  = AIService(complete_ai_route, list_ai_models, transcribe_ai_route),
            **self._build_life_capabilities(
                plugin_name,
                principal,
                request_id,
                uses_services=uses_services,
            ),
            **self._build_agent_capabilities(
                plugin_name,
                principal,
                request_id,
                declared_capabilities = declared_capabilities,
                uses_services         = uses_services,
            ),
            **self._build_memory_capabilities(
                plugin_name,
                principal,
                request_id,
                uses_services=uses_services,
            ),
            **self._build_companion_capabilities(
                plugin_name,
                principal,
                request_id,
                uses_services=uses_services,
            ),
            **self._build_scope_capabilities(
                plugin_name,
                principal,
                request_id,
                declared_capabilities = declared_capabilities,
                uses_services         = uses_services,
            ),
        )

    def _plugin_settings_snapshot(
        self,
        plugin_name: str,
        snapshot: ConfigSnapshot | None = None,
    ) -> PluginSettingsSnapshot:
        """配置和密钥取自同一代快照，并且只暴露给当前插件。"""
        source = self.config_manager.snapshot() if snapshot is None else snapshot
        if self._plugin_settings_cache_revision != source.revision:
            self._plugin_settings_cache.clear()
            self._plugin_settings_cache_revision = source.revision
        cache_key = (plugin_name, source.revision)
        cached    = self._plugin_settings_cache.get(cache_key)
        if cached is not None:
            return cached
        settings = PluginSettingsSnapshot(
            config         = _scoped_plugin_config(plugin_name, source.config),
            secrets        = _scoped_plugin_secrets(plugin_name, source.secrets),
            revision       = source.revision,
            config_status  = source.config_status.value,
            secrets_status = source.secrets_status.value,
        )
        self._plugin_settings_cache[cache_key] = settings
        return settings

    def _forget_pending_store(self) -> AtomicJsonStore:
        return AtomicJsonStore(self.plugin_manager.data_root / FORGET_PENDING_FILE)

    def _forget_pending(self) -> dict[str, list[str]]:
        """还欠着没清的范围：``{插件名: [范围, ...]}``。"""

        data: Any = self._forget_pending_store().read({})
        pending   = data.get("pending") if isinstance(data, dict) else None
        return {
            str(name): [str(scope) for scope in scopes]
            for name, scopes in (pending.items() if isinstance(pending, dict) else ())
            if isinstance(scopes, list) and scopes
        }

    async def _forget_scope(self, scope: str) -> ForgetOutcome:
        """忘掉 ``scope``，返回这次还没清成、已记下的插件名。"""

        self.scheduled_settlements.forget(scope)
        if scope.startswith("u"):
            removed = await asyncio.to_thread(self.user_schedules.remove_owner, int(scope[1:]))
            for schedule_id in removed:
                self.scheduler.remove_job(f"{JOB_PREFIX}{schedule_id}")
        plugins = self.plugin_manager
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

        loaded = self.plugin_manager.get(name)
        if loaded is None or loaded.definition.forget is None:
            return False
        callback = getattr(loaded.module, loaded.definition.forget)
        context  = self.plugin_manager.build_context(
            name, principal=self.identity_service.issue(kind="lifecycle")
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
                self._forget_pending_store().write_with_backup, {"version": 1, "pending": kept}
            )
        if any(self.plugin_manager.get(name) is not None for name, _scope in failed):
            self.scheduler.add_date_job(
                FORGET_RETRY_JOB, self._retry_forgets, time.time() + FORGET_RETRY_SECONDS
            )
        return failed

    async def _retry_forgets(self) -> None:
        """待清表里加载着的插件各项再试一次；没加载的留在表里，等它加载时再试。"""

        with log_scope(new_request_id()):
            targets = [
                (name, scope)
                for name, scopes in self._forget_pending().items()
                if self.plugin_manager.get(name) is not None
                for scope in scopes
            ]
            if targets:
                failed = await self._run_forgets(targets)
                logger.info(LogEvent("forget.retried", count=len(targets), failed=len(failed)))

    def _queue_forget_retry(self, plugin_name: str) -> None:
        """插件 ``plugin_name`` 变了（``startup`` 是启动或调度器重建）：它加载着、还欠着没清的范围时
        马上重试（启动时是表里任何一个加载着的插件）。"""

        owing = [
            name for name in self._forget_pending() if self.plugin_manager.get(name) is not None
        ]
        if plugin_name in owing or (plugin_name == "startup" and owing):
            self.scheduler.add_date_job(FORGET_RETRY_JOB, self._retry_forgets, time.time())
