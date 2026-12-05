from __future__ import annotations

import inspect
import logging
import math
import threading
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Literal, TypeGuard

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
        raw_data = segment.get("data")
        data     = raw_data if isinstance(raw_data, Mapping) else {}
        text     = data.get("text", "")
        length += len(text) if isinstance(text, str) else len(str(text))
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
        self._expected_actions  = max(1, int(expected_actions))
        self._delivered_actions = 0
        self._commit            = commit
        self._rollback          = rollback
        self._unknown           = unknown
        # add_expected_actions() 必须保持同步，因为拆分消息和计划任务会在开始
        # 发送前同步扩充物理 action 数。这里使用线程锁统一保护它与异步 record()
        # 的共享状态；临界区只做内存读写，绝不在持锁期间 await。
        self._lock                                 = threading.Lock()
        self._resolved                             = False
        self._committed                            = False
        self._settlement_deferred                  = False
        self._outcome: bool | None                 = None
        self._callback_error: BaseException | None = None
        self._handoff_pending                      = False
        self._message_ids: list[Any]               = []

    def defer_settlement(self) -> None:
        """Core 已保管传输结果，插件的结算回调将在恢复后完成。"""
        with self._lock:
            self._settlement_deferred = True

    def finish_settlement(self) -> None:
        with self._lock:
            self._settlement_deferred = False
            self._callback_error      = None
            self._committed           = self._outcome is True

    def defer_to_transport(self) -> None:
        """将收据结算交给 Core 或暂存队列拥有的实际传输边界。"""
        with self._lock:
            self._handoff_pending = True

    @property
    def handoff_pending(self) -> bool:
        """返回已登记的发送器是否仍拥有最终结算权。"""
        with self._lock:
            return self._handoff_pending and not self._resolved

    @property
    def resolved(self) -> bool:
        """是否已由未知、明确失败或全部成功物理 action 终结。"""

        with self._lock:
            return self._resolved

    @property
    def committed(self) -> bool:
        """提交回调是否成功完成；已 resolved 不等同于已 committed。"""

        with self._lock:
            return self._committed

    @property
    def outcome(self) -> bool | None:
        """返回最终三态结果；读取方须先检查 ``resolved``。"""

        with self._lock:
            return self._outcome

    @property
    def expected_actions(self) -> int:
        """返回当前逻辑回复需要确认的物理 action 总数。"""

        with self._lock:
            return self._expected_actions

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
        """登记一条物理消息发出后的 ID；Core 在记下这条的发送结果之前调用。

        长回复会被拆成几条发出，提交回调拿到的是整条回复的全部 ID，插件据此把记录和
        真实消息一一对应，不必事后按“最近一条”去猜。
        """

        if message_id in (None, ""):
            return
        with self._lock:
            if not self._resolved:
                self._message_ids.append(message_id)

    def add_expected_actions(self, count: int) -> None:
        """在开始投递前登记拆分产生的额外 action，避免过早提交状态。"""

        with self._lock:
            if self._resolved:
                return
            self._expected_actions += max(0, int(count))

    async def record(self, delivered: bool | None) -> None:
        """记录一次真实 transport ack，并至多执行一次提交或回滚回调。

        ``None`` 表示动作已经提交给传输层、但最终结果未知；它与明确拒绝分别
        调用 ``unknown`` 和 ``rollback``。只有全部物理 action 明确成功才提交。
        回调必须在锁外执行，否则异步提交会把 dispatcher 的后续 ack 一并阻塞。
        """

        with self._lock:
            if self._resolved:
                return
            if delivered is None:
                callback = self._unknown
            elif delivered is False:
                callback = self._rollback
            elif delivered is True:
                self._delivered_actions += 1
                if self._delivered_actions < self._expected_actions:
                    return
                callback = self._commit
            else:
                raise TypeError("delivery outcome must be True, False, or None")
            self._resolved = True
            self._outcome  = delivered
        try:
            result = callback()
            if inspect.isawaitable(result):
                await result
        except BaseException as exc:
            with self._lock:
                self._callback_error = exc
            logger.exception(LogEvent("delivery.receipt_callback.failed"))
        else:
            if delivered is True:
                with self._lock:
                    self._committed = not self._settlement_deferred


def merge_delivery_outcomes(outcomes: Iterable[bool | None]) -> bool | None:
    """几部分各自的送达结果合成一个：任一部分明确失败为 ``False``，全部明确送达为 ``True``，其余为 ``None``。

    和 ``DeliveryReceipt.record`` 对一条消息的几个物理动作用的是同一条规则：有一部分明确没发
    出去，整体就按没发出去算，之后可以重来。
    """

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
    """定时任务交给 Core 的一条定向消息；Core 校验目标后逐条发送。

    设置 timeout_seconds 的独立目标可以并发；实际传输边界负责交付后的回执。
    结算有两种写法，只能用一种：``receipt`` 是闭包回执，由交出它的那一代插件结算；``settle`` 是插件入口
    模块里一个函数的名字，Core 和调 ``forget`` 一样按名字到插件此刻加载着的那一代里取（经它的执行闸门）：

    - ``confirm``（可选）：``async def (payload, context)``，交给传输之前调用。返回 True 或一份普通数据
      （票据，``Mapping``）时发；返回别的（如 False）或抛错时这条不发、按未投递结算，接着发下一条。
    - ``settle``：``async def (payload, delivered, message_ids, ticket, context)``，传输结果出来后调用一次：
      ``delivered`` 为 True（全部送达）、False（明确没发出去，包括没通过确认）或 None（结果未知），
      ``message_ids`` 是已发出的各条物理消息的 ID，``ticket`` 是这条确认时交回的票据（确认返回 True 或
      没写确认时是空的，这条没交给传输时为 None）。

    插件在消息交出之后热重载时，确认和结算由新的一代来做，不会写回上一代缓存着的状态：确认时插件没加载
    就不发。传输结果与票据保存在 Core 数据目录，插件再次加载时继续结算。确认时占下、结算时要放开的东西（认领的
    编号、标识）放进票据，结算的那一代据此放开，不靠确认那一代的内存。``payload`` 和票据是插件自己的
    普通数据，Core 原样交回；上下文的主体和这次定时任务相同。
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
    if not receipt.resolved and not receipt.handoff_pending:
        await receipt.record(outcome)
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
