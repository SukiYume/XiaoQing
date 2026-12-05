"""Pendo 运行期服务：统一管理 SQLite 连接和 Web 服务的启停。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, cast

from core.interfaces import PluginContextProtocol
from core.log import LogEvent
from core.public_errors import log_public_error

from ..core.types import PendoServices
from ..utils.db_ops import (
    claim_database_singleton,
    detach_database_singleton,
    resolve_database_path,
)

if TYPE_CHECKING:
    from .db import Database

log = logging.getLogger(__name__)


def get_plugin_runtime_state(
    context: PluginContextProtocol, *, create: bool = True
) -> dict[str, Any]:
    """读取或建立这一代插件上下文拥有的 Pendo 状态。"""
    state                   = context.state
    runtime: dict[str, Any] = (
        state.setdefault("pendo_runtime", {}) if create else state.get("pendo_runtime", {})
    )
    return runtime


def get_cached_services(context: PluginContextProtocol) -> PendoServices | None:
    return cast(
        PendoServices | None, get_plugin_runtime_state(context, create=False).get("services")
    )


class _WebBackend(Protocol):
    def is_running(self) -> bool: ...

    def is_managed_running(self) -> bool: ...

    def start(self, db: Database) -> bool: ...

    def stop(self) -> bool: ...


def _load_web_backend() -> _WebBackend:
    from ..web import server as web_server

    return cast(_WebBackend, web_server)


@dataclass(frozen=True, slots=True)
class RuntimeCleanupFailure:
    component: str
    error    : Exception


class PendoRuntimeService:
    """管理 Pendo 启动时获取、关闭时释放的资源。"""

    def __init__(
        self,
        *,
        web_backend_factory: Callable[[], _WebBackend] = _load_web_backend,
    ) -> None:
        self._database: Database | None  = None
        self._database_path: Path | None = None
        self._web_backend_factory        = web_backend_factory

    @property
    def database(self) -> Database | None:
        return self._database

    @property
    def database_path(self) -> Path | None:
        return self._database_path

    def open_database(
        self,
        context: Any,
        database_factory: Callable[[str], Database],
    ) -> Database:
        """打开并登记当前运行实例使用的唯一数据库。"""

        if self._database is not None:
            raise RuntimeError("Pendo runtime database is already initialized")
        db_path  = resolve_database_path(context)
        database = database_factory(str(db_path))
        try:
            self.adopt_database(database, database_path=db_path)
        except BaseException:
            try:
                database.cleanup()
            except Exception as cleanup_exc:
                log_public_error(
                    None,
                    cleanup_exc,
                    component="pendo.runtime.database_candidate_cleanup",
                )
            raise
        return database

    def adopt_database(
        self,
        database: Database,
        *,
        database_path: Path | None = None,
    ) -> None:
        """接管已创建的数据库，供当前运行实例使用。"""

        if self._database is not None and self._database is not database:
            raise RuntimeError("Pendo runtime database is already initialized")
        claim_database_singleton(database)
        self._database      = database
        self._database_path = database_path

    def close_databases(self) -> tuple[RuntimeCleanupFailure, ...]:
        """Detach every owned database first, then close each object exactly once."""

        owned, self._database = self._database, None
        self._database_path                   = None
        singleton                             = detach_database_singleton()
        failures: list[RuntimeCleanupFailure] = []
        seen    : set[int]                    = set()
        for component, database in (
            ("runtime_db", owned),
            ("singleton_db", singleton),
        ):
            if database is None or id(database) in seen:
                continue
            seen.add(id(database))
            try:
                database.cleanup()
            except Exception as exc:
                failures.append(RuntimeCleanupFailure(component, exc))
        return tuple(failures)

    def start_web(self, db: Database) -> bool:
        """Start the Web UI after replacing a server owned by the same process."""

        try:
            web_server = self._web_backend_factory()
            if web_server.is_running():
                stopped = web_server.stop()
                if not stopped and web_server.is_running():
                    log.warning(LogEvent("web.restart_skipped", reason_code="still_running"))
                    return False

            started = web_server.start(db)
            if not started:
                log.warning(LogEvent("web.autostart_failed"))
            return bool(started)
        except Exception as exc:
            log_public_error(None, exc, component="pendo.web.start")
            return False

    def stop_web(self) -> bool:
        try:
            backend = self._web_backend_factory()
            if backend.stop():
                return True
            return not backend.is_managed_running()
        except Exception as exc:
            log_public_error(None, exc, component="pendo.web.stop")
            return False

    async def stop_web_async(self) -> bool:
        return await asyncio.to_thread(self.stop_web)
