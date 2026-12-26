"""agent 执行循环：模型选择工具，工具真实执行，直到交付、出错或预算耗尽。

上下文过长时，较早的对话换成一份进度摘要；接口报上下文超长时压得更小再试；
输出被长度上限截断时不执行其中的调用，告诉模型写到多长被截断，让它拆短重来。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from core.sdk.ai import REASONING_ITEMS, AIError, AIRequestError
from core.shared.log import LogEvent

from .tasks import AgentTask, Outcome
from .tools import Tool, ToolEnv, execute_tool, settled_status, truncate

log = logging.getLogger(__name__)

AGENT_ROUTE = "agent"
# 模型既不调用工具也不说话时，最多提醒几次。
_MAX_EMPTY_REPLIES = 2
# 模型的输出最多连续几次被长度上限截断。
_MAX_TRUNCATED_REPLIES = 3
# 接口报上下文超长时，同一次模型调用最多压缩重试几次。
_MAX_OVERFLOW_RECOVERIES = 2
# 时间预算用完后，收尾那次调用（连同它之前可能的一次压缩）最多再用这么久。
WRAP_UP_SECONDS = 90.0
# 进度摘要没写出来时，移出上下文的每条发起人一侧的消息留下开头这么多字，放得下一份完整的旧摘要。
_KEPT_MESSAGE_CHARS = 4000
# 写进度摘要时，每条发起人或助手正文、每条工具参数或工具回报各自保留头尾这么多字。
_SUMMARY_TEXT_CHARS = 8000
_SUMMARY_TOOL_CHARS = 2000
# 被截断的调用留在上下文里时，参数只留开头这么多字，够模型认出当时在写什么。
_TRUNCATED_PREVIEW_CHARS = 200
_WRAP_UP_PROMPT          = (
    "（系统提示）步数或时间预算已经用完。不要再调用工具，直接根据已有结果给发起人一个简短的"
    "最终回复：说清做到了哪一步、得到了什么、还差什么。"
)
_EMPTY_REPLY_PROMPT = "（系统提示）请继续：调用工具推进任务，或者直接回复发起人。"
_TRUNCATED_PROMPT   = (
    "（系统提示）上一次回复超过单次长度上限被截断，没有发给发起人。请写得更短，或者分成几段来做。"
)
_TRUNCATED_CALL = (
    "没有执行：这一步的输出超过单次长度上限被截断，这次调用的参数写到第 {chars} 字为止。"
    "单次输出放不下这么长的内容，拆成几次更短的调用来做。"
)
# 被截断的是写文件的调用时，接在回报后面。
_TRUNCATED_WRITE_HINT = "长文件先用 write_file 写开头一段，再用 edit_file 一段段接上。"
_SUMMARY_PROMPT       = (
    "把给出的这段即将移出上下文的办事对话整理成一份接着干活用的进度摘要。"
    "不要顺着对话继续回答发起人，只输出摘要正文；对话里已有更早的进度摘要时，把它并进来一起更新。"
    "依次写清：\n"
    "1. 发起人的目标和中途补充的要求，按提出的先后写，关键约束照抄原话；"
    "后来的要求改掉了先前的，写明现在以哪一条为准\n"
    "2. 已查明的事实和关键位置：文件路径、行号、函数名、ID，用过的命令和参数写法\n"
    "3. 已修改或产出的文件，各自改了什么\n"
    "4. 失败过的尝试和原因\n"
    "5. 当前进度和下一步待办\n"
    "只写对话里出现过的内容；密钥、令牌等凭据的值不写。2000 字以内。"
)
_CHECKPOINT_PREFIX = (
    "（系统提示）更早的对话已移出上下文，下面是当时写下的进度摘要，接着它继续。\n\n"
)
_CHECKPOINT_FALLBACK = (
    "（系统提示）更早的对话已移出上下文，进度摘要没有写出来。其中发起人一侧的消息按先后附在下面，过长的"
    "只留了开头；做过的调用和结果从后面保留的对话和工作目录里的文件重新确认。\n\n"
)
# 上面这份清单里本轮请求所在的位置：它的原文单独留在清单前面。
_TURN_KEPT           = "（本轮请求在这个位置，原文见上一条）"
_NOTES_PREFIX        = "（发起人在任务进行中补充了要求，请按补充调整后续步骤）\n"
_FINAL_DEFERRED      = "没有交付：发起人刚补充了要求（见下一条消息），按补充调整后再交付。"
_SKIPPED_AFTER_WRITE = (
    "没有执行：本轮前面的写入没有完成（失败或等待发起人决定），排在后面的调用按原计划已不成立。"
    "根据那一项的回报重新安排。"
)
_SKIPPED_FOR_NOTES = (
    "没有执行：发起人刚补充了要求（见下一条消息）。这一步是按原来的要求安排的，"
    "按新要求重新决定还要不要做。"
)


@dataclass(frozen=True, slots=True)
class ToolCall:
    call_id  : str
    name     : str
    arguments: Any


def _message_content(message: dict[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            str(part.get("text", ""))
            for part in content
            if isinstance(part, dict) and part.get("type") in (None, "text")
        )
    return ""


def parse_tool_calls(message: dict[str, Any]) -> list[ToolCall]:
    """只接收结构完整的调用；缺失或重复的 ID 用稳定序号补齐。"""

    raw_calls = message.get("tool_calls")
    if not isinstance(raw_calls, list):
        return []
    calls: list[ToolCall] = []
    used : set[str]       = set()
    for index, raw in enumerate(raw_calls):
        if not isinstance(raw, dict) or not isinstance(raw.get("function"), dict):
            continue
        function = raw["function"]
        name     = str(function.get("name") or "").strip()
        if not name:
            continue
        call_id = str(raw.get("id") or "").strip()
        if not call_id or call_id in used:
            call_id = f"call_{index}_{len(used)}"
        used.add(call_id)
        calls.append(ToolCall(call_id, name, function.get("arguments", "{}")))
    return calls


def _assistant_message(message: dict[str, Any], calls: list[ToolCall]) -> dict[str, Any]:
    entry: dict[str, Any] = {"role": "assistant", "content": _message_content(message)}
    if calls:
        entry["tool_calls"] = [
            {
                "id"      : call.call_id,
                "type"    : "function",
                "function": {
                    "name": call.name,
                    "arguments": (
                        call.arguments
                        if isinstance(call.arguments, str)
                        else json.dumps(call.arguments, ensure_ascii=False)
                    ),
                },
            }
            for call in calls
        ]
    # 思考模式的接口要求历史里每一轮的推理都原样带回：DeepSeek 的是 reasoning_content（空的也要带），
    # OpenAI Responses 的是加密的推理项。
    if isinstance(message.get("reasoning_content"), str):
        entry["reasoning_content"] = message["reasoning_content"]
    if REASONING_ITEMS in message:
        entry[REASONING_ITEMS] = message[REASONING_ITEMS]
    return entry


def _message_size(message: dict[str, Any]) -> int:
    """发给模型的字符数：正文、推理内容和工具调用参数都算。

    加密的推理项不算：密文每个推理 token 占一百多个字符，按字数算会让上下文早早被压缩。
    """

    size = len(str(message.get("content") or "")) + len(str(message.get("reasoning_content") or ""))
    for call in message.get("tool_calls") or ():
        size += len(call["function"]["arguments"])
    return size


def _tool_message(call: ToolCall, content: str) -> dict[str, Any]:
    return {"role": "tool", "tool_call_id": call.call_id, "name": call.name, "content": content}


def _append(
    messages: list[dict[str, Any]], transcript: list[dict[str, Any]], message: dict[str, Any]
) -> None:
    messages.append(message)
    transcript.append(message)


async def complete(
    env: ToolEnv,
    messages: list[dict[str, Any]],
    tools: dict[str, Tool] | None,
    *,
    adapt: bool = True,
) -> tuple[dict[str, Any], str]:
    """一次 agent 模型调用，返回模型的消息和结束原因；次数与耗时记在 ``env`` 上。

    调用限制在任务剩下的时间里，到时限还没回来就按调用失败抛出 ``AIError``。
    """

    ai = env.context.capabilities.ai
    if ai is None:
        raise AIError("AI capability is unavailable")
    started = time.perf_counter()
    try:
        # 路由自己的重试和总时限可能比任务剩下的时间长，等它用完会撞上任务的硬超时。
        async with asyncio.timeout(env.remaining()):
            result = await ai.complete(
                AGENT_ROUTE,
                messages,
                tools          = [tool.schema() for tool in tools.values()] if tools else None,
                tool_choice    = "auto" if tools else None,
                adapt_messages = env.adapt_messages if adapt else None,
                pinned_model   = env.pinned_model,
            )
    except TimeoutError as exc:
        raise AIError("the task ran out of time during a model call") from exc
    finally:
        elapsed = time.perf_counter() - started
        env.model_calls += 1
        env.model_seconds += elapsed
    usage = result.response.get("usage") or {}
    # 每次调用一行：分得清慢在模型本身（输出长、没命中缓存）还是调用次数多。
    log.info(
        LogEvent(
            "model.call",
            task=env.task.task_id,
            n=env.model_calls,
            profile=result.profile,
            elapsed_s=round(elapsed, 2),
            prompt_tokens=usage.get("prompt_tokens"),
            cached_tokens=(usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
            completion_tokens=usage.get("completion_tokens"),
            reasoning_tokens=(usage.get("completion_tokens_details") or {}).get("reasoning_tokens"),
        )
    )
    return result.response["choices"][0]["message"], result.finish_reason


def _split_point(messages: list[dict[str, Any]], keep_chars: int) -> int:
    """保留原文的尾部从第几条消息开始：从末尾往前数，不超过 ``keep_chars`` 字，尽量多留。

    切分点只落在发起人或模型的消息上：一次调用和它的全部回报要么都留下，要么都移出。
    最后一组本身就超过额度时尾部为空。
    """

    cut  = len(messages)
    size = 0
    for index in range(len(messages) - 1, 0, -1):
        size += _message_size(messages[index])
        if size > keep_chars:
            break
        if messages[index].get("role") != "tool":
            cut = index
    return cut


def _serialize_for_summary(messages: Sequence[dict[str, Any]]) -> str:
    """把待压缩的一段消息压成纯文本记录：去掉推理内容和附图，过长的工具参数和回报只留头尾。"""

    blocks: list[str] = []
    for message in messages:
        role = message.get("role")
        text = _message_content(message).strip()
        if role == "user" and text:
            blocks.append(f"[发起人]:\n{truncate(text, _SUMMARY_TEXT_CHARS)}")
        elif role == "assistant":
            if text:
                blocks.append(f"[助手]:\n{truncate(text, _SUMMARY_TEXT_CHARS)}")
            for call in message.get("tool_calls") or ():
                function = call["function"]
                args     = truncate(str(function["arguments"]), _SUMMARY_TOOL_CHARS)
                blocks.append(f"[调用工具 {function['name']}]: {args}")
        elif role == "tool":
            label  = f" {name}" if (name := message.get("name")) else ""
            output = truncate(str(message.get("content") or "").strip(), _SUMMARY_TOOL_CHARS)
            blocks.append(f"[工具结果{label}]:\n{output}")
    return "\n\n".join(blocks)


async def _compact(
    env: ToolEnv, messages: list[dict[str, Any]], turn: dict[str, Any], keep_chars: int
) -> bool:
    """把较早的对话换成一份进度摘要，保留最近 ``keep_chars`` 字的原文；没有可移出的历史时返回 False。

    移出的那段先压成纯文本（不带人设系统提示、推理密文和原图，长工具参数与回报只留头尾），再由一次不带工具的
    模型调用写出摘要；已有更早的摘要时一并交给它更新。本轮请求 ``turn`` 始终留在上下文里（附图也按这个对象
    找它）：它落在移出的那段时排在摘要前面，摘要里它之后的进展和补充要求才不会跑到它前头。摘要没写出来时
    任务照常继续，摘要的位置只留那段里发起人一侧的消息。中途查到的命令说明随那段对话移出，这些服务回到
    “先看说明再写入”。这里只替换 ``messages`` 里的元素，不改消息本身：它们和执行记录、办事会话里的是同一批对象。
    """

    cut    = _split_point(messages, keep_chars)
    head   = messages[1:cut]
    pinned = [item for item in head if item is turn]
    if len(head) == len(pinned):
        return False
    task          = env.task
    before        = sum(_message_size(item) for item in messages)
    activity      = task.activity
    task.activity = "整理前面的进展"
    summary       = ""
    failure       = None
    try:
        reply, _ = await complete(
            env,
            [
                {"role": "system", "content": _SUMMARY_PROMPT},
                {"role": "user", "content": _serialize_for_summary(head)},
            ],
            None,
            adapt=False,
        )
        summary = _message_content(reply).strip()
    except (AIError, RuntimeError) as exc:
        failure = exc
    if summary:
        checkpoint = _CHECKPOINT_PREFIX + summary
    else:
        kept = [
            _TURN_KEPT if item is turn else _message_content(item)[:_KEPT_MESSAGE_CHARS]
            for item in head
            if item.get("role") == "user"
        ]
        checkpoint = _CHECKPOINT_FALLBACK + "\n\n".join(kept)
    messages[1:cut]      = [*pinned, {"role": "user", "content": checkpoint}]
    env.compacted        = True
    env.selected_plugins = set(env.system_plugins)
    task.activity        = activity
    log.log(
        logging.INFO if summary else logging.WARNING,
        LogEvent(
            "context.compacted",
            task         = task.task_id,
            summarized   = bool(summary),
            error        = failure,
            dropped      = len(head) - len(pinned),
            before_chars = before,
            after_chars  = sum(_message_size(item) for item in messages),
        ),
    )
    return True


async def _complete_step(
    env: ToolEnv,
    messages: list[dict[str, Any]],
    tools: dict[str, Tool] | None,
    turn: dict[str, Any],
) -> tuple[dict[str, Any], str]:
    """执行循环里的一次模型调用，先把上下文管在长度以内。

    上下文超过 ``context_chars`` 时压缩一次。系统提示和本轮请求压不掉，扣掉它们以后的额度留给对话，
    保留其中最近四分之一的原文：固定部分越大留得越少，压缩后才有余量接着做。接口仍报上下文超长时，
    保留的原文每次减半、再压缩后重试，最多 ``_MAX_OVERFLOW_RECOVERIES`` 次；没有可移出的历史时
    把错误抛出去。
    """

    fixed      = _message_size(messages[0]) + _message_size(turn)
    keep_chars = max(env.config.context_chars - fixed, 0) // 4
    if sum(_message_size(item) for item in messages) > env.config.context_chars:
        await _compact(env, messages, turn, keep_chars)
    for _ in range(_MAX_OVERFLOW_RECOVERIES):
        try:
            return await complete(env, messages, tools)
        except AIRequestError as exc:
            keep_chars //= 2
            overflow = exc.category == "request_too_large"
            if not overflow or not await _compact(env, messages, turn, keep_chars):
                raise
    return await complete(env, messages, tools)


async def _wrap_up(
    env: ToolEnv,
    messages: list[dict[str, Any]],
    transcript: list[dict[str, Any]],
    turn: dict[str, Any],
    reason: str,
) -> Outcome:
    env.task.note_blocker = lambda: reason
    # 模型调用按 ``env.deadline`` 计时：时间预算已经用完时，把它顺延到收尾调用自己的时限。
    env.deadline = max(env.deadline, time.monotonic() + WRAP_UP_SECONDS)
    _append(messages, transcript, {"role": "user", "content": _WRAP_UP_PROMPT})
    try:
        reply, _ = await _complete_step(env, messages, None, turn)
        _append(messages, transcript, _assistant_message(reply, []))
        text = _message_content(reply).strip()
    except (AIError, RuntimeError):
        text = ""
    env.task.error = reason
    return Outcome(text or "这件没能在限定的步数里弄完，结果也还没理出来", status="failed")


def _failure_reply(task: AgentTask) -> str:
    """模型这边出了问题、任务停下时对发起人说的话：已经做过几步的，交代停在哪、怎么接着做。"""

    if task.steps > 1:
        return (
            f"我这边做到第 {task.steps} 步卡住了，这件还没办完。"
            "前面的进展都留着，过会儿说一声“继续”我就接着弄"
        )
    return "我这边刚卡住了，这件没办成，过会儿再叫我试试"


async def run_agent_loop(
    env: ToolEnv,
    tools: dict[str, Tool],
    messages: list[dict[str, Any]],
    *,
    transcript: list[dict[str, Any]],
) -> Outcome:
    """推进任务直到模型直接回复（或用 final_answer 带附件交付）、出错或预算耗尽。

    模型读取每条工具回报后决定下一步。步数或时间耗尽、模型失败、连续空回复或输出连续被截断时结束。
    ``messages`` 是发给模型的上下文，末尾那条是本轮请求；过长时较早的部分换成进度摘要（见 ``_compact``）。
    ``transcript`` 收到每一条新消息的原样副本，不受压缩影响。
    """

    task          = env.task
    turn          = messages[-1]
    empty_replies = 0
    truncated     = 0
    while True:
        if reason := env.next_step_blocker():
            return await _wrap_up(env, messages, transcript, turn, reason)
        notes = _NOTES_PREFIX + "\n".join(task.notes) if task.notes else ""
        task.notes.clear()
        for file in task.note_images:
            env.image_ref(Path(file))
        task.note_images.clear()
        if notes:
            _append(messages, transcript, {"role": "user", "content": notes})
            env.user_updates.append(notes)
        task.steps += 1
        task.activity = "思考下一步"
        try:
            message, finish_reason = await _complete_step(env, messages, tools, turn)
        except (AIError, RuntimeError) as exc:
            log.warning(LogEvent("model.call.failed", task=task.task_id, error=exc))
            task.error = f"模型调用失败: {type(exc).__name__}"
            return Outcome(_failure_reply(task), status="failed")

        calls = parse_tool_calls(message)
        if finish_reason == "length":
            # 输出在长度上限处被截断，调用的参数多半是半截 JSON：这一步的调用都不执行。它们留在上下文里，
            # 参数换成合法 JSON（有的接口会解析历史里的参数）并记下写到多长，模型据此把内容拆短；
            # 执行记录里留模型的原始输出。只有正文时正文不当作交付；既没有调用也没有正文时不留空的
            # 模型消息，有的接口不接受。
            shown  : list[ToolCall]       = []
            reports: list[dict[str, Any]] = []
            for call in calls:
                raw   = str(call.arguments)
                brief = {"truncated_at": len(raw), "start": raw[:_TRUNCATED_PREVIEW_CHARS]}
                note = _TRUNCATED_CALL.format(chars=len(raw))
                if call.name in ("write_file", "edit_file"):
                    note += _TRUNCATED_WRITE_HINT
                shown.append(replace(call, arguments=brief))
                reports.append(_tool_message(call, note))
            if shown or _message_content(message).strip():
                messages.append(_assistant_message(message, shown))
                transcript.append(_assistant_message(message, calls))
            for report in reports or [{"role": "user", "content": _TRUNCATED_PROMPT}]:
                _append(messages, transcript, report)
            truncated += 1
            if truncated > _MAX_TRUNCATED_REPLIES:
                task.error = "模型输出连续超过长度上限"
                return Outcome(_failure_reply(task), status="failed")
            continue

        truncated = 0
        _append(messages, transcript, _assistant_message(message, calls))
        if calls and (said := _message_content(message).strip()):
            task.preface = said
        if not calls:
            text = _message_content(message).strip()
            if text and not task.notes:
                # 直接回复就是交付：命令返回的文件一起发出，和 final_answer 省略 files 时一样。
                return Outcome(
                    text,
                    [str(path) for path in sorted(env.command_files)],
                    status=settled_status(env, "done"),
                )
            if text:
                continue
            empty_replies += 1
            if empty_replies > _MAX_EMPTY_REPLIES:
                task.error = "模型没有给出结果"
                return Outcome("这件事我没能推进下去，换个说法再试试？", status="failed")
            _append(messages, transcript, {"role": "user", "content": _EMPTY_REPLY_PROMPT})
            continue

        final: Outcome | None = None
        halted                = False
        for call in calls:
            if final is not None:
                content = "已交付，忽略后续调用"
            elif task.notes:
                # 这一批调用是按旧要求排的：补充一到，还没开始的都先不做，交给模型重排。
                content = _SKIPPED_FOR_NOTES
            elif halted:
                content = _SKIPPED_AFTER_WRITE
            else:
                result  = await execute_tool(tools, env, call.name, call.arguments)
                content = result.content
                final   = result.final
                halted  = result.halts_batch
                if final is not None and task.notes:
                    # 交付前发起人又补充了要求：先不交付，下一步把补充交给模型。
                    content = _FINAL_DEFERRED
                    final   = None
            _append(messages, transcript, _tool_message(call, content))
        if final is not None:
            return final
