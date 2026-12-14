"""命令、服务和网页都用到的几步：账本放在哪里、开关账本、向别的插件取一段。"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from core.sdk.interfaces import PluginContextProtocol
from core.sdk.plugin_base import run_sync
from core.shared.log import LogEvent

from . import ledger

log = logging.getLogger(__name__)

# 向别的插件取一段摘要、或告诉它一件事最多等几秒：取不到时这一段不显示，告诉不到时只记日志。
_ASK_TIMEOUT_SECONDS = 5.0


def ledgers(context: Any) -> Path:
    return Path(context.data_dir) / "ledgers"


async def ask(
    call: Callable[[], Awaitable[dict[str, Any] | None]] | None,
    timeout: float = _ASK_TIMEOUT_SECONDS,
) -> dict[str, Any] | None:
    """向别的插件取一段或告诉它一件事，至多等 ``timeout`` 秒；没签发这项能力、插件不在、关着、超时或出错
    时为 ``None``（后四种记一条 INFO）。"""

    if call is None:
        return None
    try:
        result = await asyncio.wait_for(call(), timeout)
    except Exception as exc:
        log.info(LogEvent("peer_unavailable", error=exc))
        return None
    return result if isinstance(result, dict) and "error" not in result else None


async def switch(context: PluginContextProtocol, scope: str, on: bool) -> None:
    """设 ``scope`` 这本账的开关，再告诉聊天：它马上开始或停止为这个会话记节律，告诉不到时开关照样生效。"""

    await run_sync(ledger.switch, ledgers(context), scope, on, time.time())
    log.info(
        LogEvent("switch", scope=scope, enabled=on, operator_user_id=context.principal.user_id)
    )
    notify = context.capabilities.services.get("chat.ledger_switched")
    await ask(None if notify is None else lambda: notify({"scope": scope, "on": on}))
