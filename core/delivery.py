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
from pathlib import Path
from typing import Any, Literal, TypeGuard

from pydantic import BaseModel, Field, StrictStr, field_serializer, field_validator, model_validator

from .atomic_store import AtomicJsonStore, keyed_path_lock
from .interfaces import DeliveryTarget, PluginContextProtocol
from .log import LogEvent
from .message import validate_message_segments

logger = logging.getLogger(__name__)

Action     = dict[str, Any]
ActionSink = Callable[[Action], Awaitable[None]]
current_action_sink: ContextVar[ActionSink | None] = ContextVar("current_action_sink", default=None)


DELIVERY_RECEIPT_KEY = "_delivery_receipt"
SENSITIVE_ACTION_KEY = "_sensitive_action"
DeliveryCallback     = Callable[[], Awaitable[None] | None]


class OneBotActionCancelledAfterCommit(asyncio.CancelledError):
    """传输接手动作后发生取消，携带当时已知的投递结果。"""

    def __init__(self, *args: object, delivered: bool | None = None) -> None:
        super().__init__(*args)
        self.delivered = delivered


def onebot_action_succeeded(response: object) -> TypeGuard[dict[str, Any]]:
    """OneBot 用 ok 状态和整数零回执码确认动作成功。"""
    return (
        isinstance(response, dict)
        and response.get("status") == "ok"
        and type(response.get("retcode")) is int
        and response["retcode"] == 0
    )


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


@dataclass(frozen=True, slots=True)
class CommandOutcome:
    """执行状态、机器可读结果与下一页命令；后台任务由原插件通知完成。"""

    state       : Literal["completed", "accepted", "error", "incomplete"]
    next_command: str = ""
    result_text : str = ""
    # None 表示插件尚未提供分页完整性证据；False 表示已到查询末页。
    has_more: bool | None = None
    page    : int | None  = None
    # 插件提供的确定命令：用户明确同意当前待确认操作后，可原样续执行。
    confirmation_command: str = ""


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

    def __post_init__(self) -> None:
        if not isinstance(self.target, DeliveryTarget):
            raise TypeError("scheduled delivery target must be a DeliveryTarget")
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
        group_id: int,
        message: Sequence[dict[str, Any]],
        *,
        receipt: DeliveryReceipt | None = None,
    ) -> ScheduledDelivery:
        return cls(DeliveryTarget("group", group_id), tuple(message), receipt)

    @classmethod
    def private(
        cls,
        user_id: int,
        message: Sequence[dict[str, Any]],
        *,
        receipt: DeliveryReceipt | None = None,
    ) -> ScheduledDelivery:
        return cls(DeliveryTarget("private", user_id), tuple(message), receipt)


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


def receipt_from_action(action: dict[str, Any]) -> DeliveryReceipt | None:
    """读取进程内 receipt；外部伪造或序列化后的同名字段不会被执行。"""

    candidate = action.get(DELIVERY_RECEIPT_KEY)
    return candidate if isinstance(candidate, DeliveryReceipt) else None


def attach_receipt(action: dict[str, Any], receipt: DeliveryReceipt) -> dict[str, Any]:
    """把 receipt 绑定到仅在进程内流转的 action，并保留原 action 身份。"""

    action[DELIVERY_RECEIPT_KEY] = receipt
    return action


async def send_with_receipt(
    send_action: Callable[[dict[str, Any]], Awaitable[bool | None]],
    action: dict[str, Any],
    receipt: DeliveryReceipt,
) -> bool | None:
    """发送带收据的 action，并确保返回的三态结果恰好结算一次。"""

    # 异常由调用者按具体传输分类；超时可能表示结果未知，须保留其结算权。
    outcome = await send_action(attach_receipt(action, receipt))
    await receipt.record(outcome, fallback=True)
    return outcome


async def send_sensitive_private(
    context: Any, recipient: int, message: list[dict[str, Any]]
) -> bool | None:
    """给一个人私聊发敏感内容（登录二维码、验证提示）：动作带敏感标记，不进日志和聊天上下文。

    返回适配器明确给出的成败；结果不明是 ``None``，发送本身抛错算失败。
    """

    try:
        result = await context.send_action(
            {
                "action"            : "send_private_msg",
                "params"            : {"user_id": recipient, "message": message},
                SENSITIVE_ACTION_KEY: True,
            }
        )
        return result if result is True or result is False else None
    except Exception:
        return False


def strip_receipt(action: dict[str, Any]) -> dict[str, Any]:
    """复制动作并移除投递收据和敏感标记，供 transport 序列化。"""

    return {
        key: value
        for key, value in action.items()
        if key not in {DELIVERY_RECEIPT_KEY, SENSITIVE_ACTION_KEY}
    }


async def resolve_action_handoff(
    action: dict[str, Any], *, delivered: bool | None
) -> dict[str, Any]:
    """移除内部状态并记录一次真实 transport 结果。"""
    clean   = strip_receipt(action)
    receipt = receipt_from_action(action)
    if receipt is not None:
        await receipt.record(delivered)
    return clean


_SCHEMA_VERSION     = 1
_MAX_TARGETS        = 1000
_MAX_SEGMENTS       = 1000
_MAX_EVENT_ID_CHARS = 256


class DurableFanoutStateError(ValueError):
    pass


def default_group_targets(context: PluginContextProtocol) -> tuple[DeliveryTarget, ...]:
    return tuple(DeliveryTarget("group", group_id) for group_id in context.default_groups())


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
            return [DeliveryTarget(t.get("kind"), t.get("id")) for t in items]
        return items

    @field_serializer("targets")
    def _write_targets(self, targets: tuple[DeliveryTarget, ...]) -> list[dict[str, Any]]:
        return [{"kind": t.kind, "id": t.target_id} for t in targets]

    @model_validator(mode="after")
    def _check_progress(self) -> PendingFanout:
        keys = {self.target_key(t) for t in self.targets}
        if len(keys) != len(self.targets) or not self.delivered <= keys:
            raise DurableFanoutStateError("invalid fanout targets or progress")
        if self.claim and self.claimed_target(self.claim) is None:
            raise DurableFanoutStateError("invalid fanout claim")
        return self

    def claimed_target(self, claim: object) -> str | None:
        if isinstance(claim, str) and re.fullmatch(r"[gu][1-9][0-9]*\.[0-9a-f]{32}", claim):
            return next(
                (self.target_key(t) for t in self.targets if t.scope == claim.partition(".")[0]),
                None,
            )
        return None

    @staticmethod
    def target_key(target: DeliveryTarget) -> str:
        return f"{target.kind}:{target.target_id}"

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
