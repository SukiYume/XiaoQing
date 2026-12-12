"""经 Core 的 ``memory.*`` 服务读写小青的统一记忆（xiaoqing_memory）。

- 写：近期历史里还没推送的消息作为事件推给 ``memory.record``，推过的消息键记在 ``memory_outbox.json``；
  推送失败时留在本地，下一次持久化或定时同步时再推，记忆插件按幂等键去重。要一定落进记忆的笔记操作
  （重复提交也只是同一个结果的，如到期的事记为已问，``push_lasting``）也先记进这份文件，和消息一样推不成
  就留到下一次。
- 读：``memory.recall`` 取这一轮的常驻块，``memory.search`` 查她自己的记录和旧事。

重置会话时长期记忆由 Core 的忘掉一个范围清（见 ``commands.reset_chat_session``），这里只丢掉这个
会话推送过的消息键。能力缺失、插件关闭、超时或出错一律当作没有长期记忆：读取给空结果，
写入留在本地队列里。
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from weakref import WeakValueDictionary

from core.sdk.address import is_group_scope, is_private_scope
from core.shared.atomic_store import AtomicJsonStore
from core.shared.log import LogEvent

from ..chat_runtime import optional_capability
from ..life.open_loops import OpenLoop
from ..life.self_timeline import SelfEntry
from ..message_parts import render_stored_message
from ..store_base import get_profile_generation
from .memory import StoredMessage, is_conversation_reply

log = logging.getLogger(__name__)

RECALL_TIMEOUT   = 1.5
RECORD_TIMEOUT   = 8.0
SEARCH_TIMEOUT   = 2.0
_OUTBOX_FILE     = "memory_outbox.json"
_MAX_PUSHED_KEYS = 600
_MAX_EVENT_CHARS = 2000
# 聊天自己发出的、agent 交回的回复算她自己的话；其他插件以她身份发的消息是工具输出。
_OWN_SOURCES = frozenset({"", "xiaoqing_chat", "xiaoqing_agent"})


def capability(context: Any) -> Any:
    return optional_capability(context, "memory")


# ───────────────────────────── 推送队列 ─────────────────────────────


def _queued_ops(entry: Mapping[str, Any]) -> list[dict[str, Any]]:
    """推送队列里一个会话条目下等着推的笔记操作。"""

    ops = entry.get("ops")
    return [op for op in ops if isinstance(op, dict)] if isinstance(ops, list) else []


class Outbox:
    """每个会话推送过的消息键和等着推的笔记操作（都按重置代际）。

    改动先进内存再整份写回；写不成时记一条警告、留着待落盘，下一次推送（``flush``）再写，等着推的操作
    这期间照样跟着每次推送走。重置（``forget``）写不成时抛出。
    """

    def __init__(self, data_dir: Path) -> None:
        self._root                        = data_dir
        self._store                       = AtomicJsonStore(data_dir / _OUTBOX_FILE)
        self._lock                        = threading.Lock()
        self._data: dict[str, Any] | None = None
        # 内存里有上次没写成的改动
        self._unsaved = False

    def _load(self) -> dict[str, Any]:
        if self._data is None:
            self._data = self._store.read_shared({"chats": {}})
        return self._data

    def _write(self) -> None:
        """整份写回（持锁调用）；写不成时留着待落盘。"""

        try:
            self._store.write(self._load())
        except OSError as exc:
            log.warning(LogEvent("memory.outbox_write_failed", error=exc))
            self._unsaved = True
        else:
            self._unsaved = False

    def flush(self, *, required: bool = False) -> None:
        """上次没写成的改动再写一次。"""

        with self._lock:
            if self._unsaved:
                self._write()
                if self._unsaved and required:
                    raise OSError("pending memory updates are not durable")

    def pending_scopes(self) -> set[str]:
        with self._lock:
            return {
                scope
                for scope, entry in self._load()["chats"].items()
                if _queued_ops(entry) or entry.get("events")
            }

    def _entry(self, chat_id: str, generation: str) -> dict[str, Any]:
        """这个会话这一代的条目（持锁调用）；代际不同或没有时是空的新条目。"""

        entry = self._load()["chats"].get(chat_id)
        if not isinstance(entry, dict) or entry.get("generation") != generation:
            return {"generation": generation, "pushed": [], "ops": []}
        return entry

    def pushed(self, chat_id: str, generation: str) -> set[str]:
        with self._lock:
            return {str(key) for key in self._entry(chat_id, generation).get("pushed") or ()}

    def queued(self, chat_id: str, generation: str) -> list[dict[str, Any]]:
        """等着推的笔记操作，按记下的先后。"""

        with self._lock:
            return _queued_ops(self._entry(chat_id, generation))

    def overflow(self, chat_id: str, generation: str) -> list[dict[str, Any]]:
        """合并后超出近期窗口、等待写入长期记忆的旧消息。"""
        with self._lock:
            return list(self._entry(chat_id, generation).get("events", []))

    def queue(self, chat_id: str, generation: str, ops: Sequence[dict[str, Any]]) -> None:
        """记下要推的笔记操作，推成之前每次推送都带上。"""

        with self._lock:
            if get_profile_generation(self._root, chat_id) != generation:
                return
            entry = self._entry(chat_id, generation)
            self._load()["chats"][chat_id] = {
                **entry,
                "ops": [*_queued_ops(entry), *ops],
                "at" : time.time(),
            }
            self._write()

    def mark(self, chat_id: str, generation: str, keys: Iterable[str], sent_ops: int) -> None:
        """推成了：记下这些消息键，等着推的操作里前 ``sent_ops`` 条（这次一起推出去的）去掉。"""

        with self._lock:
            if get_profile_generation(self._root, chat_id) != generation:
                return
            entry = self._entry(chat_id, generation)
            sent_keys = list(keys)
            merged = list(dict.fromkeys([*entry.get("pushed", []), *sent_keys]))[-_MAX_PUSHED_KEYS:]
            self._load()["chats"][chat_id] = {
                "generation": generation,
                "pushed": merged,
                "events": [row for row in entry.get("events", []) if row["key"] not in sent_keys],
                "ops": _queued_ops(entry)[sent_ops:],
                "at": time.time(),
            }
            self._write()

    def forget(self, chat_id: str) -> None:
        """清除该会话的推送进度和待写操作，同时更新备份。"""

        with self._lock:
            data = self._load()
            data["chats"].pop(chat_id, None)
            self._store.write_with_backup(data)


_outboxes: dict[str, Outbox]                        = {}
_outbox_guard                                       = threading.Lock()
_push_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


def outbox_for(data_dir: Path) -> Outbox:
    key = str(Path(data_dir).resolve())
    with _outbox_guard:
        box = _outboxes.get(key)
        if box is None:
            box = _outboxes[key] = Outbox(Path(data_dir))
        return box


def _push_lock(chat_id: str) -> asyncio.Lock:
    lock = _push_locks.get(chat_id)
    if lock is None:
        lock                 = asyncio.Lock()
        _push_locks[chat_id] = lock
    return lock


def event_key(message: StoredMessage) -> str:
    return f"chat:{message.channel_id}:{message.event_id}"


def message_event(message: StoredMessage, key: str, bot_name: str) -> dict[str, Any] | None:
    text = render_stored_message(message).strip()[:_MAX_EVENT_CHARS]
    if not text:
        return None
    if message.role == "assistant":
        origin                = "self" if message.source_plugin in _OWN_SOURCES else "tool"
        actor: dict[str, Any] = {"role": "assistant", "name": bot_name}
    else:
        origin = "user"
        actor  = {"role": "user", "name": message.name}
        if message.user_id:
            actor["user_id"] = message.user_id
            if message.person_id:
                actor["person_id"] = message.person_id
    refs: dict[str, Any] = {"local_id": message.local_id}
    if message.channel_id:
        refs.update(channel_id=message.channel_id, target_id=message.target_id)
    if message.remote_ids():
        refs["message_ids"] = list(message.remote_ids())
    if message.source_plugin:
        refs["source_plugin"] = message.source_plugin
    return {
        "kind"  : "message",
        "ts"    : float(message.ts),
        "actor" : actor,
        "origin": origin,
        "text"  : text,
        "refs"  : refs,
        "key"   : key,
    }


async def _call(
    context: Any, method: str, payload: dict[str, Any], timeout: float
) -> dict[str, Any] | None:
    service = capability(context)
    if service is None:
        return None
    try:
        result = await asyncio.wait_for(getattr(service, method)(payload), timeout=timeout)
    except Exception as exc:
        log.warning(LogEvent("memory.unavailable", method=method, error=exc))
        return None
    if not isinstance(result, dict) or result.get("error"):
        if isinstance(result, dict):
            log.warning(LogEvent("memory.refused", method=method, reason_code=result.get("error")))
        return None
    return result


async def push_pending(
    context: Any, state: Any, chat_id: str, *, bot_name: str, ops: Sequence[dict[str, Any]] = ()
) -> dict[str, Any] | None:
    """把这个会话还没推送的消息、队列里等着推的笔记操作和要一起提交的 ``ops`` 交给记忆插件。

    事件在前、操作在后，操作引用的消息一定已经写入。``ops`` 只推这一次，推不成就丢掉；队列里的操作
    （``push_lasting``）推成才从队列去掉。推送队列上次没写成的
    改动先再写一次，这次推不成也已经落了盘。
    """

    data_dir = Path(context.data_dir)
    box      = outbox_for(data_dir)
    async with _push_lock(chat_id):
        await asyncio.to_thread(box.flush)
        if capability(context) is None:
            return None
        generation = await asyncio.to_thread(get_profile_generation, data_dir, chat_id)
        history    = await state.memory_store.get_async(chat_id)
        pushed     = box.pushed(chat_id, generation)
        events     = box.overflow(chat_id, generation)
        keys       = [row["key"] for row in events]
        for message in history:
            key = event_key(message)
            if key in pushed:
                continue
            event = message_event(message, key, bot_name)
            if event is not None:
                keys.append(key)
                events.append(event)
        queued = box.queued(chat_id, generation)
        if not events and not queued and not ops:
            return None
        remaining             = [*queued, *ops]
        saved_ids : list[Any] = []
        saved_seqs: list[Any] = []
        rejected  : list[Any] = []
        while remaining or events:
            batch, messages = remaining[:40], events[:400]
            result = await _call(
                context,
                "record",
                {"scope": chat_id, "events": messages, "ops": batch},
                RECORD_TIMEOUT,
            )
            if result is None:
                return None
            ids, seqs = result.get("ids", []), result.get("seqs", [])
            if (
                not isinstance(ids, list)
                or not isinstance(seqs, list)
                or len(ids) > len(batch)
                or len(seqs) > len(messages)
            ):
                return None
            sent = min(len(queued), len(ids))
            if sent or seqs:
                await asyncio.to_thread(box.mark, chat_id, generation, keys[: len(seqs)], sent)
            saved_ids.extend(ids)
            saved_seqs.extend(seqs)
            rejected.extend(result.get("rejected", []))
            if len(ids) < len(batch) or len(seqs) < len(messages):
                return None
            del queued[:sent], remaining[: len(ids)], events[: len(seqs)], keys[: len(seqs)]
        return {"version": 1, "ids": saved_ids, "seqs": saved_seqs, "rejected": rejected}


async def push_lasting(
    context: Any, state: Any, chat_id: str, *, bot_name: str, ops: Sequence[dict[str, Any]]
) -> None:
    """要一定落进记忆的笔记操作：先记进推送队列，再推一次；这次没推成的，之后每次推送（聊天记录落盘后、
    定时同步时）都带上，直到推成。只给重复提交也是同一个结果的操作用（比如把到期的事记为已问）。

    队列按重置代际记，会话重置后旧会话的操作不再推。记进队列时写盘没成的留在内存里照样推，之后的推送
    先把它写下去（``Outbox.flush``）。
    """

    data_dir = Path(context.data_dir)
    async with _push_lock(chat_id):
        generation = await asyncio.to_thread(get_profile_generation, data_dir, chat_id)
        await asyncio.to_thread(outbox_for(data_dir).queue, chat_id, generation, ops)
    if await push_pending(context, state, chat_id, bot_name=bot_name) is None:
        await asyncio.to_thread(outbox_for(data_dir).flush, required=True)


async def sync_all(context: Any, state: Any, *, bot_name: str) -> int:
    """同步有聊天历史或待办笔记的会话，服务离线时先保存待办。"""

    data_dir = Path(context.data_dir)
    box      = outbox_for(data_dir)
    await asyncio.to_thread(box.flush)
    if capability(context) is None:
        return 0
    scopes = await asyncio.to_thread(box.pending_scopes)
    scopes.update(path.stem for path in data_dir.glob("[gu]*.json"))
    scopes.update(path.name.removesuffix(".json.bak") for path in data_dir.glob("[gu]*.json.bak"))
    pushed = 0
    for chat_id in sorted(scopes):
        if not (is_group_scope(chat_id) or is_private_scope(chat_id)):
            continue
        if await push_pending(context, state, chat_id, bot_name=bot_name) is not None:
            pushed += 1
    return pushed


async def forget_pushed(data_dir: Path, chat_id: str) -> None:
    """重置会话：丢掉这个会话推送过的消息键，之后的消息照新的代际重新推。"""

    async with _push_lock(chat_id):
        await asyncio.to_thread(outbox_for(data_dir).forget, chat_id)


# ───────────────────────────── 取用 ─────────────────────────────


def _self_entry(raw: Mapping[str, Any]) -> SelfEntry | None:
    try:
        return SelfEntry(
            entry_id    = str(raw.get("id") or ""),
            ts          = float(raw.get("ts") or 0.0),
            chat_id     = str(raw.get("chat_id") or ""),
            kind        = str(raw.get("kind") or ""),
            text        = str(raw.get("text") or ""),
            expires_at  = float(raw.get("expires_at") or 0.0),
            status      = str(raw.get("status") or "active"),
            source      = str(raw.get("source") or "chat"),
            counterpart = str(raw.get("counterpart") or ""),
            shared      = bool(raw.get("shared")),
        )
    except (TypeError, ValueError):
        return None


def _entries(value: Any) -> tuple[SelfEntry, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(
        entry for item in value if isinstance(item, Mapping) and (entry := _self_entry(item))
    )


def open_loop(raw: Mapping[str, Any]) -> OpenLoop | None:
    try:
        return OpenLoop(
            loop_id    = str(raw.get("id") or ""),
            user_id    = raw.get("user_id") or 0,
            user_name  = str(raw.get("user_name") or ""),
            title      = str(raw.get("title") or ""),
            due_at     = float(raw.get("due_at") or 0.0),
            created_at = float(raw.get("created_at") or 0.0),
            status     = str(raw.get("status") or "open"),
            asked_at   = float(raw.get("asked_at") or 0.0),
            surfaced   = int(raw.get("surfaced") or 0),
            promise    = raw.get("promise") is True,
        )
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class SelfLine:
    """她自我页里的一行，和它引用的网上生活条目在 xiaoqing_life 里的键。"""

    text     : str
    life_keys: frozenset[str] = frozenset()
    # 只引用了网上生活条目（没有她在聊天里说过的话之类的别的依据）。
    life_only: bool = False


@dataclass(frozen=True)
class Recalled:
    """一次取用的结果；记忆不可用时是空的。"""

    blocks      : dict[str, str] = field(default_factory=dict)
    self_entries: tuple[SelfEntry, ...]       = ()
    stories     : tuple[SelfEntry, ...]       = ()
    self_history: tuple[SelfEntry, ...]       = ()
    due         : tuple[OpenLoop, str] | None = None
    # 群里这两三天的话题词（只有词），转交给网上生活当上网的方向。
    topics     : tuple[dict[str, Any], ...] = ()
    self_header: str                        = ""
    self_lines : tuple[SelfLine, ...]       = ()
    available  : bool                       = False

    def block(self, name: str) -> str:
        return str(self.blocks.get(name) or "").strip()

    def self_page(self, shown: Iterable[str] = ()) -> str:
        """她的自我页；``shown`` 是网上生活这一轮已经交出细节的条目键。

        自我页一行常概括好几条经历；其中一条的细节这一轮已经给了，这一行就先不放，免得同一件事
        一详一略说两遍。另有依据的行和一句话简介照常保留。
        """

        if not self.self_lines:
            return self.block("self")
        given = set(shown)
        kept  = [
            line.text for line in self.self_lines if not (line.life_only and line.life_keys & given)
        ]
        return "\n".join([self.self_header, *kept]) if kept else ""


EMPTY_RECALL = Recalled()


def parse_recall(result: Mapping[str, Any] | None) -> Recalled:
    if not isinstance(result, Mapping):
        return EMPTY_RECALL
    blocks_raw = result.get("blocks")
    blocks     = (
        {str(name): str(value or "") for name, value in blocks_raw.items()}
        if isinstance(blocks_raw, Mapping)
        else {}
    )
    due_raw                          = result.get("due")
    due: tuple[OpenLoop, str] | None = None
    if isinstance(due_raw, Mapping) and due_raw.get("mode") in ("ask", "review"):
        loop = open_loop(due_raw)
        if loop is not None and loop.loop_id:
            due = (loop, str(due_raw.get("mode")))
    return Recalled(
        blocks       = blocks,
        self_entries = _entries(result.get("self_entries")),
        stories      = _entries(result.get("stories")),
        self_history = _entries(result.get("self_history")),
        due          = due,
        topics       = _topics(result.get("topics")),
        self_header  = str(result.get("self_header") or ""),
        self_lines   = _self_lines(result.get("self_lines")),
        available    = True,
    )


def _self_lines(value: Any) -> tuple[SelfLine, ...]:
    rows = []
    for row in value if isinstance(value, list) else ():
        if not isinstance(row, Mapping) or not isinstance(row.get("text"), str):
            continue
        keys = row.get("life_keys")
        rows.append(
            SelfLine(
                text      = row["text"],
                life_keys = frozenset(str(key) for key in keys if isinstance(key, str))
                if isinstance(keys, list)
                else frozenset(),
                life_only=row.get("life_only") is True,
            )
        )
    return tuple(rows)


def _topics(value: Any) -> tuple[dict[str, Any], ...]:
    rows = []
    for row in value if isinstance(value, list) else ():
        if not isinstance(row, Mapping) or not isinstance(row.get("topic"), str):
            continue
        words = row.get("keywords")
        rows.append(
            {
                "topic"   : row["topic"][:12],
                "keywords": [w[:8] for w in words if isinstance(w, str)][:3]
                if isinstance(words, list)
                else [],
            }
        )
    return tuple(rows)


def _recent_texts(history: Sequence[StoredMessage]) -> tuple[list[str], list[str]]:
    recent = [render_stored_message(message).strip() for message in history[-30:]]
    bot    = [
        render_stored_message(message).strip()
        for message in history[-12:]
        if is_conversation_reply(message)
    ][-6:]
    return [text for text in recent if text], [text for text in bot if text]


async def recall(
    context: Any,
    *,
    purpose: str,
    chat_id: str,
    speaker_id: int | str | None     = None,
    speaker_name: str                = "",
    text: str                        = "",
    query: str                       = "",
    history: Sequence[StoredMessage] = (),
    past_days: float                 = 0.0,
    followup_hours: float            = 36.0,
    self_limit: int                  = 8,
) -> Recalled:
    recent, bot_recent = _recent_texts(history)
    payload: dict[str, Any] = {
        "purpose"       : purpose,
        "scope"         : chat_id,
        "text"          : text[:600],
        "query"         : query[:300],
        "recent"        : recent,
        "bot_recent"    : bot_recent,
        "past_days"     : past_days,
        "followup_hours": followup_hours,
        "self_limit"    : self_limit,
    }
    if speaker_id:
        payload["speaker"] = {"user_id": speaker_id, "name": speaker_name[:32]}
    return parse_recall(await _call(context, "recall", payload, RECALL_TIMEOUT))


async def search(context: Any, chat_id: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
    result = await _call(context, "search", {**payload, "scope": chat_id}, SEARCH_TIMEOUT)
    items  = result.get("items") if isinstance(result, dict) else None
    return [item for item in items or () if isinstance(item, dict)]


async def self_records(context: Any, chat_id: str) -> tuple[list[SelfEntry], list[OpenLoop]]:
    """抽取任务要对照的已有记录：此会话可见的有效自我记录（含往事）和还没结束的未完话头。"""

    items = await search(
        context,
        chat_id,
        {
            "kinds": ["self.state", "self.plan", "self.promise", "self.story", "person.loop"],
            "limit": 50,
        },
    )
    entries = [
        entry
        for item in items
        if (entry := _self_entry(item.get("entry") or {})) and entry.entry_id
    ]
    loops = [loop for item in items if (loop := open_loop(item.get("loop") or {})) and loop.loop_id]
    return entries, loops
