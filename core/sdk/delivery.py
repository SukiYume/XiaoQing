from __future__ import annotations

import asyncio
import inspect
import json
import logging
import math
import re
import threading
import uuid
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field, StrictStr, field_serializer, field_validator, model_validator

from core.sdk.address import (
    PeerId,
    channel_name,
    format_owner_id,
    parse_owner_id,
)
from core.sdk.interfaces import DeliveryTarget, PluginContextProtocol
from core.sdk.message import validate_message_segments
from core.shared.atomic_store import AtomicJsonStore, keyed_path_lock
from core.shared.lifecycle import to_thread_owned
from core.shared.log import LogEvent

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from core.sdk.types import CanonicalAction


@dataclass
class ActionCollector:
    channel_id: str
    actions   : list[CanonicalAction] = field(default_factory=list)
    active    : bool = True


current_action_sink: ContextVar[ActionCollector | None] = ContextVar(
    "current_action_sink", default=None
)


DeliveryCallback = Callable[[], Awaitable[None] | None]


class ActionCancelledAfterCommit(asyncio.CancelledError):
    """传输接手动作后发生取消，携带当时已知的投递结果。"""

    def __init__(self, *args: object, delivered: bool | None = None) -> None:
        super().__init__(*args)
        self.delivered = delivered


def resolve_schedule_targets(
    config: Mapping[str, Any],
    plugin_name: str,
    schedule_id: str,
    manifest_group_ids: Sequence[PeerId] | None,
) -> tuple[tuple[str, ...], str]:
    """按部署的任务覆盖、清单配置、默认群的顺序选择目标。显式空列表也覆盖默认目标。"""

    plugins  = config.get("plugins")
    section  = plugins.get(plugin_name) if isinstance(plugins, Mapping) else None
    schedule = section.get("schedules") if isinstance(section, Mapping) else None
    entry    = schedule.get(schedule_id) if schedule_id and isinstance(schedule, Mapping) else None
    if isinstance(entry, Mapping) and "group_ids" in entry:
        field_name = f"plugins.{plugin_name}.schedules.{schedule_id}.group_ids"
        raw_groups = entry["group_ids"]
    elif manifest_group_ids is not None:
        field_name = f"{plugin_name} plugin.json schedule {schedule_id} group_ids"
        raw_groups = list(manifest_group_ids)
    else:
        field_name = "default_group_ids"
        raw_groups = [
            format_owner_id(channel, group)
            for channel, settings in config.get("channels", {}).items()
            for group in settings.get("default_group_ids", ())
        ]
    if not isinstance(raw_groups, (list, tuple)):
        raise TypeError(f"{field_name} must be a list")
    groups: list[str] = []
    for value in raw_groups:
        channel, group = parse_owner_id(value)
        address = format_owner_id(channel, group)
        groups.append(address)
    return tuple(groups), field_name


def message_length(message: Any) -> int:
    """统计逻辑消息总长，供指标与日志使用。"""

    if isinstance(message, str):
        return len(message)
    if not isinstance(message, list):
        return 0
    length = 0
    for segment in message:
        if not isinstance(segment, Mapping) or segment.get("type") != "text":
            length += 1
            continue
        data = segment.get("data")
        if isinstance(data, Mapping):
            length += len(str(data.get("text", "")))
    return length


class DeliveryReceipt:
    """所有物理动作均已结算后才确认这条逻辑回复。"""

    def __init__(
        self,
        *,
        expected_actions: int,
        commit: DeliveryCallback,
        rollback: DeliveryCallback,
        unknown: DeliveryCallback,
    ) -> None:
        self._remaining                            = max(1, int(expected_actions))
        self._callbacks                            = {True: commit, False: rollback, None: unknown}
        self._lock                                 = threading.Lock()
        self._callback_error: BaseException | None = None
        self._handoff_pending                      = False
        self._message_ids: list[Any]               = []

    def defer_to_transport(self) -> None:
        """将收据结算交给 Core 或暂存队列拥有的实际传输边界。"""
        with self._lock:
            self._handoff_pending = True

    @property
    def resolved(self) -> bool:
        """是否已由未知、明确失败或全部成功物理 action 终结。"""

        with self._lock:
            return self._remaining == 0

    @property
    def callback_error(self) -> BaseException | None:
        """返回任一结算回调异常；投递结果本身不会因此被改写。"""

        with self._lock:
            return self._callback_error

    @property
    def message_ids(self) -> tuple[Any, ...]:
        """已确认发出的各条物理消息的 ID，按发送顺序；提交回调里读取。"""

        with self._lock:
            return tuple(self._message_ids)

    def add_message_id(self, message_id: Any) -> None:
        """按发送顺序保留成功的物理消息 ID。"""
        if message_id in (None, ""):
            return
        with self._lock:
            if self._remaining:
                self._message_ids.append(message_id)

    def add_expected_actions(self, count: int) -> None:
        """在开始投递前登记拆分产生的额外 action，避免过早提交状态。"""

        with self._lock:
            if self._remaining == 0:
                return
            self._remaining += max(0, int(count))

    async def record(self, delivered: bool | None, *, fallback: bool = False) -> None:
        """首次失败或未知即结算，成功需等齐全部物理动作；回调始终在锁外执行。"""
        with self._lock:
            if self._remaining == 0 or (fallback and self._handoff_pending):
                return
            if delivered is not None and type(delivered) is not bool:
                raise TypeError("delivery outcome must be True, False, or None")
            if delivered is True:
                self._remaining -= 1
                if self._remaining:
                    return
            self._remaining = 0
            callback        = self._callbacks[delivered]
        try:
            result = callback()
            if inspect.isawaitable(result):
                await result
        except BaseException as exc:
            with self._lock:
                self._callback_error = exc
            logger.exception(LogEvent("delivery.receipt_callback.failed"))


def merge_delivery_outcomes(outcomes: Iterable[bool | None]) -> bool | None:
    """合并多个动作的发送结果，依次按明确失败、未知、全部成功判定。"""
    merged: bool | None = True
    for outcome in outcomes:
        if outcome is False:
            return False
        if outcome is None:
            merged = None
    return merged


CommandState = Literal["completed", "accepted", "error", "incomplete", "unknown"]


@dataclass(frozen=True, slots=True)
class CommandOutcome:
    """执行状态、机器可读结果与下一页命令；后台任务由原插件通知完成。"""

    state       : CommandState
    next_command: str = ""
    result_text : str = ""
    # None 表示插件尚未提供分页完整性证据；False 表示已到查询末页。
    has_more: bool | None = None
    page    : int | None  = None
    # 插件提供的确定命令：用户明确同意当前待确认操作后，可原样续执行。
    confirmation_command: str = ""
    record_id           : str = ""

    def segments(self) -> DeliverySegments:
        return DeliverySegments(
            [{"type": "text", "data": {"text": self.result_text}}], outcome=self
        )


class DeliverySegments(list[dict[str, Any]]):
    """消息段携带进程内回执，随分发器交给最终传输。"""

    def __init__(
        self,
        values: Sequence[dict[str, Any]],
        receipt: DeliveryReceipt | None = None,
        *,
        outcome: CommandOutcome | None = None,
    ) -> None:
        super().__init__(values)
        self.delivery_receipt = receipt
        self.command_outcome  = outcome


def command_result(
    content: str | Sequence[dict[str, Any]],
    state: CommandState = "completed",
) -> DeliverySegments:
    message = [{"type": "text", "data": {"text": content}}] if isinstance(content, str) else content
    return DeliverySegments(message, outcome=CommandOutcome(state))


@dataclass(frozen=True, slots=True)
class ScheduledDelivery:
    """插件的逐目标投递。confirm 在发送前登记票据，settle 接收票据、三态结果和消息 ID。
    命名回调可在重启后恢复。仅需进程内回执的投递可直接提供 receipt。
    """

    target         : DeliveryTarget
    message        : tuple[dict[str, Any], ...]
    receipt        : DeliveryReceipt | None = None
    confirm        : str                    = ""
    settle         : str                    = ""
    payload        : Mapping[str, Any] = field(default_factory=dict)
    timeout_seconds: float | None = None
    reply_owner    : str          = ""

    def __post_init__(self) -> None:
        if not isinstance(self.target, DeliveryTarget):
            raise TypeError("scheduled delivery target must be a DeliveryTarget")
        if self.reply_owner:
            if self.target.kind != "private":
                raise ValueError("only private replies can specify a request owner")
            parse_owner_id(self.reply_owner)
        if self.timeout_seconds is not None and (
            not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0
        ):
            raise ValueError("scheduled delivery timeout must be positive and finite")
        normalized = validate_message_segments(list(self.message))
        if not normalized:
            raise ValueError("scheduled delivery message must not be empty")
        if self.receipt is not None and self.settle:
            raise ValueError("scheduled delivery settles through either receipt or settle")
        object.__setattr__(self, "message", tuple(normalized))

    @classmethod
    def group(
        cls,
        group_id: PeerId,
        message: Sequence[dict[str, Any]],
        *,
        receipt: DeliveryReceipt | None = None,
        channel_id: str | None          = None,
    ) -> ScheduledDelivery:
        return cls(
            DeliveryTarget("group", group_id, channel_name(channel_id)), tuple(message), receipt
        )

    @classmethod
    def private(
        cls,
        user_id: PeerId,
        message: Sequence[dict[str, Any]],
        *,
        receipt: DeliveryReceipt | None = None,
        channel_id: str | None          = None,
        reply_owner: str                = "",
    ) -> ScheduledDelivery:
        return cls(
            DeliveryTarget("private", user_id, channel_name(channel_id)),
            tuple(message),
            receipt,
            reply_owner=reply_owner,
        )


class ScheduledBroadcastError(Exception):
    """用 `raise ScheduledBroadcastError from exc` 请求向本任务的目标群回复脱敏错误。"""


async def scheduled_broadcast(
    context: PluginContextProtocol, message: list[dict[str, Any]]
) -> list[ScheduledDelivery]:
    """为本次任务获准的每个群生成一项投递。共享回执在全部投递成功后提交。"""
    targets = context.principal.delivery_targets
    receipt = message.delivery_receipt if isinstance(message, DeliverySegments) else None
    if not targets or not message:
        if receipt is not None:
            await receipt.record(False)
        return []
    try:
        deliveries = [ScheduledDelivery(target, tuple(message), receipt) for target in targets]
    except (TypeError, ValueError):
        if receipt is not None:
            await receipt.record(False)
        raise
    if receipt is not None:
        receipt.add_expected_actions(len(deliveries) - 1)
    return deliveries


async def send_with_receipt(
    send_action: Callable[[CanonicalAction], Awaitable[bool | None]],
    action: CanonicalAction,
    receipt: DeliveryReceipt,
) -> bool | None:
    """发送带收据的 action，并确保返回的三态结果恰好结算一次。"""

    # 异常由调用者按具体传输分类；超时可能表示结果未知，须保留其结算权。
    action.receipt = receipt
    outcome        = await send_action(action)
    await receipt.record(outcome, fallback=True)
    return outcome


_SCHEMA_VERSION     = 1
_MAX_TARGETS        = 1000
_MAX_SEGMENTS       = 1000
_MAX_EVENT_ID_CHARS = 256


class DurableFanoutStateError(ValueError):
    pass


def default_group_targets(context: PluginContextProtocol) -> tuple[DeliveryTarget, ...]:
    principal = getattr(context, "principal", None)
    if principal is not None and principal.kind == "scheduled_system":
        return tuple(target for target in principal.delivery_targets if target.kind == "group")
    channel = channel_name(getattr(context, "current_channel_id", None))
    return tuple(
        DeliveryTarget("group", group_id, channel) for group_id in context.default_groups()
    )


class PendingFanout(BaseModel):
    event_id : StrictStr = Field(min_length=1, max_length=_MAX_EVENT_ID_CHARS)
    payload  : list[dict[str, Any]] = Field(max_length=_MAX_SEGMENTS)
    targets  : tuple[DeliveryTarget, ...] = Field(max_length=_MAX_TARGETS)
    commit   : dict[str, Any]
    delivered: set[StrictStr] = Field(default_factory=set)
    claim    : StrictStr = ""

    @field_validator("targets", mode="before")
    @classmethod
    def _read_targets(cls, items: Any) -> Any:
        if isinstance(items, list):
            if len(items) > _MAX_TARGETS or any(not isinstance(t, dict) for t in items):
                raise DurableFanoutStateError("fanout targets are invalid")
            return [
                DeliveryTarget(t.get("kind"), t.get("id"), channel_name(t.get("channel_id") or ""))
                for t in items
            ]
        return items

    @field_serializer("targets")
    def _write_targets(self, targets: tuple[DeliveryTarget, ...]) -> list[dict[str, Any]]:
        return [{"kind": t.kind, "id": t.target_id, "channel_id": t.channel_id} for t in targets]

    @model_validator(mode="after")
    def _check_progress(self) -> PendingFanout:
        keys = {self.target_key(t) for t in self.targets}
        if len(keys) != len(self.targets) or not self.delivered <= keys:
            raise DurableFanoutStateError("invalid fanout targets or progress")
        if self.claim and self.claimed_target(self.claim) is None:
            raise DurableFanoutStateError("invalid fanout claim")
        return self

    def claimed_target(self, claim: object) -> str | None:
        if isinstance(claim, str) and re.fullmatch(r"[gu][A-Za-z0-9_-]+\.[0-9a-f]{32}", claim):
            return next(
                (self.target_key(t) for t in self.targets if t.scope == claim.partition(".")[0]),
                None,
            )
        return None

    @staticmethod
    def target_key(target: DeliveryTarget) -> str:
        return target.scope

    @property
    def complete(self) -> bool:
        return len(self.delivered) == len(self.targets)

    def pending_targets(self) -> tuple[DeliveryTarget, ...]:
        return tuple(t for t in self.targets if self.target_key(t) not in self.delivered)

    def deliveries(self) -> list[ScheduledDelivery]:
        if self.claim:
            return []
        return [
            ScheduledDelivery(
                t,
                tuple(self.payload),
                confirm = "confirm_delivery",
                settle  = "settle_delivery",
                payload = {
                    "event" : self.event_id,
                    "target": self.target_key(t),
                    "claim" : f"{t.scope}.{uuid.uuid4().hex}",
                },
            )
            for t in self.pending_targets()
        ]

    def save(self, path: Path, *, backup: bool = False) -> None:
        store     = AtomicJsonStore(path)
        write_row = store.write_with_backup if backup else store.write
        record = self.model_dump(exclude={"delivered"})
        record["delivered"] = sorted(self.delivered)
        write_row({"version": _SCHEMA_VERSION, "pending": record})

    def finish(self, path: Path, commit: Callable[[dict[str, Any]], None]) -> None:
        if self.complete:
            commit(self.commit)
            AtomicJsonStore(path).write_with_backup({"version": _SCHEMA_VERSION, "pending": None})


def load_pending(path: Path) -> PendingFanout | None:
    try:
        payload = Path(path).read_bytes()
    except FileNotFoundError:
        return None
    root = json.loads(payload.decode("utf-8"))
    if not isinstance(root, dict) or root.get("version") != _SCHEMA_VERSION:
        raise DurableFanoutStateError("fanout root schema is invalid")
    pending = root.get("pending")
    return None if pending is None else PendingFanout.model_validate(pending)


def create_pending(
    path: Path,
    *,
    event_id: str,
    payload: list[dict[str, Any]],
    targets: tuple[DeliveryTarget, ...],
    commit: dict[str, Any],
) -> PendingFanout:
    pending = PendingFanout(event_id=event_id, payload=payload, targets=targets, commit=commit)
    pending.save(path)
    return pending


def prepare_deliveries(
    path: Path, commit: Callable[[dict[str, Any]], None]
) -> list[ScheduledDelivery] | None:
    """恢复未结束的公告。全部已确认时重试业务落盘，后续不再发送。"""
    with keyed_path_lock(path):
        pending = load_pending(path)
        if pending is None:
            return None
        pending.finish(path, commit)
        return pending.deliveries()


def confirm_pending(path: Path, payload: Mapping[str, Any]) -> bool:
    """同一公告每次占用一个目标。结算成功落盘后，下一目标才可以开始发送。"""
    with keyed_path_lock(path):
        pending = load_pending(path)
        if pending is None or pending.event_id != payload["event"] or pending.claim:
            return False
        claim  = payload["claim"]
        target = pending.claimed_target(claim)
        if target is None or target != payload["target"] or target in pending.delivered:
            return False
        pending.claim = claim
        pending.save(path)
        return True


def settle_pending(
    path: Path,
    payload: Mapping[str, Any],
    delivered: bool | None,
    commit: Callable[[dict[str, Any]], None],
) -> None:
    """只有占用此目标的回执可以更新进度。未知按可能已发处理，明确失败留待下轮。"""
    with keyed_path_lock(path):
        pending = load_pending(path)
        if pending is None or pending.event_id != payload["event"]:
            return
        if pending.claim and pending.claim == payload["claim"]:
            target = pending.claimed_target(pending.claim)
            if target is None or target != payload["target"]:
                return
            if delivered is not False:
                pending.delivered.add(target)
            pending.claim = ""
            pending.save(path)
        pending.finish(path, commit)


def forget_target(path: Path, scope: str, commit: Callable[[dict[str, Any]], None]) -> None:
    """Core 删除此会话的回执后，同步清除公告主备文件里的目标及其发送占用。"""
    with keyed_path_lock(path):
        store = AtomicJsonStore(path)
        if not path.exists() and not store.backup_path.exists():
            return
        pending = load_pending(path)
        if pending is None:
            store.write_with_backup({"version": _SCHEMA_VERSION, "pending": None})
            return
        pending.targets = tuple(t for t in pending.targets if t.scope != scope)
        pending.delivered.intersection_update(pending.target_key(t) for t in pending.targets)
        if pending.claim.partition(".")[0] == scope:
            pending.claim = ""
        pending.save(path, backup=True)
        pending.finish(path, commit)


@dataclass(frozen=True)
class Fanout:
    """每个公告源独享调度锁，恢复、回执与遗忘共用同一份持久化进度。"""

    filename: str
    commit  : Callable[[PluginContextProtocol, dict[str, Any]], None]
    lock    : asyncio.Lock = field(default_factory=asyncio.Lock, init=False)

    def path(self, context: PluginContextProtocol) -> Path:
        return Path(context.data_dir) / self.filename

    async def prepare(self, context: PluginContextProtocol) -> list[ScheduledDelivery] | None:
        return await to_thread_owned(
            prepare_deliveries, self.path(context), partial(self.commit, context)
        )

    async def forget(self, scope: str, context: PluginContextProtocol) -> None:
        async with self.lock:
            await to_thread_owned(
                forget_target, self.path(context), scope, partial(self.commit, context)
            )

    async def confirm_delivery(
        self, payload: Mapping[str, Any], context: PluginContextProtocol
    ) -> bool:
        return await to_thread_owned(confirm_pending, self.path(context), payload)

    async def settle_delivery(
        self,
        payload: Mapping[str, Any],
        delivered: bool | None,
        _message_ids: Sequence[Any],
        _ticket: Mapping[str, Any] | None,
        context: PluginContextProtocol,
    ) -> None:
        await to_thread_owned(
            settle_pending, self.path(context), payload, delivered, partial(self.commit, context)
        )
