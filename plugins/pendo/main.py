"""Pendo 命令、会话、生命周期与定时任务入口。"""

import asyncio
import logging
import re
import sqlite3
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from core.sdk.address import (
    format_owner_id,
    is_private_scope,
    parse_owner_id,
    parse_scope,
)
from core.sdk.delivery import CommandOutcome, DeliverySegments, ScheduledDelivery
from core.sdk.interfaces import OwnerMigration, PluginContextProtocol
from core.sdk.message import PluginRequest
from core.sdk.plugin_base import Segments, build_file_upload, run_sync, segments
from core.sdk.public_errors import log_public_error
from core.sdk.router import (
    get_context_command_root,
    resolve_context_subcommand,
)
from core.shared.lifecycle import to_thread_owned
from core.shared.log import LogEvent

from .commands.operations import handle_confirm, handle_snooze, handle_undo
from .commands.scheduled import (
    MONTHLY_FINANCE,
    WEEKLY_FINANCE,
    check_reminders,
    cleanup_expired_demo_data,
    current_agenda,
    migrate_undone_todos,
    prune_history,
    run_for_active_users,
    send_daily_briefing_for_user,
    send_diary_reminder_for_user,
    send_finance_summaries,
    summarize_day,
)
from .commands.scheduled import confirm_delivery as confirm_delivery
from .commands.scheduled import settle_delivery as settle_delivery
from .commands.session import handle_session_message
from .commands.settings import handle_settings_result
from .config import PendoConfig
from .core.exceptions import PendoException
from .core.router import (
    IMPORT_NO_PATH_TEXT,
    IMPORT_STRATEGY_TEXT,
    IMPORT_TYPES_TEXT,
    CommandRouter,
    render_help,
)
from .core.types import PendoServices
from .handlers.diary import DiaryHandler
from .handlers.event import EventHandler
from .handlers.ledger import LedgerHandler
from .handlers.note import NoteHandler
from .handlers.search import SearchHandler
from .handlers.task import TaskHandler
from .handlers.web import WEB_DISABLED, WebHandler
from .models.item import EventItem, TaskItem
from .services.ai_parser import AIParser
from .services.db import Database
from .services.exporter import ExporterService
from .services.reminder import ReminderService
from .utils.db_ops import (
    claim_database_singleton,
    detach_database_singleton,
    get_database,
    resolve_database_path,
)
from .utils.error_handlers import error_result, success_result
from .utils.time_utils import TimezoneHelper, normalize_datetime_for_storage
from .web.server import create_app

log           = logging.getLogger(__name__)
_SERVICES_KEY = "pendo_services"

# ============================================================
# 插件初始化
# ============================================================


async def init(context: PluginContextProtocol) -> None:
    await to_thread_owned(_open_database, context)


def _open_database(context: PluginContextProtocol) -> None:
    database = Database(str(resolve_database_path(context)))
    try:
        claim_database_singleton(database)
    except BaseException:
        database.cleanup()
        raise
    log.info(LogEvent("plugin.initialized"))


async def shutdown(context: PluginContextProtocol) -> None:
    database = detach_database_singleton()
    if database is not None:
        database.cleanup()
    # 服务集合（含提醒服务）随运行态一起丢弃，不保留绑定旧数据库的实例。
    context.state.pop(_SERVICES_KEY, None)
    log.info(LogEvent("plugin.cleanup_done"))


def create_web(context: PluginContextProtocol) -> FastAPI:
    """``plugin.json`` 的 ``web``：Core 把它挂到登录站点的根路径。"""

    settings = context.get_settings_snapshot().plugin_config("pendo")
    access   = context.capabilities.web
    assert access is not None, "Core 只在网页服务开着时建站点"
    return create_app(
        get_database(context),
        access,
        demo_enabled=settings.get("web_demo_enabled") is True,
    )


# ============================================================
# 主处理函数
# ============================================================


async def handle(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    if request.user_id is None:
        return segments("无法确定当前用户。")
    user_id     = context.principal.person_id
    raw_message = request.event.get("raw_message") or f"{request.command} {request.args}".strip()

    if _is_explicit_pendo_command(raw_message, context):
        active = await context.session_manager.peek(request.user_id, request.group_id)
        if active is not None and active.plugin_name == "pendo":
            await context.end_session()

    try:
        return await _handle_command_routing(user_id, request.args, context)
    except PendoException as exc:
        log.info(LogEvent("command.business_error", error_code=exc.error_code))
        return _format_result(error_result(exc.user_message))


def _is_explicit_pendo_command(raw_message: str, context: PluginContextProtocol) -> bool:
    """原文是不是以 ``pendo`` 或清单里声明的快捷词（``/日程`` 这类）开头。"""

    root = get_context_command_root(context, "pendo.pendo")
    if root is None:
        return False
    stripped = raw_message.strip().lower().lstrip("/")
    return any(
        stripped == trigger or stripped.startswith(f"{trigger} ")
        for trigger in ("pendo", *(word for node in root.walk() for word in node.shortcuts))
    )


async def handle_session(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    if request.text.strip() in PendoConfig.SESSION_EXIT_COMMANDS:
        await context.end_session()
        return segments("✅ 已退出当前会话")

    services = _get_services(context)
    owner    = context.principal.person_id
    result   = await handle_session_message(owner, request.text, request.session, services, context)
    if result.get("status") == "error":
        await context.end_session()
    return _format_result(result)


async def _handle_command_routing(user_id: str, args: str, context) -> list[dict[str, Any]]:
    """按 Core 解析出的子命令交给 CommandRouter；没有参数时返回帮助，命令目录里没有的词回固定提示。"""

    router = _build_command_router(context)
    subcommand, rest_args = resolve_context_subcommand(context, router.root.code, args)
    if not subcommand:
        if not rest_args:
            return segments(router.get_help_message())
        unknown = rest_args.split(maxsplit=1)[0].lower()
        log.info(LogEvent("command.unknown", text=unknown))
        return _format_result(
            error_result(f"❓ 未知命令: {unknown}\n\n请使用 /pendo help 查看所有可用命令")
        )

    start_time = time.perf_counter()
    is_error   = False
    try:
        result   = await router.route(subcommand, user_id, rest_args, context)
        is_error = result["status"] == "error"
    except Exception:
        is_error = True
        raise
    finally:
        duration = time.perf_counter() - start_time
        await _record_metric(context, f"subcommand.{subcommand}", duration, is_error=is_error)

    return _format_result(result)


async def scheduled(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    """定时任务入口 - 每分钟执行一次，只处理提醒"""

    async def run() -> list[ScheduledDelivery]:
        services = _get_services(context)
        return await check_reminders(context, services["db"], services["reminder_service"])

    return await _run_scheduled_task(context, "reminders", run)


async def scheduled_daily_briefing(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    """每日简报定时任务 - 每分钟检查用户本地时间"""
    db = get_database(context)

    return await _run_scheduled_task(
        context,
        "daily_briefings",
        lambda: run_for_active_users(context, db, "daily_briefing", send_daily_briefing_for_user),
    )


async def scheduled_diary_reminder(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    """日记提醒定时任务 - 每分钟检查用户本地时间"""
    db = get_database(context)

    return await _run_scheduled_task(
        context,
        "diary_reminders",
        lambda: run_for_active_users(context, db, "diary_reminder", send_diary_reminder_for_user),
    )


async def scheduled_migrate_todos(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    """待办迁移定时任务 - 每小时 :05 检查，用户本地日期跨天后顺延昨日未完成的待办"""
    db = get_database(context)

    return await _run_scheduled_task(
        context, "migrate_todos", lambda: migrate_undone_todos(context, db)
    )


async def scheduled_prune_operation_logs(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    """每日清理到期的操作日志、已确认提醒历史和无回执导出快照。"""
    services = _get_services(context)

    async def prune() -> None:
        await run_sync(services["exporter"].prune_uploads)
        await prune_history(services["db"])

    return await _run_scheduled_task(context, "prune_operation_logs", prune)


async def scheduled_weekly_finance_summary(
    context: PluginContextProtocol,
) -> list[ScheduledDelivery]:
    """每周财务总结定时任务。"""
    db = get_database(context)

    return await _run_scheduled_task(
        context,
        "weekly_finance_summary",
        lambda: send_finance_summaries(context, db, WEEKLY_FINANCE),
    )


async def scheduled_month_end_finance_summary(
    context: PluginContextProtocol,
) -> list[ScheduledDelivery]:
    """月底财务总结定时任务。"""
    db = get_database(context)

    return await _run_scheduled_task(
        context,
        "month_end_finance_summary",
        lambda: send_finance_summaries(context, db, MONTHLY_FINANCE),
    )


async def scheduled_cleanup_demo_data(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    """Pendo Web demo 数据清理定时任务。"""
    db = get_database(context)

    return await _run_scheduled_task(
        context, "cleanup_demo_data", lambda: cleanup_expired_demo_data(db)
    )


async def _run_scheduled_task(
    context, task_name: str, task_func: Callable[[], Any]
) -> list[ScheduledDelivery]:
    """记录单项任务耗时、取消与故障。"""
    start    = time.perf_counter()
    is_error = False
    try:
        return await task_func() or []
    except asyncio.CancelledError:
        log.info(LogEvent("scheduled_task.cancelled", task=task_name))
        raise
    except Exception as exc:
        is_error = True
        log_public_error(context, exc, component=f"pendo.scheduled.{task_name}")
        return []
    finally:
        duration = time.perf_counter() - start
        await _record_metric(context, f"scheduled.{task_name}", duration, is_error=is_error)


def _format_result(result: dict[str, Any]) -> Segments:
    """将业务消息和执行结果一起交给 Core。"""
    status  = result["status"]
    outcome = result.get("outcome") if status in {"success", "need_confirm"} else None
    if not isinstance(outcome, CommandOutcome):
        outcome = CommandOutcome(
            "error"
            if status == "error"
            else "incomplete"
            if status == "need_confirm"
            else "completed",
            record_id=str(result.get("item_id") or ""),
        )
    return DeliverySegments(segments(result["message"]), outcome=outcome)


# ============================================================
# 命令处理
# ============================================================


def _build_command_router(context) -> CommandRouter:
    """绑定本次请求的命令目录。"""
    root = get_context_command_root(context, "pendo.pendo")
    if root is None:
        raise RuntimeError("Pendo 命令目录尚未加载")
    show_help = partial(render_help, root)

    services = _get_services(context)
    db       = services["db"]

    async def _export_cmd(user_id: str, args: str, ctx: Any) -> dict[str, Any]:
        if not args or not args.strip():
            return success_result(show_help("export"))

        exporter = services["exporter"]
        result   = await run_sync(exporter.export_markdown, user_id, args)
        # 出错或没有符合条件的数据时没有文件可发。
        if result["status"] != "success" or "upload_path" not in result:
            return result

        upload_path = result.pop("upload_path")
        outcome     = await ctx.send_action(
            build_file_upload(
                upload_path,
                result["file_name"],
                ctx.current_user_id or parse_owner_id(user_id)[1],
            )
        )

        if outcome is not None:
            try:
                Path(upload_path).unlink(missing_ok=True)
            except OSError as exc:
                log.warning(LogEvent("export.snapshot_cleanup_failed", error=exc))
        if outcome is True:
            delivery_message = "已通过私聊文件发送给你"
        elif outcome is None:
            delivery_message = "已尝试通过私聊发送文件，但未收到最终回执"
        else:
            delivery_message = "私聊文件发送失败；导出文件仍保留在服务器"
        result["message"] = f"{result['message']}\n{delivery_message}"
        return result

    async def _search_cmd(user_id: str, args: str, ctx: Any) -> dict[str, Any]:
        if not args or not args.strip():
            return success_result(show_help("search"))
        return await services["search_handler"].search(user_id, args)

    async def _import_cmd(user_id: str, args: str, ctx: Any) -> dict[str, Any]:
        requested = args.strip()
        if requested.lower() in {"help", "h", "?"}:
            return success_result(show_help("import"))
        if requested:
            return {
                "status" : "error",
                "message": "❌ /pendo import 不接收文件路径或其他参数\n用法: /pendo import",
            }
        if ctx.capabilities.web is None:
            return error_result(WEB_DISABLED)
        return success_result(
            "\n".join(
                [
                    "📥 导入 (Import)",
                    "",
                    "命令聊天入口不能安全上传 .pendo.zip 文件；请使用 Web 数据迁移页完成预检和导入。",
                    "",
                    "1. 发送 /pendo web token 获取一次性登录 Code",
                    f"2. 打开 Web UI: {ctx.capabilities.web.url}#/transfer",
                    "3. 在“导入”页上传 .pendo.zip，先预检，再执行导入",
                    "",
                    f"{IMPORT_NO_PATH_TEXT}。",
                    f"{IMPORT_TYPES_TEXT}。",
                    f"{IMPORT_STRATEGY_TEXT}。",
                ]
            )
        )

    async def _settings_cmd(user_id: str, args: str, ctx: Any) -> dict[str, Any]:
        ok, message = await handle_settings_result(user_id, args, db)
        return success_result(message) if ok else error_result(message)

    def _help_or_exec(handler_method, help_key):
        """Helper to return help if args is empty, otherwise execute handler"""

        async def _wrapper(user_id, args, ctx):
            if not args or not args.strip():
                return success_result(show_help(help_key))
            return await handler_method(user_id, args, ctx)

        return _wrapper

    handlers = {
        "event"   : _help_or_exec(services["event_handler"].handle, "event"),
        "todo"    : _help_or_exec(services["task_handler"].handle, "todo"),
        "note"    : _help_or_exec(services["note_handler"].handle, "note"),
        "diary"   : _help_or_exec(services["diary_handler"].handle, "diary"),
        "search"  : _search_cmd,
        "ledger"  : _help_or_exec(services["ledger_handler"].handle, "ledger"),
        "export"  : _export_cmd,
        "import"  : _import_cmd,
        "settings": _settings_cmd,
        "confirm" : lambda user_id, args, ctx: handle_confirm(user_id, args, db),
        "snooze"  : lambda user_id, args, ctx: handle_snooze(user_id, args, db),
        "undo"    : lambda user_id, args, ctx: handle_undo(user_id, args, db),
        "web"     : _help_or_exec(services["web_handler"].handle, "web"),
    }

    return CommandRouter(root, handlers)


async def _record_metric(
    context: PluginContextProtocol, name: str, duration: float, is_error: bool
) -> None:
    await context.metrics.record_plugin_execution("pendo", name, duration, is_error=is_error)


def _get_services(context: PluginContextProtocol) -> PendoServices:
    """获取共享服务实例（绑定到 PluginContext.state）。"""
    cached_services: PendoServices | None = context.state.get(_SERVICES_KEY)
    if cached_services is not None:
        return cached_services

    db               = get_database(context)
    ai_parser        = AIParser(db, context)
    reminder_service = ReminderService(db)

    services: PendoServices = {
        "db"              : db,
        "ai_parser"       : ai_parser,
        "reminder_service": reminder_service,
        "exporter"        : ExporterService(db, context.data_dir / "exports"),
        "event_handler"   : EventHandler(db, ai_parser, reminder_service),
        "task_handler"    : TaskHandler(db),
        "note_handler"    : NoteHandler(db),
        "diary_handler"   : DiaryHandler(db, ai_parser),
        "search_handler"  : SearchHandler(db),
        "ledger_handler"  : LedgerHandler(db),
        "web_handler"     : WebHandler(db),
    }

    context.state[_SERVICES_KEY] = services
    return services


def _scope_owner(scope: str) -> str | None:
    """私聊范围对应的数据归属人；不是私聊范围时为 ``None``。"""

    if not is_private_scope(scope):
        return None
    person = parse_scope(scope)
    return format_owner_id(person.channel_id, person.target_id)


async def current_items(payload: dict[str, Any], context: PluginContextProtocol) -> dict[str, Any]:
    """``pendo.current_items``：返回发起人自己近期的日程和待办，只给 xiaoqing_memory。"""

    del payload
    owner = _scope_owner(context.principal.scope)
    if owner is None:
        return {"error": "private_scope_required"}
    try:
        items = await run_sync(current_agenda, owner, get_database(context))
    except sqlite3.Error as exc:
        log.warning(LogEvent("agenda.unavailable", error=exc))
        return {"error": "database_unavailable"}
    return {"items": items}


async def day_summary(payload: dict[str, Any], context: PluginContextProtocol) -> dict[str, Any]:
    """``pendo.day_summary``：返回指定私聊范围今天的日程与待办负荷摘要，只给 xiaoqing_companion。"""

    owner = _scope_owner(payload["scope"])
    if owner is None:
        return {"error": "pendo day_summary scope must be private"}
    return await summarize_day(owner, get_database(context))


async def secretary_capture(
    payload: dict[str, Any], context: PluginContextProtocol
) -> dict[str, str]:
    scope = payload.get("scope", "")
    owner = _scope_owner(scope)
    if (
        context.caller != "wechat_secretary"
        or owner is None
        or context.principal.scope not in ("", scope)
    ):
        return {"status": "invalid", "summary": "仅限机主私聊范围"}
    return await run_sync(_capture, owner, payload, get_database(context))


def _capture(owner: str, payload: dict[str, Any], db: Database) -> dict[str, str]:
    action = payload.get("action")
    title  = payload.get("title")
    title  = title.strip() if isinstance(title, str) else ""
    if action not in ("query", "todo", "event"):
        return {"status": "invalid", "summary": "仅支持查忙闲、记待办和排日程"}
    if action != "query" and not title:
        return {"status": "invalid", "summary": "请确认事项标题"}

    zone                    = TimezoneHelper.get_user_timezone(owner, db)
    times: list[str | None] = []
    for key in ("start", "end"):
        value = payload.get(key)
        if value in (None, ""):
            times.append(None)
            continue
        try:
            if not isinstance(value, str) or not re.match(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d", value):
                raise ValueError
            times.append(normalize_datetime_for_storage(value, key, zone))
        except (ValueError, OverflowError):
            return {"status": "invalid", "summary": "请确认日期和具体时分"}
    start, end = times
    if start and end and start >= end:
        return {"status": "invalid", "summary": "结束时间须晚于开始时间"}
    if action == "query" and not start and not end:
        summary = "\n".join(item["text"] for item in current_agenda(owner, db))
        return {"status": "ok", "summary": summary or "近期暂无日程和待办"}

    # 写入前在同一事务检查重复和占用，避免并发请求同时抢到同一空档。
    with db.transaction(immediate=action != "query") as conn:
        if action == "todo":
            plan     = TimezoneHelper.parse(start, zone).date().isoformat() if start else None
            existing = conn.execute(
                """
                SELECT 1 FROM items WHERE owner_id=? AND type='task' AND status='open' AND deleted=0
                AND title=? AND plan_date IS ? AND deadline_at IS ? LIMIT 1
                """,
                (owner, title, plan, end),
            ).fetchone()
            if existing:
                return {"status": "duplicate", "summary": f"已有待办 {title}"}
            db.insert_item(TaskItem(owner_id=owner, title=title, plan_date=plan, deadline_at=end))
            return {"status": "created", "summary": f"已记待办 {title}"}

        if not start or not end:
            return {"status": "invalid", "summary": "请确认开始和结束时间"}
        busy = []
        for event in db.get_events_for_range(owner, start, end):
            # 连续两场日程可共用结束和开始的时刻。无结束时间的事项按时间点占用。
            if (
                not event.start_time
                or event.start_time >= end
                or (event.end_time and event.end_time <= start)
            ):
                continue
            if action == "event" and (event.title, event.start_time, event.end_time) == (
                title,
                start,
                end,
            ):
                return {"status": "duplicate", "summary": f"已有日程 {title}"}
            span = f"{TimezoneHelper.parse(event.start_time, zone):%m-%d %H:%M}"
            if event.end_time:
                span += f" 至 {TimezoneHelper.parse(event.end_time, zone):%m-%d %H:%M}"
            busy.append(f"{span} {event.title}")
        if busy:
            return {"status": "conflict", "summary": "已有安排 " + "、".join(busy)}
        if action == "query":
            return {"status": "ok", "summary": "这段时间空闲"}
        db.insert_item(EventItem(owner_id=owner, title=title, start_time=start, end_time=end))
        return {"status": "created", "summary": f"已记日程 {title}"}


def migrate_owner(migration: OwnerMigration, *, context: PluginContextProtocol) -> int:
    from .services.db_auth import migrate_database

    return migrate_database(migration, get_database(context))
