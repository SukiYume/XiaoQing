from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import re
import weakref
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from dataclasses import dataclass
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, TypedDict, Unpack

from .config import materialize_snapshot_value, secret_path_parts
from .delivery import onebot_action_succeeded
from .interfaces import (
    DeliveryTarget,
    PluginPrincipal,
)
from .log import LogEvent
from .message import _parse_positive_ids, parse_onebot_id

if TYPE_CHECKING:
    from .ai import AICompletionResult, AIMessageAdapter, AIModelInfo


logger = logging.getLogger(__name__)


class AppIdentityService:
    """持有本应用的管理员集合并验证本进程签发的主体。"""

    def __init__(self) -> None:
        self._admin_ids: set[int] = set()
        # 按对象身份和类型登记本应用签发的主体。
        self._issued: weakref.WeakKeyDictionary[PluginPrincipal, str] = weakref.WeakKeyDictionary()

    @property
    def admin_ids(self) -> set[int]:
        return self._admin_ids

    def load_admins(self, secrets: Mapping[str, Any]) -> None:
        """输入有效时整体替换管理员集合，校验失败时撤销现有授权。"""

        try:
            replacement = set(
                _parse_positive_ids(secrets.get("admin_user_ids", []), field_name="admin_user_ids")
            )
        except (TypeError, ValueError):
            logger.warning(LogEvent("identity.admin_ids.invalid"))
            replacement = set()
        self._admin_ids.clear()
        self._admin_ids.update(replacement)

    def is_admin(self, user_id: int | None) -> bool:
        return type(user_id) is int and user_id > 0 and user_id in self._admin_ids

    def issue_user_principal(
        self,
        event: Mapping[str, Any],
        *,
        user_id: int | None,
        group_id: int | None,
        is_private: bool,
    ) -> PluginPrincipal:
        role   = "unknown"
        sender = event.get("sender")
        if group_id is not None and isinstance(sender, Mapping):
            try:
                sender_matches = (
                    user_id is not None and parse_onebot_id(sender.get("user_id")) == user_id
                )
            except ValueError:
                sender_matches = False
            candidate_role = str(sender.get("role", "") or "").strip().lower()
            if sender_matches and candidate_role in {"owner", "admin", "member"}:
                role = candidate_role
        return self.issue(
            kind         = "user",
            user_id      = user_id,
            group_id     = group_id,
            is_bot_admin = self.is_admin(user_id),
            is_private   = is_private,
            group_role   = role,
        )

    def issue_unattended_principal(self, user_id: int) -> PluginPrincipal:
        """这个人自己的定时任务到点：没有入站消息，签发他在私聊里的主体，标着无人值守。

        Bot 管理员身份按此刻的配置判断，和他此刻亲自发消息时一样，不沿用排任务时的身份。
        """

        return self.issue(
            kind         = "user",
            user_id      = user_id,
            is_bot_admin = self.is_admin(user_id),
            is_private   = True,
            unattended   = True,
        )

    def issue(
        self,
        *,
        kind: str,
        delivery_targets: tuple[DeliveryTarget, ...] | None = None,
        **fields: Any,
    ) -> PluginPrincipal:
        if delivery_targets is None:
            user, group = fields.get("user_id"), fields.get("group_id")
            if kind == "user" and group is not None:
                delivery_targets = (DeliveryTarget("group", int(group)),)
            elif kind == "user" and user is not None:
                delivery_targets = (DeliveryTarget("private", int(user)),)
            else:
                delivery_targets = ()
        principal = PluginPrincipal(kind=kind, delivery_targets=delivery_targets, **fields)  # type: ignore[arg-type]
        self._issued[principal] = kind
        return principal

    def owns(self, principal: PluginPrincipal) -> bool:
        return bool(self._issued.get(principal) == principal.kind)


@dataclass(frozen=True)
class SecretAdminService:
    """全局密钥的读写；每次调用前按 ``/set_secret`` 命令的声明复核此人此刻仍有权使用。"""

    _authorized: Callable[[], bool]
    _snapshot  : Callable[[], Mapping[str, Any]]
    _writer    : Callable[[str, Any], None]

    def _ensure_authorized(self) -> None:
        if not self._authorized():
            raise PermissionError("global secret administration is no longer authorized")

    def get(self, path: str) -> Any:
        self._ensure_authorized()
        current: Any = self._snapshot()
        for part in secret_path_parts(path):
            if not isinstance(current, Mapping) or part not in current:
                raise KeyError(f"secret path does not exist: {path}")
            current = current[part]
        return materialize_snapshot_value(current)

    def set(self, path: str, value: Any) -> None:
        self._ensure_authorized()
        secret_path_parts(path)
        self._writer(path, value)


@dataclass(frozen=True)
class OneBotMediaService:
    _request: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any] | None]]

    async def get_message(self, message_id: int | str) -> dict[str, Any]:
        if (
            isinstance(message_id, bool)
            or not isinstance(message_id, (int, str))
            or not str(message_id).strip()
        ):
            raise ValueError("message_id is required")
        response = await self._request("get_msg", {"message_id": message_id})
        return self._response_data(response)

    async def get_image(
        self,
        *,
        file_id: str | None = None,
        file: str | None    = None,
    ) -> dict[str, Any]:
        provided = [("file_id", file_id), ("file", file)]
        if any(value is not None and not isinstance(value, str) for _, value in provided):
            raise ValueError("file_id and file must be strings")
        selected = [(key, value.strip()) for key, value in provided if isinstance(value, str)]
        if len(selected) != 1 or not selected[0][1]:
            raise ValueError("exactly one of file_id or file is required")
        key, value = selected[0]
        response = await self._request("get_image", {key: value})
        return self._response_data(response)

    @staticmethod
    def _response_data(response: dict[str, Any] | None) -> dict[str, Any]:
        if not onebot_action_succeeded(response):
            return {}
        data = response.get("data")
        return dict(data) if isinstance(data, dict) else {}


_ONEBOT_ACTION_NAME = re.compile(r"[A-Za-z_.][A-Za-z0-9_.]{0,63}")


async def call_onebot_action(
    check: Callable[[], bool],
    request: Callable[..., Awaitable[Any]],
    /,
    action: str,
    params: Mapping[str, Any] | None = None,
) -> Any:
    require_permission(check)
    if not isinstance(action, str) or _ONEBOT_ACTION_NAME.fullmatch(action) is None:
        raise ValueError("invalid OneBot action name")
    if params is not None and not isinstance(params, Mapping):
        raise TypeError("OneBot action params must be a mapping")
    return await request(action, dict(params or {}))


# 小青 agent 的能力和对应命令同一套权限：每次调用时重新确认发起人此刻仍有这项权限。
_AGENT_UNAUTHORIZED = "agent capability is no longer authorized for this user"
_MAX_AGENT_TIMEOUT  = 86400.0


def _agent_timeout(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("agent timeout must be a number of seconds")
    seconds = float(value)
    if not 0 < seconds <= _MAX_AGENT_TIMEOUT:
        raise ValueError("agent timeout must be within (0, 86400] seconds")
    return seconds


def _cancel_returned_work(call: asyncio.Future[Any]) -> None:
    if call.cancelled() or call.exception() is not None:
        return
    result = call.result()
    if isinstance(result, asyncio.Future):
        result.cancel()


async def _invoke_settled(
    invoke: Callable[[dict[str, Any]], Awaitable[Any]],
    request: dict[str, Any],
) -> Any:
    """调用服务；服务可以交回 Future，把耗时等待留在提供方插件的执行通道之外。

    串行插件（如 QingSSH）若在服务回调里等远端命令结束，会占住整个插件；提供方
    只在通道内启动工作并交回 Future，这里在通道外等它。调用方被取消时，不论取消
    落在通道内还是等待阶段，交回的工作都一并取消。通道内的调用本身很短，不打断它：
    打断会让已经启动的工作丢在通道里，没人能再取消。
    """

    call = asyncio.ensure_future(invoke(request))
    try:
        result = await asyncio.shield(call)
    except asyncio.CancelledError:
        call.add_done_callback(_cancel_returned_work)
        raise
    return await result if isinstance(result, asyncio.Future) else result


def require_permission(authorized: Callable[[], bool]) -> None:
    """每次调用前复核：发起人此刻仍有这项能力对应的命令权限。"""

    if not authorized():
        raise PermissionError(_AGENT_UNAUTHORIZED)


def _required_text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} is required")
    return value.strip()


def _mapping_or_none(result: Any, label: str) -> dict[str, Any] | None:
    if result is None or isinstance(result, dict):
        return result
    raise TypeError(f"{label} result must be a mapping or None")


def agent_turn_methods(
    authorize: Callable[[], bool], calls: Mapping[str, Callable[..., Awaitable[Any]]]
) -> SimpleNamespace:
    async def handle_turn(payload: Mapping[str, Any]) -> dict[str, Any] | None:
        require_permission(authorize)
        if not isinstance(payload, Mapping):
            raise TypeError("agent turn must be a mapping")
        return _mapping_or_none(await calls["handle_turn"](dict(payload)), "agent turn")

    async def report_delivery(task_id: str, delivered: bool | None) -> None:
        if "report_delivery" in calls:
            require_permission(authorize)
            if delivered is not None and type(delivered) is not bool:
                raise TypeError("invalid delivery result")
            await calls["report_delivery"](
                {"task_id": _required_text(task_id, "task id"), "delivered": delivered}
            )

    async def schedules() -> list[dict[str, Any]]:
        if "schedules" not in calls:
            return []
        require_permission(authorize)
        return _mapping_list(await calls["schedules"]({}))

    return SimpleNamespace(
        handle_turn=handle_turn, report_delivery=report_delivery, schedules=schedules
    )


def _mapping_list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise TypeError("service must return a list of mappings")
    return value


AGENT_OWNER_METHODS = ("overview", "decide_approval", "cancel_schedule")


def owner_methods(
    authorize: Callable[[], bool], calls: Mapping[str, Callable[..., Awaitable[Any]]]
) -> SimpleNamespace:
    async def invoke(method: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        require_permission(authorize)
        if method not in calls:
            raise RuntimeError(f"agent.{method} is not declared by this plugin")
        return _mapping_or_none(await calls[method](payload), method)

    async def decide(approval_id: str, approve: bool) -> dict[str, Any] | None:
        if type(approve) is not bool:
            raise TypeError("approve must be True or False")
        return await invoke(
            "decide_approval",
            {"id": _required_text(approval_id, "approval id"), "approve": approve},
        )

    return SimpleNamespace(
        overview        = lambda: invoke("overview", {}),
        decide_approval = decide,
        cancel_schedule = lambda schedule_id: invoke(
            "cancel_schedule", {"id": _required_text(schedule_id, "schedule id")}
        ),
    )


async def read_scope_summary(
    invoke: Callable[[dict[str, Any]], Awaitable[Any]],
) -> dict[str, Any] | None:
    """xiaoqing_companion → 另一个插件：调用方的用户主体所在范围的一段只读摘要（论文反馈、节律）。"""
    result = await invoke({})
    return _mapping_or_none(result, "scope summary")


_PERSON_SCOPE = re.compile(r"u([1-9][0-9]{0,19})")


async def read_person_summary(
    invoke: Callable[[int], Awaitable[Any]], scope: str
) -> dict[str, Any] | None:
    """xiaoqing_companion → 另一个插件：私聊对象 ``u<QQ号>`` 的一段只读摘要（论文反馈、agent 的条数）。"""
    matched = _PERSON_SCOPE.fullmatch(scope) if isinstance(scope, str) else None
    if matched is None:
        raise ValueError("person summary scope must be u<QQ>")
    result = await invoke(int(matched.group(1)))
    return _mapping_or_none(result, "person summary")


async def notify_ledger_switch(
    invoke: Callable[[dict[str, Any]], Awaitable[Any]], scope: str, on: bool
) -> None:
    """xiaoqing_companion → xiaoqing_chat：一本账刚开关，``scope`` 是 ``u<QQ号>`` / ``g<群号>``，``on`` 是开关后的状态。"""
    if type(on) is not bool:
        raise TypeError("ledger switch state must be True or False")
    await invoke({"scope": _required_text(scope, "ledger scope"), "on": on})


async def notify_urgent_offer(
    invoke: Callable[[dict[str, Any]], Awaitable[Any]], scope: str, offer_id: str
) -> None:
    """xiaoqing_companion → xiaoqing_chat：一本账刚收下一条高优或快到期的素材，``scope`` 是 ``u<QQ号>`` / ``g<群号>``，``offer_id`` 是它在账本里的编号。"""
    payload = {
        "scope"   : _required_text(scope, "ledger scope"),
        "offer_id": _required_text(offer_id, "offer id"),
    }
    await invoke(payload)


async def read_day_summary(
    invoke: Callable[[dict[str, Any]], Awaitable[Any]], scope: str
) -> dict[str, Any] | None:
    """xiaoqing_companion → pendo：按范围查某个私聊对象今天的日程与待办负荷摘要（只读）。"""
    result = await invoke({"scope": _required_text(scope, "pendo scope")})
    return _mapping_or_none(result, "pendo day summary")


@dataclass(frozen=True)
class WebPersonService:
    """pendo → Core：Pendo Web 登录的人，按他此刻在私聊里的当面身份签发 Pendo 的能力。

    ``_loop`` 是 Bot 的事件循环：Web 服务跑在自己的线程和事件循环里，调用转到这里执行。
    """

    _loop: asyncio.AbstractEventLoop
    _run : Callable[[int, Callable[[Any], Awaitable[Any]]], Coroutine[Any, Any, Any]]

    async def run(self, user_id: int, work: Callable[[Any], Awaitable[Any]]) -> Any:
        if type(user_id) is not int or user_id <= 0:
            raise ValueError("web person must be a positive QQ number")
        future: concurrent.futures.Future[Any] = asyncio.run_coroutine_threadsafe(
            self._run(user_id, work), self._loop
        )
        return await asyncio.wrap_future(future)


def tool_methods(
    tool: str, authorize: Callable[[], bool], invoke: Callable[..., Awaitable[Any]]
) -> SimpleNamespace:
    """SSH 与 Codex 调用时核验命令权限，启动后在插件通道外等待真实结果。"""

    async def run(**fields: Any) -> dict[str, Any]:
        require_permission(authorize)
        keys = ("session", "prompt") if tool == "codex" else ("server", "command")
        payload = {key: _required_text(fields.get(key), key) for key in keys}
        request: dict[str, Any] = {
            **payload,
            "timeout_seconds": _agent_timeout(fields.get("timeout_seconds")),
        }
        if tool == "codex":
            cwd = fields.get("cwd")
            if cwd is not None and not isinstance(cwd, str):
                raise ValueError("Codex cwd must be a string or None")
            request["cwd"] = (cwd.strip() or None) if cwd else None
        else:
            request["op"] = "run"
        result = await _invoke_settled(invoke, request)
        if not isinstance(result, dict):
            raise TypeError("tool result must be a mapping")
        return result

    async def list_servers() -> list[dict[str, Any]]:
        require_permission(authorize)
        return _mapping_list(await invoke({"op": "list"}))

    return (
        SimpleNamespace(run_task=run)
        if tool == "codex"
        else SimpleNamespace(run=run, list_servers=list_servers)
    )


async def create_travel_postcard(
    invoke: Callable[[dict[str, Any]], Awaitable[Any]], prompt: str, references: tuple[str, ...]
) -> dict[str, Any]:
    """xiaoqing_life → codex：提交一次旅行明信片的绘图任务并等到它结束。"""
    result = await _invoke_settled(invoke, {"prompt": prompt, "references": references})
    if not isinstance(result, dict):
        raise TypeError("travel postcards result must be a mapping")
    return result


async def call_text_service(invoke: Callable[[object], Awaitable[Any]], text: str) -> Any:
    if not isinstance(text, str) or not text.strip():
        raise ValueError("service text is required")
    return await invoke(text)


class CompletionOptions(TypedDict, total=False):
    required_modalities   : tuple[str, ...]
    pinned_model          : str | None
    temperature           : float | None
    top_p                 : float | None
    max_tokens            : int | None
    timeout_seconds       : float | None
    total_timeout_seconds : float | None
    max_retry             : int | None
    retry_interval_seconds: float | None
    tools                 : list[dict[str, Any]] | None
    tool_choice           : Any
    extra_payload         : Mapping[str, Any] | None
    adapt_messages        : AIMessageAdapter | None


@dataclass(frozen=True)
class AIService:
    """只允许插件通过自己的命名 route 使用全局模型注册表。"""

    _complete   : Callable[..., Awaitable[AICompletionResult]]
    _list_models: Callable[..., tuple[AIModelInfo, ...]]
    _transcribe : Callable[..., Awaitable[str]]

    async def transcribe(self, route: str, audio: bytes, *, audio_format: str = "mp3") -> str:
        """使用本插件的音频 route 转写有界音频文件。"""
        return await self._transcribe(
            route_name=_required_text(route, "AI route"), audio=audio, audio_format=audio_format
        )

    async def complete(
        self, route: str, messages: list[dict[str, Any]], **options: Unpack[CompletionOptions]
    ) -> AICompletionResult:
        return await self._complete(
            route_name=_required_text(route, "AI route"), messages=messages, **options
        )

    def list_models(
        self, route: str, *, required_modalities: tuple[str, ...] = ("text",)
    ) -> tuple[AIModelInfo, ...]:
        return self._list_models(
            route_name=_required_text(route, "AI route"), required_modalities=required_modalities
        )
