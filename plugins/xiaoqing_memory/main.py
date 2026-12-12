"""小青的统一记忆：入口、四个服务回调、忘掉一个范围、定时整理与 ``/mem`` 命令。

服务回调都在 Core 签发的上下文里运行：调用方名字和用户主体的范围由 Core 写进载荷。插件关闭或出错时
回调返回 ``None``，调用方按没有长期记忆处理。定时回调只做门控，整理在登记的后台任务里进行
（单飞，``shutdown`` 时取消并等待）。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import Counter
from collections.abc import Coroutine, Mapping
from typing import Any
from zoneinfo import ZoneInfo

from core.sdk.delivery import ScheduledDelivery, command_result
from core.sdk.interfaces import OwnerMigration, PluginContextProtocol
from core.sdk.message import PluginRequest
from core.sdk.plugin_base import Segments, build_action, resolve_bot_name, segments
from core.sdk.public_errors import public_error_message
from core.sdk.router import resolve_context_subcommand
from core.shared.constants import now_in_configured_timezone
from core.shared.lifecycle import to_thread_owned
from core.shared.log import LogEvent

from . import commands
from .config import MemoryConfig, load_memory_config, route_configured
from .consolidate.runner import (
    Counters,
    Deps,
    consolidate_scope,
    consolidate_self,
    nightly_pass,
    rewrite_page,
)
from .model import GLOBAL, SECTION_TITLES, actor_id
from .ops import apply_record
from .ops import forget as forget_records
from .recall import live_page, person_pages, visible_notes
from .recall import recall as recall_blocks
from .scopes import (
    SELF_SUBJECT,
    ScopeError,
    caller_of,
    group_subject,
    request_scope,
    scope_user,
    valid_scope,
)
from .search import search as search_records
from .store import MemoryStore

log = logging.getLogger(__name__)

_SOURCE_LABELS = {
    "user"     : "用户原话",
    "tool"     : "办事记录",
    "assistant": "小青的回复",
    "bot"      : "小青的回复",
    "web"      : "网络材料",
    "import"   : "导入记录",
    "life"     : "生活记录",
    "self"     : "小青的记录",
    "admin"    : "管理员记录",
    "derived"  : "整理归纳",
}
_RUNTIME_KEY  = "xiaoqing_memory.runtime"
_DISABLED_TIP = "统一记忆没有开启：把 config.plugins.xiaoqing_memory.enabled 设为 true 后再试。"


class MemoryRuntime:
    """进程内状态：存储、唯一的整理任务、已登记的后台任务。"""

    def __init__(self, store: MemoryStore) -> None:
        self.store                          = store
        self.task: asyncio.Task[Any] | None = None
        self.closing                        = False
        self._bg: set[asyncio.Task[Any]]    = set()

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    def spawn(self, coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any] | None:
        if self.closing:
            coro.close()
            return None
        task = asyncio.create_task(coro)
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)
        return task

    async def shutdown(self) -> None:
        self.closing = True
        pending = [task for task in (self.task, *self._bg) if task is not None and not task.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        await to_thread_owned(self.store.flush)


def get_runtime(context: Any) -> MemoryRuntime:
    state   = context.state
    runtime = state.get(_RUNTIME_KEY)
    if not isinstance(runtime, MemoryRuntime):
        runtime             = MemoryRuntime(MemoryStore(context.data_dir))
        state[_RUNTIME_KEY] = runtime
    return runtime


async def init(context: PluginContextProtocol) -> None:
    get_runtime(context)


async def shutdown(context: PluginContextProtocol) -> None:
    runtime = context.state.get(_RUNTIME_KEY)
    if isinstance(runtime, MemoryRuntime):
        await runtime.shutdown()


def _bot_name(context: Any) -> str:
    try:
        name = context.get_settings_snapshot().config.get("bot_name")
    except Exception:
        name = None
    return resolve_bot_name(name)


def _zone(context: Any) -> ZoneInfo:
    moment = now_in_configured_timezone(context)
    zone   = moment.tzinfo
    return zone if isinstance(zone, ZoneInfo) else ZoneInfo("Asia/Shanghai")


def _today(context: Any) -> str:
    return now_in_configured_timezone(context).strftime("%Y-%m-%d")


def make_deps(context: Any) -> Deps:
    async def complete(messages: list[dict[str, str]]) -> str:
        result = await context.capabilities.ai.complete("reasoning", messages)
        return str(result.content)

    return Deps(complete=complete, bot_name=_bot_name(context), zone=_zone(context))


# ───────────────────────────── 服务回调 ─────────────────────────────


async def _serve(name: str, payload: Any, context: Any, work: Any) -> dict[str, Any] | None:
    try:
        cfg = load_memory_config(context)
        if not cfg.enabled:
            return None
        if not isinstance(payload, Mapping):
            return {"version": 1, "error": "payload"}
        caller = caller_of(payload)
        try:
            scope = request_scope(payload, caller)
        except ScopeError as exc:
            log.warning(
                LogEvent(
                    f"{name}.rejected", caller=caller.name or None, error=exc, reason_code=str(exc)
                )
            )
            return {"version": 1, "error": str(exc)}
        runtime                = get_runtime(context)
        started                = time.monotonic()
        result: dict[str, Any] = await work(runtime, cfg, payload, caller, scope)
        elapsed                = time.monotonic() - started
        if elapsed > 0.2:
            log.info(
                LogEvent(f"{name}.slow", caller=caller.name or None, elapsed_ms=int(elapsed * 1000))
            )
        return result
    except Exception as exc:
        log.warning(LogEvent(f"{name}.failed", error=exc))
        return None


async def record(payload: dict[str, Any], context: PluginContextProtocol) -> dict[str, Any] | None:
    async def work(
        runtime: MemoryRuntime, cfg: MemoryConfig, data: Any, caller: Any, scope: str
    ) -> dict[str, Any]:
        async with runtime.store.locks.hold(f"write:{scope}"):
            result = await to_thread_owned(
                apply_record, runtime.store, data, caller, scope, task_keep_days=cfg.task_note_days
            )
        day = _today(context)
        runtime.store.bump(
            day,
            {
                "record.events"  : sum(1 for seq in result["seqs"] if seq),
                "record.notes"   : sum(1 for note_id in result["ids"] if note_id),
                "record.rejected": len(result["rejected"]),
            },
        )
        if result["rejected"]:
            log.info(
                LogEvent(
                    "record.rejected",
                    caller  = caller.name or None,
                    scope   = scope,
                    reasons = Counter(str(item["reason"]) for item in result["rejected"]),
                )
            )
        return result

    return await _serve("record", payload, context, work)


async def _current_items(context: PluginContextProtocol, scope: str) -> list[dict[str, Any]]:
    service = getattr(context, "services", {}).get("pendo.current_items")
    if service is None or not scope_user(scope):
        return []
    try:
        response = await service({})
    except (LookupError, RuntimeError, OSError, TimeoutError) as exc:
        log.warning(LogEvent("agenda.unavailable", error=exc))
        return []
    rows = (response or {}).get("items", [])
    return (
        [row for row in rows if isinstance(row, dict) and isinstance(row.get("text"), str)]
        if isinstance(rows, list)
        else []
    )


async def recall(payload: dict[str, Any], context: PluginContextProtocol) -> dict[str, Any] | None:
    async def work(
        runtime: MemoryRuntime, cfg: MemoryConfig, data: Any, caller: Any, scope: str
    ) -> dict[str, Any]:
        result = recall_blocks(runtime.store, cfg, data, caller=caller.name, scope=scope)
        blocks = result["blocks"]
        if caller.is_user and result["purpose"] in ("reply", "task"):
            items = await _current_items(context, scope)
            if items:
                blocks["agenda"] = "Pendo 当前安排：\n" + "\n".join(
                    f"- [{item['source']}] {item['text']}" for item in items
                )
        day = _today(context)
        runtime.store.bump(
            day,
            {
                "recall.calls": 1,
                "recall.chars": sum(len(str(value)) for value in blocks.values()),
                "recall.lines": len(result.get("used") or ()),
                "recall.due"  : 1 if result.get("due") else 0,
            },
        )
        return result

    return await _serve("recall", payload, context, work)


async def search(payload: dict[str, Any], context: PluginContextProtocol) -> dict[str, Any] | None:
    async def work(
        runtime: MemoryRuntime, cfg: MemoryConfig, data: Any, caller: Any, scope: str
    ) -> dict[str, Any]:
        return search_records(runtime.store, data, scope=scope)

    return await _serve("search", payload, context, work)


async def page(payload: dict[str, Any], context: PluginContextProtocol) -> dict[str, Any] | None:
    """返回供本人查看的结构化画像和当前安排。"""

    async def work(
        runtime: MemoryRuntime, cfg: MemoryConfig, data: Any, caller: Any, scope: str
    ) -> dict[str, Any]:
        if not caller.is_user:
            raise ScopeError("user_only")
        notes = visible_notes(runtime.store, scope)
        owner = scope_user(scope)
        if owner:
            views = person_pages(runtime.store, scope, owner, notes, time.time())
        else:
            group = live_page(runtime.store.page(scope, group_subject(scope)), notes, scope)
            views = [group] if group else []
        by_section: dict[str, list[dict[str, Any]]] = {}
        for view in views:
            for key, lines in view.sections.items():
                for line in lines:
                    cited             = [notes[note_id] for note_id in line.note_ids]
                    origins: set[str] = set()
                    for note in cited:
                        if any(s.get("type") == "legacy" for s in note.sources):
                            origins.add("import")
                            origins.update(
                                str(s["origin"]) for s in note.sources if s.get("origin")
                            )
                        else:
                            origins.update(note.source_origins())
                    source = "、".join(
                        _SOURCE_LABELS.get(origin, origin) for origin in sorted(origins)
                    )
                    if any(note.confidence in ("hypothesis", "reported") for note in cited):
                        source += " · 推断"
                    if view.scope != scope:
                        source = "群聊 · " + source
                    by_section.setdefault(key, []).append(
                        {
                            "text"        : line.text,
                            "source"      : source,
                            "confirmed_at": max(
                                max(note.observed_at, note.verified_at) for note in cited
                            ),
                        }
                    )
        sections = [
            {"title": SECTION_TITLES[key], "items": entries} for key, entries in by_section.items()
        ]
        agenda = await _current_items(context, scope)
        if agenda:
            sections.append({"title": "近期安排", "items": agenda})
        return {
            "version": 1,
            "scope"  : scope,
            "page"   : {
                "brief"     : next((view.brief for view in views if view.scope == scope), ""),
                "updated_at": max((view.updated_at for view in views), default=0),
                "sections"  : sections,
            },
        }

    return await _serve("page", payload, context, work)


# ───────────────────────────── 忘掉一个范围 ─────────────────────────────


async def forget(scope: str, context: PluginContextProtocol) -> None:
    """Core 的忘掉一个范围（``plugin.json`` 的 ``forget``）：清空私聊或群聊范围的记忆。

    笔记、页面和原始记录都删掉，代际加一，之后不会被还在进行的整理写回。``enabled`` 关着时同样清：
    数据还在磁盘上。范围写错时抛出 ``ValueError``。
    """

    if not valid_scope(scope) or scope == GLOBAL:
        raise ValueError(f"memory forgets private or group scopes, not {scope!r}")
    runtime = get_runtime(context)
    async with runtime.store.locks.hold(f"write:{scope}"):
        generation = await to_thread_owned(runtime.store.forget_scope, scope)
    log.info(LogEvent("forget", scope=scope, generation=generation))


# ───────────────────────────── 定时整理 ─────────────────────────────


async def _consolidate_guarded(context: Any, runtime: MemoryRuntime, cfg: MemoryConfig) -> None:
    try:
        await nightly_pass(
            runtime.store, cfg, make_deps(context), now_in_configured_timezone(context)
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        log.warning(LogEvent("consolidate.failed", error=exc))


async def scheduled_tick(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    """每 30 分钟检查一次：落盘取用计数；该整理的范围交给后台任务。"""

    try:
        cfg     = load_memory_config(context)
        runtime = get_runtime(context)
        await to_thread_owned(runtime.store.flush)
        if not cfg.enabled or not route_configured(context) or runtime.running:
            return []
        runtime.task = runtime.spawn(_consolidate_guarded(context, runtime, cfg))
    except Exception as exc:
        log.warning(LogEvent("tick.failed", error=exc))
    return []


# ───────────────────────────── /mem ─────────────────────────────


async def consolidate_now(
    context: Any, runtime: MemoryRuntime, cfg: MemoryConfig, scope: str
) -> str:
    if not route_configured(context):
        return "没有给 xiaoqing_memory 配置 reasoning 模型。"
    deps   = make_deps(context)
    scopes = [scope] if scope else [item for item in runtime.store.known_scopes() if item != GLOBAL]
    total  = Counters()
    for item in scopes:
        if item == GLOBAL:
            result = await consolidate_self(runtime.store, cfg, deps, force=True)
        else:
            result = await consolidate_scope(runtime.store, cfg, deps, item, force=True)
        total.merge(result)
    if not scope:
        total.merge(await consolidate_self(runtime.store, cfg, deps, force=True))
    runtime.store.bump(deps.day(), total, save=True)
    return "整理完了：" + (
        "，".join(f"{k}={v}" for k, v in sorted(total.items())) or "没有要整理的"
    )


async def _rebuild(context: Any, runtime: MemoryRuntime, cfg: MemoryConfig, scope: str) -> str:
    if not route_configured(context):
        return "没有给 xiaoqing_memory 配置 reasoning 模型。"
    deps     = make_deps(context)
    subjects = (
        sorted(
            {
                note.subject
                for note in runtime.store.notes(scope).values()
                if note.subject.startswith(("person:", "group:"))
            }
        )
        if scope != GLOBAL
        else [SELF_SUBJECT]
    )
    rewritten = 0
    for subject in subjects:
        result = await rewrite_page(runtime.store, cfg, deps, scope, subject, force=True)
        rewritten += result.get("pages.rewritten", 0)
    return f"{scope} 重写了 {rewritten}/{len(subjects)} 份页面。"


def _in_background(
    context: Any, runtime: MemoryRuntime, user_id: Any, work: Coroutine[Any, Any, str]
) -> list[dict[str, Any]]:
    """整理要调模型、可能超过命令的执行预算：放进后台，做完把结果私聊发给发起人。"""

    if runtime.running:
        work.close()
        return command_result("上一次整理还没做完，等它做完再试。", "error")

    async def run() -> None:
        try:
            text = await work
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            failure = public_error_message(context, exc, component="xiaoqing_memory.background")
            text = f"整理没做完\n{failure}"
        action = build_action(segments(text), user_id, None) if user_id else None
        if action is not None:
            await context.send_action(action)

    runtime.task = runtime.spawn(run())
    return command_result("开始整理了，做完把结果发给你。", "accepted")


async def handle(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    action, rest = resolve_context_subcommand(context, "xiaoqing_memory.mem", request.args)
    if not action:
        action = "help" if rest else "status"
    if action == "help":
        return segments(commands.help_text(context))
    cfg     = load_memory_config(context)
    runtime = get_runtime(context)
    store   = runtime.store
    zone    = _zone(context)
    day     = _today(context)
    parts   = rest.split()
    if action == "status":
        return segments(
            commands.status_text(
                store, day=day, limit=cfg.max_llm_calls_per_day, enabled=cfg.enabled
            )
        )
    if action == "stats":
        return segments(commands.stats_text(store))
    if action == "page":
        if not parts:
            return segments("用法：/mem page <范围> [用户标识|group|self]")
        return segments(commands.page_text(store, parts[0], parts[1] if len(parts) > 1 else ""))
    if action == "search":
        if len(parts) < 2 or not valid_scope(parts[0]):
            return segments("用法：/mem search <范围> <关键词>")
        found = search_records(
            store,
            {
                "query"           : " ".join(parts[1:]),
                "include_events"  : True,
                "include_inactive": True,
                "limit"           : 12,
            },
            scope=parts[0],
        )
        rows = [
            f"{item.get('id')} [{item.get('kind', item.get('type'))}] {item.get('text')}"
            for item in found["items"]
        ]
        return segments("\n".join(rows) or "没找到。")
    if action == "why":
        return segments(commands.why_text(store, rest, zone) if rest else "用法：/mem why <笔记ID>")
    if not cfg.enabled:
        return command_result(_DISABLED_TIP, "error")
    if action == "forget":
        if not parts or not valid_scope(parts[0]):
            return command_result("用法：/mem forget <范围> [用户标识|笔记ID]", "error")
        target                  = parts[1] if len(parts) > 1 else ""
        payload: dict[str, Any] = {"all": True}
        if person := actor_id(GLOBAL, target):
            payload = {"person_id": person}
        elif target:
            payload = {"ids": [target]}
        async with store.locks.hold(f"write:{parts[0]}"):
            result = await to_thread_owned(forget_records, store, payload, scope=parts[0])
        return command_result(f"已处理：{result}")
    if action == "consolidate":
        scope = parts[0] if parts else ""
        if scope and not valid_scope(scope):
            return command_result(
                "范围写成 global 或完整的会话标识，例如 g-4-demo-gq2tm、u-4-demo-gezdg。", "error"
            )
        return _in_background(
            context, runtime, request.user_id, consolidate_now(context, runtime, cfg, scope)
        )
    if action == "rebuild":
        if not parts or not valid_scope(parts[0]):
            return command_result("用法：/mem rebuild <范围>", "error")
        return _in_background(
            context, runtime, request.user_id, _rebuild(context, runtime, cfg, parts[0])
        )
    return segments(commands.help_text(context))


def migrate_owner(migration: OwnerMigration, *, context: PluginContextProtocol) -> int:
    return get_runtime(context).store.migrate_owner(migration)
