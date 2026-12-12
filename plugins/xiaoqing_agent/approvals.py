"""定时任务的待确认调用、近期决定和按所有者与任务链隔离的免问清单。"""

from __future__ import annotations

import asyncio
import json
import secrets
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from core.shared.atomic_store import AtomicJsonStore
from core.shared.constants import MAX_MESSAGE_TEXT_LENGTH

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
# 墓碑的几种结局：给读回答的判断看的标注，和交给执行模型的那句结果。
_ENDED_WORDS = {
    "expired" : ("已过期，不会再办", "已经过期作废，这次什么都没执行"),
    "approved": ("已确认", "已确认过，这次没有再次执行"),
    "rejected": ("已经作罢", "之前已经作罢，这次什么都没执行"),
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
    """保存执行所需的原始参数、声明的效果、所属任务链和发起人原话。"""

    approval_id  : str
    owner        : int | str
    chain        : str
    name         : str
    args         : dict[str, Any]
    code         : str
    effect       : str | None
    expires_at   : float
    request_texts: list[str] = field(default_factory=list)
    keep_seconds : float = 0.0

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


@dataclass(frozen=True, slots=True)
class Ended:
    """近期决定只保留所有者、编号、调用键和有效期，供识别重复确认。"""

    owner      : int | str
    approval_id: str
    key        : str
    state      : str
    until      : float

    @property
    def line(self) -> str:
        return f"（{_ENDED_WORDS[self.state][0]}）[{self.approval_id}] {self.key}"

    @property
    def report(self) -> str:
        return (
            f"待批准项 [{self.approval_id}] {_ENDED_WORDS[self.state][1]}。请他重新提出新的要求。"
        )


def _request_header(hours: float) -> str:
    return (
        "下面这些要你点头我才做（回我“好”就照原样做，不要就说一声；也可以发 /agent approve <编号> 或 "
        f"/agent reject <编号>；{hours:g} 小时内有效）："
    )


def fits_one_message(approval: Approval, hours: float) -> bool:
    """这一条连同开头的说明能不能完整放进一条消息：放不下的不记，免得他点头的是没看全的东西。"""

    return len(_request_header(hours)) + 1 + len(approval.what) <= MAX_MESSAGE_TEXT_LENGTH


def approval_requests(approvals: list[Approval], hours: float) -> list[str]:
    """在定时任务的结果之后另外发给发起人的消息：每条都以说明开头，按消息长度装进几条。"""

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

    决定只按他的原话读出（``triage.read_answers``），执行模型只交代结果、问清楚，不能替他决定，也不能
    照聊天记录里待批准项的原文自己再执行一遍。这条规矩只在有待批准项的这几轮给：放进每一轮的做事原则里，
    模型会把插件自己的“输入 yes 确认”这类追问也当成待批准项，他回答了也不去办。
    """

    sections: list[str] = []
    if answered:
        sections.append(
            "他这一轮的话回答了等他点头的事，下面是程序照他的话处理的结果，照实交代给他。这些事只由程序照存下来"
            "的原样执行，你不要照聊天记录或下面的原文自己再执行一遍；结果说过期了或办过了，就照实告诉他，"
            "他还要的话请他重新说要做什么：\n" + "\n\n".join(answered)
        )
    if pending:
        lines = "\n".join(
            f"{item.what} 过期：{datetime.fromtimestamp(item.expires_at, ZoneInfo(zone)):%m-%d %H:%M}"
            for item in pending
        )
        sections.append(
            "还在等他点头的事（定时任务没人在场时记下的）：只有他自己说清楚同意或不要哪一条，或者发 "
            "/agent approve <编号>、/agent reject <编号>，才会照办。你决定不了它们，也不要说已经办了，"
            "更不要照聊天记录里的原文自己去执行；他像是在回答却说不清是哪一条时，问清楚。\n" + lines
        )
    return "\n\n".join(sections)


def _terminal(call: dict[str, Any], state: str, until: float) -> dict[str, Any]:
    return {
        "owner"      : call["owner"],
        "approval_id": call["approval_id"],
        "key"        : call_key(call["name"], call["args"]),
        "state"      : state,
        "until"      : until,
    }


def _settle(data: dict[str, Any], now: float) -> None:
    pending = []
    for call in data["pending"]:
        expires = call["expires_at"]
        if expires > now:
            pending.append(call)
        else:
            data["ended"].append(_terminal(call, "expired", expires + call.get("keep_seconds", 0)))
    data["pending"] = pending
    data["ended"]   = [item for item in data["ended"] if item["until"] > now]


class ApprovalStore:
    """待批准项、墓碑和免问清单，整份读写一个文件。"""

    def __init__(self, data_dir: Path) -> None:
        self.path   = data_dir / "approvals.json"
        self._store = AtomicJsonStore(self.path)
        self._lock  = asyncio.Lock()

    def _read(self) -> dict[str, Any]:
        data: Any = self._store.read({})
        pending   = data.get("pending") if isinstance(data, dict) else None
        ended     = data.get("ended") if isinstance(data, dict) else None
        exempt    = data.get("exempt") if isinstance(data, dict) else None
        # 旧终态嵌有完整调用，读取时收为防重记录；下次原子写同时更新主文件与备份。
        for item in pending or ():
            if isinstance(item, dict):
                item.pop("task_id", None)
        compact = []
        for item in ended or ():
            if not isinstance(item, dict):
                continue
            if "approval" in item:
                item = _terminal(item["approval"], item["state"], item["until"])
            compact.append(item)
        return {
            "pending": [item for item in pending or () if isinstance(item, dict)],
            "ended"  : compact,
            "exempt" : exempt if isinstance(exempt, dict) else {},
        }

    async def _update(self, work: Any) -> Any:
        """在锁里读出整份、交给 ``work`` 改，再整份写回；返回 ``work`` 的返回值。

        备份和主文件写成同一代：这一份是几个人共用的，删掉某人的数据以后，备份里也不能还留着。
        """

        def locked() -> Any:
            data   = self._read()
            result = work(data)
            self._store.write_with_backup({"version": 2, **data})
            return result

        return await run_locked(self._lock, self.path, locked)

    async def add(self, approval: Approval, now: float) -> bool:
        """记下一条；这个人还有效的待批准项已经满了时不记，返回 ``False``。"""

        def work(data: dict[str, Any]) -> bool:
            _settle(data, now)
            mine = [item for item in data["pending"] if item["owner"] == approval.owner]
            if len(mine) >= MAX_PENDING:
                return False
            # 旧消息中的编号在防重期内也归原调用所有；持锁分配以覆盖并发新增。
            used = {
                row["approval_id"]
                for row in (*mine, *data["ended"])
                if row["owner"] == approval.owner
            }
            while approval.approval_id in used:
                approval.approval_id = new_approval_id()
            data["pending"].append(asdict(approval))
            return True

        return bool(await self._update(work))

    async def snapshot(
        self, owner: int | str, now: float
    ) -> tuple[list[Approval], dict[str, Ended]]:
        """从同一次读取中取得此人的有效调用和防重记录。"""
        data = await run_locked(self._lock, self.path, self._read)
        _settle(data, now)
        pending = [Approval(**row) for row in data["pending"] if row["owner"] == owner]
        ended = {row["approval_id"]: Ended(**row) for row in data["ended"] if row["owner"] == owner}
        return pending, ended

    async def pending(self, owner: int | str, now: float) -> list[Approval]:
        pending, _ = await self.snapshot(owner, now)
        return pending

    async def take(
        self, owner: int | str, approval_id: str, now: float, *, approve: bool, always: bool = False
    ) -> Approval | None:
        """取走这个人还有效的一条（取走就不在了，执行至多一次）；没有或过期时为 ``None``。

        取走的留下一块标着同意或作罢的墓碑。
        """

        def work(data: dict[str, Any]) -> Approval | None:
            _settle(data, now)
            for item in data["pending"]:
                if item["owner"] == owner and item["approval_id"] == approval_id:
                    data["pending"].remove(item)
                    approval = Approval(**item)
                    data["ended"].append(
                        _terminal(
                            item, "approved" if approve else "rejected", now + approval.keep_seconds
                        )
                    )
                    if approve and always and approval.exempt_key:
                        chains = data["exempt"].setdefault(str(owner), {})
                        keys   = chains.setdefault(approval.chain, [])
                        if approval.exempt_key not in keys:
                            keys.append(approval.exempt_key)
                    return approval
            return None

        taken: Approval | None = await self._update(work)
        return taken

    async def exemptions(self, owner: int | str, chain: str) -> frozenset[str]:
        """这个人对这一串定时任务的免问项。"""

        data = await run_locked(self._lock, self.path, self._read)
        return frozenset(data["exempt"].get(str(owner), {}).get(chain, ()))

    async def forget_owner(self, owner: int | str) -> None:
        """忘掉这个人：他的待批准项、墓碑和免问清单都删掉。"""

        def work(data: dict[str, Any]) -> None:
            data["pending"] = [item for item in data["pending"] if item["owner"] != owner]
            data["ended"]   = [item for item in data["ended"] if item["owner"] != owner]
            data["exempt"].pop(str(owner), None)

        await self._update(work)

    async def keep_chains(self, owner: int | str, chains: set[str]) -> None:
        """这个人的定时任务变了以后，去掉已经没有任务的那几串的免问清单。

        待批准项和墓碑不按串删：一次性的定时任务跑完这一串就没有了，它记下的几条还要等他回答、
        还要认出他之后对它们的回答。
        """

        def work(data: dict[str, Any]) -> None:
            mine = data["exempt"].get(str(owner), {})
            for chain in [name for name in mine if name not in chains]:
                del mine[chain]

        await self._update(work)


def new_approval_id() -> str:
    return secrets.token_hex(3)
