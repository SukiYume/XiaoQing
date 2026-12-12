"""QingPet 数据库的组合入口：连接生命周期、迁移前备份和初始化。"""

import logging
import sqlite3
import threading
from pathlib import Path

from core.sdk.address import PeerId, channel_name, format_scope, parse_owner_id, parse_scope
from core.sdk.interfaces import DeliveryTarget
from core.shared.log import LogEvent

from .database_actions import AtomicActionRepositoryMixin
from .database_community import CommunityRepositoryMixin
from .database_identity import IdentityRepositoryMixin
from .database_scheduler import SchedulerRepositoryMixin
from .database_schema import initialize_schema
from .database_support import _DAILY_COIN_LIMIT

log = logging.getLogger(__name__)


class Database(
    IdentityRepositoryMixin,
    CommunityRepositoryMixin,
    AtomicActionRepositoryMixin,
    SchedulerRepositoryMixin,
):
    """QingPet 数据库服务层。

    本类管连接和初始化；表结构在 ``database_schema``，各领域的读写和原子结算在
    组合进来的几个 Repository mixin 里，涉及配额、资产或多张表的变更都在同一个 SQLite 事务里提交。
    """

    def __init__(self, db_path: str) -> None:
        self.db_path                                                     = db_path
        self._local                                                      = threading.local()
        self._connections_lock                                           = threading.Lock()
        self._all_connections: dict[int, tuple[int, sqlite3.Connection]] = {}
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
                # 与身份库共同提交时，SQLite 需要所有参与库使用磁盘回滚日志。
                conn.execute("PRAGMA journal_mode=DELETE")
            except BaseException:
                conn.close()
                raise
            self._local.conn = conn
            with self._connections_lock:
                self._all_connections[id(conn)] = (threading.get_ident(), conn)
        return conn

    def group_key(self, channel: str, group: PeerId) -> int:
        scope = format_scope(channel, "group", group)
        conn  = self._get_connection()
        with conn:
            conn.execute(
                "INSERT OR IGNORE INTO channel_groups(id,scope) SELECT MAX(0,COALESCE(MAX(id),0))+1, ? FROM channel_groups",
                (scope,),
            )
            return int(
                conn.execute("SELECT id FROM channel_groups WHERE scope=?", (scope,)).fetchone()[0]
            )

    def delivery_group(self, key: int) -> DeliveryTarget:
        row = (
            self._get_connection()
            .execute("SELECT scope FROM channel_groups WHERE id=?", (key,))
            .fetchone()
        )
        if row is None:
            raise ValueError("unknown QingPet group")
        channel, kind, group = parse_scope(row[0])
        if kind != "group":
            raise ValueError("QingPet requires a group address")
        return DeliveryTarget(kind, group, channel)

    def group_label(self, key: int) -> str:
        target = self.delivery_group(key)
        return f"{target.channel_id}:{target.target_id}"

    def find_group(self, value: str) -> int | None:
        try:
            channel, group = parse_owner_id(value) if ":" in value else (channel_name(), value)
            scope = format_scope(channel, "group", group)
        except ValueError:
            return None
        row = (
            self._get_connection()
            .execute("SELECT id FROM channel_groups WHERE scope=?", (scope,))
            .fetchone()
        )
        return row[0] if row else None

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
        initialize_schema(self._get_connection(), daily_coin_limit=_DAILY_COIN_LIMIT)
