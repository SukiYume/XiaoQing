"""Pendo 提醒队列、租约、确认和周期调度 Outbox 的 SQLite 仓储。"""

from __future__ import annotations

import hashlib
import sqlite3
import uuid
from contextlib import AbstractContextManager
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Final, Literal

from ..config import PendoConfig
from ..models.item import Item
from ..utils.time_utils import parse_remind_times, require_canonical_utc_timestamp, utc_now_iso
from .db_schema import id_batches, unique_ids

# 提醒行对应的时刻仍在条目当前的 remind_times 里（查询里条目别名 i、提醒行别名 rl）。
# 已从条目上移除的提醒会留下历史行，不能再进入投递队列。
_REMINDER_STILL_SCHEDULED_SQL = """EXISTS (
    SELECT 1
    FROM json_each(i.remind_times) AS active_reminder
    WHERE active_reminder.value = rl.remind_time
)"""

# 待办只有未完成才进入提醒；其他类型不受这条限制（条目别名 i）。
_OPEN_TASK_SQL = "(i.type != 'task' OR i.status = 'open')"

# 周期任务投递记录的恢复窗口：创建时间早于它的记录不再重试。
_SCHEDULED_DELIVERY_RECOVERY_WINDOW: Final = timedelta(hours=24)

ReminderStatus = Literal["pending", "sent", "confirmed"]


def reminder_status(sent_at: object, confirmed_at: object) -> ReminderStatus:
    """一条提醒日志的状态：已确认优先于已发送，两者都没有就是待发送。"""
    return "confirmed" if confirmed_at else "sent" if sent_at else "pending"


def _utc_text(moment: datetime) -> str:
    """UTC 秒级 ISO 文本；库里的提醒和租约时间都是这个格式，可以直接按字典序比较。"""
    return moment.astimezone(UTC).isoformat(timespec="seconds")


def _open_lease(now: datetime | None, lease_seconds: int) -> tuple[str, str, str]:
    """一次领取用的 token、当前时刻和租约到期时刻（后两者为 UTC 秒级文本）。"""
    current = (now or datetime.now(UTC)).astimezone(UTC)
    return (
        uuid.uuid4().hex,
        _utc_text(current),
        _utc_text(current + timedelta(seconds=lease_seconds)),
    )


class ReminderRepositoryMixin:
    """集中管理提醒状态机和周期任务投递租约。"""

    if TYPE_CHECKING:
        # 由最终的 Database 提供。
        def get_connection(self) -> sqlite3.Connection: ...
        def transaction(
            self, *, immediate: bool = False
        ) -> AbstractContextManager[sqlite3.Connection]: ...
        def resolve_item_id(self, owner_id: str, reference: str) -> str | None: ...
        def _row_to_item(self, row: sqlite3.Row) -> Item: ...

    # ==================== 提醒相关 ====================

    def _update_one(self, sql: str, params: tuple[Any, ...]) -> bool:
        """执行一条按租约限定的 UPDATE，恰好改到一行时为真。"""
        conn = self.get_connection()
        with conn:
            return conn.execute(sql, params).rowcount == 1

    def claim_reminder(
        self,
        item_id: str,
        remind_time: str,
        *,
        now: datetime | None = None,
        lease_seconds: int   = PendoConfig.REMINDER_CLAIM_LEASE_SECONDS,
    ) -> str | None:
        """原子领取一个尚未发送的提醒。"""
        token, now_text, lease_text = _open_lease(now, lease_seconds)
        claimed = self._update_one(
            """
            UPDATE reminder_logs
            SET state = 'claimed', claim_token = ?, claim_expires_at = ?
            WHERE item_id = ? AND remind_time = ? AND confirmed_at IS NULL
              AND sent_at IS NULL
              AND (next_attempt_at IS NULL OR next_attempt_at <= ?)
              AND (state != 'claimed' OR claim_expires_at IS NULL OR claim_expires_at <= ?)
            """,
            (token, lease_text, item_id, remind_time, now_text, now_text),
        )
        return token if claimed else None

    @staticmethod
    def scheduled_delivery_key(task_name: str, owner_id: str, period_key: str) -> str:
        """为一次逻辑投递生成稳定且不暴露明文身份的幂等键。"""
        identity = "\0".join((task_name, owner_id, period_key)).encode("utf-8")
        return f"pendo-{hashlib.sha256(identity).hexdigest()}"

    def get_scheduler_heartbeat(self, name: str) -> datetime | None:
        """定时任务 ``name`` 上次记下的检查时刻（UTC）；从没记过时为 ``None``。"""

        row = (
            self.get_connection()
            .execute("SELECT checked_at FROM scheduler_heartbeats WHERE name = ?", (name,))
            .fetchone()
        )
        return None if row is None else datetime.fromisoformat(str(row["checked_at"]))

    def set_scheduler_heartbeat(self, name: str, checked_at: datetime) -> None:
        """把 ``checked_at`` 记成定时任务 ``name`` 的上次检查时刻。"""

        conn = self.get_connection()
        with conn:
            conn.execute(
                """
                INSERT INTO scheduler_heartbeats (name, checked_at) VALUES (?, ?)
                ON CONFLICT(name) DO UPDATE SET checked_at = excluded.checked_at
                """,
                (name, _utc_text(checked_at)),
            )

    def get_due_scheduled_delivery_periods(
        self, task_name: str, owner_id: str, *, now: datetime
    ) -> list[str]:
        """读取恢复窗口（24 小时）内已尝试且可重试的周期。"""
        now_text   = _utc_text(now)
        stale_text = _utc_text(now - _SCHEDULED_DELIVERY_RECOVERY_WINDOW)
        rows       = self.get_connection().execute(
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
        return [str(row["period_key"]) for row in rows]

    def claim_scheduled_delivery(
        self,
        task_name: str,
        owner_id: str,
        period_key: str,
        *,
        now: datetime | None = None,
        lease_seconds: int   = PendoConfig.REMINDER_CLAIM_LEASE_SECONDS,
    ) -> str | None:
        """原子创建或领取一个持久化调度投递记录，成功时返回租约 token。"""
        token, now_text, lease_text = _open_lease(now, lease_seconds)
        delivery_key = self.scheduled_delivery_key(task_name, owner_id, period_key)
        conn         = self.get_connection()
        with conn:
            conn.execute(
                """
                INSERT INTO scheduled_delivery_outbox
                    (task_name, owner_id, period_key, delivery_key, state, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'pending', ?, ?)
                ON CONFLICT(task_name, owner_id, period_key) DO NOTHING
                """,
                (task_name, owner_id, period_key, delivery_key, now_text, now_text),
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
                (token, lease_text, now_text, task_name, owner_id, period_key, now_text, now_text),
            )
        return token if cursor.rowcount == 1 else None

    def owns_periodic_claim(
        self, task_name: str, owner_id: str, period_key: str, token: str
    ) -> bool:
        row = self.get_connection().execute(
            "SELECT 1 FROM scheduled_delivery_outbox WHERE task_name=? AND owner_id=? "
            "AND period_key=? AND claim_token=? AND state='leased' AND claim_expires_at > ?",
            (task_name, owner_id, period_key, token, utc_now_iso()),
        )
        return row.fetchone() is not None

    def owns_reminder_claim(self, item_id: str, remind_time: str, token: str) -> bool:
        row = self.get_connection().execute(
            "SELECT 1 FROM reminder_logs WHERE item_id=? AND remind_time=? AND claim_token=? "
            "AND state='claimed' AND confirmed_at IS NULL AND claim_expires_at > ?",
            (item_id, remind_time, token, utc_now_iso()),
        )
        return row.fetchone() is not None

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
        current = _utc_text(now or datetime.now(UTC))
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
                (current, current, task_name, owner_id, period_key, claim_token),
            )
            completed = cursor.rowcount == 1
            if completed and marker is not None:
                name, value = marker
                conn.execute(
                    """
                    INSERT INTO user_settings(user_id, settings_json, updated_at) VALUES (?, json_object(?, ?), ?)
                    ON CONFLICT(user_id) DO UPDATE SET
                        settings_json = json_patch(COALESCE(user_settings.settings_json, '{}'), excluded.settings_json),
                        updated_at = excluded.updated_at, version = user_settings.version + 1
                    WHERE COALESCE(json_extract(user_settings.settings_json, ?), '') < ?
                    """,
                    (owner_id, name, value, current, f"$.{name}", value),
                )
        return completed

    def release_scheduled_delivery(
        self,
        task_name: str,
        owner_id: str,
        period_key: str,
        claim_token: str,
        *,
        now: datetime | None = None,
    ) -> bool:
        """释放失败租约，其他 worker 可以立即重试。"""
        return self._update_one(
            """
            UPDATE scheduled_delivery_outbox
            SET state = 'failed', claim_token = NULL, claim_expires_at = NULL,
                next_attempt_at = NULL, failure_count = failure_count + 1, updated_at = ?
            WHERE task_name = ? AND owner_id = ? AND period_key = ?
              AND state = 'leased' AND claim_token = ?
            """,
            (_utc_text(now or datetime.now(UTC)), task_name, owner_id, period_key, claim_token),
        )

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
        token, now_text, lease_text = _open_lease(now, lease_seconds)
        claimed = self._update_one(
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
            (token, lease_text, item_id, remind_time, expected_repeat_count, now_text, now_text),
        )
        return token if claimed else None

    def complete_reminder(self, item_id: str, remind_time: str, claim_token: str) -> bool:
        """仅在当前 worker 仍持有租约时持久化一次投递；首次投递同时记下发送时间。"""
        now = utc_now_iso()
        return self._update_one(
            """
            UPDATE reminder_logs
            SET state = 'sent', sent_at = COALESCE(sent_at, ?), last_sent_at = ?,
                repeat_count = CASE WHEN sent_at IS NULL THEN MAX(repeat_count, 1)
                                    ELSE repeat_count + 1 END,
                claim_token = NULL, claim_expires_at = NULL, next_attempt_at = NULL
            WHERE item_id = ? AND remind_time = ? AND state = 'claimed' AND claim_token = ?
            """,
            (now, now, item_id, remind_time, claim_token),
        )

    def release_reminder(
        self, item_id: str, remind_time: str, claim_token: str, *, retry_at: datetime | None = None
    ) -> bool:
        """在暂时失败或静默延迟后释放租约；首次提醒回到待发送，重复提醒回到已发送。"""
        return self._update_one(
            """
            UPDATE reminder_logs
            SET state = CASE WHEN sent_at IS NULL THEN 'pending' ELSE 'sent' END,
                claim_token = NULL, claim_expires_at = NULL,
                next_attempt_at = ?, failure_count = failure_count + 1
            WHERE item_id = ? AND remind_time = ? AND state = 'claimed' AND claim_token = ?
            """,
            (_utc_text(retry_at) if retry_at else None, item_id, remind_time, claim_token),
        )

    def confirm_reminder(
        self,
        item_id: str,
        user_action: str        = "confirmed",
        owner_id: str | None    = None,
        remind_time: str | None = None,
        allow_future: bool      = False,
    ) -> dict[str, Any]:
        """确认指定条目的未确认提醒，并在需要时物化确认记录。"""
        if owner_id is not None:
            resolved_id = self.resolve_item_id(owner_id, item_id)
            if resolved_id is None:
                return {"status": "success", "message": f"已记录: {user_action}", "confirmed": 0}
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
        resolved_id = self.resolve_item_id(owner_id, item_id)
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
                (item_id, owner_id),
            ).fetchone()
            if item_row is None or remind_time not in parse_remind_times(item_row["remind_times"]):
                return None

            now_text = _utc_text(now or datetime.now(UTC))
            if remind_time <= now_text:
                return {"outcome": "expired", "time": remind_time}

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

        return {
            "outcome"     : "updated",
            "time"        : updated["remind_time"],
            "status"      : reminder_status(updated["sent_at"], updated["confirmed_at"]),
            "sent_at"     : updated["sent_at"],
            "confirmed_at": updated["confirmed_at"],
            "repeat_count": updated["repeat_count"],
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
            f"SELECT remind_times FROM items WHERE {' AND '.join(item_where)}", item_params
        )
        row          = cursor.fetchone()
        remind_times = parse_remind_times(row["remind_times"]) if row else []
        # UTC 秒级文本可以直接比较；只有显式授权时才允许选中指定的未来提醒。
        candidates = [
            time
            for time in remind_times
            if remind_time in (None, time)
            and (time <= now or (allow_future and remind_time == time))
        ]
        if not candidates:
            return 0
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
            (item_id, max(candidates), now, user_action),
        )
        return max(0, cursor.rowcount)

    def get_reminder_logs(self, item_id: str) -> list[dict[str, Any]]:
        """获取某个条目的所有提醒日志"""
        rows = self.get_connection().execute(
            """
            SELECT remind_time, sent_at, confirmed_at, user_action, repeat_count, last_sent_at,
                   failure_count, next_attempt_at, state, claim_expires_at
            FROM reminder_logs WHERE item_id = ?
            ORDER BY remind_time
            """,
            (item_id,),
        )
        return [dict(row) for row in rows]

    def get_reminder_logs_by_item_ids(
        self, owner_id: str, item_ids: list[str]
    ) -> dict[str, dict[str, dict[str, Any]]]:
        """按 ``item_id -> remind_time -> log`` 分批读取用户范围的提醒日志。"""
        requested_ids                                  = unique_ids(item_ids)
        log_maps: dict[str, dict[str, dict[str, Any]]] = {item_id: {} for item_id in requested_ids}
        conn                                           = self.get_connection()
        for batch, placeholders in id_batches(requested_ids):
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

        current  = (now or datetime.now(UTC)).astimezone(UTC)
        now_text = _utc_text(current)
        window = timedelta(seconds=PendoConfig.REMINDER_CHECK_WINDOW_SECONDS)
        stale = timedelta(seconds=PendoConfig.REMINDER_STALE_AFTER_SECONDS)
        retry_cutoff = _utc_text(current - stale)
        conn         = self.get_connection()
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
            initial_cutoff = _utc_text(initial_start)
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
                WHERE sent_at IS NULL AND confirmed_at IS NULL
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
                  AND rl.fire_at_utc <= ?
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
                  AND {_OPEN_TASK_SQL}
                  AND {_REMINDER_STILL_SCHEDULED_SQL}
                GROUP BY i.id
                ORDER BY due_at_utc, i.id
                """,
                (now_text, initial_cutoff, retry_cutoff, now_text, now_text),
            ).fetchall()
        return [self._row_to_item(row) for row in rows]

    def prune_reminder_logs(self, *, before: datetime) -> int:
        """删除保留期之前的已确认提醒历史。"""

        cutoff = before.astimezone(UTC).isoformat()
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
        rows = self.get_connection().execute(f"""
            SELECT rl.id, rl.item_id, rl.remind_time,
                   rl.repeat_count, rl.last_sent_at
            FROM reminder_logs rl
            JOIN items i ON rl.item_id = i.id
                AND i.deleted = 0
                AND {_OPEN_TASK_SQL}
            WHERE rl.sent_at IS NOT NULL AND rl.confirmed_at IS NULL
              AND {_REMINDER_STILL_SCHEDULED_SQL}
            ORDER BY rl.sent_at
        """)
        return [dict(row) for row in rows]

    def get_all_events_with_reminders(self, owner_id: str) -> list[Item]:
        """获取指定用户有提醒的活动日程和待办。

        不按条目的开始时间截断：“提前数天”的提醒可能已到期，
        即使日程本身仍在较远的将来。
        """
        rows = self.get_connection().execute(
            f"""
            SELECT * FROM items AS i
            WHERE i.owner_id = ? AND i.type IN ('event', 'task') AND i.deleted = 0
              AND i.remind_times != '[]' AND {_OPEN_TASK_SQL}
            """,
            (owner_id,),
        )
        return [self._row_to_item(row) for row in rows]
