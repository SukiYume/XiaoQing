"""提供基础闲聊、分域问答和可选语音合成。"""

from __future__ import annotations

import asyncio
import logging
import math
import random
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, cast

from core.sdk.args import parse
from core.sdk.delivery import command_result
from core.sdk.interfaces import OwnerMigration, PluginContextProtocol
from core.sdk.message import PluginRequest
from core.sdk.plugin_base import Segments, run_sync, segments
from core.sdk.public_errors import command_error, log_public_error
from core.shared.atomic_store import AtomicJsonStore
from core.shared.lifecycle import DeferredCancellation, await_owned_task
from core.shared.log import LogEvent

# ──────────────────── Core 边界与运行常量 ────────────────────


logger = logging.getLogger(__name__)

MAX_QUESTIONS              = 2_000
MAX_ANSWERS_PER_QUESTION   = 20
MAX_QUESTION_LENGTH        = 128
MAX_ANSWER_LENGTH          = 1_000
MAX_AUDIT_ENTRIES          = 5_000
MAX_CUSTOM_RESPONSES       = 200
MAX_RANDOM_RESPONSE_LENGTH = 1_000
MAX_QA_REPLY_LENGTH        = 2_800
MAX_VOICE_TEXT_LENGTH      = 3_000
DEFAULT_VOICE_PROBABILITY  = 0.2

DEFAULT_RESPONSES = (
    "叫我干嘛",
    "嗯嗯，我就是小青",
    "我是小青，叫我有什么事情吗？",
    "在的在的",
    "嗯？",
    "有什么事吗？",
    "我在~",
    "叫我干啥",
    "干嘛干嘛~",
)

_HELP_ALIASES = {"help", "帮助", "?"}
_HELP_TEXTS   = {
    "qa": (
        "💬 问答添加\n"
        "/记忆 <问题> <回答>\n"
        "/记住 <问题> <回答>\n"
        "/学习 <问题> <回答>\n\n"
        "问题是第一个非空白字段；回答可以包含空格。\n"
        "同一问题可以有多个回答，命中时随机选择。"
    ),
    "qa_list": ("📜 问答查询\n/对话 - 列出当前会话的问题\n/对话 <问题> - 精确查询一个问题的回答"),
    "qa_remove": (
        "🗑️ 问答删除\n"
        "/删除对话 <问题> - 删除问题及全部回答\n"
        "/删除对话 <问题> <回答> - 只删除指定回答"
    ),
}


class QaStateError(RuntimeError):
    """问答或操作记录的主文件和备份都读不出。"""


@dataclass
class _QaSnapshot:
    path: Path
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    data: dict[str, list[str]] | None = None


@dataclass
class _AuditSnapshot:
    path   : Path
    lock   : asyncio.Lock = field(default_factory=asyncio.Lock)
    entries: list[dict[str, Any]] | None = None


@lru_cache(maxsize=2_048)
def _qa_snapshot(path_text: str) -> _QaSnapshot:
    """按会话文件共享锁与热数据，避免并发命令各自读写同一份旧快照。"""

    return _QaSnapshot(Path(path_text))


@lru_cache(maxsize=64)
def _audit_snapshot(path_text: str) -> _AuditSnapshot:
    """按审计文件共享串行写入状态；小上限覆盖活跃数据目录且约束常驻内存。"""

    return _AuditSnapshot(Path(path_text))


# ──────────────────── 只喊名字的短回复 ────────────────────


def _clean_strings(value: object, *, max_items: int, max_length: int) -> list[str]:
    """清洗持久化的字符串列表：去首尾空白，丢弃非字符串、空、超长和重复项，满额即停。"""

    if not isinstance(value, list):
        return []
    cleaned: list[str] = []
    seen   : set[str]  = set()
    for item in value:
        if not isinstance(item, str):
            continue
        text = item.strip()
        if not text or len(text) > max_length or text in seen:
            continue
        cleaned.append(text)
        seen.add(text)
        if len(cleaned) == max_items:
            break
    return cleaned


def _load_responses(context: PluginContextProtocol) -> list[str]:
    """按优先级读取两种兼容格式，主文件缺失或损坏时尝试从备份恢复，均无有效值时使用内置回复。"""

    for filename, key in (("小青.json", "小青"), ("responses.json", "responses")):
        path  = context.data_dir / filename
        store = AtomicJsonStore(path)
        if not path.exists() and not store.backup_path.exists():
            continue
        try:
            payload: object = store.read_shared({})
        except ValueError:
            continue
        if not isinstance(payload, Mapping):
            continue
        responses = _clean_strings(
            payload.get(key), max_items=MAX_CUSTOM_RESPONSES, max_length=MAX_RANDOM_RESPONSE_LENGTH
        )
        if responses:
            return responses
    return list(DEFAULT_RESPONSES)


async def call_bot_name_only(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    """只喊机器人名字时，从有效回复中随机返回一条。"""

    return segments(random.choice(await run_sync(_load_responses, context)))


def _qa_scope(context: PluginContextProtocol) -> str:
    """返回群聊或私聊的独立 QA 作用域；缺失 actor 时失败关闭。"""

    scope = context.principal.scope
    if not scope:
        raise ValueError("QA requires a conversation")
    return scope


def _qa_file(context: PluginContextProtocol) -> Path:
    scope = _qa_scope(context)
    return context.data_dir / f"QA_{scope}.json"


def _normalize_qa(value: object) -> dict[str, list[str]]:
    """把持久化内容收窄为有配额、可安全随机选择的问答表。"""

    if not isinstance(value, Mapping):
        return {}
    normalized: dict[str, list[str]] = {}
    for raw_question, raw_answers in value.items():
        if not isinstance(raw_question, str):
            continue
        question = raw_question.strip()
        if not question or len(question) > MAX_QUESTION_LENGTH:
            continue
        answers = _clean_strings(
            raw_answers, max_items=MAX_ANSWERS_PER_QUESTION, max_length=MAX_ANSWER_LENGTH
        )
        if not answers:
            continue
        existing = normalized.get(question)
        if existing is not None:
            for answer in answers:
                if answer not in existing and len(existing) < MAX_ANSWERS_PER_QUESTION:
                    existing.append(answer)
            continue
        if len(normalized) == MAX_QUESTIONS:
            break
        normalized[question] = answers
    return normalized


def migrate_owner(migration: OwnerMigration, *, context: PluginContextProtocol) -> int:
    source, target = (
        _qa_snapshot(str((context.data_dir / f"QA_{scope}.json").absolute()))
        for scope in (migration.source_scope, migration.target_scope)
    )
    migration.hold_async(source.lock)
    migration.hold_async(target.lock)
    old = _read_qa_file(source.path)
    if old and migration.merge:
        merged = _read_qa_file(target.path)
        for question, answers in old.items():
            merged[question] = list(dict.fromkeys([*merged.get(question, []), *answers]))
        if _normalize_qa(merged) != merged:
            raise ValueError("合并后的问答数量超出上限，请先整理问答。")
        migration.json(target.path, merged, backup=True)
        migration.stage(source.path, None)
        migration.stage(AtomicJsonStore(source.path).backup_path, None)
        migration.after.extend(
            (lambda: setattr(source, "data", None), lambda: setattr(target, "data", None))
        )
    return len(old)


def _qa_snapshot_for(context: PluginContextProtocol) -> _QaSnapshot:
    return _qa_snapshot(str(_qa_file(context).absolute()))


def _write_json(path: Path, data: Any) -> None:
    """原子写入状态文件并同步更新同代备份，避免首写缺备份、恢复丢最新改动或复活已删条目。"""

    AtomicJsonStore(path).write_with_backup(data)


def _read_state(path: Path) -> dict[str, Any]:
    """读取会改写的状态文件：主文件丢失或不可用时用备份恢复，都读不出时抛出 ``QaStateError``。"""

    state: dict[str, Any] = {}
    try:
        return AtomicJsonStore(path).read_shared(state)
    except ValueError as exc:
        raise QaStateError("QA state and its backup are unreadable") from exc


def _read_qa_file(path: Path) -> dict[str, list[str]]:
    return _normalize_qa(_read_state(path))


def _read_audit_file(path: Path) -> list[dict[str, Any]]:
    raw_entries = _read_state(path).get("entries")
    if not isinstance(raw_entries, list):
        return []
    return [dict(item) for item in raw_entries if isinstance(item, Mapping)]


async def _qa_data_locked(snapshot: _QaSnapshot) -> dict[str, list[str]]:
    """在调用方持有 snapshot 锁时惰性加载一次，防止并发首读覆盖新写入。"""

    if snapshot.data is None:
        snapshot.data = await asyncio.to_thread(_read_qa_file, snapshot.path)
    return snapshot.data


async def _load_qa(context: PluginContextProtocol) -> dict[str, list[str]]:
    """返回当前会话内存快照的独立副本；首次读取才在线程中访问磁盘。"""

    snapshot = _qa_snapshot_for(context)
    async with snapshot.lock:
        data = await _qa_data_locked(snapshot)
        return {question: list(answers) for question, answers in data.items()}


async def _record_qa_audit(context: PluginContextProtocol, operation: str, question: str) -> None:
    """从内存快照追加有界审计，并在线程中持久化；故障不回滚主数据。"""

    try:
        snapshot = _audit_snapshot(str((context.data_dir / "QA_audit.json").absolute()))
        entry    = {
            "at"       : datetime.now(UTC).isoformat(),
            "operation": operation,
            "scope"    : _qa_scope(context),
            "owner"    : context.principal.person_id,
            "question" : question,
        }
        async with snapshot.lock:
            if snapshot.entries is None:
                snapshot.entries = await asyncio.to_thread(_read_audit_file, snapshot.path)
            keep    = max(0, MAX_AUDIT_ENTRIES - 1)
            entries = snapshot.entries[-keep:] if keep else []
            entries = [*entries, entry]
            await _commit_snapshot(
                lambda: _write_json(snapshot.path, {"entries": entries}),
                lambda: setattr(snapshot, "entries", entries),
            )
    except Exception as exc:
        log_public_error(context, exc, component="smalltalk.qa_audit")


async def _commit_snapshot(write: Callable[[], None], publish: Callable[[], None]) -> None:
    """磁盘提交与缓存发布共用锁生命周期，取消等待真实事务完成后传播。"""

    async def commit() -> None:
        await run_sync(write)
        publish()

    task         = asyncio.create_task(commit())
    cancellation = DeferredCancellation()
    await await_owned_task(task, cancellation)
    cancellation.raise_if_requested()


async def get_qa_answer(context: PluginContextProtocol, question: str) -> str | None:
    """从内存快照精确匹配问题，并随机选择一个非空回答。"""

    snapshot = _qa_snapshot_for(context)
    async with snapshot.lock:
        answers = (await _qa_data_locked(snapshot)).get(question)
        return random.choice(answers) if answers else None


# ──────────────────── 管理员 QA 命令 ────────────────────


def _bounded_lines(header: str, lines: Sequence[str]) -> str:
    """在单条文本预算内拼接列表，并报告省略数量。"""

    output = header
    shown  = 0
    for line in lines:
        candidate = f"{output}\n{line}"
        remaining = len(lines) - shown - 1
        suffix    = f"\n… 还有 {remaining} 条未显示" if remaining else ""
        if len(candidate) + len(suffix) > MAX_QA_REPLY_LENGTH:
            break
        output = candidate
        shown += 1
    omitted = len(lines) - shown
    suffix  = f"\n… 还有 {omitted} 条未显示" if omitted else ""
    return output + suffix


async def _add_qa(context: PluginContextProtocol, args: str) -> Segments:
    """校验并原子更新一个问题的回答集合。"""

    parts = args.split(None, 1)
    if len(parts) < 2:
        return command_error("格式: 记忆 问题 回答")
    question, answer = parts[0].strip(), parts[1].strip()
    if question.casefold() in _HELP_ALIASES:
        return command_error("help、帮助和 ? 为帮助保留词，请使用其他问题。")
    if not question or len(question) > MAX_QUESTION_LENGTH:
        return command_error(f"问题不能为空且不能超过 {MAX_QUESTION_LENGTH} 个字符。")
    if not answer or len(answer) > MAX_ANSWER_LENGTH:
        return command_error(f"回答不能为空且不能超过 {MAX_ANSWER_LENGTH} 个字符。")

    snapshot = _qa_snapshot_for(context)
    async with snapshot.lock:
        current = await _qa_data_locked(snapshot)
        data    = {item: list(answers) for item, answers in current.items()}
        answers = data.get(question)
        if answers is not None:
            if answer in answers:
                return command_error("这个我已经知道了。")
            if len(answers) == MAX_ANSWERS_PER_QUESTION:
                return command_error("这个问题的回答数量已达上限。")
            answers.append(answer)
        else:
            if len(data) == MAX_QUESTIONS:
                return command_error("当前会话的问答库已达上限。")
            data[question] = [answer]
        await _commit_snapshot(
            lambda: _write_json(snapshot.path, data), lambda: setattr(snapshot, "data", data)
        )
    await _record_qa_audit(context, "add", question)
    return command_result("对话添加成功了！")


async def _list_qa(context: PluginContextProtocol, args: str) -> Segments:
    """列出当前会话的问题，或精确查询一个问题。"""

    data     = await _load_qa(context)
    question = args.strip()
    if question:
        answers = data.get(question)
        if answers is None:
            return segments("没有这个问题的回答")
        return segments(_bounded_lines(f"{question}：", answers))
    if not data:
        return segments("还没有任何问答对")
    return segments(_bounded_lines("问答列表：", list(data)))


async def _remove_qa(context: PluginContextProtocol, args: str) -> Segments:
    """删除指定回答，或删除问题及其全部回答。"""

    parts = args.split(None, 1)
    if not parts:
        return command_error("要删除哪个对话？格式: 删除对话 问题 [回答]")
    question = parts[0].strip()
    answer   = parts[1].strip() if len(parts) > 1 else ""

    snapshot = _qa_snapshot_for(context)
    operation: str
    result   : Segments
    async with snapshot.lock:
        current = await _qa_data_locked(snapshot)
        data    = {item: list(answers) for item, answers in current.items()}
        answers = data.get(question)
        if answers is None:
            return command_error("似乎没有这个对话呢")
        if answer:
            if answer not in answers:
                return command_error("没有这个回答")
            answers.remove(answer)
            if not answers:
                del data[question]
            operation = "remove_answer"
            result    = segments(f"对话“{question}”的指定回答已删除。")
        else:
            removed_count = len(data.pop(question))
            operation     = "remove_question"
            result        = segments(f"对话“{question}”及其 {removed_count} 个回答已删除。")
        await _commit_snapshot(
            lambda: _write_json(snapshot.path, data), lambda: setattr(snapshot, "data", data)
        )
    await _record_qa_audit(context, operation, question)
    return command_result(result)


async def handle(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    """处理管理员 QA 命令；权限由清单和 core 路由统一执行。"""

    try:
        parsed = parse(request.args)
        if request.command not in _HELP_TEXTS:
            return segments("未知命令")
        if (
            parsed
            and len(parsed) == 1
            and not parsed.options
            and parsed.first.casefold() in _HELP_ALIASES
        ):
            return segments(_HELP_TEXTS[request.command])
        if request.command == "qa":
            return await _add_qa(context, request.args)
        if request.command == "qa_list":
            return await _list_qa(context, request.args)
        return await _remove_qa(context, request.args)
    except QaStateError as exc:
        log_public_error(context, exc, component="smalltalk.qa")
        return command_error("❌ 问答文件无法读取，原文件没有改动。请检查文件和备份")


# ──────────────────── Chat 与 Voice provider ────────────────────


def _voice_probability(context: PluginContextProtocol) -> float:
    """读取 0..1 概率；缺省沿用 20%，畸形显式配置则安全禁用。"""

    plugin_config = context.get_settings_snapshot().plugin_config("smalltalk")
    value         = plugin_config.get("voice_probability", DEFAULT_VOICE_PROBABILITY)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        logger.warning(LogEvent("voice.invalid_probability", reason_code="type"))
        return 0.0
    probability = float(value)
    if not math.isfinite(probability) or not 0.0 <= probability <= 1.0:
        logger.warning(LogEvent("voice.invalid_probability", reason_code="range"))
        return 0.0
    return probability


def _coerce_segments(value: object) -> Segments | None:
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        return None
    return cast(Segments, value)


def _voice_text(reply: Sequence[dict[str, Any]]) -> str | None:
    """提取有界纯文本；内容过长时不向语音 provider 提交截断文本。"""

    parts: list[str] = []
    length           = 0
    for segment in reply:
        if segment.get("type") != "text":
            return None
        data = segment.get("data")
        text = data.get("text") if isinstance(data, Mapping) else None
        if not isinstance(text, str):
            continue
        length += len(text)
        if length > MAX_VOICE_TEXT_LENGTH:
            return None
        parts.append(text)
    combined = "".join(parts)
    return combined if combined.strip() else None


async def _maybe_convert_to_voice(reply: Segments, context: PluginContextProtocol) -> Segments:
    """按配置尝试语音合成，任何不可用或失败都保留原文字。"""

    probability = _voice_probability(context)
    if probability <= 0.0 or random.random() >= probability:
        return reply
    provider = context.capabilities.services.get("voice.synthesize_text")
    if provider is None:
        logger.debug(LogEvent("voice.provider_unavailable"))
        return reply
    text_content = _voice_text(reply)
    if text_content is None:
        return reply
    try:
        voice_reply = _coerce_segments(await provider(text_content))
        if voice_reply:
            logger.info(LogEvent("voice.converted"))
            return voice_reply
    except Exception as exc:
        log_public_error(context, exc, component="smalltalk.voice")
    return reply


async def _call_chat_api(text_content: str, context: PluginContextProtocol) -> Segments:
    """通过 core 签发的能力调用 chat，并验证 provider 返回消息段。"""

    try:
        provider = context.capabilities.services.get("chat.reply")
        if provider is None:
            raise RuntimeError("chat reply provider unavailable")
        reply = _coerce_segments(await provider(text_content))
        if reply is None:
            raise RuntimeError("chat reply provider returned invalid segments")
        return reply
    except Exception as exc:
        log_public_error(context, exc, component="smalltalk.chat")
        return segments("暂时无法回复，请稍后再试~")


async def handle_smalltalk(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    """优先精确匹配 QA，未命中或问答文件读不出时转交 chat 能力。"""

    if not request.text.strip():
        return []
    try:
        answer = await get_qa_answer(context, request.text)
    except QaStateError as exc:
        log_public_error(context, exc, component="smalltalk.qa")
        answer = None
    reply = segments(answer) if answer is not None else await _call_chat_api(request.text, context)
    return await _maybe_convert_to_voice(reply, context)
