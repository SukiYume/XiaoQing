"""无人值守时的待批准项和免问清单。

定时任务到点时没有人在场（``tasks.Unattended``）：查询照常执行；写入、对外发送和没声明性质的命令，
以及本机代码、本机文件写入、服务器命令和 Codex，都不执行，原样记成一条待批准项，在这次的结果之后另外
发给发起人。发起人在私聊里当面回答时，当面的任务用 ``decide_approval`` 工具执行存下来的那一次调用
本身，不让模型重写；无人值守的运行没有这个工具，批不了自己的待批准项。

- 发给他看的是完整的调用，不截断：一条连同说明放不进一条 QQ 消息（``MAX_MESSAGE_TEXT_LENGTH``）的
  不记、不执行；几条一起时按消息长度分成几条发。
- 待批准项过了 ``approval_hours`` 小时作废；每人至多 ``MAX_PENDING`` 条，满了新的不再记。
- 免问清单：发起人对某一串定时任务（``Unattended.chain``）里的某条写入命令说以后不用问，之后这一串里
  同一个命令码直接执行。对外发送、没声明性质的命令和上面那几种工具不提供免问。
- 存在 ``approvals.json``：``pending`` 是待批准项，``exempt`` 是 ``{QQ号: {串: [命令码]}}``。
"""

from __future__ import annotations

import asyncio
import json
import secrets
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from core.atomic_store import AtomicJsonStore
from core.constants import MAX_MESSAGE_TEXT_LENGTH

from .tasks import run_locked

MAX_PENDING = 20
# 无人值守时只记待批准项的工具和给发起人看的说法；读不出它们是读还是写，都不提供免问。
HELD_TOOLS = {
    "run_python": "运行 Python 代码",
    "run_shell" : "运行 Shell 命令",
    "write_file": "写本机文件",
    "ssh_run"   : "在服务器上运行命令",
    "codex_run" : "交给 Codex 执行",
}
_EFFECT_WORDS = {"write": "写入", "send": "对外发送"}


def runs_unattended(effect: str | None, code: str, exempt: frozenset[str]) -> bool:
    """无人值守时这条命令能不能直接执行：查询能；写入只有在免问清单里时能。"""

    return effect == "read" or (effect == "write" and code in exempt)


@dataclass(slots=True)
class Approval:
    """一条待批准项：存下来的那一次调用，发起人同意后原样执行。

    ``name`` 是工具名（命令是 ``xiaoqing_command``，``args`` 为 ``{"command": 命令文本}``）；
    ``code`` 和 ``effect`` 只有命令有。``task_id`` 是记下它的那次运行，排查时据此找执行记录。
    ``request_texts`` 是发起人排这件事时说的原话，执行时交给插件核对。
    """

    approval_id  : str
    owner        : int
    chain        : str
    task_id      : str
    name         : str
    args         : dict[str, Any]
    code         : str
    effect       : str | None
    expires_at   : float
    request_texts: list[str] = field(default_factory=list)

    @property
    def what(self) -> str:
        """给发起人看的：编号、哪一类动作，和原样的命令或工具参数（每个参数一行），一个字不省。"""

        if self.name == "xiaoqing_command":
            label = _EFFECT_WORDS.get(self.effect or "", "没声明读写的命令，按写入算")
            shown = str(self.args.get("command") or "")
        else:
            label = HELD_TOOLS.get(self.name, self.name)
            shown = "\n".join(
                f"{key}：{value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)}"
                for key, value in self.args.items()
            )
        return f"[{self.approval_id}]（{label}）" + ("\n" if "\n" in shown else " ") + shown

    @property
    def exemptable(self) -> bool:
        return self.name == "xiaoqing_command" and self.effect == "write"


def _request_header(hours: float) -> str:
    return f"下面这些要你点头我才做（回我“好”就照原样做，不要就说一声；{hours:g} 小时内有效）："


def fits_one_message(approval: Approval, hours: float) -> bool:
    """这一条连同开头的说明能不能完整放进一条 QQ 消息：放不下的不记，免得他点头的是没看全的东西。"""

    return len(_request_header(hours)) + 1 + len(approval.what) <= MAX_MESSAGE_TEXT_LENGTH


def approval_requests(approvals: list[Approval], hours: float) -> list[str]:
    """在定时任务的结果之后另外发给发起人的消息：每条都以说明开头，按 QQ 消息长度装进几条。"""

    header              = _request_header(hours)
    messages: list[str] = []
    for item in approvals:
        if messages and len(messages[-1]) + 1 + len(item.what) <= MAX_MESSAGE_TEXT_LENGTH:
            messages[-1] += "\n" + item.what
        else:
            messages.append(f"{header}\n{item.what}")
    return messages


def pending_block(approvals: list[Approval], zone: str) -> str:
    """当面的一轮里交给模型：发起人有哪些待批准项，回答了就用 decide_approval。"""

    lines = "\n".join(
        f"{item.what} 过期：{datetime.fromtimestamp(item.expires_at, ZoneInfo(zone)):%m-%d %H:%M}"
        for item in approvals
    )
    return (
        "等发起人点头的事（定时任务没人在场时记下的；他这一轮同意或不要时用 decide_approval，"
        f"同意的照存下来的原样执行，不用重写命令）：\n{lines}"
    )


class ApprovalStore:
    """待批准项和免问清单，整份读写一个文件。"""

    def __init__(self, data_dir: Path) -> None:
        self.path   = data_dir / "approvals.json"
        self._store = AtomicJsonStore(self.path)
        self._lock  = asyncio.Lock()

    def _read(self) -> dict[str, Any]:
        data: Any = self._store.read({})
        pending   = data.get("pending") if isinstance(data, dict) else None
        exempt    = data.get("exempt") if isinstance(data, dict) else None
        return {
            "pending": [item for item in pending or () if isinstance(item, dict)],
            "exempt" : exempt if isinstance(exempt, dict) else {},
        }

    async def _update(self, work: Any) -> Any:
        """在锁里读出整份、交给 ``work`` 改，再整份写回；返回 ``work`` 的返回值。"""

        def locked() -> Any:
            data   = self._read()
            result = work(data)
            self._store.write({"version": 1, **data})
            return result

        return await run_locked(self._lock, self.path, locked)

    async def add(self, approval: Approval, now: float) -> bool:
        """记下一条；这个人还有效的待批准项已经满了时不记，返回 ``False``。"""

        def work(data: dict[str, Any]) -> bool:
            data["pending"] = [item for item in data["pending"] if item["expires_at"] > now]
            mine            = [item for item in data["pending"] if item["owner"] == approval.owner]
            if len(mine) >= MAX_PENDING:
                return False
            data["pending"].append(asdict(approval))
            return True

        return bool(await self._update(work))

    async def pending(self, owner: int, now: float) -> list[Approval]:
        data = await run_locked(self._lock, self.path, self._read)
        return [
            Approval(**item)
            for item in data["pending"]
            if item["owner"] == owner and item["expires_at"] > now
        ]

    async def take(self, owner: int, approval_id: str, now: float) -> Approval | None:
        """取走这个人还有效的一条（取走就不在了，执行至多一次）；没有或过期时为 ``None``。"""

        def work(data: dict[str, Any]) -> Approval | None:
            data["pending"] = [item for item in data["pending"] if item["expires_at"] > now]
            for item in data["pending"]:
                if item["owner"] == owner and item["approval_id"] == approval_id:
                    data["pending"].remove(item)
                    return Approval(**item)
            return None

        taken: Approval | None = await self._update(work)
        return taken

    async def exempt_codes(self, owner: int, chain: str) -> frozenset[str]:
        data = await run_locked(self._lock, self.path, self._read)
        return frozenset(data["exempt"].get(str(owner), {}).get(chain, ()))

    async def exempt(self, owner: int, chain: str, code: str) -> None:
        def work(data: dict[str, Any]) -> None:
            chains = data["exempt"].setdefault(str(owner), {})
            codes  = chains.setdefault(chain, [])
            if code not in codes:
                codes.append(code)

        await self._update(work)

    async def forget_owner(self, owner: int) -> None:
        """忘掉这个人：他的待批准项和免问清单都删掉。"""

        def work(data: dict[str, Any]) -> None:
            data["pending"] = [item for item in data["pending"] if item["owner"] != owner]
            data["exempt"].pop(str(owner), None)

        await self._update(work)

    async def keep_chains(self, owner: int, chains: set[str]) -> None:
        """这个人的定时任务变了以后，去掉已经没有任务的那几串的免问清单。"""

        def work(data: dict[str, Any]) -> None:
            mine = data["exempt"].get(str(owner), {})
            for chain in [name for name in mine if name not in chains]:
                del mine[chain]

        await self._update(work)


def new_approval_id() -> str:
    return secrets.token_hex(3)
