"""加载事件叶节点及其可选集合上下文。

事件图只把 ``items`` 行视为可调度叶节点；集合只是多节点或重复事件的分组头，
自身不参与调度。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from ..core.exceptions import AmbiguousIdentifierException
from ..models.item import EventItem

if TYPE_CHECKING:
    from .db import Database


@dataclass(slots=True)
class EventFamily:
    """一个事件叶节点或集合及其完整子节点；两者都为空表示没有找到。"""

    collection: dict[str, Any] | None = None
    leaf      : EventItem | None      = None
    children  : list[EventItem] = field(default_factory=list)


def load_event_family(db: Database, owner_id: str, event_or_collection_id: str) -> EventFamily:
    """在所有者的条目与集合中解析一次用户给的 ID，返回完整日程家庭。"""
    query         = event_or_collection_id.strip()
    item_id       = db.resolve_item_id(owner_id, query)
    collection_id = db.resolve_event_collection_id(owner_id, query)
    if item_id and collection_id:
        item_exact       = item_id.casefold() == query.casefold()
        collection_exact = collection_id.casefold() == query.casefold()
        if item_exact != collection_exact:
            if item_exact:
                collection_id = None
            else:
                item_id = None
        else:
            raise AmbiguousIdentifierException(query, [item_id, collection_id])

    item = db.get_items_by_ids(owner_id, [item_id]).get(item_id) if item_id else None
    leaf = item if isinstance(item, EventItem) else None
    if leaf is not None:
        collection_id = leaf.event_collection_id
    collection = (
        db.get_event_collections_by_ids(owner_id, [collection_id]).get(collection_id)
        if collection_id
        else None
    )
    children = db.get_collection_events(collection["id"], owner_id) if collection else []
    return EventFamily(collection, leaf, children)
