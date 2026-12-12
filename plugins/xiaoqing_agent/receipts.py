"""按附件的实际发送结果统一结算命令回执。"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from core.sdk.delivery import DeliveryReceipt, merge_delivery_outcomes
from core.shared.lifecycle import DeferredCancellation, await_owned_task


@dataclass(eq=False)
class HeldReceipt:
    """每条命令持有一份回执，关联的附件可分别发送。"""

    receipt: DeliveryReceipt
    files  : frozenset[str]
    results: dict[str, bool | None] = field(default_factory=dict)


def file_key(path: str | Path) -> str:
    try:
        resolved = Path(path).expanduser().resolve()
    except OSError:
        resolved = Path(path)
    return os.path.normcase(str(resolved))


async def _record_all(outcomes: Iterable[tuple[DeliveryReceipt, bool | None]]) -> None:
    """等待全部回执按顺序结算，再传播调用方的取消。"""
    cancellation = DeferredCancellation()
    for receipt, delivered in outcomes:
        await await_owned_task(asyncio.create_task(receipt.record(delivered)), cancellation)
    cancellation.raise_if_requested()


async def hold(
    held: list[HeldReceipt], receipt: DeliveryReceipt, files: Iterable[str | Path]
) -> None:
    """有附件就等附件发出时结算；只有文字时原消息不会发出，当场回滚。"""

    keys = frozenset(file_key(path) for path in files)
    if keys:
        held.append(HeldReceipt(receipt, keys))
    else:
        await _record_all([(receipt, False)])


async def _settle_finished(held: list[HeldReceipt]) -> None:
    finished = [item for item in held if item.files <= item.results.keys()]
    for item in finished:
        held.remove(item)
    await _record_all(
        (item.receipt, merge_delivery_outcomes(item.results.values())) for item in finished
    )


async def settle(
    held: list[HeldReceipt], files: Iterable[str | Path], delivered: bool | None
) -> None:
    """记录已发送的附件，整条命令的附件结果齐全后结算。"""
    keys = {file_key(path) for path in files}
    for item in held:
        item.results.update(dict.fromkeys(item.files & keys, delivered))
    await _settle_finished(held)


async def release(held: list[HeldReceipt], *, keep: Iterable[str | Path] = ()) -> None:
    """把已放弃的附件标记为发送失败，仍在发送的附件保留原回执。"""
    kept = {file_key(path) for path in keep}
    for item in held:
        for key in item.files - kept:
            item.results.setdefault(key, False)
    await _settle_finished(held)
