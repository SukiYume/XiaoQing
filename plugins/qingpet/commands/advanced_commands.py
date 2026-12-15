"""训练、召回、道具、社交、任务、小游戏与展示会等进阶宠物命令。"""

import re

from core.sdk.args import parse_int
from core.sdk.router import CommandCatalogNode, CommandInvocation

from ..services.database import Database
from ..services.item_service import ITEMS, buy_item, resolve_item
from ..services.pet_service import PetService
from ..services.social_service import SocialService
from ..services.user_service import UserService
from ..utils import local_time_text
from ..utils.constants import COOLDOWN_TIMES, DAILY_LIMITS, PET_SHOW_CONFIG, ItemType
from ..utils.formatters import RANKING_TYPES, format_ranking_list, rank_label
from ..utils.validators import validate_item_amount
from . import parse_target_user, split_first_word, subcommand_name
from .basic_commands import action_reply, resolve_pet_for_self_command, with_pet_name

_TRAINING_TYPES = {
    "体力"       : "strength",
    "strength" : "strength",
    "敏捷"       : "agility",
    "agility"  : "agility",
    "智力"       : "intellect",
    "intellect": "intellect",
}
_EXPLORE_LOCATIONS = {
    "森林"    : "forest",
    "forest": "forest",
    "海边"    : "beach",
    "beach" : "beach",
    "山洞"    : "cave",
    "cave"  : "cave",
    "废墟"    : "ruins",
    "ruins" : "ruins",
}
_TASK_NAMES = {"feed": "喂食宠物", "clean": "清洁宠物", "play": "玩耍互动", "visit": "访问他人宠物"}


def handle_train(
    user_id: str, group_id: int, args: str, db: Database, *, spam_decay_factor: float = 1.0
) -> tuple[bool, str]:
    selected = resolve_pet_for_self_command(db, user_id, group_id, args, "训练")
    if isinstance(selected, str):
        return False, selected
    pet, resolved_group_id, resolved_args = selected

    requested_type = resolved_args.strip()
    if requested_type and requested_type not in _TRAINING_TYPES:
        return False, "无效训练类型，可用: 体力、敏捷、智力"

    user_service = UserService(db)
    user         = user_service.get_or_create_user(user_id, resolved_group_id)

    pet_service   = PetService(db)
    training_type = _TRAINING_TYPES.get(requested_type, "strength")
    success, message = pet_service.train_pet(
        pet, user, training_type=training_type, spam_decay_factor=spam_decay_factor
    )

    return action_reply(pet, success, message)


def handle_explore(
    user_id: str, group_id: int, args: str, db: Database, *, spam_decay_factor: float = 1.0
) -> tuple[bool, str]:
    selected = resolve_pet_for_self_command(db, user_id, group_id, args, "探索")
    if isinstance(selected, str):
        return False, selected
    pet, resolved_group_id, resolved_args = selected

    requested_location = resolved_args.strip()
    if requested_location and requested_location not in _EXPLORE_LOCATIONS:
        return False, "无效探索地点，可用: 森林、海边、山洞、废墟"

    user_service = UserService(db)
    user         = user_service.get_or_create_user(user_id, resolved_group_id)

    pet_service = PetService(db)
    location    = _EXPLORE_LOCATIONS.get(requested_location, "forest")
    success, message = pet_service.explore(
        pet, user, location=location, spam_decay_factor=spam_decay_factor
    )

    return action_reply(pet, success, message)


def handle_treat(user_id: str, group_id: int, args: str, db: Database) -> tuple[bool, str]:
    selected = resolve_pet_for_self_command(db, user_id, group_id, args, "治疗")
    if isinstance(selected, str):
        return False, selected
    pet, resolved_group_id, resolved_args = selected

    resolved_item = resolve_item(resolved_args.strip() or "medicine")
    if resolved_item is None:
        return False, "该药品不存在"
    item_id, item = resolved_item

    if item.item_type != ItemType.MEDICINE:
        return False, "该道具不是药品，不能用于治疗"

    result = db.treat_pet_atomic(
        user_id,
        resolved_group_id,
        pet.id,
        item_id,
        health_gain      = item.health_gain,
        clean_gain       = item.clean_gain,
        daily_limit      = DAILY_LIMITS["treat"],
        cooldown_seconds = COOLDOWN_TIMES["treat"],
    )
    if result.success and result.pet is not None:
        return action_reply(result.pet, True, f"治疗成功！恢复了{item.health_gain}健康值")
    if result.remaining > 0:
        return False, with_pet_name(pet, f"治疗冷却中，请等待{result.remaining}秒")
    return False, with_pet_name(pet, result.reason)


def handle_recall(user_id: str, group_id: int, args: str, db: Database) -> tuple[bool, str]:
    """召回旅行中的宠物。"""
    selected = resolve_pet_for_self_command(db, user_id, group_id, args, "召回", takes_args=False)
    if isinstance(selected, str):
        return False, selected
    pet, resolved_group_id, _ = selected

    user = UserService(db).get_or_create_user(user_id, resolved_group_id)
    return PetService(db).recall_pet(pet, user)


def handle_backpack(user_id: str, group_id: int, args: str, db: Database) -> tuple[bool, str]:
    if args.strip():
        return False, "背包命令不接受额外参数\n用法: /宠物 背包"
    inventory = db.get_or_create_inventory(user_id, group_id)
    if not inventory.items:
        return True, "你的背包是空的\n使用 /宠物 商店 查看可购买的道具"

    items_list: list[str] = []
    for item_id, count in inventory.items.items():
        item = ITEMS.get(item_id)
        if item is not None:
            items_list.append(f"• {item.name} x{count} ({item.rarity.value})")
        else:
            # 背包里可能有已下架的道具；保留可见性，便于管理员排查数据。
            items_list.append(f"• [{item_id}] 未知道具 x{count}")

    return True, "📦 背包内容\n\n" + "\n".join(items_list)


def handle_shop(user_id: str, group_id: int, args: str, db: Database) -> tuple[bool, str]:
    if args.strip():
        return False, "商店命令不接受额外参数\n用法: /宠物 商店"
    shop_list: list[str] = []
    for item_id, item in ITEMS.items():
        effects: list[str] = []
        if item.hunger_gain > 0:
            effects.append(f"+{item.hunger_gain}饥饿")
        if item.mood_gain > 0:
            effects.append(f"+{item.mood_gain}心情")
        if item.health_gain > 0:
            effects.append(f"+{item.health_gain}健康")
        if item.clean_gain > 0:
            effects.append(f"+{item.clean_gain}清洁")
        if item.exp_gain > 0:
            effects.append(f"+{item.exp_gain}经验")
        if item.trustee_hours > 0:
            effects.append(f"托管{item.trustee_hours}h")
        effect_str = " ".join(effects) if effects else "特殊道具"
        shop_list.append(
            f"• [{item_id}] {item.name} ({item.rarity.value}) - {item.price}金币\n  效果: {effect_str}"
        )

    return True, "🛒 道具商店\n\n使用 /宠物 购买 <道具ID/名字> [数量] 购买\n\n" + "\n\n".join(
        shop_list
    )


def handle_buy(user_id: str, group_id: int, args: str, db: Database) -> tuple[bool, str]:
    parts = args.strip().split()
    if not parts:
        return False, "请指定要购买的道具\n用法: /宠物 购买 <道具名> [数量]"
    if len(parts) > 2:
        return False, "参数过多\n用法: /宠物 购买 <道具名> [数量]"

    item_id = parts[0]
    amount  = 1
    if len(parts) == 2:
        parsed_amount = parse_int(parts[1])
        if parsed_amount is None:
            return False, "数量必须是整数"
        amount = parsed_amount
    UserService(db).get_or_create_user(user_id, group_id)
    valid, message = validate_item_amount(amount)
    if not valid:
        return False, message
    return buy_item(db, user_id, group_id, item_id, amount)


def handle_use(user_id: str, group_id: int, args: str, db: Database) -> tuple[bool, str]:
    """使用加速卡、托管券或玩具。"""
    selected = resolve_pet_for_self_command(db, user_id, group_id, args, "使用")
    if isinstance(selected, str):
        return False, selected
    pet, resolved_group_id, resolved_args = selected

    item_id = resolved_args.strip()
    if not item_id:
        return False, "请指定要使用的道具\n用法: /宠物 使用 <道具名>"

    user_service = UserService(db)
    user         = user_service.get_or_create_user(user_id, resolved_group_id)

    resolved_item = resolve_item(item_id)
    if resolved_item is None:
        return False, "道具不存在"
    item_id, item = resolved_item

    pet_service = PetService(db)

    if item_id == "acceleration_card":
        success, message = pet_service.use_acceleration_card(pet, user)
        return success, with_pet_name(pet, message)
    if item_id == "trusteeship_coupon":
        success, message = pet_service.use_trusteeship_coupon(pet, user)
        return success, with_pet_name(pet, message)
    if item.item_type == ItemType.TOY:
        success, message = pet_service.use_toy(pet, user, item_id)
        return success, with_pet_name(pet, message)
    return False, "该道具暂不支持手动使用"


def handle_gift(user_id: str, group_id: int, args: str, db: Database) -> tuple[bool, str]:
    match = re.fullmatch(r"(\S+)\s+(\S+)(?:\s+([1-9]\d*))?", args.strip())
    if not match or not (target_user_id := parse_target_user(match.group(1))):
        return False, "格式错误\n用法: /宠物 送礼 @用户标识 <道具名> [数量]"

    item_id     = match.group(2)
    amount_text = match.group(3)
    # 超过三位的数字一定超限，不必把超长数字串转成整数；提示与 validate_item_amount 一致。
    if amount_text is not None and len(amount_text) > 3:
        return False, "单次数量不能超过99"
    amount = int(amount_text) if amount_text is not None else 1
    valid, message = validate_item_amount(amount)
    if not valid:
        return False, message

    UserService(db).get_or_create_user(user_id, group_id)
    return SocialService(db).gift_item(user_id, target_user_id, group_id, item_id, amount)


def handle_visit(
    user_id: str, group_id: int, args: str, db: Database, *, message_id: str | None = None
) -> tuple[bool, str]:
    target_user_id = parse_target_user(args)
    if target_user_id is None:
        return False, "格式错误\n用法: /宠物 互访 @用户标识"

    UserService(db).get_or_create_user(user_id, group_id)
    return SocialService(db).visit_pet(user_id, target_user_id, group_id, message_id=message_id)


def handle_view_pet(user_id: str, group_id: int, args: str, db: Database) -> tuple[bool, str]:
    """查看同群另一用户的宠物卡片。"""
    target_user_id = parse_target_user(args)
    if target_user_id is None:
        return False, "格式错误\n用法: /宠物 查看 @用户标识"

    return SocialService(db).view_pet_card(target_user_id, group_id)


def handle_like(user_id: str, group_id: int, args: str, db: Database) -> tuple[bool, str]:
    """点赞或摸摸同群另一用户的宠物。"""
    target_user_id = parse_target_user(args)
    if target_user_id is None:
        return False, "格式错误\n用法: /宠物 摸摸 @用户标识"

    return SocialService(db).like_pet(user_id, target_user_id, group_id)


def handle_message(user_id: str, group_id: int, args: str, db: Database) -> tuple[bool, str]:
    """执行宠物留言板的查看与写入操作。"""
    if not args.strip():
        return SocialService(db).get_messages(user_id, group_id)

    # 完整拆分目标与正文：正文可以换行，不能只取首行就宣称写入成功。
    match = re.fullmatch(r"(\S+)\s+(.+)", args.strip(), re.DOTALL)
    if not match or not (target_user_id := parse_target_user(match.group(1))):
        return (
            False,
            "格式错误\n用法: /宠物 留言 @用户标识 <内容>\n用法: /宠物 留言 （查看你的留言）",
        )

    return SocialService(db).leave_message(user_id, target_user_id, group_id, match.group(2))


def handle_ranking(user_id: str, group_id: int, args: str, db: Database) -> tuple[bool, str]:
    ranking_type = args.strip() or "care_score"

    if ranking_type not in RANKING_TYPES:
        return False, f"无效的排行类型\n可用类型: {', '.join(RANKING_TYPES)}"

    ranking = SocialService(db).get_ranking(group_id, ranking_type, 10)

    return True, format_ranking_list(ranking, ranking_type)


def handle_activity(
    user_id: str, group_id: int, args: str, db: Database, *, catalog: CommandCatalogNode
) -> tuple[bool, str]:
    """读取并执行持久化的群活动状态；领取按 ``catalog``（``activity`` 的命令目录）认。"""
    requested = args.strip()
    if requested:
        parts = requested.split()
        if subcommand_name(catalog, parts[0]) != "claim":
            return False, "未知活动命令\n用法: /宠物 活动 [领取 <活动ID>]"
        activity_id = parse_int(parts[1], minimum=1) if len(parts) == 2 else None
        if activity_id is None:
            return False, "用法：/宠物 活动 领取 <活动ID>"
        reward = db.claim_activity_reward(activity_id, user_id, group_id)
        if reward is None:
            return False, "活动未完成、已领取或不存在"
        return True, f"🎁 活动奖励领取成功：{reward}金币"

    activities = db.get_active_activities(group_id)
    if not activities:
        return True, "🎉 群活动\n\n当前暂无进行中的活动\n敬请期待！"

    lines = ["🎉 群活动", ""]
    for act in activities:
        current  = act["current_value"]
        target   = act["target_value"]
        reward   = act["reward_coins"]
        progress = int(current / target * 100)

        lines.append(f"📌 #{act['id']} {act['title']}")
        lines.extend((f"  进度: {current}/{target} ({progress}%)", f"  奖励: {reward}金币", ""))

    lines.append("完成后使用 /宠物 活动 领取 <活动ID>")
    return True, "\n".join(lines)


def handle_task(
    user_id: str, group_id: int, args: str, db: Database, *, command_invocation: CommandInvocation
) -> tuple[bool, str]:
    """展示每日任务；Core 解析到 ``task claim`` 时领取已完成任务的奖励。

    领不领只看 Core 解析到的节点，不从参数里认“领取”。子命令之后只剩私聊时选群的群号：
    ``任务 [群号]``、``任务 领取 [群号]``；``args`` 是 ``task`` 之后的原文。
    """
    claim    = command_invocation.node.code == "qingpet.qingpet.task.claim"
    selected = resolve_pet_for_self_command(
        db,
        user_id,
        group_id,
        command_invocation.arguments if claim else args,
        "任务 领取" if claim else "任务",
    )
    if isinstance(selected, str):
        return False, selected
    pet, resolved_group_id, resolved_args = selected
    if resolved_args.strip():
        return False, "未知任务命令\n用法: /宠物 任务 [群号]\n领取奖励: /宠物 任务 领取 [群号]"

    if claim:
        claimed_total            = 0
        claimed_tasks: list[str] = []
        for task_type, task_name in _TASK_NAMES.items():
            reward = db.claim_task_reward(user_id, resolved_group_id, task_type)
            if reward is not None:
                claimed_total += reward
                claimed_tasks.append(task_name)

        if claimed_tasks:
            return True, with_pet_name(
                pet,
                f"🎁 成功领取任务奖励！\n\n完成任务: {'、'.join(claimed_tasks)}\n获得: {claimed_total} 金币",
            )
        return True, with_pet_name(pet, "暂无可领取的任务奖励（未完成或已领取）")

    tasks         = db.get_or_create_daily_tasks(user_id, resolved_group_id)
    lines         = ["📋 每日任务", ""]
    all_completed = True
    for task in tasks:
        task_type = task["task_type"]
        current   = task["current_value"]
        target    = task["target_value"]
        reward    = task["reward_coins"]
        claimed   = task["claimed"]
        name      = _TASK_NAMES.get(task_type, task_type)

        if claimed:
            status = "✅ 已领取"
        elif current >= target:
            status = "🎁 可领取"
        else:
            status        = f"({current}/{target})"
            all_completed = False

        lines.append(f"• {name} {status} - 奖励 {reward}金币")

    lines.append("")
    if all_completed:
        lines.append("🎉 所有任务已完成！")
    else:
        lines.append("完成任务后使用 /宠物 任务 领取 来领取奖励")

    return True, with_pet_name(pet, "\n".join(lines))


def handle_group_task(
    user_id: str, group_id: int, args: str, db: Database, *, catalog: CommandCatalogNode
) -> tuple[bool, str]:
    """展示今日群任务；参数正好是 ``catalog``（``group_task`` 的命令目录）里的 claim 时领取奖励。"""
    requested = args.strip()
    claim     = subcommand_name(catalog, requested) == "claim"
    if requested and not claim:
        return False, "未知群任务命令\n用法: /宠物 群任务 [领取]"

    tasks = db.get_or_create_group_tasks(group_id)
    if claim:
        claimed: list[str] = []
        total              = 0
        for task in tasks:
            reward = db.claim_group_task_reward(user_id, group_id, task["task_type"])
            if reward is not None:
                claimed.append(task["description"])
                total += reward
        if not claimed:
            return False, "暂无可领取的群任务奖励（未完成或已领取）"
        return True, f"🎁 已领取群任务奖励：{total}金币\n" + "\n".join(claimed)
    lines = ["📋 今日群任务"]
    for task in tasks:
        done = task["current_value"] >= task["target_value"]
        lines.append(
            f"• {task['description']} {task['current_value']}/{task['target_value']} "
            f"{'🎁 可领取' if done else ''} - {task['reward_coins']}金币"
        )
    lines.append("\n完成后使用 /宠物 群任务 领取")
    return True, "\n".join(lines)


def handle_rename(user_id: str, group_id: int, args: str, db: Database) -> tuple[bool, str]:
    if not args.strip():
        return False, "请提供新名字\n用法: /宠物 改名 <新名字>"

    selected = resolve_pet_for_self_command(db, user_id, group_id, args, "改名")
    if isinstance(selected, str):
        return False, selected
    pet, _, resolved_args = selected

    new_name = resolved_args.strip()
    if not new_name:
        return False, "请提供新名字\n用法: /宠物 改名 <新名字>"

    pet_service = PetService(db)
    success, message = pet_service.rename_pet(pet, new_name)

    return success, with_pet_name(pet, message)


def handle_title(user_id: str, group_id: int, args: str, db: Database) -> tuple[bool, str]:
    """查看和管理宠物称号。"""
    if args.strip():
        return False, "称号命令不接受额外参数\n用法: /宠物 称号"
    user_service = UserService(db)
    new_titles   = user_service.check_and_award_titles(user_id, group_id)
    text         = user_service.format_titles(user_id, group_id)
    if new_titles:
        text += f"\n\n🎉 新获得称号: {'、'.join(new_titles)}"
    return True, text


def handle_minigame(
    user_id: str,
    group_id: int,
    args: str,
    db: Database,
    *,
    catalog: CommandCatalogNode,
    message_id: str | None = None,
) -> tuple[bool, str]:
    """按 ``catalog``（``game`` 的命令目录）路由宠物小游戏命令。"""
    if not args.strip():
        return True, (
            "🎮 小游戏\n\n"
            "• /宠物 游戏 猜拳 <石头/剪刀/布> - 猜拳\n"
            "• /宠物 游戏 骰子 - 骰子比大小\n"
            "• /宠物 游戏 赛跑 @用户标识 - 宠物赛跑\n"
        )

    game_type, game_args = split_first_word(args)
    game           = subcommand_name(catalog, game_type)
    social_service = SocialService(db)

    if game == "rps":
        if not game_args:
            return False, "请选择出拳\n用法: /宠物 游戏 猜拳 <石头/剪刀/布>"
        return social_service.play_rock_paper_scissors(
            user_id, group_id, game_args, message_id=message_id
        )

    if game == "dice":
        if game_args.strip():
            return False, "骰子命令不接受额外参数\n用法: /宠物 游戏 骰子"
        return social_service.play_dice(user_id, group_id, message_id=message_id)

    if game == "race":
        target_user_id = parse_target_user(game_args)
        if target_user_id is None:
            return False, "请选择对手\n用法: /宠物 游戏 赛跑 @用户标识"
        return social_service.race_pet(user_id, target_user_id, group_id, message_id=message_id)

    return False, f"未知游戏类型: {game_type}\n可用游戏: 猜拳, 骰子, 赛跑"


def handle_show(
    user_id: str, group_id: int, args: str, db: Database, *, catalog: CommandCatalogNode
) -> tuple[bool, str]:
    """展示当前比赛信息，或按 ``catalog``（``show`` 的命令目录）提交投票。"""
    if not args.strip():
        return _show_info(group_id, db)

    word, rest = split_first_word(args)

    if subcommand_name(catalog, word) == "vote":
        return _show_vote(user_id, group_id, rest, db)
    return False, "未知展示命令\n用法: /宠物 展示 [投票 <@用户标识>]"


def _show_info(group_id: int, db: Database) -> tuple[bool, str]:
    show = db.get_active_pet_show(group_id)
    if show is None:
        return True, (
            "🏆 宠物展示会\n\n当前没有进行中的展示会\n管理员可使用 /宠物 管理 公告 展示会 来开启"
        )

    votes = db.get_pet_show_votes(show["id"])
    lines = [f"🏆 {show['title']}", "", f"截止时间: {local_time_text(show['end_time'])}", ""]

    if votes:
        lines.append("当前排名:")
        for index, (target_user_id, count) in enumerate(votes.items()):
            pet  = db.get_pet(target_user_id, group_id)
            name = pet.name if pet is not None else target_user_id
            lines.append(f"{rank_label(index)} {name} ({target_user_id}) - {count}票")
    else:
        lines.append("暂无投票")

    lines.extend(
        ("", f"投票: /宠物 展示 投票 @用户标识 (每人最多{PET_SHOW_CONFIG['max_votes_per_user']}票)")
    )
    return True, "\n".join(lines)


def _show_vote(user_id: str, group_id: int, args: str, db: Database) -> tuple[bool, str]:
    target_id = parse_target_user(args)
    if target_id is None:
        return False, "格式错误\n用法: /宠物 展示 投票 @用户标识"
    if target_id == user_id:
        return False, "不能给自己投票"

    show = db.get_active_pet_show(group_id)
    if show is None:
        return False, "当前没有进行中的展示会"

    target_pet = db.get_pet(target_id, group_id)
    if target_pet is None:
        return False, "对方没有宠物"

    if not db.vote_pet_show_atomic(
        show["id"], user_id, target_id, PET_SHOW_CONFIG["max_votes_per_user"]
    ):
        return False, f"你已投满{PET_SHOW_CONFIG['max_votes_per_user']}票或投票失败"
    return True, f"✅ 成功为 {target_pet.name} 投票！"
