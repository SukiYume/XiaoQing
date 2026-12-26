"""运行中任务的登记、接着办事会话后台执行、当轮交付或主动发送、停止与关闭收尾。

她主动发回会话的话（后台任务的结果、定时任务的回报、进度）发出前交给聊天侧收尾（``_finished``），
和当轮回复、聊天回复是同一套清理；待批准项的原文不经过收尾，一个字不改。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import shutil
import sys
import time
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

from core.sdk.address import is_private_scope, parse_scope, scoped_owner
from core.sdk.ai import image_message_adapter
from core.sdk.delivery import (
    CommandOutcome,
    DeliveryReceipt,
    DeliverySegments,
)
from core.sdk.interfaces import OwnerMigration
from core.sdk.plugin_base import offer_material
from core.sdk.public_errors import public_error_message
from core.shared.atomic_store import keyed_path_lock
from core.shared.lifecycle import await_owned
from core.shared.log import LogEvent
from core.shared.text import redact

from . import receipts
from .approvals import ApprovalStore, approval_requests, call_key, pending_block
from .config import AgentConfig
from .delivery import (
    NOTHING_TO_ADD,
    PartReport,
    deliver_outcome,
    outcome_message,
    upload_each,
)
from .loop import WRAP_UP_SECONDS, run_agent_loop
from .memory import mark_used, recall_for_session, record_task, redact_scope
from .prompts import (
    MEDIA_HISTORY_CHARS,
    build_system_message,
    build_turn_message,
    capability_summary,
    configured_bot_name,
    current_time,
    self_description,
)
from .schedules import live_chains, schedule_tools, user_schedules
from .sessions import Session, SessionStore, settle_turn
from .shells import resolve_shell
from .skills import find_skills, skill_index
from .tasks import (
    MAX_RECORDS_PER_CHAT,
    Actor,
    AgentTask,
    ChatRef,
    Outcome,
    PartResults,
    TaskStore,
    Unattended,
    describe_record,
    new_task_id,
    record_initiator,
)
from .tools import (
    Tool,
    ToolEnv,
    ToolError,
    ToolResult,
    build_tools,
    decide_approval,
    image_ref,
    service_contract,
)
from .triage import read_answers

log = logging.getLogger(__name__)

# 硬超时比收尾调用的时限再晚半分钟，只兜住卡死的模型或工具调用。
_HARD_TIMEOUT_GRACE         = WRAP_UP_SECONDS + 30.0
_STOP_WAIT_SECONDS          = 10.0
_UPLOAD_AFTER_REPLY_SECONDS = 1.5
_DELIVERY_STATES            = {True: "sent", False: "failed", None: "unknown"}
_PLAN_MARKS                 = {"done": "✓", "in_progress": "▶", "pending": "·"}
_MAX_NOTE_CHARS             = 1000
_MAX_PENDING_NOTES          = 10
# 定时任务的结果递进账本时：素材的种类、多久后不再说；正文超过账本上限、带文件的直接发。
_RESULT_KIND         = "schedule_result"
_RESULT_EXPIRY_HOURS = 48
_MAX_OFFER_CHARS     = 2000
# 聊天里要她停下、补充或问进度，而这个会话里没有在办的事时她说的话
NOTHING_RUNNING = "现在手上没有在办的事"


def _receipt(report: Callable[[bool | None], Awaitable[None]]) -> DeliveryReceipt:
    return DeliveryReceipt(
        commit   = partial(report, True),
        rollback = partial(report, False),
        unknown  = partial(report, None),
    )


async def _upload_after_reply(
    context: Any, chat: ChatRef, files: list[Path], report: PartReport
) -> None:
    remaining = set(files)

    async def settled(paths: list[Path], sent: bool | None) -> None:
        remaining.difference_update(paths)
        await report(paths, sent)

    try:
        if files:
            # 留出正文先于附件到达聊天窗口的时间。
            await asyncio.sleep(_UPLOAD_AFTER_REPLY_SECONDS)
            await upload_each(context, chat, files, on_result=settled)
    finally:
        if remaining:
            await report(sorted(remaining), False)


async def _finished(context: Any, text: str) -> str:
    """交给聊天侧的 ``chat.finish_text`` 收尾后的文字；没有这项服务或它这次不可用时原样返回。"""

    service = context.capabilities.services.get("chat.finish_text")
    if service is None or not text.strip():
        return text
    try:
        return str((await service({"text": text}))["text"])
    except (RuntimeError, PermissionError, TimeoutError) as exc:
        log.warning(LogEvent("finish_text.skipped", error=exc))
        return text


async def tell(context: Any, chat: ChatRef, text: str) -> None:
    """她主动发回会话的一句不属于任何任务的话：和任务结果一样先交给聊天侧收尾，群里 @ 发起人。"""

    await deliver_outcome(context, chat, Outcome(await _finished(context, text)), mention=True)


def _scene(chat: ChatRef) -> str:
    if chat.is_private:
        return "和发起人的私聊"
    return (
        f"群聊 {chat.group_id}，群里其他人都能看到回复。标着（仅私聊）的命令在这里不能用，"
        "需要它们时直接请发起人私聊再问；不要把发起人没要求公开的私人数据发到群里"
    )


class AgentRuntime:
    """当前插件实例共享的任务运行时；所有后台任务都由它创建并在关闭时收回。"""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir                      = data_dir
        self.store                         = TaskStore(data_dir)
        self.sessions                      = SessionStore(data_dir)
        self.approvals                     = ApprovalStore(data_dir)
        self.running: dict[str, AgentTask] = {}
        self.accepting                     = True
        # 所有还没结束的任务协程，包括已经做完、正在发送结果的；关闭时一起等。
        self._active: set[asyncio.Task[None]] = set()
        # 已经交给聊天侧作为当轮回复、还没收到发送回执的任务。
        self._awaiting_report: dict[str, AgentTask] = {}

    def _migrate_approvals(self, migration: OwnerMigration) -> int:
        count     = 0
        approvals = self.approvals.path
        migration.locks.enter_context(keyed_path_lock(approvals))
        data = self.approvals._read()
        for row in [*data["pending"], *data["ended"]]:
            if str(row["owner"]) == migration.alias:
                row["owner"] = migration.primary
                count += 1
        chains = data["exempt"].pop(migration.alias, {})
        count += len(chains)
        if chains:
            main = data["exempt"].setdefault(migration.primary, {})
            for chain, keys in chains.items():
                main[chain] = sorted(set(main.get(chain, ())) | set(keys))
        if count and migration.merge:
            migration.json(approvals, data)

        return count

    def migrate_owner(self, migration: OwnerMigration) -> int:
        source, target = migration.source_scope, migration.target_scope
        if migration.merge and any(
            str(task.chat.owner) in {migration.alias, migration.primary}
            for task in [*self.running.values(), *self._awaiting_report.values()]
        ):
            raise ValueError("请等正在运行的 Agent 任务完成后再试。")
        count = self._migrate_approvals(migration)

        source_root = self.data_dir / "workspaces" / source
        target_root = self.data_dir / "workspaces" / target

        def move_record(row: dict[str, Any]) -> None:
            row.update(chat=target, person_id=migration.primary)
            row["files"] = [
                str(target_root / path.relative_to(source_root))
                if path.is_relative_to(source_root)
                else str(path)
                for path in map(Path, row["files"])
            ]

        tasks       = self.store._path(source)
        destination = self.store._path(target)
        if tasks.exists():
            for path in (tasks, destination):
                migration.locks.enter_context(keyed_path_lock(path))
            old = self.store._read(tasks)
            count += len(old)
            if migration.merge:
                for row in old:
                    move_record(row)
                merged = {row["task_id"]: row for row in [*old, *self.store._read(destination)]}
                migration.json(destination, {"tasks": list(merged.values())})
                migration.stage(tasks, None)
        for path in self.store.transcript_root.glob("*.json"):
            record = json.loads(path.read_bytes())
            if record["task"]["chat"] == source:
                count += 1
                if migration.merge:
                    move_record(record["task"])
                    migration.json(path, record)

        chat_keys = {
            source,
            *(path.parent.name for path in self.sessions.root.glob(f"*/{source}.json")),
        }
        for chat_key in chat_keys:
            session = self.sessions.owner_path(chat_key, source)
            if not session.is_file():
                continue
            count += 1
            if migration.merge:
                destination = self.sessions.owner_path(
                    target if chat_key == source else chat_key, target
                )
                for path in (session, destination):
                    migration.locks.enter_context(keyed_path_lock(path))
                old = json.loads(session.read_bytes())
                if destination.exists():
                    main = json.loads(destination.read_bytes())
                    if not main.get("cleared"):
                        main["turns"] = [*old.get("turns", []), *main.get("turns", [])]
                        old           = main
                migration.json(destination, old)
                migration.stage(session, None)
        for path in filter(Path.is_file, source_root.rglob("*")):
            count += 1
            if migration.merge:
                other   = target_root / path.relative_to(source_root)
                content = path.read_bytes()
                if other.exists() and other.read_bytes() != content:
                    raise ValueError(f"Agent 工作区文件重名，请先调整文件名 {path.name}")
                migration.stage(other, content)
                migration.stage(path, None)
        return count

    def workspace(self, chat: ChatRef) -> Path:
        return self.data_dir / "workspaces" / chat.key

    def running_in(self, chat: ChatRef) -> list[AgentTask]:
        """本会话运行中的任务；群里不分发起人，和工作目录、任务记录的范围一致。"""

        return [task for task in self.running.values() if task.chat.key == chat.key]

    async def recent_records(self, chat: ChatRef, limit: int) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        records = await self.store.recent(chat.key, limit + len(self.running))
        running = set(self.running)
        return [item for item in records if item["task_id"] not in running][-limit:]

    # ──────────────────── 启动与执行 ────────────────────

    def _admission(self, config: AgentConfig, chat: ChatRef, *, admin: bool) -> str:
        """名额按身份分开算：Bot 管理员的任务不和其他人的任务抢名额。"""

        pool = [task for task in self.running.values() if task.admin == admin]
        if admin:
            if len(pool) >= config.max_admin_tasks:
                return (
                    f"已经有 {len(pool)} 个任务在跑了，等它们做完，或者用 /agent stop 停掉一个再来"
                )
            return ""
        if config.max_member_tasks <= 0:
            return "这类事我现在帮不了你"
        mine = sum(1 for task in pool if task.chat.owner == chat.owner)
        if mine >= config.max_tasks_per_member:
            return "我手上还在帮你办上一件，等它好了再找我这个吧；不想等了就跟我说一声停下"
        if len(pool) >= config.max_member_tasks:
            return "这会儿手上帮大家办的事太多了，过一会儿再找我吧"
        return ""

    def start(
        self,
        context: Any,
        config: AgentConfig,
        chat: ChatRef,
        *,
        request_text: str,
        source: str,
        sender: str                       = "",
        admin: bool                       = False,
        plugins: tuple[str, ...]          = (),
        history: Sequence[dict[str, Any]] = (),
        images: Sequence[str]             = (),
        image_files: Sequence[str]        = (),
        image_description_available: bool = False,
        quoted_text: str                  = "",
        persona: str                      = "",
        recent_self: str                  = "",
        style_note: str                   = "",
        unattended: Unattended | None     = None,
    ) -> AgentTask | str:
        """登记并在后台启动任务；不能启动时返回给发起人看的原因。

        ``unattended`` 是定时任务到点的一次运行：没有人在场，结果怎么送到见 ``_deliver_unattended``。
        """

        if not self.accepting:
            return "我这边正要重启，等会儿再找我"
        refused = self._admission(config, chat, admin=admin)
        if refused:
            return refused
        task_id = new_task_id()
        while task_id in self.running:
            task_id = new_task_id()
        task = AgentTask(
            task_id                     = task_id,
            chat                        = chat,
            request_text                = request_text.strip(),
            source                      = source,
            plugins                     = plugins,
            quoted_text                 = quoted_text.strip(),
            image_files                 = list(image_files),
            image_description_available = image_description_available,
            sender                      = sender.strip(),
            admin                       = admin,
            persona                     = persona,
            recent_self                 = recent_self.strip(),
            style_note                  = style_note.strip(),
            unattended                  = unattended,
        )
        self.running[task_id] = task
        task.runner           = asyncio.create_task(
            self._run(context, config, task, list(history), list(images)),
            name=f"xiaoqing-agent:{task_id}",
        )
        self._active.add(task.runner)
        task.runner.add_done_callback(partial(self._forget, task))
        log.info(
            LogEvent(
                "task.started",
                task          = task_id,
                chat          = chat.key,
                source        = source,
                request_chars = len(task.request_text),
            )
        )
        return task

    async def _new_env(self, context: Any, config: AgentConfig, task: AgentTask) -> ToolEnv:
        """这个任务的工具环境：会话的工作目录、这个任务的产出目录、解释器、Shell 和时间预算。"""

        workspace = self.workspace(task.chat)
        out_dir   = workspace / "out" / task.task_id
        await asyncio.to_thread(out_dir.mkdir, parents=True, exist_ok=True)
        return ToolEnv(
            context       = context,
            config        = config,
            task          = task,
            workspace     = workspace,
            out_dir       = out_dir,
            python        = config.python or sys.executable,
            shell         = resolve_shell(config.shell),
            deadline      = time.monotonic() + config.task_timeout_seconds,
            send_progress = partial(self._send_progress, context, task),
            approvals     = self.approvals,
        )

    def _remove_empty_output(self, task: AgentTask) -> None:
        with contextlib.suppress(OSError):
            (self.workspace(task.chat) / "out" / task.task_id).rmdir()

    async def decide_in_person(
        self,
        context: Any,
        config: AgentConfig,
        approval_id: str,
        approve: bool,
        *,
        source: str,
        request_text: str,
    ) -> ToolResult:
        """用当前私聊权限执行命令或 Web 上的明确决定，并保存结果。"""
        task = AgentTask(
            task_id      = new_task_id(),
            chat         = ChatRef(context.principal.user_id, None),
            request_text = request_text,
            source       = source,
            admin        = context.capabilities.is_bot_admin,
        )
        env = await self._new_env(context, config, task)
        try:
            result = await decide_approval(env, approval_id, approve)
            if env.processes.by_id:
                result.content += (
                    "\n启动的后台进程已经随这次决定结束：用命令或网页同意时，不留着它运行。要接着用，"
                    "在聊天里跟我说重新启动；以后直接在聊天里回复同意，那一轮会启动它并接着用。"
                )
            task.status = "failed" if result.state == "error" else "done"
            task.outcome = Outcome(result.content, status=task.status)
            task.finished_at = time.time()
            task.activity    = "已结束"
            await self._persist(task, [])
            return result
        finally:
            try:
                await await_owned(env.processes.stop_all())
            finally:
                self._remove_empty_output(task)
                # 命令和 Web 审批只返回正文，释放没有发送的命令附件。
                await receipts.release(task.held_receipts)

    async def _prepare(
        self,
        context: Any,
        config: AgentConfig,
        task: AgentTask,
        env: ToolEnv,
        history: list[dict[str, Any]],
        images: list[str],
    ) -> tuple[dict[str, Tool], list[dict[str, Any]], Session]:
        """准备这一轮：接上发起人的办事会话（隔太久没说话就开新会话），追加这句话。

        分流这次选的服务和会话里用过的服务，命令说明按当前目录和权限重新生成，放进系统提示。
        私聊里他还有待批准项时，先按这句话照他的回答办
        （``_answer_pending``），回报和还在等他的几条写进这一轮的请求。
        """

        task.note_blocker = env.next_step_blocker
        image_refs        = [env.image_ref(Path(file)) for file in task.image_files]
        now, zone = current_time(context)
        owner = task.chat.owner
        if task.unattended is not None:
            task.unattended = await self._with_exemptions(context, owner, task.unattended)
        tools = {**build_tools(env), **schedule_tools(env)}
        session = await self.sessions.load(task.chat, idle_seconds=config.session_idle_minutes * 60)
        if session is None:
            session = await self.sessions.new_session(task.chat)
        # 还没有轮次：刚开的会话，或者只固定了模型的。
        fresh  = not session.turns
        recent = await self.recent_records(task.chat, config.history_tasks) if fresh else []
        memory = session.memory
        if fresh and config.use_memory:
            memory, used = await recall_for_session(context, task)
            if used:
                self._track(mark_used(context, task.chat.key, used))
        # 续聊沿用服务选择，说明按当前目录和权限重新生成，随系统提示一起替换。
        catalog              = context.get_command_catalog()
        selected             = {*task.plugins, *session.plugins}
        contracts: list[str] = []
        for plugin in dict.fromkeys(root.plugin for root in catalog if root.plugin in selected):
            lines = service_contract(context, plugin)
            if lines:
                env.selected_plugins.add(plugin)
                contracts.extend(lines)
        env.system_plugins = frozenset(env.selected_plugins)
        env.catalog_plugins.update(env.selected_plugins.intersection(task.plugins))
        # 运行环境、自述和技能索引写着本机路径，只给能用本机工具的任务。
        local  = context.capabilities.local_tools is not None
        skills = await asyncio.to_thread(find_skills, self.data_dir, config) if local else []
        system = build_system_message(
            bot_name     = configured_bot_name(context),
            sender       = task.sender,
            task         = task,
            local        = local,
            timezone     = zone,
            scene        = _scene(task.chat),
            python       = env.python,
            shell        = env.shell.label,
            workspace    = str(env.workspace),
            capabilities = capability_summary(catalog, context.principal),
            skills       = skill_index(skills),
            contracts    = contracts,
            memory       = memory,
            self_text    = self_description(context) if local else "",
        )
        # 当前身份、人设和工具以本轮配置为准；已经发生的对话继续保留。
        session.system       = system
        session.memory       = memory
        task.continues       = session.last_task_id
        env.session_requests = tuple(
            text for turn in session.turns for text in (turn["request"], *turn["updates"])
        )
        # 固定以后失去管理员身份的人调不动 /agent model，他的任务走 agent 路由。
        if task.admin and session.model:
            env.pinned_model = session.model
        if task.unattended is not None:
            # 他排这件事时说的前几句也是原话；最后一句就是这一轮的“本轮原话”。
            env.session_requests = (*task.unattended.words[:-1], *env.session_requests)
        answered = await self._answer_pending(context, task, env)
        turn     = build_turn_message(
            task       = task,
            local      = local,
            now        = now,
            timezone   = zone,
            out_dir    = str(env.out_dir),
            history    = history,
            since      = 0.0 if fresh else session.updated_at,
            recent     = recent,
            images     = images,
            image_refs = image_refs,
            pending    = pending_block(answered, env.pending, zone),
        )
        ai = context.capabilities.ai
        if ai is not None and task.image_files:
            env.adapt_messages = await image_message_adapter(
                ai,
                [Path(file) for file in task.image_files],
                turn,
                description_available=task.image_description_available
                and not any(
                    item.get("referenced")
                    and item.get("media")
                    and len(str(item.get("text") or "").strip()) > MEDIA_HISTORY_CHARS
                    for item in history
                ),
            )
        return tools, [*session.messages(), turn], session

    async def _answer_pending(self, context: Any, task: AgentTask, env: ToolEnv) -> list[str]:
        """只处理发起人在当轮私聊亲自回答的审批，已结束的调用按终态阻止重复执行。"""

        if task.unattended is not None or not task.chat.is_private:
            return []
        env.pending, ended = await self.approvals.snapshot(task.chat.owner, time.time())
        if not env.pending and not ended:
            return []
        answers = await read_answers(
            context, said=task.request_text, pending=env.pending, ended=list(ended.values())
        )
        pending = {item.approval_id: call_key(item.name, item.args) for item in env.pending}
        reports: list[str] = []
        for answer in answers:
            tombstone = ended.get(answer.approval_id)
            if tombstone is not None:
                env.fenced[tombstone.key] = tombstone.report
                reports.append(tombstone.report)
                continue
            key = pending.get(answer.approval_id)
            if key is None:
                continue
            started = len(env.processes.by_id)
            try:
                result = await decide_approval(
                    env, answer.approval_id, answer.approve, always=answer.always
                )
            except ToolError as exc:
                reports.append(str(exc))
                continue
            finally:
                env.fenced[key] = "这条调用已经决定，本轮不再重复执行。"
            if len(env.processes.by_id) > started:
                result.content += (
                    "\n（这个后台进程在这一轮结束时就会终止：现在接着用 process 的 poll 等它跑完，"
                    "或者配合它把原来要做的事做完，拿到结果再回复他，不要只说已经启动。）"
                )
            reports.append(result.content)
            log.info(
                LogEvent("approval.decided", via="chat", approve=answer.approve, state=result.state)
            )
        return reports

    async def _with_exemptions(
        self, context: Any, owner: int | str, unattended: Unattended
    ) -> Unattended:
        """无人值守的运行开始前：去掉已经没有任务的那几串的免问清单，取这一串的免问项。

        免问清单只属于私聊里排的任务，群里排的这一步什么都不做。
        """

        if context.principal.group_id is not None:
            return unattended
        chains = live_chains(await user_schedules(context).entries()) | {unattended.chain}
        await self.approvals.keep_chains(owner, chains)
        return replace(unattended, exempt=await self.approvals.exemptions(owner, unattended.chain))

    async def _run(
        self,
        context: Any,
        config: AgentConfig,
        task: AgentTask,
        history: list[dict[str, Any]],
        images: list[str],
    ) -> None:
        env       : ToolEnv | None       = None
        outcome   : Outcome | None       = None
        session   : Session | None       = None
        messages  : list[dict[str, Any]] = []
        transcript: list[dict[str, Any]] = []
        try:
            await self.store.save(task)
            # 准备这一轮也算进硬超时：照他的回答执行的待批准项可能是很久的远端命令。
            async with asyncio.timeout(config.task_timeout_seconds + _HARD_TIMEOUT_GRACE):
                env = await self._new_env(context, config, task)
                try:
                    tools, messages, session = await self._prepare(
                        context, config, task, env, history, images
                    )
                    # 上下文过长时，执行循环把 messages 里较早的部分换成进度摘要；执行记录另存一份完整的
                    # 模型与工具往返。
                    transcript = list(messages)
                    outcome = await run_agent_loop(env, tools, messages, transcript=transcript)
                finally:
                    # 正常做完、出错、超时、停下和忘掉会话都经过这里：先收回后台进程，再收尾和交付。
                    await await_owned(env.processes.stop_all())
            task.status = outcome.status
        except asyncio.CancelledError:
            self._mark_stopped(task)
            # 停下的任务不会再发附件：命令为发送做的预留（比如取图）现在就释放。
            await receipts.release(task.held_receipts)
            raise
        except TimeoutError:
            task.status = "failed"
            task.error  = "任务超时"
            outcome = Outcome("这件拖得太久被我停了，没办完", status="failed")
        except Exception as exc:
            task.status = "failed"
            task.error = public_error_message(context, exc, component="xiaoqing_agent.task")
            outcome = Outcome("中途出了岔子，这件没办成", status="failed")
        finally:
            task.finished_at = time.time()
            task.outcome     = outcome
            task.activity    = "已结束"
            self.running.pop(task.task_id, None)
            self._remove_empty_output(task)
            task.note_blocker = None
            if env is not None and env.secrets:
                await asyncio.shield(
                    self._redact_turn(context, task, env, messages, transcript, outcome)
                )
            # 执行记录只存系统提示和这一轮：前面的轮次在各自任务的执行记录里。
            start = len(session.messages()) if session is not None else 0
            await asyncio.shield(self._persist(task, transcript[:1] + transcript[start:]))
            if session is not None and env is not None and not task.forgotten:
                # 压缩过的一轮存整段上下文：进度摘要、本轮请求和留下的原文，接替更早各轮的消息。
                kept = messages[1:] if env.compacted else messages[start:]
                await asyncio.shield(self._remember_turn(config, task, session, env, kept, outcome))
                if config.use_memory:
                    await asyncio.shield(
                        record_task(context, task, env.user_updates, transcript[start:], outcome)
                    )
            log.log(
                logging.WARNING if task.status == "failed" else logging.INFO,
                LogEvent(
                    "task.finished",
                    task        = task.task_id,
                    status      = task.status,
                    steps       = task.steps,
                    elapsed_s   = round(task.elapsed, 1),
                    model_calls = env.model_calls if env else 0,
                    model_s     = round(env.model_seconds, 1) if env else 0.0,
                    tool_s      = round(env.tool_seconds, 1) if env else 0.0,
                ),
            )
        if outcome is not None:
            if task.notes:
                # 已接收的补充可能在轮到处理前耗尽预算。
                missed       = "；".join(task.notes)[:200]
                outcome.text = (
                    f"{outcome.text}\n（你后来补的“{missed}”这次没来得及弄，还要的话再跟我说一声）"
                )
                task.notes.clear()
                task.note_images.clear()
            # 当轮还有人在等就交给它作为回复，否则主动发回原会话。
            if task.unattended is not None and env is not None:
                try:
                    await self._deliver_unattended(context, task, task.unattended, outcome, env)
                finally:
                    await receipts.release(task.held_receipts)
            elif not self._resolve_waiter(task, outcome):
                await self._deliver(context, task, outcome)

    async def _redact_turn(
        self,
        context: Any,
        task: AgentTask,
        env: ToolEnv,
        messages: list[dict[str, Any]],
        transcript: list[dict[str, Any]],
        outcome: Outcome | None,
    ) -> None:
        """这一轮执行过带凭据的命令：写记录之前把凭据从这一轮的原话、补充、往返消息和回复里隐去。
        往返消息有两份：要存进办事会话的上下文 ``messages``（压缩过时带着进度摘要）和执行记录
        ``transcript``。这个会话已经存下的同样的值也隐去：更早的任务记录和执行记录在这里，办事会话的
        前几轮在追加这一轮时（见 ``_remember_turn``），聊天记录和统一记忆交给它们各自的插件。
        哪一处没隐掉，在回复里告诉他。"""

        secrets             = sorted(env.secrets)
        missed: list[str]   = []
        task.request_text   = redact(task.request_text, secrets)
        task.updates[:]     = redact(task.updates, secrets)
        env.user_updates[:] = redact(env.user_updates, secrets)
        messages[:]         = redact(messages, secrets)
        transcript[:]       = redact(transcript, secrets)
        if outcome is not None:
            outcome.text = redact(outcome.text, secrets)
        try:
            await self.store.redact(task.chat.key, secrets)
        except Exception as exc:
            log.warning(LogEvent("task.redact.failed", task=task.task_id, error=exc))
            missed.append("以前的办事记录")
        chat = context.capabilities.services.get("chat.redact")
        if chat is not None:
            # 聊天那边不管出什么错，这一轮都照常收尾，只是告诉他聊天记录里的没隐掉。
            try:
                await chat({"values": secrets})
            except Exception as exc:
                log.warning(LogEvent("chat.redact.failed", error=exc))
                missed.append("聊天记录")
        if not await redact_scope(context, task.chat.key, secrets):
            missed.append("记忆")
        if missed and outcome is not None:
            outcome.text += f"\n（刚才那个值在{'、'.join(missed)}里没能隐掉，得你去删一下）"

    async def _remember_turn(
        self,
        config: AgentConfig,
        task: AgentTask,
        session: Session,
        env: ToolEnv,
        messages: list[dict[str, Any]],
        outcome: Outcome | None,
    ) -> None:
        """把这一轮接到会话后面，保留执行结果和本轮选用的服务名；这次任务里上下文压缩过时，
        ``messages`` 是带着进度摘要的整段上下文，更早各轮的消息由它接替。"""

        reply = outcome.text if outcome is not None else "（这件事被停下了，没有做完。）"
        turn  = {
            "task_id" : task.task_id,
            "request" : task.request_text,
            "updates" : list(env.user_updates),
            "reply"   : reply,
            "plugins" : sorted(env.catalog_plugins),
            "messages": settle_turn(messages, reply),
        }
        try:
            await self.sessions.append(
                task.chat,
                session,
                turn,
                max_turns = config.session_max_turns,
                redact    = sorted(env.secrets),
                absorbs   = env.compacted,
            )
        except Exception as exc:
            log.warning(LogEvent("session.save.failed", task=task.task_id, error=exc))

    def _forget(self, task: AgentTask, runner: asyncio.Task[None]) -> None:
        """任务协程结束后总是注销；还没开始就被取消的任务不会进入 ``_run`` 的收尾。"""

        self._active.discard(runner)
        self.running.pop(task.task_id, None)
        if task.status == "running":
            task.finished_at = time.time()
            self._mark_stopped(task)

    async def _persist(self, task: AgentTask, messages: list[dict[str, Any]]) -> None:
        """保存任务记录和执行记录；这个会话已经被忘掉的任务什么都不写。"""

        if task.forgotten:
            return
        try:
            await self.store.save(task)
            if messages:
                await self.store.save_transcript(task, messages)
        except Exception as exc:
            log.warning(LogEvent("task.persist.failed", task=task.task_id, error=exc))

    # ──────────────────── 交付 ────────────────────

    def _mark_stopped(self, task: AgentTask) -> None:
        """任务被取消：关闭中记为 interrupted，否则 cancelled；当轮还在等的人拿到“已经停下”。"""

        task.status = "cancelled" if self.accepting else "interrupted"
        self._resolve_waiter(task, Outcome("停下了", status=task.status))

    @staticmethod
    def _resolve_waiter(task: AgentTask, outcome: Outcome) -> bool:
        waiter = task.inline_waiter
        if waiter is not None and not waiter.done():
            waiter.set_result(outcome)
            return True
        return False

    async def _deliver(self, context: Any, task: AgentTask, outcome: Outcome) -> None:
        try:
            outcome.text = await _finished(context, outcome.text)
            # 群里结果可能隔很久才到、中间还有别人的任务：@ 发起人，说清是给谁的。
            result = await deliver_outcome(
                context,
                task.chat,
                outcome,
                mention   = True,
                on_result = partial(receipts.settle, task.held_receipts),
            )
        finally:
            # 发送中途取消或出错时，没轮到的附件不会再发，它们的回执在这里收尾。
            await receipts.release(task.held_receipts)
        task.delivery = _DELIVERY_STATES[result]
        if result is False:
            log.warning(LogEvent("result.delivery.failed", task=task.task_id))
        await self._persist(task, [])

    async def _deliver_unattended(
        self, context: Any, task: AgentTask, unattended: Unattended, outcome: Outcome, env: ToolEnv
    ) -> None:
        """定时任务优先交付待批准项，其余按到点、续跑和素材账本的结果交付。"""

        if env.held:
            # 结果照常发出，待批准项在它后面另外成条：完整的调用不和回复挤在一条里被拆开。
            await self._deliver(context, task, outcome)
            for request in approval_requests(env.held, env.config.approval_hours):
                result = await deliver_outcome(context, task.chat, Outcome(request))
                if result is False:
                    log.warning(LogEvent("approval.request.not_delivered", task=task.task_id))
            return
        if env.woke_later:
            task.delivery = "held"
            await self._persist(task, [])
            return
        # 递进账本的只有私聊里排的：群里排的说好了到点发回群并 @ 他，群账本不认发起人，也不 @。
        if (
            task.chat.is_private
            and task.status == "done"
            and not unattended.on_time
            and not outcome.files
            and len(outcome.text) <= _MAX_OFFER_CHARS
        ):
            offered = await offer_material(
                context,
                {
                    "scope"     : task.chat.key,
                    "kind"      : _RESULT_KIND,
                    "title"     : unattended.task[:200],
                    "detail"    : outcome.text,
                    "dedupe_key": task.task_id,
                    "source_ref": unattended.schedule_id,
                    "expires_at": time.time() + _RESULT_EXPIRY_HOURS * 3600,
                },
            )
            if offered is not None and offered.get("accepted"):
                task.delivery = "offered"
                await self._persist(task, [])
                return
        await self._deliver(context, task, outcome)

    def _track(self, coroutine: Coroutine[Any, Any, None]) -> None:
        delivery = asyncio.create_task(coroutine)
        self._active.add(delivery)
        delivery.add_done_callback(self._active.discard)

    async def _finish_inline(self, context: Any, task: AgentTask, uploads: list[Path]) -> None:
        async def settled(paths: list[Path], sent: bool | None) -> None:
            task.parts.results.update((f"file:{path}", sent) for path in paths)
            await receipts.settle(task.held_receipts, paths, sent)

        try:
            await _upload_after_reply(context, task.chat, uploads, settled)
        finally:
            self._apply_inline_delivery(task)
            await self._persist(task, [])

    @staticmethod
    def _apply_inline_delivery(task: AgentTask) -> None:
        """正文与附件的结果谁先到都一样：到齐或出现失败时才改写交付状态。"""

        combined = task.parts.state()
        if combined is not None and task.delivery in {"inline", "sent", "unknown"}:
            task.delivery = combined

    async def wait_inline(self, context: Any, task: AgentTask, seconds: float) -> Outcome | None:
        """最多等 ``seconds`` 秒；做完就把结果交给调用方，否则之后由任务自己发送。"""

        if seconds <= 0 or task.runner is None or task.runner.done():
            return None
        waiter: asyncio.Future[Outcome] = asyncio.get_running_loop().create_future()
        task.inline_waiter              = waiter
        try:
            await asyncio.wait((waiter,), timeout=seconds)
            return waiter.result() if waiter.done() else None
        except asyncio.CancelledError:
            if waiter.done() and not waiter.cancelled():
                # 等待方取消时，已交给它的结果转为主动发送。
                self._track(self._deliver(context, task, waiter.result()))
            raise
        finally:
            task.inline_waiter = None
            waiter.cancel()

    async def inline_reply(
        self, context: Any, task: AgentTask, outcome: Outcome
    ) -> list[dict[str, Any]]:
        """当轮回复：文字和图片作为返回段，其他文件随后另外上传。"""

        if outcome.text.strip() and not (await _finished(context, outcome.text)).strip():
            # 整句都是聊天侧收尾时会去掉的东西（比如只写了一个发不了的表情标记）：前面补上没有话要交代时的
            # 那一句，这一轮不会没有回复。
            outcome = replace(outcome, text=f"{NOTHING_TO_ADD} {outcome.text}")
        message, images, uploads = outcome_message(outcome)
        task.delivery     = "inline"
        task.inline_files = [str(path) for path in images]
        task.parts        = PartResults(1 + len(uploads))
        # 不随这次回复发出的命令附件不会再发了，它们的回执现在就释放。
        await receipts.release(task.held_receipts, keep=[*images, *uploads])
        # 当轮回复由聊天侧发出，发没发出去要等它回报（report_delivery）。
        self._awaiting_report[task.task_id] = task
        self._track(self._finish_inline(context, task, uploads))
        return message

    def command_reply(
        self, task: AgentTask, message: list[dict[str, Any]], status: str
    ) -> list[dict[str, Any]]:
        """``/agent run`` 直接返回的当轮结果没有聊天侧回报，改由 Core 的发送回执回报。

        ``status`` 是当轮等到的结局，转到后台时为空串。
        """

        receipt = (
            _receipt(partial(self.report_delivery, task.task_id))
            if task.task_id in self._awaiting_report
            else None
        )
        outcome = CommandOutcome(
            "completed" if status == "done" else "accepted" if not status else "unknown"
        )
        return DeliverySegments(message, receipt, outcome=outcome)

    async def report_delivery(self, task_id: str, delivered: bool | None) -> None:
        """当轮回复正文的发送结果（聊天侧回报或命令回复的回执），与附件结果一起汇总交付状态。"""

        task = self._awaiting_report.pop(task_id, None)
        if task is None:
            return
        # 回复里内嵌的命令图片和回复一起发出，按同一个结果结算。
        await receipts.settle(task.held_receipts, task.inline_files, delivered)
        if delivered is False:
            log.warning(LogEvent("inline_reply.not_delivered", task=task_id))
        task.parts.results["message"] = delivered
        self._apply_inline_delivery(task)
        await self._persist(task, [])

    async def _send_progress(
        self, context: Any, task: AgentTask, text: str, files: list[str]
    ) -> bool | None:
        return await deliver_outcome(
            context,
            task.chat,
            Outcome(await _finished(context, text), files),
            on_result=partial(receipts.settle, task.held_receipts),
        )

    # ──────────────────── 查询与停止 ────────────────────

    def _find(self, chat: ChatRef, task_id: str, actor: Actor) -> AgentTask | None:
        """按 ID 找运行中的任务；其他会话的任务只有 Bot 管理员能指名查看或操作。"""

        task = self.running.get(task_id)
        if task is None or (task.chat.key != chat.key and not actor.admin):
            return None
        return task

    def select(self, chat: ChatRef, task_id: str, actor: Actor) -> list[AgentTask] | str:
        """选出 ``actor`` 要停止或追加要求的任务；找不到、无权或有歧义时返回说明。

        只有发起人和 Bot 管理员能动一个任务。``all`` 是本会话里 ``actor`` 能动的全部任务；
        不带 ID 时只有恰好一个才选中它，多个时要指明，不会扩大成全部。
        """

        task_id = task_id.strip()
        if task_id and task_id.casefold() != "all":
            task = self._find(chat, task_id, actor)
            if task is None:
                return f"没有找到运行中的任务 {task_id}。"
            if not actor.manages(task):
                return f"任务 {task_id} 不是你发起的，只有发起人或 Bot 管理员能停止或补充它。"
            return [task]
        running = self.running_in(chat)
        tasks   = [task for task in running if actor.manages(task)]
        if not tasks and running:
            return "现在在跑的任务不是你发起的，只有发起人或 Bot 管理员能停止或补充它。"
        if task_id or len(tasks) <= 1:
            return tasks
        listing = "\n".join(f"[{task.task_id}] {task.request_text[:60]}" for task in tasks)
        return (
            f"现在有 {len(tasks)} 个任务在跑：\n{listing}\n"
            "请指明是哪一个（任务ID），全部的话说 all。"
        )

    async def stop(self, chat: ChatRef, task_id: str, actor: Actor) -> list[AgentTask] | str:
        targets = self.select(chat, task_id, actor)
        if isinstance(targets, str):
            return targets
        await self._cancel_tasks(targets)
        return targets

    @staticmethod
    async def _cancel_tasks(tasks: list[AgentTask]) -> None:
        runners = [task.runner for task in tasks if task.runner is not None]
        for runner in runners:
            runner.cancel()
        if runners:
            await asyncio.wait(runners, timeout=_STOP_WAIT_SECONDS)

    async def forget_scope(self, scope: str) -> None:
        """停止会话任务，删除工作区和会话记录，私聊同时清除该用户的审批与豁免。"""

        tasks = [
            task
            for task in (*self.running.values(), *self._awaiting_report.values())
            if task.chat.key == scope
        ]
        for task in tasks:
            task.forgotten = True
        await self._cancel_tasks(tasks)
        await self.store.forget(scope)
        await self.sessions.forget(scope)
        workspace = self.data_dir / "workspaces" / scope
        if workspace.is_dir():
            await asyncio.to_thread(shutil.rmtree, workspace)

        if is_private_scope(scope):
            person = parse_scope(scope)
            await self.approvals.forget_owner(scoped_owner(person.channel_id, person.target_id))

    def add_note(
        self,
        chat: ChatRef,
        task_id: str,
        note: str,
        actor: Actor,
        sender: str = "",
        *,
        image_files: Sequence[str] = (),
    ) -> str:
        """把追加要求交给运行中的任务，下一步开始前生效；只接受发起人和 Bot 管理员的补充。

        补充时附带的图片随这条要求交给任务：编号写进要求里，``read_image`` 可以打开。
        """

        targets = self.select(chat, task_id, actor)
        if isinstance(targets, str):
            return targets
        if not targets:
            return NOTHING_RUNNING
        if len(targets) != 1:
            return "补充的要求只能给一件事，说一下是哪一件（任务ID）"
        task = targets[0]
        if task.note_blocker is not None and task.note_blocker():
            return "那件已经在收尾了，这条等它完了再跟我说"
        text = note.strip()[:_MAX_NOTE_CHARS]
        if not text and not image_files:
            return "要补充什么？"
        if len(task.notes) >= _MAX_PENDING_NOTES:
            return "前面补的几条还没轮到，等它跟上再说"
        if image_files:
            task.note_images.extend(image_files)
            refs = "、".join(image_ref(Path(file)) for file in image_files)
            text = f"{text}（附图 {refs}，用 read_image 查看）".strip()
        task.notes.append(f"{sender}：{text}" if sender and not chat.is_private else text)
        if actor.user_id == task.chat.owner:
            task.updates.append(text)
        return "好，加上了，下一步就按这个来"

    def spoken_status(self, chat: ChatRef, task_id: str, actor: Actor) -> str:
        """聊天里被问到进度时她说的话：每件在办的事一句，是哪件、做到哪儿、已经多久。

        ``task_id`` 找不到对应的任务时说本会话全部在办的事。
        """

        wanted = task_id.strip()
        found  = self._find(chat, wanted, actor) if wanted and wanted.casefold() != "all" else None
        tasks  = [found] if found is not None else self.running_in(chat)
        if not tasks:
            return NOTHING_RUNNING
        lines: list[str] = []
        for task in tasks:
            others = not chat.is_private and task.chat.owner != actor.user_id and task.sender
            whose  = f"{task.sender}的" if others else ""
            step   = task.activity
            if task.plan:
                done = sum(item["status"] == "done" for item in task.plan)
                step += f"，{len(task.plan)} 步做完了 {done} 步"
            spent = (
                f"{task.elapsed:.0f} 秒" if task.elapsed < 90 else f"{task.elapsed / 60:.0f} 分钟"
            )
            lines.append(f"{whose}“{task.request_text[:40]}”还在弄（{step}），已经 {spent}了")
        return "\n".join(lines)

    def status_text(self, chat: ChatRef, task_id: str, actor: Actor) -> str:
        """``/agent status`` 的任务清单：本会话运行中的任务谁都能看；指定 ID 查其他会话的任务只给 Bot 管理员。"""

        wanted = task_id.strip()
        if wanted and wanted.casefold() != "all":
            found = self._find(chat, wanted, actor)
            if found is None:
                return f"没有找到运行中的任务 {wanted}。"
            tasks = [found]
        else:
            tasks = self.running_in(chat)
        if not tasks:
            return "没有正在运行的任务。"
        blocks: list[str] = []
        for task in tasks:
            initiator = record_initiator(task.record())
            lines     = [
                f"[{task.task_id}] {task.request_text[:100]}"
                + (f"（{initiator} 发起）" if initiator else ""),
                f"已运行 {task.elapsed:.0f} 秒，第 {task.steps} 步，{task.activity}",
            ]
            lines += [
                f"  {_PLAN_MARKS.get(item['status'], '·')} {item['step']}" for item in task.plan
            ]
            blocks.append("\n".join(lines))
        return "\n\n".join(blocks)

    async def history_text(self, chat: ChatRef) -> str:
        records = await self.store.recent(chat.key, 10)
        if not records:
            return "这个会话还没有 agent 任务记录。"
        return "\n".join(describe_record(item, for_model=False) for item in reversed(records))

    async def result_message(
        self, context: Any, chat: ChatRef, task_id: str
    ) -> list[dict[str, Any]] | str:
        """重新取出本会话一个已结束任务的结果，作为回复发出；附件随后单独发送。"""

        if task_id in self.running:
            return f"任务 {task_id} 还在运行，用 /agent status {task_id} 看进度。"
        records = await self.store.recent(chat.key, MAX_RECORDS_PER_CHAT)
        record  = next((item for item in records if item["task_id"] == task_id), None)
        if record is None:
            return f"这个会话里没有任务 {task_id} 的记录。"
        text = record["result"].strip()
        if not text:
            error  = record["error"].strip()
            detail = f"：{error}" if error else ""
            return f"任务 {task_id} 没有结果（{record['status']}{detail}）。"
        message, _, uploads = outcome_message(Outcome(text, record["files"]))
        parts = PartResults(1 + len(uploads))

        async def record_part(key: str, sent: bool | None) -> None:
            parts.results[key] = sent
            state              = parts.state()
            if state is not None:
                await self.store.update_delivery(chat.key, task_id, state)

        async def uploaded(paths: list[Path], sent: bool | None) -> None:
            for path in paths:
                await record_part(f"file:{path}", sent)

        if uploads:
            self._track(_upload_after_reply(context, chat, uploads, uploaded))
        return DeliverySegments(message, _receipt(partial(record_part, "message")))

    # ──────────────────── 生命周期 ────────────────────

    async def shutdown(self) -> None:
        """停下还在执行的任务；已经做完、正在发送结果的任务给一点时间发完。"""

        self.accepting = False
        runners        = [task.runner for task in self.running.values() if task.runner is not None]
        for runner in runners:
            runner.cancel()
        pending = tuple(self._active)
        if pending:
            _done, stuck = await asyncio.wait(pending, timeout=_STOP_WAIT_SECONDS)
            for leftover in stuck:
                leftover.cancel()
            if stuck:
                # 被取消的发送在各自的 finally 里结算回执，给它们一次收尾的机会。
                await asyncio.wait(stuck, timeout=_STOP_WAIT_SECONDS)
                log.warning(
                    LogEvent(
                        "shutdown.unwinding", count=sum(1 for item in stuck if not item.done())
                    )
                )
        await self._abandon_reports()

    async def _abandon_reports(self) -> None:
        """关闭后聊天侧不会再回报：已交出去的当轮回复结果未知，其余附件确定不会再发。"""

        for task_id, task in list(self._awaiting_report.items()):
            await asyncio.shield(self.report_delivery(task_id, None))
            await receipts.release(task.held_receipts)
            if task.delivery == "inline":
                # 附件上传还没回报就关闭：已交出去的部分结果未知。
                task.delivery = "unknown"
                await self._persist(task, [])
