"""Qingpet 定时结算、到期清理、排行和经济快照仓储。"""

import json
import logging
import sqlite3
from datetime import date, timedelta

from core.log import LogEvent

from ..utils import time as pet_time
from ..utils.constants import WEEKLY_RANKING_REWARDS
from .database_repository_base import DatabaseRepositorySupport
from .database_support import _CARE_SCORE_SQL, _log_database_failure
from .database_types import (
    CoinLedgerReconciliation,
    DailyResetResult,
    GroupEconomySnapshot,
    WeeklyActivitySettlementResult,
    WeeklyRankingWinner,
)

log = logging.getLogger(__name__)

# 定时结算领取后的租约：进程中途退出时，超过这个时长其他进程可以重新领取。
_SCHEDULER_LEASE_SECONDS = 300


class SchedulerRepositoryMixin(DatabaseRepositorySupport):
    """集中管理可幂等重跑的周期结算、清理、排行与统计查询。"""

    def get_all_group_ids(self) -> list[int]:
        conn   = self._get_connection()
        cursor = conn.execute("SELECT DISTINCT group_id FROM users")
        return [row["group_id"] for row in cursor.fetchall()]

    def settle_expired_trade_listings(self, group_id: int | None = None) -> int:
        try:
            with self._transaction() as conn:
                now  = pet_time.utc_now().isoformat()
                rows = conn.execute(
                    """SELECT * FROM trade_listings WHERE is_active = 1 AND expires_at <= ?
                       AND (? IS NULL OR group_id = ?)""",
                    (now, group_id, group_id),
                ).fetchall()
                settled = sum(
                    self._expire_trade_listing_in_transaction(conn, row, now) for row in rows
                )
                conn.commit()
                return settled
        except Exception as exc:
            _log_database_failure("settle_expired_trade_listings", exc)
            raise

    def _expire_trade_listing_in_transaction(
        self,
        conn: sqlite3.Connection,
        row: sqlite3.Row,
        now: str,
    ) -> bool:
        """在调用方事务中认领一个到期托管单并退还道具。"""
        claim = conn.execute(
            """UPDATE trade_listings SET is_active = 0, status = 'expired'
               WHERE id = ? AND is_active = 1 AND expires_at <= ?""",
            (row["id"], now),
        )
        if claim.rowcount != 1:
            return False

        seller_id = str(row["seller_user_id"])
        group_id  = int(row["group_id"])
        item_id   = str(row["item_id"])
        amount    = int(row["amount"])
        self._add_inventory_item_in_transaction(conn, seller_id, group_id, item_id, amount)
        self._record_asset_delta(
            conn,
            user_id      = seller_id,
            group_id     = group_id,
            asset_type   = "item",
            delta        = amount,
            reason       = "trade_expiry_refund",
            reference_id = f"trade-expire:{row['id']}",
            created_at   = now,
        )
        return True

    def get_enabled_group_ids(self, *, require_activity: bool = False) -> list[int]:
        conn      = self._get_connection()
        condition = "enabled = 1 AND activity_enabled = 1" if require_activity else "enabled = 1"
        rows      = conn.execute(
            f"SELECT group_id FROM group_configs WHERE {condition} ORDER BY group_id"
        ).fetchall()
        return [int(row["group_id"]) for row in rows]

    @staticmethod
    def _claim_scheduler_run_in_transaction(
        conn: sqlite3.Connection,
        job_name: str,
        period_key: str,
    ) -> bool:
        now     = pet_time.utc_now()
        now_iso = now.isoformat()
        lease_until = (now + timedelta(seconds=_SCHEDULER_LEASE_SECONDS)).isoformat()
        cursor = conn.execute(
            """INSERT INTO scheduler_runs(job_name, period_key, claimed_at, status, lease_until, attempt_count)
               VALUES (?, ?, ?, 'running', ?, 1)
               ON CONFLICT(job_name, period_key) DO UPDATE SET
                 claimed_at=excluded.claimed_at, status='running', lease_until=excluded.lease_until,
                 attempt_count=scheduler_runs.attempt_count+1, completed_at=NULL
               WHERE status != 'completed' AND (status != 'running' OR lease_until IS NULL OR lease_until <= excluded.claimed_at)""",
            (job_name, period_key, now_iso, lease_until),
        )
        return cursor.rowcount == 1

    @staticmethod
    def _complete_scheduler_run_in_transaction(
        conn: sqlite3.Connection,
        job_name: str,
        period_key: str,
    ) -> None:
        cursor = conn.execute(
            """UPDATE scheduler_runs SET
                   status = 'completed', lease_until = NULL, completed_at = ?
               WHERE job_name = ? AND period_key = ? AND status = 'running'""",
            (pet_time.utc_now().isoformat(), job_name, period_key),
        )
        if cursor.rowcount != 1:
            raise sqlite3.DatabaseError("scheduler completion claim lost")
        conn.commit()

    def missed_daily_reset_days(self, group_id: int, today: str) -> int | None:
        """距上次完成的每日结算过了几个业务日；从未结算过的群返回 None。

        进程跨午夜停机时午夜任务不会补跑：启动和每次调度都据此补结算，
        昨天的次数上限不会继续拦截当天操作，宠物年龄按实际跨越的日期增长。
        """
        row = (
            self._get_connection()
            .execute(
                """SELECT MAX(substr(period_key, 1, 10)) AS last_day FROM scheduler_runs
               WHERE job_name = 'qingpet_daily_reset' AND status = 'completed'
                 AND period_key LIKE ?""",
                (f"%:{group_id}",),
            )
            .fetchone()
        )
        last_day = row["last_day"] if row is not None else None
        if not last_day:
            return None
        try:
            return max(0, (date.fromisoformat(today) - date.fromisoformat(last_day)).days)
        except ValueError:
            return None

    def run_daily_reset_atomic(
        self,
        period_key: str,
        group_id: int,
        age_days: int = 1,
    ) -> DailyResetResult | None:
        """原子领取每日任务、重置计数、按跨越的天数增加宠物年龄并完成调度。"""
        job_name = "qingpet_daily_reset"
        try:
            with self._transaction() as conn:
                if not self._claim_scheduler_run_in_transaction(
                    conn,
                    job_name,
                    period_key,
                ):
                    return None
                user_cursor = conn.execute(
                    """UPDATE users SET
                           today_coins_earned = 0, today_feed_count = 0,
                           today_clean_count = 0, today_play_count = 0,
                           today_train_count = 0, today_explore_count = 0,
                           today_visit_count = 0, today_gift_count = 0,
                           today_free_feed_count = 0, today_message_count = 0,
                           version = version + 1
                       WHERE group_id = ?""",
                    (group_id,),
                )
                pet_cursor = conn.execute(
                    """UPDATE pets SET age = age + ?, version = version + 1
                       WHERE group_id = ?""",
                    (max(1, int(age_days)), group_id),
                )
                self._complete_scheduler_run_in_transaction(conn, job_name, period_key)
                return DailyResetResult(user_cursor.rowcount, pet_cursor.rowcount)
        except Exception as exc:
            _log_database_failure("run_daily_reset_atomic", exc)
            return None

    def settle_weekly_activity_atomic(
        self,
        period_key: str,
        group_id: int,
    ) -> WeeklyActivitySettlementResult | None:
        """仅一次领取并结算周排行奖励、称号、账本和调度完成状态。"""
        job_name = "qingpet_weekly_activity"
        try:
            with self._transaction() as conn:
                if not self._claim_scheduler_run_in_transaction(
                    conn,
                    job_name,
                    period_key,
                ):
                    return None
                ranking = conn.execute(
                    f"""SELECT user_id, name AS pet_name, {_CARE_SCORE_SQL} AS score
                       FROM pets WHERE group_id = ?
                       ORDER BY score DESC, user_id ASC LIMIT 3""",
                    (group_id,),
                ).fetchall()
                now                                = pet_time.utc_now()
                winners: list[WeeklyRankingWinner] = []
                for index, rank_row in enumerate(ranking):
                    user_id = str(rank_row["user_id"])
                    grant   = self._credit_coins_in_transaction(
                        conn,
                        user_id,
                        group_id,
                        WEEKLY_RANKING_REWARDS[index],
                        reason       = "weekly_ranking",
                        reference_id = f"weekly:{period_key}:{index}:{user_id}",
                        now_iso      = now.isoformat(),
                    )
                    title_granted = index == 0 and self._grant_temporary_title_in_transaction(
                        conn,
                        user_id,
                        group_id,
                        "本周之星",
                        now=now,
                    )
                    winners.append(
                        WeeklyRankingWinner(
                            user_id       = user_id,
                            pet_name      = str(rank_row["pet_name"]),
                            score         = round(float(rank_row["score"]), 1),
                            coins_granted = grant,
                            title_granted = title_granted,
                        )
                    )
                self._complete_scheduler_run_in_transaction(conn, job_name, period_key)
                return WeeklyActivitySettlementResult(tuple(winners))
        except Exception as exc:
            _log_database_failure("settle_weekly_activity_atomic", exc)
            return None

    # ─────────────────── 称号过期清理 ─────────────────────────────

    def cleanup_expired_titles(self) -> int:
        """在一个事务内移除所有到期称号及其过期记录。"""
        try:
            with self._transaction() as conn:
                now  = pet_time.utc_now().isoformat()
                rows = conn.execute(
                    """SELECT e.user_id,e.group_id,u.titles,json_group_array(e.title) AS expired FROM title_expiry e
                       JOIN users u USING(user_id, group_id)
                       WHERE e.expires_at<=? AND u.titles IS NOT NULL GROUP BY e.user_id,e.group_id""",
                    (now,),
                )
                count = 0
                for row in rows.fetchall():
                    if not row["titles"]:
                        continue
                    titles  = json.loads(row["titles"])
                    removed = 0
                    for title in json.loads(row["expired"]):
                        if title in titles:
                            titles.remove(title)
                            removed += 1
                    if removed:
                        conn.execute(
                            "UPDATE users SET titles=?,version=version+? WHERE user_id=? AND group_id=?",
                            (json.dumps(titles), removed, row["user_id"], row["group_id"]),
                        )
                        count += removed
                conn.execute("DELETE FROM title_expiry WHERE expires_at <= ?", (now,))
                conn.commit()
                return count
        except Exception as exc:
            _log_database_failure("cleanup_expired_titles", exc)
            return 0

    # ─────────────────── 群经济快照与排行 ────────────────

    def get_group_economy_snapshot(
        self,
        group_id: int,
    ) -> tuple[GroupEconomySnapshot, CoinLedgerReconciliation]:
        """聚合宠物主余额，并核对检查点之后的金币账本增量。

        运行时余额以 ``users.coins`` 为权威。首次调用把既有历史作为基线；后续每次净余额变化都必须
        能由金币账本增量之和解释。
        """

        try:
            with self._transaction() as conn:
                row = conn.execute(
                    f"""WITH pet_stats AS (
                            SELECT COUNT(*) AS total_pets, COALESCE(SUM(experience),0) AS total_experience,
                                   COALESCE(SUM(intimacy),0) AS total_intimacy,
                                   COALESCE(AVG({_CARE_SCORE_SQL}),0) AS average_care_score
                            FROM pets WHERE group_id=:group_id
                        ), owner_stats AS (
                            SELECT COALESCE(SUM(coins),0) AS total_coins,
                                   COALESCE(SUM(today_feed_count + today_clean_count + today_play_count
                                                + today_train_count + today_explore_count > 0),0) AS active_today
                            FROM users WHERE group_id=:group_id
                              AND user_id IN (SELECT user_id FROM pets WHERE group_id=:group_id)
                        )
                        SELECT pet_stats.*, owner_stats.* FROM pet_stats CROSS JOIN owner_stats""",
                    {"group_id": group_id},
                ).fetchone()
                snapshot = GroupEconomySnapshot(**dict(row))
                ledger   = conn.execute(
                    """SELECT COALESCE(SUM(delta),0) FROM asset_ledger WHERE group_id=? AND asset_type='coins'
                       AND user_id IN (SELECT user_id FROM pets WHERE group_id=?)""",
                    (group_id, group_id),
                ).fetchone()[0]
                previous = conn.execute(
                    "SELECT balance,ledger_total FROM asset_reconciliation_checkpoints WHERE group_id=? AND asset_type='coins'",
                    (group_id,),
                ).fetchone()
                balance  = snapshot.total_coins
                expected = (
                    balance
                    if previous is None
                    else int(previous["balance"]) + ledger - int(previous["ledger_total"])
                )
                difference = balance - expected
                if difference == 0:
                    conn.execute(
                        """INSERT INTO asset_reconciliation_checkpoints(group_id, asset_type, balance, ledger_total, checked_at)
                           VALUES (?, 'coins', ?, ?, ?) ON CONFLICT(group_id,asset_type) DO UPDATE SET
                           balance=excluded.balance,ledger_total=excluded.ledger_total,checked_at=excluded.checked_at""",
                        (group_id, balance, ledger, pet_time.utc_now().isoformat()),
                    )
                status = (
                    "baseline_created"
                    if previous is None
                    else ("mismatch" if difference else "consistent")
                )
                reconciliation = CoinLedgerReconciliation(
                    status, balance, expected, difference, difference == 0
                )
                conn.commit()
        except Exception as exc:
            _log_database_failure("get_group_economy_snapshot", exc)
            return GroupEconomySnapshot(), CoinLedgerReconciliation("unavailable", 0, 0, 0, False)
        if not reconciliation.consistent:
            log.error(LogEvent("ledger.mismatch", difference=reconciliation.difference))
        return snapshot, reconciliation

    def get_coins_ranking(self, group_id: int, limit: int = 10) -> list[dict]:
        """通过单次 JOIN 查询返回金币排行，避免逐用户读取宠物。"""
        conn   = self._get_connection()
        cursor = conn.execute(
            """
            SELECT u.user_id, p.name as pet_name, u.coins
            FROM users u
            JOIN pets p ON u.user_id = p.user_id AND u.group_id = p.group_id
            WHERE u.group_id = ?
            ORDER BY u.coins DESC
            LIMIT ?
        """,
            (group_id, max(0, int(limit))),
        )
        return [dict(row) for row in cursor.fetchall()]

    def get_pet_ranking(self, group_id: int, ranking_type: str, limit: int = 10) -> list[dict]:
        expressions = {
            "care_score": _CARE_SCORE_SQL,
            "intimacy"  : "intimacy",
            "experience": "experience",
        }
        expression = expressions.get(ranking_type)
        if expression is None:
            return []
        conn = self._get_connection()
        rows = conn.execute(
            f"""SELECT user_id, name AS pet_name, {expression} AS score
                FROM pets WHERE group_id = ? ORDER BY score DESC LIMIT ?""",
            (group_id, max(0, int(limit))),
        ).fetchall()
        return [dict(row) for row in rows]

    def get_active_trustee_keys(self) -> set[tuple[str, int]]:
        rows = (
            self._get_connection()
            .execute(
                "SELECT user_id, group_id FROM users WHERE trustee_until > ?",
                (pet_time.utc_now().isoformat(),),
            )
            .fetchall()
        )
        return {(str(row["user_id"]), int(row["group_id"])) for row in rows}
