"""QingPet 数据库的组合入口：连接生命周期、迁移前备份和初始化。"""

import logging
import sqlite3
import threading
import uuid
from contextlib import closing
from pathlib import Path

from core.log import LogEvent

from .database_actions import AtomicActionRepositoryMixin
from .database_community import CommunityRepositoryMixin
from .database_identity import IdentityRepositoryMixin
from .database_scheduler import SchedulerRepositoryMixin
from .database_schema import CURRENT_SCHEMA_VERSION, initialize_schema
from .database_support import _DAILY_COIN_LIMIT

log = logging.getLogger(__name__)


class Database(
    IdentityRepositoryMixin,
    CommunityRepositoryMixin,
    AtomicActionRepositoryMixin,
    SchedulerRepositoryMixin,
):
    """QingPet 数据库服务层。

    本类管连接、迁移前备份和初始化；表结构在 ``database_schema``，各领域的读写和原子结算在
    组合进来的几个 Repository mixin 里，涉及配额、资产或多张表的变更都在同一个 SQLite 事务里提交。
    """

    def __init__(self, db_path: str) -> None:
        self.db_path                                                     = db_path
        self._local                                                      = threading.local()
        self._connections_lock                                           = threading.Lock()
        self._all_connections: dict[int, tuple[int, sqlite3.Connection]] = {}
        path                                                             = Path(db_path)
        if path.exists() and path.stat().st_size > 0:
            # 备份与实际 schema 升级绑定：每次从某个旧版本迁移前都保存该版本的快照，
            # 普通启动（已是当前版本）不做无意义的备份。
            with closing(sqlite3.connect(path)) as probe:
                stored_version = int(probe.execute("PRAGMA user_version").fetchone()[0])
            if stored_version > CURRENT_SCHEMA_VERSION:
                raise ValueError(
                    f"宠物数据库版本 {stored_version} 高于支持版本 {CURRENT_SCHEMA_VERSION}"
                )
            backup = path.with_suffix(path.suffix + f".pre-migration-v{stored_version}.bak")
            if stored_version < CURRENT_SCHEMA_VERSION and not backup.exists():
                # SQLite 在线备份同时读取已提交的 WAL，发布前先完成一致快照。
                temporary = backup.with_suffix(backup.suffix + f".{uuid.uuid4().hex}.tmp")
                try:
                    with (
                        closing(sqlite3.connect(path)) as source,
                        closing(sqlite3.connect(temporary)) as target,
                    ):
                        source.backup(target)
                    temporary.replace(backup)
                finally:
                    temporary.unlink(missing_ok=True)
        try:
            self._init_database()
        except BaseException:
            self.cleanup()
            raise

    def _get_connection(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            # 查询与事务不跨线程共享；关闭时由生命周期线程统一处理登记连接。
            conn = sqlite3.connect(self.db_path, check_same_thread=False)
            try:
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA foreign_keys=ON")
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
            except BaseException:
                conn.close()
                raise
            self._local.conn = conn
            with self._connections_lock:
                self._all_connections[id(conn)] = (threading.get_ident(), conn)
        return conn

    def cleanup(self) -> None:
        with self._connections_lock:
            connections = list(self._all_connections.values())
            self._all_connections.clear()

        failures: list[sqlite3.Error] = []
        for thread_id, conn in connections:
            try:
                conn.close()
            except sqlite3.Error as exc:
                log.error(LogEvent("connection.close_failed", thread_id=thread_id, error=exc))
                failures.append(exc)
        if hasattr(self._local, "conn"):
            self._local.conn = None
        if failures:
            raise RuntimeError(
                f"Failed to close {len(failures)} QingPet SQLite connection(s)"
            ) from failures[0]

    # ──────────────────── 初始化 ────────────────────

    def _init_database(self) -> None:
        """创建目录，并让 schema 模块在同一连接和事务中完成初始化。"""

        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        initialize_schema(
            self._get_connection(),
            daily_coin_limit=_DAILY_COIN_LIMIT,
        )
