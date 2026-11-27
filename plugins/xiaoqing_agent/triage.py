"""判断对小青说的这句话是闲聊、新任务，还是在问、停或补充正在跑的任务；以及发起人这句话对他的
待批准项做了什么决定（``read_answers``）。"""

from __future__ import annotations

import logging
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Any

from core.ai import AIError, first_json_object
from core.log import LogEvent
from core.plugin_base import quote_in

from .approvals import Approval, Ended
from .loop import AGENT_ROUTE
from .prompts import (
    build_answer_messages,
    build_triage_messages,
    capability_summary,
    configured_bot_name,
    current_time,
)
from .tasks import AgentTask

log = logging.getLogger(__name__)

TRIAGE_ROUTE = "triage"
# 接手的几种动作；不接手（照常聊天）不在其中，用 ``CONVERSATION`` 表示。
TRIAGE_ACTIONS = frozenset({"task", "cancel", "status", "update"})
MAX_TASK_ID    = 32


@dataclass(frozen=True, slots=True)
class TriageDecision:
    action : str
    task_id: str             = ""
    plugins: tuple[str, ...] = ()


CONVERSATION = TriageDecision("conversation")


@dataclass(frozen=True, slots=True)
class Answer:
    """发起人这句话对一条待批准项的决定，已经按 ``parse_answers`` 核对过。"""

    approval_id: str
    approve    : bool
    always     : bool


def triage_route(context: Any) -> str:
    """分流和读回答用的 route：未单独配置 ``triage`` 时复用 ``agent``。"""

    return TRIAGE_ROUTE if context.get_config("ai.routes.triage") is not None else AGENT_ROUTE


def service_list(value: Any) -> tuple[str, ...]:
    """分流给出的服务标识：只收字符串，去重保序；格式不对时为空，执行阶段再按目录查询。"""

    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(dict.fromkeys(item for item in value if isinstance(item, str)))


def parse_decision(
    text: str,
    *,
    running: Sequence[AgentTask],
) -> TriageDecision:
    """解析模型输出；任何不确定都回到普通聊天，不让判断失误打断正常对话。"""

    payload = first_json_object(text or "")
    if payload is None:
        return CONVERSATION
    action = str(payload.get("action") or "").strip().lower()
    if action not in TRIAGE_ACTIONS:
        return CONVERSATION
    # 任务 ID 原样保留：写错或已经结束的 ID 要报“找不到”，不能当成没指定而扩大范围。
    task_id = str(payload.get("task_id") or "").strip()[:MAX_TASK_ID]
    if action in {"cancel", "status"}:
        if not running:
            return CONVERSATION
        return TriageDecision(action, task_id=task_id)
    # 指向已经结束的任务的“补充”其实是要改它的结果，另起任务去做；运行中的任务不受影响。
    if (
        action == "update"
        and running
        and (
            not task_id
            or task_id.casefold() == "all"
            or any(task.task_id == task_id for task in running)
        )
    ):
        return TriageDecision("update", task_id=task_id)
    # 接着前面的事说的请求照常是新任务：同一发起人的办事会话会接上前面的记录。
    return TriageDecision("task", plugins=service_list(payload.get("plugins")))


async def triage_turn(
    context: Any,
    *,
    bot_name: str,
    text: str,
    history: Sequence[dict[str, Any]],
    running: Sequence[AgentTask],
    recent: Sequence[dict[str, Any]],
    session: Sequence[dict[str, Any]] = (),
    quoted: str                       = "",
    images: int                       = 0,
    initiator: int | None             = None,
    pending: Sequence[str]            = (),
) -> TriageDecision:
    """``pending`` 是说话人还没回答的待批准项：分流只据此把回答判为办事，决定由 ``read_answers`` 读。"""

    ai = context.capabilities.ai
    if ai is None:
        return CONVERSATION
    messages = build_triage_messages(
        bot_name     = bot_name,
        text         = text,
        history      = history,
        running      = running,
        recent       = recent,
        session      = session,
        quoted       = quoted,
        images       = images,
        capabilities = capability_summary(
            context.get_command_catalog(),
            getattr(context, "principal", None),
            for_triage=True,
        ),
        initiator = initiator,
        now       = "（".join(current_time(context)) + "）",
        pending   = pending,
    )
    result = await ai.complete(triage_route(context), messages)
    return parse_decision(result.content, running=running)


def parse_answers(text: str, said: str, known: Collection[str]) -> list[Answer]:
    """核对模型读出的决定；有一条不对就一条都不算，这一轮照常进行，由她问清楚。

    每条都要：编号在 ``known`` 里（他还在等的，或者还留着墓碑的）、在这里只出现一次；``approve`` 和
    ``always`` 是布尔值（``always`` 可以省略）；``quote`` 是他这句话 ``said`` 里一字不改的连续片段
    （``quote_in``，空白不计）。``always`` 照写带上，这一条能不能免问由 ``tools.decide_approval`` 按它的
    性质定。
    """

    payload = first_json_object(text or "")
    items   = payload.get("decisions") if payload is not None else None
    if not isinstance(items, list):
        return []
    answers: list[Answer] = []
    for item in items:
        if not isinstance(item, dict):
            return []
        approval_id = str(item.get("id") or "").strip().strip("[]")
        approve     = item.get("approve")
        always      = item.get("always", False)
        if (
            approval_id not in known
            or any(answer.approval_id == approval_id for answer in answers)
            or type(approve) is not bool
            or type(always) is not bool
            or not quote_in(item.get("quote"), said)
        ):
            return []
        answers.append(Answer(approval_id, approve, always))
    return answers


async def read_answers(
    context: Any, *, said: str, pending: Sequence[Approval], ended: Sequence[Ended]
) -> list[Answer]:
    """发起人当面说的这句话 ``said`` 对他的待批准项做了什么决定。

    ``pending`` 是还在等他的，``ended`` 是还留着墓碑的（标着过期或决定过）：他回答的是后者时也读得出，
    交给调用方告诉他没有再办。这一次模型调用只看他这一轮的原话和这些待批准项的编号与原样内容，看不到
    聊天记录、办事会话、任务结果、工具回报和网页：那些地方写着的“同意”批不了任何一条。读不出、模型出错
    或核对不过时为空列表。
    """

    ai = context.capabilities.ai
    if ai is None:
        return []
    messages = build_answer_messages(
        bot_name = configured_bot_name(context),
        said     = said,
        pending  = [item.what for item in pending],
        ended    = [item.line for item in ended],
    )
    try:
        result = await ai.complete(triage_route(context), messages)
    except AIError as exc:
        log.warning(LogEvent("approval.answers.unread", error=exc))
        return []
    known = {item.approval_id for item in pending} | {item.approval.approval_id for item in ended}
    return parse_answers(result.content, said, known)
