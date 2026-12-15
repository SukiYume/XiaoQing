"""装扮商店与交易市场命令。"""

import re

from core.sdk.args import parse_int
from core.sdk.router import CommandCatalogNode

from ..models.pet import DRESS_SLOT_FIELDS
from ..services.admin_service import log_admin_operation
from ..services.database import Database
from ..services.item_service import ITEMS
from ..utils.constants import DEFAULT_DRESS_ITEMS, TRADE_CONFIG
from . import split_first_word, subcommand_name

# ──────────────────── 装扮系统 ────────────────────


def handle_dress(
    user_id: str, group_id: int, args: str, db: Database, *, catalog: CommandCatalogNode
) -> tuple[bool, str]:
    """按 ``catalog``（``dress`` 的命令目录）分发装扮查看、购买、穿戴和卸下操作。"""
    if not args.strip():
        return True, (
            "👗 装扮系统\n\n"
            "• /宠物 装扮 查看 - 查看当前装扮\n"
            "• /宠物 装扮 商店 - 查看装扮商店\n"
            "• /宠物 装扮 购买 <装扮ID> - 购买装扮\n"
            "• /宠物 装扮 穿戴 <装扮ID> - 穿戴装扮\n"
            "• /宠物 装扮 卸下 <槽位> - 卸下装扮"
        )

    word, rest = split_first_word(args)
    action = subcommand_name(catalog, word)

    if action == "view":
        if rest.strip():
            return False, "查看装扮不接受额外参数\n用法: /宠物 装扮 查看"
        return _dress_view(user_id, group_id, db)
    if action == "shop":
        if rest.strip():
            return False, "装扮商店不接受额外参数\n用法: /宠物 装扮 商店"
        return _dress_shop()
    if action == "buy":
        return _dress_buy(user_id, group_id, rest, db)
    if action == "equip":
        return _dress_equip(user_id, group_id, rest, db)
    if action == "unequip":
        return _dress_unequip(user_id, group_id, rest, db)
    return False, "未知装扮命令\n用法: /宠物 装扮 <查看|商店|购买|穿戴|卸下>"


def _dress_view(user_id: str, group_id: int, db: Database) -> tuple[bool, str]:
    pet = db.get_pet(user_id, group_id)
    if pet is None:
        return False, "你还没有宠物"

    lines = [f"👗 {pet.name}的装扮", ""]
    for slot_name, item_id in pet.get_dress_slots().items():
        item = DEFAULT_DRESS_ITEMS.get(item_id) if item_id else None
        if item is None:
            lines.append(f"• {slot_name}: 无")
            continue
        lines.append(f"• {slot_name}: {item['name']} ({item['rarity'].value})")

    bonus = pet.get_dress_mood_bonus()
    lines.extend(("", f"总心情加成: +{bonus}"))

    owned = db.get_dress_inventory(user_id, group_id)
    if owned:
        lines.extend(("", "📦 已拥有的装扮:"))
        for item_id in owned:
            item      = DEFAULT_DRESS_ITEMS.get(item_id)
            item_name = item["name"] if item is not None else "未知道具"
            lines.append(f"  • [{item_id}] {item_name}")

    return True, "\n".join(lines)


def _dress_shop() -> tuple[bool, str]:
    by_slot: dict[str, list[tuple[str, dict]]] = {}
    for item_id, item in DEFAULT_DRESS_ITEMS.items():
        slot_name = item["slot"].value
        by_slot.setdefault(slot_name, []).append((item_id, item))

    lines = ["👗 装扮商店", "", "使用 /宠物 装扮 购买 <ID> 购买", ""]
    for slot_name, items in by_slot.items():
        lines.append(f"📌 {slot_name}")
        for item_id, item in items:
            currency   = item.get("currency", "coins")
            price_icon = "💰" if currency == "coins" else "❤️"
            price_text = f"{item['price']}金币" if currency == "coins" else f"{item['price']}友情点"
            lines.append(
                f"  • [{item_id}] {item['name']} ({item['rarity'].value}) - "
                f"{price_icon}{price_text} | +{item['mood_bonus']}心情"
            )
        lines.append("")
    return True, "\n".join(lines)


def _dress_buy(user_id: str, group_id: int, item_id: str, db: Database) -> tuple[bool, str]:
    item_id = item_id.strip()
    if not item_id:
        return False, "请指定装扮ID\n用法: /宠物 装扮 购买 <装扮ID>"

    if item_id not in DEFAULT_DRESS_ITEMS:
        return False, f"装扮 '{item_id}' 不存在"

    item     = DEFAULT_DRESS_ITEMS[item_id]
    currency = item.get("currency", "coins")
    price    = item["price"]
    success, reason = db.purchase_dress_atomic(user_id, group_id, item_id, currency, price)
    if not success:
        if reason == "余额不足":
            reason = "友情点不足" if currency == "friendship" else "金币不足"
        return False, reason
    cost_msg = f"{price}友情点" if currency == "friendship" else f"{price}金币"

    return (
        True,
        f"✅ 购买成功！花费{cost_msg}，获得 {item['name']}\n使用 /宠物 装扮 穿戴 {item_id} 穿戴",
    )


def _dress_equip(user_id: str, group_id: int, item_id: str, db: Database) -> tuple[bool, str]:
    item_id = item_id.strip()
    if not item_id:
        return False, "请指定装扮ID"

    if item_id not in DEFAULT_DRESS_ITEMS:
        return False, f"装扮 '{item_id}' 不存在"

    owned = db.get_dress_inventory(user_id, group_id)
    if item_id not in owned:
        return False, "你还没有这个装扮，请先购买"

    pet = db.get_pet(user_id, group_id)
    if pet is None:
        return False, "你还没有宠物"

    item = DEFAULT_DRESS_ITEMS[item_id]
    slot = item["slot"].value
    setattr(pet, DRESS_SLOT_FIELDS[slot], item_id)
    if not db.update_pet(pet):
        return False, "穿戴失败，请稍后重试"
    return True, f"✅ 已穿戴 {item['name']}（{slot}）"


def _dress_unequip(user_id: str, group_id: int, slot_name: str, db: Database) -> tuple[bool, str]:
    slot_name = slot_name.strip()
    pet       = db.get_pet(user_id, group_id)
    if pet is None:
        return False, "你还没有宠物"

    if slot_name not in DRESS_SLOT_FIELDS:
        return False, f"无效槽位，可用: {', '.join(DRESS_SLOT_FIELDS)}"

    attr = DRESS_SLOT_FIELDS[slot_name]
    if getattr(pet, attr) is None:
        return False, f"{slot_name}槽位没有装扮"

    setattr(pet, attr, None)
    if not db.update_pet(pet):
        return False, "卸下失败，请稍后重试"
    return True, f"✅ 已卸下{slot_name}装扮"


# ──────────────────── 交易市场 ────────────────────


def handle_trade(
    user_id: str, group_id: int, args: str, db: Database, *, catalog: CommandCatalogNode
) -> tuple[bool, str]:
    """按 ``catalog``（``trade`` 的命令目录）分发交易市场的查询、挂单、购买和撤单操作。"""
    config = db.get_group_config(group_id)
    if not config.trade_enabled:
        return (
            False,
            "⚠️ 本群尚未开启交易功能\n管理员可使用: /宠物 管理 配置 设置 trade_enabled true",
        )

    if not args.strip():
        return True, (
            "🏪 交易市场\n\n"
            "• /宠物 交易 列表 - 查看挂单\n"
            "• /宠物 交易 挂单 <道具ID> <数量> <价格> - 上架\n"
            "• /宠物 交易 购买 <订单号> - 购买\n"
            "• /宠物 交易 撤单 <订单号> - 撤销\n"
            f"  交易税率: {int(TRADE_CONFIG['tax_rate'] * 100)}%"
        )

    word, rest = split_first_word(args)
    action = subcommand_name(catalog, word)

    if action == "list":
        if rest.strip():
            return False, "交易列表不接受额外参数\n用法: /宠物 交易 列表"
        return _trade_list(group_id, db)
    if action == "sell":
        return _trade_sell(user_id, group_id, rest, db)
    if action == "buy":
        return _trade_buy(user_id, group_id, rest, db)
    if action == "cancel":
        return _trade_cancel(user_id, group_id, rest, db)
    return False, "未知交易命令"


def _trade_list(group_id: int, db: Database) -> tuple[bool, str]:
    listings = db.get_active_listings(group_id)
    if not listings:
        return True, "🏪 当前没有挂单"

    lines = ["🏪 交易市场", ""]
    for listing in listings:
        item = ITEMS.get(listing["item_id"])
        name = item.name if item is not None else listing["item_id"]
        lines.append(
            f"📌 #{listing['id']} | {name} x{listing['amount']}"
            f" | {listing['price']}金币 | 卖家: {listing['seller_user_id']}"
        )
    return True, "\n".join(lines)


def _trade_sell(user_id: str, group_id: int, args: str, db: Database) -> tuple[bool, str]:
    match = re.fullmatch(r"(\S+)\s+([1-9]\d*)\s+([1-9]\d*)", args.strip())
    if not match:
        return False, "格式错误\n用法: /宠物 交易 挂单 <道具ID> <数量> <价格>"

    item_id, amount, price = match.group(1), int(match.group(2)), int(match.group(3))

    if price < TRADE_CONFIG["min_price"] or price > TRADE_CONFIG["max_price"]:
        return False, f"价格范围: {TRADE_CONFIG['min_price']} ~ {TRADE_CONFIG['max_price']}"

    if not db.create_trade_listing_atomic(
        user_id,
        group_id,
        item_id,
        amount,
        price,
        TRADE_CONFIG["listing_expire_hours"],
        TRADE_CONFIG["max_listings"],
    ):
        return False, "背包数量不足、挂单已达上限或创建失败"

    # 交易状态改变后写入管理员审计日志，便于追溯资产流转。
    log_admin_operation(
        db, group_id, user_id, "TRADE_SELL", f"挂单:{item_id}x{amount} 售价{price}金币"
    )

    return True, f"✅ 挂单成功！{item_id} x{amount} 售价{price}金币"


def _trade_buy(user_id: str, group_id: int, args: str, db: Database) -> tuple[bool, str]:
    listing_id = parse_int(args.strip(), minimum=1)
    if listing_id is None:
        return False, "请指定订单号\n用法: /宠物 交易 购买 <订单号>"

    _success, listing = db.purchase_trade_listing(
        listing_id, user_id, group_id, TRADE_CONFIG["tax_rate"]
    )
    if isinstance(listing, str):
        return False, listing

    # 成交后记录买卖双方与金额，保持经济变更可追溯。
    log_admin_operation(
        db,
        group_id,
        user_id,
        "TRADE_BUY",
        f"购买订单#{listing_id} {listing['item_id']}x{listing['amount']} 花费{listing['price']}金币",
        target_user_id=str(listing["seller_user_id"]),
    )

    return True, (
        f"✅ 购买成功！获得 {listing['item_id']} x{listing['amount']} "
        f"花费{listing['price']}金币（税{listing['tax']}）"
    )


def _trade_cancel(user_id: str, group_id: int, args: str, db: Database) -> tuple[bool, str]:
    listing_id = parse_int(args.strip(), minimum=1)
    if listing_id is None:
        return False, "请指定订单号"

    listing = db.get_listing_by_id(listing_id, group_id)
    if not listing:
        return False, "订单不存在"

    if listing["seller_user_id"] != user_id:
        return False, "只能撤销自己的挂单"
    if not db.cancel_trade_listing(listing_id, user_id, group_id):
        return False, "撤单失败"

    # 撤单成功后记录审计事件；失败操作不写成已完成交易。
    log_admin_operation(
        db,
        listing["group_id"],
        user_id,
        "TRADE_CANCEL",
        f"撤单#{listing_id} {listing['item_id']}x{listing['amount']}",
    )

    return True, "✅ 已撤单，道具已退还"
