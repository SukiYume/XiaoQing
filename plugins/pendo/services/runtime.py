"""Pendo 运行期服务：统一管理 SQLite 连接和 Web 服务的启停。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from core.sdk.public_errors import log_public_error
from core.shared.log import LogEvent

from ..utils.db_ops import (
    claim_database_singleton,
    detach_database_singleton,
    resolve_database_path,
)

if TYPE_CHECKING:
    from .db import Database

log = logging.getLogger(__name__)


class PendoRuntimeService:
    """管理 Pendo 启动时获取、关闭时释放的资源。"""

    def open_database(self, context: Any, database_factory: Callable[[str], Database]) -> Database:
        """打开并登记当前运行实例使用的唯一数据库。"""

        database = database_factory(str(resolve_database_path(context)))
        try:
            claim_database_singleton(database)
        except BaseException:
            try:
                database.cleanup()
            except Exception as cleanup_exc:
                log_public_error(
                    None, cleanup_exc, component="pendo.runtime.database_candidate_cleanup"
                )
            raise
        return database

    def close_database(self) -> None:
        """先注销单例，再关闭该数据库。"""

        database = detach_database_singleton()
        if database is not None:
            database.cleanup()

    def start_web(self, db: Database) -> bool:
        """在替换同一进程内已有的 Web 服务之后启动 Web UI。"""

        try:
            from ..web import server as web_server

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
            from ..web import server as web_server

            return web_server.stop() or not web_server.is_managed_running()
        except Exception as exc:
            log_public_error(None, exc, component="pendo.web.stop")
            return False

    async def stop_web_async(self) -> bool:
        return await asyncio.to_thread(self.stop_web)
