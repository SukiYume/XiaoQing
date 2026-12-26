"""agent 任务的数据模型、会话身份与按会话持久化的任务记录。"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

from core.sdk.address import channel_name, format_scope, owner_scope, parse_scope, scoped_owner
from core.sdk.ai import without_reasoning_ciphertext
from core.sdk.delivery import merge_delivery_outcomes
from core.sdk.plugin_base import atomic_write_text
from core.shared.atomic_store import keyed_path_lock
from core.shared.lifecycle import to_thread_owned
from core.shared.log import LogEvent
from core.shared.text import redact

from .receipts import HeldReceipt

log = logging.getLogger(__name__)
_T  = TypeVar("_T")

# 每个会话保留的最近任务数。
MAX_RECORDS_PER_CHAT  = 30
_MAX_RECORDED_UPDATES = 10

# needs_user：交付的是要问发起人的问题；blocked：权限、服务或工具不支持；unfinished：还差事项。
TERMINAL_STATUSES = frozenset(
    {"done", "needs_user", "blocked", "unfinished", "failed", "cancelled", "interrupted"}
)


@dataclass(frozen=True, slots=True)
class ChatRef:
    """任务所属的会话与发起人。

    ``key`` 是会话：群聊按群，私聊按用户。同一个群共享工作目录、任务记录和 Codex 会话，
    运行中的任务群里都能查看；``user_id`` 是发起人，只有发起人和 Bot 管理员能停止或补充。
    """

    user_id   : int | str
    group_id  : int | str | None
    channel_id: str = field(default_factory=channel_name)
    owner     : int | str = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "owner", scoped_owner(self.channel_id, self.user_id))

    @property
    def key(self) -> str:
        return (
            format_scope(self.channel_id, "group", self.group_id)
            if self.group_id is not None
            else owner_scope(self.owner)
        )

    @property
    def is_private(self) -> bool:
        return self.group_id is None


@dataclass(frozen=True, slots=True)
class Actor:
    """发出这条请求的人。运行中的任务只有发起人和 Bot 管理员能停止或补充。"""

    user_id: int | str
    admin  : bool = False

    def manages(self, task: AgentTask) -> bool:
        return self.admin or task.chat.owner == self.user_id


@dataclass(frozen=True, slots=True)
class Unattended:
    """定时任务到点时的这一次运行：没有人在场，写入和对外的动作要等发起人点头。

    ``chain`` 是排出这一串的那条定时任务（自己叫醒自己接着做的几次都算它的），免问清单按它记；
    ``depth`` 是这一串里已经叫醒过几次。``words`` 是发起人排这件事时说的原话（旧→新），执行命令时
    交给插件核对；``exempt`` 是发起人对这一串说过不用再问的免问项（写入命令的命令码，``execute`` 命令
    和本机、服务器工具那一次调用的 ``approvals.call_key``）。
    """

    schedule_id : str
    chain       : str
    kind        : str
    task        : str
    scheduled_at: float
    on_time     : bool
    depth       : int
    words       : tuple[str, ...]
    exempt      : frozenset[str] = frozenset()


@dataclass(slots=True)
class Outcome:
    """一次任务交付给发起人的内容。"""

    text  : str
    files : list[str] = field(default_factory=list)
    status: str = "done"


@dataclass(slots=True)
class PartResults:
    """一次交付各部分的发送结果：``message`` 是回复正文，``file:<路径>`` 是随后上传的附件。"""

    expected: int
    results : dict[str, bool | None] = field(default_factory=dict)

    def state(self) -> str | None:
        """任一部分失败为 failed；全部确认为 sent；其余全部到齐时为 unknown；还没到齐为 None。"""

        merged = merge_delivery_outcomes(self.results.values())
        if merged is False:
            return "failed"
        if len(self.results) < self.expected:
            return None
        return "sent" if merged else "unknown"


@dataclass(eq=False)
class AgentTask:
    task_id         : str
    chat            : ChatRef
    request_text    : str
    source          : str
    created_at      : float = field(default_factory=time.time)
    status          : str = "running"
    steps           : int = 0
    activity        : str = "准备中"
    plan            : list[dict[str, str]] = field(default_factory=list)
    finished_at     : float | None   = None
    outcome         : Outcome | None = None
    error           : str            = ""
    runner          : asyncio.Task[None] | None = field(default=None, repr=False)
    inline_waiter   : asyncio.Future[Outcome] | None = field(default=None, repr=False)
    progress_sent   : int   = 0
    last_progress_at: float = 0.0
    # 模型调用工具时顺带说的最近一句话（“我去找找”）：当轮等不到结果、任务转到后台时先把它发给发起人。
    preface: str = ""
    # 发起这条任务的消息附带的引用文字与已下载到本地的图片。
    quoted_text                : str = ""
    image_files                : list[str] = field(default_factory=list)
    image_description_available: bool = False
    sender                     : str  = ""
    # 同一会话里上一轮的任务 ID（这次接在它后面）；分流选定的服务。
    continues: str             = ""
    plugins  : tuple[str, ...] = ()
    # 聊天插件交来的人设卡（一个办事会话里不变）、她最近的近况和这一轮回复的提醒（每轮不同：她最近
    # 反复用的说法，该配表情时还有标记的写法和候选），只用于写回复，不写入任务记录。
    persona    : str = field(default="", repr=False)
    recent_self: str = field(default="", repr=False)
    style_note : str = field(default="", repr=False)
    # 任务开始时发起人是不是 Bot 管理员：决定占哪份名额、提示词怎么写；本机工具另由 Core 每次复核。
    admin: bool = False
    # 定时任务到点时的运行（没有人在场）；当面交代的任务为 None。
    unattended: Unattended | None = None
    # 运行中追加的要求，执行循环在下一步前读走。
    notes       : list[str] = field(default_factory=list)
    note_blocker: Callable[[], str] | None = field(default=None, repr=False)
    # 运行中补充要求时附带的本机图片：执行循环取走补充时一并登记编号。
    note_images: list[str] = field(default_factory=list)
    # 发起人本人在运行中补充过的要求（逐字）：随任务记录保存，便于排查；
    # 交给模型和写进办事会话的补充（含 Bot 管理员和群友的）另记在 ``ToolEnv.user_updates``。
    updates: list[str] = field(default_factory=list)
    # 结果交付：空串还没交付；inline 随当轮回复交给聊天、等它回报；sent 已发出；
    # failed 发送失败；unknown 发出了但没有确认送达；offered 定时任务的结果递进了发起人的账本，
    # 由聊天在合适的时候说；held 定时任务叫醒自己接着做，这一轮不打扰发起人。
    delivery: str = ""
    # 调用命令带回的发送回执，随附件实际发出时结算（见 receipts.py）。
    held_receipts: list[HeldReceipt] = field(default_factory=list, repr=False)
    # 当轮回复里内嵌的图片，等聊天侧回报发没发出去时一起结算。
    inline_files: list[str] = field(default_factory=list, repr=False)
    # 当轮回复各部分的发送结果；正文回报与附件上传先后不定，全部到齐后才汇总成交付状态。
    parts: PartResults = field(default_factory=lambda: PartResults(0), repr=False)
    # 这个会话被忘掉了（Core 的忘掉一个范围）：任务停下以后不再写任务记录、执行记录、办事会话和记忆。
    forgotten: bool = False

    @property
    def elapsed(self) -> float:
        end = self.finished_at if self.finished_at is not None else time.time()
        return max(0.0, end - self.created_at)

    def record(self) -> dict[str, Any]:
        outcome = self.outcome
        return {
            "task_id"     : self.task_id,
            "chat"        : self.chat.key,
            "channel_id"  : self.chat.channel_id,
            "person_id"   : self.chat.owner,
            "user_id"     : self.chat.user_id,
            "group_id"    : self.chat.group_id,
            "sender"      : self.sender,
            "request_text": self.request_text[:500],
            "continues"   : self.continues,
            "updates"     : [text[:500] for text in self.updates[-_MAX_RECORDED_UPDATES:]],
            "source"      : self.source,
            "status"      : self.status,
            "created_at"  : self.created_at,
            "finished_at" : self.finished_at,
            "steps"       : self.steps,
            # 结果原样保存：/agent result 补发的必须和当时要发的完全一样。
            "result"  : outcome.text if outcome is not None else "",
            "files"   : list(outcome.files) if outcome is not None else [],
            "error"   : self.error[:500],
            "delivery": self.delivery,
        }


def new_task_id() -> str:
    return secrets.token_hex(3)


def record_initiator(record: dict[str, Any]) -> str:
    """群聊任务的发起人；私聊只有一个人，不必标出。"""

    if record["group_id"] is None:
        return ""
    name = record["sender"].strip()
    return f"{name}({record['user_id']})" if name else str(record["user_id"])


def describe_record(
    record: dict[str, Any], *, for_model: bool = True, show_paths: bool = False
) -> str:
    """近期任务给模型保留请求、状态和附件；完整路径只给能读写本机文件的执行阶段。历史命令给人看回复和文件名。"""

    status = record["status"]
    if record["delivery"] == "failed":
        status += "（结果没发出去）"
    elif record["delivery"] == "unknown":
        status += "（结果是否送达未确认）"
    request: str = record["request_text"].strip().replace("\n", " ")
    result       = (record["result"] or record["error"]).strip().replace("\n", " ")
    initiator    = record_initiator(record)
    line: str    = f"[{record['task_id']}] {status} · "
    if initiator:
        line += f"{initiator} 发起 · "
    line += request[:120]
    if result and (not for_model or record["status"] != "done"):
        line += f" → {result[: 160 if for_model else 80]}"
    files = record["files"]
    if files:
        shown = files[:5] if show_paths else [Path(item).name for item in files[:5]]
        line += f"（文件: {', '.join(shown)}）"
    return line


async def run_locked(lock: asyncio.Lock, path: Path, work: Callable[[], _T]) -> _T:
    """同一路径的读改写在线程里持有路径锁，等待方被取消也等线程写完。"""

    def locked() -> _T:
        with keyed_path_lock(path):
            return work()

    async with lock:
        return await to_thread_owned(locked)


class TaskStore:
    """按会话保存任务记录；执行记录单独成文件，便于排查一次任务的全过程。"""

    def __init__(self, data_dir: Path) -> None:
        self.root            = data_dir / "tasks"
        self.transcript_root = data_dir / "transcripts"
        self._lock           = asyncio.Lock()

    def _path(self, chat_key: str) -> Path:
        parse_scope(chat_key)
        return self.root / f"{chat_key}.json"

    @staticmethod
    def _read(path: Path) -> list[dict[str, Any]]:
        """读取一份任务记录；文件缺失算新会话。"""

        try:
            records: list[dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))["tasks"]
        except FileNotFoundError:
            return []
        return records

    @staticmethod
    def _write(path: Path, records: list[dict[str, Any]]) -> None:
        running = [row for row in records[:-MAX_RECORDS_PER_CHAT] if row["status"] == "running"]
        payload = {"tasks": [*running, *records[-MAX_RECORDS_PER_CHAT:]]}
        atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")

    def _stale_transcripts(self) -> list[Path]:
        """任务记录和办事会话都不再提到的执行记录。"""

        kept: set[str] = set()
        for path in (*self.root.glob("*.json"), *(self.root.parent / "sessions").rglob("*.json")):
            data = json.loads(path.read_bytes())
            kept.update(str(row["task_id"]) for row in data.get("tasks", data.get("turns", [])))
        return [path for path in self.transcript_root.glob("*.json") if path.stem not in kept]

    async def recent(self, chat_key: str, limit: int) -> list[dict[str, Any]]:
        path    = self._path(chat_key)
        records = await run_locked(self._lock, path, lambda: self._read(path))
        return records[-limit:]

    async def save(self, task: AgentTask) -> None:
        path   = self._path(task.chat.key)
        record = task.record()

        def update() -> None:
            records = [item for item in self._read(path) if item["task_id"] != task.task_id]
            records.append(record)
            self._write(path, records)
            if len(records) > MAX_RECORDS_PER_CHAT:
                try:
                    for stale in self._stale_transcripts():
                        stale.unlink(missing_ok=True)
                except (OSError, ValueError, KeyError) as exc:
                    log.warning(LogEvent("task.cleanup.deferred", error=exc))

        await run_locked(self._lock, path, update)

    async def update_delivery(self, chat_key: str, task_id: str, delivery: str) -> None:
        """改写一条已结束任务的交付状态（补发、当轮回复的回执）。"""

        path = self._path(chat_key)

        def update() -> None:
            records = self._read(path)
            for record in records:
                if record["task_id"] == task_id:
                    record["delivery"] = delivery
            self._write(path, records)

        await run_locked(self._lock, path, update)

    async def redact(self, chat_key: str, secrets: Collection[str]) -> None:
        """把这个会话已存的任务记录和它们的执行记录里出现的这些凭据隐去：他可能在更早的一轮里就说过。"""

        path = self._path(chat_key)

        def update() -> None:
            records = self._read(path)
            hidden  = redact(records, secrets)
            if hidden != records:
                self._write(path, hidden)
            for record in records:
                transcript = self.transcript_root / f"{record['task_id']}.json"
                try:
                    saved = json.loads(transcript.read_text(encoding="utf-8"))
                except FileNotFoundError:
                    continue
                cleaned = redact(saved, secrets)
                if cleaned != saved:
                    text = json.dumps(cleaned, ensure_ascii=False, indent=1) + "\n"
                    atomic_write_text(transcript, text)

        await run_locked(self._lock, path, update)

    async def mark_interrupted(self) -> int:
        """进程重启后，上一代没有收尾的任务一律记为中断。"""

        def sweep() -> int:
            if not self.root.is_dir():
                return 0
            changed = 0
            for path in sorted(self.root.glob("*.json")):
                with keyed_path_lock(path):
                    records = self._read(path)
                    dirty   = False
                    for record in records:
                        if record["status"] not in TERMINAL_STATUSES:
                            record["status"] = "interrupted"
                            record["error"]  = "进程重启时任务尚未完成"
                            dirty            = True
                            changed += 1
                    if dirty:
                        self._write(path, records)
            return changed

        async with self._lock:
            return await to_thread_owned(sweep)

    async def forget(self, chat_key: str) -> None:
        """删掉一个会话的任务记录和这个会话里每个任务的执行记录。"""

        path = self._path(chat_key)

        def wipe() -> None:
            path.unlink(missing_ok=True)
            for transcript in self.transcript_root.glob("*.json"):
                try:
                    chat = json.loads(transcript.read_text(encoding="utf-8"))["task"]["chat"]
                except (OSError, ValueError, KeyError, TypeError):
                    # 刚被保存时的修剪删掉，或者读坏了：读坏的不知道属于谁，留着。
                    continue
                if chat == chat_key:
                    transcript.unlink(missing_ok=True)

        await run_locked(self._lock, path, wipe)

    async def save_transcript(self, task: AgentTask, messages: list[dict[str, Any]]) -> None:
        payload = {"task": task.record(), "messages": without_reasoning_ciphertext(messages)}
        path    = self.transcript_root / f"{task.task_id}.json"
        text = json.dumps(payload, ensure_ascii=False, indent=1) + "\n"
        await asyncio.to_thread(atomic_write_text, path, text)
