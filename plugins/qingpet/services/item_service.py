"""内置道具查询与购买。"""

from collections.abc import Mapping
from types import MappingProxyType

from ..models import Item
from ..utils.constants import DEFAULT_ITEMS
from .database import Database

# 内置道具，键是规范 ID。
ITEMS: Mapping[str, Item] = MappingProxyType(
    {
        item_id: Item(
            name          = data["name"],
            item_type     = data["type"],
            rarity        = data["rarity"],
            price         = data["price"],
            hunger_gain   = data.get("hunger_gain", 0),
            mood_gain     = data.get("mood_gain", 0),
            health_gain   = data.get("health_gain", 0),
            clean_gain    = data.get("clean_gain", 0),
            exp_gain      = data.get("exp_gain", 0),
            intimacy_gain = data.get("intimacy_gain", 0),
            trustee_hours = data.get("trustee_hours", 0),
        )
        for item_id, data in DEFAULT_ITEMS.items()
    }
)


def resolve_item(identifier: str) -> tuple[str, Item] | None:
    """优先按 ID、再按中文名称解析道具。"""
    item = ITEMS.get(identifier)
    if item is not None:
        return identifier, item
    for item_id, candidate in ITEMS.items():
        if candidate.name == identifier:
            return item_id, candidate
    return None


def buy_item(
    db: Database, user_id: str, group_id: int, identifier: str, amount: int
) -> tuple[bool, str]:
    """解析道具后，以单个数据库事务完成扣款与入库；``amount`` 由命令入口校验。"""
    resolved = resolve_item(identifier)
    if resolved is None:
        return False, f"商品 '{identifier}' 不存在\n使用 /宠物 商店 查看可购买的道具"
    item_id, item = resolved

    total_cost = item.price * amount
    success, current_coins = db.purchase_item_atomic(user_id, group_id, item_id, amount, total_cost)
    if success:
        return True, f"购买成功！花费{total_cost}金币，获得{amount}个{item.name}"
    if current_coins >= 0:
        return False, f"金币不足，需要{total_cost}金币，当前{current_coins}金币"
    return False, "购买失败"
