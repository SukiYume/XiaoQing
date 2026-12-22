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
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.sdk.address import is_group_scope, is_private_scope
from core.sdk.plugin_base import load_json, write_json
from core.shared.log import LogEvent
from core.shared.text import redact

from ..chat_runtime import optional_capability
from ..life.open_loops import OpenLoop
from ..life.self_timeline import SelfEntry
from ..message_parts import render_stored_message
from ..store_base import get_profile_generation
from .memory import OWN_SOURCES, StoredMessage, is_own_reply

log = logging.getLogger(__name__)

RECALL_TIMEOUT   = 1.5
RECORD_TIMEOUT   = 8.0
SEARCH_TIMEOUT   = 2.0
_OUTBOX_FILE     = "memory_outbox.json"
_MAX_PUSHED_KEYS = 600
_MAX_EVENT_CHARS = 2000
# 一次推给统一记忆的笔记操作和事件条数；不能超过 xiaoqing_memory 单次接收的上限，超了整批被拒
_OPS_PER_PUSH    = 40
_EVENTS_PER_PUSH = 400


def capability(context: Any) -> Any:
    return optional_capability(context, "memory")


# ───────────────────────────── 推送队列 ─────────────────────────────


class Outbox:
    """每个会话推送过的消息键和等着推的笔记操作（都按重置代际）；每次改动整份写回，写不成时抛出。"""

    def __init__(self, data_dir: Path) -> None:
        self._root                        = data_dir
        self._path                        = data_dir / _OUTBOX_FILE
        self._lock                        = threading.Lock()
        self._data: dict[str, Any] | None = None

    def _load(self) -> dict[str, Any]:
        if self._data is None:
            self._data = load_json(self._path, {"chats": {}})
        return self._data

    def pending_scopes(self) -> set[str]:
        with self._lock:
            return {
                scope
                for scope, entry in self._load()["chats"].items()
                if entry["ops"] or entry.get("events")
            }

    def _entry(self, chat_id: str, generation: str) -> dict[str, Any]:
        """这个会话这一代的条目（持锁调用）；代际不同或没有时是空的新条目。"""

        entry: dict[str, Any] | None = self._load()["chats"].get(chat_id)
        if entry is None or entry["generation"] != generation:
            return {"generation": generation, "pushed": [], "ops": []}
        return entry

    def pushed(self, chat_id: str, generation: str) -> set[str]:
        with self._lock:
            return set(self._entry(chat_id, generation)["pushed"])

    def queued(self, chat_id: str, generation: str) -> list[dict[str, Any]]:
        """等着推的笔记操作，按记下的先后。"""

        with self._lock:
            return list(self._entry(chat_id, generation)["ops"])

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
                "ops": [*entry["ops"], *ops],
            }
            write_json(self._path, self._load())

    def mark(self, chat_id: str, generation: str, keys: Iterable[str], sent_ops: int) -> None:
        """推成了：记下这些消息键，等着推的操作里前 ``sent_ops`` 条（这次一起推出去的）去掉。"""

        with self._lock:
            if get_profile_generation(self._root, chat_id) != generation:
                return
            entry     = self._entry(chat_id, generation)
            sent_keys = list(keys)
            merged    = list(dict.fromkeys([*entry["pushed"], *sent_keys]))[-_MAX_PUSHED_KEYS:]
            self._load()["chats"][chat_id] = {
                "generation": generation,
                "pushed": merged,
                "events": [row for row in entry.get("events", []) if row["key"] not in sent_keys],
                "ops": entry["ops"][sent_ops:],
            }
            write_json(self._path, self._load())

    def redact(self, chat_id: str, secrets: Sequence[str]) -> None:
        """把这个会话等着推的事件和笔记操作里出现的这些凭据隐去。"""

        with self._lock:
            entry = self._load()["chats"].get(chat_id)
            if entry is None:
                return
            waiting = {key: entry[key] for key in ("ops", "events") if key in entry}
            cleaned = redact(waiting, secrets)
            if cleaned != waiting:
                self._load()["chats"][chat_id] = {**entry, **cleaned}
                write_json(self._path, self._load())

    def forget(self, chat_id: str) -> None:
        """清除该会话的推送进度和待写操作。"""

        with self._lock:
            self._load()["chats"].pop(chat_id, None)
            write_json(self._path, self._load())


_outboxes  : dict[str, Outbox]       = {}
_push_locks: dict[str, asyncio.Lock] = {}


def outbox_for(data_dir: Path) -> Outbox:
    return _outboxes.setdefault(str(Path(data_dir).resolve()), Outbox(Path(data_dir)))


def push_lock(chat_id: str) -> asyncio.Lock:
    """这个会话向统一记忆推送时持有的锁：持有它时没有推送在路上。"""

    return _push_locks.setdefault(chat_id, asyncio.Lock())


def event_key(message: StoredMessage) -> str:
    return f"chat:{message.channel_id}:{message.event_id}"


def message_event(message: StoredMessage, key: str, bot_name: str) -> dict[str, Any] | None:
    text = render_stored_message(message).strip()[:_MAX_EVENT_CHARS]
    if not text:
        return None
    if message.role == "assistant":
        origin                = "self" if message.source_plugin in OWN_SOURCES else "tool"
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
) -> int:
    """把这个会话还没推送的消息、队列里等着推的笔记操作和要一起提交的 ``ops`` 交给记忆插件。

    事件在前、操作在后，操作引用的消息一定已经写入。``ops`` 只推这一次，推不成就丢掉；队列里的操作
    （``push_lasting``）推成才从队列去掉。返回这次交出去的事件和操作条数，没有要推的或服务不可用时是 0。
    """

    data_dir = Path(context.data_dir)
    box      = outbox_for(data_dir)
    async with push_lock(chat_id):
        if capability(context) is None:
            return 0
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
        queued    = box.queued(chat_id, generation)
        remaining = [*queued, *ops]
        handed    = 0
        while remaining or events:
            batch, messages = remaining[:_OPS_PER_PUSH], events[:_EVENTS_PER_PUSH]
            result = await _call(
                context,
                "record",
                {"scope": chat_id, "events": messages, "ops": batch},
                RECORD_TIMEOUT,
            )
            if result is None:
                return handed
            handed += len(batch) + len(messages)
            sent = min(len(queued), len(batch))
            if sent or messages:
                await asyncio.to_thread(box.mark, chat_id, generation, keys[: len(messages)], sent)
            del queued[:sent], remaining[: len(batch)]
            del events[: len(messages)], keys[: len(messages)]
        return handed


async def push_lasting(
    context: Any, state: Any, chat_id: str, *, bot_name: str, ops: Sequence[dict[str, Any]]
) -> None:
    """要一定落进记忆的笔记操作：先记进推送队列，再推一次；这次没推成的，之后每次推送（聊天记录落盘后、
    定时同步时）都带上，直到推成。只给重复提交也是同一个结果的操作用（比如把到期的事记为已问）。

    队列按重置代际记，会话重置后旧会话的操作不再推。
    """

    data_dir = Path(context.data_dir)
    async with push_lock(chat_id):
        generation = await asyncio.to_thread(get_profile_generation, data_dir, chat_id)
        await asyncio.to_thread(outbox_for(data_dir).queue, chat_id, generation, ops)
    await push_pending(context, state, chat_id, bot_name=bot_name)


async def sync_all(context: Any, state: Any, *, bot_name: str) -> int:
    """同步有聊天历史或待办笔记的会话，返回推了东西的会话数。"""

    data_dir = Path(context.data_dir)
    if capability(context) is None:
        return 0
    scopes = await asyncio.to_thread(outbox_for(data_dir).pending_scopes)
    scopes.update(path.stem for path in data_dir.glob("[gu]*.json"))
    pushed = 0
    for chat_id in sorted(scopes):
        if not (is_group_scope(chat_id) or is_private_scope(chat_id)):
            continue
        if await push_pending(context, state, chat_id, bot_name=bot_name):
            pushed += 1
    return pushed


async def forget_pushed(data_dir: Path, chat_id: str) -> None:
    """重置会话：丢掉这个会话推送过的消息键，之后的消息照新的代际重新推。"""

    async with push_lock(chat_id):
        await asyncio.to_thread(outbox_for(data_dir).forget, chat_id)


# ───────────────────────────── 取用 ─────────────────────────────


def _self_entry(raw: Mapping[str, Any]) -> SelfEntry:
    return SelfEntry(
        entry_id    = raw["id"],
        ts          = raw["ts"],
        kind        = raw["kind"],
        text        = raw["text"],
        status      = raw["status"],
        counterpart = raw["counterpart"],
    )


def open_loop(raw: Mapping[str, Any]) -> OpenLoop:
    return OpenLoop(
        loop_id  = raw["id"],
        user_id  = raw["user_id"],
        title    = raw["title"],
        due_at   = raw["due_at"],
        surfaced = raw["surfaced"],
        promise  = raw["promise"],
        scope    = raw["scope"],
    )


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
    # 各块实际用到的笔记：带着这些内容的话发出去之后才给它们记一次使用（``use_op``）。
    note_ids : tuple[str, ...] = ()
    available: bool            = False

    def block(self, name: str) -> str:
        return self.blocks.get(name, "").strip()

    def self_page(self, shown: Iterable[str] = ()) -> str:
        """她的自我页；``shown`` 是网上生活这一轮已经交出细节的条目键。

        自我页一行常概括好几条经历；其中一条的细节这一轮已经给了，这一行就先不放，免得同一件事
        一详一略说两遍。另有依据的行和一句话简介照常保留。
        """

        given = set(shown)
        kept  = [
            line.text for line in self.self_lines if not (line.life_only and line.life_keys & given)
        ]
        return "\n".join([self.self_header, *kept]) if kept else ""


EMPTY_RECALL = Recalled()


def parse_recall(result: Mapping[str, Any] | None) -> Recalled:
    if result is None:
        return EMPTY_RECALL
    due = result.get("due")
    return Recalled(
        blocks       = result["blocks"],
        self_entries = tuple(map(_self_entry, result.get("self_entries", ()))),
        stories      = tuple(map(_self_entry, result.get("stories", ()))),
        self_history = tuple(map(_self_entry, result.get("self_history", ()))),
        due          = (open_loop(due), due["mode"]) if due else None,
        topics       = tuple(
            {
                "topic"   : row["topic"][:12],
                "keywords": [word[:8] for word in row["keywords"]][:3],
            }
            for row in result.get("topics", ())
        ),
        self_header = result.get("self_header", ""),
        self_lines  = tuple(
            SelfLine(row["text"], frozenset(row["life_keys"]), row["life_only"])
            for row in result.get("self_lines", ())
        ),
        note_ids  = tuple(result.get("note_ids", ())),
        available = True,
    )


def use_op(note_ids: Sequence[str]) -> dict[str, Any]:
    """给取用过的笔记记一次使用的笔记操作；带着它们的话确认发出后随 ``push_pending`` 提交。"""

    return {"op": "use", "ids": list(note_ids)}


def _recent_texts(history: Sequence[StoredMessage]) -> tuple[list[str], list[str]]:
    recent = [render_stored_message(message).strip() for message in history[-30:]]
    bot    = [
        render_stored_message(message).strip() for message in history[-12:] if is_own_reply(message)
    ][-6:]
    return [text for text in recent if text], [text for text in bot if text]


async def recall(
    context: Any,
    *,
    purpose: str,
    chat_id: str,
    speaker_id: int | str | None            = None,
    speaker_name: str                       = "",
    others: Sequence[tuple[int | str, str]] = (),
    text: str                               = "",
    history: Sequence[StoredMessage]        = (),
    past_days: float                        = 0.0,
    followup_hours: float                   = 36.0,
    self_limit: int                         = 8,
) -> Recalled:
    recent, bot_recent = _recent_texts(history)
    payload: dict[str, Any] = {
        "purpose"       : purpose,
        "scope"         : chat_id,
        "text"          : text[:600],
        "recent"        : recent,
        "bot_recent"    : bot_recent,
        "past_days"     : past_days,
        "followup_hours": followup_hours,
        "self_limit"    : self_limit,
    }
    if speaker_id:
        payload["speaker"] = {"user_id": speaker_id, "name": speaker_name[:32]}
    if others:
        # 群里这段对话的其他人（用户标识, 名字）：记忆按主账号找他们在这个群的页面，给几行简短的。
        payload["others"] = [{"user_id": user_id, "name": name[:32]} for user_id, name in others]
    return parse_recall(await _call(context, "recall", payload, RECALL_TIMEOUT))


async def search(context: Any, chat_id: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
    result = await _call(context, "search", {**payload, "scope": chat_id}, SEARCH_TIMEOUT)
    return result["items"] if result else []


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
    entries = [_self_entry(item["entry"]) for item in items if "entry" in item]
    loops   = [open_loop(item["loop"]) for item in items if "loop" in item]
    return entries, loops
