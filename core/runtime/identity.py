"""Core 账号认领。绑定、认领码消费与插件的数据迁移使用同一 SQLite 事务。"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import secrets
import sqlite3
import time
import weakref
from collections.abc import Iterator, Mapping
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from typing import Any

from core.sdk.address import (
    PeerId,
    channel_name,
    format_owner_id,
    parse_owner_id,
    peer_text,
)
from core.sdk.interfaces import DeliveryTarget, OwnerHook, OwnerMigration, PluginPrincipal
from core.shared.atomic_store import atomic_write_bytes, keyed_path_lock, write_private_json
from core.shared.log import LogEvent

logger = logging.getLogger(__name__)


class IdentityRegistry:
    def __init__(self, path: Path, links: Mapping[str, str]) -> None:
        self.path    = path
        self.static  = links
        self.journal = path.with_suffix(".recovery")
        with keyed_path_lock(self.path):
            if self.journal.exists():
                self._recover()
        if path.exists():
            with self.transaction() as conn:
                rows = dict(
                    conn.execute("SELECT alias_owner_id, primary_owner_id FROM owner_link_registry")
                )
                if any(
                    alias in links or primary in links for alias, primary in rows.items()
                ) or any(primary in rows for primary in links.values()):
                    raise ValueError("identity_links conflicts with an existing account link")

    # 只在文件全部发布后提交 SQLite。重启时注册表里的绑定关系就是提交标志。
    def _publish(self, migration: OwnerMigration) -> None:
        if not migration.files:
            return
        originals: dict[str, str | None] = {}
        for path in migration.files:
            key            = path.resolve().relative_to(self.path.parent.resolve()).as_posix()
            originals[key] = (
                base64.b64encode(path.read_bytes()).decode("ascii") if path.exists() else None
            )
        write_private_json(
            self.journal,
            {"alias": migration.alias, "primary": migration.primary, "files": originals},
        )
        for path, data in migration.files.items():
            if data is None:
                path.unlink(missing_ok=True)
            else:
                atomic_write_bytes(path, data)

    def _recover(self) -> None:
        record = json.loads(self.journal.read_bytes())
        with self.transaction() as conn:
            committed = conn.execute(
                "SELECT 1 FROM owner_link_registry WHERE alias_owner_id=? AND primary_owner_id=?",
                (record["alias"], record["primary"]),
            ).fetchone()
            if not committed:
                root = self.path.parent.resolve()
                for key, old in reversed(record["files"].items()):
                    path = (root / key).resolve()
                    if (
                        not path.is_relative_to(root)
                        or path == self.path.resolve()
                        or path == self.journal.resolve()
                    ):
                        raise ValueError("invalid identity recovery path")
                    if old is None:
                        if path.exists():
                            path.unlink()
                    else:
                        atomic_write_bytes(path, base64.b64decode(old, validate=True))
        self.journal.unlink()

    @contextmanager
    def _binding(self) -> Iterator[sqlite3.Connection]:
        if self.journal.exists():
            raise ValueError("上次合并尚待恢复，请先检查身份存储并重启。")
        try:
            with self.transaction() as conn:
                yield conn
        except BaseException:
            if self.journal.exists():
                self._recover()
            raise
        if self.journal.exists():
            try:
                self.journal.unlink()
            except OSError:
                logger.exception(LogEvent("identity.recovery_cleanup_failed"))

    def check_static(self, hooks: Mapping[str, OwnerHook], loop: asyncio.AbstractEventLoop) -> None:
        for alias, primary in self.static.items():
            with keyed_path_lock(self.path), ExitStack() as locks, self.transaction() as conn:
                plan = OwnerMigration(conn, alias, primary, False, locks, loop)
                for name, hook in hooks.items():
                    if hook(plan):
                        raise ValueError(
                            f"identity_links 副账号在 {name} 有数据，请移除静态映射并使用 /link 确认合并。"
                        )
                conn.rollback()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=10)) as conn, conn:
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS owner_link_registry(alias_owner_id TEXT PRIMARY KEY, primary_owner_id TEXT NOT NULL, created_at INTEGER NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS link_code_registry(code_digest TEXT PRIMARY KEY, primary_owner_id TEXT NOT NULL, issued_at INTEGER NOT NULL, expires_at INTEGER NOT NULL)"
            )
            yield conn

    def _owner(self, conn: sqlite3.Connection, raw: str) -> str:
        row = conn.execute(
            "SELECT primary_owner_id FROM owner_link_registry WHERE alias_owner_id=?", (raw,)
        ).fetchone()
        return str(row[0]) if row else self.static.get(raw, raw)

    def resolve(self, raw: str) -> str:
        if not self.path.exists():
            return self.static.get(raw, raw)
        with closing(sqlite3.connect(self.path, timeout=10)) as conn:
            if conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name='owner_link_registry'"
            ).fetchone():
                return self._owner(conn, raw)
        with self.transaction() as conn:
            return self._owner(conn, raw)

    def aliases(self, conn: sqlite3.Connection, primary: str) -> set[str]:
        rows = conn.execute(
            "SELECT alias_owner_id FROM owner_link_registry WHERE primary_owner_id=?", (primary,)
        )
        return {row[0] for row in rows} | {k for k, v in self.static.items() if v == primary}

    def command(
        self,
        raw: str,
        command: str,
        args: str,
        hooks: Mapping[str, OwnerHook] | None  = None,
        loop: asyncio.AbstractEventLoop | None = None,
    ) -> tuple[str, str]:
        raw   = format_owner_id(*parse_owner_id(raw))
        words = args.split()
        now   = int(time.time())
        with keyed_path_lock(self.path), ExitStack() as locks:
            with self._binding() as conn:
                conn.execute("DELETE FROM link_code_registry WHERE expires_at <= ?", (now,))
                primary = self._owner(conn, raw)
                if command == "unlink" and not words:
                    changed = conn.execute(
                        "DELETE FROM owner_link_registry WHERE alias_owner_id=?", (raw,)
                    ).rowcount
                    return (
                        "已解除自助绑定，已合并数据留在主账号。"
                        if changed
                        else "当前账号没有自助绑定。"
                    ), ""
                if command != "link":
                    raise ValueError("用法 /unlink")
                if words == ["status"]:
                    aliases = "、".join(sorted(self.aliases(conn, primary))) or "无"
                    return f"当前账号 {raw}\n主账号 {primary}\n已绑定账号 {aliases}", ""
                if raw != primary:
                    raise ValueError("请在主账号签发认领码，或先 /unlink。")
                if not words or words == ["code"]:
                    code   = secrets.token_urlsafe(32)
                    digest = hashlib.sha256(b"xiaoqing-link-code\0" + code.encode()).hexdigest()
                    conn.execute("DELETE FROM link_code_registry WHERE primary_owner_id=?", (raw,))
                    conn.execute(
                        "INSERT INTO link_code_registry VALUES (?,?,?,?)",
                        (digest, raw, now, now + 600),
                    )
                    return "认领码有效期为 10 分钟。绑定账号将共享主账号的全部权限。", code
                if len(words) > 2 or len(words) == 2 and words[1] != "--merge":
                    raise ValueError("用法 /link <code> [--merge]")
                digest = hashlib.sha256(b"xiaoqing-link-code\0" + words[0].encode()).hexdigest()
                row    = conn.execute(
                    "SELECT primary_owner_id FROM link_code_registry WHERE code_digest=?", (digest,)
                ).fetchone()
                if not row:
                    raise ValueError("认领码已过期或已使用。")
                primary = row[0]
                if (
                    primary == raw
                    or self.aliases(conn, raw)
                    or self._owner(conn, primary) != primary
                ):
                    raise ValueError("请使用独立副账号绑定主账号。")
                migration = OwnerMigration(conn, raw, primary, len(words) == 2, locks, loop)
                existing  = []
                for name, hook in (hooks or {}).items():
                    count = hook(migration)
                    if count:
                        existing.append(f"{name} {count} 条")
                if existing and not migration.merge:
                    raise ValueError(
                        "已有数据：" + "、".join(existing) + "。使用 /link <code> --merge 合并。"
                    )
                conn.execute("INSERT INTO owner_link_registry VALUES (?,?,?)", (raw, primary, now))
                conn.execute(
                    "DELETE FROM link_code_registry WHERE code_digest=? OR primary_owner_id=?",
                    (digest, raw),
                )
                self._publish(migration)
            failed = False
            for refresh in migration.after:
                for attempt in range(2):
                    try:
                        refresh()
                        break
                    except Exception:
                        logger.exception(LogEvent("identity.refresh_failed", attempts=attempt + 1))
                        if attempt:
                            failed = True
        notice = "部分缓存刷新失败，重启后重新加载。" if failed else ""
        return f"已绑定主账号 {primary}。" + notice, ""


def admin_accounts(secrets: Mapping[str, Any]) -> set[str]:
    raw      = secrets.get("admin_user_ids", ())
    channels = secrets.get("channels", {})
    if not isinstance(raw, (tuple, list)) or not isinstance(channels, Mapping):
        raise ValueError("invalid administrator settings")
    result = {format_owner_id(*parse_owner_id(value)) for value in raw}
    for channel, settings in channels.items():
        if not isinstance(settings, Mapping):
            raise ValueError("invalid channel credentials")
        ids = settings.get("admin_user_ids", ())
        if not isinstance(ids, (tuple, list)) or any(type(uid) not in (int, str) for uid in ids):
            raise ValueError("invalid channel administrators")
        result.update(format_owner_id(channel, uid) for uid in ids)
    return result


class AppIdentityService:
    """持有本应用的管理员集合并验证本进程签发的主体。"""

    def __init__(self) -> None:
        self.registry: IdentityRegistry | None = None
        self.links: dict[str, str]             = {}
        self._admin_ids: set[str]              = set()
        # 按对象身份和类型登记本应用签发的主体。
        self._issued: weakref.WeakKeyDictionary[PluginPrincipal, str] = weakref.WeakKeyDictionary()

    def load_admins(self, secrets: Mapping[str, Any]) -> None:
        """输入有效时整体替换管理员集合，校验失败时撤销现有授权。"""

        try:
            self._admin_ids = admin_accounts(secrets)
        except ValueError:
            logger.warning(LogEvent("identity.admin_ids.invalid"))
            self._admin_ids = set()

    def load_links(self, links: Mapping[str, str]) -> None:
        direct = {
            format_owner_id(*parse_owner_id(k)): format_owner_id(*parse_owner_id(v))
            for k, v in links.items()
        }
        resolved = {}
        for alias, primary in direct.items():
            seen = {alias}
            while primary in direct:
                if primary in seen:
                    raise ValueError("cyclic identity_links")
                seen.add(primary)
                primary = direct[primary]
            resolved[alias] = primary
        self.links = resolved

    def resolve(self, raw: str) -> str:
        return self.registry.resolve(raw) if self.registry else self.links.get(raw, raw)

    def resolve_owner(self, channel_id: str, user_id: PeerId) -> str:
        return self.resolve(format_owner_id(channel_id, user_id))

    def private_recipient(self, target: DeliveryTarget) -> tuple[str, DeliveryTarget]:
        """解析个人主动推送地址，返回发送前复核所需的身份和收件端。"""

        if target.kind != "private":
            raise ValueError("expected a private delivery target")
        owner = self.resolve_owner(target.channel_id, target.target_id)
        channel, peer = parse_owner_id(owner)
        return owner, DeliveryTarget("private", peer, channel)

    def is_admin(self, user_id: PeerId | None, channel_id: str | None = None) -> bool:
        if type(user_id) not in (str, int) or user_id is None:
            return False
        channel = channel_name(channel_id)
        return self.resolve_owner(channel, user_id) in self._admin_ids

    def issue_user_principal(
        self,
        event: Mapping[str, Any],
        *,
        user_id: PeerId | None,
        group_id: PeerId | None,
        is_private: bool,
        channel_id: str | None = None,
    ) -> PluginPrincipal:
        channel = channel_name(channel_id)
        role    = "unknown"
        sender  = event.get("sender")
        if group_id is not None and isinstance(sender, Mapping):
            try:
                sender_matches = user_id is not None and peer_text(sender["user_id"]) == peer_text(
                    user_id
                )
            except (KeyError, TypeError, ValueError):
                sender_matches = False
            candidate_role = str(sender.get("role", "") or "").strip().lower()
            if sender_matches and candidate_role in {"owner", "admin", "member"}:
                role = candidate_role
        return self.issue(
            kind         = "user",
            user_id      = user_id,
            group_id     = group_id,
            channel_id   = channel_name(channel),
            is_bot_admin = self.is_admin(user_id, channel),
            is_private   = is_private,
            group_role   = role,
        )

    def issue_unattended_principal(
        self, user_id: PeerId, channel: str | None = None
    ) -> PluginPrincipal:
        """这个人自己的定时任务到点：没有入站消息，签发他在私聊里的主体，标着无人值守。

        Bot 管理员身份按此刻的配置判断，和他此刻亲自发消息时一样，不沿用排任务时的身份。
        """

        return self.issue(
            kind         = "user",
            user_id      = user_id,
            channel_id   = channel_name(channel),
            is_bot_admin = self.is_admin(user_id, channel),
            is_private   = True,
            unattended   = True,
        )

    def issue(
        self,
        *,
        kind: str,
        delivery_targets: tuple[DeliveryTarget, ...] | None = None,
        **fields: Any,
    ) -> PluginPrincipal:
        if kind != "user":
            fields.setdefault("channel_id", "")
        if kind == "user" and fields.get("user_id") is not None:
            fields["person_id"] = self.resolve(
                format_owner_id(channel_name(fields.get("channel_id")), fields["user_id"])
            )
        if delivery_targets is None:
            user, group = fields.get("user_id"), fields.get("group_id")
            if kind == "user" and group is not None:
                delivery_targets = (
                    DeliveryTarget("group", group, channel_name(fields.get("channel_id"))),
                )
            elif kind == "user" and user is not None:
                delivery_targets = (
                    DeliveryTarget("private", user, channel_name(fields.get("channel_id"))),
                )
            else:
                delivery_targets = ()
        principal = PluginPrincipal(kind=kind, delivery_targets=delivery_targets, **fields)  # type: ignore[arg-type]
        self._issued[principal] = kind
        return principal

    def owns(self, principal: PluginPrincipal) -> bool:
        if self._issued.get(principal) != principal.kind:
            return False
        return (
            principal.user_id is None
            or self.resolve(format_owner_id(principal.channel_id, principal.user_id))
            == principal.person_id
        )
