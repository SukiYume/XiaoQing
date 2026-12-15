"""供 Pendo 各 Handler 复用的用户时区读取、条目读取、类型核对和写入。"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar, cast
from zoneinfo import ZoneInfo

from core.sdk.interfaces import PluginContextProtocol
from core.sdk.plugin_base import run_sync
from core.shared.log import LogEvent

from ..config import PendoConfig
from ..core.exceptions import ItemNotFoundException
from ..models.item import DiaryItem, Item, ItemType
from ..services import item_operations
from .error_handlers import error_result
from .formatters import TYPE_LABELS
from .time_utils import TimezoneHelper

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

    db: Database

    async def _user_zone(self, user_id: str) -> ZoneInfo:
        """用户时区；设置在工作线程里读，数据库加锁等待时不占住事件循环。"""
        return cast(ZoneInfo, await run_sync(TimezoneHelper.get_user_timezone, user_id, self.db))

    @staticmethod
    def _single_token_error(value: str, message: str) -> dict[str, str] | None:
        """命令参数混入额外令牌时返回统一错误。"""
        if len(value.split()) > 1:
            return {"status": "error", "message": message}
        return None

    @staticmethod
    def _build_wrong_type_message(query_id: str, expected: ItemType, item: Item) -> dict[str, Any]:
        if isinstance(item, DiaryItem) and item.diary_date:
            command = f"/pendo diary view {item.display_id} 或 /pendo diary view {item.diary_date}"
        else:
            command = f"/pendo {'todo' if item.type is ItemType.TASK else item.type.value} view {item.display_id}"
        return {
            "status": "success",
            "message": (
                f"💡 {query_id} 不是{TYPE_LABELS[expected.value]}ID，"
                f"它属于{TYPE_LABELS[item.type.value]}\n\n请使用 {command}"
            ),
        }

    async def _typed_item(
        self,
        item_id: str,
        owner_id: str,
        expected: type[TItem],
        *,
        one_id_message: str | None  = None,
        missing_message: str | None = None,
    ) -> TItem | dict[str, Any]:
        """读取所有者的 ``expected`` 类条目，类型不符时给出实际条目的查看命令。

        给出 ``one_id_message`` 时，``item_id`` 里混入多个词就回这条错误。软删除的条目读不到，
        和不存在一样：给出 ``missing_message`` 时回这条错误，否则抛出 ``ItemNotFoundException``。
        """
        if one_id_message and (error := self._single_token_error(item_id, one_id_message)):
            return error
        item = await run_sync(self.db.get_item, item_id, owner_id)
        if item is None and missing_message is not None:
            return error_result(missing_message)
        if item is None:
            raise ItemNotFoundException(item_id)
        if not isinstance(item, expected):
            return self._build_wrong_type_message(item_id, expected.type, item)
        return item

    async def _create_item(self, user_id: str, item_type: ItemType, fields: dict[str, Any]) -> Item:
        item = await run_sync(item_operations.create_item, self.db, user_id, item_type, fields)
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
        label = TYPE_LABELS[kind]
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
