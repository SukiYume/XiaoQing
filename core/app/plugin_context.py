"""负责插件上下文、能力签发、服务调用和范围清理。"""

from __future__ import annotations

import asyncio
import functools
import logging
import re
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

from core.runtime.context import PluginContext, plugin_view
from core.runtime.models import CAPABILITY_COMMANDS, PluginServiceManifest
from core.runtime.user_schedules import JOB_PREFIX, scheduled_in
from core.sdk.address import (
    PeerId,
    channel_context,
    format_owner_id,
    is_private_scope,
    owner_scope,
    parse_owner_id,
    parse_scope,
    peer_text,
)
from core.sdk.ai import (
    AIModelInfo,
    complete_configured_route,
    embed_configured_route,
    list_configured_models,
    transcribe_configured_route,
)
from core.sdk.capabilities import (
    AIService,
    SecretAdminService,
    call_channel_action,
    invoke_settled,
    read_person_summary,
    require_permission,
)
from core.sdk.interfaces import (
    MAX_COMMAND_REQUEST_TEXT_CHARS,
    MAX_COMMAND_REQUEST_TEXTS,
    ForgetOutcome,
    OwnerHook,
    OwnerMigration,
    PluginCapabilities,
    PluginPrincipal,
    PluginSettingsSnapshot,
)
from core.sdk.router import command_access
from core.sdk.types import CanonicalAction
from core.shared.atomic_store import load_json, write_json
from core.shared.lifecycle import to_thread_owned
from core.shared.log import LogEvent, log_scope, new_request_id

if TYPE_CHECKING:
    from core.app import XiaoQingApp

logger = logging.getLogger(__name__)

# 这几个命名空间的服务另外合成一个对象，插件用 ``capabilities.memory.record(...)`` 的写法调用。
_SERVICE_GROUPS = {"memory": "memory", "companion": "companion", "life": "life_context"}

# 没清成的范围（插件没加载、出错或超时）记在数据根下的这个文件里，启动时和定时重试时接着清。
FORGET_PENDING_FILE    = "forget_pending.json"
FORGET_RETRY_JOB       = "core.forget_retry"
FORGET_TIMEOUT_SECONDS = 10.0  # 一个插件清一个范围最多等几秒，超时按没清成
FORGET_RETRY_SECONDS   = 300.0  # 加载着的插件有没清成的范围时，隔多久重试一次


class _ServiceView(Mapping[str, Callable[..., Awaitable[Any]]]):
    """插件声明的服务入口里此刻能用的那些；``present`` 在每次取用时判断这一项现在能不能用。"""

    def __init__(
        self, entries: Mapping[str, Callable[..., Awaitable[Any]]], present: Callable[[str], bool]
    ) -> None:
        self.entries = entries
        self.present = present

    def __getitem__(self, name: str) -> Callable[..., Awaitable[Any]]:
        if name not in self.entries or not self.present(name):
            raise KeyError(name)
        return self.entries[name]

    def __iter__(self) -> Iterator[str]:
        return (name for name in self.entries if self.present(name))

    def __len__(self) -> int:
        return sum(1 for _ in self)


def _scheduled_action_allowed(principal: PluginPrincipal, action: CanonicalAction) -> bool:
    mode = principal.schedule_delivery or "broadcast"
    if mode == "silent" or action.kind != "send_message" or action.target is None:
        return False
    if action.target.kind == "private":
        return mode == "targeted"
    return action.target in principal.delivery_targets


class PluginContextFactory:
    """创建插件上下文，按其清单与签发主体绑定服务，并管理待重试的遗忘请求。"""

    def __init__(self, app: XiaoQingApp) -> None:
        self.app                                          = app
        self._settings: dict[str, PluginSettingsSnapshot] = {}
        self._ownership                                   = asyncio.Lock()

    def build(
        self,
        plugin_name: str,
        plugin_dir: Path,
        data_dir: Path,
        state: dict[str, Any],
        user_id: PeerId | None                = None,
        group_id: PeerId | None               = None,
        request_id: str | None                = None,
        principal: PluginPrincipal | None     = None,
        declared_capabilities: frozenset[str] = frozenset(),
        uses_services: frozenset[str]         = frozenset(),
    ) -> Any:
        """构建插件上下文。没给 ``principal`` 时签发生命周期主体，这时 ``user_id``、``group_id`` 只作为上下文的当前用户和群，不带权限。"""

        if principal is None:
            principal = self.app.identity_service.issue(kind="lifecycle")
        elif not self.app.identity_service.owns(principal):
            raise PermissionError("plugin context principal was not issued by this application")
        if principal.kind == "user":
            identifiers = tuple(None if v is None else peer_text(v) for v in (user_id, group_id))
            if identifiers != (principal.user_id, principal.group_id):
                raise PermissionError("plugin context identifiers do not match its principal")

        async def send_action(action: CanonicalAction) -> bool | None:
            if not isinstance(action, CanonicalAction):
                return False
            if principal.kind == "user" and (
                action.channel_id != principal.channel_id
                or not self.app.identity_service.owns(principal)
            ):
                return False
            if principal.kind == "scheduled_system" and not _scheduled_action_allowed(
                principal, action
            ):
                logger.warning(
                    LogEvent(
                        "schedule.action_rejected",
                        plugin = plugin_name,
                        mode   = principal.schedule_delivery or "broadcast",
                        action = action.kind,
                    )
                )
                return False
            updates: dict[str, Any] = {"source_plugin": plugin_name}
            if (
                principal.kind == "scheduled_system"
                and action.target
                and action.target.kind == "private"
            ):
                _, recipient = self.app.identity_service.private_recipient(action.target)
                updates.update(target=recipient, channel_id=recipient.channel_id)
            return await self.app.send_action(action.model_copy(update=updates))

        plugin_settings = self.settings(plugin_name)
        capabilities    = self._build_plugin_capabilities(
            plugin_name, principal, request_id, declared_capabilities, uses_services
        )
        channel_settings = self.app.config.get("channels", {}).get(principal.channel_id, {})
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
            current_channel_id=principal.channel_id,
            channel_groups=tuple(channel_settings.get("default_group_ids", ())),
            current_user_id=principal.user_id if principal.kind == "user" else user_id,
            current_group_id=principal.group_id if principal.kind == "user" else group_id,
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
        payload: Mapping[str, Any],
        *,
        caller_plugin: str,
        service_name: str,
        principal: PluginPrincipal,
        request_id: str | None,
    ) -> Any:
        if not self.app.identity_service.owns(principal):
            raise PermissionError("plugin service principal was not issued by this application")
        loaded, service = self.app.plugin_manager.resolve_service(
            caller_plugin=caller_plugin, service_name=service_name
        )
        target_context = self.app.plugin_manager.build_context(
            service.owner, principal.user_id, principal.group_id, request_id, principal
        )
        target_context.caller = caller_plugin

        requested = payload.get("scope")
        if isinstance(requested, str) and is_private_scope(requested):
            # 副账号的私聊范围换成主账号的。
            address = parse_scope(requested)
            owner   = self.app.identity_service.resolve(
                format_owner_id(address.channel_id, address.target_id)
            )
            payload = {**payload, "scope": owner_scope(owner)}
        with channel_context(principal.channel_id):
            return await loaded.execution_gate.run(
                functools.partial(service.callback, payload, target_context)
            )

    def _agent_user_authorized(self, principal: PluginPrincipal) -> bool:
        """agent 只替真实发消息的用户做事；能做什么由下面各项能力对应的命令权限决定。"""

        return principal.kind == "user" and self.app.identity_service.owns(principal)

    def _may_use_command(self, principal: PluginPrincipal, code: str) -> bool:
        """此人此刻在这里能不能用某条已发布命令。

        和命令执行同一处判断（``command_access``），Bot 管理员身份按当前配置；Core 发出的
        能力（agent 的本机工具、SSH、Codex，密钥管理，通道原始操作，arXiv 的 Codex 摘要）都由对应命令的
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
                            is_bot_admin=self.app.identity_service.is_admin(
                                principal.user_id, principal.channel_id
                            ),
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
        channel = self.app.channel_manager.adapters.get(principal.channel_id)
        parts   = channel.command_segments(command_text.strip()) if channel else []
        if any(s.type == "mention" for s in parts):
            command_text = "".join(str(s.data["text"]) for s in parts if s.type == "text")
        return await self.app.dispatcher.run_command_text(
            command_text.strip(),
            mention_segments = [s.model_dump() for s in parts if s.type == "mention"],
            user_id          = cast(PeerId, principal.user_id),
            channel_id       = principal.channel_id,
            group_id         = principal.group_id,
            request_id       = request_id,
            caller_plugin    = caller_plugin,
            group_role       = principal.group_role,
            sender_name      = " ".join(str(sender_name or "").split())[:64],
            operation_id     = operation_id,
            request_texts    = texts[-MAX_COMMAND_REQUEST_TEXTS:],
        )

    async def _read_as_person(
        self, caller_plugin: str, request_id: str | None, service_name: str, user_id: PeerId
    ) -> Any:
        """以 ``user_id`` 此刻在私聊里的无人值守主体调用一条只读服务：所有者插件按主体给他本人的那份。

        账本汇总状态快照时调用方多是聊天的定时任务（系统主体），手里没有这个人的主体。
        """

        channel, person = parse_owner_id(user_id)
        return await self._invoke_declared_service(
            caller_plugin = caller_plugin,
            service_name  = service_name,
            principal     = self.app.identity_service.issue_unattended_principal(
                peer_text(person), channel
            ),
            request_id = request_id,
            payload    = {},
        )

    def _check_pending(self, migration: OwnerMigration) -> int:
        if self.app.scheduled_settlements.pending(migration.source_scope):
            raise ValueError("还有投递待结算，请稍后再试。")
        scopes = {migration.source_scope, migration.target_scope}
        for name, pending in self._forget_pending().items():
            if scopes.intersection(pending):
                raise ValueError(f"{name} 还有待遗忘的数据，请清理完成后再试。")
        return 0

    def _owner_hooks(self, *, switching: bool = False) -> tuple[dict[str, OwnerHook], list[str]]:
        """核对和搬移账号数据的回调，以及留有数据但没有加载的插件。

        ``switching`` 是同一个人换主账号，不再核对管理员，也不作废网页登录。
        """

        manager                     = self.app.plugin_manager
        hooks: dict[str, OwnerHook] = {
            "forget_pending": self._check_pending,
            "user_schedules": self.app.user_schedules.migrate_owner,
        }
        if not switching:
            hooks = {
                "admin"    : self.app.identity_service.check_admin_link,
                "web_login": self.app.web.logins.drop_alias,
                **hooks,
            }
        ready, missing = manager.storage_plugins("owner_data")
        for name in ready:
            loaded = manager.get(name)
            assert loaded and loaded.definition.owner_data
            callback = getattr(loaded.module, loaded.definition.owner_data)
            context  = manager.build_context(
                name, principal=self.app.identity_service.issue(kind="lifecycle")
            )
            hooks[name] = functools.partial(callback, context=context)
        return hooks, missing

    async def check_static_links(self) -> None:
        """副账号已有数据时拒绝启动。没有加载的插件核对不了，只记警告，不拖住其余功能。"""

        registry = self.app.identity_service.registry
        if registry.static:
            async with self._ownership:
                hooks, missing = self._owner_hooks()
                if missing:
                    logger.warning(LogEvent("identity.static_unchecked", plugins="+".join(missing)))
                await to_thread_owned(registry.check_static, hooks, asyncio.get_running_loop())

    async def _link_account(
        self, principal: PluginPrincipal, command: str, args: str
    ) -> tuple[str, str]:
        async with self._ownership:
            require_permission(lambda: self.app.identity_service.owns(principal))
            assert principal.user_id is not None
            raw       = format_owner_id(principal.channel_id, principal.user_id)
            migrating = command == "link" and args.strip() not in {"", "status", "code"}
            switching = args.split()[:1] == ["primary"]
            hooks, missing = self._owner_hooks(switching=switching) if migrating else ({}, [])
            if missing:
                raise ValueError(
                    f"{'、'.join(missing)} 留有数据但没有加载，无法核对归属。请先恢复这些插件再试。"
                )
            return await to_thread_owned(
                self.app.identity_service.registry.command,
                raw,
                command,
                args,
                hooks,
                asyncio.get_running_loop(),
            )

    def _user_schedule_service(self, principal: PluginPrincipal) -> SimpleNamespace:
        """这个人此刻所在会话的定时任务能力：私聊里看得到、取消得了他排的全部（含各个群里排的）；
        群里只有他在这个群里排的，新排的记在这个群名下，到点回这个群。"""

        owner = principal.person_id
        group = (
            None
            if principal.is_private
            else {
                "channel_id": principal.channel_id,
                "group_id"  : str(principal.group_id),
                "user_id"   : str(principal.user_id),
            }
        )

        def checked(method: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
            async def call(*args: Any) -> Any:
                async with self._ownership:
                    require_permission(lambda: self.app.identity_service.owns(principal))
                    return await method(*args)

            return call

        async def entries() -> list[dict[str, Any]]:
            mine = await asyncio.to_thread(self.app.user_schedules.entries, owner)
            if group is None:
                return mine
            return [
                entry
                for entry in mine
                if scheduled_in(entry, group["channel_id"], group["group_id"])
            ]

        async def cancel(schedule_id: str) -> bool:
            if not any(entry["id"] == schedule_id for entry in await entries()):
                return False
            return await self.app.cancel_user_schedule(owner, schedule_id)

        async def create(trigger: Any, task: Any, data: Any) -> dict[str, Any]:
            return await self.app.create_user_schedule(owner, trigger, task, data, group)

        return SimpleNamespace(
            create=checked(create), entries=checked(entries), cancel=checked(cancel)
        )

    def _channel_capabilities(
        self, principal: PluginPrincipal, declared_capabilities: frozenset[str]
    ) -> dict[str, Any]:
        granted: dict[str, Any] = {}
        transport               = self.app.channel_manager.adapters.get(principal.channel_id)
        if transport is None:
            return granted
        permission = CAPABILITY_COMMANDS["channel_actions"]
        if "channel_actions" in declared_capabilities and transport.capabilities.supports_admin:
            authorized = functools.partial(self._may_use_command, principal, permission)
            if authorized():
                granted["channel_actions"] = functools.partial(
                    call_channel_action, authorized, transport.request_admin
                )
        if "channel_media" in declared_capabilities and transport.capabilities.supports_media_fetch:
            granted["channel_media"] = SimpleNamespace(
                get_message       = transport.get_message,
                get_image         = transport.get_image,
                builtin_stickers  = transport.capabilities.builtin_stickers,
                sticker_catalog   = transport.capabilities.sticker_catalog,
                proxy_media_hosts = transport.capabilities.proxy_media_hosts,
            )
        return granted

    def _build_plugin_capabilities(
        self,
        plugin_name: str,
        principal: PluginPrincipal,
        request_id: str | None,
        declared_capabilities: frozenset[str],
        uses_services: frozenset[str],
    ) -> PluginCapabilities:
        user                    = principal.kind == "user"
        granted: dict[str, Any] = {
            "is_bot_admin": user
            and self.app.identity_service.is_admin(principal.user_id, principal.channel_id),
            "is_system": principal.is_system,
        }

        def permit(code: str) -> Callable[[], bool]:
            return functools.partial(self._may_use_command, principal, code)

        # Core 能力按插件清单和当前身份签发；特权操作在调用时再读取实时权限。
        secrets = permit(CAPABILITY_COMMANDS["secret_admin"])
        if "secret_admin" in declared_capabilities and secrets():
            granted["secret_admin"] = SecretAdminService(
                secrets,
                lambda: self.app.config_manager.snapshot().secrets,
                self.app.config_manager.update_secret,
            )
        granted.update(self._channel_capabilities(principal, declared_capabilities))
        if user and "inbound_backlog" in declared_capabilities:
            granted["inbound_backlog"] = functools.partial(
                self.app.inbound_backlog.waiting,
                principal.user_id,
                principal.group_id,
                principal.channel_id,
            )
        if (
            user
            and principal.is_private
            and not principal.unattended
            and "identity_link" in declared_capabilities
        ):
            granted["identity_link"] = functools.partial(self._link_account, principal)
        loaded = self.app.plugin_manager.get(plugin_name)
        web    = loaded.definition.web if loaded else None
        if web is not None and web.path is not None and self.app.web.settings["enabled"]:
            granted["web"] = self.app.web.access(web.path, principal)

        if uses_services:
            granted.update(
                self._service_bindings(plugin_name, principal, request_id, uses_services)
            )
        if user:
            if "user_schedules" in declared_capabilities:
                granted["user_schedules"] = self._user_schedule_service(principal)
            local = permit(CAPABILITY_COMMANDS["local_tools"])
            if "local_tools" in declared_capabilities and local():
                granted["local_tools"] = functools.partial(require_permission, local)
            if "command_runner" in declared_capabilities:
                granted["command_runner"] = functools.partial(
                    self._run_agent_command, plugin_name, principal, request_id
                )
            resetting = permit(
                CAPABILITY_COMMANDS["forget_scope" if principal.is_private else "forget_group"]
            )
            if "forget_scope" in declared_capabilities and resetting():

                async def forget() -> ForgetOutcome:
                    async with self._ownership:
                        require_permission(resetting)
                        return await self._forget_scope(principal.scope)

                granted["scope_forget"] = forget

        granted["ai"] = self._plugin_ai(plugin_name)
        return PluginCapabilities(**granted)

    def _service_bindings(
        self, plugin: str, principal: PluginPrincipal, request_id: str | None, names: frozenset[str]
    ) -> dict[str, Any]:
        """消费方声明的服务入口。

        ``services`` 和 ``person_services`` 每次取用时按当时的提供方和权限解析：没有已加载的提供方、
        或当前主体不能调用时取不到。方法组只看声明和权限。调用时都再查一遍。
        """
        manager = self.app.plugin_manager
        user    = principal.kind == "user"
        caller  = manager.get(plugin)

        def check_caller() -> None:
            """调用方的执行门关闭后，它此前取得的服务入口不能再用。"""

            if caller is not None and caller.execution_gate.closed:
                raise PermissionError("service caller was unloaded")

        def loaded_rule(name: str) -> PluginServiceManifest | None:
            """提供方已加载时是它声明的调用规则。"""

            return manager.service_rule(name) if manager.service_loaded(name) else None

        def allowed(rule: PluginServiceManifest) -> bool:
            subject = rule.subject
            if subject == "person_only":
                return False
            if principal.is_system and subject in {"system", "user_or_system"}:
                return True
            if subject == "system" or (subject != "any" and not user):
                return False
            if subject in {"present", "private"} and not principal.is_private:
                return False
            if subject == "present" and principal.unattended:
                return False
            return not rule.command or self._may_use_command(principal, rule.command)

        async def dispatch(name: str, payload: object) -> Any:
            check_caller()
            rule = loaded_rule(name)
            if rule is None:
                raise RuntimeError(f"plugin service is unavailable: {name}")
            if not allowed(rule):
                raise PermissionError("service permission was revoked")
            invoke = functools.partial(
                self._invoke_declared_service,
                caller_plugin = plugin,
                service_name  = name,
                principal     = principal,
                request_id    = request_id,
            )
            if not isinstance(payload, Mapping):
                raise TypeError("service payload must be a mapping")
            request = dict(payload)
            if rule.deferred:
                return await invoke_settled(invoke, request)
            return await invoke(request)

        async def summary(name: str, scope: str) -> dict[str, Any] | None:
            check_caller()
            read = functools.partial(self._read_as_person, plugin, request_id, name)
            return await read_person_summary(read, scope)

        def callable_now(name: str) -> bool:
            rule = loaded_rule(name)
            return rule is not None and allowed(rule)

        def readable_now(name: str) -> bool:
            rule = loaded_rule(name)
            return rule is not None and rule.person_summary

        calls = {name: functools.partial(dispatch, name) for name in names}
        services = _ServiceView(calls, callable_now)
        groups: dict[str, dict[str, Callable[..., Any]]] = {}
        for name in names:
            namespace, _, method = name.partition(".")
            rule = manager.service_rule(name)
            if namespace in _SERVICE_GROUPS and rule is not None and allowed(rule):
                groups.setdefault(_SERVICE_GROUPS[namespace], {})[method] = calls[name]
        if "companion" in groups:
            groups["companion"]["available"] = lambda: "companion.offer" in services
        summaries = {name: functools.partial(summary, name) for name in names}
        return {
            "services"       : services,
            "person_services": _ServiceView(summaries, readable_now),
            **{name: SimpleNamespace(**methods) for name, methods in groups.items()},
        }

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

        def list_ai_models(**request: Any) -> tuple[AIModelInfo, ...]:
            snapshot = self.app.config_manager.snapshot()
            return list_configured_models(
                config=snapshot.config, secrets=snapshot.secrets, plugin_name=plugin_name, **request
            )

        return AIService(
            functools.partial(call_ai, complete_configured_route),
            list_ai_models,
            functools.partial(call_ai, transcribe_configured_route),
            functools.partial(call_ai, embed_configured_route),
        )

    def settings(self, plugin_name: str) -> PluginSettingsSnapshot:
        """配置和密钥取自同一代快照，并且只暴露给当前插件。"""
        source = self.app.config_manager.snapshot()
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

        path                 = self.app.plugin_manager.data_root / FORGET_PENDING_FILE
        data: dict[str, Any] = load_json(path, {"pending": {}})
        return cast(dict[str, list[str]], data["pending"])

    async def forget_scope(self, scope: str) -> ForgetOutcome:
        async with self._ownership:
            return await self._forget_scope(scope)

    async def _forget_scope(self, scope: str) -> ForgetOutcome:
        address = parse_scope(scope)
        self.app.scheduled_settlements.forget(scope)
        book = self.app.user_schedules
        if address.kind == "private":
            owner   = format_owner_id(address.channel_id, address.target_id)
            removed = await asyncio.to_thread(book.remove_owner, owner)
        else:
            removed = await asyncio.to_thread(
                book.remove_group, address.channel_id, address.target_id
            )
        for schedule_id in removed:
            self.app.scheduler.remove_job(f"{JOB_PREFIX}{schedule_id}")
        ready, missing = await asyncio.to_thread(self.app.plugin_manager.storage_plugins, "forget")
        missed = await self._run_forgets([(name, scope) for name in sorted([*ready, *missing])])
        failed = tuple(name for name, _scope in missed if name in ready)
        logger.info(
            LogEvent(
                "forget.scope",
                scope    = scope,
                plugins  = len(ready) + len(missing),
                failed   = len(failed),
                unloaded = len(missing),
            )
        )
        return ForgetOutcome(failed=failed, unloaded=tuple(missing))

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
                loaded.execution_gate.run(functools.partial(callback, scope, context)),
                FORGET_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            logger.warning(LogEvent("forget.failed", plugin=name, scope=scope, error=exc))
            return False
        return True

    async def _run_forgets(self, targets: list[tuple[str, str]]) -> list[tuple[str, str]]:
        """``(插件名, 范围)`` 同时去清（没加载的不调用，按没清成算），把结果记进待清表；返回没清成的。

        没清成的里有加载着的插件时，排好 ``FORGET_RETRY_SECONDS`` 秒后的重试。
        """

        path    = self.app.plugin_manager.data_root / FORGET_PENDING_FILE
        pending = self._forget_pending()
        for name, scope in targets:
            if scope not in pending.setdefault(name, []):
                pending[name].append(scope)
        # 先记下清理责任。取消或进程中断后按原范围继续。
        await to_thread_owned(write_json, path, {"pending": pending})
        cleared = await asyncio.gather(*(self._forget_one(name, scope) for name, scope in targets))
        failed  = []
        for (name, scope), ok in zip(targets, cleared, strict=True):
            if ok:
                pending[name].remove(scope)
                if not pending[name]:
                    del pending[name]
            else:
                failed.append((name, scope))
        if any(cleared):
            await to_thread_owned(write_json, path, {"pending": pending})
        if any(self.app.plugin_manager.get(name) is not None for name, _scope in failed):
            self.app.scheduler.add_date_job(
                FORGET_RETRY_JOB, self.retry_forgets, time.time() + FORGET_RETRY_SECONDS
            )
        return failed

    async def retry_forgets(self) -> None:
        """待清表里加载着的插件各项再试一次；没加载的留在表里，等它加载时再试。"""

        async with self._ownership:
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
