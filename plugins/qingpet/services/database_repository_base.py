"""Qingpet 数据库仓储 mixin 共用的最小连接契约。"""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import TYPE_CHECKING

from ..models import Pet, User
from .database_types import PetShowSettlementResult


class DatabaseRepositorySupport:
    """声明各仓储通过最终 Database 调用的方法，并提供共享写事务。"""

    if TYPE_CHECKING:
        # 由组合进最终 Database 的各个仓储提供。
        def _get_connection(self) -> sqlite3.Connection: ...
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
        ) -> None: ...
        def _add_inventory_item_in_transaction(
            self, conn: sqlite3.Connection, user_id: str, group_id: int, item_id: str, amount: int
        ) -> None: ...
        def _load_inventory_items(
            self, conn: sqlite3.Connection, user_id: str, group_id: int
        ) -> dict[str, int]: ...
        def _save_inventory_items(
            self, conn: sqlite3.Connection, user_id: str, group_id: int, items: dict[str, int]
        ) -> None: ...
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
        ) -> int: ...
        def settle_expired_trade_listings(self, group_id: int | None = None) -> int: ...
        def _expire_trade_listing_in_transaction(
            self, conn: sqlite3.Connection, row: sqlite3.Row, now: str
        ) -> bool: ...
        def settle_pet_show_atomic(
            self, group_id: int, *, force: bool = False
        ) -> PetShowSettlementResult | None: ...
        def _row_to_pet(self, row: sqlite3.Row) -> Pet: ...
        def _row_to_user(self, row: sqlite3.Row) -> User: ...
        def _write_pet_in_transaction(self, conn: sqlite3.Connection, pet: Pet) -> bool: ...
        def _write_user_in_transaction(self, conn: sqlite3.Connection, user: User) -> bool: ...
        def _ensure_group_task_templates(
            self, conn: sqlite3.Connection, group_id: int, created_date: str
        ) -> None: ...
        def _ensure_daily_task_templates(
            self, conn: sqlite3.Connection, user_id: str, group_id: int, *, today: str, now_iso: str
        ) -> None: ...
        def _advance_activities_in_transaction(
            self, conn: sqlite3.Connection, group_id: int, activity_type: str, increment: int = 1
        ) -> int: ...
        def _grant_temporary_title_in_transaction(
            self,
            conn: sqlite3.Connection,
            user_id: str,
            group_id: int,
            title: str,
            *,
            now: datetime,
        ) -> bool: ...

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
