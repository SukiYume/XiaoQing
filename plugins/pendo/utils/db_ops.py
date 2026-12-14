"""供 Pendo 各 Handler 复用的条目读取、类型核对和写入。"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, TypeVar, cast

from core.sdk.interfaces import PluginContextProtocol
from core.sdk.plugin_base import run_sync
from core.shared.log import LogEvent

from ..config import PendoConfig
from ..core.exceptions import ItemAlreadyDeletedException, ItemNotFoundException
from ..models.item import DiaryItem, Item, ItemType
from ..services import item_operations

if TYPE_CHECKING:
    from ..services.db import Database

TItem = TypeVar("TItem", bound=Item)

log = logging.getLogger(__name__)

# 插件进程只维护一个数据库实例；运行时上下文和 Handler 共用该所有权入口。
_db_singleton: Database | None = None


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
    """依赖 ``self.db``，在工作线程里读写条目。"""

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

    async def _create_item(
        self, user_id: str, item_type: ItemType, fields: dict[str, Any], group_id: int | str | None
    ) -> Item:
        item = await run_sync(
            item_operations.create_item, self.db, user_id, item_type, fields, group_id=group_id
        )
        log.info(
            LogEvent("item.created", user_id=user_id, item_id=item.id, item_type=item_type.value)
        )
        return cast(Item, item)

    async def _update_item(self, item: TItem, changes: dict[str, Any]) -> TItem | None:
        """写入修改并返回新内容，没有变化时返回 ``None``。"""
        updated = await run_sync(item_operations.update_item, self.db, item, changes)
        if updated is not None:
            log.info(
                LogEvent(
                    "item.updated",
                    user_id   = item.owner_id,
                    item_id   = item.id,
                    item_type = item.type.value,
                )
            )
        return cast(TItem | None, updated)

    async def _delete_item(self, item: Item) -> None:
        await run_sync(item_operations.delete_item, self.db, item)
        log.info(
            LogEvent(
                "item.soft_deleted",
                user_id   = item.owner_id,
                item_id   = item.id,
                item_type = item.type.value,
            )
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
