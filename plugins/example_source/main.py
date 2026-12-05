"""接入约定的示例来源插件：托小青给另一个人带句话。随仓库发行，``plugin.json`` 的 ``enabled`` 为 false。

演示一个新来源接入小青要做的三件事，companion、聊天和 agent 的代码都不用改：

1. 主动说起：``/relay send`` 把这句话经 ``offer_material`` 递进对方的账本（种类 ``relay.note``），
   她和对方私聊时找机会说；
2. 替人操作：``list`` 声明为读、``send`` 声明为对外发送（``effect``），没人在场的定时任务里 agent 先问；
3. 忘掉一个人：``plugin.json`` 声明 ``forget``，Core 忘掉 ``u<QQ号>`` 时删掉带给他的话。

带给每个人的话存在 ``data/example_source/notes/u<QQ号>.json``。
"""

from __future__ import annotations

import secrets
import time
from pathlib import Path
from typing import Any

from core.atomic_store import AtomicJsonStore, keyed_path_lock
from core.interfaces import PluginContextProtocol
from core.message import PluginRequest
from core.plugin_base import Segments, offer_material, run_sync, segments
from core.router import resolve_context_command_invocation

_ROOT_CODE = "example_source.relay"
HELP_TEXT  = "/relay list — 别人托小青带给你的话\n/relay send <QQ号> <内容> — 托她给另一个人带句话"


def _box(context: Any, scope: str) -> AtomicJsonStore:
    return AtomicJsonStore(Path(context.data_dir) / "notes" / f"{scope}.json")


def _append(box: AtomicJsonStore, note: dict[str, Any]) -> None:
    with keyed_path_lock(box.path):
        box.write([*box.read([]), note])


async def handle(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    invocation = resolve_context_command_invocation(context, _ROOT_CODE, request.args)
    if invocation is None or len(invocation.chain) < 2:
        return segments(HELP_TEXT)
    action = invocation.chain[1].name
    if action == "list":
        notes = await run_sync(_box(context, context.principal.scope).read, [])
        lines = [f"{note['from']} 托她带话：{note['text']}" for note in notes]
        return segments("\n".join(lines) or "还没有人托她带话。")

    # send
    target, _, text = invocation.remainder_after(1).strip().partition(" ")
    if not target.isdecimal() or target.startswith("0") or not text.strip():
        return segments("用法：/relay send <QQ号> <内容>")
    scope = f"u{target}"
    note  = {
        "id"  : secrets.token_hex(4),
        "from": context.principal.user_id,
        "text": text.strip()[:500],
        "at"  : time.time(),
    }
    await run_sync(_append, _box(context, scope), note)
    offered = await offer_material(
        context,
        {
            "scope"     : scope,
            "kind"      : "relay.note",
            "title"     : f"{note['from']} 托你带话",
            "detail"    : note["text"],
            "dedupe_key": note["id"],
        },
    )
    if isinstance(offered, dict) and offered.get("accepted"):
        return segments("记下了，她会找机会跟他说。")
    return segments("记下了；他的主动素材账本没开，等他自己用 /relay list 看。")


async def forget(scope: str, context: Any) -> None:
    """Core 的忘掉一个范围（``plugin.json`` 的 ``forget``）：删掉带给这个人的话（群没有数据）。"""

    if scope.startswith("u"):
        box = _box(context, scope)
        await run_sync(box.path.unlink, missing_ok=True)
        await run_sync(box.backup_path.unlink, missing_ok=True)
