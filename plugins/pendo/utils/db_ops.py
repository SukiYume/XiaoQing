"""供 Pendo 各 Handler 复用的异步数据库操作与审计日志组合。"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, TypeVar, cast

from core.sdk.interfaces import PluginContextProtocol
from core.sdk.plugin_base import run_sync
from core.shared.log import LogEvent

from ..config import PendoConfig
from ..core.exceptions import (
    ItemAlreadyDeletedException,
    ItemNotFoundException,
    ItemVersionConflictException,
)
from ..models.item import DiaryItem, Item, ItemType

if TYPE_CHECKING:
    from ..services.db import Database

TItem = TypeVar("TItem", bound=Item)

log = logging.getLogger(__name__)

# 插件进程只维护一个数据库实例；运行时上下文和 Handler 共用该所有权入口。
_db_singleton: Database | None = None


def set_database_singleton(db: Database | None) -> None:
    """设置全局共享数据库实例。"""
    global _db_singleton
    _db_singleton = db


def claim_database_singleton(db: Database) -> None:
    """登记当前运行实例的数据库，保留活跃实例的所有权。"""

    global _db_singleton
    if _db_singleton is not None and _db_singleton is not db:
        raise RuntimeError("Pendo database singleton is already owned")
    _db_singleton = db


def detach_database_singleton() -> Database | None:
    """移交已发布的数据库，由生命周期调用方关闭。"""

    global _db_singleton
    database, _db_singleton = _db_singleton, None
    return database


def resolve_database_path(context: PluginContextProtocol) -> Path:
    """从 Core 分配的插件数据目录取得数据库路径。"""

    context.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    return context.data_dir / PendoConfig.DB_FILENAME


def get_database(context: PluginContextProtocol) -> Database:
    """返回进程内唯一数据库实例，首次访问时按插件数据目录创建。"""
    global _db_singleton
    from ..services.db import Database

    if _db_singleton is None:
        _db_singleton = Database(str(resolve_database_path(context)))
    return _db_singleton


class DbOpsMixin:
    """依赖 ``self.db``，统一桥接同步数据库调用、异常和审计日志。"""

    db               : Database
    _ITEM_TYPE_LABELS: ClassVar[dict[str, str]] = {
        ItemType.EVENT.value : "日程",
        ItemType.TASK.value  : "待办",
        ItemType.NOTE.value  : "笔记",
        ItemType.DIARY.value : "日记",
        ItemType.LEDGER.value: "账目",
    }

    @staticmethod
    def _single_token_error(value: str, message: str) -> dict[str, str] | None:
        """命令参数混入额外令牌时返回统一错误。"""
        if len(value.split()) > 1:
            return {"status": "error", "message": message}
        return None

    async def _db_get_item(self, item_id: str, owner_id: str | None = None) -> Item | None:
        """获取单个条目"""
        return await run_sync(self.db.get_item, item_id, owner_id)

    async def _db_resolve_item_id(self, item_id: str, owner_id: str) -> str:
        """把命令短标识规范为完整主键；不存在时沿用统一业务异常。"""

        resolved = await run_sync(self.db.resolve_item_id, owner_id, item_id)
        if resolved is None:
            raise ItemNotFoundException(item_id)
        return resolved

    async def _db_update_item(
        self,
        item_id: str,
        updates: dict[str, Any],
        owner_id: str,
        *,
        expected_version: int,
        operation_log: dict[str, Any] | None = None,
    ) -> None:
        """把短标识解析成完整主键后更新条目；版本对不上时抛出冲突。"""
        item_id = await self._db_resolve_item_id(item_id, owner_id)
        updated = await run_sync(
            self.db.update_item,
            item_id,
            updates,
            owner_id,
            expected_version = expected_version,
            operation_log    = operation_log,
        )
        if not updated:
            raise ItemVersionConflictException(item_id)

    async def _db_get_and_check(self, item_id: str, owner_id: str) -> Item:
        """校验所有者并区分条目缺失与软删除。"""
        item = await self._db_get_item(item_id, owner_id)

        if not item:
            raise ItemNotFoundException(item_id)

        if item.deleted:
            raise ItemAlreadyDeletedException(item_id)

        return item

    @classmethod
    def _item_type_label(cls, item_type: str) -> str:
        return cls._ITEM_TYPE_LABELS.get(item_type, "其他条目")

    @classmethod
    def _build_wrong_type_message(
        cls, query_id: str, expected_label: str, item: Item
    ) -> dict[str, Any]:
        type_label = cls._item_type_label(item.type.value)
        if isinstance(item, DiaryItem) and item.diary_date:
            command = f"/pendo diary view {item.display_id} 或 /pendo diary view {item.diary_date}"
        else:
            command = f"/pendo {'todo' if item.type is ItemType.TASK else item.type.value} view {item.display_id}"
        return {
            "status" : "success",
            "message": f"💡 {query_id} 不是{expected_label}ID，它属于{type_label}\n\n请使用 {command}",
        }

    async def _typed_item(
        self,
        item_id: str,
        owner_id: str,
        expected: type[TItem],
        *,
        one_id_message: str | None = None,
    ) -> TItem | dict[str, Any]:
        """验证归属、删除状态和条目类型，类型不符时给出实际条目的查看命令。

        给出 ``one_id_message`` 时，``item_id`` 里混入多个词就回这条错误。
        """
        if one_id_message and (error := self._single_token_error(item_id, one_id_message)):
            return error
        item = await self._db_get_and_check(item_id, owner_id)
        if not isinstance(item, expected):
            return self._build_wrong_type_message(
                item_id, self._item_type_label(expected.type.value), item
            )
        return item

    async def _db_update_with_log(
        self,
        item_id: str,
        updates: dict[str, Any],
        owner_id: str,
        action: str,
        expected_version: int,
    ) -> None:
        """在同一事务写入版本化变更和可撤销的编辑快照。"""
        # 旧值和版本由 Database.update_item 在实际写事务中从同一行读取。
        await self._db_update_item(
            item_id,
            updates,
            owner_id,
            expected_version = expected_version,
            operation_log    = {
                "user_id"  : owner_id,
                "action"   : action,
                "item_type": updates.get("type", "unknown"),
                "details"  : {"updates": updates},
            },
        )
        log.info(LogEvent("item.updated", user_id=owner_id, item_id=item_id, action=action))

    async def _db_soft_delete_with_log(
        self, item_id: str, owner_id: str, item_type: str = "unknown"
    ) -> None:
        """软删除归属于该用户的条目并记录操作。"""
        item_id = await self._db_resolve_item_id(item_id, owner_id)
        await run_sync(
            self.db.delete_item,
            item_id,
            owner_id      = owner_id,
            operation_log = {
                "user_id"  : owner_id,
                "action"   : "delete",
                "item_type": item_type,
                "item_id"  : item_id,
                "details"  : {"soft_delete": True},
            },
        )

        log.info(
            LogEvent("item.soft_deleted", user_id=owner_id, item_id=item_id, item_type=item_type)
        )

    async def _delete_category(
        self, owner_id: str, category: str, item_type: ItemType
    ) -> dict[str, Any]:
        """按所有者选择本分类条目，在一次数据库事务中软删除并记录撤销日志。"""
        kind  = item_type.value
        label = self._item_type_label(kind)
        ids   = await run_sync(self.db.get_item_ids, owner_id, {"type": kind, "category": category})
        if not ids:
            return {"status": "success", "message": f"📂 分类 {category} 下没有{label}"}
        count = await run_sync(
            self.db.batch_soft_delete,
            ids,
            owner_id,
            item_type        = kind,
            operation_action = f"delete_{kind}",
        )
        return {
            "status" : "success",
            "message": f"🗑️ 已删除分类 {category} 下的 {count} 个{label}\n\n{PendoConfig.UNDO_HINT}",
        }

    async def _db_create_with_log(self, item: Item, owner_id: str, action: str = "create") -> str:
        """在同一事务创建条目并审计其初始字段。"""
        item_type = item.type.value
        item_id   = cast(
            str,
            await run_sync(
                self.db.insert_item,
                item,
                operation_log={
                    "user_id"  : owner_id,
                    "action"   : action,
                    "item_type": item_type,
                    "details"  : {"item_data": item.to_dict()},
                },
            ),
        )

        log.info(LogEvent("item.created", user_id=owner_id, item_id=item_id, item_type=item_type))

        return item_id
