"""持久化定时广播中每个目标的投递进度。"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, cast

from .atomic_store import AtomicJsonStore, keyed_path_lock
from .delivery import ScheduledDelivery
from .interfaces import DeliveryTarget, PluginContextProtocol

_SCHEMA_VERSION     = 1
_MAX_TARGETS        = 1000
_MAX_SEGMENTS       = 1000
_MAX_EVENT_ID_CHARS = 256


class DurableFanoutStateError(ValueError):
    pass


def default_group_targets(context: PluginContextProtocol) -> tuple[DeliveryTarget, ...]:
    return tuple(DeliveryTarget("group", group_id) for group_id in context.default_groups())


@dataclass(slots=True)
class PendingFanout:
    event_id : str
    payload  : list[dict[str, Any]]
    targets  : tuple[DeliveryTarget, ...]
    commit   : dict[str, Any]
    delivered: set[str] = field(default_factory=set)
    claim    : str = ""

    @property
    def complete(self) -> bool:
        return len(self.delivered) == len(self.targets)

    def pending_targets(self) -> tuple[DeliveryTarget, ...]:
        return tuple(
            target
            for target in self.targets
            if f"{target.kind}:{target.target_id}" not in self.delivered
        )

    def deliveries(self) -> list[ScheduledDelivery]:
        if self.claim:
            return []
        return [
            ScheduledDelivery(
                target,
                tuple(self.payload),
                confirm = "confirm_delivery",
                settle  = "settle_delivery",
                payload = {
                    "event" : self.event_id,
                    "target": f"{target.kind}:{target.target_id}",
                    "claim" : f"{target.scope}.{uuid.uuid4().hex}",
                },
            )
            for target in self.pending_targets()
        ]

    def finish(self, path: Path, commit: Callable[[dict[str, Any]], None]) -> None:
        if self.complete:
            commit(self.commit)
            AtomicJsonStore(path).write_with_backup({"version": _SCHEMA_VERSION, "pending": None})

    def as_json(self) -> dict[str, Any]:
        return {
            "event_id" : self.event_id,
            "payload"  : self.payload,
            "targets"  : [{"kind": target.kind, "id": target.target_id} for target in self.targets],
            "delivered": sorted(self.delivered),
            "commit"   : self.commit,
            "claim"    : self.claim,
        }


def _decode_pending(value: Any) -> PendingFanout:
    if not isinstance(value, dict):
        raise DurableFanoutStateError("fanout pending state must be an object")
    event_id      = value.get("event_id")
    payload       = value.get("payload")
    raw_targets   = value.get("targets")
    raw_delivered = value.get("delivered")
    commit        = value.get("commit")
    if not isinstance(event_id, str) or not event_id or len(event_id) > _MAX_EVENT_ID_CHARS:
        raise DurableFanoutStateError("fanout event id is invalid")
    if (
        not isinstance(payload, list)
        or len(payload) > _MAX_SEGMENTS
        or any(not isinstance(segment, dict) for segment in payload)
    ):
        raise DurableFanoutStateError("fanout payload is invalid")
    if not isinstance(raw_targets, list) or len(raw_targets) > _MAX_TARGETS:
        raise DurableFanoutStateError("fanout targets are invalid")
    targets: list[DeliveryTarget] = []
    for item in raw_targets:
        if not isinstance(item, dict):
            raise DurableFanoutStateError("fanout target must be an object")
        targets.append(
            DeliveryTarget(
                cast(Literal["group", "private"], item.get("kind")),
                cast(int, item.get("id")),
            )
        )
    target_keys = [f"{target.kind}:{target.target_id}" for target in targets]
    if len(set(target_keys)) != len(target_keys):
        raise DurableFanoutStateError("fanout targets must be unique")
    if (
        not isinstance(raw_delivered, list)
        or any(not isinstance(key, str) for key in raw_delivered)
        or not set(raw_delivered).issubset(target_keys)
    ):
        raise DurableFanoutStateError("fanout delivered set is invalid")
    if not isinstance(commit, dict):
        raise DurableFanoutStateError("fanout commit data must be an object")
    claim = value.get("claim", "")
    if not isinstance(claim, str) or (
        claim
        and (
            re.fullmatch(r"[gu][1-9][0-9]*\.[0-9a-f]{32}", claim) is None
            or claim.partition(".")[0] not in {target.scope for target in targets}
        )
    ):
        raise DurableFanoutStateError("fanout claim is invalid")
    return PendingFanout(
        claim     = claim,
        event_id  = event_id,
        payload   = list(payload),
        targets   = tuple(targets),
        commit    = dict(commit),
        delivered = set(raw_delivered),
    )


def load_pending(path: Path) -> PendingFanout | None:
    try:
        payload = Path(path).read_bytes()
    except FileNotFoundError:
        return None
    root = json.loads(payload.decode("utf-8"))
    if not isinstance(root, dict) or root.get("version") != _SCHEMA_VERSION:
        raise DurableFanoutStateError("fanout root schema is invalid")
    pending = root.get("pending")
    return None if pending is None else _decode_pending(pending)


def save_pending(path: Path, pending: PendingFanout) -> None:
    validated = _decode_pending(pending.as_json())
    AtomicJsonStore(path).write({"version": _SCHEMA_VERSION, "pending": validated.as_json()})


def create_pending(
    path: Path,
    *,
    event_id: str,
    payload: list[dict[str, Any]],
    targets: tuple[DeliveryTarget, ...],
    commit: dict[str, Any],
) -> PendingFanout:
    pending = PendingFanout(
        event_id = event_id,
        payload  = list(payload),
        targets  = tuple(targets),
        commit   = dict(commit),
    )
    save_pending(path, pending)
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
        if not any(
            f"{target.kind}:{target.target_id}" == payload["target"]
            for target in pending.pending_targets()
        ):
            return False
        pending.claim = payload["claim"]
        save_pending(path, pending)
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
        if pending.claim == payload["claim"]:
            if delivered is not False:
                pending.delivered.add(payload["target"])
            pending.claim = ""
            save_pending(path, pending)
        pending.finish(path, commit)


def forget_target(path: Path, scope: str, commit: Callable[[dict[str, Any]], None]) -> None:
    """Core 删除此会话的回执后，同步清除公告主备文件里的目标及其发送占用。"""
    with keyed_path_lock(path):
        store = AtomicJsonStore(path)
        if not path.exists() and not store.backup_path.exists():
            return
        pending = load_pending(path)
        if pending is not None:
            pending.targets = tuple(target for target in pending.targets if target.scope != scope)
            pending.delivered.intersection_update(
                f"{target.kind}:{target.target_id}" for target in pending.targets
            )
            if pending.claim.partition(".")[0] == scope:
                pending.claim = ""
        store.write_with_backup(
            {
                "version": _SCHEMA_VERSION,
                "pending": pending.as_json() if pending is not None else None,
            }
        )
        if pending is not None:
            pending.finish(path, commit)
