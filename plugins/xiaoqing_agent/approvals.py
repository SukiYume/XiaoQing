"""无人值守时的待批准项和免问清单。

定时任务到点时没有人在场（``tasks.Unattended``）：查询照常执行；写入、删除、对外发送、运行参数里的
代码（``execute``）和没声明性质的命令，以及本机代码、本机文件写入、服务器命令和 Codex，都不执行，原样
记成一条待批准项，在这次的结果之后另外发给发起人。他当面回答时执行的是存下来的那一次调用本身（``tools.decide_approval``），不让
模型重写。当面回答有三条路：私聊里说话，由一次只看他这句原话和待批准项的判断读出决定
（``triage.read_answers``），执行模型不参与；``/agent approve|reject <编号>``；Pendo Web 上的按钮。
无人值守的运行批不了自己的待批准项。

- 发给他看的是完整的调用，不截断：一条连同说明放不进一条 QQ 消息（``MAX_MESSAGE_TEXT_LENGTH``）的
  不记、不执行；几条一起时按消息长度分成几条发。每条写明说“以后不用问”时免掉什么。
- 待批准项过了 ``approval_hours`` 小时作废；每人至多 ``MAX_PENDING`` 条，满了新的不再记。
- 免问清单：他同意某条时说以后不用问，这一串定时任务（``Unattended.chain``）之后不再问同样的事。
  写入命令按命令码记，这一串里同一个命令码都直接执行；``execute`` 命令和本机、服务器工具按这一次调用
  本身记（``call_key``），之后只有命令文本、或者工具和参数完全相同的调用直接执行。删除、对外发送和
  没声明性质的命令不提供免问。
- 存在 ``approvals.json``：``pending`` 是待批准项，``exempt`` 是 ``{QQ号: {串: [免问项]}}``，免问项
  是命令码或 ``call_key``。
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
# 无人值守时只记待批准项的工具和给发起人看的说法；读不出它们是读还是写，免问只免完全相同的那一次调用。
HELD_TOOLS = {
    "run_python": "运行 Python 代码",
    "run_shell" : "运行 Shell 命令",
    "write_file": "写本机文件",
    "ssh_run"   : "在服务器上运行命令",
    "codex_run" : "交给 Codex 执行",
}
_EFFECT_WORDS = {
    "write"  : "写入",
    "send"   : "对外发送",
    "delete" : "删除",
    "execute": "运行命令里给的代码或要求",
}


def call_key(name: str, args: dict[str, Any]) -> str:
    """一次调用在免问清单里的写法：工具名、一个空格、参数的规范 JSON（键排序、不留空白）。

    命令是 ``call_key("xiaoqing_command", {"command": 命令文本})``。参数差一点就是另一项；命令码里
    没有空白，两种免问项不会撞上。
    """

    return f"{name} {json.dumps(args, ensure_ascii=False, sort_keys=True, separators=(',', ':'))}"


def runs_unattended(effect: str | None, code: str, command: str, exempt: frozenset[str]) -> bool:
    """无人值守时这条命令能不能直接执行。

    查询能；写入只有命令码 ``code`` 在免问清单里时能；``execute`` 只有这一条命令文本 ``command`` 原样
    免问过时能；删除、对外发送和没声明的不能。
    """

    if effect == "execute":
        return call_key("xiaoqing_command", {"command": command}) in exempt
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
    def exempt_key(self) -> str:
        """他同意时说以后不用问，记进免问清单的那一项；空串表示不能免问，每次都问。

        写入命令是命令码（这一类都免问）；``execute`` 命令和本机、服务器工具是这一次调用（``call_key``，
        完全相同的才免问）；删除、对外发送和没声明的命令是空串。
        """

        if self.name in HELD_TOOLS or self.effect == "execute":
            return call_key(self.name, self.args)
        return self.code if self.effect == "write" else ""

    @property
    def covers(self) -> str:
        """说以后不用问时免掉什么：“这一类写入命令”“完全相同的这一条”，不能免问时为空串。"""

        if not self.exempt_key:
            return ""
        return "这一类写入命令" if self.exempt_key == self.code else "完全相同的这一条"

    @property
    def what(self) -> str:
        """给发起人看的一条：编号、哪一类动作、说以后不用问时免掉什么，和原样的命令或工具参数。

        工具参数每个一行，一个字不省。
        """

        if self.name == "xiaoqing_command":
            label = _EFFECT_WORDS.get(self.effect or "", "没声明性质的命令")
            shown = str(self.args.get("command") or "")
        else:
            label = HELD_TOOLS.get(self.name, self.name)
            shown = "\n".join(
                f"{key}：{value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)}"
                for key, value in self.args.items()
            )
        covers = f"以后不用问：{self.covers}" if self.covers else "每次都问"
        return (
            f"[{self.approval_id}]（{label}；{covers}）" + ("\n" if "\n" in shown else " ") + shown
        )


def _request_header(hours: float) -> str:
    return (
        "下面这些要你点头我才做（回我“好”就照原样做，不要就说一声；也可以发 /agent approve <编号> 或 "
        f"/agent reject <编号>；{hours:g} 小时内有效）："
    )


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


def pending_block(answered: list[str], pending: list[Approval], zone: str) -> str:
    """当面的一轮里交给执行模型：他这句话已经决定了的待批准项的回报，和还在等他的；都没有时为空串。

    决定只按他的原话读出（``triage.read_answers``），执行模型只交代结果、问清楚，不能替他决定。
    """

    sections: list[str] = []
    if answered:
        sections.append(
            "他这一轮的话回答了等他点头的事，已经照他说的办了（下面是回报，交代给他）：\n"
            + "\n\n".join(answered)
        )
    if pending:
        lines = "\n".join(
            f"{item.what} 过期：{datetime.fromtimestamp(item.expires_at, ZoneInfo(zone)):%m-%d %H:%M}"
            for item in pending
        )
        sections.append(
            "还在等他点头的事（定时任务没人在场时记下的）：只有他自己说清楚同意或不要哪一条，或者发 "
            "/agent approve <编号>、/agent reject <编号>，才会照办。你决定不了它们，也不要说已经办了；"
            f"他像是在回答却说不清是哪一条时，问清楚。\n{lines}"
        )
    return "\n\n".join(sections)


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

    async def exemptions(self, owner: int, chain: str) -> frozenset[str]:
        """这个人对这一串定时任务的免问项：命令码和 ``call_key``。"""

        data = await run_locked(self._lock, self.path, self._read)
        return frozenset(data["exempt"].get(str(owner), {}).get(chain, ()))

    async def exempt(self, owner: int, chain: str, key: str) -> None:
        def work(data: dict[str, Any]) -> None:
            chains = data["exempt"].setdefault(str(owner), {})
            keys   = chains.setdefault(chain, [])
            if key not in keys:
                keys.append(key)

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
