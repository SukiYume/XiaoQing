"""发起人和小青的办事会话：同一个人在同一个会话里接着说，就接在同一份消息记录后面。

一个会话是一条系统提示加若干轮：每轮从发起人的一句话开始，到这次任务结束为止，包括模型的调用和
工具的回报。下一句话接在最后一轮后面继续跑，沿用前面的结果和 ID，按保留的服务名加载当前说明。
隔了 ``idle_seconds`` 没说话就开新会话；轮数超过上限时从最早的一轮开始丢。会话的长度由执行时的
上下文压缩管：压缩过的一轮带着进度摘要存进来，接替更早各轮的消息。

``/agent model`` 固定的模型跟着会话走，``/agent undo`` 从最后一轮往前撤，``/agent new`` 清空会话。
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from core.sdk.address import owner_scope, parse_scope
from core.sdk.ai import REASONING_ITEMS
from core.sdk.plugin_base import atomic_write_text
from core.shared import text
from core.shared.atomic_store import keyed_path_lock
from core.shared.lifecycle import to_thread_owned
from core.shared.log import LogEvent

from .tasks import ChatRef, run_locked

log = logging.getLogger(__name__)

_STOPPED_RESULT = "（任务在这一步停下了，没有结果。）"


@dataclass(slots=True)
class Session:
    system    : dict[str, Any] = field(default_factory=dict)
    session_id: str = field(default_factory=lambda: secrets.token_hex(4))
    turns     : list[dict[str, Any]] = field(default_factory=list)
    # 上一轮结束、撤回、固定或恢复模型的时刻，这些都没有时是开会话的时刻。过没过期从这里算，下一轮
    # 带上的近期聊天也从这里起。
    updated_at: float = 0.0
    # 开会话时从统一记忆取的记忆：关于发起人的事，在群里办事时还有这个群大家一起在做的事；
    # 会话内不变，系统提示保持相同。
    memory: str = ""
    # 这个会话固定的模型；空串走 agent 路由。
    model: str = ""
    # 读到（或新开）这份会话时文件的修订号，写回时据此判断这期间会话有没有被换掉或清空。
    revision: int = 0

    def messages(self) -> list[dict[str, Any]]:
        return [self.system, *(message for turn in self.turns for message in turn["messages"])]

    @property
    def plugins(self) -> list[str]:
        """留着的这些轮次里选用或查过的服务。"""

        return list(dict.fromkeys(plugin for turn in self.turns for plugin in turn["plugins"]))

    @property
    def last_task_id(self) -> str:
        return str(self.turns[-1]["task_id"]) if self.turns else ""


def settle_turn(messages: list[dict[str, Any]], reply: str) -> list[dict[str, Any]]:
    """一轮结束时补齐消息结构，下次接着跑时接口能接受。

    中途停下的调用补一条“没有结果”的工具回报；最后不是模型的文字回复时（超时、出错、被停止），
    把实际发给发起人的话补成一条模型回复，下一轮知道上次说到了哪里。加密的推理项只在产生它的
    这一轮里有用，不存进会话。
    """

    settled: list[dict[str, Any]] = []
    pending: list[str]            = []
    for message in messages:
        if message.get("role") != "tool" and pending:
            settled.extend(_stopped_results(pending))
            pending = []
        if message.get("role") == "assistant":
            pending = [call["id"] for call in message.get("tool_calls") or ()]
        elif message.get("role") == "tool":
            pending = [call_id for call_id in pending if call_id != message.get("tool_call_id")]
        settled.append({key: value for key, value in message.items() if key != REASONING_ITEMS})
    settled.extend(_stopped_results(pending))
    last           = settled[-1] if settled else {}
    ended_by_model = last.get("role") == "assistant" and not last.get("tool_calls")
    if reply and not ended_by_model and not _ended_with_final_answer(settled):
        settled.append({"role": "assistant", "content": reply})
    return settled


def _stopped_results(call_ids: list[str]) -> list[dict[str, Any]]:
    return [
        {"role": "tool", "tool_call_id": call_id, "content": _STOPPED_RESULT}
        for call_id in call_ids
    ]


def _ended_with_final_answer(messages: list[dict[str, Any]]) -> bool:
    for message in reversed(messages):
        if message.get("role") == "assistant":
            return any(
                call["function"]["name"] == "final_answer"
                for call in message.get("tool_calls") or ()
            )
    return False


class SessionStore:
    """每个（会话, 发起人）一份文件；读改写持有路径锁，并发结束的任务各自追加一轮。

    文件带修订号，追加、撤回和清空时加一。清空时文件留着，换成一个修订号更大的“已清空”标记：
    清空前就在跑的任务结束时，看得出会话已经从头开始，不会把旧会话写回来。固定模型不加修订号：
    新会话的第一件事还在跑时，文件里没有它的会话，这时固定的模型存成一份没有轮次的会话，
    那件事结束时照样接得上。
    """

    def __init__(self, data_dir: Path) -> None:
        self.root  = data_dir / "sessions"
        self._lock = asyncio.Lock()

    def _path(self, chat: ChatRef) -> Path:
        return self.owner_path(chat.key, owner_scope(chat.owner))

    def owner_path(self, chat_key: str, actor: str) -> Path:
        return self.root / chat_key / f"{actor}.json"

    def _read(self, path: Path) -> tuple[Session | None, int]:
        """返回文件里的会话（没有或已清空为 ``None``）和文件的修订号。

        读不出来（缺失、损坏）就当没有这份会话：它只是对话上下文，丢了从头开始，不像任务记录要隔离保留。
        """

        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None, 0
        except ValueError:
            log.warning(LogEvent("session.unreadable", file=path.name))
            return None, 0
        revision = data.get("revision") if isinstance(data, dict) else None
        revision = revision if type(revision) is int and revision >= 0 else 0
        if isinstance(data, dict) and data.get("cleared") is True:
            return None, revision
        try:
            session = Session(
                system     = dict(data["system"]),
                session_id = str(data["session_id"]),
                turns      = [dict(turn) for turn in data["turns"]],
                updated_at = float(data["updated_at"]),
                memory     = str(data.get("memory") or ""),
                model      = str(data.get("model") or ""),
                revision   = revision,
            )
        except (KeyError, TypeError, ValueError):
            log.warning(LogEvent("session.malformed", file=path.name))
            return None, revision
        return session, revision

    def _active(self, path: Path, idle_seconds: float) -> tuple[Session | None, int]:
        """同 ``_read``，会话只在还能接着用时给出：有轮次或固定了模型，并且没有隔太久。

        ``idle_seconds`` 为 0（会话关闭）时总是 ``None``。
        """

        session, revision = self._read(path)
        if session is None or not (session.turns or session.model):
            return None, revision
        if time.time() - session.updated_at >= idle_seconds:
            return None, revision
        return session, revision

    @staticmethod
    def _write(path: Path, session: Session) -> None:
        atomic_write_text(path, json.dumps(asdict(session), ensure_ascii=False, indent=1) + "\n")

    async def load(self, chat: ChatRef, *, idle_seconds: float) -> Session | None:
        """发起人在这个会话里还在说的那份记录；从没说过、隔太久或会话关闭时为 ``None``。

        只固定了模型、还没办过事的会话也在内，它没有轮次。
        """

        path = self._path(chat)
        session, _ = await run_locked(self._lock, path, lambda: self._active(path, idle_seconds))
        return session

    async def new_session(self, chat: ChatRef) -> Session:
        """这件事开一份新会话，记下此刻文件的修订号。"""

        path = self._path(chat)
        _, revision = await run_locked(self._lock, path, lambda: self._read(path))
        return Session(updated_at=time.time(), revision=revision)

    async def pin_model(self, chat: ChatRef, model: str, *, idle_seconds: float) -> None:
        """给发起人还在说的会话固定模型，空串是取消；没有这样的会话时存一份没有轮次的，下一件事接着用。

        会话的时刻记成现在，过期从这一刻重新算起；上一轮结束到这一刻之间的聊天，下一轮不再当作近期聊天
        带上。
        """

        path = self._path(chat)

        def update() -> None:
            session, revision = self._active(path, idle_seconds)
            if session is None:
                if not model:
                    return
                session = Session(revision=revision)
            session.model      = model
            session.updated_at = time.time()
            self._write(path, session)

        await run_locked(self._lock, path, update)

    async def undo(self, chat: ChatRef, count: int, *, idle_seconds: float) -> tuple[int, int]:
        """撤掉发起人还在说的会话的最后 ``count`` 轮，返回实际撤掉几轮、还剩几轮；没有可撤的是 ``(0, 0)``。

        压缩过的一轮接替了更早各轮的消息：撤掉它以后，留下的轮次要是一条消息都没有，就一并撤掉。
        还剩轮次时，会话的时刻记成现在，撤掉的那几轮在聊天里的往来，下一轮不再当作近期聊天带上。撤空时
        下一件事按新会话开始，会带上最近的聊天和任务记录；固定的模型留着。
        """

        path = self._path(chat)

        def update() -> tuple[int, int]:
            session, revision = self._active(path, idle_seconds)
            if session is None or not session.turns:
                return 0, 0
            kept = session.turns[:-count]
            if not any(turn["messages"] for turn in kept):
                kept = []
            self._write(
                path, replace(session, turns=kept, updated_at=time.time(), revision=revision + 1)
            )
            return len(session.turns) - len(kept), len(kept)

        return await run_locked(self._lock, path, update)

    async def clear(self, chat: ChatRef) -> None:
        """发起人要求从头开始：会话换成“已清空”标记，下一件事开新会话。"""

        path = self._path(chat)

        def wipe() -> None:
            _, revision = self._read(path)
            payload = {"revision": revision + 1, "cleared": True}
            atomic_write_text(path, json.dumps(payload, ensure_ascii=False) + "\n")

        await run_locked(self._lock, path, wipe)

    async def forget(self, chat_key: str) -> None:
        """删掉一个会话里每位发起人的办事会话文件（群里是这个群的每个人，私聊是他本人）。"""

        parse_scope(chat_key)

        def wipe() -> None:
            folder = self.root / chat_key
            if not folder.exists():
                return
            for path in folder.glob("*.json"):
                with keyed_path_lock(path):
                    path.unlink(missing_ok=True)
            folder.rmdir()

        async with self._lock:
            await to_thread_owned(wipe)

    async def append(
        self,
        chat: ChatRef,
        base: Session,
        turn: dict[str, Any],
        *,
        max_turns: int,
        redact: Sequence[str] = (),
        absorbs: bool         = False,
    ) -> None:
        """把这次任务的一轮接到会话后面；``redact`` 是这一轮执行过的带凭据命令的凭据，
        连同前几轮里出现的一起隐去。

        ``absorbs`` 为真时，这一轮带着进度摘要，接替了任务开始时会话里已有各轮的消息：那几轮只留下
        原话、补充、回复和服务名，消息清空；任务开始以后别的任务追加的轮次不动。

        同一会话里另一个任务先结束、已经追加了一轮时，接在它后面。这次任务开始以后会话被清空过，
        或者被别的会话换掉了（比如过期后另一个任务开了新会话并已保存），这一轮不写回：
        新的会话以后来者为准，这件事的结果仍在任务记录里。
        """

        path = self._path(chat)

        def update() -> None:
            current, revision = self._read(path)
            if current is not None and current.session_id == base.session_id:
                previous = current.turns
            elif revision == base.revision:
                previous = base.turns
            else:
                log.info(LogEvent("session.turn_not_saved", file=path.name))
                return
            if absorbs:
                absorbed = {item["task_id"] for item in base.turns}
                previous = [
                    {**item, "messages": []} if item["task_id"] in absorbed else item
                    for item in previous
                ]
            # 固定的模型以文件为准，任务进行中换过的留得住；比 ``base`` 更早的是过期的旧会话，不沿用。
            session = replace(
                base,
                turns=text.redact([*previous, turn][-max_turns:], redact),
                updated_at=time.time(),
                model=current.model if current and current.updated_at >= base.updated_at else "",
                revision=revision + 1,
            )
            self._write(path, session)

        await run_locked(self._lock, path, update)
