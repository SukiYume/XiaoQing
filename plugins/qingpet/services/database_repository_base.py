"""Qingpet 数据库仓储 mixin 共用的最小连接契约。"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime

from ..models import Pet, User
from .database_types import PetShowSettlementResult


class DatabaseRepositorySupport:
    """提供共享写事务，并声明各仓储通过最终 Database 调用的方法。"""

    # ──────────────────── 连接与资产账本 ────────────────────

    def _get_connection(self) -> sqlite3.Connection:
        raise NotImplementedError

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        """持有即时写锁；成功路径显式提交，提前退出或出错时回滚。"""
        conn = self._get_connection()
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        finally:
            if conn.in_transaction:
                conn.rollback()

    def _record_asset_delta(
        self,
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
        raise NotImplementedError

    def _add_inventory_item_in_transaction(
        self,
        conn: sqlite3.Connection,
        user_id: str,
        group_id: int,
        item_id: str,
        amount: int,
    ) -> None:
        raise NotImplementedError

    def _load_inventory_items(
        self,
        conn: sqlite3.Connection,
        user_id: str,
        group_id: int,
    ) -> dict[str, int]:
        raise NotImplementedError

    def _save_inventory_items(
        self,
        conn: sqlite3.Connection,
        user_id: str,
        group_id: int,
        items: dict[str, int],
    ) -> None:
        raise NotImplementedError

    def _credit_coins_in_transaction(
        self,
        conn: sqlite3.Connection,
        user_id: str,
        group_id: int,
        amount: int,
        *,
        reason: str,
        reference_id: str,
        now_iso: str,
        record_zero: bool = False,
    ) -> int:
        raise NotImplementedError

    # ──────────────────── 交易与展示会结算 ────────────────────

    def settle_expired_trade_listings(self, group_id: int | None = None) -> int:
        raise NotImplementedError

    def _expire_trade_listing_in_transaction(
        self,
        conn: sqlite3.Connection,
        row: sqlite3.Row,
        now: str,
    ) -> bool:
        raise NotImplementedError

    def settle_pet_show_atomic(
        self,
        group_id: int,
        *,
        force: bool = False,
    ) -> PetShowSettlementResult | None:
        raise NotImplementedError

    # ──────────────────── 领域对象持久化 ────────────────────

    def _row_to_pet(self, row: sqlite3.Row) -> Pet:
        raise NotImplementedError

    def _row_to_user(self, row: sqlite3.Row) -> User:
        raise NotImplementedError

    def _write_pet_in_transaction(self, conn: sqlite3.Connection, pet: Pet) -> bool:
        raise NotImplementedError

    def _write_user_in_transaction(self, conn: sqlite3.Connection, user: User) -> bool:
        raise NotImplementedError

    # ──────────────────── 任务、活动与称号 ────────────────────

    def _ensure_group_task_templates(
        self,
        conn: sqlite3.Connection,
        group_id: int,
        created_date: str,
    ) -> None:
        raise NotImplementedError

    def _ensure_daily_task_templates(
        self,
        conn: sqlite3.Connection,
        user_id: str,
        group_id: int,
        *,
        today: str,
        now_iso: str,
    ) -> None:
        raise NotImplementedError

    def _advance_activities_in_transaction(
        self,
        conn: sqlite3.Connection,
        group_id: int,
        activity_type: str,
        increment: int = 1,
    ) -> int:
        raise NotImplementedError

    def _grant_temporary_title_in_transaction(
        self,
        conn: sqlite3.Connection,
        user_id: str,
        group_id: int,
        title: str,
        *,
        now: datetime,
    ) -> bool:
        raise NotImplementedError
