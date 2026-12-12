from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import re
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypedDict, Unpack

from core.sdk.address import PeerId, format_owner_id, parse_owner_id, parse_scope
from core.shared.config import materialize_snapshot_value, secret_path_parts

if TYPE_CHECKING:
    from core.sdk.ai import AICompletionResult, AIMessageAdapter, AIModelInfo


logger = logging.getLogger(__name__)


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


_CHANNEL_ACTION_NAME = re.compile(r"[A-Za-z_.][A-Za-z0-9_.]{0,63}")


async def call_channel_action(
    check: Callable[[], bool],
    request: Callable[..., Awaitable[Any]],
    /,
    action: str,
    params: Mapping[str, Any] | None = None,
) -> Any:
    require_permission(check)
    if not isinstance(action, str) or _CHANNEL_ACTION_NAME.fullmatch(action) is None:
        raise ValueError("invalid channel action name")
    if params is not None and not isinstance(params, Mapping):
        raise TypeError("channel action params must be a mapping")
    return await request(action, dict(params or {}))


def service_text(fields: Mapping[str, Any], name: str) -> str:
    return _required_text(fields.get(name), name)


def _required_text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} is required")
    return value.strip()


def service_timeout(fields: Mapping[str, Any], maximum: float) -> float:
    value = fields.get("timeout_seconds")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value <= maximum:
        raise ValueError(f"timeout_seconds must be within (0, {maximum}]")
    return float(value)


def _cancel_returned_work(call: asyncio.Future[Any]) -> None:
    if call.cancelled() or call.exception() is not None:
        return
    result = call.result()
    if isinstance(result, asyncio.Future):
        result.cancel()


async def invoke_settled(
    invoke: Callable[[dict[str, Any]], Awaitable[Any]], request: dict[str, Any]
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
        raise PermissionError("capability is no longer authorized for this user")


def _mapping_or_none(result: Any, label: str) -> dict[str, Any] | None:
    if result is None or isinstance(result, dict):
        return result
    raise TypeError(f"{label} result must be a mapping or None")


async def read_person_summary(
    invoke: Callable[[PeerId], Awaitable[Any]], scope: str
) -> dict[str, Any] | None:
    """xiaoqing_companion → 另一个插件：私聊对象 ``私聊范围`` 的一段只读摘要（论文反馈、agent 的条数）。"""
    person = parse_scope(scope)
    if person.kind != "private":
        raise ValueError("person summary scope must be private")
    owner  = format_owner_id(person.channel_id, person.target_id)
    result = await invoke(owner)
    return _mapping_or_none(result, "person summary")


@dataclass(frozen=True)
class WebPersonService:
    """pendo → Core：Pendo Web 登录的人，按他此刻在私聊里的当面身份签发 Pendo 的能力。

    ``_loop`` 是 Bot 的事件循环：Web 服务跑在自己的线程和事件循环里，调用转到这里执行。
    """

    _loop: asyncio.AbstractEventLoop
    _run : Callable[[PeerId, Callable[[Any], Awaitable[Any]]], Coroutine[Any, Any, Any]]

    resolve: Callable[[str], str]

    async def run(
        self,
        user_id: PeerId | tuple[str, PeerId] | None  = None,
        work: Callable[[Any], Awaitable[Any]] | None = None,
        *,
        owner_id: str | None = None,
    ) -> Any:
        if work is None or (user_id is None) == (owner_id is None):
            raise ValueError("web person requires one identity and a callback")
        if owner_id is not None:
            owner: PeerId = owner_id
        elif isinstance(user_id, tuple):
            owner = format_owner_id(*user_id)
        elif isinstance(user_id, str) and ":" in user_id:
            owner = user_id
        else:
            raise ValueError("use owner_id for a persisted owner")
        parse_owner_id(owner)
        future: concurrent.futures.Future[Any] = asyncio.run_coroutine_threadsafe(
            self._run(owner, work), self._loop
        )
        return await asyncio.wrap_future(future)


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
