"""接上一个真的主动素材账本：临时目录里的 xiaoqing_companion，经真实的 ``CompanionService`` 调用。

聊天的主动开口测试用它取素材、认领、回报结局，来源插件（arxiv_filter、ads_paper、codex、pendo）的测试
用它递素材、撤素材，看账本里收下了什么。
"""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from core.capabilities import COMPANION_METHODS, CompanionService
from core.interfaces import PluginCapabilities
from plugins.xiaoqing_companion import ledger as companion_ledger
from plugins.xiaoqing_companion import main as companion_main
from tests.helpers.settings_snapshot import settings_snapshot


class CompanionHarness:
    """临时目录里的 xiaoqing_companion，和 Core 一样把调用方写进载荷。

    ``on`` 是配置里默认开着的账本范围；账本手里没有别的插件的能力（聊天、Pendo、agent 都当作不在）。
    时间跟着 ``time.time`` 走（测试替换时钟时一起变）。``down`` 为真时
    插件还在、每次调用都抛出异常（超时、出错），和 Core 里账本这次没答上来时一样。
    """

    def __init__(self, root: Path, *on: str) -> None:
        self.down    = False
        self.context = SimpleNamespace(
            data_dir              = Path(root) / "xiaoqing_companion",
            capabilities          = PluginCapabilities(),
            get_settings_snapshot = lambda: settings_snapshot(
                config={"plugins": {"xiaoqing_companion": {"default_on": list(on)}}}
            ),
        )

    def service(self, caller: str = "xiaoqing_chat") -> CompanionService:
        """``caller`` 这个插件拿到的账本能力。"""

        def method(name: str) -> Any:
            async def invoke(payload: dict[str, Any]) -> Any:
                if self.down:
                    raise TimeoutError(f"companion.{name} did not answer")
                return await getattr(companion_main, name)(dict(payload), self.context)

            return invoke

        return CompanionService(caller, {name: method(name) for name in COMPANION_METHODS})

    def switch(self, scope: str, on: bool) -> None:
        """本人开关 ``scope`` 这本账（``/companion on|off``）。"""

        companion_ledger.switch(self.context.data_dir / "ledgers", scope, on, time.time())

    async def offer(
        self, scope: str, title: str, *, source: str = "mail_demo", **fields: Any
    ) -> str:
        """来源插件 ``source`` 往 ``scope`` 的账本里递一条素材（``title`` 兼作去重键），返回编号。"""

        payload = {"scope": scope, "kind": "reply_needed", "title": title, "dedupe_key": title}
        result  = await self.service(source).offer({**payload, **fields})
        return str(result["id"])

    def ledger(self, scope: str) -> dict[str, Any]:
        """这本账现在的样子：收件箱、在途的认领、说过的素材和结局统计。"""

        return companion_ledger.read(self.context.data_dir / "ledgers", scope, time.time())

    def inbox(self, scope: str) -> list[dict[str, Any]]:
        """这本账还没说的素材，按递进来的先后。"""

        return list(self.ledger(scope)["inbox"])


def absent_companion(caller: str) -> CompanionService:
    """声明了 ``companion.offer`` 但 xiaoqing_companion 没装：和 Core 一样，每次调用都抛出异常。"""

    async def unavailable(_payload: dict[str, Any]) -> Any:
        raise RuntimeError("plugin service is unavailable: companion.offer")

    return CompanionService(caller, dict.fromkeys(COMPANION_METHODS, unavailable))
