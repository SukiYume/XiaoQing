"""Pendo Web 登录码、浏览器会话和 Widget Token 的 SQLite 仓储。"""

from __future__ import annotations

import re
import sqlite3
import time
from contextlib import AbstractContextManager
from pathlib import Path
from typing import TYPE_CHECKING, Final

from core.sdk.interfaces import OwnerMigration

from ..utils.time_utils import utc_now_iso

if TYPE_CHECKING:
    from .db import Database

_SHA256_HEX = re.compile(r"[0-9a-f]{64}\Z")
# 用户标识、设备标识、CSRF 令牌和 Widget JTI 共用的长度上限。
_MAX_AUTH_FIELD_CHARS: Final = 256


def _bounded_text(value: object, message: str) -> str:
    """去掉首尾空白；为空或超过长度上限时抛出 ``message``。"""
    text = str(value or "").strip()
    if not text or len(text) > _MAX_AUTH_FIELD_CHARS:
        raise ValueError(message)
    return text


def _require_unix_time(value: object, message: str) -> int:
    """要求是非负整数秒（布尔值不算）；否则抛出 ``message``。"""
    if type(value) is not int or value < 0:
        raise ValueError(message)
    return value


def _merge_periods(conn: sqlite3.Connection, db: Database, alias: str, primary: str) -> None:
    # 投递键包含账号。活跃租约仍有可能发送，等待回执后再变更归属。
    now = utc_now_iso()
    if conn.execute(
        """SELECT 1 FROM pendo.reminder_logs r JOIN pendo.items i ON r.item_id=i.id
           WHERE i.owner_id=? AND r.claim_token IS NOT NULL AND r.claim_expires_at > ? LIMIT 1""",
        (alias, now),
    ).fetchone():
        raise ValueError("Pendo 正在发送提醒，请稍后重新绑定。")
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
            raise ValueError("Pendo 正在发送周期任务，请稍后重新绑定。")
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
        "login_code_registry",
        "web_session_registry",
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
    for table in credentials:
        conn.execute(f"DELETE FROM pendo.{table} WHERE owner_id=?", (alias,))

    migration.after.append(db.cache_clear)
    return count


class WebAuthRepositoryMixin:
    """把 Web 认证持久化职责从主数据库外观中分离出来。"""

    def get_connection(self) -> sqlite3.Connection:
        """由最终的 Database 提供线程本地连接。"""

        raise NotImplementedError

    def transaction(self, *, immediate: bool = False) -> AbstractContextManager[sqlite3.Connection]:
        """由最终的 Database 提供事务边界。"""

        raise NotImplementedError

    # ==================== Web 登录认证 ====================

    @staticmethod
    def _validate_auth_digest(value: str, label: str) -> str:
        digest = str(value or "").strip()
        if _SHA256_HEX.fullmatch(digest) is None:
            raise ValueError(f"{label} must be a lowercase SHA-256 digest")
        return digest

    @staticmethod
    def _validate_auth_owner(owner_id: str) -> str:
        _bounded_text(owner_id, "web auth owner_id is invalid")
        return owner_id if ":" in owner_id else owner_id.strip()

    @staticmethod
    def _validate_auth_times(created_at: int, expires_at: int) -> tuple[int, int]:
        if type(created_at) is not int or type(expires_at) is not int:
            raise TypeError("web auth timestamps must be integers")
        if created_at < 0 or expires_at <= created_at:
            raise ValueError("web auth expiry must follow creation")
        return created_at, expires_at

    def register_login_code(
        self, code_digest: str, owner_id: str, *, issued_at: int, expires_at: int
    ) -> None:
        """持久化仅可使用一次的浏览器登录码摘要。"""

        digest = self._validate_auth_digest(code_digest, "login code digest")
        owner  = self._validate_auth_owner(owner_id)
        issued, expires = self._validate_auth_times(issued_at, expires_at)
        with self.transaction(immediate=True) as conn:
            conn.execute("DELETE FROM login_code_registry WHERE expires_at <= ?", (issued,))
            conn.execute(
                """
                INSERT INTO login_code_registry
                    (code_digest, owner_id, issued_at, expires_at)
                VALUES (?, ?, ?, ?)
                """,
                (digest, owner, issued, expires),
            )

    def consume_login_code(self, code_digest: str, *, now: int) -> str | None:
        """原子消费一枚未过期登录码并返回所属用户。"""

        digest = self._validate_auth_digest(code_digest, "login code digest")
        now    = _require_unix_time(now, "login code verification time is invalid")
        with self.transaction(immediate=True) as conn:
            conn.execute("DELETE FROM login_code_registry WHERE expires_at <= ?", (now,))
            row = conn.execute(
                """
                SELECT owner_id
                FROM login_code_registry
                WHERE code_digest = ? AND expires_at > ?
                """,
                (digest, now),
            ).fetchone()
            if row is None:
                return None
            conn.execute("DELETE FROM login_code_registry WHERE code_digest = ?", (digest,))
            return str(row["owner_id"])

    def register_web_session(
        self,
        session_digest: str,
        device_id: str,
        owner_id: str,
        csrf_token: str,
        *,
        created_at: int,
        expires_at: int,
        demo: bool,
    ) -> None:
        """在返回 Cookie 前持久化浏览器会话摘要。"""

        digest = self._validate_auth_digest(session_digest, "web session digest")
        owner  = self._validate_auth_owner(owner_id)
        created, expires = self._validate_auth_times(created_at, expires_at)
        device = _bounded_text(device_id, "web session device_id is invalid")
        csrf   = _bounded_text(csrf_token, "web session CSRF token is invalid")
        if type(demo) is not bool:
            raise TypeError("web session demo flag must be a boolean")
        with self.transaction(immediate=True) as conn:
            conn.execute("DELETE FROM web_session_registry WHERE expires_at <= ?", (created,))
            conn.execute(
                """
                INSERT INTO web_session_registry
                    (session_digest, device_id, owner_id, csrf_token,
                     created_at, expires_at, demo)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (digest, device, owner, csrf, created, expires, int(demo)),
            )

    def get_web_session_record(self, session_digest: str, *, now: int) -> dict[str, object] | None:
        """返回一条未过期且不含 Bearer 原文的浏览器会话记录。"""

        digest = self._validate_auth_digest(session_digest, "web session digest")
        now    = _require_unix_time(now, "web session verification time is invalid")
        row    = (
            self.get_connection()
            .execute(
                """
            SELECT device_id, owner_id, csrf_token, created_at, expires_at, demo
            FROM web_session_registry
            WHERE session_digest = ? AND expires_at > ?
            """,
                (digest, now),
            )
            .fetchone()
        )
        return dict(row) if row is not None else None

    def list_web_session_records(self, owner_id: str, *, now: int) -> list[dict[str, object]]:
        """按最新优先列出用户仍有效的浏览器会话。"""

        owner = self._validate_auth_owner(owner_id)
        now   = _require_unix_time(now, "web session listing time is invalid")
        with self.transaction(immediate=True) as conn:
            conn.execute("DELETE FROM web_session_registry WHERE expires_at <= ?", (now,))
            rows = conn.execute(
                """
                SELECT device_id, owner_id, created_at, expires_at, demo
                FROM web_session_registry
                WHERE owner_id = ? AND expires_at > ?
                ORDER BY created_at DESC, device_id DESC
                """,
                (owner, now),
            ).fetchall()
        return [dict(row) for row in rows]

    def revoke_web_session(self, session_digest: str) -> None:
        """按持久化摘要幂等撤销一个浏览器会话。"""

        digest = self._validate_auth_digest(session_digest, "web session digest")
        with self.transaction(immediate=True) as conn:
            conn.execute("DELETE FROM web_session_registry WHERE session_digest = ?", (digest,))

    def revoke_web_session_device(self, owner_id: str, device_id: str, *, now: int) -> bool:
        """撤销指定用户拥有的一条有效浏览器会话。"""

        owner  = self._validate_auth_owner(owner_id)
        device = str(device_id or "").strip()
        if not device:
            return False
        now = _require_unix_time(now, "web session revocation time is invalid")
        with self.transaction(immediate=True) as conn:
            conn.execute("DELETE FROM web_session_registry WHERE expires_at <= ?", (now,))
            cursor = conn.execute(
                """
                DELETE FROM web_session_registry
                WHERE owner_id = ? AND device_id = ? AND expires_at > ?
                """,
                (owner, device, now),
            )
            return cursor.rowcount > 0

    # ==================== Web Widget 令牌认证 ====================

    @staticmethod
    def _validate_widget_token_record(
        jti: str, owner_id: str, issued_at: int, expires_at: int
    ) -> tuple[str, str, int, int]:
        token_id = _bounded_text(jti, "widget token jti is invalid")
        owner    = _bounded_text(owner_id, "widget token owner_id is invalid")
        if type(issued_at) is not int or type(expires_at) is not int:
            raise TypeError("widget token timestamps must be integers")
        if expires_at <= issued_at:
            raise ValueError("widget token expiry must follow issuance")
        return token_id, owner, issued_at, expires_at

    def register_widget_token(
        self, jti: str, owner_id: str, *, issued_at: int, expires_at: int
    ) -> None:
        """在令牌交付前持久化新签发的 JTI。"""

        token_id, owner, issued, expires = self._validate_widget_token_record(
            jti, owner_id, issued_at, expires_at
        )
        with self.transaction(immediate=True) as conn:
            conn.execute("DELETE FROM widget_token_registry WHERE expires_at <= ?", (issued,))
            conn.execute(
                """
                INSERT INTO widget_token_registry
                    (jti, owner_id, issued_at, expires_at, revoked_at)
                VALUES (?, ?, ?, ?, NULL)
                """,
                (token_id, owner, issued, expires),
            )

    def revoke_widget_tokens(self, owner_id: str, *, revoked_at: int | None = None) -> int:
        """撤销指定用户全部未过期的 Widget 凭据。"""

        owner     = _bounded_text(owner_id, "widget token owner_id is invalid")
        timestamp = _require_unix_time(
            int(time.time()) if revoked_at is None else revoked_at,
            "widget token revocation time is invalid",
        )
        with self.transaction(immediate=True) as conn:
            cursor = conn.execute(
                """
                UPDATE widget_token_registry
                SET revoked_at = ?
                WHERE owner_id = ? AND revoked_at IS NULL AND expires_at > ?
                """,
                (timestamp, owner, timestamp),
            )
            return max(0, cursor.rowcount)

    def is_widget_token_active(self, jti: str, owner_id: str, *, now: int | None = None) -> bool:
        """仅当 JTI 已登记、未过期且未撤销时返回真。"""

        token_id = str(jti or "").strip()
        owner    = str(owner_id or "")
        if not token_id or not owner:
            return False
        timestamp = _require_unix_time(
            int(time.time()) if now is None else now, "widget token verification time is invalid"
        )
        row = (
            self.get_connection()
            .execute(
                """
            SELECT 1
            FROM widget_token_registry
            WHERE jti = ? AND owner_id = ? AND revoked_at IS NULL AND expires_at > ?
            """,
                (token_id, owner, timestamp),
            )
            .fetchone()
        )
        return row is not None
