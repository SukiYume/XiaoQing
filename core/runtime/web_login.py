"""网页登录。一次性登录码换成浏览器会话，两者都只存摘要，和账号绑定放在同一个库里。"""

from __future__ import annotations

import hashlib
import secrets
import time

from core.runtime.identity import IdentityRegistry
from core.sdk.interfaces import OwnerMigration

# 登录码多久内可以兑换，登录后的会话保持多久。
LOGIN_SECONDS = 7 * 24 * 60 * 60


def _digest(kind: str, value: str) -> str:
    return hashlib.sha256(f"xiaoqing-web-{kind}\0{value}".encode()).hexdigest()


class WebLogins:
    """会话在进程内保留一份，核对请求时不读库。登录码和会话记的是登录时的账号，不是主账号。"""

    def __init__(self, registry: IdentityRegistry) -> None:
        self.registry                             = registry
        self.sessions: dict[str, tuple[str, int]] = {}  # 会话摘要 -> 账号、到期时间
        if registry.path.exists():
            with registry.transaction() as conn:
                rows = conn.execute("SELECT session_digest, account, expires_at FROM web_sessions")
                self.sessions = {digest: (account, expires) for digest, account, expires in rows}

    def issue_code(self, account: str) -> str:
        """签发只能用一次的登录码。"""

        code = secrets.token_urlsafe(32)
        now  = int(time.time())
        with self.registry.transaction() as conn:
            conn.execute("DELETE FROM web_login_codes WHERE expires_at<=?", (now,))
            conn.execute(
                "INSERT INTO web_login_codes VALUES (?,?,?)",
                (_digest("code", code), account, now + LOGIN_SECONDS),
            )
        return code

    def log_in(self, code: str) -> str | None:
        """用掉登录码并返回新会话的编号；登录码无效、过期或用过时返回 ``None``。"""

        now     = int(time.time())
        session = secrets.token_urlsafe(32)
        digest  = _digest("session", session)
        with self.registry.transaction() as conn:
            row = conn.execute(
                "DELETE FROM web_login_codes WHERE code_digest=? AND expires_at>? RETURNING account",
                (_digest("code", code), now),
            ).fetchone()
            if row is None:
                return None
            conn.execute("DELETE FROM web_sessions WHERE expires_at<=?", (now,))
            conn.execute(
                "INSERT INTO web_sessions VALUES (?,?,?)", (digest, row[0], now + LOGIN_SECONDS)
            )
        self.sessions[digest] = (row[0], now + LOGIN_SECONDS)
        return session

    def account(self, session: str) -> str | None:
        """会话属于哪个账号；没有这个会话或已经过期时为 ``None``。"""

        account, expires = self.sessions.get(_digest("session", session), ("", 0))
        return account if expires > time.time() else None

    def log_out(self, session: str) -> None:
        digest = _digest("session", session)
        with self.registry.transaction() as conn:
            conn.execute("DELETE FROM web_sessions WHERE session_digest=?", (digest,))
        self.sessions.pop(digest, None)

    def drop_alias(self, migration: OwnerMigration) -> int:
        """绑定主账号时，副账号以前的登录作废。登录不算数据，不影响能不能直接绑定。"""

        alias = migration.alias
        for table in ("web_login_codes", "web_sessions"):
            migration.conn.execute(f"DELETE FROM {table} WHERE account=?", (alias,))

        def forget() -> None:
            self.sessions = {
                digest: row for digest, row in self.sessions.items() if row[0] != alias
            }

        migration.after.append(forget)
        return 0
