"""Pendo 提醒队列、租约、确认和周期调度 Outbox 的 SQLite 仓储。"""

from __future__ import annotations

import hashlib
import sqlite3
import uuid
from contextlib import AbstractContextManager
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Literal, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..config import PendoConfig
from ..models.item import Item, ItemType
from ..utils.time_utils import (
    TimezoneHelper,
    normalize_datetime_for_storage,
    parse_remind_times,
    require_canonical_utc_timestamp,
    utc_now_iso,
)
from .db_schema import EVENT_ROLES_SQL, id_batches

# 提醒行对应的时刻仍在条目当前的 remind_times 里（查询里条目别名 i、提醒行别名 rl）。
# 已从条目上移除的提醒会留下历史行，不能再进入投递队列。
_REMINDER_STILL_SCHEDULED_SQL = """EXISTS (
    SELECT 1
    FROM json_each(CASE WHEN json_valid(i.remind_times) THEN i.remind_times ELSE '[]' END)
         AS active_reminder
    WHERE CAST(active_reminder.value AS TEXT) = rl.remind_time
)"""

# 周期任务投递记录的恢复窗口：创建时间早于它的记录不再重试。
_SCHEDULED_DELIVERY_RECOVERY_WINDOW: Final = timedelta(hours=24)

ReminderStatus = Literal["pending", "sent", "confirmed"]


def reminder_status(sent_at: object, confirmed_at: object) -> ReminderStatus:
    """一条提醒日志的状态：已确认优先于已发送，两者都没有就是待发送。"""
    return "confirmed" if confirmed_at else "sent" if sent_at else "pending"


def _event_role_sql(prefix: str = "") -> str:
    """日程只有角色已知（或旧数据的角色为空）才进入提醒；其他类型不受这条限制。"""
    return (
        f"({prefix}type != 'event' OR {prefix}event_role IS NULL"
        f" OR {prefix}event_role IN {EVENT_ROLES_SQL})"
    )


def _open_task_sql(prefix: str = "") -> str:
    """待办只有未完成才进入提醒；其他类型不受这条限制。"""
    return f"({prefix}type != 'task' OR COALESCE({prefix}status, 'open') = 'open')"


class ReminderRepositoryMixin:
    """集中管理提醒状态机和周期任务投递租约。"""

    def get_connection(self) -> sqlite3.Connection:
        """由最终的 Database 提供线程本地连接。"""

        raise NotImplementedError

    def cache_invalidate(self, pattern: str | None = None) -> None:
        raise NotImplementedError

    def transaction(
        self,
        *,
        immediate: bool = False,
    ) -> AbstractContextManager[sqlite3.Connection]:
        """由最终的 Database 提供事务边界。"""

        raise NotImplementedError

    def _row_to_item(self, row: sqlite3.Row) -> Item | None:
        """由最终的 Database 提供条目反序列化。"""

        raise NotImplementedError

    def get_user_settings(self, user_id: str) -> dict[str, Any]:
        """由最终的 Database 提供用户时区等设置。"""

        raise NotImplementedError

    def resolve_item_id(self, owner_id: str, reference: str) -> str | None:
        """由最终的 Database 解析用户命名空间内的公开短标识。"""

        raise NotImplementedError

    # ==================== 提醒相关 ====================

    @staticmethod
    def _as_utc(value: datetime, field_name: str) -> datetime:
        """要求显式时区并转换到 UTC，杜绝本机时区参与租约计算。"""
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError(f"{field_name} must be timezone-aware")
        return value.astimezone(UTC)

    @staticmethod
    def _scheduled_identity(
        task_name: str,
        owner_id: str,
        period_key: str,
    ) -> tuple[str, str, str]:
        """规范调度投递的三段身份，确保领取、完成和查询使用同一键。"""
        identity = tuple(str(value).strip() for value in (task_name, owner_id, period_key))
        if not all(identity):
            raise ValueError("scheduled delivery identity fields must be non-empty")
        return cast(tuple[str, str, str], identity)

    @classmethod
    def _now_text(cls, now: datetime | None, field_name: str) -> str:
        """当前时刻（缺省取系统 UTC 时钟）的 UTC 秒级文本。"""
        return cls._as_utc(now or datetime.now(UTC), field_name).isoformat(timespec="seconds")

    @classmethod
    def _retry_text(cls, retry_at: datetime | None, field_name: str) -> str | None:
        """下次允许重试的时刻（UTC 秒级文本）；不指定时为 ``None``，即立即可重试。"""
        if not retry_at:
            return None
        return cls._as_utc(retry_at, field_name).isoformat(timespec="seconds")

    @classmethod
    def _open_lease(
        cls, now: datetime | None, lease_seconds: int, subject: str
    ) -> tuple[str, str, str]:
        """一次领取用的 token、当前时刻和租约到期时刻（后两者为 UTC 秒级文本）。"""
        if lease_seconds <= 0:
            raise ValueError(f"{subject} lease must be positive")
        current = cls._as_utc(now or datetime.now(UTC), f"{subject} claim time")
        return (
            uuid.uuid4().hex,
            current.isoformat(timespec="seconds"),
            (current + timedelta(seconds=lease_seconds)).isoformat(timespec="seconds"),
        )

    def claim_reminder(
        self,
        item_id: str,
        remind_time: str,
        *,
        now: datetime | None = None,
        lease_seconds: int   = PendoConfig.REMINDER_CLAIM_LEASE_SECONDS,
    ) -> str | None:
        """原子领取一个尚未发送的提醒。"""
        token, now_text, lease_text = self._open_lease(now, lease_seconds, "reminder claim")
        require_canonical_utc_timestamp(remind_time, "remind_time")
        conn = self.get_connection()
        with conn:
            cursor = conn.execute(
                """
                INSERT INTO reminder_logs
                    (item_id, remind_time, state, claim_token, claim_expires_at, repeat_count, failure_count)
                VALUES (?, ?, 'claimed', ?, ?, 0, 0)
                ON CONFLICT(item_id, remind_time) DO UPDATE SET
                    state = 'claimed', claim_token = excluded.claim_token,
                    claim_expires_at = excluded.claim_expires_at
                WHERE reminder_logs.confirmed_at IS NULL
                  AND reminder_logs.sent_at IS NULL
                  AND (reminder_logs.next_attempt_at IS NULL OR reminder_logs.next_attempt_at <= ?)
                  AND (reminder_logs.state != 'claimed'
                       OR reminder_logs.claim_expires_at IS NULL
                       OR reminder_logs.claim_expires_at <= ?)
                """,
                (item_id, remind_time, token, lease_text, now_text, now_text),
            )
        return token if cursor.rowcount > 0 else None

    @staticmethod
    def scheduled_delivery_key(task_name: str, owner_id: str, period_key: str) -> str:
        """为一次逻辑投递生成稳定且不暴露明文身份的幂等键。"""
        normalized = ReminderRepositoryMixin._scheduled_identity(task_name, owner_id, period_key)
        identity   = "\0".join(normalized).encode("utf-8")
        return f"pendo-{hashlib.sha256(identity).hexdigest()}"

    def get_due_scheduled_delivery_periods(
        self,
        task_name: str,
        owner_id: str,
        *,
        now: datetime,
    ) -> list[str]:
        """读取恢复窗口（24 小时）内已尝试且可重试的周期。"""
        current = self._as_utc(now, "scheduled delivery retry time")
        now_text = current.isoformat(timespec="seconds")
        stale_text = (current - _SCHEDULED_DELIVERY_RECOVERY_WINDOW).isoformat(timespec="seconds")
        rows = (
            self.get_connection()
            .execute(
                """
            SELECT period_key FROM scheduled_delivery_outbox
            WHERE task_name = ? AND owner_id = ? AND created_at >= ?
              AND (next_attempt_at IS NULL OR next_attempt_at <= ?)
              AND (state IN ('pending', 'failed')
                   OR (state = 'leased' AND (claim_expires_at IS NULL OR claim_expires_at <= ?)))
            ORDER BY created_at, period_key
            """,
                (task_name, owner_id, stale_text, now_text, now_text),
            )
            .fetchall()
        )
        return [str(row["period_key"]) for row in rows]

    def claim_scheduled_delivery(
        self,
        task_name: str,
        owner_id: str,
        period_key: str,
        *,
        now: datetime | None = None,
        lease_seconds: int   = PendoConfig.REMINDER_CLAIM_LEASE_SECONDS,
    ) -> dict[str, str] | None:
        """原子创建或领取一个持久化调度投递记录。"""
        token, now_text, lease_text = self._open_lease(now, lease_seconds, "scheduled delivery")
        task, owner, period = self._scheduled_identity(task_name, owner_id, period_key)
        delivery_key = self.scheduled_delivery_key(task, owner, period)
        conn         = self.get_connection()
        with conn:
            conn.execute(
                """
                INSERT INTO scheduled_delivery_outbox
                    (task_name, owner_id, period_key, delivery_key, state, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'pending', ?, ?)
                ON CONFLICT(task_name, owner_id, period_key) DO NOTHING
                """,
                (task, owner, period, delivery_key, now_text, now_text),
            )
            cursor = conn.execute(
                """
                UPDATE scheduled_delivery_outbox
                SET state = 'leased', claim_token = ?, claim_expires_at = ?, updated_at = ?
                WHERE task_name = ? AND owner_id = ? AND period_key = ?
                  AND (next_attempt_at IS NULL OR next_attempt_at <= ?)
                  AND (
                    state IN ('pending', 'failed')
                    OR (state = 'leased' AND (claim_expires_at IS NULL OR claim_expires_at <= ?))
                  )
                """,
                (token, lease_text, now_text, task, owner, period, now_text, now_text),
            )
        if cursor.rowcount != 1:
            return None
        return {"claim_token": token, "delivery_key": delivery_key}

    def owns_periodic_claim(self, delivery_key: str, token: str) -> bool:
        row = (
            self.get_connection()
            .execute(
                "SELECT 1 FROM scheduled_delivery_outbox WHERE delivery_key=? AND claim_token=? "
                "AND state='leased' AND claim_expires_at > ?",
                (delivery_key, token, utc_now_iso()),
            )
            .fetchone()
        )
        return row is not None

    def owns_reminder_claim(self, item_id: str, remind_time: str, token: str) -> bool:
        row = (
            self.get_connection()
            .execute(
                "SELECT 1 FROM reminder_logs WHERE item_id=? AND remind_time=? AND claim_token=? "
                "AND state='claimed' AND confirmed_at IS NULL AND claim_expires_at > ?",
                (item_id, remind_time, token, utc_now_iso()),
            )
            .fetchone()
        )
        return row is not None

    def complete_scheduled_delivery(
        self,
        task_name: str,
        owner_id: str,
        period_key: str,
        claim_token: str,
        *,
        now: datetime | None           = None,
        marker: tuple[str, str] | None = None,
    ) -> bool:
        """仅在调用方仍持有租约时把调度投递标为已发送。"""
        task, owner, period = self._scheduled_identity(task_name, owner_id, period_key)
        current = self._now_text(now, "scheduled delivery completion time")
        conn    = self.get_connection()
        with conn:
            cursor = conn.execute(
                """
                UPDATE scheduled_delivery_outbox
                SET state = 'sent', sent_at = COALESCE(sent_at, ?), updated_at = ?,
                    claim_token = NULL, claim_expires_at = NULL, next_attempt_at = NULL
                WHERE task_name = ? AND owner_id = ? AND period_key = ?
                  AND state = 'leased' AND claim_token = ?
                """,
                (current, current, task, owner, period, claim_token),
            )
            completed = cursor.rowcount == 1
            if completed and marker is not None:
                name, value = marker
                conn.execute(
                    """
                    INSERT INTO user_settings(user_id, settings_json, updated_at) VALUES (?, json_object(?, ?), ?)
                    ON CONFLICT(user_id) DO UPDATE SET settings_json = json_patch(
                        CASE WHEN json_valid(user_settings.settings_json) THEN user_settings.settings_json ELSE '{}' END,
                        excluded.settings_json), updated_at = excluded.updated_at, version = user_settings.version + 1
                    WHERE COALESCE(json_extract(CASE WHEN json_valid(user_settings.settings_json) THEN user_settings.settings_json
                        ELSE '{}' END, ?), '') < ?
                    """,
                    (owner, name, value, current, f"$.{name}", value),
                )
        if completed and marker is not None:
            self.cache_invalidate(f"settings|{owner}")
        return completed

    def release_scheduled_delivery(
        self,
        task_name: str,
        owner_id: str,
        period_key: str,
        claim_token: str,
        *,
        retry_at: datetime | None = None,
        now: datetime | None      = None,
    ) -> bool:
        """释放失败租约，使其他 worker 可在指定时间后重试。"""
        task, owner, period = self._scheduled_identity(task_name, owner_id, period_key)
        current    = self._now_text(now, "scheduled delivery release time")
        retry_text = self._retry_text(retry_at, "scheduled delivery retry time")
        conn       = self.get_connection()
        with conn:
            cursor = conn.execute(
                """
                UPDATE scheduled_delivery_outbox
                SET state = 'failed', claim_token = NULL, claim_expires_at = NULL,
                    next_attempt_at = ?, failure_count = failure_count + 1, updated_at = ?
                WHERE task_name = ? AND owner_id = ? AND period_key = ?
                  AND state = 'leased' AND claim_token = ?
                """,
                (retry_text, current, task, owner, period, claim_token),
            )
        return cursor.rowcount == 1

    def claim_reminder_repeat(
        self,
        item_id: str,
        remind_time: str,
        expected_repeat_count: int,
        *,
        now: datetime | None = None,
        lease_seconds: int   = PendoConfig.REMINDER_CLAIM_LEASE_SECONDS,
    ) -> str | None:
        """原子领取一个已发送提醒的下一次重复投递。"""
        if expected_repeat_count < 1:
            raise ValueError("expected repeat count must be positive")
        token, now_text, lease_text = self._open_lease(now, lease_seconds, "reminder repeat")
        require_canonical_utc_timestamp(remind_time, "remind_time")
        conn = self.get_connection()
        with conn:
            cursor = conn.execute(
                """
                UPDATE reminder_logs
                SET state = 'claimed', claim_token = ?, claim_expires_at = ?
                WHERE item_id = ? AND remind_time = ? AND confirmed_at IS NULL
                  AND sent_at IS NOT NULL AND repeat_count = ?
                  AND (next_attempt_at IS NULL OR next_attempt_at <= ?)
                  AND (
                    state = 'sent'
                    OR (state = 'claimed' AND (claim_expires_at IS NULL OR claim_expires_at <= ?))
                  )
                """,
                (
                    token,
                    lease_text,
                    item_id,
                    remind_time,
                    expected_repeat_count,
                    now_text,
                    now_text,
                ),
            )
        return token if cursor.rowcount == 1 else None

    def complete_reminder_repeat(
        self,
        item_id: str,
        remind_time: str,
        claim_token: str,
        expected_repeat_count: int,
    ) -> bool:
        require_canonical_utc_timestamp(remind_time, "remind_time")
        now  = utc_now_iso()
        conn = self.get_connection()
        with conn:
            cursor = conn.execute(
                """
                UPDATE reminder_logs
                SET state = 'sent', repeat_count = repeat_count + 1, last_sent_at = ?,
                    claim_token = NULL, claim_expires_at = NULL, next_attempt_at = NULL
                WHERE item_id = ? AND remind_time = ? AND state = 'claimed'
                  AND claim_token = ? AND repeat_count = ? AND confirmed_at IS NULL
                """,
                (now, item_id, remind_time, claim_token, expected_repeat_count),
            )
        return cursor.rowcount == 1

    def release_reminder_repeat(
        self,
        item_id: str,
        remind_time: str,
        claim_token: str,
        expected_repeat_count: int,
        *,
        retry_at: datetime | None = None,
    ) -> bool:
        require_canonical_utc_timestamp(remind_time, "remind_time")
        retry_text = self._retry_text(retry_at, "reminder retry time")
        conn       = self.get_connection()
        with conn:
            cursor = conn.execute(
                """
                UPDATE reminder_logs
                SET state = 'sent', claim_token = NULL, claim_expires_at = NULL,
                    next_attempt_at = ?, failure_count = failure_count + 1
                WHERE item_id = ? AND remind_time = ? AND state = 'claimed'
                  AND claim_token = ? AND repeat_count = ? AND confirmed_at IS NULL
                """,
                (retry_text, item_id, remind_time, claim_token, expected_repeat_count),
            )
        return cursor.rowcount == 1

    def complete_reminder_claim(self, item_id: str, remind_time: str, claim_token: str) -> bool:
        """仅在当前 worker 仍持有租约时持久化首次投递。"""
        require_canonical_utc_timestamp(remind_time, "remind_time")
        now  = utc_now_iso()
        conn = self.get_connection()
        with conn:
            cursor = conn.execute(
                """
                UPDATE reminder_logs
                SET state = 'sent', sent_at = COALESCE(sent_at, ?),
                    last_sent_at = ?, repeat_count = MAX(repeat_count, 1),
                    claim_token = NULL, claim_expires_at = NULL, next_attempt_at = NULL
                WHERE item_id = ? AND remind_time = ? AND state = 'claimed' AND claim_token = ?
                """,
                (now, now, item_id, remind_time, claim_token),
            )
        return cursor.rowcount == 1

    def release_reminder_claim(
        self,
        item_id: str,
        remind_time: str,
        claim_token: str,
        *,
        retry_at: datetime | None = None,
    ) -> bool:
        """在暂时失败或静默延迟后释放首次提醒租约。"""
        require_canonical_utc_timestamp(remind_time, "remind_time")
        retry_text = self._retry_text(retry_at, "reminder retry time")
        conn       = self.get_connection()
        with conn:
            cursor = conn.execute(
                """
                UPDATE reminder_logs
                SET state = 'pending', claim_token = NULL, claim_expires_at = NULL,
                    next_attempt_at = ?, failure_count = failure_count + 1
                WHERE item_id = ? AND remind_time = ? AND state = 'claimed' AND claim_token = ?
                """,
                (retry_text, item_id, remind_time, claim_token),
            )
        return cursor.rowcount == 1

    def confirm_reminder(
        self,
        item_id: str,
        user_action: str        = "confirmed",
        owner_id: str | None    = None,
        remind_time: str | None = None,
        allow_future: bool      = False,
    ) -> dict[str, Any]:
        """确认指定条目的未确认提醒，并在需要时物化确认记录。"""
        if remind_time is not None:
            require_canonical_utc_timestamp(remind_time, "remind_time")
        if owner_id is not None:
            resolved_id = self.resolve_item_id(owner_id, item_id)
            if resolved_id is None:
                return {"status": "success", "message": f"已记录: {user_action}"}
            item_id = resolved_id
        conn   = self.get_connection()
        cursor = conn.cursor()
        now    = utc_now_iso()
        with conn:
            # 构建 UPDATE 条件
            where_clauses     = ["rl.item_id = ?", "rl.confirmed_at IS NULL"]
            params: list[Any] = [item_id]
            if owner_id is not None:
                where_clauses.append("i.owner_id = ?")
                params.append(owner_id)
            if remind_time is not None:
                where_clauses.append("rl.remind_time = ?")
                params.append(remind_time)

            # 查找并确认
            cursor.execute(
                f"""
                SELECT rl.id FROM reminder_logs rl
                JOIN items i ON i.id = rl.item_id AND i.deleted = 0
                WHERE {" AND ".join(where_clauses)}
                """,
                params,
            )
            row_ids   = [r["id"] for r in cursor.fetchall()]
            confirmed = len(row_ids)

            if row_ids:
                placeholders = ",".join(["?" for _ in row_ids])
                cursor.execute(
                    f"""UPDATE reminder_logs
                        SET confirmed_at = ?, user_action = ?, state = 'confirmed',
                            claim_token = NULL, claim_expires_at = NULL, next_attempt_at = NULL
                        WHERE id IN ({placeholders})""",
                    [now, user_action] + row_ids,
                )
            else:
                # 无已发送记录可确认（如静默时间未发出），补插一条已确认的记录
                confirmed = self._insert_confirm_for_unsent(
                    cursor,
                    item_id,
                    owner_id,
                    remind_time,
                    now,
                    user_action,
                    allow_future=allow_future,
                )

        # confirmed 是本次实际新确认的数量；已经确认过的提醒不再计入。
        return {"status": "success", "message": f"已记录: {user_action}", "confirmed": confirmed}

    def set_future_reminder_confirmation(
        self,
        item_id: str,
        remind_time: str,
        owner_id: str,
        *,
        confirmed: bool,
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        """提前确认或重新开启一条仍未到期的日程提醒。

        返回 ``None`` 表示当前用户没有这条日程提醒；``outcome=expired``
        表示提醒已经到期。检查与写入共用即时事务，避免提醒调度器在状态切换
        过程中同时领取同一行。
        """

        require_canonical_utc_timestamp(remind_time, "remind_time")
        normalized_owner = str(owner_id).strip()
        if not normalized_owner:
            raise ValueError("owner_id is required")
        resolved_id = self.resolve_item_id(normalized_owner, item_id)
        if resolved_id is None:
            return None
        item_id = resolved_id

        with self.transaction(immediate=True) as conn:
            item_row = conn.execute(
                """
                SELECT remind_times
                FROM items
                WHERE id = ? AND owner_id = ? AND type = 'event' AND deleted = 0
                """,
                (item_id, normalized_owner),
            ).fetchone()
            if item_row is None:
                return None

            if remind_time not in parse_remind_times(item_row["remind_times"]):
                return None

            current = self._as_utc(
                now or datetime.now(UTC),
                "future reminder confirmation time",
            )
            target = datetime.fromisoformat(remind_time).astimezone(UTC)
            if target <= current:
                return {"outcome": "expired", "time": remind_time}

            now_text = current.isoformat(timespec="seconds")
            # 正常写入流程会物化提醒行；导入或异常恢复留下的合法日程也通过
            # 同一条幂等写入进入提醒状态机，无需启动时扫描业务数据。
            conn.execute(
                """
                INSERT INTO reminder_logs
                    (item_id, remind_time, fire_at_utc, state, repeat_count, failure_count)
                VALUES (?, ?, ?, 'pending', 0, 0)
                ON CONFLICT(item_id, remind_time) DO UPDATE SET
                    fire_at_utc = COALESCE(reminder_logs.fire_at_utc, excluded.fire_at_utc)
                """,
                (item_id, remind_time, remind_time),
            )

            if confirmed:
                conn.execute(
                    """
                    UPDATE reminder_logs
                    SET confirmed_at = COALESCE(confirmed_at, ?),
                        user_action = CASE
                            WHEN confirmed_at IS NULL THEN 'preconfirmed'
                            ELSE user_action
                        END,
                        state = 'confirmed', claim_token = NULL,
                        claim_expires_at = NULL, next_attempt_at = NULL
                    WHERE item_id = ? AND remind_time = ?
                    """,
                    (now_text, item_id, remind_time),
                )
            else:
                # 未来提醒尚未发生，重新开启时恢复为一条全新的待发送行。
                conn.execute(
                    """
                    UPDATE reminder_logs
                    SET sent_at = NULL, confirmed_at = NULL, user_action = NULL,
                        repeat_count = 0, last_sent_at = NULL, state = 'pending',
                        claim_token = NULL, claim_expires_at = NULL,
                        next_attempt_at = NULL, failure_count = 0
                    WHERE item_id = ? AND remind_time = ?
                    """,
                    (item_id, remind_time),
                )

            updated = conn.execute(
                """
                SELECT remind_time, sent_at, confirmed_at, repeat_count
                FROM reminder_logs
                WHERE item_id = ? AND remind_time = ?
                """,
                (item_id, remind_time),
            ).fetchone()

        if updated is None:
            return None
        return {
            "outcome"     : "updated",
            "time"        : str(updated["remind_time"]),
            "status"      : reminder_status(updated["sent_at"], updated["confirmed_at"]),
            "sent_at"     : updated["sent_at"],
            "confirmed_at": updated["confirmed_at"],
            "repeat_count": int(updated["repeat_count"] or 0),
        }

    def _insert_confirm_for_unsent(
        self,
        cursor: sqlite3.Cursor,
        item_id: str,
        owner_id: str | None,
        remind_time: str | None,
        now: str,
        user_action: str,
        *,
        allow_future: bool = False,
    ) -> int:
        """为未发送但用户手动确认的提醒补插一条记录，返回实际确认的行数。"""
        item_where             = ["id = ?", "deleted = 0"]
        item_params: list[Any] = [item_id]
        if owner_id is not None:
            item_where.append("owner_id = ?")
            item_params.append(owner_id)
        cursor.execute(
            f"SELECT owner_id, type, timezone, remind_times "
            f"FROM items WHERE {' AND '.join(item_where)}",
            item_params,
        )
        row          = cursor.fetchone()
        remind_times = parse_remind_times(row["remind_times"]) if row else []
        if not remind_times:
            return 0

        user_id       = str(row["owner_id"])
        user_timezone = TimezoneHelper.get_user_timezone(user_id, self)
        timezone_info = user_timezone
        if str(row["type"] or "") == ItemType.EVENT.value and row["timezone"]:
            try:
                timezone_info = ZoneInfo(str(row["timezone"]))
            except (ZoneInfoNotFoundError, ValueError) as exc:
                raise ValueError("Invalid event timezone") from exc
        now_dt      = datetime.fromisoformat(now)
        target_time = self._latest_confirmable_time(
            remind_times,
            requested_time = remind_time,
            allow_future   = allow_future,
            now            = now_dt,
            timezone_info  = timezone_info,
        )
        if target_time is None:
            return 0
        target_time = normalize_datetime_for_storage(
            target_time,
            "remind_time",
            timezone_info,
        )
        require_canonical_utc_timestamp(target_time, "remind_time")
        # 已有待发送行和没有日志的提醒统一转为 confirmed。
        cursor.execute(
            """
            INSERT INTO reminder_logs
                (item_id, remind_time, sent_at, confirmed_at, user_action, repeat_count,
                 last_sent_at, state)
            VALUES (?, ?, NULL, ?, ?, 0, NULL, 'confirmed')
            ON CONFLICT(item_id, remind_time) DO UPDATE SET
                confirmed_at = excluded.confirmed_at,
                user_action = excluded.user_action,
                state = 'confirmed',
                claim_token = NULL,
                claim_expires_at = NULL,
                next_attempt_at = NULL
            WHERE reminder_logs.confirmed_at IS NULL
            """,
            (item_id, target_time, now, user_action),
        )
        return max(0, cursor.rowcount)

    @staticmethod
    def _latest_confirmable_time(
        remind_times: list[str],
        *,
        requested_time: str | None,
        allow_future: bool,
        now: datetime,
        timezone_info: ZoneInfo,
    ) -> str | None:
        """选择最近一个已到期提醒；显式授权时也可选择指定未来提醒。"""
        candidates: list[tuple[datetime, str]] = []
        for raw_time in remind_times:
            if requested_time is not None and raw_time != requested_time:
                continue
            parsed_time = TimezoneHelper.try_parse(raw_time, timezone_info)
            if parsed_time is None:
                continue
            if parsed_time <= now or (allow_future and raw_time == requested_time):
                candidates.append((parsed_time, raw_time))
        if not candidates:
            return None
        return max(candidates, key=lambda candidate: candidate[0])[1]

    def get_reminder_logs(self, item_id: str) -> list[dict[str, Any]]:
        """获取某个条目的所有提醒日志"""
        conn   = self.get_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT remind_time, sent_at, confirmed_at, user_action, repeat_count, last_sent_at,
                   failure_count, next_attempt_at, state, claim_expires_at
            FROM reminder_logs WHERE item_id = ?
            ORDER BY remind_time
            """,
            (item_id,),
        )
        return [dict(row) for row in cursor.fetchall()]

    def get_reminder_logs_by_item_ids(
        self,
        owner_id: str,
        item_ids: list[str],
    ) -> dict[str, dict[str, dict[str, Any]]]:
        """按 ``item_id -> remind_time -> log`` 分批读取用户范围的提醒日志。"""
        unique_ids = list(dict.fromkeys(str(value) for value in item_ids if value))
        log_maps: dict[str, dict[str, dict[str, Any]]] = {item_id: {} for item_id in unique_ids}
        conn = self.get_connection()
        for batch, placeholders in id_batches(unique_ids):
            rows = conn.execute(
                f"""
                SELECT rl.item_id, rl.remind_time, rl.sent_at, rl.confirmed_at,
                       rl.user_action, rl.repeat_count, rl.last_sent_at,
                       rl.failure_count, rl.next_attempt_at
                FROM reminder_logs AS rl
                JOIN items AS i ON i.id = rl.item_id
                WHERE i.owner_id = ? AND i.deleted = 0
                  AND rl.item_id IN ({placeholders})
                ORDER BY rl.item_id, rl.remind_time
                """,
                [owner_id, *batch],
            ).fetchall()
            for row in rows:
                log                                        = dict(row)
                item_id                                    = str(log.pop("item_id"))
                log_maps[item_id][str(log["remind_time"])] = log
        return log_maps

    def get_due_reminder_items(self, *, now: datetime | None = None) -> list[Item]:
        """通过物化 UTC 队列读取当前到期且仍可投递的提醒条目。"""

        current = self._as_utc(now or datetime.now(UTC), "reminder queue time")
        now_text = current.isoformat(timespec="seconds")
        window = timedelta(seconds=PendoConfig.REMINDER_CHECK_WINDOW_SECONDS)
        retry_cutoff = (
            current - timedelta(seconds=PendoConfig.REMINDER_STALE_AFTER_SECONDS)
        ).isoformat(timespec="seconds")
        conn = self.get_connection()
        with conn:
            # 上次检查之后才到点的提醒是停机或卡顿期间错过的，在补发上限内照常投递；
            # 早于上次检查的未发提醒是创建时就已过期的，继续按检查窗口作废。
            initial_start = current - window
            heartbeat     = conn.execute(
                "SELECT checked_at FROM scheduler_heartbeats WHERE name = 'reminders'"
            ).fetchone()
            if heartbeat is not None:
                last_check     = datetime.fromisoformat(str(heartbeat["checked_at"]))
                catch_up_start = max(
                    last_check - window,
                    current - timedelta(seconds=PendoConfig.REMINDER_CATCH_UP_SECONDS),
                )
                initial_start = min(initial_start, catch_up_start)
            initial_cutoff = initial_start.isoformat(timespec="seconds")
            conn.execute(
                """
                INSERT INTO scheduler_heartbeats (name, checked_at) VALUES ('reminders', ?)
                ON CONFLICT(name) DO UPDATE SET checked_at = excluded.checked_at
                """,
                (now_text,),
            )
            conn.execute(
                """
                UPDATE reminder_logs
                SET confirmed_at = ?, user_action = 'expired', state = 'confirmed',
                    claim_token = NULL, claim_expires_at = NULL, next_attempt_at = NULL
                WHERE sent_at IS NULL AND confirmed_at IS NULL AND fire_at_utc IS NOT NULL
                  AND (
                    (failure_count = 0 AND state != 'claimed' AND fire_at_utc < ?)
                    OR ((failure_count > 0 OR state = 'claimed') AND fire_at_utc < ?)
                  )
                """,
                (now_text, initial_cutoff, retry_cutoff),
            )
            rows = conn.execute(
                f"""
                SELECT i.id, i.type, i.title, i.tags, i.owner_id, i.context,
                       i.start_time, i.location, i.notes, i.plan_date, i.deadline_at,
                       i.priority, i.status, i.remind_times, i.event_collection_id,
                       i.event_collection_kind, MIN(rl.fire_at_utc) AS due_at_utc
                FROM reminder_logs AS rl
                JOIN items AS i ON i.id = rl.item_id
                WHERE rl.sent_at IS NULL AND rl.confirmed_at IS NULL
                  AND rl.fire_at_utc IS NOT NULL AND rl.fire_at_utc <= ?
                  AND (
                    (rl.failure_count = 0 AND rl.state != 'claimed' AND rl.fire_at_utc >= ?)
                    OR ((rl.failure_count > 0 OR rl.state = 'claimed') AND rl.fire_at_utc >= ?)
                  )
                  AND (rl.next_attempt_at IS NULL OR rl.next_attempt_at <= ?)
                  AND (
                    rl.state != 'claimed'
                    OR rl.claim_expires_at IS NULL
                    OR rl.claim_expires_at <= ?
                  )
                  AND i.deleted = 0 AND i.type IN ('event', 'task')
                  AND {_open_task_sql("i.")}
                  AND {_event_role_sql("i.")}
                  AND {_REMINDER_STILL_SCHEDULED_SQL}
                GROUP BY i.id
                ORDER BY due_at_utc, i.id
                """,
                (now_text, initial_cutoff, retry_cutoff, now_text, now_text),
            ).fetchall()
        return [item for row in rows if (item := self._row_to_item(row)) is not None]

    def prune_reminder_logs(self, *, before: datetime) -> int:
        """删除保留期之前的已确认提醒历史。"""

        cutoff = self._as_utc(before, "reminder retention cutoff").isoformat()
        conn   = self.get_connection()
        with conn:
            cursor = conn.execute(
                "DELETE FROM reminder_logs WHERE confirmed_at IS NOT NULL AND confirmed_at < ?",
                (cutoff,),
            )
        return cursor.rowcount

    def get_unconfirmed_sent_reminders(self) -> list[dict[str, Any]]:
        """获取已发送但未确认的提醒（用于重复发送）

        已从条目当前 remind_times 中移除的 sent history 仍会保留在 reminder_logs，
        但不应继续进入重复发送队列。
        """
        rows = (
            self.get_connection()
            .execute(f"""
            SELECT rl.id, rl.item_id, rl.remind_time,
                   rl.repeat_count, COALESCE(rl.last_sent_at, rl.sent_at) AS last_sent_at
            FROM reminder_logs rl
            JOIN items i ON rl.item_id = i.id
                AND i.deleted = 0
                AND {_open_task_sql("i.")}
            WHERE rl.sent_at IS NOT NULL AND rl.confirmed_at IS NULL
              AND {_REMINDER_STILL_SCHEDULED_SQL}
            ORDER BY rl.sent_at
        """)
            .fetchall()
        )
        return [dict(row) for row in rows]

    def get_all_events_with_reminders(self, owner_id: str) -> list[Item]:
        """获取指定用户有提醒的活动日程和待办。

        不按条目的开始时间截断：“提前数天”的提醒可能已到期，
        即使日程本身仍在较远的将来。
        """
        conn   = self.get_connection()
        cursor = conn.cursor()

        conditions = [
            f"type IN ('{ItemType.EVENT.value}', '{ItemType.TASK.value}')",
            "deleted = 0",
            _event_role_sql(),
            _open_task_sql(),
            "remind_times IS NOT NULL",
            "remind_times != '[]'",
            "owner_id = ?",
        ]

        cursor.execute(f"SELECT * FROM items WHERE {' AND '.join(conditions)}", (owner_id,))

        return [item for row in cursor.fetchall() if (item := self._row_to_item(row)) is not None]
