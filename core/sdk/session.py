"""读操作返回与存储分离的副本。update 在副本上执行事务，成功后发布独立的新副本。每个键串行，取消或失败保留旧状态。"""

from __future__ import annotations

import asyncio
import inspect
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass, field, replace
from typing import Any, TypeVar, cast

from core.sdk.address import PeerId, channel_name, peer_text
from core.shared.lifecycle import AsyncKeyedLockPool

T          = TypeVar("T")
SessionKey = tuple[str, PeerId, PeerId | None]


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
    channel_id : str = field(default_factory=channel_name)

    def is_expired(self) -> bool:
        return time.time() - self.updated_at > self.timeout

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        self.data[key] = value

    def __getitem__(self, key: str) -> Any:
        return self.data[key]

    def __setitem__(self, key: str, value: Any) -> None:
        self.data[key] = value

    def __contains__(self, key: str) -> bool:
        return key in self.data


class SessionManager:
    """每个用户与群组合使用独立的锁。事务回调在副本上工作，成功后发布新状态。"""

    def __init__(self, default_timeout: float = 300.0) -> None:
        self._sessions: dict[SessionKey, Session] = {}
        self._key_lock_pool                       = AsyncKeyedLockPool()
        self.default_timeout                      = default_timeout
        # 正在执行事务回调的任务 → 它独占的键和暂存视图。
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
        key: SessionKey = (
            channel_name(channel_id),
            peer_text(user_id),
            None if group_id is None else peer_text(group_id),
        )
        task   = asyncio.current_task()
        staged = self._transactions.get(task) if task is not None else None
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
            now     = time.time()
            session = Session(
                key[1],
                key[2],
                plugin_name,
                channel_id = key[0],
                data       = deepcopy(initial_data or {}),
                created_at = now,
                updated_at = now,
                timeout    = self.default_timeout if timeout is None else timeout,
            )
            store[key] = session
            return replace(session, data=deepcopy(session.data))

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
            return replace(session, data=deepcopy(session.data))

    async def get(
        self, user_id: PeerId, group_id: PeerId | None, *, channel_id: str | None = None
    ) -> Session | None:
        return await self._read(user_id, group_id, renew=True, channel_id=channel_id)

    async def peek(self, user_id: PeerId, group_id: PeerId | None) -> Session | None:
        return await self._read(user_id, group_id, renew=False)

    async def get_all_sessions(self, plugin_name: str) -> list[Session]:
        """这个插件所有没过期的会话的副本，不续期；插件据此清理已经没有会话的资源。"""

        return [
            replace(session, data=deepcopy(session.data))
            for session in self._sessions.values()
            if session.plugin_name == plugin_name and not session.is_expired()
        ]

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
            working = replace(original, data=deepcopy(original.data))
            staged = {key: working}
            task   = asyncio.current_task()
            assert task is not None
            self._transactions[task] = (key, staged)
            try:
                result = callback(working)
                if inspect.isawaitable(result):
                    result = await result
            finally:
                del self._transactions[task]
            candidate = staged.get(key)
            if candidate is None:
                del store[key]
            else:
                store[key] = replace(candidate, updated_at=time.time())
            return cast(T, result)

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

    async def cleanup_expired(self) -> int:
        removed = 0
        for key in tuple(self._sessions):
            async with self._key_lock_pool.hold(key):
                session = self._sessions.get(key)
                if session is not None and session.is_expired():
                    del self._sessions[key]
                    removed += 1
        return removed
