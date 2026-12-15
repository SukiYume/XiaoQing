"""领养、状态、喂食、清洁、玩耍和作息等基础命令。"""

from ..models import Pet
from ..services.database import Database
from ..services.pet_service import PetService
from ..services.user_service import UserService
from ..utils.formatters import format_pet_card, format_status_text
from . import split_first_word


def with_pet_name(pet: Pet, message: str) -> str:
    return f"🐾 {pet.name}\n{message}"


def action_reply(pet: Pet, success: bool, message: str) -> tuple[bool, str]:
    """照料动作的回复：带宠物名，成功时附上照料提醒。"""
    if success:
        message = f"{message}\n\n{format_status_text(pet)}"
    return success, with_pet_name(pet, message)


def _private_access_error(db: Database, user_id: str, group_id: int) -> str | None:
    """私聊命令选定群之后检查该群的开关和这个人的封禁；群聊由主入口在分派前检查。"""

    if not db.get_group_config(group_id).enabled:
        return "🚫 宠物系统在该群尚未启用"
    user = db.get_user(user_id, group_id)
    if user is not None and user.is_banned_active():
        return "⛔ 你已被封禁，无法使用宠物系统"
    return None


def resolve_pet_for_self_command(
    db: Database,
    user_id: str,
    group_id: int,
    args: str,
    command_name: str,
    *,
    takes_args: bool = True,
) -> tuple[Pet, int, str] | str:
    """选出本次命令作用的宠物，返回 (宠物, 群键, 其余参数)；不能执行时返回提示文本。

    私聊里参数可以先写群号；只在一个群有宠物时不用写。群聊的开关和封禁由主入口在分派前检查，
    私聊到选出宠物才知道是哪个群，在这里检查。``takes_args`` 为假时，群号之外不能再有参数。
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
        if error := _private_access_error(db, user_id, pet.group_id):
            return error

    if not takes_args and args.strip():
        return f"{command_name}命令不接受额外参数\n用法: /宠物 {command_name} [群号]"
    return pet, pet.group_id, args


def handle_adopt(user_id: str, group_id: int, args: str, db: Database) -> tuple[bool, str]:
    name = args.strip()
    if not name:
        return False, "请提供宠物名字\n用法: /宠物 领养 <名字>"
    return PetService(db).adopt_pet(user_id, group_id, name)


def handle_status(user_id: str, group_id: int, args: str, db: Database) -> tuple[bool, str]:
    """群聊里看自己的宠物；私聊带群号时看那个群的宠物，不带时列出各个能用的群里的宠物。"""
    requested_group = args.strip()
    private_group   = group_id == 0 and bool(requested_group)
    if private_group:
        requested_group_id = db.find_group(requested_group)
        if requested_group_id is None:
            return False, "请填写可用群地址\n用法: /宠物 状态 [群号]"
        group_id = requested_group_id
    elif group_id != 0 and requested_group:
        return False, "群聊中不接受额外参数\n用法: /宠物 状态"

    pet = db.get_pet(user_id, group_id)
    if (
        pet is not None
        and private_group
        and (error := _private_access_error(db, user_id, group_id))
    ):
        return False, error
    if pet is None:
        if group_id == 0:
            # 和私聊选定群一样，跳过停用的群和本人被封禁的群；都跳过时回复第一个群的原因
            pets    = db.get_pets_by_user(user_id)
            errors  = [_private_access_error(db, user_id, user_pet.group_id) for user_pet in pets]
            visible = [
                user_pet for user_pet, error in zip(pets, errors, strict=True) if error is None
            ]
            if visible:
                user_service = UserService(db)
                cards        = []
                for user_pet in visible:
                    user = user_service.get_or_create_user(user_id, user_pet.group_id)
                    cards.append(
                        f"🏠 群 {db.group_label(user_pet.group_id)}\n{format_pet_card(user_pet, user)}"
                    )
                return True, "你在这些群里领养了宠物：\n\n" + "\n\n".join(cards)
            if pets:
                return False, next(error for error in errors if error is not None)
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
    user_id: str, group_id: int, args: str, db: Database, *, spam_decay_factor: float
) -> tuple[bool, str]:
    selected = resolve_pet_for_self_command(db, user_id, group_id, args, "喂食")
    if isinstance(selected, str):
        return False, selected
    pet, resolved_group_id, resolved_args = selected

    user_service = UserService(db)
    user         = user_service.get_or_create_user(user_id, resolved_group_id)

    pet_service = PetService(db)
    success, message = pet_service.feed_pet(
        pet, user, resolved_args.strip(), spam_decay_factor=spam_decay_factor
    )

    return action_reply(pet, success, message)


def handle_clean(
    user_id: str, group_id: int, args: str, db: Database, *, spam_decay_factor: float
) -> tuple[bool, str]:
    selected = resolve_pet_for_self_command(db, user_id, group_id, args, "清洁", takes_args=False)
    if isinstance(selected, str):
        return False, selected
    pet, resolved_group_id, _ = selected

    pet_service  = PetService(db)
    user_service = UserService(db)
    user         = user_service.get_or_create_user(user_id, resolved_group_id)

    success, message = pet_service.clean_pet(pet, user, spam_decay_factor=spam_decay_factor)

    return action_reply(pet, success, message)


def handle_play(
    user_id: str, group_id: int, args: str, db: Database, *, spam_decay_factor: float
) -> tuple[bool, str]:
    selected = resolve_pet_for_self_command(db, user_id, group_id, args, "玩耍", takes_args=False)
    if isinstance(selected, str):
        return False, selected
    pet, resolved_group_id, _ = selected

    pet_service  = PetService(db)
    user_service = UserService(db)
    user         = user_service.get_or_create_user(user_id, resolved_group_id)

    success, message = pet_service.play_with_pet(pet, user, spam_decay_factor=spam_decay_factor)

    return action_reply(pet, success, message)


def handle_sleep(user_id: str, group_id: int, args: str, db: Database) -> tuple[bool, str]:
    selected = resolve_pet_for_self_command(db, user_id, group_id, args, "睡觉", takes_args=False)
    if isinstance(selected, str):
        return False, selected
    pet = selected[0]

    success, message = PetService(db).sleep_pet(pet)

    return success, with_pet_name(pet, message)


def handle_wake(user_id: str, group_id: int, args: str, db: Database) -> tuple[bool, str]:
    selected = resolve_pet_for_self_command(db, user_id, group_id, args, "起床", takes_args=False)
    if isinstance(selected, str):
        return False, selected
    pet = selected[0]

    success, message = PetService(db).wake_pet(pet)

    return action_reply(pet, success, message)
