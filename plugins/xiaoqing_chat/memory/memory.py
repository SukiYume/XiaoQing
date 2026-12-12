"""定义聊天消息记录，并提供按会话持久化的近期记忆存储。"""

from __future__ import annotations

import asyncio
import re
import threading
import time
import uuid
import weakref
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from core.sdk.address import format_owner_id, is_group_scope, parse_scope, peer_text, scoped_owner
from core.sdk.plugin_base import write_json
from core.shared.atomic_store import AtomicJsonStore

from ..message_parts import build_message_parts, message_parts_to_content, normalize_message_parts
from ..store_base import coerce_finite_float, delete_json_artifacts

MAX_CACHED_MESSAGES_PER_CHAT = 200


def _route_parts(scope: str) -> tuple[str, str]:
    try:
        channel, _, target = parse_scope(scope)
        return channel, target
    except ValueError:
        return "", ""


def _local_id_order(local_id: Any) -> tuple[int, int, str]:
    """本地消息编号的排序键：数值部分按数值比较，无编号排在同秒消息的原有位置。"""

    text  = str(local_id or "")
    match = re.search(r"(\d+)$", text)
    if not text:
        return (0, 0, "")
    if match is None:
        return (1, 0, text)
    return (1, int(match.group(1)), text[: match.start()])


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


def _stored_id(value: Any) -> int | str | None:
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return None
    try:
        peer_text(value)
    except ValueError:
        return None
    return value


def _message_ids(values: Any) -> tuple[int | str, ...]:
    """规整成整数消息 ID 元组；不是列表或元组、或不能转成整数的项都丢掉。"""

    if not isinstance(values, (list, tuple)):
        return ()
    ids: list[int | str] = []
    for value in values:
        coerced = _stored_id(value)
        if coerced is not None and coerced not in ids:
            ids.append(coerced)
    return tuple(ids)


def _valid_message_ts(value: Any) -> float:
    """有效的消息时间戳（有限且为正）；其余一律视为未知，返回 0.0。"""

    return coerce_finite_float(value, default=0.0, minimum=0.0)


def active_conversation_suffix(
    history: list[StoredMessage] | tuple[StoredMessage, ...], *, idle_gap_seconds: float
) -> list[StoredMessage]:
    """返回最近一次长空档后的连续会话片段。

    原始 ``MemoryStore`` 不会被裁剪；这里只为即时生成与规划建立短期会话边界，
    因而用户明确追溯旧事时仍可走持久记忆检索。
    """

    items     = list(history)
    threshold = max(0.0, float(idle_gap_seconds or 0.0))
    if len(items) < 2 or threshold <= 0:
        return items
    for index in range(len(items) - 1, 0, -1):
        current_ts  = _valid_message_ts(items[index].ts)
        previous_ts = _valid_message_ts(items[index - 1].ts)
        if current_ts and previous_ts and current_ts - previous_ts > threshold:
            return items[index:]
    return items


def idle_gap_before_turn(
    history: list[StoredMessage] | tuple[StoredMessage, ...],
    *,
    current_local_id: str = "",
    now: float | None     = None,
) -> float:
    """计算本轮消息与上一条消息之间的空档；没有可靠时间时返回零。"""

    items = list(history)
    if not items:
        return 0.0

    local_id = str(current_local_id or "").strip()
    if local_id:
        for index in range(len(items) - 1, -1, -1):
            if items[index].local_id.strip() != local_id:
                continue
            if index == 0:
                return 0.0
            current_ts  = _valid_message_ts(items[index].ts)
            previous_ts = _valid_message_ts(items[index - 1].ts)
            if not current_ts or not previous_ts:
                return 0.0
            return max(0.0, current_ts - previous_ts)

    previous_ts = _valid_message_ts(items[-1].ts)
    current_ts  = _valid_message_ts(time.time() if now is None else now)
    if not current_ts or not previous_ts:
        return 0.0
    return max(0.0, current_ts - previous_ts)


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
    parts                   = normalize_message_parts(message.parts)
    payload: dict[str, Any] = {
        "role" : str(message.role or ""),
        "name" : str(message.name or ""),
        "parts": [dict(part) for part in parts],
        "ts"   : float(message.ts),
    }
    if message.person_id:
        payload["person_id"] = message.person_id
    if message.channel_id:
        payload.update(channel_id=message.channel_id, target_id=message.target_id)
    if message.event_id:
        payload["event_id"] = message.event_id
    if message.user_id is not None:
        payload["user_id"] = message.user_id
    if message.message_id is not None:
        payload["message_id"] = message.message_id
    if message.delivery_key:
        payload["delivery_key"] = message.delivery_key
    if message.extra_message_ids:
        payload["extra_message_ids"] = list(message.extra_message_ids)
    if message.local_id:
        payload["local_id"] = str(message.local_id)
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
        self._sync_lock                                                  = threading.RLock()
        self._load_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = (
            weakref.WeakValueDictionary()
        )
        self._write_locks: dict[str, threading.Lock] = {}
        self._generations: dict[str, int]            = {}
        self._tombstones: set[str]                   = set()
        self._dirty: set[str]                        = set()

    def bind_data_dir(self, data_dir: Path) -> None:
        with self._sync_lock:
            if self._data_dir != data_dir:
                self._messages.clear()
                self._load_locks.clear()
                self._write_locks.clear()
                self._generations.clear()
                self._tombstones.clear()
                self._dirty.clear()
            self._data_dir = data_dir

    @staticmethod
    def _trim_history(history: list[StoredMessage]) -> list[StoredMessage]:
        if len(history) <= MAX_CACHED_MESSAGES_PER_CHAT:
            return history
        return history[-MAX_CACHED_MESSAGES_PER_CHAT:]

    def clear(self, chat_id: str) -> None:
        with self._sync_lock:
            write_lock = self._write_locks.setdefault(chat_id, threading.Lock())
        # 持久化线程会持有同一把锁直至原子提交完成；此处等待可确保删除操作
        # 成为旧数据世代的最后一次 I/O。
        with write_lock:
            with self._sync_lock:
                self._generations[chat_id] = self._generations.get(chat_id, 0) + 1
                self._tombstones.add(chat_id)
                self._messages.pop(chat_id, None)
                self._dirty.discard(chat_id)
                data_dir = self._data_dir
            if data_dir:
                path = data_dir / f"{chat_id}.json"
                delete_json_artifacts(path)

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
        # 没有编号的旧记录保持原有先后（sort 是稳定的）。
        merged.sort(key=history_order_key)
        return cls._trim_history(merged)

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
        media_items: Any             = None,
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
        channel, target = _route_parts(route or chat_id)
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
            local_id          = local_id or "",
            content           = str(content or ""),
            media_items       = media_items,
            parts             = normalize_message_parts(parts),
            ts                = ts if ts is not None else time.time(),
            source_plugin     = source_plugin,
            extra_message_ids = tuple(item for item in remote if item != message_id),
            delivery_key      = delivery_key,
        )
        with self._sync_lock:
            self._tombstones.discard(chat_id)
            self._generations[chat_id] = self._generations.get(chat_id, 0) + 1
            history                    = self._messages.setdefault(chat_id, [])
            history.append(msg)
            self._dirty.add(chat_id)
            if len(history) > MAX_CACHED_MESSAGES_PER_CHAT:
                del history[:-MAX_CACHED_MESSAGES_PER_CHAT]

    def mark_source(self, chat_id: str, local_id: str, source: str) -> None:
        with self._sync_lock:
            history = self._messages[chat_id]
            for index, message in enumerate(history):
                if message.local_id == local_id and message.source_plugin != source:
                    history[index] = replace(message, source_plugin=source)
                    self._dirty.add(chat_id)
                    self._generations[chat_id] = self._generations.get(chat_id, 0) + 1
                    break

    def _cache_state(self, chat_id: str) -> tuple[list[StoredMessage] | None, int, bool]:
        """读取缓存、代际与删除标记，供加载完成后判断结果是否仍然有效。"""

        with self._sync_lock:
            return (
                self._messages.get(chat_id),
                self._generations.get(chat_id, 0),
                chat_id in self._tombstones,
            )

    def _merge_loaded(
        self, chat_id: str, generation: int, loaded: list[StoredMessage] | None
    ) -> list[StoredMessage]:
        """把磁盘加载结果并入缓存；加载期间会话被清空或删除时丢弃旧数据。"""

        with self._sync_lock:
            current = self._messages.get(chat_id, [])
            if self._generations.get(chat_id, 0) == generation and chat_id not in self._tombstones:
                self._messages[chat_id] = self._merge_history(loaded or [], current)
            return self._messages.get(chat_id) or []

    def get(self, chat_id: str) -> list[StoredMessage]:
        cached, generation, tombstoned = self._cache_state(chat_id)
        if tombstoned:
            return []
        if cached is None:
            cached = self._merge_loaded(chat_id, generation, self._load(chat_id))
        return list(cached)

    def _async_load_lock(self, chat_id: str) -> asyncio.Lock:
        with self._sync_lock:
            lock = self._load_locks.get(chat_id)
            if lock is None:
                lock                      = asyncio.Lock()
                self._load_locks[chat_id] = lock
            return lock

    async def get_async(self, chat_id: str) -> list[StoredMessage]:
        async with self._async_load_lock(chat_id):
            cached, generation, tombstoned = self._cache_state(chat_id)
            if tombstoned:
                return []
            if cached is None:
                cached = self._merge_loaded(
                    chat_id, generation, await asyncio.to_thread(self._load, chat_id)
                )
        return list(cached)

    async def get_recent_async(self, chat_id: str, *, max_items: int) -> list[StoredMessage]:
        history = await self.get_async(chat_id)
        if max_items <= 0:
            return []
        return history[-max_items:]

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
                if not data_dir or history is None or chat_id in self._tombstones:
                    return
                snapshot = list(history[-MAX_CACHED_MESSAGES_PER_CHAT:])
            data_dir.mkdir(parents=True, exist_ok=True)
            path    = data_dir / f"{chat_id}.json"
            payload = [_serialize_message(message) for message in snapshot]
            with self._sync_lock:
                if (
                    self._generations.get(chat_id, 0) != generation
                    or chat_id in self._tombstones
                    or self._messages.get(chat_id) is None
                ):
                    return
            write_json(path, payload)
            with self._sync_lock:
                if (
                    self._generations.get(chat_id, 0) == generation
                    and chat_id not in self._tombstones
                    and self._messages.get(chat_id) is not None
                ):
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
        path           = data_dir / f"{chat_id}.json"
        raw: list[Any] = AtomicJsonStore(path).read_shared([])

        out: list[StoredMessage] = []
        for item in raw:
            if not isinstance(item, dict) or not item.get("event_id"):
                continue
            role  = str(item.get("role", ""))
            name  = str(item.get("name", ""))
            parts = normalize_message_parts(item.get("parts"))
            if role == "assistant" and not item.get("source_plugin"):
                continue
            if role and parts:
                out.append(
                    StoredMessage(
                        person_id     = str(item.get("person_id") or ""),
                        channel_id    = str(item.get("channel_id") or ""),
                        target_id     = str(item.get("target_id") or ""),
                        event_id      = item["event_id"],
                        role          = role,
                        name          = name,
                        user_id       = _stored_id(item.get("user_id")),
                        message_id    = _stored_id(item.get("message_id")),
                        local_id      = str(item.get("local_id", "") or ""),
                        parts         = parts,
                        source_plugin = str(item.get("source_plugin", "") or ""),
                        ts=coerce_finite_float(item.get("ts"), default=time.time(), minimum=0.0),
                        extra_message_ids = _message_ids(item.get("extra_message_ids")),
                        delivery_key      = str(item.get("delivery_key") or ""),
                    )
                )
        return out
