"""群宠物养成系统的命令与定时任务入口。

服务实例在插件初始化时统一创建，命令路由和定时任务复用同一组数据库服务。
群级限流在频率记录之前执行，反脚本衰减因子则随产出型操作向下传递，避免被
拒绝的请求污染计数或不同入口产生不一致的经济状态。
"""

import asyncio
import logging
import re
from collections.abc import Callable
from typing import Any

from core.sdk.delivery import ScheduledDelivery, command_result
from core.sdk.interfaces import OwnerMigration
from core.sdk.message import PluginRequest
from core.sdk.plugin_base import PluginContextProtocol, Segments, run_sync, segments
from core.sdk.public_errors import command_error, log_public_error
from core.sdk.router import (
    CommandCatalogNode,
    CommandInvocation,
    resolve_context_command_invocation,
)
from core.shared.lifecycle import DeferredCancellation, await_owned_task, to_thread_owned
from core.shared.log import LogEvent

from .commands import split_first_word
from .commands.admin_commands import (
    handle_manage_activity,
    handle_manage_announce,
    handle_manage_ban,
    handle_manage_config,
    handle_manage_delete,
    handle_manage_disable,
    handle_manage_enable,
    handle_manage_log,
    handle_manage_reset,
    handle_manage_stats,
    handle_manage_unban,
)
from .commands.advanced_commands import (
    handle_activity,
    handle_backpack,
    handle_buy,
    handle_explore,
    handle_gift,
    handle_group_task,
    handle_like,
    handle_message,
    handle_minigame,
    handle_ranking,
    handle_recall,
    handle_rename,
    handle_shop,
    handle_show,
    handle_task,
    handle_title,
    handle_train,
    handle_treat,
    handle_use,
    handle_view_pet,
    handle_visit,
)
from .commands.basic_commands import (
    handle_adopt,
    handle_clean,
    handle_feed,
    handle_play,
    handle_sleep,
    handle_status,
    handle_wake,
)
from .commands.market_commands import handle_dress, handle_trade
from .models import GroupConfig, GroupConfigReadError
from .services.database import Database
from .services.database_identity import transfer_references
from .services.pet_service import PetService
from .services.social_service import SocialService
from .utils import business_date, business_week
from .utils.constants import ANTI_SPAM_CONFIG, PET_ACTION_LABELS
from .utils.formatters import rank_label

log = logging.getLogger(__name__)

# ──────────────────── 运行期共享实例 ─────────────────────

_db_instance: Database | None = None

_pet_service   : PetService | None    = None
_social_service: SocialService | None = None

_PRIVATE_SELF_SCOPED_COMMANDS = frozenset(
    {
        "status",
        "feed",
        "clean",
        "play",
        "sleep",
        "wake",
        "train",
        "explore",
        "treat",
        "use",
        "task",
        "rename",
        "recall",
    }
)
_PRIVATE_AUTO_SCOPE_COMMANDS = frozenset(
    {
        "backpack",
        "shop",
        "buy",
        "dress",
        "gift",
        "visit",
        "view",
        "like",
        "message",
        "ranking",
        "activity",
        "trade",
        "show",
        "title",
        "game",
    }
)
_PRIVATE_ALWAYS_ALLOWED_COMMANDS = frozenset(
    {"help", "basic", "advanced", "item", "social", "gameplay", "management"}
)
_SPAM_DECAY_COMMANDS = frozenset(PET_ACTION_LABELS)
_MESSAGE_ID_COMMANDS = frozenset({"visit", "game"})
# 拿到 Core 解析结果的命令组：task 只按解析到的节点决定领不领奖励，admin 按它分派管理子命令
_INVOCATION_COMMANDS = frozenset({"admin", "task"})
_ADMIN_HANDLERS      = {
    "enable"  : handle_manage_enable,
    "disable" : handle_manage_disable,
    "config"  : handle_manage_config,
    "reset"   : handle_manage_reset,
    "delete"  : handle_manage_delete,
    "ban"     : handle_manage_ban,
    "unban"   : handle_manage_unban,
    "log"     : handle_manage_log,
    "stats"   : handle_manage_stats,
    "announce": handle_manage_announce,
    "activity": handle_manage_activity,
}

# manifest 负责保存每条命令的用法和说明；这里只维护展示分组，避免帮助文本在
# Python 与 JSON 中各写一份后逐渐漂移。每个业务命令只归入一个类别。
_HELP_CATEGORIES: dict[str, tuple[str, tuple[str, ...]]] = {
    "basic"   : ("基础照料", ("adopt", "status", "feed", "clean", "play", "sleep", "wake")),
    "advanced": ("进阶成长", ("train", "explore", "treat", "rename", "recall")),
    "item"    : ("道具与装扮", ("backpack", "shop", "buy", "use", "dress")),
    "social"  : (
        "社交互动",
        ("gift", "visit", "view", "like", "message", "ranking", "trade", "show"),
    ),
    "gameplay"  : ("任务与玩法", ("game", "task", "group_task", "title", "activity")),
    "management": ("群管理", ("admin",)),
}


def _first_mentioned_user(event: dict[str, Any]) -> str:
    message = event.get("message")
    if not isinstance(message, list):
        return ""

    for segment in message:
        if not isinstance(segment, dict):
            continue
        if segment.get("type") != "mention":
            continue
        data    = segment.get("data", {})
        account = data.get("user_id")
        if account is None:
            continue
        account_text = str(account).strip()
        if account_text:
            return account_text if account_text.isdecimal() else f"@{account_text}"

    return ""


def _extract_text_after_first_at(event: dict[str, Any]) -> str:
    message = event.get("message")
    if not isinstance(message, list):
        return ""

    at_found              = False
    text_parts: list[str] = []
    for segment in message:
        if not isinstance(segment, dict):
            continue
        seg_type = segment.get("type")
        if seg_type == "mention":
            at_found = True
            continue
        if at_found and seg_type == "text":
            part = str(segment.get("data", {}).get("text", ""))
            if part:
                text_parts.append(part)

    return "".join(text_parts).strip()


def _has_leading_user_target(text: str) -> bool:
    return bool(re.match(r"^(?:@\S+|\d+)(?:\s|$)", text.strip()))


# ──────────────────── 初始化与清理 ────────────────────


async def _open_database_owned(db_path: str) -> Database:
    """在线程中打开数据库；调用方取消时，迟到的构造结果会被关闭而不是泄漏连接。"""

    task         = asyncio.create_task(asyncio.to_thread(Database, db_path))
    cancellation = DeferredCancellation()
    try:
        database: Database = await await_owned_task(task, cancellation)
    except BaseException as exc:
        cancellation.raise_if_requested(cause=exc)
        raise
    if cancellation.error is not None:
        await to_thread_owned(database.cleanup)
        cancellation.raise_if_requested()
    return database


async def init(context: PluginContextProtocol) -> None:
    global _db_instance, _pet_service, _social_service
    if _db_instance is not None:
        await shutdown(context)
    db_path  = context.data_dir / "qingpet" / "qingpet.db"
    database = await _open_database_owned(str(db_path))
    try:
        # 启动时补结算已有周期的群。单次结算失败保留插件服务，下次调度可以重试。
        try:
            await to_thread_owned(_settle_daily_reset, database, scheduled=False)
        except Exception as exc:
            log_public_error(context, exc, component="qingpet.init.daily_reset")
        pet_service    = PetService(database)
        social_service = SocialService(database)
    except BaseException:
        await to_thread_owned(database.cleanup)
        raise
    _db_instance    = database
    _pet_service    = pet_service
    _social_service = social_service
    log.info(LogEvent("plugin.initialized"))


async def shutdown(context: PluginContextProtocol) -> None:
    global _db_instance, _pet_service, _social_service
    database        = _db_instance
    _db_instance    = None
    _pet_service    = None
    _social_service = None
    if database is not None:
        await to_thread_owned(database.cleanup)
    log.info(LogEvent("plugin.cleaned_up"))


# ──────────────────── 反脚本 & 群级限流中间件 ────────────────────


def _resolve_private_command_group(db: Database, user_id: str) -> tuple[int | None, str | None]:
    pets = db.get_pets_by_user(user_id)
    if not pets:
        return None, "你还没有宠物，请先在群里领养一只"

    group_ids = sorted({int(pet.group_id) for pet in pets})
    if len(group_ids) == 1:
        return group_ids[0], None

    groups = "、".join(db.group_label(group_id) for group_id in group_ids)
    return None, f"你在多个群拥有宠物，请在对应群内使用该命令（可用群号：{groups}）"


# ──────────────────── 命令路由 ────────────────────


def _format_help_overview(root: CommandCatalogNode) -> str:
    """生成适合手机阅读的分类总览，不在首屏展开全部命令。"""

    lines     = ["🐾 宠物系统帮助", "发送 /宠物 help <类别> 查看详细命令", ""]
    help_node = root.resolve_child("help")
    if help_node is None:
        return "\n".join(lines)

    for category_node in help_node.children:
        category = _HELP_CATEGORIES.get(category_node.name)
        if category is None:
            continue
        title, command_names = category
        lines.append(f"• {title}（{len(command_names)} 项）：/宠物 help {category_node.name}")
    lines.extend(("", "类别也可直接使用，例如：/宠物 social"))
    return "\n".join(lines)


def _format_category_help(root: CommandCatalogNode, category_name: str) -> str:
    """按 manifest 中的真实节点渲染一个分类，包含其嵌套子命令。"""

    title, command_names = _HELP_CATEGORIES[category_name]
    nodes = [node for name in command_names if (node := root.resolve_child(name)) is not None]
    lines = [f"🐾 {title}命令", ""]
    for top_level_node in nodes:
        for node in top_level_node.walk():
            depth  = len(node.path) - len(top_level_node.path)
            indent = "  " * depth
            lines.append(f"{indent}• {node.usage}")
            lines.append(f"{indent}  {node.help_text}")
    lines.extend(("", "返回分类：/宠物 help"))
    return "\n".join(lines)


def _help_text(action: str, args: str, invocation: CommandInvocation) -> str:
    if action != "help":
        if args.strip():
            return f"用法: /宠物 {action}"
        return _format_category_help(invocation.root, action)
    if not args.strip():
        return _format_help_overview(invocation.root)
    if len(invocation.chain) == 3 and not invocation.arguments:
        return _format_category_help(invocation.root, invocation.node.name)
    return "未知帮助类别；请使用 /宠物 help 查看分类"


def _resolve_command_group(
    db: Database, user_id: str, group_id: int, is_private: bool, canonical_action: str
) -> tuple[int, str | None]:
    """把私聊命令映射到唯一群作用域；无法安全判定时返回用户提示。"""

    if not is_private:
        return group_id, None
    if canonical_action in _PRIVATE_AUTO_SCOPE_COMMANDS:
        resolved_group_id, error = _resolve_private_command_group(db, user_id)
        return resolved_group_id or group_id, error
    if (
        canonical_action not in _PRIVATE_SELF_SCOPED_COMMANDS
        and canonical_action not in _PRIVATE_ALWAYS_ALLOWED_COMMANDS
    ):
        return group_id, "该命令需要在群聊中使用"
    return group_id, None


def _apply_at_target(canonical_action: str, rest_args: str, event: dict[str, Any]) -> str:
    """仅为支持 @ 目标的命令补齐参数，不覆盖用户显式提供的用户标识。"""

    mention = _first_mentioned_user(event)
    if not mention:
        return rest_args
    if canonical_action in {"view", "visit", "like"}:
        return rest_args if _has_leading_user_target(rest_args) else mention
    if canonical_action in {"gift", "message"}:
        if _has_leading_user_target(rest_args):
            return rest_args
        tail_text = _extract_text_after_first_at(event)
        return f"{mention} {tail_text or rest_args.strip()}".strip()
    if canonical_action != "game":
        return rest_args
    game_text   = rest_args.strip().lower()
    has_race    = game_text.startswith("赛跑") or game_text.startswith("race")
    race_target = game_text.replace("赛跑", "", 1).replace("race", "", 1).strip()
    if has_race and not _has_leading_user_target(race_target):
        return f"{rest_args.strip()} {mention}".strip()
    return rest_args


def _read_group_config(db: Database, group_id: int) -> tuple[GroupConfig | None, bool]:
    """区分未配置与配置不可读；后者必须由调用方安全停用。"""

    if group_id == 0:
        return None, False
    try:
        return db.get_group_config(group_id), False
    except GroupConfigReadError:
        return None, True


def _command_access_error(
    db: Database,
    user_id: str,
    group_id: int,
    canonical_action: str,
    group_config: GroupConfig | None,
    config_read_failed: bool,
) -> str | None:
    """集中执行配置开关与用户封禁检查。"""

    if canonical_action == "admin":
        if config_read_failed:
            return (
                "⚠️ 本群宠物配置读取失败，系统已安全停用。"
                "管理员请检查并修复 group_configs 配置行后重试。"
            )
        return None
    if config_read_failed:
        return "🚫 宠物系统配置异常，已安全停用，请联系管理员"
    if group_config is not None and not group_config.enabled:
        return "🚫 宠物系统在本群尚未启用\n管理员可使用: /宠物 管理 开启"
    user = db.get_user(user_id, group_id) if group_id != 0 else None
    if user is not None and user.is_banned_active():
        return "⛔ 你已被封禁，无法使用宠物系统"
    return None


def _execute_qingpet_command(
    request: PluginRequest, context: PluginContextProtocol, db: Database
) -> Segments:
    """按 Core 解析的节点完成作用域选择、限流和分发。"""
    invocation = resolve_context_command_invocation(context, "qingpet.qingpet", request.args)
    if invocation is None:
        raise RuntimeError("宠物命令目录不可用")
    if not request.args.strip():
        return segments(_format_help_overview(invocation.root))
    canonical_action = invocation.chain[1].name if len(invocation.chain) > 1 else ""
    channel = context.principal.channel_id
    user_id = context.principal.person_id
    group = db.group_key(channel, request.group_id) if request.group_id is not None else 0
    effective_group_id, group_error = _resolve_command_group(
        db, user_id, group, request.group_id is None, canonical_action
    )
    if group_error:
        return command_error(group_error)

    sequence = db.claim_command_slot(user_id, effective_group_id)
    if sequence is None:
        return []
    if sequence > ANTI_SPAM_CONFIG["hard_block_commands"]:
        return command_error("⚠️ 操作过于频繁，请稍后再试")
    excess     = max(0, sequence - int(ANTI_SPAM_CONFIG["max_commands"]))
    spam_decay = float(ANTI_SPAM_CONFIG["exponential_decay_base"]) ** excess

    if not canonical_action:
        action, _ = split_first_word(request.args)
        return command_error(f"未知命令: {action}\n使用 /宠物 帮助 查看所有命令")
    rest_args = _apply_at_target(canonical_action, invocation.remainder_after(1), request.event)
    group_config, config_read_failed = _read_group_config(db, effective_group_id)
    access_error = _command_access_error(
        db, user_id, effective_group_id, canonical_action, group_config, config_read_failed
    )
    if access_error:
        return command_error(access_error)

    if canonical_action in _PRIVATE_ALWAYS_ALLOWED_COMMANDS:
        return segments(_help_text(canonical_action, rest_args, invocation))
    handler_kwargs: dict[str, Any] = {}
    if canonical_action in _SPAM_DECAY_COMMANDS:
        handler_kwargs["spam_decay_factor"] = spam_decay
    if canonical_action in _MESSAGE_ID_COMMANDS:
        handler_kwargs["message_id"] = (
            str(request.message_id) if request.message_id is not None else context.request_id
        )
    if canonical_action in _INVOCATION_COMMANDS:
        handler_kwargs["command_invocation"] = invocation
    success, reply = _COMMAND_HANDLERS[canonical_action](
        user_id, effective_group_id, rest_args, db, **handler_kwargs
    )
    return command_result(reply, "completed" if success else "error")


async def handle(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    """把根命令交给隔离线程执行，并统一规范化插件输出。"""

    if request.user_id is None:
        return command_error("无法确定当前用户。")
    if _db_instance is None:
        return command_error("宠物系统尚未初始化，请联系管理员")

    # 子处理器是同步领域代码；统一交给框架有界 worker，避免阻塞主循环，
    # 也避免每条命令在线程里创建并销毁一套事件循环。
    return await run_sync(_execute_qingpet_command, request, context, _db_instance)


# ──────────────────── 管理命令路由 ────────────────────


def _handle_admin_command(
    user_id: str, group_id: int, args: str, db: Database, *, command_invocation: CommandInvocation
) -> tuple[bool, str]:
    """
    管理命令路由。

    谁能用由 plugin.json 里 admin 的声明决定（当前群的群主、群管理员或 Bot 管理员），
    Core 在调用插件前就检查过了，这里只负责分派。
    """
    action, rest_args = split_first_word(args)

    if not action:
        return (
            True,
            "用法: /宠物 管理 <子命令>\n"
            "可用子命令: 开启, 关闭, 配置, 重置, 删除, 封禁, 解封, 日志, 统计, 公告, 活动",
        )

    handler = None
    if len(command_invocation.chain) > 2 and command_invocation.chain[1].name == "admin":
        action    = command_invocation.chain[2].name
        rest_args = command_invocation.remainder_after(2)
        handler   = _ADMIN_HANDLERS.get(action)
    if handler is not None:
        return handler(user_id, group_id, rest_args, db)

    return (
        False,
        f"未知管理命令: {action}\n可用命令: 开启, 关闭, 配置, 重置, 删除, 封禁, 解封, 日志, 统计, 公告, 活动",
    )


_COMMAND_HANDLERS: dict[str, Callable[..., tuple[bool, str]]] = {
    "adopt"     : handle_adopt,
    "status"    : handle_status,
    "feed"      : handle_feed,
    "clean"     : handle_clean,
    "play"      : handle_play,
    "sleep"     : handle_sleep,
    "wake"      : handle_wake,
    "train"     : handle_train,
    "explore"   : handle_explore,
    "treat"     : handle_treat,
    "rename"    : handle_rename,
    "recall"    : handle_recall,
    "backpack"  : handle_backpack,
    "shop"      : handle_shop,
    "buy"       : handle_buy,
    "use"       : handle_use,
    "gift"      : handle_gift,
    "dress"     : handle_dress,
    "visit"     : handle_visit,
    "view"      : handle_view_pet,
    "like"      : handle_like,
    "message"   : handle_message,
    "ranking"   : handle_ranking,
    "trade"     : handle_trade,
    "show"      : handle_show,
    "game"      : handle_minigame,
    "task"      : handle_task,
    "group_task": handle_group_task,
    "title"     : handle_title,
    "activity"  : handle_activity,
    "admin"     : _handle_admin_command,
}


# ──────────────────── 定时任务 ────────────────────


async def scheduled_decay(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    """
    定时衰减任务（每分钟执行）。
    复用初始化阶段的 PetService，确保定时任务与命令共享同一数据库状态。
    """

    if _db_instance is None or _pet_service is None:
        return []
    db          = _db_instance
    pet_service = _pet_service

    def _run_job() -> list[ScheduledDelivery]:
        messages: list[ScheduledDelivery] = []
        enabled_group_decay               = db.get_enabled_group_decay_map()
        if not enabled_group_decay:
            db.cleanup_old_timestamps()
            return messages
        pets         = db.get_all_pets()
        trustee_keys = db.get_active_trustee_keys()

        for pet in pets:
            decay_multiplier = enabled_group_decay.get(pet.group_id)
            if decay_multiplier is None:
                continue

            alert_msg = pet_service.apply_decay(
                pet,
                decay_multiplier,
                is_trustee_override=(pet.user_id, pet.group_id) in trustee_keys,
            )
            if alert_msg:
                messages.append(
                    ScheduledDelivery(db.delivery_group(pet.group_id), tuple(segments(alert_msg)))
                )

        log.info(LogEvent("decay.applied", pets=len(pets)))
        db.cleanup_old_timestamps()
        return messages

    return await to_thread_owned(_run_job)


async def scheduled_trade_expiry(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    """独立结算已到期交易托管；数据库 claim 使重复/并发执行保持幂等。"""
    if _db_instance is None:
        return []

    settled = await to_thread_owned(_db_instance.settle_expired_trade_listings)
    if settled:
        log.info(LogEvent("trade_expiry.settled", count=settled))
    return []


async def scheduled_pet_show_settlement(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    """在展示会截止后结算有效票；事务 claim 保证并发调度只奖励一次。"""
    if _db_instance is None or _social_service is None:
        return []
    db             = _db_instance
    social_service = _social_service

    def _run_job() -> list[ScheduledDelivery]:
        messages: list[ScheduledDelivery] = []
        for group_id in db.get_all_group_ids():
            result = social_service.settle_pet_show(group_id, force=False)
            if result:
                messages.append(
                    ScheduledDelivery(db.delivery_group(group_id), tuple(segments(result)))
                )
        return messages

    return await to_thread_owned(_run_job)


def _settle_daily_reset(db: Database, *, scheduled: bool = True) -> None:
    """按业务日期结算每日重置；午夜任务和启动补结算共用，同一天只结算一次。

    启动补结算只处理已有结算记录的群：从未结算过的群没有可比较的日期，等午夜任务。
    """

    period      = business_date()
    reset_count = 0
    age_count   = 0
    for group_id in db.get_enabled_group_ids():
        days = db.missed_daily_reset_days(group_id, period)
        if days is None:
            days = 1 if scheduled else 0
        if days <= 0:
            continue
        result = db.run_daily_reset_atomic(f"{period}:{group_id}", group_id, age_days=days)
        if result is None:
            continue
        reset_count += result.users_reset
        age_count += result.pets_aged
    log.info(LogEvent("daily_reset.done", users=reset_count, pets=age_count))

    db.cleanup_expired_titles()
    log.info(LogEvent("titles.expired_cleaned"))


async def scheduled_daily_reset(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    """
    每日重置（每天00:00）。
    按群原子重置每日状态、递增宠物年龄并登记调度完成状态。
    """

    if _db_instance is None:
        return []
    db = _db_instance

    await to_thread_owned(_settle_daily_reset, db)
    return []


async def scheduled_weekly_activity(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    """
    每周活动结算。
    数据库事务负责排行奖励和称号；展示会由独立调度任务结算。
    """

    if _db_instance is None:
        return []
    db = _db_instance

    def _run_job() -> list[ScheduledDelivery]:
        messages: list[ScheduledDelivery] = []
        group_ids = db.get_enabled_group_ids(require_activity=True)
        period         = business_week()
        settled_groups = 0

        for group_id in group_ids:
            period_key = f"{period}:{group_id}"
            settlement = db.settle_weekly_activity_atomic(period_key, group_id)
            if settlement is None:
                continue
            settled_groups += 1

            if settlement.winners:
                lines = ["🎉 本周活动结算", ""]
                for index, winner in enumerate(settlement.winners):
                    line = (
                        f"{rank_label(index)} {winner.pet_name} "
                        f"({winner.user_id}) - {winner.score}%"
                    )
                    if winner.coins_granted > 0:
                        line += f" +{winner.coins_granted}金币"
                    if winner.title_granted:
                        line += " 🏅本周之星"
                    lines.append(line)

                messages.append(
                    ScheduledDelivery(
                        db.delivery_group(group_id), tuple(segments("\n".join(lines)))
                    )
                )

        log.info(LogEvent("weekly_activity.settled", groups=settled_groups))
        return messages

    return await to_thread_owned(_run_job)


def migrate_owner(migration: OwnerMigration, *, context: PluginContextProtocol) -> int:
    import sqlite3

    conn = migration.conn
    path = context.data_dir / "qingpet" / "qingpet.db"
    if not path.is_file():
        return 0
    migration.attach("qingpet", path)
    if (
        migration.merge
        and conn.execute(
            "SELECT 1 FROM qingpet.pets a JOIN qingpet.pets p ON a.group_id=p.group_id WHERE a.user_id=? AND p.user_id=? LIMIT 1",
            (migration.alias, migration.primary),
        ).fetchone()
    ):
        raise ValueError(
            "QingPet 同群宠物冲突。主副账号各有一只宠物，两只宠物、资产和认领码均已保留。"
        )
    if migration.merge:
        transfer_references(conn, migration.alias, migration.primary)
    count  = 0
    tables = conn.execute(
        "SELECT name FROM qingpet.sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
    )
    for (table,) in tables.fetchall():
        columns = [
            row[1]
            for row in conn.execute(f'PRAGMA qingpet.table_info("{table}")')
            if row[1] == "user_id" or row[1].endswith("_user_id")
        ]
        for column in columns:
            where = f'FROM qingpet."{table}" WHERE "{column}"=?'
            count += conn.execute("SELECT count(*) " + where, (migration.alias,)).fetchone()[0]
            if migration.merge:
                try:
                    conn.execute(
                        f'UPDATE qingpet."{table}" SET "{column}"=? WHERE "{column}"=?',
                        (migration.primary, migration.alias),
                    )
                except sqlite3.IntegrityError as exc:
                    raise ValueError(
                        "QingPet 同群资产记录冲突，绑定已撤回，两端记录均已保留。"
                    ) from exc
    return count
