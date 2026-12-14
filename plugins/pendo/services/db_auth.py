"""Pendo 数据在账号绑定时的归并，以及 Widget Token 的 SQLite 仓储。"""

from __future__ import annotations

import sqlite3
import time
from contextlib import AbstractContextManager
from pathlib import Path
from typing import TYPE_CHECKING

from core.sdk.interfaces import OwnerMigration

from ..utils.time_utils import utc_now_iso

if TYPE_CHECKING:
    from .db import Database


def _merge_periods(conn: sqlite3.Connection, db: Database, alias: str, primary: str) -> None:
    # 投递键包含账号。活跃租约仍有可能发送，等待回执后再变更归属。
    now = utc_now_iso()
    if conn.execute(
        """SELECT 1 FROM pendo.reminder_logs r JOIN pendo.items i ON r.item_id=i.id
           WHERE i.owner_id=? AND r.claim_token IS NOT NULL AND r.claim_expires_at > ? LIMIT 1""",
        (alias, now),
    ).fetchone():
        raise ValueError("Pendo 正在发送提醒，请稍后再试。")
    rows = conn.execute(
        """SELECT a.task_name, a.period_key, a.state, b.state,
                  a.claim_expires_at, b.claim_expires_at
           FROM pendo.scheduled_delivery_outbox a
           LEFT JOIN pendo.scheduled_delivery_outbox b
             ON b.owner_id=? AND a.task_name=b.task_name AND a.period_key=b.period_key
           WHERE a.owner_id=?""",
        (primary, alias),
    ).fetchall()
    for task, period, state, current, lease, other_lease in rows:
        if (state == "leased" and lease and lease > now) or (
            current == "leased" and other_lease and other_lease > now
        ):
            raise ValueError("Pendo 正在发送周期任务，请稍后再试。")
        # 任一端已送达就保留送达记录。其他冲突沿用主账号的重试进度。
        if current:
            keep_alias = state == "sent" and current != "sent"
            conn.execute(
                "DELETE FROM pendo.scheduled_delivery_outbox WHERE owner_id=? AND task_name=? AND period_key=?",
                (primary if keep_alias else alias, task, period),
            )
            if not keep_alias:
                continue
        conn.execute(
            """UPDATE pendo.scheduled_delivery_outbox SET owner_id=?, delivery_key=?
               WHERE owner_id=? AND task_name=? AND period_key=?""",
            (primary, db.scheduled_delivery_key(task, primary, period), alias, task, period),
        )


def migrate_database(migration: OwnerMigration, db: Database) -> int:
    conn, alias, primary = migration.conn, migration.alias, migration.primary
    migration.attach("pendo", Path(db.db_path))
    credentials = (
        "widget_token_registry",
        "calendar_subscriptions",
    )
    counts = (
        ("items", "owner_id"),
        ("event_collections", "owner_id"),
        ("user_settings", "user_id"),
        ("operation_logs", "user_id"),
        ("transfer_logs", "owner_id"),
        ("imported_bundles", "owner_id"),
        ("scheduled_delivery_outbox", "owner_id"),
        *((table, "owner_id") for table in credentials),
    )
    count = sum(
        int(
            conn.execute(
                f"SELECT count(*) FROM pendo.{table} WHERE {column}=?", (alias,)
            ).fetchone()[0]
        )
        for table, column in counts
    )
    if count and not migration.merge:
        return count
    if migration.merge:
        _merge_periods(conn, db, alias, primary)
        for table, column in (
            ("items", "owner_id"),
            ("event_collections", "owner_id"),
            ("transfer_logs", "owner_id"),
            ("operation_logs", "user_id"),
        ):
            conn.execute(f"UPDATE pendo.{table} SET {column}=? WHERE {column}=?", (primary, alias))
        for table, column in (
            ("user_settings", "user_id"),
            ("imported_bundles", "owner_id"),
        ):
            conn.execute(
                f"UPDATE OR IGNORE pendo.{table} SET {column}=? WHERE {column}=?", (primary, alias)
            )
            conn.execute(f"DELETE FROM pendo.{table} WHERE {column}=?", (alias,))
    # 副账号绑定前发出去的凭据不能读到主账号的数据；换主账号时还是同一个人的凭据，照常可用
    if not migration.switching:
        for table in credentials:
            conn.execute(f"DELETE FROM pendo.{table} WHERE owner_id=?", (alias,))

    return count


class WebAuthRepositoryMixin:
    """Widget Token 的登记、核对和吊销。"""

    if TYPE_CHECKING:
        # 由最终的 Database 提供。
        def get_connection(self) -> sqlite3.Connection: ...
        def transaction(
            self, *, immediate: bool = False
        ) -> AbstractContextManager[sqlite3.Connection]: ...

    def register_widget_token(
        self, jti: str, owner_id: str, *, issued_at: int, expires_at: int
    ) -> None:
        """在令牌交付前持久化新签发的 JTI。"""

        with self.transaction(immediate=True) as conn:
            conn.execute("DELETE FROM widget_token_registry WHERE expires_at <= ?", (issued_at,))
            conn.execute(
                """
                INSERT INTO widget_token_registry
                    (jti, owner_id, issued_at, expires_at, revoked_at)
                VALUES (?, ?, ?, ?, NULL)
                """,
                (jti, owner_id, issued_at, expires_at),
            )

    def revoke_widget_tokens(self, owner_id: str) -> int:
        """撤销指定用户全部未过期的 Widget 凭据。"""

        timestamp = int(time.time())
        with self.transaction(immediate=True) as conn:
            cursor = conn.execute(
                """
                UPDATE widget_token_registry
                SET revoked_at = ?
                WHERE owner_id = ? AND revoked_at IS NULL AND expires_at > ?
                """,
                (timestamp, owner_id, timestamp),
            )
            return cursor.rowcount

    def is_widget_token_active(self, jti: str, owner_id: str, *, now: int) -> bool:
        """仅当 JTI 已登记、未过期且未撤销时返回真。"""

        row = (
            self.get_connection()
            .execute(
                """
            SELECT 1
            FROM widget_token_registry
            WHERE jti = ? AND owner_id = ? AND revoked_at IS NULL AND expires_at > ?
            """,
                (jti, owner_id, now),
            )
            .fetchone()
        )
        return row is not None
