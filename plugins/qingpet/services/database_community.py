"""Qingpet 管理、任务、活动、社交和交易市场的 SQLite 仓储。"""

import sqlite3
import time
from datetime import datetime, timedelta

from .. import utils as pet_time
from ..models import OperationLog
from ..utils.constants import (
    ANTI_SPAM_CONFIG,
    DAILY_TASK_TEMPLATES,
    GROUP_RATE_LIMIT,
    GROUP_TASK_TEMPLATES,
    PetStage,
    PetStatus,
)
from .database_repository_base import DatabaseRepositorySupport
from .database_support import _failsafe
from .database_types import LeaveMessageAtomicResult


class CommunityRepositoryMixin(DatabaseRepositorySupport):
    """集中管理管理员操作、任务、活动、留言、交易和展示会。"""

    # ──────────────────── 管理操作日志 ────────────────────

    @staticmethod
    def _commit_operation(conn: sqlite3.Connection, entry: OperationLog) -> None:
        conn.execute(
            """INSERT INTO operation_logs(group_id,user_id,target_user_id,operation_type,params,result,created_at)
               VALUES (?,?,?,?,?,?,?)""",
            (
                entry.group_id,
                entry.user_id,
                entry.target_user_id,
                entry.operation_type,
                entry.params,
                entry.result,
                entry.created_at.isoformat(),
            ),
        )
        conn.commit()

    @_failsafe(None)
    def log_operation(self, log: OperationLog) -> None:
        with self._transaction() as conn:
            self._commit_operation(conn, log)

    def get_operation_logs(self, group_id: int, limit: int = 50) -> list[OperationLog]:
        conn   = self._get_connection()
        cursor = conn.execute(
            """SELECT id,group_id,user_id,target_user_id,operation_type,params,result,created_at
               FROM operation_logs WHERE group_id = ? ORDER BY created_at DESC LIMIT ?""",
            (group_id, limit),
        )
        records = []
        for row in cursor:
            values               = dict(row)
            timestamp            = values["created_at"]
            values["created_at"] = (
                datetime.fromisoformat(timestamp) if timestamp else pet_time.utc_now()
            )
            records.append(OperationLog(**values))
        return records

    @_failsafe(False)
    def admin_reset_user_pet_atomic(
        self, user_id: str, group_id: int, operator_user_id: str
    ) -> bool:
        with self._transaction() as conn:
            pet_cursor = conn.execute(
                """UPDATE pets SET
                       hunger = 100, mood = 100, clean = 100,
                       energy = 100, health = 100, stage = ?,
                       experience = 0, intimacy = 0, age = 0,
                       status = ?, status_expire_time = NULL,
                       last_update = ?, version = version + 1
                   WHERE user_id = ? AND group_id = ?""",
                (
                    PetStage.EGG.value,
                    PetStatus.NORMAL.value,
                    pet_time.utc_now().isoformat(),
                    user_id,
                    group_id,
                ),
            )
            if pet_cursor.rowcount != 1:
                return False
            # 冷却和每日次数都记在 action_quotas，一并清掉
            conn.execute(
                "DELETE FROM action_quotas WHERE user_id = ? AND group_id = ?", (user_id, group_id)
            )
            entry = OperationLog(
                0, group_id, operator_user_id, user_id, "RESET", f"reset user {user_id}"
            )
            self._commit_operation(conn, entry)
            return True

    @_failsafe(False)
    def admin_set_ban_atomic(
        self, user_id: str, group_id: int, operator_user_id: str, *, days: int | None
    ) -> bool:
        with self._transaction() as conn:
            is_banned = days is not None
            ban_until = (
                (pet_time.utc_now() + timedelta(days=days)).isoformat()
                if days is not None
                else None
            )
            cursor = conn.execute(
                """UPDATE users SET
                       is_banned = ?, ban_until = ?, version = version + 1
                   WHERE user_id = ? AND group_id = ?""",
                (int(is_banned), ban_until, user_id, group_id),
            )
            if cursor.rowcount != 1:
                return False
            operation_type = "BAN" if is_banned else "UNBAN"
            params = f"ban {days} days" if days is not None else "unban"
            entry = OperationLog(0, group_id, operator_user_id, user_id, operation_type, params)
            self._commit_operation(conn, entry)
            return True

    @_failsafe(False)
    def admin_delete_pet_atomic(self, user_id: str, group_id: int, operator_user_id: str) -> bool:
        with self._transaction() as conn:
            cursor = conn.execute(
                "DELETE FROM pets WHERE user_id = ? AND group_id = ?", (user_id, group_id)
            )
            if cursor.rowcount != 1:
                return False
            entry = OperationLog(
                0, group_id, operator_user_id, user_id, "DELETE", f"delete pet for {user_id}"
            )
            self._commit_operation(conn, entry)
            return True

    # ──────────────────── 每日任务（使用日期范围查询）──────────────────

    @staticmethod
    def _ensure_daily_task_templates(
        conn: sqlite3.Connection, user_id: str, group_id: int, *, today: str, now_iso: str
    ) -> None:
        """确保用户当天的四类个人任务均已建立。"""
        conn.executemany(
            """INSERT OR IGNORE INTO tasks(user_id,group_id,task_type,target_value,current_value,reward_coins,claimed,created_date,created_at)
               VALUES (?,?,?,?,0,?,0,?,?)""",
            [
                (user_id, group_id, kind, target, reward, today, now_iso)
                for kind, target, reward in DAILY_TASK_TEMPLATES
            ],
        )

    @_failsafe(list)
    def get_or_create_daily_tasks(self, user_id: str, group_id: int) -> list[dict]:
        with self._transaction() as conn:
            now   = pet_time.utc_now()
            today = pet_time.business_date(now)
            self._ensure_daily_task_templates(
                conn, user_id, group_id, today=today, now_iso=now.isoformat()
            )
            rows = conn.execute(
                "SELECT * FROM tasks WHERE user_id = ? AND group_id = ? AND created_date = ?",
                (user_id, group_id, today),
            ).fetchall()
            conn.commit()
            return [dict(row) for row in rows]

    def _commit_reward(
        self,
        conn: sqlite3.Connection,
        user_id: str,
        group_id: int,
        row: sqlite3.Row,
        reason: str,
        reference: str,
        now_iso: str,
    ) -> int:
        reward = self._credit_coins_in_transaction(
            conn,
            user_id,
            group_id,
            row["reward_coins"],
            reason       = reason,
            reference_id = reference,
            now_iso      = now_iso,
            record_zero  = True,
        )
        conn.commit()
        return reward

    @_failsafe(None)
    def claim_task_reward(self, user_id: str, group_id: int, task_type: str) -> int | None:
        with self._transaction() as conn:
            now   = pet_time.utc_now()
            today = pet_time.business_date(now)
            row   = conn.execute(
                """SELECT reward_coins FROM tasks
                WHERE user_id = ? AND group_id = ? AND task_type = ?
                AND created_date = ? AND claimed = 0 AND current_value >= target_value""",
                (user_id, group_id, task_type, today),
            ).fetchone()
            if not row:
                return None
            claim = conn.execute(
                """UPDATE tasks SET claimed = 1
                WHERE user_id = ? AND group_id = ? AND task_type = ?
                  AND created_date = ? AND claimed = 0""",
                (user_id, group_id, task_type, today),
            )
            if claim.rowcount != 1:
                return None
            return self._commit_reward(
                conn,
                user_id,
                group_id,
                row,
                "daily_task",
                f"daily-task:{today}:{group_id}:{task_type}:{user_id}",
                now.isoformat(),
            )

    # ──────────────────── 群活动 ────────────────────

    def get_active_activities(self, group_id: int) -> list[dict]:
        conn   = self._get_connection()
        cursor = conn.execute(
            """SELECT * FROM activities
               WHERE group_id = ? AND is_active = 1
                 AND (end_time IS NULL OR end_time > ?)
               ORDER BY id""",
            (group_id, pet_time.utc_now().isoformat()),
        )
        return [dict(row) for row in cursor.fetchall()]

    @_failsafe(None)
    def create_activity(
        self,
        group_id: int,
        activity_type: str,
        title: str,
        target_value: int,
        reward_coins: int,
    ) -> int | None:
        with self._transaction() as conn:
            now    = pet_time.utc_now()
            cursor = conn.execute(
                """INSERT INTO activities
                   (group_id, activity_type, title, target_value, current_value,
                    reward_coins, start_time, end_time, is_active)
                   VALUES (?, ?, ?, ?, 0, ?, ?, ?, 1)""",
                (
                    group_id,
                    activity_type,
                    title,
                    target_value,
                    reward_coins,
                    now.isoformat(),
                    (now + timedelta(hours=24)).isoformat(),
                ),
            )
            conn.commit()
            return cursor.lastrowid

    @staticmethod
    def _advance_activities_in_transaction(
        conn: sqlite3.Connection, group_id: int, activity_type: str
    ) -> int:
        """推进显式宠物活动（群开着且活动功能开着时）。"""
        config = conn.execute(
            "SELECT enabled, activity_enabled FROM group_configs WHERE group_id = ?", (group_id,)
        ).fetchone()
        if not config or not config["enabled"] or not config["activity_enabled"]:
            return 0
        cursor = conn.execute(
            """UPDATE activities SET current_value = MIN(current_value + 1, target_value)
               WHERE group_id = ? AND activity_type = ? AND is_active = 1
               AND (end_time IS NULL OR end_time > ?)""",
            (group_id, activity_type, pet_time.utc_now().isoformat()),
        )
        return cursor.rowcount

    @_failsafe(None)
    def claim_activity_reward(self, activity_id: int, user_id: str, group_id: int) -> int | None:
        with self._transaction() as conn:
            now_iso = pet_time.utc_now().isoformat()
            row     = conn.execute(
                """SELECT reward_coins FROM activities WHERE id = ? AND group_id = ?
                   AND current_value >= target_value""",
                (activity_id, group_id),
            ).fetchone()
            if row is None:
                return None
            claim = conn.execute(
                "INSERT OR IGNORE INTO activity_claims (activity_id, user_id, claimed_at) VALUES (?, ?, ?)",
                (activity_id, user_id, now_iso),
            )
            if claim.rowcount != 1:
                return None
            return self._commit_reward(
                conn,
                user_id,
                group_id,
                row,
                "activity",
                f"activity:{activity_id}:{user_id}",
                now_iso,
            )

    # ──────────────────── 宠物留言板 ────────────────────

    @_failsafe(LeaveMessageAtomicResult(False, "留言失败"))
    def leave_message_atomic(
        self, from_user_id: str, to_user_id: str, group_id: int, message: str, daily_limit: int
    ) -> LeaveMessageAtomicResult:
        """原子写入留言并消耗发送者的每日留言配额。"""
        with self._transaction() as conn:
            target = conn.execute(
                """SELECT p.name FROM users u LEFT JOIN pets p ON p.user_id=u.user_id AND p.group_id=u.group_id
                   WHERE u.user_id=? AND u.group_id=?""",
                (to_user_id, group_id),
            ).fetchone()
            if not target or target["name"] is None:
                return LeaveMessageAtomicResult(False, "目标用户或宠物不存在")

            now_iso = pet_time.utc_now().isoformat()
            conn.execute(
                """INSERT INTO message_board
                   (group_id, from_user_id, to_user_id, message, created_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (group_id, from_user_id, to_user_id, message, now_iso),
            )
            updated = conn.execute(
                """UPDATE users
                   SET today_message_count = today_message_count + 1,
                       total_message_count = total_message_count + 1,
                       last_active = ?, version = version + 1
                   WHERE user_id = ? AND group_id = ?
                     AND today_message_count < ?""",
                (now_iso, from_user_id, group_id, daily_limit),
            )
            if updated.rowcount != 1:
                return LeaveMessageAtomicResult(
                    False, f"留言用户不存在或今日留言次数已达上限({daily_limit}次)"
                )
            conn.commit()
            return LeaveMessageAtomicResult(True, pet_name=target["name"])

    def get_messages(self, to_user_id: str, group_id: int, limit: int = 10) -> list[dict]:
        conn   = self._get_connection()
        cursor = conn.execute(
            """SELECT * FROM message_board
            WHERE to_user_id = ? AND group_id = ? ORDER BY created_at DESC LIMIT ?""",
            (to_user_id, group_id, limit),
        )
        return [dict(row) for row in cursor.fetchall()]

    # ──────────────────── 反脚本频率记录 ────────────────────

    def claim_command_slot(self, user_id: str, group_id: int) -> int | None:
        """在一个事务中检查并登记群和用户限额。返回用户窗口序号，群静默时返回 None。"""
        with self._transaction() as conn:
            now         = time.time()
            group_count = conn.execute(
                "SELECT COUNT(*) FROM command_timestamps WHERE group_id = ? AND timestamp > ?",
                (group_id, now - GROUP_RATE_LIMIT["window_seconds"]),
            ).fetchone()[0]
            if group_count >= GROUP_RATE_LIMIT["max_responses"]:
                return None
            user_count: int = conn.execute(
                "SELECT COUNT(*) FROM command_timestamps WHERE user_id = ? AND group_id = ? AND timestamp > ?",
                (user_id, group_id, now - ANTI_SPAM_CONFIG["window_seconds"]),
            ).fetchone()[0]
            hard_limit = int(ANTI_SPAM_CONFIG["hard_block_commands"])
            if user_count >= hard_limit:
                return hard_limit + 1
            conn.execute(
                "INSERT INTO command_timestamps (user_id, group_id, timestamp) VALUES (?, ?, ?)",
                (user_id, group_id, now),
            )
            conn.commit()
            return user_count + 1

    def cleanup_old_timestamps(self) -> None:
        """删除一小时前的命令时间戳。"""
        with self._transaction() as conn:
            conn.execute(
                "DELETE FROM command_timestamps WHERE timestamp < ?", (time.time() - 3600,)
            )
            conn.commit()

    # ──────────────────── 交易市场 ────────────────────

    def get_active_listings(self, group_id: int) -> list[dict]:
        self.settle_expired_trade_listings(group_id)
        conn   = self._get_connection()
        now    = pet_time.utc_now().isoformat()
        cursor = conn.execute(
            """SELECT * FROM trade_listings
            WHERE group_id = ? AND is_active = 1 AND expires_at > ?
            ORDER BY created_at DESC""",
            (group_id, now),
        )
        return [dict(row) for row in cursor.fetchall()]

    def get_listing_by_id(self, listing_id: int, group_id: int) -> dict | None:
        self.settle_expired_trade_listings(group_id)
        conn   = self._get_connection()
        now    = pet_time.utc_now().isoformat()
        cursor = conn.execute(
            """SELECT * FROM trade_listings WHERE id=? AND is_active=1 AND expires_at>?
               AND group_id=?""",
            (listing_id, now, group_id),
        )
        row = cursor.fetchone()
        return dict(row) if row else None

    def _live_listing(
        self, conn: sqlite3.Connection, listing_id: int, group_id: int, *, seller: str | None = None
    ) -> sqlite3.Row | None:
        row: sqlite3.Row | None = conn.execute(
            """SELECT * FROM trade_listings WHERE id=? AND group_id=? AND is_active=1
               AND (? IS NULL OR seller_user_id=?)""",
            (listing_id, group_id, seller, seller),
        ).fetchone()
        if row is None:
            return None
        now = pet_time.utc_now().isoformat()
        if row["expires_at"] > now:
            return row
        # 购买或撤单返回失败，已到期的托管道具仍须退还并持久化。
        if self._expire_trade_listing_in_transaction(conn, row, now):
            conn.commit()
        return None

    @staticmethod
    def _close_listing(conn: sqlite3.Connection, listing: sqlite3.Row, status: str) -> bool:
        claim = conn.execute(
            "UPDATE trade_listings SET is_active=0, status=? WHERE id=? AND group_id=? AND is_active=1",
            (status, listing["id"], listing["group_id"]),
        )
        return claim.rowcount == 1

    @_failsafe(False)
    def cancel_trade_listing(self, listing_id: int, seller_id: str, group_id: int) -> bool:
        with self._transaction() as conn:
            row = self._live_listing(conn, listing_id, group_id, seller=seller_id)
            if row is None:
                return False
            if not self._close_listing(conn, row, "cancelled"):
                return False
            self._add_inventory_item_in_transaction(
                conn, seller_id, group_id, row["item_id"], row["amount"]
            )
            conn.commit()
            return True

    @_failsafe((False, "购买失败，请稍后重试"))
    def purchase_trade_listing(
        self, listing_id: int, buyer_id: str, group_id: int, tax_rate: float
    ) -> tuple[bool, dict | str]:
        with self._transaction() as conn:
            row = self._live_listing(conn, listing_id, group_id)
            if row is None:
                return False, "本群订单不存在或已过期"
            listing = dict(row)
            if listing["seller_user_id"] == buyer_id:
                return False, "不能购买自己的挂单"

            if not self._close_listing(conn, row, "purchased"):
                return False, "订单不存在或已过期"
            total_cost = listing["price"]
            tax        = int(total_cost * tax_rate)
            for party, user, delta in (
                ("buyer", buyer_id, -total_cost),
                ("seller", listing["seller_user_id"], total_cost - tax),
            ):
                updated = conn.execute(
                    """UPDATE users SET coins=coins+?, version=version+1 WHERE user_id=? AND group_id=?
                       AND (? != 'buyer' OR coins>=?)""",
                    (delta, user, group_id, party, total_cost),
                )
                if updated.rowcount != 1:
                    if party == "buyer":
                        return False, f"用户不存在或金币不足，需要{total_cost}金币"
                    raise RuntimeError("trade seller missing")
                self._record_asset_delta(
                    conn,
                    user_id      = user,
                    group_id     = group_id,
                    asset_type   = "coins",
                    delta        = delta,
                    reason       = "trade_purchase",
                    reference_id = f"trade-purchase:{listing_id}:{party}",
                )

            self._add_inventory_item_in_transaction(
                conn, buyer_id, group_id, listing["item_id"], listing["amount"]
            )

            conn.commit()
            listing["tax"] = tax
            return True, listing

    # ──────────────────── 宠物展示会 ────────────────────

    @_failsafe(None)
    def create_pet_show(self, group_id: int, title: str, duration_hours: int) -> int | None:
        # 到期记录必须先完整结算，不能仅为新活动让路而丢失奖励。
        self.settle_pet_show_atomic(group_id, force=False)
        with self._transaction() as conn:
            now = pet_time.utc_now()
            end = now + timedelta(hours=duration_hours)
            existing = conn.execute(
                "SELECT 1 FROM pet_shows WHERE group_id = ? AND is_active = 1", (group_id,)
            ).fetchone()
            if existing:
                return None
            cursor = conn.execute(
                """INSERT INTO pet_shows
                (group_id, title, start_time, end_time, is_active, status)
                VALUES (?, ?, ?, ?, 1, 'active')""",
                (group_id, title, now.isoformat(), end.isoformat()),
            )
            conn.commit()
            return cursor.lastrowid

    def get_active_pet_show(self, group_id: int) -> dict | None:
        conn   = self._get_connection()
        now    = pet_time.utc_now().isoformat()
        cursor = conn.execute(
            """SELECT * FROM pet_shows
            WHERE group_id = ? AND is_active = 1
              AND start_time <= ? AND end_time > ?
            ORDER BY id DESC LIMIT 1""",
            (group_id, now, now),
        )
        row = cursor.fetchone()
        return dict(row) if row else None

    def get_pet_show_votes(self, show_id: int) -> dict[str, int]:
        conn   = self._get_connection()
        cursor = conn.execute(
            """SELECT pet_user_id, COUNT(*) as votes
            FROM pet_show_votes WHERE show_id = ?
            GROUP BY pet_user_id ORDER BY votes DESC""",
            (show_id,),
        )
        return {row["pet_user_id"]: row["votes"] for row in cursor.fetchall()}

    # ──────────────────── 装扮库存 ────────────────────

    def get_dress_inventory(self, user_id: str, group_id: int) -> list[str]:
        conn   = self._get_connection()
        cursor = conn.execute(
            """SELECT dress_item_id FROM dress_inventory
            WHERE user_id = ? AND group_id = ?""",
            (user_id, group_id),
        )
        return [row["dress_item_id"] for row in cursor.fetchall()]

    # ──────────────────── 群累计任务 ────────────────────

    @staticmethod
    def _ensure_group_task_templates(
        conn: sqlite3.Connection, group_id: int, created_date: str
    ) -> None:
        conn.executemany(
            """INSERT INTO group_tasks(group_id,task_type,target_value,current_value,reward_coins,description,created_date,is_completed)
               VALUES (?,?,?,0,?,?,?,0) ON CONFLICT(group_id,task_type,created_date) DO NOTHING""",
            [
                (
                    group_id,
                    item["type"],
                    item["target"],
                    item["reward_coins"],
                    item["description"],
                    created_date,
                )
                for item in GROUP_TASK_TEMPLATES
            ],
        )

    @_failsafe(list)
    def get_or_create_group_tasks(self, group_id: int) -> list[dict]:
        with self._transaction() as conn:
            today = pet_time.business_date(pet_time.utc_now())
            self._ensure_group_task_templates(conn, group_id, today)
            rows = conn.execute(
                """SELECT * FROM group_tasks
                   WHERE group_id = ? AND created_date = ?
                   ORDER BY task_type""",
                (group_id, today),
            ).fetchall()
            conn.commit()
            return [dict(row) for row in rows]

    @_failsafe(None)
    def claim_group_task_reward(self, user_id: str, group_id: int, task_type: str) -> int | None:
        with self._transaction() as conn:
            now   = pet_time.utc_now()
            today = pet_time.business_date(now)
            task  = conn.execute(
                """SELECT reward_coins FROM group_tasks
                   WHERE group_id = ? AND task_type = ? AND created_date = ?
                   AND (is_completed = 1 OR current_value >= target_value)""",
                (group_id, task_type, today),
            ).fetchone()
            if task is None:
                return None
            claim = conn.execute(
                """INSERT OR IGNORE INTO group_task_claims
                   (group_id, task_type, created_date, user_id, claimed_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (group_id, task_type, today, user_id, now.isoformat()),
            )
            if claim.rowcount != 1:
                return None
            return self._commit_reward(
                conn,
                user_id,
                group_id,
                task,
                "group_task",
                f"group-task:{today}:{group_id}:{task_type}:{user_id}",
                now.isoformat(),
            )
