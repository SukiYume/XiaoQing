"""Persist named scheduled-delivery callbacks across process and plugin lifetimes."""

from __future__ import annotations

import json
import logging
import uuid
import weakref
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from .app_identity import AppIdentityService
from .atomic_store import atomic_write_text
from .delivery import DeliveryReceipt, ScheduledDelivery
from .interfaces import DeliveryTarget, PluginPrincipal
from .log import LogEvent
from .plugin_execution import PluginExecutionClosed

log = logging.getLogger(__name__)


class ScheduledSettlements:
    def __init__(self, data_root: Path) -> None:
        self.root = data_root / "scheduled_receipts"
        self.owned: set[Path] = set()
        self.unsaved: dict[Path, dict[str, Any]] = {}
        self.receipts: weakref.WeakValueDictionary[Path, DeliveryReceipt] = (
            weakref.WeakValueDictionary()
        )

    def begin(
        self,
        delivery: ScheduledDelivery,
        plugin: str,
        principal: PluginPrincipal,
        request: str,
    ) -> tuple[Path, dict[str, Any]]:
        target = delivery.target
        scope  = ("g" if target.kind == "group" else "u") + str(target.target_id)
        path   = self.root / plugin / f"{scope}.{uuid.uuid4().hex}.json"
        row    = {
            "entry"    : delivery.settle,
            "payload"  : dict(delivery.payload),
            "request"  : request,
            "mode"     : principal.schedule_delivery,
            "groups"   : [t.target_id for t in principal.delivery_targets if t.kind == "group"],
            "ticket"   : None,
            "delivered": False,
            "ids"      : [],
        }
        self.save(path, row)
        self.owned.add(path)
        return path, row

    def save(self, path: Path, row: Mapping[str, Any]) -> None:
        try:
            atomic_write_text(path, json.dumps(row, ensure_ascii=False, allow_nan=False))
        except OSError:
            if path in self.owned:
                self.unsaved[path] = dict(row)
            raise
        self.unsaved.pop(path, None)

    def forget(self, scope: str) -> None:
        for path in self.root.glob(f"*/{scope}.*.json"):
            path.unlink(missing_ok=True)
            self.unsaved.pop(path, None)

    async def replay(
        self,
        plugin: str,
        identity: AppIdentityService,
        call: Callable[..., Awaitable[Any]],
    ) -> None:
        for path in sorted((self.root / plugin).glob("*.json")):
            if path in self.owned:
                continue
            self.owned.add(path)
            try:
                if path in self.unsaved:
                    self.save(path, self.unsaved[path])
                row = json.loads(path.read_text(encoding="utf-8"))
                principal = identity.issue(
                    kind              = "scheduled_system",
                    schedule_delivery = row["mode"],
                    delivery_targets  = tuple(DeliveryTarget("group", g) for g in row["groups"]),
                )
                await call(
                    plugin,
                    row["entry"],
                    row["payload"],
                    row["delivered"],
                    row["ids"],
                    row["ticket"],
                    principal  = principal,
                    request_id = row["request"],
                )
                path.unlink(missing_ok=True)
                if receipt := self.receipts.pop(path, None):
                    receipt.finish_settlement()
            except PluginExecutionClosed:
                return
            except Exception as exc:
                log.warning(LogEvent("schedule.settlement_retry", plugin=plugin, error=exc))
            finally:
                self.owned.discard(path)
