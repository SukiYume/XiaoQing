"""定义聊天消息记录，并提供按会话持久化的近期记忆存储。"""

from __future__ import annotations

import asyncio
import re
import threading
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from core.sdk.address import format_owner_id, is_group_scope, parse_scope, peer_text, scoped_owner
from core.sdk.plugin_base import load_json, write_json
from core.shared.text import redact

from ..message_parts import build_message_parts, message_parts_to_content, normalize_message_parts

MAX_CACHED_MESSAGES_PER_CHAT = 200
# 她自己说的话：聊天生成的回复和办事时交回的回复。其他插件以她的账号发的消息是工具输出。
OWN_SOURCES = frozenset({"xiaoqing_chat", "xiaoqing_agent"})


def _local_id_order(local_id: str) -> tuple[int, int, str]:
    """本地消息编号的排序键：数值部分按数值比较，无编号排在同秒消息的原有位置。"""

    if not local_id:
        return (0, 0, "")
    match = re.search(r"(\d+)$", local_id)
    if match is None:
        return (1, 0, local_id)
    return (1, int(match.group(1)), local_id[: match.start()])


@dataclass(frozen=True)
class StoredMessage:
    role         : str
    name         : str
    ts           : float
    user_id      : int | str | None = None
    message_id   : int | str | None = None
    local_id     : str              = ""
    parts        : tuple[dict[str, Any], ...] = field(default_factory=tuple)
    content      : str = ""
    media_items  : tuple[dict[str, Any], ...] = field(default_factory=tuple)
    source_plugin: str = ""
    # 长回复拆成几条发出时，除 ``message_id``（第一条）外其余各条的消息 ID。
    extra_message_ids: tuple[int | str, ...] = ()
    delivery_key     : str                   = ""

    channel_id: str = ""
    target_id : str = ""
    event_id  : str = field(default_factory=lambda: uuid.uuid4().hex)
    person_id : str = ""

    def from_route(self, route: str) -> bool:
        if not self.channel_id or not route:
            return True
        peer = parse_scope(route)
        return self.channel_id == peer.channel_id and str(self.target_id) == peer.target_id

    def remote_ids(self) -> tuple[int | str, ...]:
        """这条记录对应的全部消息 ID；引用其中任何一条都算引用这条记录。"""

        first = (self.message_id,) if self.message_id is not None else ()
        return first + self.extra_message_ids

    def __post_init__(self) -> None:
        normalized_parts = normalize_message_parts(self.parts)
        if not normalized_parts:
            normalized_parts = build_message_parts(
                str(self.content or ""), _normalize_media_items(self.media_items)
            )
        object.__setattr__(self, "parts", normalized_parts)
        content, media = message_parts_to_content(normalized_parts)
        object.__setattr__(self, "content", content)
        object.__setattr__(self, "media_items", _normalize_media_items(media))
        source = self.source_plugin or ("xiaoqing_chat" if self.role == "assistant" else "")
        object.__setattr__(self, "source_plugin", source.strip().lower())
        object.__setattr__(self, "extra_message_ids", _message_ids(self.extra_message_ids))


def history_order_key(message: StoredMessage) -> tuple[float, tuple[int, int, str]]:
    """聊天存档在热缓存与重载后共用的消息顺序。"""

    return (message.ts, _local_id_order(message.local_id))


def is_conversation_reply(message: StoredMessage) -> bool:
    """按消息来源识别聊天生成器的发言。"""
    return message.role == "assistant" and message.source_plugin == "xiaoqing_chat"


def is_own_reply(message: StoredMessage) -> bool:
    """她自己说的话：聊天时说的和办事时说的都算，口吻、长短和装饰的提醒按这些话算。"""
    return message.role == "assistant" and message.source_plugin in OWN_SOURCES


def _stored_id(value: Any) -> int | str | None:
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return None
    try:
        peer_text(value)
    except ValueError:
        return None
    return value


def _message_ids(values: Any) -> tuple[int | str, ...]:
    """规整成消息 ID 元组（字符串或整数，去重）；不是列表或元组时为空，不是合法通道标识的项丢掉。"""

    if not isinstance(values, (list, tuple)):
        return ()
    ids: list[int | str] = []
    for value in values:
        coerced = _stored_id(value)
        if coerced is not None and coerced not in ids:
            ids.append(coerced)
    return tuple(ids)


def active_conversation_suffix(
    history: list[StoredMessage] | tuple[StoredMessage, ...], *, idle_gap_seconds: float
) -> list[StoredMessage]:
    """返回最近一次长空档后的连续会话片段。

    原始 ``MemoryStore`` 不会被裁剪；这里只为即时生成建立短期会话边界，
    因而用户明确追溯旧事时仍可走持久记忆检索。
    """

    items = list(history)
    if idle_gap_seconds <= 0:
        return items
    for index in range(len(items) - 1, 0, -1):
        current_ts, previous_ts = items[index].ts, items[index - 1].ts
        if current_ts and previous_ts and current_ts - previous_ts > idle_gap_seconds:
            return items[index:]
    return items


def idle_gap_before_turn(
    history: list[StoredMessage] | tuple[StoredMessage, ...],
    *,
    current_local_id: str = "",
) -> float:
    """本轮消息与上一条消息之间的空档（秒）；没有可靠时间时返回零。

    ``history`` 里找不到本轮消息（``current_local_id``）时，本轮按此刻算。
    """

    items = list(history)
    index = len(items)
    if current_local_id:
        index = next(
            (i for i in range(len(items) - 1, -1, -1) if items[i].local_id == current_local_id),
            len(items),
        )
    if index == 0:
        return 0.0
    current_ts  = items[index].ts if index < len(items) else time.time()
    previous_ts = items[index - 1].ts
    return max(0.0, current_ts - previous_ts) if current_ts and previous_ts else 0.0


def _normalize_media_items(values: Any) -> tuple[dict[str, Any], ...]:
    if not isinstance(values, (list, tuple)):
        return ()

    normalized_items: list[dict[str, Any]] = []
    for item in values:
        if not isinstance(item, dict):
            continue
        normalized: dict[str, Any] = {}
        for key, value in item.items():
            field = str(key or "").strip()
            if not field:
                continue
            if isinstance(value, (str, int, float, bool)) or value is None:
                normalized[field] = value
                continue
            if isinstance(value, (list, tuple)):
                normalized[field] = [
                    element
                    for element in value
                    if isinstance(element, (str, int, float, bool)) or element is None
                ]
                continue
            normalized[field] = str(value)
        if normalized:
            normalized_items.append(normalized)
    return tuple(normalized_items)


def _serialize_message(message: StoredMessage) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "role"    : message.role,
        "name"    : message.name,
        "parts"   : [dict(part) for part in message.parts],
        "ts"      : float(message.ts),
        "event_id": message.event_id,
    }
    if message.person_id:
        payload["person_id"] = message.person_id
    if message.channel_id:
        payload.update(channel_id=message.channel_id, target_id=message.target_id)
    if message.user_id is not None:
        payload["user_id"] = message.user_id
    if message.message_id is not None:
        payload["message_id"] = message.message_id
    if message.delivery_key:
        payload["delivery_key"] = message.delivery_key
    if message.extra_message_ids:
        payload["extra_message_ids"] = list(message.extra_message_ids)
    if message.local_id:
        payload["local_id"] = message.local_id
    if message.source_plugin:
        payload["source_plugin"] = message.source_plugin
    return payload


class MemoryStore:
    """会话记忆存储，使用按会话隔离的异步锁保护冷加载。

    注意：所有公开方法都是线程安全的（通过内部快照），
    persist() 是同步 I/O，可以在 asyncio.to_thread 中安全调用。
    """

    def __init__(self, data_dir: Path | None = None) -> None:
        self._data_dir                                 = data_dir
        self._messages: dict[str, list[StoredMessage]] = {}
        # 同步快照锁：仅用于极短的字典读写，不做 I/O
        self._sync_lock                              = threading.RLock()
        self._load_locks: dict[str, asyncio.Lock]    = {}
        self._write_locks: dict[str, threading.Lock] = {}
        self._generations: dict[str, int]            = {}
        self._dirty: set[str]                        = set()

    def bind_data_dir(self, data_dir: Path) -> None:
        with self._sync_lock:
            if self._data_dir != data_dir:
                self._messages.clear()
                self._load_locks.clear()
                self._write_locks.clear()
                self._generations.clear()
                self._dirty.clear()
            self._data_dir = data_dir

    def clear(self, chat_id: str) -> None:
        """先删文件再丢缓存：删文件前读到旧内容的加载，会因代际变了而被丢弃。"""

        with self._sync_lock:
            write_lock = self._write_locks.setdefault(chat_id, threading.Lock())
        # 持久化线程会持有同一把锁直至原子提交完成；此处等待可确保删除操作
        # 成为旧数据世代的最后一次 I/O。
        with write_lock:
            if self._data_dir:
                (self._data_dir / f"{chat_id}.json").unlink(missing_ok=True)
            with self._sync_lock:
                self._generations[chat_id] = self._generations.get(chat_id, 0) + 1
                self._messages.pop(chat_id, None)
                self._dirty.discard(chat_id)

    @staticmethod
    def _message_identity(message: StoredMessage) -> tuple[Any, ...]:
        if message.local_id:
            return ("local", message.local_id)
        if message.message_id is not None:
            return ("remote", message.channel_id, message.target_id, message.message_id)
        return (
            "fallback",
            message.role,
            message.name,
            message.user_id,
            round(message.ts, 6),
            message.content,
        )

    @classmethod
    def _merge_history(
        cls, loaded: list[StoredMessage], current: list[StoredMessage]
    ) -> list[StoredMessage]:
        merged: list[StoredMessage]  = []
        seen  : set[tuple[Any, ...]] = set()
        for message in [*loaded, *current]:
            identity = cls._message_identity(message)
            if identity in seen:
                continue
            seen.add(identity)
            merged.append(message)
        # 通道时间只有秒级精度：同秒消息按编号的数值排序（m8 < m10），
        # 没有编号的消息保持原有先后（sort 是稳定的）。
        merged.sort(key=history_order_key)
        return merged[-MAX_CACHED_MESSAGES_PER_CHAT:]

    def append(
        self,
        chat_id: str,
        *,
        role: str,
        name: str,
        user_id: int | str | None    = None,
        message_id: int | str | None = None,
        local_id: str                = "",
        content: str                 = "",
        parts: Any                   = None,
        ts: float | None             = None,
        source_plugin: str           = "",
        message_ids: Any             = (),
        delivery_key: str            = "",
        route: str                   = "",
    ) -> None:
        """``message_ids`` 是这条记录发出后的全部消息 ID（拆成几条发出时有多个）。"""

        remote = _message_ids(message_ids)
        if message_id is None and remote:
            message_id, remote = remote[0], remote[1:]
        channel, _, target = parse_scope(route or chat_id)
        # 已绑定群成员的消息可能在解绑后才补写。保留收件时的主身份。
        person_id = ""
        if role == "user" and user_id and channel and is_group_scope(chat_id):
            owner = str(scoped_owner(channel, user_id))
            if owner != format_owner_id(channel, user_id):
                person_id = owner
        msg = StoredMessage(
            person_id         = person_id,
            channel_id        = channel,
            target_id         = target,
            role              = role,
            name              = name,
            user_id           = user_id,
            message_id        = message_id,
            local_id          = local_id,
            content           = content,
            parts             = normalize_message_parts(parts),
            ts                = ts if ts is not None else time.time(),
            source_plugin     = source_plugin,
            extra_message_ids = tuple(item for item in remote if item != message_id),
            delivery_key      = delivery_key,
        )
        with self._sync_lock:
            self._generations[chat_id] = self._generations.get(chat_id, 0) + 1
            history                    = self._messages.setdefault(chat_id, [])
            history.append(msg)
            self._dirty.add(chat_id)
            if len(history) > MAX_CACHED_MESSAGES_PER_CHAT:
                del history[:-MAX_CACHED_MESSAGES_PER_CHAT]

    def redact(self, chat_id: str, secrets: Sequence[str]) -> bool:
        """把这个会话已记下的消息里出现的这些凭据隐去，返回有没有改写；之后由调用方落盘。"""

        with self._sync_lock:
            history = self._messages.get(chat_id, [])
            changed = False
            for index, message in enumerate(history):
                parts = redact(message.parts, secrets)
                if parts != message.parts:
                    history[index] = replace(message, parts=parts, content="", media_items=())
                    changed = True
            if changed:
                self._dirty.add(chat_id)
                self._generations[chat_id] = self._generations.get(chat_id, 0) + 1
            return changed

    def mark_source(self, chat_id: str, local_id: str, source: str) -> None:
        with self._sync_lock:
            history = self._messages[chat_id]
            for index, message in enumerate(history):
                if message.local_id == local_id and message.source_plugin != source:
                    history[index] = replace(message, source_plugin=source)
                    self._dirty.add(chat_id)
                    self._generations[chat_id] = self._generations.get(chat_id, 0) + 1
                    break

    def _cache_state(self, chat_id: str) -> tuple[list[StoredMessage] | None, int]:
        """读取缓存和代际，供加载完成后判断结果是否仍然有效。"""

        with self._sync_lock:
            return self._messages.get(chat_id), self._generations.get(chat_id, 0)

    def _merge_loaded(
        self, chat_id: str, generation: int, loaded: list[StoredMessage] | None
    ) -> list[StoredMessage]:
        """把磁盘加载结果并入缓存；加载期间会话被清空或删除时丢弃旧数据。"""

        with self._sync_lock:
            current = self._messages.get(chat_id, [])
            if self._generations.get(chat_id, 0) == generation:
                self._messages[chat_id] = self._merge_history(loaded or [], current)
            return self._messages.get(chat_id) or []

    def get(self, chat_id: str) -> list[StoredMessage]:
        cached, generation = self._cache_state(chat_id)
        if cached is None:
            cached = self._merge_loaded(chat_id, generation, self._load(chat_id))
        return list(cached)

    async def get_async(self, chat_id: str) -> list[StoredMessage]:
        async with self._load_locks.setdefault(chat_id, asyncio.Lock()):
            cached, generation = self._cache_state(chat_id)
            if cached is None:
                cached = self._merge_loaded(
                    chat_id, generation, await asyncio.to_thread(self._load, chat_id)
                )
        return list(cached)

    async def get_recent_async(self, chat_id: str, *, max_items: int) -> list[StoredMessage]:
        return (await self.get_async(chat_id))[-max_items:]

    def persist(self, chat_id: str) -> None:
        """同步持久化方法，可在 asyncio.to_thread() 中安全调用。

        仅短暂持有 _sync_lock 获取快照，然后在持锁外做 I/O。
        """
        with self._sync_lock:
            write_lock = self._write_locks.setdefault(chat_id, threading.Lock())
        with write_lock:
            with self._sync_lock:
                data_dir   = self._data_dir
                history    = self._messages.get(chat_id)
                generation = self._generations.get(chat_id, 0)
                if not data_dir or history is None:
                    return
                snapshot = list(history[-MAX_CACHED_MESSAGES_PER_CHAT:])
            data_dir.mkdir(parents=True, exist_ok=True)
            write_json(
                data_dir / f"{chat_id}.json", [_serialize_message(message) for message in snapshot]
            )
            # 写的过程中又有新消息时留着脏标记，之后的持久化会再写
            with self._sync_lock:
                if self._generations.get(chat_id, 0) == generation:
                    self._dirty.discard(chat_id)

    def persist_all(self) -> None:
        """持久化全部脏会话，供插件关闭时绕过尚未触发的防抖任务。"""
        with self._sync_lock:
            dirty_chat_ids = list(self._dirty)
        for chat_id in dirty_chat_ids:
            self.persist(chat_id)

    def _load(self, chat_id: str) -> list[StoredMessage] | None:
        with self._sync_lock:
            data_dir = self._data_dir
        if not data_dir:
            return None
        path                      = data_dir / f"{chat_id}.json"
        raw: list[dict[str, Any]] = load_json(path, [])

        out: list[StoredMessage] = []
        for item in raw:
            role  = item["role"]
            parts = normalize_message_parts(item["parts"])
            if parts:
                out.append(
                    StoredMessage(
                        person_id         = item.get("person_id", ""),
                        channel_id        = item.get("channel_id", ""),
                        target_id         = item.get("target_id", ""),
                        event_id          = item["event_id"],
                        role              = role,
                        name              = item["name"],
                        user_id           = item.get("user_id"),
                        message_id        = item.get("message_id"),
                        local_id          = item.get("local_id", ""),
                        parts             = parts,
                        source_plugin     = item.get("source_plugin", ""),
                        ts                = item["ts"],
                        extra_message_ids = item.get("extra_message_ids", ()),
                        delivery_key      = item.get("delivery_key", ""),
                    )
                )
        return out
