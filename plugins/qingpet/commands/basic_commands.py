"""领养、状态、喂食、清洁、玩耍和作息等基础命令。"""

from ..models import Pet
from ..services.database import Database
from ..services.pet_service import PetService
from ..services.user_service import UserService
from ..utils.formatters import format_pet_card, format_status_text
from . import split_first_word


def with_pet_name(pet: Pet, message: str) -> str:
    header = f"🐾 {pet.name}"
    if not message:
        return header
    if message.startswith(header):
        return message
    return f"{header}\n{message}"


def action_reply(pet: Pet, success: bool, message: str) -> tuple[bool, str]:
    """照料动作的回复：带宠物名，成功时附上照料提醒。"""
    if success:
        message = f"{message}\n\n{format_status_text(pet)}"
    return success, with_pet_name(pet, message)


def resolve_pet_for_self_command(
    db: Database, user_id: str, group_id: int, args: str, command_name: str
) -> tuple[Pet, int, str] | str:
    """选出本次命令作用的宠物，返回 (宠物, 群键, 其余参数)；不能执行时返回提示文本。

    私聊里参数可以先写群号；只在一个群有宠物时不用写。
    """
    if group_id != 0:
        pet = db.get_pet(user_id, group_id)
        if pet is None:
            return "你还没有宠物"
    else:
        pets = {pet.group_id: pet for pet in db.get_pets_by_user(user_id)}
        if not pets:
            return "你还没有宠物"
        groups = "、".join(db.group_label(group) for group in sorted(pets))
        choice, remaining = split_first_word(args)
        if choice.isdecimal() or ":" in choice:
            selected = db.find_group(choice)
            if selected not in pets:
                return f"未找到群 {choice} 的宠物，可用群号: {groups}"
            pet, args = pets[selected], remaining
        elif len(pets) == 1:
            (pet,) = pets.values()
        else:
            return f"私聊下请先指定群号\n用法: /宠物 {command_name} <群号> [原参数]\n可用群号: {groups}"

    if not db.get_group_config(pet.group_id).enabled:
        return "🚫 宠物系统在该群尚未启用"
    user = db.get_user(user_id, pet.group_id)
    if user is not None and user.is_banned_active():
        return "⛔ 你已被封禁，无法使用宠物系统"
    return pet, pet.group_id, args


def handle_adopt(user_id: str, group_id: int, args: str, db: Database) -> tuple[bool, str]:
    name = args.strip()
    if not name:
        return False, "请提供宠物名字\n用法: /宠物 领养 <名字>"
    return PetService(db).adopt_pet(user_id, group_id, name)


def handle_status(user_id: str, group_id: int, args: str, db: Database) -> tuple[bool, str]:
    requested_group = args.strip()
    if group_id == 0:
        if requested_group:
            requested_group_id = db.find_group(requested_group)
            if requested_group_id is None:
                return False, "请填写可用群地址\n用法: /宠物 状态 [群号]"
            group_id = requested_group_id
    elif requested_group:
        return False, "群聊中不接受额外参数\n用法: /宠物 状态"

    pet = db.get_pet(user_id, group_id)
    if pet is None:
        if group_id == 0:
            pets = db.get_pets_by_user(user_id)
            if pets:
                user_service = UserService(db)
                cards        = []
                for user_pet in pets:
                    user = user_service.get_or_create_user(user_id, user_pet.group_id)
                    cards.append(
                        f"🏠 群 {db.group_label(user_pet.group_id)}\n{format_pet_card(user_pet, user)}"
                    )
                return True, "你在这些群里领养了宠物：\n\n" + "\n\n".join(cards)
        return False, "你还没有宠物，使用 /宠物 领养 <名字> 来领养一只吧！"

    # 确保用户存在
    user_service = UserService(db)
    user         = user_service.get_or_create_user(user_id, group_id)

    # 检查并颁发称号
    new_titles = user_service.check_and_award_titles(user_id, group_id)
    # 重新获取 user 以包含新称号
    if new_titles:
        user = user_service.get_or_create_user(user_id, group_id)

    result = format_pet_card(pet, user)

    if new_titles:
        result += f"\n\n🎉 获得新称号: {'、'.join(new_titles)}"

    return True, result


def handle_feed(
    user_id: str, group_id: int, args: str, db: Database, *, spam_decay_factor: float = 1.0
) -> tuple[bool, str]:
    selected = resolve_pet_for_self_command(db, user_id, group_id, args, "喂食")
    if isinstance(selected, str):
        return False, selected
    pet, resolved_group_id, resolved_args = selected

    user_service = UserService(db)
    user         = user_service.get_or_create_user(user_id, resolved_group_id)

    item_id = resolved_args.strip() or "apple"

    pet_service = PetService(db)
    success, message = pet_service.feed_pet(pet, user, item_id, spam_decay_factor=spam_decay_factor)

    return action_reply(pet, success, message)


def handle_clean(
    user_id: str, group_id: int, args: str, db: Database, *, spam_decay_factor: float = 1.0
) -> tuple[bool, str]:
    selected = resolve_pet_for_self_command(db, user_id, group_id, args, "清洁")
    if isinstance(selected, str):
        return False, selected
    pet, resolved_group_id, resolved_args = selected
    if resolved_args.strip():
        return False, "清洁命令不接受额外参数\n用法: /宠物 清洁 [群号]"

    pet_service  = PetService(db)
    user_service = UserService(db)
    user         = user_service.get_or_create_user(user_id, resolved_group_id)

    success, message = pet_service.clean_pet(pet, user, spam_decay_factor=spam_decay_factor)

    return action_reply(pet, success, message)


def handle_play(
    user_id: str, group_id: int, args: str, db: Database, *, spam_decay_factor: float = 1.0
) -> tuple[bool, str]:
    selected = resolve_pet_for_self_command(db, user_id, group_id, args, "玩耍")
    if isinstance(selected, str):
        return False, selected
    pet, resolved_group_id, resolved_args = selected
    if resolved_args.strip():
        return False, "玩耍命令不接受额外参数\n用法: /宠物 玩耍 [群号]"

    pet_service  = PetService(db)
    user_service = UserService(db)
    user         = user_service.get_or_create_user(user_id, resolved_group_id)

    success, message = pet_service.play_with_pet(pet, user, spam_decay_factor=spam_decay_factor)

    return action_reply(pet, success, message)


def handle_sleep(user_id: str, group_id: int, args: str, db: Database) -> tuple[bool, str]:
    selected = resolve_pet_for_self_command(db, user_id, group_id, args, "睡觉")
    if isinstance(selected, str):
        return False, selected
    pet, _, resolved_args = selected
    if resolved_args.strip():
        return False, "睡觉命令不接受额外参数\n用法: /宠物 睡觉 [群号]"

    success, message = PetService(db).sleep_pet(pet)

    return success, with_pet_name(pet, message)


def handle_wake(user_id: str, group_id: int, args: str, db: Database) -> tuple[bool, str]:
    selected = resolve_pet_for_self_command(db, user_id, group_id, args, "起床")
    if isinstance(selected, str):
        return False, selected
    pet, _, resolved_args = selected
    if resolved_args.strip():
        return False, "起床命令不接受额外参数\n用法: /宠物 起床 [群号]"

    success, message = PetService(db).wake_pet(pet)

    return action_reply(pet, success, message)
