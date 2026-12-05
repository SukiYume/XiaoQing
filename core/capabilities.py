from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import re
import weakref
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .config import materialize_snapshot_value, secret_path_parts
from .delivery import DeliverySegments, onebot_action_succeeded
from .interfaces import (
    MAX_COMMAND_REQUEST_TEXT_CHARS,
    MAX_COMMAND_REQUEST_TEXTS,
    DeliveryTarget,
    ForgetOutcome,
    PluginPrincipal,
    ScheduleDeliveryMode,
)
from .log import LogEvent
from .message import _parse_positive_ids, parse_onebot_id

if TYPE_CHECKING:
    from .ai import AICompletionResult, AIMessageAdapter, AIModelInfo


logger = logging.getLogger(__name__)


class AppIdentityService:
    """应用持有管理员集合与自身签发的身份，热更新沿用该实例。"""

    def __init__(self) -> None:
        self._admin_ids: set[int] = set()
        # 按对象身份记录本应用签发的主体，伪造或跨应用的主体都不会被承认。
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
        if type(user_id) is not int or user_id <= 0:
            return False
        return user_id in self._admin_ids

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
        user_id: int | None                                 = None,
        group_id: int | None                                = None,
        is_bot_admin: bool                                  = False,
        is_private: bool                                    = False,
        group_role: str                                     = "unknown",
        delivery_targets: tuple[DeliveryTarget, ...] | None = None,
        schedule_delivery: ScheduleDeliveryMode | None      = None,
        unattended: bool                                    = False,
    ) -> PluginPrincipal:
        if delivery_targets is None:
            if kind == "user" and group_id is not None:
                delivery_targets = (DeliveryTarget("group", int(group_id)),)
            elif kind == "user" and user_id is not None:
                delivery_targets = (DeliveryTarget("private", int(user_id)),)
            else:
                delivery_targets = ()
        principal = PluginPrincipal(
            kind              = kind,  # type: ignore[arg-type]
            user_id           = user_id,
            group_id          = group_id,
            is_bot_admin      = is_bot_admin,
            is_private        = is_private,
            group_role        = group_role,  # type: ignore[arg-type]
            delivery_targets  = delivery_targets,
            schedule_delivery = schedule_delivery,
            unattended        = unattended,
        )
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
class InboundBacklogService:
    """只读：当前事件的发送者自己在本会话里排着的消息，看不到其他人和其他会话。"""

    waiting: Callable[[], tuple[dict[str, Any], ...]]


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


@dataclass(frozen=True)
class OneBotActionsService:
    """直接调用 OneBot 动作并取回响应；每次调用前按 ``/qq`` 命令的声明复核此人此刻仍有权使用。

    走带响应的请求通道，不经过出站消息的观察和回执；以小青身份说话仍用 ``send_action``。
    """

    _authorized: Callable[[], bool]
    _request   : Callable[[str, dict[str, Any]], Awaitable[dict[str, Any] | None]]

    async def call(
        self,
        action: str,
        params: Mapping[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        if not self._authorized():
            raise PermissionError("OneBot action capability is no longer authorized")
        if not isinstance(action, str) or _ONEBOT_ACTION_NAME.fullmatch(action) is None:
            raise ValueError("OneBot action name must be 1-64 letters, digits, '_' or '.'")
        if params is not None and not isinstance(params, Mapping):
            raise TypeError("OneBot action params must be a mapping")
        return await self._request(action, dict(params or {}))


@dataclass(frozen=True)
class ConfigSubscriptionService:
    _subscriber: Callable[
        [Callable[[Mapping[str, Any]], Any]],
        Callable[[], None],
    ]

    def subscribe(
        self,
        callback: Callable[[Mapping[str, Any]], Any],
    ) -> Callable[[], None]:
        if not callable(callback):
            raise TypeError("config subscription callback must be callable")
        return self._subscriber(callback)


@dataclass(frozen=True)
class CodexArxivSummaryService:
    """每次执行固定的 Codex 操作前重新核验授权。"""

    _authorized: Callable[[], bool]
    _enqueue   : Callable[..., Awaitable[str]]

    async def enqueue_or_replay(
        self,
        *,
        date: str,
        links: list[str],
    ) -> str:
        if not self._authorized():
            raise PermissionError("Codex arXiv capability is no longer authorized")
        normalized_date = str(date).strip()
        if not normalized_date:
            raise ValueError("arXiv summary date is required")
        if (
            not isinstance(links, list)
            or not links
            or any(not isinstance(link, str) or not link.strip() for link in links)
        ):
            raise ValueError("arXiv summary links must be non-empty strings")
        return await self._enqueue(
            date  = normalized_date,
            links = list(links),
        )


# 小青 agent 的能力和对应命令同一套权限：每次调用时重新确认发起人此刻仍有这项权限。
_AGENT_UNAUTHORIZED    = "agent capability is no longer authorized for this user"
_MAX_AGENT_TIMEOUT     = 86400.0
_MAX_COMMAND_CHARS     = 4000
_MAX_SENDER_NAME_CHARS = 64
_OPERATION_ID          = re.compile(r"[A-Za-z0-9._-]{1,64}")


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
    if not isinstance(result, asyncio.Future):
        return result
    try:
        return await result
    except asyncio.CancelledError:
        result.cancel()
        raise


def _require(authorized: Callable[[], bool]) -> None:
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


@dataclass(frozen=True)
class AgentTurnService:
    """xiaoqing_chat → xiaoqing_agent 的固定桥；返回 ``None`` 表示本轮照常聊天。"""

    _authorized: Callable[[], bool]
    _invoke    : Callable[[dict[str, Any]], Awaitable[Any]]
    _report    : Callable[[dict[str, Any]], Awaitable[Any]] | None = None
    _schedules : Callable[[dict[str, Any]], Awaitable[Any]] | None = None

    async def handle_turn(self, turn: dict[str, Any]) -> dict[str, Any] | None:
        _require(self._authorized)
        if not isinstance(turn, Mapping):
            raise TypeError("agent turn must be a mapping")
        result = await self._invoke(dict(turn))
        return _mapping_or_none(result, "agent turn")

    async def report_delivery(self, task_id: str, delivered: bool | None) -> None:
        """把当轮回复的发送结果交还 agent；调用方没有声明这条桥时什么也不做。"""

        if self._report is None:
            return
        _require(self._authorized)
        if delivered is not None and not isinstance(delivered, bool):
            raise TypeError("delivery result must be True, False or None")
        await self._report({"task_id": _required_text(task_id, "task id"), "delivered": delivered})

    async def schedules(self) -> list[dict[str, Any]]:
        """私聊对象自己排着的定时任务；调用方没有声明这条桥时为空。"""

        if self._schedules is None:
            return []
        _require(self._authorized)
        result = await self._schedules({})
        if not isinstance(result, list) or any(not isinstance(item, dict) for item in result):
            raise TypeError("agent schedules must be a list of mappings")
        return result


@dataclass(frozen=True)
class UserSchedulesService:
    """私聊里这个人自己的定时任务；所属人由 Core 绑定，调用方改不了，每次调用前复核主体。"""

    _authorized: Callable[[], bool]
    _create    : Callable[[Mapping[str, Any], str, Mapping[str, Any]], Awaitable[dict[str, Any]]]
    _entries   : Callable[[], Awaitable[list[dict[str, Any]]]]
    _cancel    : Callable[[str], Awaitable[bool]]

    async def create(
        self,
        trigger: Mapping[str, Any],
        task: str,
        data: Mapping[str, Any],
    ) -> dict[str, Any]:
        _require(self._authorized)
        return await self._create(trigger, task, data)

    async def entries(self) -> list[dict[str, Any]]:
        _require(self._authorized)
        return await self._entries()

    async def cancel(self, schedule_id: str) -> bool:
        _require(self._authorized)
        return await self._cancel(_required_text(schedule_id, "schedule id"))


@dataclass(frozen=True)
class LifeContextService:
    """xiaoqing_chat → xiaoqing_life 的固定桥；数据只关于小青自己，不按用户身份门控。"""

    _turn_context: Callable[[dict[str, Any]], Awaitable[Any]]
    _export_memes: Callable[[dict[str, Any]], Awaitable[Any]] | None = None

    async def turn_context(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(payload, Mapping):
            raise TypeError("life turn context payload must be a mapping")
        result = await self._turn_context(dict(payload))
        return _mapping_or_none(result, "life turn context")

    async def export_memes(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        if self._export_memes is None:
            raise RuntimeError("life.export_memes is not declared by this plugin")
        if not isinstance(payload, Mapping):
            raise TypeError("life meme export payload must be a mapping")
        result = await self._export_memes(dict(payload))
        return _mapping_or_none(result, "life meme export")


@dataclass(frozen=True)
class ChatHistoryService:
    """xiaoqing_agent → xiaoqing_chat 的只读桥：只能看发起人所在的那个会话。

    会话（群聊 ``g<群号>``，私聊 ``u<QQ号>``）由 Core 按用户主体写进载荷，覆盖调用方填的同名字段。
    """

    _chat: str
    _read: Callable[[dict[str, Any]], Awaitable[Any]]

    async def read(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(payload, Mapping):
            raise TypeError("chat history payload must be a mapping")
        result = await self._read({**dict(payload), "chat": self._chat})
        return _mapping_or_none(result, "chat history")


async def _call_stamped(
    service: str,
    methods: Mapping[str, Callable[[dict[str, Any]], Awaitable[Any]]],
    method: str,
    payload: dict[str, Any],
    stamp: Mapping[str, str],
) -> dict[str, Any] | None:
    """调用一项按 ``uses_services`` 签发的服务方法，返回映射或 ``None``。

    ``stamp`` 是 Core 写进载荷的字段（调用方名字等），覆盖调用方自己填的同名字段。
    """

    invoke = methods.get(method)
    if invoke is None:
        raise RuntimeError(f"{service}.{method} is not declared by this plugin")
    if not isinstance(payload, Mapping):
        raise TypeError(f"{service} {method} payload must be a mapping")
    result = await invoke({**dict(payload), **stamp})
    return _mapping_or_none(result, f"{service} {method}")


MEMORY_METHODS = ("record", "recall", "search", "page")


@dataclass(frozen=True)
class MemoryService:
    """xiaoqing_chat / xiaoqing_agent / xiaoqing_life / xiaoqing_companion / pendo → xiaoqing_memory 的固定桥。

    调用方名字和主体所在的范围由 Core 写进载荷，覆盖调用方自己填的同名字段；可见性和
    各调用方能读写什么由记忆插件按这几个字段判断。
    """

    _caller         : str
    _principal_kind : str
    _principal_scope: str
    _methods        : Mapping[str, Callable[[dict[str, Any]], Awaitable[Any]]]

    async def _call(self, method: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        stamp = {
            "caller"         : self._caller,
            "principal_kind" : self._principal_kind,
            "principal_scope": self._principal_scope,
        }
        return await _call_stamped("memory", self._methods, method, payload, stamp)

    async def record(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        return await self._call("record", payload)

    async def recall(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        return await self._call("recall", payload)

    async def search(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        return await self._call("search", payload)

    async def page(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        return await self._call("page", payload)


COMPANION_METHODS = (
    "offer",
    "retract",
    "material",
    "context",
    "claim",
    "report_outcome",
    "enabled_scopes",
    "ledger",
    "switch",
)


@dataclass(frozen=True)
class CompanionService:
    """各插件 → xiaoqing_companion 的桥：``offer``、``retract`` 开放给声明了它们的插件，``material``、
    ``claim``、``report_outcome``、``enabled_scopes`` 只给 xiaoqing_chat，``ledger``、``switch`` 只给 pendo。

    调用方名字由 Core 写进载荷的 ``caller``，覆盖调用方自己填的同名字段；账本据它记素材来自哪个插件，
    撤回时也只撤这个插件自己递的。
    """

    _caller : str
    _methods: Mapping[str, Callable[[dict[str, Any]], Awaitable[Any]]]

    async def _call(self, method: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        return await _call_stamped(
            "companion", self._methods, method, payload, {"caller": self._caller}
        )

    async def offer(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        return await self._call("offer", payload)

    async def retract(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        return await self._call("retract", payload)

    async def material(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        return await self._call("material", payload)

    async def context(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        return await self._call("context", payload)

    async def claim(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        return await self._call("claim", payload)

    async def report_outcome(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        return await self._call("report_outcome", payload)

    async def enabled_scopes(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        return await self._call("enabled_scopes", payload)

    async def ledger(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        return await self._call("ledger", payload)

    async def switch(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        return await self._call("switch", payload)


AGENT_OWNER_METHODS = ("overview", "decide_approval", "cancel_schedule")


@dataclass(frozen=True)
class AgentOwnerService:
    """xiaoqing_companion / pendo → xiaoqing_agent：这个人自己的任务、待批准项和定时任务。

    只签发给他本人当面的私聊主体（无人值守的主体拿不到，批不了自己记下的事）；每次调用前复核主体。
    他是谁由 agent 按服务上下文里 Core 签发的主体判断，载荷里不带身份。
    """

    _authorized: Callable[[], bool]
    _methods   : Mapping[str, Callable[[dict[str, Any]], Awaitable[Any]]]

    async def _call(self, method: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        _require(self._authorized)
        return await _call_stamped("agent", self._methods, method, payload, {})

    async def overview(self) -> dict[str, Any] | None:
        return await self._call("overview", {})

    async def decide_approval(self, approval_id: str, approve: bool) -> dict[str, Any] | None:
        if type(approve) is not bool:
            raise TypeError("approve must be True or False")
        payload = {"id": _required_text(approval_id, "approval id"), "approve": approve}
        return await self._call("decide_approval", payload)

    async def cancel_schedule(self, schedule_id: str) -> dict[str, Any] | None:
        return await self._call(
            "cancel_schedule", {"id": _required_text(schedule_id, "schedule id")}
        )


@dataclass(frozen=True)
class ScopeSummaryService:
    """xiaoqing_companion → 另一个插件：调用方的用户主体所在范围的一段只读摘要（论文反馈、节律）。"""

    _read: Callable[[dict[str, Any]], Awaitable[Any]]

    async def __call__(self) -> dict[str, Any] | None:
        result = await self._read({})
        return _mapping_or_none(result, "scope summary")


_PERSON_SCOPE = re.compile(r"u([1-9][0-9]{0,19})")


@dataclass(frozen=True)
class PersonSummaryService:
    """xiaoqing_companion → 另一个插件：私聊对象 ``u<QQ号>`` 的一段只读摘要（论文反馈、agent 的条数）。

    ``_read`` 以这个 QQ 号此刻在私聊里的无人值守主体调用所有者插件：所有者照旧按主体给他本人的那份，载荷里
    不带身份；无人值守的主体拿不到只给他本人当面的东西。
    """

    _read: Callable[[int], Awaitable[Any]]

    async def __call__(self, scope: str) -> dict[str, Any] | None:
        matched = _PERSON_SCOPE.fullmatch(scope) if isinstance(scope, str) else None
        if matched is None:
            raise ValueError("person summary scope must be u<QQ>")
        result = await self._read(int(matched.group(1)))
        return _mapping_or_none(result, "person summary")


@dataclass(frozen=True)
class LedgerSwitchedService:
    """xiaoqing_companion → xiaoqing_chat：一本账刚开关，``scope`` 是 ``u<QQ号>`` / ``g<群号>``，``on`` 是
    开关后的状态。范围由账本插件给出（Bot 管理员可以开关别的账本），不按主体判断。"""

    _notify: Callable[[dict[str, Any]], Awaitable[Any]]

    async def __call__(self, scope: str, on: bool) -> None:
        if type(on) is not bool:
            raise TypeError("ledger switch state must be True or False")
        await self._notify({"scope": _required_text(scope, "ledger scope"), "on": on})


@dataclass(frozen=True)
class UrgentOfferService:
    """xiaoqing_companion → xiaoqing_chat：一本账刚收下一条高优或快到期的素材，``scope`` 是 ``u<QQ号>`` /
    ``g<群号>``，``offer_id`` 是它在账本里的编号。范围由账本插件给出，不按主体判断。"""

    _notify: Callable[[dict[str, Any]], Awaitable[Any]]

    async def __call__(self, scope: str, offer_id: str) -> None:
        payload = {
            "scope"   : _required_text(scope, "ledger scope"),
            "offer_id": _required_text(offer_id, "offer id"),
        }
        await self._notify(payload)


@dataclass(frozen=True)
class PendoDaySummaryService:
    """xiaoqing_companion → pendo：按范围查某个私聊对象今天的日程与待办负荷摘要（只读）。"""

    _read: Callable[[dict[str, Any]], Awaitable[Any]]

    async def __call__(self, scope: str) -> dict[str, Any] | None:
        result = await self._read({"scope": _required_text(scope, "pendo scope")})
        return _mapping_or_none(result, "pendo day summary")


@dataclass(frozen=True)
class ScopeForgetService:
    """xiaoqing_chat 的 ``/xc 重置`` → Core：忘掉用户主体所在会话的范围，每次调用前复核权限。"""

    _authorized: Callable[[], bool]
    _forget    : Callable[[], Awaitable[ForgetOutcome]]

    async def forget(self) -> ForgetOutcome:
        if not self._authorized():
            raise PermissionError("forgetting this chat is no longer authorized")
        return await self._forget()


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


@dataclass(frozen=True)
class CodexAgentTaskService:
    """xiaoqing_agent → codex：提交一个任务并等到它结束。"""

    _authorized: Callable[[], bool]
    _invoke    : Callable[[dict[str, Any]], Awaitable[Any]]

    async def run_task(
        self,
        *,
        session: str,
        prompt: str,
        cwd: str | None,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        _require(self._authorized)
        if cwd is not None and not isinstance(cwd, str):
            raise ValueError("Codex cwd must be a string or None")
        result = await _invoke_settled(
            self._invoke,
            {
                "session"        : _required_text(session, "Codex session"),
                "prompt"         : _required_text(prompt, "Codex prompt"),
                "cwd"            : (cwd.strip() or None) if isinstance(cwd, str) else None,
                "timeout_seconds": _agent_timeout(timeout_seconds),
            },
        )
        if not isinstance(result, dict):
            raise TypeError("Codex agent task result must be a mapping")
        return result


@dataclass(frozen=True)
class TravelPostcardsService:
    """xiaoqing_life → codex：提交一次旅行明信片的绘图任务并等到它结束。"""

    _invoke: Callable[[dict[str, Any]], Awaitable[Any]]

    async def __call__(self, prompt: str, references: tuple[str, ...]) -> dict[str, Any]:
        result = await _invoke_settled(self._invoke, {"prompt": prompt, "references": references})
        if not isinstance(result, dict):
            raise TypeError("travel postcards result must be a mapping")
        return result


@dataclass(frozen=True)
class SSHAgentCommandService:
    """xiaoqing_agent → qingssh：列出服务器或执行一次性远端命令。"""

    _authorized: Callable[[], bool]
    _invoke    : Callable[[dict[str, Any]], Awaitable[Any]]

    async def list_servers(self) -> list[dict[str, Any]]:
        _require(self._authorized)
        result = await self._invoke({"op": "list"})
        if not isinstance(result, list) or any(not isinstance(item, dict) for item in result):
            raise TypeError("SSH server listing must be a list of mappings")
        return result

    async def run(
        self,
        *,
        server: str,
        command: str,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        _require(self._authorized)
        result = await _invoke_settled(
            self._invoke,
            {
                "op"             : "run",
                "server"         : _required_text(server, "SSH server"),
                "command"        : _required_text(command, "SSH command"),
                "timeout_seconds": _agent_timeout(timeout_seconds),
            },
        )
        if not isinstance(result, dict):
            raise TypeError("SSH agent command result must be a mapping")
        return result


@dataclass(frozen=True)
class LocalToolsService:
    """agent 的本机工具（代码执行、文件读写）：每次调用前按 ``/shell`` 命令的声明复核发起人此刻仍有权使用。"""

    _authorized: Callable[[], bool]

    def ensure_authorized(self) -> None:
        _require(self._authorized)


@dataclass(frozen=True)
class CommandRunnerService:
    """以发起人身份执行一条已发布命令，权限与场景和本人直接发送时相同；不经过会话、闲聊和 URL 阶段。"""

    _authorized: Callable[[], bool]
    _run       : Callable[..., Awaitable[list[dict[str, Any]]]]

    async def run(
        self,
        command_text: str,
        *,
        sender_name: str               = "",
        operation_id: str              = "",
        request_texts: tuple[str, ...] = (),
    ) -> list[dict[str, Any]]:
        _require(self._authorized)
        text = _required_text(command_text, "command text")
        if len(text) > _MAX_COMMAND_CHARS:
            raise ValueError(f"command text must not exceed {_MAX_COMMAND_CHARS} characters")
        if operation_id and _OPERATION_ID.fullmatch(operation_id) is None:
            raise ValueError("operation id must be 1-64 letters, digits, '.', '_' or '-'")
        if not isinstance(request_texts, (tuple, list)) or not all(
            isinstance(item, str) for item in request_texts
        ):
            raise ValueError("request texts must be a sequence of strings")
        # 只留最近的几条，每条截断；空白条目没有核对价值。
        texts = tuple(
            item.strip()[:MAX_COMMAND_REQUEST_TEXT_CHARS] for item in request_texts if item.strip()
        )[-MAX_COMMAND_REQUEST_TEXTS:]
        name   = " ".join(str(sender_name or "").split())[:_MAX_SENDER_NAME_CHARS]
        result = await self._run(
            text, sender_name=name, operation_id=operation_id, request_texts=texts
        )
        # 命令带着发送回执（比如取图的预留）时原样交回，由调用方随实际发送结算。
        return result if isinstance(result, DeliverySegments) else list(result)


@dataclass(frozen=True)
class VoiceSynthesisService:
    """语音服务只允许固定的闲聊合成调用。"""

    _invoke: Callable[[str], Awaitable[list[dict[str, Any]] | None]]

    async def synthesize_text(self, text: str) -> list[dict[str, Any]] | None:
        normalized = str(text)
        if not normalized.strip():
            raise ValueError("voice synthesis text is required")
        return await self._invoke(normalized)


@dataclass(frozen=True)
class ChatReplyService:
    """在原请求主体的上下文中获取 Chat 回复。"""

    _invoke: Callable[[str], Awaitable[list[dict[str, Any]]]]

    async def reply(self, text: str) -> list[dict[str, Any]]:
        if not text.strip():
            raise ValueError("chat reply text is required")
        return await self._invoke(text)


@dataclass(frozen=True)
class AIService:
    """只允许插件通过自己的命名 route 使用全局模型注册表。"""

    _complete   : Callable[..., Awaitable[AICompletionResult]]
    _list_models: Callable[..., tuple[AIModelInfo, ...]]
    _transcribe : Callable[..., Awaitable[str]]

    async def transcribe(self, route: str, audio: bytes, *, audio_format: str = "mp3") -> str:
        """使用本插件的音频 route 转写有界音频文件。"""
        normalized_route = str(route or "").strip()
        if not normalized_route:
            raise ValueError("AI route is required")
        return await self._transcribe(
            route_name=normalized_route, audio=audio, audio_format=audio_format
        )

    async def complete(
        self,
        route: str,
        messages: list[dict[str, Any]],
        *,
        required_modalities: tuple[str, ...]    = ("text",),
        pinned_model: str | None                = None,
        temperature: float | None               = None,
        top_p: float | None                     = None,
        max_tokens: int | None                  = None,
        timeout_seconds: float | None           = None,
        total_timeout_seconds: float | None     = None,
        max_retry: int | None                   = None,
        retry_interval_seconds: float | None    = None,
        tools: list[dict[str, Any]] | None      = None,
        tool_choice: Any                        = None,
        extra_payload: Mapping[str, Any] | None = None,
        adapt_messages: AIMessageAdapter | None = None,
    ) -> AICompletionResult:
        normalized_route = str(route or "").strip()
        if not normalized_route:
            raise ValueError("AI route is required")
        return await self._complete(
            route_name             = normalized_route,
            messages               = messages,
            required_modalities    = required_modalities,
            pinned_model           = pinned_model,
            temperature            = temperature,
            top_p                  = top_p,
            max_tokens             = max_tokens,
            timeout_seconds        = timeout_seconds,
            total_timeout_seconds  = total_timeout_seconds,
            max_retry              = max_retry,
            retry_interval_seconds = retry_interval_seconds,
            tools                  = tools,
            tool_choice            = tool_choice,
            extra_payload          = extra_payload,
            adapt_messages         = adapt_messages,
        )

    def list_models(
        self,
        route: str,
        *,
        required_modalities: tuple[str, ...] = ("text",),
    ) -> tuple[AIModelInfo, ...]:
        normalized_route = str(route or "").strip()
        if not normalized_route:
            raise ValueError("AI route is required")
        return self._list_models(
            route_name          = normalized_route,
            required_modalities = required_modalities,
        )
