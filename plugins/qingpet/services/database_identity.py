"""Qingpet 用户、宠物、背包和群配置的 SQLite 仓储。"""

import json
import math
import sqlite3
from dataclasses import fields
from datetime import datetime
from enum import Enum
from typing import Any

from .. import utils as pet_time
from ..models import (
    MAX_MULTIPLIER,
    MAX_SENSITIVE_WORD_LENGTH,
    MAX_SENSITIVE_WORDS,
    MIN_MULTIPLIER,
    GroupConfig,
    GroupConfigReadError,
    Inventory,
    Pet,
    User,
)
from ..utils.constants import PetPersonality, PetStage, PetStatus
from .database_repository_base import DatabaseRepositorySupport
from .database_support import _adjust_item_count, _log_database_failure, _parse_inventory_items

# 资产流水中由账号参与生成的引用。其余引用标记独立的业务事件。
_OWNER_OFFSET = {"account-opening": 2, "weekly": 4, "daily-task": 4, "group-task": 4, "show": 3}


def reference_owner(reference: str) -> str | None:
    """在固定的业务字段后读取完整账号，通道内的 ID 可以含冒号。"""
    offset = _OWNER_OFFSET.get(reference.partition(":")[0])
    if offset is None:
        return None
    fields = reference.split(":", offset)
    if len(fields) != offset + 1 or not all(fields):
        raise ValueError("QingPet 资产引用格式无效。")
    return fields[-1]


def transfer_references(conn: sqlite3.Connection, alias: str, primary: str) -> None:
    for row_id, reference in conn.execute(
        "SELECT id,reference_id FROM qingpet.asset_ledger WHERE user_id=? AND reference_id IS NOT NULL",
        (alias,),
    ).fetchall():
        owner = reference_owner(reference)
        if owner is None:
            continue
        if owner != alias:
            raise ValueError("QingPet 资产流水与账号不一致，请先核对流水。")
        updated = reference.removesuffix(alias) + primary
        try:
            conn.execute(
                "UPDATE qingpet.asset_ledger SET reference_id=? WHERE id=?", (updated, row_id)
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError("QingPet 资产流水冲突，双方记录已保留。") from exc


def _stored_enum(raw: str, default: Enum) -> Enum:
    # 存量记录兼有中文枚举值与英文成员名。
    return next((member for member in type(default) if raw in (member.value, member.name)), default)


def _sql_values(entity: Pet | User) -> dict[str, Any]:
    values = {name: value for name, value in vars(entity).items() if not name.startswith("_")}
    for name, value in values.items():
        if isinstance(value, Enum):
            values[name] = value.value
        elif isinstance(value, datetime):
            values[name] = value.isoformat()
        elif name == "titles":
            values[name] = json.dumps(value)
        elif name == "decay_remainders":
            values[name] = json.dumps(value, separators=(",", ":"))
    return values


def _insert_entity(
    conn: sqlite3.Connection, operation: str, entity: Pet | User, columns: str
) -> sqlite3.Cursor:
    names      = columns.split()
    parameters = _sql_values(entity)
    if isinstance(entity, Pet):
        parameters["likes"] = 0
    values = ", ".join(":" + name for name in names)
    return conn.execute(f"{operation} ({', '.join(names)}) VALUES ({values})", parameters)


def _write_versioned(
    conn: sqlite3.Connection, entity: Pet | User, table: str, key: str, columns: tuple[str, ...]
) -> bool:
    # 表名、键和列均由仓储固定；业务值始终单独绑定。
    assignments = ", ".join(f"{name} = :{name}" for name in columns)
    cursor      = conn.execute(
        f"UPDATE {table} SET {assignments}, version = version + 1 WHERE {key} AND version = :version",
        _sql_values(entity),
    )
    if cursor.rowcount != 1:
        return False
    entity.version += 1
    return True


class IdentityRepositoryMixin(DatabaseRepositorySupport):
    """集中管理身份、宠物状态、背包和群配置的读写。"""

    # ──────────────────── 数据库行到领域对象的映射 ────────────────────

    @staticmethod
    def _database_row(
        row: sqlite3.Row, model: type[Pet] | type[User], dates: tuple[str, ...]
    ) -> dict[str, Any]:
        values = {
            field.name: row[field.name] for field in fields(model) if not field.name.startswith("_")
        }
        for name in dates:
            raw          = values[name]
            values[name] = datetime.fromisoformat(raw) if raw else None
        for name in ("created_at", "last_update" if model is Pet else "last_active"):
            if values[name] is None:
                values[name] = pet_time.utc_now()
        values["version"] = int(values["version"])
        return values

    @classmethod
    def _row_to_pet(cls, row: sqlite3.Row) -> Pet:
        values = cls._database_row(
            row,
            Pet,
            (
                "created_at",
                "last_update",
                "status_expire_time",
                "last_feed",
                "last_clean",
                "last_play",
                "last_train",
                "last_explore",
            ),
        )
        values.update(
            stage            = PetStage(row["stage"]),
            personality      = _stored_enum(row["personality"], PetPersonality.LIVELY),
            status           = _stored_enum(row["status"], PetStatus.NORMAL),
            decay_remainders = json.loads(row["decay_remainders"]),
        )
        pet = Pet(**values)
        pet.mark_persisted()
        return pet

    @classmethod
    def _row_to_user(cls, row: sqlite3.Row) -> User:
        values = cls._database_row(
            row,
            User,
            (
                "created_at",
                "last_active",
                "last_visit_time",
                "last_gift_time",
                "trustee_until",
                "ban_until",
            ),
        )
        values.update(
            titles    = json.loads(row["titles"]) if row["titles"] else [],
            is_banned = bool(row["is_banned"]),
        )
        user = User(**values)
        user.mark_persisted()
        return user

    @staticmethod
    def _write_pet_in_transaction(conn: sqlite3.Connection, pet: Pet) -> bool:
        return _write_versioned(conn, pet, "pets", "id = :id", Pet._MERGE_FIELDS)

    @staticmethod
    def _write_user_in_transaction(conn: sqlite3.Connection, user: User) -> bool:
        return _write_versioned(
            conn, user, "users", "user_id = :user_id AND group_id = :group_id", User._MERGE_FIELDS
        )

    @staticmethod
    def _record_asset_delta(
        conn: sqlite3.Connection,
        *,
        user_id: str,
        group_id: int,
        asset_type: str,
        delta: int,
        reason: str,
        reference_id: str | None = None,
        created_at: str | None   = None,
        allow_zero: bool         = False,
    ) -> None:
        """在调用方事务中追加一条资产余额变更记录。

        ``delta`` 为 0 时默认不写；``allow_zero`` 为真则照样写一条（领奖时用来留下“已领取”的凭据）。
        ``created_at`` 缺省取当前时钟，同一次结算要用同一个时刻时由调用方传入。
        """
        if delta == 0 and not allow_zero:
            return
        conn.execute(
            """INSERT INTO asset_ledger
               (user_id, group_id, asset_type, delta, reason, reference_id, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                user_id,
                group_id,
                asset_type,
                delta,
                reason,
                reference_id,
                created_at or pet_time.utc_now().isoformat(),
            ),
        )

    # ──────────────────── 用户数据 ────────────────────

    def create_user(self, user: User) -> bool:
        try:
            with self._transaction() as conn:
                cursor = _insert_entity(
                    conn,
                    "INSERT OR IGNORE INTO users",
                    user,
                    "user_id group_id coins friendship_points today_coins_earned today_feed_count "
                    "today_clean_count today_play_count today_train_count today_explore_count today_visit_count "
                    "today_gift_count total_feed_count total_clean_count total_play_count total_train_count "
                    "total_explore_count total_visit_count total_gift_count titles last_visit_time "
                    "last_gift_time is_banned created_at last_active",
                )
                created = cursor.rowcount == 1
                if created:
                    for asset_type in ("coins", "friendship_points"):
                        self._record_asset_delta(
                            conn,
                            user_id      = user.user_id,
                            group_id     = user.group_id,
                            asset_type   = asset_type,
                            delta        = getattr(user, asset_type),
                            reason       = "account_opening",
                            reference_id = f"account-opening:{user.group_id}:{user.user_id}",
                        )
                conn.commit()
                if created:
                    user.version = 0
                    user.mark_persisted()
                return created
        except Exception as exc:
            _log_database_failure("create_user", exc)
            return False

    def get_user(self, user_id: str, group_id: int) -> User | None:
        conn   = self._get_connection()
        cursor = conn.execute(
            "SELECT * FROM users WHERE user_id = ? AND group_id = ?", (user_id, group_id)
        )
        row = cursor.fetchone()
        return self._row_to_user(row) if row else None

    def update_user(self, user: User) -> bool:
        """把本地增量合并到最新用户行，并以版本号比较后提交。"""
        try:
            with self._transaction() as conn:
                row = conn.execute(
                    "SELECT * FROM users WHERE user_id = ? AND group_id = ?",
                    (user.user_id, user.group_id),
                ).fetchone()
                if row is None:
                    return False
                merged = user.merged_onto(self._row_to_user(row))
                if not self._write_user_in_transaction(conn, merged):
                    return False
                stored_coins = int(
                    conn.execute(
                        "SELECT coins FROM users WHERE user_id = ? AND group_id = ?",
                        (merged.user_id, merged.group_id),
                    ).fetchone()["coins"]
                )
                merged.coins = stored_coins
                for asset_type in ("coins", "friendship_points"):
                    self._record_asset_delta(
                        conn,
                        user_id    = merged.user_id,
                        group_id   = merged.group_id,
                        asset_type = asset_type,
                        delta      = getattr(merged, asset_type) - int(row[asset_type]),
                        reason     = "user_update",
                    )
                conn.commit()
                user.__dict__.update(merged.__dict__)
                user.mark_persisted()
                return True
        except Exception as exc:
            _log_database_failure("update_user", exc)
            return False

    # ──────────────────── 宠物数据 ────────────────────

    def create_pet(self, pet: Pet) -> bool:
        try:
            with self._transaction() as conn:
                cursor = _insert_entity(
                    conn,
                    "INSERT INTO pets",
                    pet,
                    "user_id group_id name stage form hunger mood clean energy health age experience intimacy "
                    "personality favorite_food status status_expire_time dress_hat dress_clothes "
                    "dress_accessory dress_background last_update likes created_at decay_remainders",
                )
                pet_id = cursor.lastrowid
                if pet_id is None:
                    raise RuntimeError("宠物写入后未返回主键")
                conn.commit()
                pet.id      = pet_id
                pet.version = 0
                pet.mark_persisted()
                return True
        except Exception as exc:
            _log_database_failure("create_pet", exc)
            return False

    def get_pet(self, user_id: str, group_id: int) -> Pet | None:
        conn   = self._get_connection()
        cursor = conn.execute(
            "SELECT * FROM pets WHERE user_id = ? AND group_id = ?", (user_id, group_id)
        )
        row = cursor.fetchone()
        return self._row_to_pet(row) if row else None

    def update_pet(self, pet: Pet) -> bool:
        """把本地增量合并到最新宠物行，并以版本号比较后提交。"""
        try:
            with self._transaction() as conn:
                row = conn.execute("SELECT * FROM pets WHERE id = ?", (pet.id,)).fetchone()
                if row is None:
                    return False
                latest = self._row_to_pet(row)
                if latest.user_id != pet.user_id or latest.group_id != pet.group_id:
                    return False
                if pet.conflicts_with(latest) is not None:
                    return False
                merged = pet.merged_onto(latest)
                if not self._write_pet_in_transaction(conn, merged):
                    return False
                conn.commit()
                pet.__dict__.update(merged.__dict__)
                pet.mark_persisted()
                return True
        except Exception as exc:
            _log_database_failure("update_pet", exc)
            return False

    def get_all_pets(self) -> list[Pet]:
        conn   = self._get_connection()
        cursor = conn.execute("SELECT * FROM pets")
        return [self._row_to_pet(row) for row in cursor.fetchall()]

    def get_enabled_group_decay_map(self) -> dict[int, float]:
        conn   = self._get_connection()
        cursor = conn.execute(
            "SELECT group_id, decay_multiplier FROM group_configs WHERE enabled = 1"
        )
        return {int(row["group_id"]): float(row["decay_multiplier"]) for row in cursor.fetchall()}

    def get_pets_by_user(self, user_id: str) -> list[Pet]:
        conn   = self._get_connection()
        cursor = conn.execute("SELECT * FROM pets WHERE user_id = ? ORDER BY group_id", (user_id,))
        return [self._row_to_pet(row) for row in cursor.fetchall()]

    # ──────────────────── 背包数据 ────────────────────

    def get_or_create_inventory(self, user_id: str, group_id: int) -> Inventory:
        """首次读取建空背包，并发创建时读回实际库存。"""
        conn  = self._get_connection()
        query = "SELECT items, version FROM inventories WHERE user_id = ? AND group_id = ?"
        owner = (user_id, group_id)
        row   = conn.execute(query, owner).fetchone()
        if row is None:
            with conn:
                conn.execute(
                    "INSERT OR IGNORE INTO inventories (user_id, group_id, items, version) VALUES (?, ?, '{}', 0)",
                    owner,
                )
                row = conn.execute(query, owner).fetchone()
        inventory = Inventory(
            user_id, group_id, _parse_inventory_items(row["items"]), int(row["version"])
        )
        inventory.mark_persisted()
        return inventory

    @staticmethod
    def _load_inventory_items(
        conn: sqlite3.Connection, user_id: str, group_id: int
    ) -> dict[str, int]:
        """在现有连接中读取背包字典；没有记录时返回空背包。"""
        row = conn.execute(
            "SELECT items FROM inventories WHERE user_id = ? AND group_id = ?", (user_id, group_id)
        ).fetchone()
        return _parse_inventory_items(row["items"]) if row else {}

    @classmethod
    def _add_inventory_item_in_transaction(
        cls, conn: sqlite3.Connection, user_id: str, group_id: int, item_id: str, amount: int
    ) -> None:
        """在调用方事务中给某人的背包加上 ``amount`` 个道具。"""
        items = cls._load_inventory_items(conn, user_id, group_id)
        _adjust_item_count(items, item_id, amount)
        cls._save_inventory_items(conn, user_id, group_id, items)

    @staticmethod
    def _save_inventory_items(
        conn: sqlite3.Connection, user_id: str, group_id: int, items: dict[str, int]
    ) -> None:
        """在调用方事务中写入背包，并推进乐观并发版本号。"""
        conn.execute(
            """INSERT INTO inventories (user_id, group_id, items, version) VALUES (?, ?, ?, 0)
               ON CONFLICT(user_id, group_id) DO UPDATE SET
                   items = excluded.items,
                   version = inventories.version + 1""",
            (user_id, group_id, json.dumps(items)),
        )

    # ──────────────────── 群级配置 ────────────────────

    def get_group_config(self, group_id: int) -> GroupConfig:
        conn: sqlite3.Connection | None = None
        try:
            conn   = self._get_connection()
            cursor = conn.execute("SELECT * FROM group_configs WHERE group_id = ?", (group_id,))
            row    = cursor.fetchone()
            if row:
                return self._parse_group_config_row(row, group_id)
            with conn:
                self._insert_default_group_config(conn, group_id)
                row = conn.execute(
                    "SELECT * FROM group_configs WHERE group_id = ?", (group_id,)
                ).fetchone()
            return self._parse_group_config_row(row, group_id)
        except Exception as exc:
            if conn is not None:
                conn.rollback()
            _log_database_failure("get_group_config", exc)
            raise GroupConfigReadError(group_id) from None

    @staticmethod
    def _insert_default_group_config(conn: sqlite3.Connection, group_id: int) -> None:
        """在调用方事务里给还没有配置行的群写入默认配置（已有时不动）。"""

        default = GroupConfig(group_id=group_id)
        conn.execute(
            """INSERT OR IGNORE INTO group_configs
               (group_id, enabled, economy_multiplier, decay_multiplier,
                trade_enabled, activity_enabled, sensitive_words)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                group_id,
                int(default.enabled),
                default.economy_multiplier,
                default.decay_multiplier,
                int(default.trade_enabled),
                int(default.activity_enabled),
                json.dumps(default.sensitive_words),
            ),
        )

    @staticmethod
    def _parse_group_config_row(row: sqlite3.Row, expected_group_id: int) -> GroupConfig:
        required_columns = {
            "group_id",
            "enabled",
            "economy_multiplier",
            "decay_multiplier",
            "trade_enabled",
            "activity_enabled",
            "sensitive_words",
        }
        if not required_columns.issubset(row.keys()):
            raise ValueError("group config row is missing required columns")
        if int(row["group_id"]) != int(expected_group_id):
            raise ValueError("group config row has a mismatched group id")

        boolean_values: dict[str, bool] = {}
        for column in ("enabled", "trade_enabled", "activity_enabled"):
            value = row[column]
            if type(value) is not int or value not in (0, 1):
                raise ValueError(f"invalid boolean group config field: {column}")
            boolean_values[column] = bool(value)

        economy_multiplier = float(row["economy_multiplier"])
        decay_multiplier   = float(row["decay_multiplier"])
        for name, value in (
            ("economy_multiplier", economy_multiplier),
            ("decay_multiplier", decay_multiplier),
        ):
            if not math.isfinite(value) or not MIN_MULTIPLIER <= value <= MAX_MULTIPLIER:
                raise ValueError(f"invalid group config multiplier: {name}")

        sensitive_words = json.loads(row["sensitive_words"] or "[]")
        if (
            not isinstance(sensitive_words, list)
            or len(sensitive_words) > MAX_SENSITIVE_WORDS
            or any(
                not isinstance(word, str) or not word or len(word) > MAX_SENSITIVE_WORD_LENGTH
                for word in sensitive_words
            )
        ):
            raise ValueError("invalid group sensitive words")

        return GroupConfig(
            group_id           = expected_group_id,
            enabled            = boolean_values["enabled"],
            economy_multiplier = economy_multiplier,
            decay_multiplier   = decay_multiplier,
            trade_enabled      = boolean_values["trade_enabled"],
            activity_enabled   = boolean_values["activity_enabled"],
            sensitive_words    = sensitive_words,
        )

    _GROUP_CONFIG_COLUMNS = frozenset(
        {"enabled", "economy_multiplier", "decay_multiplier", "trade_enabled", "activity_enabled"}
    )

    def update_group_config_field(self, group_id: int, field: str, value: Any) -> bool:
        """在一个事务内只更新一个配置列；缺少配置行时先按默认值补齐。"""

        if field not in self._GROUP_CONFIG_COLUMNS:
            raise ValueError(f"unsupported group config field: {field}")
        try:
            with self._transaction() as conn:
                self._insert_default_group_config(conn, group_id)
                conn.execute(
                    f"UPDATE group_configs SET {field} = ? WHERE group_id = ?", (value, group_id)
                )
                conn.commit()
                return True
        except Exception as exc:
            _log_database_failure("update_group_config_field", exc)
            return False
