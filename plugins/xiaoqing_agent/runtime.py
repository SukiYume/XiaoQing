"""运行中任务的登记、接着办事会话后台执行、当轮交付或主动发送、停止与关闭收尾。"""

from __future__ import annotations

import asyncio
import logging
import shutil
import sys
import time
from collections.abc import Coroutine, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import Any

from core.ai_images import image_message_adapter
from core.delivery import DeliveryReceipt, DeliverySegments, merge_delivery_outcomes
from core.log import LogEvent
from core.plugin_base import offer_material
from core.public_errors import public_error_message

from . import receipts
from .approvals import ApprovalStore, approval_requests, call_key, pending_block
from .config import AgentConfig
from .delivery import deliver_outcome, outcome_message, upload_each
from .loop import run_agent_loop
from .memory import recall_for_session, record_task
from .prompts import (
    HIDDEN_COMMANDS,
    MEDIA_HISTORY_CHARS,
    build_system_message,
    build_turn_message,
    capability_summary,
    configured_bot_name,
    current_time,
    self_description,
)
from .schedules import live_chains, schedule_tools
from .sessions import Session, SessionStore, settle_turn
from .shells import resolve_shell
from .tasks import (
    MAX_RECORDS_PER_CHAT,
    Actor,
    AgentTask,
    ChatRef,
    Outcome,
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
    catalog_lines,
    decide_approval,
    image_ref,
)
from .triage import read_answers

log = logging.getLogger(__name__)

# 硬超时在任务预算之外再留一点收尾时间，只兜住卡死的模型或工具调用。
_HARD_TIMEOUT_GRACE         = 120.0
_STOP_WAIT_SECONDS          = 10.0
_UPLOAD_AFTER_REPLY_SECONDS = 1.5
_PLAN_MARKS                 = {"done": "✓", "in_progress": "▶", "pending": "·"}
_MAX_NOTE_CHARS             = 1000
_MAX_PENDING_NOTES          = 10
_MAX_AWAITING_REPORTS       = 200
# 定时任务的结果递进账本时：素材的种类、多久后不再说；正文超过账本上限、带文件的直接发。
_RESULT_KIND         = "schedule_result"
_RESULT_EXPIRY_HOURS = 48
_MAX_OFFER_CHARS     = 2000


@dataclass
class _Resend:
    """补发一次结果的交付状态，和当轮交付同一条规则。

    文字和每个附件各有一个结果（送达、没发出、未知）。任一部分没发出就记 ``failed``；
    全部到齐后，全部确认为 ``sent``，其余为 ``unknown``。文字和附件谁先有结果都一样。
    """

    store   : TaskStore
    chat_key: str
    task_id : str
    expected: int = 1
    results : list[bool | None] = field(default_factory=list)
    settled : bool = False

    async def record(self, outcome: bool | None) -> None:
        if self.settled:
            return
        self.results.append(outcome)
        merged = merge_delivery_outcomes(self.results)
        if merged is False:
            delivery = "failed"
        elif len(self.results) < self.expected:
            return
        else:
            delivery = "sent" if merged else "unknown"
        self.settled = True
        await self.store.update_delivery(self.chat_key, self.task_id, delivery)

    def receipt(self) -> DeliveryReceipt:
        return DeliveryReceipt(
            expected_actions = 1,
            commit           = partial(self.record, True),
            rollback         = partial(self.record, False),
            unknown          = partial(self.record, None),
        )


def _scene(chat: ChatRef) -> str:
    if chat.is_private:
        return "和发起人的私聊"
    return (
        f"QQ 群 {chat.group_id}，群里其他人都能看到回复。标着（仅私聊）的命令在这里不能用，"
        "需要它们时直接请发起人私聊再问；不要把发起人没要求公开的私人数据发到群里"
    )


class AgentRuntime:
    """一个插件代内共享的任务运行时；所有后台任务都由它创建并在关闭时收回。"""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir                             = data_dir
        self.store                                = TaskStore(data_dir)
        self.sessions                             = SessionStore(data_dir)
        self.approvals                            = ApprovalStore(data_dir)
        self.running: dict[str, AgentTask]        = {}
        self.accepting                            = True
        self._deliveries: set[asyncio.Task[None]] = set()
        # 所有还没结束的任务协程，包括已经做完、正在发送结果的；关闭时一起等。
        self._active: set[asyncio.Task[None]] = set()
        # 已经交给聊天侧作为当轮回复、还没收到发送回执的任务。
        self._awaiting_report: dict[str, AgentTask] = {}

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
        return [item for item in records if item.get("task_id") not in running][-limit:]

    # ──────────────────── 启动与执行 ────────────────────

    def _admission(self, config: AgentConfig, chat: ChatRef, *, admin: bool) -> str:
        """名额按身份分开算：Bot 管理员的任务不和其他人的任务抢名额。"""

        pool = [task for task in self.running.values() if task.admin == admin]
        if admin:
            if len(pool) >= config.max_admin_tasks:
                return (
                    f"已经有 {len(pool)} 个任务在跑了，等它们做完，"
                    "或者用 /agent stop 停掉一个再来。"
                )
            return ""
        if config.max_member_tasks <= 0:
            return "现在只有 Bot 管理员能让我动手做事。"
        mine = sum(1 for task in pool if task.chat.user_id == chat.user_id)
        if mine >= config.max_tasks_per_member:
            return f"你已经有 {mine} 个任务在跑了，等它做完或者用 /agent stop 停掉再来。"
        if len(pool) >= config.max_member_tasks:
            return f"大家的任务排满了（{len(pool)} 个在跑），过一会儿再来。"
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
        unattended: Unattended | None     = None,
    ) -> AgentTask | str:
        """登记并在后台启动任务；不能启动时返回给发起人看的原因。

        ``unattended`` 是定时任务到点的一次运行：没有人在场，结果怎么送到见 ``_deliver_unattended``。
        """

        if not self.accepting:
            return "agent 正在关闭，暂时不能接新任务。"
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
        """他明确回答了一条待批准项：和私聊里读出的回答一样执行，不调模型。

        ``source`` 是 ``web``（Pendo Web 上的按钮）或 ``command``（``/agent approve|reject``）。
        ``context`` 的主体是 Core 此刻签发的、他本人当面的私聊主体（调用方先核对过），任务就是他私聊里的
        一次当面任务，``request_text`` 写他做了什么；存下来的调用经 ``decide_approval`` 原样执行，权限按
        这个主体。没有这一条或已经过期时抛出 ``ToolError``，不留记录；回答了的记成一条任务记录。
        """

        task = AgentTask(
            task_id      = new_task_id(),
            chat         = ChatRef(context.principal.user_id, None),
            request_text = request_text,
            source       = source,
            admin        = bool(context.capabilities.is_bot_admin),
        )
        env         = await self._new_env(context, config, task)
        result      = await decide_approval(env, approval_id, approve)
        task.status = "failed" if result.state == "error" else "done"
        task.outcome = Outcome(result.content, status=task.status)
        task.finished_at = time.time()
        task.activity    = "已结束"
        await self._persist(task, [])
        return result

    async def _prepare(
        self,
        context: Any,
        config: AgentConfig,
        task: AgentTask,
        history: list[dict[str, Any]],
        images: list[str],
    ) -> tuple[ToolEnv, dict[str, Tool], list[dict[str, Any]], Session]:
        """准备这一轮：接上发起人的办事会话（隔太久没说话就开新会话），追加这句话。

        新加载的服务（分流这次选的、会话里还没用过的）把命令说明附在这一轮的请求里；
        会话里已经用过的服务说明前面就有，直接沿用。私聊里他还有待批准项时，先按这句话照他的回答办
        （``_answer_pending``），回报和还在等他的几条写进这一轮的请求。
        """

        env               = await self._new_env(context, config, task)
        task.note_blocker = env.next_step_blocker
        image_refs        = [env.image_ref(Path(file)) for file in task.image_files]
        now, zone = current_time(context)
        owner = task.chat.user_id
        if task.unattended is not None:
            task.unattended = await self._with_exemptions(context, owner, task.unattended)
        elif task.chat.is_private:
            env.pending = await self.approvals.pending(owner, time.time())
        tools = {**build_tools(env), **schedule_tools(env)}
        session = await self.sessions.load(task.chat, idle_seconds=config.session_idle_minutes * 60)
        recent: list[dict[str, Any]] = []
        memory                       = session.memory if session is not None else ""
        if session is None and config.use_memory:
            memory = await recall_for_session(context, task)
        system = build_system_message(
            bot_name     = configured_bot_name(context),
            sender       = task.sender,
            task         = task,
            timezone     = zone,
            scene        = _scene(task.chat),
            python       = env.python,
            shell        = env.shell.label,
            workspace    = str(env.workspace),
            tool_names   = tuple(tools),
            capabilities = capability_summary(
                context.get_command_catalog(),
                getattr(context, "principal", None),
            ),
            memory    = memory,
            self_text = self_description(context) if task.admin else "",
        )
        if session is None:
            session = await self.sessions.new_session(task.chat, system, memory=memory)
            recent = await self.recent_records(task.chat, config.history_tasks)
        # 当前身份、人设和工具以本轮配置为准；已经发生的对话继续保留。
        session.system       = system
        task.continues       = session.last_task_id
        env.session_requests = tuple(
            text for turn in session.turns for text in (turn["request"], *turn.get("updates", ()))
        )
        if task.unattended is not None:
            # 他排这件事时说的前几句也是原话；最后一句就是这一轮的“本轮原话”。
            env.session_requests = (*task.unattended.words[:-1], *env.session_requests)
        answered             = await self._answer_pending(context, task, env)
        known                = set(session.plugins)
        contracts: list[str] = []
        for root in context.get_command_catalog():
            if root.code in HIDDEN_COMMANDS:
                continue
            if root.plugin in known:
                env.selected_plugins.add(root.plugin)
            elif root.plugin in task.plugins:
                lines = catalog_lines(context, root.name)
                if lines:
                    env.selected_plugins.add(root.plugin)
                    env.catalog_plugins.add(root.plugin)
                    contracts.extend(lines)
        turn = build_turn_message(
            task       = task,
            now        = now,
            timezone   = zone,
            out_dir    = str(env.out_dir),
            history    = history,
            since      = session.updated_at,
            recent     = recent,
            images     = images,
            image_refs = image_refs,
            contracts  = contracts,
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
        return env, tools, [*session.messages(), turn], session

    async def _answer_pending(self, context: Any, task: AgentTask, env: ToolEnv) -> list[str]:
        """他当面说的这句话回答了哪几条待批准项：照他的话执行或作罢，返回各条的回报给这一轮的执行模型。

        决定由 ``read_answers`` 只按他这一轮的原话、还在等的和还留着墓碑的待批准项读出，执行走
        ``decide_approval``；读不出或核对不过时什么都不决定，这一轮照常进行。他回答的是一条已经过期或
        决定过的：什么都不执行，告诉他没有再办，这一轮里和它存下来的调用一模一样的也不执行
        （``env.fenced``）。群里和无人值守的运行没有这些，不调模型。
        """

        if task.unattended is not None or not task.chat.is_private:
            return []
        ended = {
            item.approval.approval_id: item
            for item in await self.approvals.ended(task.chat.user_id, time.time())
        }
        if not env.pending and not ended:
            return []
        answers = await read_answers(
            context, said=task.request_text, pending=env.pending, ended=list(ended.values())
        )
        reports: list[str] = []
        for answer in answers:
            tombstone = ended.get(answer.approval_id)
            if tombstone is not None:
                stored                                         = tombstone.approval
                env.fenced[call_key(stored.name, stored.args)] = tombstone.report
                reports.append(tombstone.report)
                continue
            try:
                result = await decide_approval(
                    env, answer.approval_id, answer.approve, always=answer.always
                )
            except ToolError as exc:
                reports.append(str(exc))
                continue
            reports.append(result.content)
            log.info(
                LogEvent("approval.decided", via="chat", approve=answer.approve, state=result.state)
            )
        return reports

    async def _with_exemptions(
        self, context: Any, owner: int, unattended: Unattended
    ) -> Unattended:
        """无人值守的运行开始前：去掉已经没有任务的那几串的免问清单，取这一串的免问项。"""

        service = getattr(context.capabilities, "user_schedules", None)
        if service is not None:
            chains = live_chains(await service.entries()) | {unattended.chain}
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
        transcript: list[dict[str, Any]] = []
        try:
            await self.store.save(task)
            # 准备这一轮也算进硬超时：照他的回答执行的待批准项可能是很久的远端命令。
            async with asyncio.timeout(config.task_timeout_seconds + _HARD_TIMEOUT_GRACE):
                env, tools, messages, session = await self._prepare(
                    context, config, task, history, images
                )
                # 执行循环会压缩较早的输出；执行记录另存一份完整的模型与工具往返。
                transcript = list(messages)
                outcome = await run_agent_loop(env, tools, messages, transcript=transcript)
            task.status = outcome.status
        except asyncio.CancelledError:
            self._mark_stopped(task)
            # 停下的任务不会再发附件：命令为发送做的预留（比如取图）现在就释放。
            await asyncio.shield(receipts.release(task.held_receipts))
            raise
        except TimeoutError:
            task.status = "failed"
            task.error  = "任务超时"
            outcome = Outcome("这件事超时了，没能做完。", status="failed")
        except Exception as exc:
            task.status = "failed"
            task.error = public_error_message(context, exc, component="xiaoqing_agent.task")
            outcome = Outcome("执行时出了点问题，任务没能做完。", status="failed")
        finally:
            task.finished_at = time.time()
            task.outcome     = outcome
            task.activity    = "已结束"
            self.running.pop(task.task_id, None)
            task.note_blocker = None
            # 执行记录只存系统提示和这一轮：前面的轮次在各自任务的执行记录里。
            start = len(session.messages()) if session is not None else 0
            await asyncio.shield(self._persist(task, transcript[:1] + transcript[start:]))
            if session is not None and env is not None and not task.forgotten:
                await asyncio.shield(
                    self._remember_turn(config, task, session, env, transcript[start:], outcome)
                )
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
                outcome.text = f"{outcome.text}\n（本轮没来得及处理补充的要求“{missed}”。需要的话请在下一轮提交。）"
                task.notes.clear()
                task.note_images.clear()
            # 当轮还有人在等就交给它作为回复，否则主动发回原会话。
            if task.unattended is not None and env is not None:
                await self._deliver_unattended(context, task, outcome, env)
            elif not self._resolve_waiter(task, outcome):
                await self._deliver(context, task, outcome)

    async def _remember_turn(
        self,
        config: AgentConfig,
        task: AgentTask,
        session: Session,
        env: ToolEnv,
        messages: list[dict[str, Any]],
        outcome: Outcome | None,
    ) -> None:
        """把这一轮接到会话后面：下一句话接着这里说，前面的结果和服务说明都在。"""

        if not messages:
            return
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
            await self.sessions.append(task.chat, session, turn, max_turns=config.session_max_turns)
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
        self._resolve_waiter(task, Outcome("这个任务已经停下了。", status=task.status))

    @staticmethod
    def _resolve_waiter(task: AgentTask, outcome: Outcome) -> bool:
        waiter = task.inline_waiter
        if waiter is not None and not waiter.done():
            waiter.set_result(outcome)
            return True
        return False

    async def _deliver(self, context: Any, task: AgentTask, outcome: Outcome) -> None:
        try:
            # 群里结果可能隔很久才到、中间还有别人的任务：@ 发起人，说清是给谁的。
            report = await deliver_outcome(
                context,
                task.chat,
                outcome,
                mention   = True,
                on_result = partial(receipts.settle, task.held_receipts),
            )
        finally:
            # 发送中途取消或出错时，没轮到的附件不会再发，它们的回执在这里收尾。
            await asyncio.shield(receipts.release(task.held_receipts))
        result        = report.result
        task.delivery = {True: "sent", False: "failed", None: "unknown"}[result]
        if result is False:
            log.warning(LogEvent("result.delivery.failed", task=task.task_id))
        await self._persist(task, [])

    async def _deliver_unattended(
        self, context: Any, task: AgentTask, outcome: Outcome, env: ToolEnv
    ) -> None:
        """定时任务这一次的结果怎么到发起人那里。

        有待批准项时结果直接发到他的私聊，待批准项在后面另外成条；到点就要、带文件或没办成的也直接
        发；又叫醒自己接着做的这一轮不打扰他（结果在任务记录和办事会话里）；其余递进他的账本，由聊天
        在他方便的时候说，账本没收下时直接发。
        """

        unattended = task.unattended
        if env.held:
            # 结果照常发出，待批准项在它后面另外成条：完整的调用不和回复挤在一条里被拆开。
            await self._deliver(context, task, outcome)
            for request in approval_requests(env.held, env.config.approval_hours):
                report = await deliver_outcome(context, task.chat, Outcome(request))
                if report.result is False:
                    log.warning(LogEvent("approval.request.not_delivered", task=task.task_id))
            return
        if unattended is not None:
            if env.woke_later:
                task.delivery = "held"
                await self._persist(task, [])
                return
            if (
                task.status == "done"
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
                if isinstance(offered, dict) and offered.get("accepted"):
                    task.delivery = "offered"
                    await self._persist(task, [])
                    return
        await self._deliver(context, task, outcome)

    def _track(self, coroutine: Coroutine[Any, Any, None]) -> None:
        delivery = asyncio.create_task(coroutine)
        self._deliveries.add(delivery)
        delivery.add_done_callback(self._deliveries.discard)

    async def _finish_inline(self, context: Any, task: AgentTask, uploads: list[Path]) -> None:
        attempted: set[Path] = set()

        async def settled(paths: list[Path], sent: bool | None) -> None:
            attempted.update(paths)
            for path in paths:
                task.inline_parts[f"file:{path}"] = sent
            await receipts.settle(task.held_receipts, paths, sent)

        try:
            if uploads:
                # 当轮回复由调用方返回后才发出；稍等一下再上传，文件才会排在说明文字后面。
                await asyncio.sleep(_UPLOAD_AFTER_REPLY_SECONDS)
                await upload_each(context, task.chat, uploads, on_result=settled)
        finally:
            # 中途停下时还没轮到的附件确定没有发出。
            skipped = [path for path in uploads if path not in attempted]
            for path in skipped:
                task.inline_parts[f"file:{path}"] = False
            if skipped:
                await asyncio.shield(receipts.settle(task.held_receipts, skipped, False))
            # 取消继续传播前，汇总正文和附件结果并保存最终交付状态。
            self._apply_inline_delivery(task)
            await self._persist(task, [])

    @staticmethod
    def _apply_inline_delivery(task: AgentTask) -> None:
        """正文与附件的结果谁先到都一样：到齐或出现失败时才改写交付状态。"""

        combined = task.inline_delivery()
        if combined is not None and task.delivery in {"inline", "sent", "unknown"}:
            task.delivery = combined

    async def wait_inline(self, context: Any, task: AgentTask, seconds: float) -> Outcome | None:
        """最多等 ``seconds`` 秒；做完就把结果交给调用方，否则之后由任务自己发送。"""

        if seconds <= 0 or task.runner is None or task.runner.done():
            return None
        waiter: asyncio.Future[Outcome] = asyncio.get_running_loop().create_future()
        task.inline_waiter              = waiter
        returned                        = False
        try:
            async with asyncio.timeout(seconds):
                outcome = await asyncio.shield(waiter)
            returned = True
            return outcome
        except TimeoutError:
            if waiter.done() and not waiter.cancelled():
                returned = True
                return waiter.result()
            return None
        finally:
            task.inline_waiter = None
            if not returned:
                if waiter.done() and not waiter.cancelled():
                    # 结果已经交过来、但等待方被取消：改为主动发送，不能把结果丢掉。
                    self._track(self._deliver(context, task, waiter.result()))
                else:
                    waiter.cancel()

    async def inline_reply(
        self,
        context: Any,
        task: AgentTask,
        outcome: Outcome,
    ) -> list[dict[str, Any]]:
        """当轮回复：文字和图片作为返回段，其他文件随后另外上传。"""

        message, images, uploads = outcome_message(outcome)
        task.delivery        = "inline"
        task.inline_files    = [str(path) for path in images]
        task.inline_parts    = {}
        task.inline_expected = 1 + len(uploads)
        # 不随这次回复发出的命令附件不会再发了，它们的回执现在就释放。
        await receipts.release(task.held_receipts, keep=[*images, *uploads])
        # 当轮回复由聊天侧发出，发没发出去要等它回报（report_delivery）。
        self._awaiting_report[task.task_id] = task
        while len(self._awaiting_report) > _MAX_AWAITING_REPORTS:
            dropped = self._awaiting_report.pop(next(iter(self._awaiting_report)))
            await receipts.settle(dropped.held_receipts, dropped.inline_files, None)
            dropped.inline_parts["message"] = None
            self._apply_inline_delivery(dropped)
        self._track(self._finish_inline(context, task, uploads))
        return message

    def command_reply(
        self,
        task: AgentTask,
        message: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """``/agent run`` 直接返回的当轮结果没有聊天侧回报，改由 Core 的发送回执回报。"""

        if task.task_id not in self._awaiting_report:
            return message
        report = partial(self.report_delivery, task.task_id)
        return DeliverySegments(
            message,
            DeliveryReceipt(
                expected_actions = 1,
                commit           = partial(report, True),
                rollback         = partial(report, False),
                unknown          = partial(report, None),
            ),
        )

    async def report_delivery(self, task_id: str, delivered: bool | None) -> None:
        """当轮回复正文的发送结果（聊天侧回报或命令回复的回执），与附件结果一起汇总交付状态。"""

        task = self._awaiting_report.pop(task_id, None)
        if task is None:
            return
        # 回复里内嵌的命令图片和回复一起发出，按同一个结果结算。
        await receipts.settle(task.held_receipts, task.inline_files, delivered)
        if delivered is False:
            log.warning(LogEvent("inline_reply.not_delivered", task=task_id))
        task.inline_parts["message"] = delivered
        self._apply_inline_delivery(task)
        await self._persist(task, [])

    async def _send_progress(
        self,
        context: Any,
        task: AgentTask,
        text: str,
        files: list[str],
    ) -> bool | None:
        report = await deliver_outcome(
            context,
            task.chat,
            Outcome(text, files),
            on_result=partial(receipts.settle, task.held_receipts),
        )
        return report.result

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
        runners = [task.runner for task in targets if task.runner is not None]
        for runner in runners:
            runner.cancel()
        if runners:
            await asyncio.wait(runners, timeout=_STOP_WAIT_SECONDS)
        return targets

    async def forget_scope(self, scope: str) -> None:
        """忘掉一个会话（``u<QQ号>`` 或 ``g<群号>``）里记下的一切。

        1. 这个会话里在跑的任务和还在等聊天侧回报的当轮回复标成已忘掉，之后不再写任何东西；在跑的停下。
        2. 任务记录、这些任务的执行记录、每位发起人的办事会话和工作目录整份删掉。
        3. 私聊范围再删掉这个人的待批准项、墓碑和免问清单（几个人共用的那份文件连备份一起改写）。
        """

        tasks = [
            task
            for task in (*self.running.values(), *self._awaiting_report.values())
            if task.chat.key == scope
        ]
        for task in tasks:
            task.forgotten = True
        runners = [task.runner for task in tasks if task.runner is not None]
        for runner in runners:
            runner.cancel()
        if runners:
            await asyncio.wait(runners, timeout=_STOP_WAIT_SECONDS)

        await self.store.forget(scope)
        await self.sessions.forget(scope)
        workspace = self.data_dir / "workspaces" / scope
        if workspace.is_dir():
            await asyncio.to_thread(shutil.rmtree, workspace)

        if scope.startswith("u"):
            await self.approvals.forget_owner(int(scope[1:]))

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
            return "现在没有在跑的任务。"
        if len(targets) != 1:
            return "追加要求只能交给一个任务，请指明任务ID。"
        task = targets[0]
        if task.note_blocker is not None and task.note_blocker():
            return f"任务 {task.task_id} 正在收尾。请在下一轮提交补充内容。"
        text = note.strip()[:_MAX_NOTE_CHARS]
        if not text and not image_files:
            return "要补充什么？"
        if len(task.notes) >= _MAX_PENDING_NOTES:
            return f"任务 {task.task_id} 还有好几条补充没处理，等它跟上再说。"
        if image_files:
            task.note_images.extend(image_files)
            refs = "、".join(image_ref(Path(file)) for file in image_files)
            text = f"{text}（附图 {refs}，用 read_image 查看）".strip()
        task.notes.append(f"{sender}：{text}" if sender and not chat.is_private else text)
        if actor.user_id == task.chat.user_id:
            task.updates.append(text)
        return f"好，已经告诉任务 {task.task_id} 了，它下一步就会按这个调整。"

    def status_text(self, chat: ChatRef, task_id: str, actor: Actor) -> str:
        """本会话运行中的任务谁都能看；指定 ID 查其他会话的任务只给 Bot 管理员。"""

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

    async def history_text(self, chat: ChatRef, limit: int = 10) -> str:
        records = await self.store.recent(chat.key, limit)
        if not records:
            return "这个会话还没有 agent 任务记录。"
        return "\n".join(
            describe_record(item, result_chars=80, full_paths=False) for item in reversed(records)
        )

    async def result_message(
        self,
        context: Any,
        chat: ChatRef,
        task_id: str,
    ) -> list[dict[str, Any]] | str:
        """重新取出本会话一个已结束任务的结果，作为回复发出；附件随后单独发送。"""

        if task_id in self.running:
            return f"任务 {task_id} 还在运行，用 /agent status {task_id} 看进度。"
        records = await self.store.recent(chat.key, MAX_RECORDS_PER_CHAT)
        record  = next((item for item in records if item.get("task_id") == task_id), None)
        if record is None:
            return f"这个会话里没有任务 {task_id} 的记录。"
        text = str(record.get("result") or "").strip()
        if not text:
            error  = str(record.get("error") or "").strip()
            detail = f"：{error}" if error else ""
            return f"任务 {task_id} 没有结果（{record.get('status')}{detail}）。"
        files = [item for item in record.get("files") or [] if isinstance(item, str)]
        message, _images, uploads = outcome_message(Outcome(text, files))
        resend = _Resend(self.store, chat.key, task_id, expected=1 + len(uploads))
        if uploads:
            self._track(self._upload_resent(context, chat, uploads, resend))
        return DeliverySegments(message, resend.receipt())

    async def _upload_resent(
        self,
        context: Any,
        chat: ChatRef,
        uploads: list[Path],
        resend: _Resend,
    ) -> None:
        await asyncio.sleep(_UPLOAD_AFTER_REPLY_SECONDS)
        try:
            results = await upload_each(context, chat, uploads)
        except Exception as exc:
            # 发到一半出错，哪些附件已经发出去说不准。
            log.warning(LogEvent("resend_upload.failed", error=exc))
            results = [(path, None) for path in uploads]
        for _path, sent in results:
            await resend.record(sent)

    # ──────────────────── 生命周期 ────────────────────

    async def shutdown(self) -> None:
        """停下还在执行的任务；已经做完、正在发送结果的任务给一点时间发完。"""

        self.accepting = False
        runners        = [task.runner for task in self.running.values() if task.runner is not None]
        for runner in runners:
            runner.cancel()
        pending = [*self._active, *self._deliveries]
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

        while self._awaiting_report:
            _task_id, task = self._awaiting_report.popitem()
            await asyncio.shield(receipts.settle(task.held_receipts, task.inline_files, None))
            await asyncio.shield(receipts.release(task.held_receipts))
            task.inline_parts.setdefault("message", None)
            self._apply_inline_delivery(task)
            if task.delivery == "inline":
                # 附件上传还没回报就关闭：已交出去的部分结果未知。
                task.delivery = "unknown"
            await self._persist(task, [])
