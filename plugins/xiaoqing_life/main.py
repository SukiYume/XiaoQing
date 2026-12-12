"""小青的网上生活：入口、定时检查、后台上网任务与对聊天侧的服务回调。

定时回调必须在 Core 的 60 秒预算内返回：门控和决策同步完成，上网本身是登记过的后台任务
（单飞，``shutdown`` 时取消并等待）。
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Callable, Coroutine
from contextlib import AsyncExitStack
from datetime import datetime
from typing import Any

from aiohttp import web

from core.sdk.delivery import CommandOutcome, ScheduledDelivery, command_result
from core.sdk.interfaces import OwnerMigration, PluginContextProtocol
from core.sdk.message import PluginRequest
from core.sdk.plugin_base import Segments, segments
from core.sdk.router import resolve_context_subcommand
from core.shared.log import LogEvent

from . import (
    bili_auth,
    commands,
    memory_bridge,
    persona_bridge,
    stats,
    video_commands,
    watch_requests,
)
from . import digest as digest_mod
from . import memes as memes_mod
from . import turn_context as turn_context_mod
from .config import REASONING_ROUTE, VISION_ROUTE, LifeConfig, load_life_config, route_configured
from .lifecycle import seed_interests
from .planner import REST, WIND_DOWN, Decision, decide, watch_readiness
from .session import SessionDeps, run_session
from .sources.base import BoundedFetcher
from .stats import day_key
from .stores import WATCH_CALLS, LifeStore, roll_day
from .travel import TRAVEL_ZONE, generate_travel_day
from .video import AUTO_KEEP, VideoReader
from .website import DEFAULT_WEB_PORT, create_app, web_port
from .wind_down import run_wind_down

log = logging.getLogger(__name__)

_RUNTIME_KEY  = "xiaoqing_life.runtime"
_DISABLED_TIP = "网上生活没有开启：把 config.plugins.xiaoqing_life.enabled 设为 true 后再试。"


class LifeRuntime:
    """进程内状态：存储、唯一的上网任务、已登记的后台任务。"""

    def __init__(self, store: LifeStore) -> None:
        self.store                                     = store
        self.credential                                = bili_auth.BiliCredential(store.data_dir)
        self.rng                                       = random.Random()
        self.task: asyncio.Task[None] | None           = None
        self.watch_job: video_commands.WatchJob | None = None
        self.travel_task: asyncio.Task[None] | None    = None
        self.web_runner: web.AppRunner | None          = None
        self.closing                                   = False
        self._bg: set[asyncio.Task[Any]]               = set()
        # 测试里可换成固定时钟。
        self.clock: Callable[[Any], datetime] = persona_bridge.now
        self.login = bili_auth.BiliLogin(self.credential, store, self.spawn)
        self.credential.on_invalid = self.login.mark_invalid_record
        self.login.restore()

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    def spawn(self, coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any] | None:
        """登记一个后台任务；关闭中不再接新任务。"""

        if self.closing:
            coro.close()
            return None
        task = asyncio.create_task(coro)
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)
        return task

    async def shutdown(self) -> None:
        self.closing = True
        async with AsyncExitStack() as cleanup:
            cleanup.push_async_callback(self.store.flush)
            cleanup.push_async_callback(self._cancel_background)
            cleanup.push_async_callback(self.login.close)
            if self.web_runner is not None:
                await self.web_runner.cleanup()
                self.web_runner = None

    async def _cancel_background(self) -> None:
        pending = tuple(self._bg)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


def get_runtime(context: Any) -> LifeRuntime:
    state   = context.state
    runtime = state.get(_RUNTIME_KEY)
    if not isinstance(runtime, LifeRuntime):
        store = LifeStore(context.data_dir)
        store.load()
        # 刚读进来时没有任务在看：上一个进程没看完的朋友请求放回队列，随下一次写入落盘
        watch_requests.requeue_interrupted(store.state)
        runtime             = LifeRuntime(store)
        state[_RUNTIME_KEY] = runtime
    return runtime


async def init(context: PluginContextProtocol) -> None:
    previous = context.state.get(_RUNTIME_KEY)
    if isinstance(previous, LifeRuntime) and previous.closing:
        await previous.shutdown()
        del context.state[_RUNTIME_KEY]
    runtime = get_runtime(context)
    if runtime.web_runner is not None:
        return
    options = context.get_settings_snapshot().plugin_config("xiaoqing_life")
    port    = options.get("web_port", DEFAULT_WEB_PORT)
    runner = web.AppRunner(create_app(context.runtime_root), shutdown_timeout=5)
    try:
        port = web_port(port)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", port).start()
        runtime.web_runner = runner
        log.info(LogEvent("web.started", host="127.0.0.1", port=port))
    except (OSError, ValueError) as exc:
        log.error(LogEvent("web.start_failed", port=port, error=exc))
    finally:
        if runtime.web_runner is None:
            await runner.cleanup()


async def shutdown(context: PluginContextProtocol) -> None:
    runtime = context.state.get(_RUNTIME_KEY)
    if isinstance(runtime, LifeRuntime):
        await runtime.shutdown()


# ───────────────────────────── 上网任务 ─────────────────────────────


def _deps(context: Any, runtime: LifeRuntime, cfg: LifeConfig) -> SessionDeps:
    async def complete(route: str, messages: list[dict[str, str]]) -> str:
        result = await context.capabilities.ai.complete(route, messages)
        return str(result.content)

    async def vision(messages: list[dict[str, Any]]) -> str:
        result = await context.capabilities.ai.complete(
            VISION_ROUTE, messages, required_modalities=("text", "image")
        )
        return str(result.content)

    def clock() -> datetime:
        return runtime.clock(context)

    moment   = clock()
    presence = persona_bridge.availability(context, cfg, moment)
    can_see  = cfg.memes_enabled and route_configured(context, VISION_ROUTE)
    fetch    = BoundedFetcher(context.http_session, runtime.credential)
    glance = VideoReader(context, runtime.store, cfg, fetch, clock, keep=AUTO_KEEP)
    return SessionDeps(
        fetch         = fetch,
        complete      = complete,
        rng           = runtime.rng,
        now           = clock,
        persona       = persona_bridge.persona_facts(context),
        reasoning_ok  = route_configured(context, REASONING_ROUTE),
        activity_text = presence.activity,
        download      = memes_mod.download_image if can_see else None,
        vision        = vision if can_see else None,
        subtitles_ok  = runtime.credential.usable,
        video_read    = glance.auto_read,
        watch_reader=VideoReader(context, runtime.store, cfg, fetch, clock, counter=WATCH_CALLS),
    )


async def _run_wind_down(context: Any, runtime: LifeRuntime, cfg: LifeConfig) -> None:
    deps   = _deps(context, runtime, cfg)
    moment = deps.now()
    line   = digest_mod.moment_line(moment, deps.activity_text)
    result = await run_wind_down(
        runtime.store,
        cfg,
        moment,
        deps.complete,
        persona      = deps.persona,
        moment_line  = line,
        reasoning_ok = deps.reasoning_ok,
    )
    log.log(
        logging.WARNING if result.status == "failed" else logging.INFO,
        LogEvent(
            "wind_down",
            status      = result.status,
            reason_code = result.reason or None,
            diary       = result.diary,
            weekly      = result.weekly,
            done        = result.done,
            dropped     = result.dropped,
        ),
    )
    if result.status == "failed":
        stamp = moment.timestamp()
        await runtime.store.mutate(lambda s: s.state.__setitem__("last_failure_at", stamp))


async def _run_guarded(
    context: Any, runtime: LifeRuntime, cfg: LifeConfig, decision: Decision
) -> None:
    try:
        if decision.choice == WIND_DOWN:
            await _run_wind_down(context, runtime, cfg)
        else:
            await run_session(runtime.store, cfg, decision, _deps(context, runtime, cfg))
            await _remind_login(context, runtime)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        log.warning(LogEvent("session.crashed", error=exc))
        try:
            await runtime.store.mutate(
                lambda s: s.state.__setitem__("last_failure_at", runtime.clock(context).timestamp())
            )
        except Exception as inner:
            log.warning(LogEvent("failure_record.failed", error=inner))


async def _remind_login(context: Any, runtime: LifeRuntime) -> None:
    """B站登录失效后，一次上网结束时给发起人私聊提醒一次（尽力而为）。"""

    try:
        await runtime.login.remind_if_invalid(context)
    except Exception as exc:
        log.warning(LogEvent("bili_login.remind_failed", error=exc))


def _decide(context: Any, runtime: LifeRuntime, cfg: LifeConfig, *, manual: bool) -> Decision:
    moment   = runtime.clock(context)
    store    = runtime.store
    presence = persona_bridge.availability(context, cfg, moment)
    previous, today = str(store.state.get("day") or ""), day_key(moment)
    if previous and previous != today:
        log.info(
            LogEvent("daily_summary", day=previous, counts=stats.day_counts(store.state, previous))
        )
    roll_day(store.state, today)
    seed_interests(store.interests, cfg.seed_interests, moment.timestamp())
    return decide(
        cfg,
        store.state,
        store.episodes,
        store.threads,
        store.interests,
        moment,
        presence,
        runtime.rng,
        running = runtime.running,
        manual  = manual,
        works   = store.works,
    )


async def _tick(context: Any, *, manual: bool) -> Decision:
    cfg     = load_life_config(context)
    runtime = get_runtime(context)
    if not cfg.enabled or runtime.closing:
        # 关闭时不碰任何状态（连滚动日期、种子兴趣都不改）。
        return Decision(REST, "disabled" if not cfg.enabled else "closing")
    decision = _decide(context, runtime, cfg, manual=manual)
    if decision.choice == REST:
        at = runtime.clock(context).timestamp()
        await runtime.store.mutate(
            lambda s: s.state.__setitem__("last_decision", decision.record(at))
        )
        log.info(LogEvent("decision", choice=decision.choice, reason_code=decision.reason))
        return decision
    # 同步登记任务，避免两次检查同时通过门控而重复出发；决策由会话开始时写入状态。
    log.info(LogEvent("decision", choice=decision.choice, reason_code=decision.reason))
    task = runtime.spawn(_run_guarded(context, runtime, cfg, decision))
    if task is not None:
        runtime.task = task
    return decision


async def scheduled_travel(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    """在独立后台任务里等待 Codex，留出上网和聊天的执行通道。"""
    cfg = load_life_config(context)
    if not cfg.enabled or not cfg.travel_enabled:
        return []
    runtime = get_runtime(context)
    if runtime.closing or (runtime.travel_task is not None and not runtime.travel_task.done()):
        return []
    day                 = runtime.clock(context).astimezone(TRAVEL_ZONE).date()
    runtime.travel_task = runtime.spawn(generate_travel_day(context, day))
    return []


async def scheduled_tick(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    """每 15 分钟检查一次：门控与决策同步完成，上网交给后台任务；新的经历、日记和查明白的事发布到统一记忆。"""

    try:
        await _tick(context, manual=False)
    except Exception as exc:
        log.warning(LogEvent("tick.failed", error=exc))
    try:
        cfg = load_life_config(context)
        if cfg.enabled:
            runtime = get_runtime(context)
            await memory_bridge.publish(
                context,
                runtime.store,
                cfg,
                runtime.clock(context).timestamp(),
                settled=not runtime.running,
            )
    except Exception as exc:
        log.warning(LogEvent("memory_publish.failed", error=exc))
    return []


# ───────────────────────────── 聊天侧服务 ─────────────────────────────


async def turn_context(
    payload: dict[str, Any], context: PluginContextProtocol
) -> dict[str, Any] | None:
    """每轮回复前的取用：纯内存选择，失败或关闭时返回 ``None``。

    朋友这一轮发来视频、她这会儿正好能看时，同步登记一次上网（看这个视频），不等它看完。
    """

    try:
        cfg = load_life_config(context)
        if not cfg.enabled:
            return None
        runtime  = get_runtime(context)
        store    = runtime.store
        moment   = runtime.clock(context)
        text     = payload.get("text") if isinstance(payload, dict) else ""
        presence = persona_bridge.availability(context, cfg, moment)
        slots    = (
            persona_bridge.upcoming_plans(context, moment)
            if isinstance(text, str) and turn_context_mod.wants_plans(text)
            else []
        )
        ready = watch_readiness(
            cfg, store.state, store.episodes, moment, presence, running=runtime.running
        )
        response, dirty = turn_context_mod.turn_context(
            store, cfg, payload, moment, runtime.rng, slots, ready=ready, activity=presence.activity
        )
        watch = (response or {}).get("watch") or {}
        if watch.get("id") and watch.get("status") == "now":
            await _tick(context, manual=False)
        elif dirty:
            runtime.spawn(store.flush())
        return response
    except Exception as exc:
        log.warning(LogEvent("turn_context.failed", error=exc))
        return None


async def export_memes(
    payload: dict[str, Any], context: PluginContextProtocol
) -> dict[str, Any] | None:
    """梗图分页导出：只导出 ready，按 approved_at 升序；revoked 是此后被关掉或淘汰的。"""

    try:
        if not load_life_config(context).enabled:
            return None
        runtime = get_runtime(context)
        page    = await memes_mod.export_page(
            runtime.store,
            payload if isinstance(payload, dict) else {},
            runtime.clock(context).timestamp(),
        )
        if page["memes"]:
            runtime.spawn(runtime.store.flush())
        return page
    except Exception as exc:
        log.warning(LogEvent("export_memes.failed", error=exc))
        return None


def migrate_owner(migration: OwnerMigration, *, context: PluginContextProtocol) -> int:
    runtime = get_runtime(context)
    job     = runtime.watch_job
    if job:
        _, actor = video_commands.video_job_scopes(job.record["key"])
        if actor in {migration.source_scope, migration.target_scope}:
            if job.task and not job.task.done():
                raise ValueError("请在视频阅读任务结束后再绑定。")

            def clear_completed_job() -> None:
                # status 优先查内存。合并后以按发起人去重的持久化记录为准。
                if runtime.watch_job is job:
                    runtime.watch_job = None

            migration.after.append(clear_completed_job)
    return runtime.store.migrate_video_jobs(migration)


async def forget(scope: str, context: PluginContextProtocol) -> None:
    """Core 的忘掉一个范围（``plugin.json`` 的 ``forget``）：这个范围发起的 ``/life watch``。

    ``enabled`` 关着时同样清。她看过的视频等经历不记是谁发起的，各会话共用，不在这里删。
    """

    await video_commands.forget(get_runtime(context), scope)
    log.info(LogEvent("watch.forgotten", scope=scope))


# ───────────────────────────── /life ─────────────────────────────


async def _run_command(context: Any) -> CommandOutcome:
    cfg = load_life_config(context)
    if not cfg.enabled:
        return CommandOutcome("error", result_text=_DISABLED_TIP)
    decision = await _tick(context, manual=True)
    if decision.choice == REST:
        return CommandOutcome("error", result_text=f"这会儿不上网：{decision.reason}")
    if decision.choice == WIND_DOWN:
        return CommandOutcome(
            "accepted", result_text="已安排一次睡前整理，稍后用 /life status 看看。"
        )
    return CommandOutcome("accepted", result_text="已安排一次上网，稍后用 /life recent 看看。")


async def _meme_command(store: LifeStore, rest: str, now: float) -> CommandOutcome:
    parts = rest.split()
    if len(parts) != 2 or parts[0].lower() not in ("on", "off"):
        return CommandOutcome("error", result_text="用法: /life meme on|off <短ID>")
    return await memes_mod.set_enabled(store, parts[1], parts[0].lower() == "on", now)


async def _login_command(
    context: Any, runtime: LifeRuntime, rest: str, user_id: int | str | None
) -> CommandOutcome:
    sub = rest.strip().lower()
    if sub in ("", "start", "开始"):
        return await runtime.login.start(context, user_id)
    if sub in ("status", "状态"):
        fetcher = BoundedFetcher(context.http_session, runtime.credential)
        return CommandOutcome(
            "completed",
            result_text=await runtime.login.status(fetcher, runtime.clock(context).tzinfo),
        )
    if sub in ("cancel", "取消"):
        return await runtime.login.cancel(user_id)
    return CommandOutcome("error", result_text="用法: /life login [status|cancel]")


async def handle(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    # 按 Core 解析到的子命令分发：run、logout 等精确命令后面多了文字时 Core 停在根命令，这里
    # 回复未知子命令，不把它当成那条命令执行。
    action, rest = resolve_context_subcommand(context, "xiaoqing_life.life", request.args)
    runtime = get_runtime(context)
    cfg     = load_life_config(context)
    moment  = runtime.clock(context)
    store   = runtime.store
    if action == "help":
        return segments(commands.HELP_TEXT)
    if action == "status" or not request.args.strip():
        presence = persona_bridge.availability(context, cfg, moment)
        return segments(
            commands.status_text(store, cfg, presence, moment, bili=runtime.login.status_line())
        )
    if action == "recent":
        return segments(commands.recent_text(store, moment))
    if action == "slang":
        return segments(commands.slang_text(store, moment))
    if action == "threads":
        return segments(commands.threads_text(store))
    if action == "works":
        return segments(commands.works_text(store))
    if action == "dossier":
        return segments(commands.dossier_text(store, rest, moment))
    if action == "stats":
        return segments(stats.stats_text(store.state))
    if action == "methods":
        return segments(commands.methods_text(store))
    if action == "memes":
        return segments(memes_mod.list_text(store))
    if action == "resonance":
        return segments(commands.resonance_text(store, moment))
    if action == "meme":
        return (await _meme_command(store, rest, moment.timestamp())).segments()
    if action == "run":
        return (await _run_command(context)).segments()
    if action == "watch":
        deps = _deps(context, runtime, cfg)
        return await video_commands.command(
            context, runtime, cfg, rest, request.user_id, request.group_id, deps
        )
    if action == "login":
        return (await _login_command(context, runtime, rest, request.user_id)).segments()
    if action == "logout":
        return command_result(await runtime.login.logout())
    if action == "forget":
        return (await commands.forget_term(store, rest)).segments()
    return command_result(f"未知子命令。\n\n{commands.HELP_TEXT}", "error")
