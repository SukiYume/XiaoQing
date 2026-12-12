"""读操作返回与存储分离的副本。update 在受大小和深度限制的值树上执行事务，成功后发布独立的新副本。每个键串行，取消或失败保留旧状态。"""

from __future__ import annotations

import asyncio
import inspect
import math
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from typing import Any, TypeVar, cast

from core.sdk.address import PeerId, channel_name, peer_text
from core.shared.lifecycle import AsyncKeyedLockPool

T                       = TypeVar("T")
SessionKey              = tuple[str, PeerId, PeerId | None]
_MAX_SESSION_DATA_DEPTH = 64
_MAX_SESSION_DATA_NODES = 100_000


def _clone_session_data(data: dict[str, Any]) -> dict[str, Any]:
    """只复制内建值。追踪已复制对象，保留共享引用并限制循环、深度和节点数。"""
    seen  : dict[int, Any] = {}
    active: set[int]       = set()
    nodes                  = 0

    def clone(value: Any, depth: int) -> Any:
        nonlocal nodes
        nodes += 1
        if nodes > _MAX_SESSION_DATA_NODES or depth > _MAX_SESSION_DATA_DEPTH:
            raise ValueError("session data exceeds the node or nesting limit")
        kind = type(value)
        if value is None or kind in (bool, int, float, str, bytes):
            return value
        if kind not in (dict, list, tuple):
            raise TypeError("session data values must use built-in containers and scalars")
        identity = id(value)
        if identity in active:
            raise ValueError("session data must not contain reference cycles")
        if identity not in seen:
            active.add(identity)
            if kind is dict:
                if any(type(key) is not str for key in value):
                    raise TypeError("session data mapping keys must be strings")
                seen[identity] = {key: clone(item, depth + 1) for key, item in value.items()}
            else:
                seen[identity] = kind(clone(item, depth + 1) for item in value)
            active.remove(identity)
        return seen[identity]

    if type(data) is not dict:
        raise TypeError("session data must be a dict")
    return cast(dict[str, Any], clone(data, 0))


def _nonempty_text(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a string")
    if not value.strip():
        raise ValueError(f"{name} must not be empty")
    return value.strip()


def _normalize_timeout(value: Any) -> float:
    if isinstance(value, bool):
        raise TypeError("session timeout must be a positive finite number")
    try:
        normalized = float(value)
    except (TypeError, ValueError) as exc:
        raise TypeError("session timeout must be a positive finite number") from exc
    if not math.isfinite(normalized) or normalized <= 0:
        raise ValueError("session timeout must be a positive finite number")
    return normalized


@dataclass
class Session:
    user_id    : PeerId
    group_id   : PeerId | None
    plugin_name: str
    session_id : str = field(default_factory=lambda: uuid.uuid4().hex)
    state      : str = "active"
    data       : dict[str, Any] = field(default_factory=dict)
    created_at : float = field(default_factory=time.time)
    updated_at : float = field(default_factory=time.time)
    timeout    : float = 300.0
    version    : int   = 0
    channel_id : str = field(default_factory=channel_name)

    def update(self) -> None:
        self.updated_at = time.time()
        self.version += 1

    def is_expired(self) -> bool:
        return time.time() - self.updated_at > self.timeout

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        self.data[key] = value
        self.update()

    def delete(self, key: str) -> bool:
        if key not in self.data:
            return False
        del self.data[key]
        self.update()
        return True

    def __getitem__(self, key: str) -> Any:
        return self.data[key]

    def __setitem__(self, key: str, value: Any) -> None:
        self.set(key, value)

    def __contains__(self, key: str) -> bool:
        return key in self.data

    def clear(self) -> None:
        self.data.clear()
        self.update()


class SessionManager:
    """每个用户与群组合使用独立的锁。事务回调在副本上工作，成功后发布新状态。"""

    def __init__(self, default_timeout: float = 300.0) -> None:
        self._sessions: dict[SessionKey, Session] = {}
        self._key_lock_pool = AsyncKeyedLockPool(max_keys=4096, max_key_length=1024)
        self.default_timeout = _normalize_timeout(default_timeout)
        self._transactions: dict[
            asyncio.Task[Any], tuple[SessionKey, dict[SessionKey, Session]]
        ] = {}

    @property
    def active_count(self) -> int:
        return len(self._sessions)

    @asynccontextmanager
    async def _view(
        self, user_id: PeerId, group_id: PeerId | None, channel_id: str | None = None
    ) -> AsyncIterator[tuple[SessionKey, dict[SessionKey, Session]]]:
        channel         = channel_name(channel_id)
        user            = peer_text(user_id)
        group           = None if group_id is None else peer_text(group_id)
        key: SessionKey = (channel, user, group)
        task            = asyncio.current_task()
        staged          = self._transactions.get(task) if task is not None else None
        if staged is not None:
            if key != staged[0]:
                raise RuntimeError(
                    "session transaction callback cannot access a different session key"
                )
            yield staged
        else:
            async with self._key_lock_pool.hold(key):
                session = self._sessions.get(key)
                if session is not None and session.is_expired():
                    del self._sessions[key]
                yield key, self._sessions

    async def create(
        self,
        user_id: PeerId,
        group_id: PeerId | None,
        plugin_name: str,
        initial_data: dict[str, Any] | None = None,
        timeout: float | None               = None,
        channel_id: str | None              = None,
    ) -> Session:
        async with self._view(user_id, group_id, channel_id) as (key, store):
            data    = _clone_session_data(initial_data) if initial_data is not None else {}
            now     = time.time()
            session = Session(
                key[1],
                key[2],
                _nonempty_text(plugin_name, "plugin_name"),
                channel_id=channel_name(channel_id),
                data=data,
                created_at=now,
                updated_at=now,
                timeout=self.default_timeout if timeout is None else _normalize_timeout(timeout),
            )
            store[key] = session
            return replace(session, data=_clone_session_data(data))

    async def _read(
        self,
        user_id: PeerId,
        group_id: PeerId | None,
        *,
        renew: bool,
        channel_id: str | None = None,
    ) -> Session | None:
        async with self._view(user_id, group_id, channel_id) as (key, store):
            session = store.get(key)
            if session is None:
                return None
            if renew and store is self._sessions:
                session.updated_at = time.time()
            return replace(session, data=_clone_session_data(session.data))

    async def get(
        self, user_id: PeerId, group_id: PeerId | None, *, channel_id: str | None = None
    ) -> Session | None:
        return await self._read(user_id, group_id, renew=True, channel_id=channel_id)

    async def peek(
        self, user_id: PeerId, group_id: PeerId | None, *, channel_id: str | None = None
    ) -> Session | None:
        return await self._read(user_id, group_id, renew=False, channel_id=channel_id)

    async def update(
        self,
        user_id: PeerId,
        group_id: PeerId | None,
        callback: Callable[[Session], T | Awaitable[T]],
        *,
        channel_id: str | None = None,
    ) -> T | None:
        async with self._view(user_id, group_id, channel_id) as (key, store):
            if store is not self._sessions:
                raise RuntimeError("nested session update for the same key is not allowed")
            original = store.get(key)
            if original is None:
                return None
            working = replace(original, data=_clone_session_data(original.data))
            staged = {key: working}
            task   = asyncio.current_task()
            assert task is not None

            # 父任务掌管提交；子任务即使主动清除自身取消标志，也无法提交已被取消的外层事务。
            async def execute() -> T:
                owner = asyncio.current_task()
                assert owner is not None
                self._transactions[owner] = (key, staged)
                try:
                    result = callback(working)
                    if inspect.isawaitable(result) and not isinstance(result, asyncio.Future):
                        result = await result
                    if isinstance(result, asyncio.Future):
                        result.cancel()
                        await asyncio.gather(result, return_exceptions=True)
                        raise TypeError(
                            "session callback must not return a scheduled Task or Future"
                        )
                    await asyncio.sleep(0)
                    return result
                finally:
                    del self._transactions[owner]

            before = task.cancelling()
            result = await asyncio.create_task(execute())
            if task.cancelling() > before:
                raise asyncio.CancelledError
            candidate = staged.get(key)
            if candidate is None:
                del store[key]
            else:
                if type(candidate.state) is not str:
                    raise TypeError("session state must be a string")
                owner_session = original if candidate is working else candidate
                store[key]    = replace(
                    owner_session,
                    user_id    = key[1],
                    group_id   = key[2],
                    state      = candidate.state,
                    timeout    = _normalize_timeout(candidate.timeout),
                    data       = _clone_session_data(candidate.data),
                    updated_at = time.time(),
                    version    = original.version + 1,
                )
            return result

    async def delete(
        self, user_id: PeerId, group_id: PeerId | None, *, channel_id: str | None = None
    ) -> bool:
        async with self._view(user_id, group_id, channel_id) as (key, store):
            return store.pop(key, None) is not None

    async def exists(
        self, user_id: PeerId, group_id: PeerId | None, *, channel_id: str | None = None
    ) -> bool:
        async with self._view(user_id, group_id, channel_id) as (key, store):
            return key in store

    async def _remove_matching(self, matches: Callable[[Session], bool]) -> int:
        if asyncio.current_task() in self._transactions:
            raise RuntimeError(
                "bulk session operations must run outside a session transaction callback"
            )
        removed = 0
        for key in tuple(self._sessions):
            async with self._key_lock_pool.hold(key):
                session = self._sessions.get(key)
                if session is not None and matches(session):
                    del self._sessions[key]
                    removed += 1
        return removed

    async def cleanup_expired(self) -> int:
        return await self._remove_matching(Session.is_expired)

    async def count(self) -> int:
        return self.active_count

    async def clear_plugin_sessions(self, plugin_name: str) -> int:
        name = _nonempty_text(plugin_name, "plugin_name")
        return await self._remove_matching(lambda session: session.plugin_name == name)

    async def get_all_sessions(self, plugin_name: str | None = None) -> list[Session]:
        name = None if plugin_name is None else _nonempty_text(plugin_name, "plugin_name")
        return [
            replace(s, data=_clone_session_data(s.data))
            for s in self._sessions.values()
            if not s.is_expired() and (name is None or s.plugin_name == name)
        ]
