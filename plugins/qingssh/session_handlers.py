"""处理添加服务器对话、远端命令任务和图片下载等多轮 SSH 会话。

退出命令由框架识别；框架删除会话前会调用本插件的 ``close_session``，
由它取消准确的后台 job 并断开 SSH 连接。
"""

import asyncio
import logging
import posixpath
import re
import shlex
import uuid
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.sdk.address import PeerId, channel_name
from core.sdk.args import parse_int
from core.sdk.interfaces import PluginContextProtocol
from core.sdk.message import PluginRequest
from core.sdk.plugin_base import Segments, build_action, image, segments
from core.sdk.plugin_base import text as text_segment
from core.sdk.public_errors import public_error_message
from core.sdk.session import Session
from core.shared.atomic_store import BoundedFileCache, FileCacheLimits
from core.shared.lifecycle import await_owned
from core.shared.log import LogEvent

from .config import (
    CANCEL_KEYWORDS,
    EXIT_CODE_INTERRUPTED,
    EXIT_CODE_TIMEOUT,
    MAX_HISTORY_LENGTH,
    STOP_KEYWORDS,
    SessionKeys,
    SessionState,
)
from .message_formatter import DIVIDER, format_server_added
from .output_relay import SSHOutputPolicy, SSHOutputRelay
from .path_resolver import (
    ENV_NAME_RE,
    build_command,
    extract_cwd_from_output,
    is_cd_command,
    strip_cwd_markers,
)
from .ssh_manager import SSHManager, get_manager
from .validators import (
    validate_command,
    validate_hostname,
    validate_port,
    validate_server_name,
    validate_username,
)

log = logging.getLogger(__name__)

_SessionJobKey = tuple[str, Any, Any]


_IMAGE_EXTENSIONS          = frozenset({".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".svg"})
_MAX_SHOWIMG_FILES         = 5
_MAX_SHOWIMG_BYTES         = 10 * 1024 * 1024
_MAX_SHOWIMG_PATTERN_CHARS = 512
_SHOWIMG_USAGE             = (
    "用法: showimg <路径或通配符> [--page N]\n"
    "示例: showimg ./*.png 或 showimg ./plots/*.jpg --page 2"
)
_MAX_ENV_VARS        = 64
_MAX_ENV_VALUE_CHARS = 4096
_MAX_ENV_TOTAL_CHARS = 32_768
_IMAGE_CACHE_LIMITS = FileCacheLimits(max_entries=64, max_bytes=64 * 1024 * 1024, ttl_seconds=3600)
_EXPORT_RE                       = re.compile(rf"export\s+({ENV_NAME_RE.pattern})=(.*)", re.ASCII)
_SENSITIVE_HISTORY_ASSIGNMENT_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_])"
    r"[A-Za-z0-9_]*(?:api[_-]?key|token|secret|password|passwd|authorization|credential|"
    r"private[_-]?key)[A-Za-z0-9_]*\s*(?:=|:)"
)
_SENSITIVE_HISTORY_OPTION_RE = re.compile(
    r"(?i)(?:^|\s)--?(?:api[-_]?key|token|access[-_]?token|secret|password|passwd|"
    r"authorization|credential)(?:=|\s+)(?=\S)"
)
_SENSITIVE_HISTORY_HEADER_RE = re.compile(
    r"(?i)(?:^|[\s'\"])(?:authorization|proxy-authorization|x-api-key)\s*:"
)
_URL_CREDENTIAL_RE      = re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@")
_SHOWIMG_PAGE_SUFFIX_RE = re.compile(r"\s+--page(?:\s+|=)(?P<page>\S+)\s*\Z", re.ASCII)
_SHOWIMG_PAGE_TOKEN_RE  = re.compile(r"(?:^|\s)--page(?:\s|=|\Z)", re.ASCII)


@dataclass(frozen=True, slots=True)
class _ShowImageRequest:
    """一条已验证的图片匹配与分页请求。"""

    pattern: str
    page   : int


class _ShowImageInputError(ValueError):
    """用户可修正的 showimg 参数错误。"""


def _is_showimg_command(value: str) -> bool:
    """识别保留的会话内图片命令，并接受空格或制表符分隔参数。"""

    parts = value.split(maxsplit=1)
    return bool(parts) and parts[0].casefold() == "showimg"


def _parse_showimg_request(value: str) -> _ShowImageRequest:
    """解析末尾 ``--page N``，同时保留路径中可见的空格。"""

    parts = value.strip().split(None, 1)
    if len(parts) < 2:
        raise _ShowImageInputError("缺少图片路径或通配符")

    raw_arguments = parts[1].strip()
    page          = 1
    page_match    = _SHOWIMG_PAGE_SUFFIX_RE.search(raw_arguments)
    if page_match is not None:
        parsed_page = parse_int(page_match.group("page"), minimum=1)
        if parsed_page is None:
            raise _ShowImageInputError("--page 页码必须是正整数")
        page         = parsed_page
        file_pattern = raw_arguments[: page_match.start()].rstrip()
    else:
        if _SHOWIMG_PAGE_TOKEN_RE.search(raw_arguments) is not None:
            raise _ShowImageInputError("--page N 必须位于命令末尾")
        file_pattern = raw_arguments

    if not file_pattern or "\0" in file_pattern:
        raise _ShowImageInputError("图片路径或通配符不能为空")
    if len(file_pattern) > _MAX_SHOWIMG_PATTERN_CHARS:
        raise _ShowImageInputError(f"图片匹配表达式过长（最大 {_MAX_SHOWIMG_PATTERN_CHARS} 字符）")
    return _ShowImageRequest(pattern=file_pattern, page=page)


def _resolve_showimg_listing(pattern: str, cwd: str | None) -> tuple[str, str]:
    """把远端路径拆为明确目录和最后一级文件名通配符。"""

    directory, filename_pattern = posixpath.split(pattern)
    if not filename_pattern:
        filename_pattern = "*"
    if any(marker in directory for marker in ("*", "?", "[")):
        raise _ShowImageInputError("目录部分需要明确路径，通配符请放在最后一级文件名中")

    if not directory:
        return cwd or ".", filename_pattern
    if cwd and not posixpath.isabs(directory):
        directory = posixpath.join(cwd, directory)
    remote_dir = posixpath.normpath(directory)
    return remote_dir or "/", filename_pattern


def _has_shell_expansion(raw_value: str) -> bool:
    """单引号之外出现 ``$`` 或反引号时，Shell 会展开它们。"""

    quoted = False
    for char in raw_value:
        if char == "'":
            quoted = not quoted
        elif not quoted and char in "$`":
            return True
    return False


def _parse_export_environment(
    text: str, env_vars: dict[str, str]
) -> tuple[dict[str, str] | None, str | None]:
    """解析一条 export 赋值，并执行会话环境变量数量与长度预算。"""

    export_match = _EXPORT_RE.fullmatch(text)
    if export_match is None:
        return None, None

    var_name  = export_match.group(1)
    raw_value = export_match.group(2).strip()
    if _has_shell_expansion(raw_value):
        # 会话只能保存字面值，后续命令按单引号还原；带展开的值保存下来会变成另一个值。
        return None, "export 值暂不支持变量或命令展开，请写出完整值，或用单引号表示字面值"
    if not raw_value:
        var_value = ""
    else:
        try:
            parsed_value = shlex.split(raw_value, comments=False, posix=True)
        except ValueError:
            return None, "export 值的引号不完整"
        if len(parsed_value) != 1:
            return None, "export 值必须是一个 Shell 值"
        var_value = parsed_value[0]

    candidate_env = {**env_vars, var_name: var_value}
    if len(var_value) > _MAX_ENV_VALUE_CHARS:
        return None, f"环境变量值过长（最大 {_MAX_ENV_VALUE_CHARS} 字符）"
    if len(candidate_env) > _MAX_ENV_VARS:
        return None, f"环境变量过多（最多 {_MAX_ENV_VARS} 个）"
    if sum(len(key) + len(value) for key, value in candidate_env.items()) > _MAX_ENV_TOTAL_CHARS:
        return None, f"环境变量总长度过大（最大 {_MAX_ENV_TOTAL_CHARS} 字符）"
    return candidate_env, None


@dataclass(frozen=True, slots=True)
class _CommandJob:
    """一个后台命令及其所属的不可变会话代次。"""

    key        : _SessionJobKey
    server_name: str
    job_id     : str
    task       : asyncio.Task[None]


# 一个用户与群组合只占一个作业槽，直到其收尾事务完成。
_COMMAND_JOBS: dict[_SessionJobKey, _CommandJob] = {}
_SHUTTING_DOWN                                   = False


class _JobGenerationChanged(Exception):
    """终止旧任务事务，同时不改动当前会话代次。"""


def _session_job_key(context: PluginContextProtocol) -> _SessionJobKey:
    return channel_name(), context.current_user_id, context.current_group_id


def _contains_sensitive_history_data(command: str) -> bool:
    """识别常见的明文凭据语法，避免便利历史变成秘密存储。"""

    return any(
        pattern.search(command) is not None
        for pattern in (
            _SENSITIVE_HISTORY_ASSIGNMENT_RE,
            _SENSITIVE_HISTORY_OPTION_RE,
            _SENSITIVE_HISTORY_HEADER_RE,
            _URL_CREDENTIAL_RE,
        )
    )


def _register_job(job: _CommandJob) -> None:
    _COMMAND_JOBS[job.key] = job

    def release(_: asyncio.Task[None]) -> None:
        if _COMMAND_JOBS.get(job.key) is job:
            del _COMMAND_JOBS[job.key]

    job.task.add_done_callback(release)


def _session_owns_job(session: Session, *, server_name: str, job_id: str) -> bool:
    return (
        session.plugin_name == "qingssh"
        and session.get(SessionKeys.SERVER_NAME) == server_name
        and session.get(SessionKeys.STATE) == SessionState.EXECUTING
        and session.get(SessionKeys.CURRENT_TASK) == job_id
    )


async def _update_owned_job(
    update_session: Callable[[Callable[[Session], Any]], Awaitable[Any]],
    server_name: str,
    job_id: str,
    *,
    finish: bool    = False,
    cwd: str | None = None,
) -> bool:
    def commit(current: Session) -> bool:
        if not _session_owns_job(current, server_name=server_name, job_id=job_id):
            raise _JobGenerationChanged
        if not finish:
            return True
        if cwd is not None:
            current.set(SessionKeys.CWD, cwd)
        current.set(SessionKeys.STATE, SessionState.CONNECTED)
        current.set(SessionKeys.CURRENT_TASK, None)
        return True

    try:
        return await update_session(commit) is True
    except _JobGenerationChanged:
        return False


async def close_session(request: PluginRequest, context: PluginContextProtocol) -> None:
    session     = request.session
    server_name = session.get(SessionKeys.SERVER_NAME)
    job         = _COMMAND_JOBS.get(_session_job_key(context))
    if job is None and session.get(SessionKeys.CURRENT_TASK):
        return
    if job is not None:
        if not _session_owns_job(session, server_name=job.server_name, job_id=job.job_id):
            return
        # 父事务只发出取消，子任务在锁释放后核验归属、完成清理。
        session.set(SessionKeys.STATE, SessionState.CONNECTED)
        session.set(SessionKeys.CURRENT_TASK, None)
        job.task.cancel()

    # 任务取消必须先行；还在引导添加服务器的会话没有连接，也没有服务器名。
    if server_name:
        manager = await get_manager(context)
        user_id, group_id = context.current_user_id, context.current_group_id
        if job is not None:
            try:
                await manager.stop_command(user_id, group_id, server_name)
            except Exception as exc:
                log.error(LogEvent("close.remote_stop_failed", error=exc))
        manager.disconnect(user_id, group_id, server_name)


async def shutdown_tasks() -> None:
    global _SHUTTING_DOWN

    _SHUTTING_DOWN = True
    try:
        tasks = [job.task for job in _COMMAND_JOBS.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        _SHUTTING_DOWN = False


async def handle_session(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    """按会话状态分发添加流程或已连接命令。"""
    text, session = request.text, request.session
    manager = await get_manager(context)
    if session.get(SessionKeys.STATE) == SessionState.ADDING:
        return await _handle_adding_session(text, context, session, manager)
    return await _handle_connected_session(text, context, session, manager)


async def _finish_server_add(
    context: PluginContextProtocol,
    manager: SSHManager,
    config: dict[str, Any],
    auth_type: str,
    *,
    password: str | None = None,
    key_path: str | None = None,
) -> Segments:
    """持久化收集好的服务器（``name``、``host``、``port``、``username``）并回复完成消息。"""

    added = await manager.add_server(
        **config, auth_type=auth_type, password=password, key_path=key_path
    )
    if not added:
        return segments("❌ 服务器保存失败，请稍后重试")

    await context.end_session()
    return segments(format_server_added(**config, auth_type=auth_type))


def _advance_adding_step(
    session: Session, config: dict[str, Any], next_step: str, prompt: str
) -> Segments:
    """保存已收集的服务器字段，进入下一步并回复它的提示。"""

    session.set(SessionKeys.SERVER_CONFIG, config)
    session.set(SessionKeys.STEP, next_step)
    return segments(prompt)


async def _handle_adding_session(
    text: str, context: PluginContextProtocol, session: Session, manager: SSHManager
) -> Segments:
    """推进引导式服务器添加流程。"""

    raw_text = text
    text     = text.strip()

    if text.casefold() in CANCEL_KEYWORDS:
        await context.end_session()
        return segments("❌ 已取消添加服务器")

    step                   = session.get(SessionKeys.STEP)
    config: dict[str, Any] = dict(session.get(SessionKeys.SERVER_CONFIG))

    if step in {"name", "host", "username"}:
        value     = (text or "root") if step == "username" else text
        validator = {
            "name"    : validate_server_name,
            "host"    : validate_hostname,
            "username": validate_username,
        }[step]
        valid, error = validator(value)
        if not valid:
            return segments(f"❌ {error}")
        if step == "name":
            if manager.get_server(value) is not None:
                return segments(f"❌ 服务器 '{value}' 已存在，请使用其他名称")
            config["name"] = value
            return _advance_adding_step(
                session, config, "host", f"✅ 名称: {value}\n\n请输入主机地址（IP或域名）:"
            )
        if step == "host":
            config["host"] = value
            return _advance_adding_step(
                session,
                config,
                "port",
                f"✅ 主机: {value}\n\n请输入端口号（默认22，直接回车跳过）:",
            )
        config["username"] = value
        return _advance_adding_step(
            session,
            config,
            "auth_type",
            f"✅ 用户名: {value}\n\n请选择认证方式:\n1. 密码认证 (输入 1 或 password)\n2. 密钥认证 (输入 2 或 key)\n3. SSH Agent (输入 3 或 agent)",
        )

    if step == "port":
        valid, port, error = validate_port(text or "22")
        if not valid:
            return segments(f"❌ {error}")
        config["port"] = port
        return _advance_adding_step(
            session,
            config,
            "username",
            f"✅ 端口: {port}\n\n请输入用户名（默认root，直接回车跳过）:",
        )

    if step == "auth_type":
        choice = text.casefold()
        if choice in {"1", "password", "密码"}:
            if context.current_group_id is not None:
                return segments(
                    "❌ 密码只能在管理员私聊中输入；请选择密钥/Agent，或私聊后重新执行 /ssh add"
                )
            return _advance_adding_step(session, config, "password", "请输入密码:")
        if choice in {"2", "key", "密钥"}:
            return _advance_adding_step(
                session, config, "key_path", "请输入密钥文件路径（如 ~/.ssh/id_rsa）:"
            )
        if choice in {"3", "agent"}:
            return await _finish_server_add(context, manager, config, "agent")
        return segments("❌ 请输入 1、2 或 3 选择认证方式")

    if step == "password":
        if context.current_group_id is not None:
            await context.end_session()
            return segments("❌ 已终止：密码认证配置只能在管理员私聊中完成")

        if raw_text == "":
            return segments("❌ 密码不能为空")
        return await _finish_server_add(context, manager, config, "password", password=raw_text)

    # 最后一步：密钥文件路径
    key_path = Path(text).expanduser()
    if not key_path.is_file():
        return segments(
            f"⚠️ 密钥文件不存在: {key_path.as_posix()}\n\n请重新输入密钥路径，或确认文件位置:"
        )
    return await _finish_server_add(context, manager, config, "key", key_path=key_path.as_posix())


async def _handle_connected_session(
    text: str, context: PluginContextProtocol, session: Session, manager: SSHManager
) -> Segments:
    """处理会话内帮助、状态、历史、图片和远端命令。"""

    if _SHUTTING_DOWN:
        return segments("⚠️ QingSSH 正在关闭，请稍后重试")

    server_name   = session.get(SessionKeys.SERVER_NAME)
    command_count = session.get(SessionKeys.COMMAND_COUNT)
    user_id, group_id = context.current_user_id, context.current_group_id
    if not manager.is_connected(user_id, group_id, server_name):
        await context.end_session()
        return segments(f"❌ 与服务器 {server_name} 的连接已断开\n\n使用 /ssh 重新连接")

    text = text.strip()

    job_key = _session_job_key(context)
    job     = _COMMAND_JOBS.get(job_key)
    if session.get(SessionKeys.STATE) == SessionState.EXECUTING:
        if text.casefold() in STOP_KEYWORDS:
            if job is None or not _session_owns_job(
                session, server_name=job.server_name, job_id=job.job_id
            ):
                return segments("⚠️ 未找到当前会话拥有的作业")
            stop_result = await manager.stop_command(user_id, group_id, server_name)
            if not stop_result.found:
                return segments("⚠️ 未找到运行中的命令")
            if stop_result.remote_confirmed:
                return segments("🛑 远端命令已确认停止，命令通道已清理")
            if stop_result.local_cleaned:
                return segments("⚠️ 已关闭命令通道，但远端进程状态未知，请登录服务器确认")
            return segments("⚠️ 命令通道清理失败，且远端进程状态未知，请登录服务器确认")
        return segments("⏳ 有命令正在运行中...\n发送「停止」可强制结束，或等待命令完成。")

    if job is not None:
        return segments("⏳ 上一个作业正在收尾，请稍后再试。")

    # Dispatcher 只在命令前缀被识别时才会把它去掉；``/help`` 没被去前缀时仍要
    # 当作帮助，不能当成远端命令执行。
    if text.casefold() in {"help", "/help", "ssh帮助", "插件帮助", "帮助"}:
        return segments(
            "🖥️ SSH 会话帮助\n"
            f"{DIVIDER}\n"
            "💡 直接输入命令执行\n"
            "💡 普通命令会被记住；密钥、token 等敏感命令不会进入历史\n"
            "💡 输入「状态」查看当前目录\n"
            "💡 输入「历史」查看命令历史\n"
            "💡 输入「!!」重复上一条命令\n"
            "💡 showimg <路径或通配符> [--page N]：顺序发送图片\n"
            "💡 通配符支持 *、?、[]；每页 5 张，用 --page 查看后续\n"
            "💡 输入「退出」/「取消」结束会话\n"
            "💡 输入「停止」中断运行中的命令\n"
            f"{DIVIDER}\n"
        )

    if text.casefold() in {"状态", "status"}:
        server   = manager.get_server(server_name)
        env_vars = session.get(SessionKeys.ENV_VARS, {})
        info     = f"已连接: {server_name}"
        if server is not None:
            info += f"\n主机: {server['host']}"
        info += f"\n当前目录: {session.get(SessionKeys.CWD, '~')}"
        if env_vars:
            info += f"\n环境变量: {len(env_vars)} 个"
        return segments(f"🖥️ {info}\n已执行命令: {command_count}")

    history = session.get(SessionKeys.HISTORY, [])
    if text.casefold() in {"历史", "history"}:
        if not history:
            return segments("📜 命令历史为空")
        lines = [f"📜 命令历史 (最近 {MAX_HISTORY_LENGTH} 条)", DIVIDER]
        for i, cmd in enumerate(history, 1):
            lines.append(f"{i:2d}. {cmd[:50]}{'...' if len(cmd) > 50 else ''}")
        return segments("\n".join(lines))

    if text == "!!":
        if history:
            text = history[-1]
        else:
            return segments("❌ 没有历史命令可重复")

    if _is_showimg_command(text):
        return await _handle_showimg_command(text, context, session, manager, server_name)

    is_valid, error_msg = validate_command(text)
    if not is_valid:
        return segments(f"❌ {error_msg}")

    try:
        output_policy = SSHOutputPolicy.from_context(context)
    except ValueError as exc:
        return segments(f"❌ QingSSH 输出配置无效: {exc}")

    env_vars = session.get(SessionKeys.ENV_VARS, {})

    candidate_env, env_error = _parse_export_environment(text, env_vars)
    if env_error is not None:
        return segments(f"❌ {env_error}")
    if candidate_env is not None:
        env_vars = candidate_env
        session.set(SessionKeys.ENV_VARS, candidate_env)

    if not _contains_sensitive_history_data(text):
        session.set(SessionKeys.HISTORY, [*history, text][-MAX_HISTORY_LENGTH:])

    # build_command 会统一应用持久化目录和环境变量，并让 cd 追加 pwd。
    actual_command = build_command(text, session.get(SessionKeys.CWD), env_vars)

    # 父会话事务先记录代次，子任务提交后才能越过 CAS 屏障连接 SSH。
    session.set(SessionKeys.STATE, SessionState.EXECUTING)
    session.set(SessionKeys.COMMAND_COUNT, command_count + 1)

    # 日志只记命令的字数；完整命令照常交给 SSH 后端执行。
    job_id = uuid.uuid4().hex
    log.info(
        LogEvent("command.run", status="started", job_id=job_id, command_chars=len(actual_command))
    )

    # 这里仍处于父会话事务中；子任务的第一次 update_session 会等待该事务提交，然后核验这个 job_id。
    session.set(SessionKeys.CURRENT_TASK, job_id)
    background = _run_background_command(
        context.update_session,
        context.send_action,
        manager,
        server_name,
        actual_command,
        user_id,
        group_id,
        output_policy,
        is_cd  = is_cd_command(text),
        job_id = job_id,
    )
    task = asyncio.create_task(background, name=f"qingssh-command-{job_id[:12]}")
    _register_job(_CommandJob(job_key, server_name, job_id, task))
    return segments(f"🚀 命令已启动: {text}\n发送「停止」可中断...")


async def _settle_command_job(
    relay: SSHOutputRelay | None,
    update_session: Callable[[Callable[[Session], Any]], Awaitable[Any]],
    server_name: str,
    job_id: str,
    cwd: str | None,
) -> None:
    """作业收尾：先清理输出投影，再把仍属于本作业的会话提交回已连接。

    调用方用一次 ``await_owned`` 包住整个收尾，期间的取消打断不了最后的会话提交。
    """

    if relay is not None:
        try:
            await relay.abort()
        except Exception as exc:
            log.error(LogEvent("relay.cleanup_failed", job_id=job_id, error=exc))
    try:
        await _update_owned_job(update_session, server_name, job_id, finish=True, cwd=cwd)
    except Exception as exc:
        log.debug(LogEvent("session_cas.cleanup_failed", error=exc))


async def _run_background_command(
    update_session: Callable[[Callable[[Session], Any]], Awaitable[Any]],
    send_action: Callable[[Any], Awaitable[Any]],
    manager: SSHManager,
    server_name: str,
    command: str,
    user_id: PeerId | None,
    group_id: PeerId | None,
    output_policy: SSHOutputPolicy,
    *,
    job_id: str,
    is_cd: bool,
) -> None:
    """核验会话代次后执行命令、投影输出，并用 CAS 提交最终状态。"""

    cd_output_tail                      = ""
    relay       : SSHOutputRelay | None = None
    resolved_cwd: str | None            = None

    async def send_text(content: str) -> None:
        if not await _update_owned_job(update_session, server_name, job_id):
            return
        action = build_action(segments(content), user_id, group_id)
        if action:
            action.bypass_sink = True
            if await send_action(action) is False:
                raise RuntimeError("SSH output delivery failed")

    async def output_callback(text: str) -> None:
        nonlocal cd_output_tail
        if is_cd:
            cd_output_tail = (cd_output_tail + text)[-8192:]
            text           = strip_cwd_markers(text)
        if relay is not None:
            await relay.feed(text)

    try:
        # 等待父事务提交；已经被撤销或替换的作业不会接触连接。
        if not await _update_owned_job(update_session, server_name, job_id):
            return

        relay = SSHOutputRelay(
            output_dir = manager.data_dir / "command_outputs",
            policy     = output_policy,
            send_text  = send_text,
        )
        exit_code = await manager.execute_command_stream(
            user_id,
            group_id,
            server_name,
            command,
            output_callback,
            timeout=output_policy.command_timeout_seconds,
        )

        if exit_code == EXIT_CODE_INTERRUPTED:
            result_msg = "⏹️ 命令已中断"
        elif exit_code == EXIT_CODE_TIMEOUT:
            result_msg = f"⏱️ 命令执行超时 ({output_policy.command_timeout_seconds:g}s)"
        elif exit_code != 0:
            result_msg = f"⚠️ 命令失败 [退出码: {exit_code}]"
        else:
            result_msg = "✅ 命令执行完毕"
            if is_cd:
                resolved_cwd = extract_cwd_from_output(cd_output_tail)

        summary = await relay.finish(result_msg)
        log.log(
            logging.WARNING if summary.delivery_errors else logging.INFO,
            LogEvent(
                "command.run",
                status             = "completed",
                payload            = command,
                job_id             = job_id,
                exit_code          = exit_code,
                output_chars       = summary.total_chars,
                output_bytes       = summary.total_bytes,
                failures           = summary.delivery_errors,
                delivery_truncated = summary.delivery_truncated,
            ),
        )
    except asyncio.CancelledError:
        log.info(
            LogEvent("command.run", status="cancelled", job_id=job_id, command_chars=len(command))
        )
        raise
    except Exception as exc:
        log.error(
            LogEvent(
                "command.run", status="failed", job_id=job_id, command_chars=len(command), error=exc
            )
        )
        if relay is not None:
            try:
                await relay.finish(
                    public_error_message(manager.context, exc, component="qingssh.command")
                )
            except Exception as finalize_exc:
                log.error(LogEvent("projection.finalize_failed", job_id=job_id, error=finalize_exc))
    finally:
        await await_owned(
            _settle_command_job(relay, update_session, server_name, job_id, resolved_cwd)
        )


async def _handle_showimg_command(
    text: str,
    context: PluginContextProtocol,
    session: Session,
    manager: SSHManager,
    server_name: str,
) -> Segments:
    """按远端路径匹配图片，并按每页五张下载发送。

    调用方 ``_handle_connected_session`` 已校验会话保存的服务器名与连接状态。
    """

    try:
        request = _parse_showimg_request(text)
    except _ShowImageInputError as exc:
        return segments(f"❌ {exc}\n{_SHOWIMG_USAGE}")

    user_id, group_id = context.current_user_id, context.current_group_id

    cwd = session.get(SessionKeys.CWD)
    if not cwd:
        success, pwd_output = await manager.execute_command(user_id, group_id, server_name, "pwd")
        if success and pwd_output.startswith("/"):
            cwd = pwd_output

    try:
        remote_dir, filename_pattern = _resolve_showimg_listing(request.pattern, cwd)
    except _ShowImageInputError as exc:
        return segments(f"❌ {exc}\n{_SHOWIMG_USAGE}")

    files = await manager.list_files(user_id, group_id, server_name, remote_dir, filename_pattern)

    if not files:
        return segments(f"❌ 未找到匹配的文件: {request.pattern}\n搜索目录: {remote_dir}")

    image_files = [name for name in files if Path(name).suffix.lower() in _IMAGE_EXTENSIONS]

    if not image_files:
        return segments(f"❌ 未找到图片文件\n匹配的文件: {', '.join(files)}")

    matched_image_count = len(image_files)
    total_pages         = (matched_image_count + _MAX_SHOWIMG_FILES - 1) // _MAX_SHOWIMG_FILES
    if request.page > total_pages:
        return segments(
            f"❌ 页码超出范围：共 {total_pages} 页、{matched_image_count} 张图片\n{_SHOWIMG_USAGE}"
        )
    page_start = (request.page - 1) * _MAX_SHOWIMG_FILES
    page_files = image_files[page_start : page_start + _MAX_SHOWIMG_FILES]

    images_dir = manager.data_dir / "images"
    await asyncio.to_thread(BoundedFileCache(images_dir, _IMAGE_CACHE_LIMITS).prune)

    downloaded_files: list[tuple[int, str, Path]] = []
    local_paths     : list[Path]                  = []
    errors          : list[str]                   = []
    try:
        for global_index, filename in enumerate(page_files, page_start + 1):
            remote_path = posixpath.join(remote_dir, filename)
            local_path  = images_dir / f"{uuid.uuid4().hex}{Path(filename).suffix}"
            local_paths.append(local_path)
            success, message = await manager.download_file(
                user_id,
                group_id,
                server_name,
                remote_path,
                str(local_path),
                max_bytes=_MAX_SHOWIMG_BYTES,
            )
            if success:
                downloaded_files.append((global_index, filename, local_path))
            else:
                errors.append(f"{filename}: {message}")

        message_parts: list[str] = []
        if downloaded_files:
            sent_count = 0
            for global_index, filename, local_path in downloaded_files:
                action = build_action(
                    [
                        text_segment(f"📷 {global_index}/{matched_image_count}\n{filename}\n"),
                        image(str(local_path)),
                    ],
                    user_id,
                    group_id,
                )
                if action:
                    action.bypass_sink = True
                    if await context.send_action(action) is False:
                        errors.append(f"{filename}: 图片投递失败")
                    else:
                        sent_count += 1
            message_parts.append(
                f"✅ 第 {request.page}/{total_pages} 页已按文件名顺序发送 {sent_count} 张图片"
            )

        navigation: list[str] = []
        if request.page > 1:
            navigation.append(f"⬅️ 上一页：showimg {request.pattern} --page {request.page - 1}")
        if request.page < total_pages:
            navigation.append(f"➡️ 下一页：showimg {request.pattern} --page {request.page + 1}")
        if navigation:
            message_parts.append(f"📄 共 {matched_image_count} 张图片\n" + "\n".join(navigation))

        if errors:
            error_msg = f"❌ 下载或投递失败 ({len(errors)} 个):\n" + "\n".join(
                f"  • {error}" for error in errors[:5]
            )
            if len(errors) > 5:
                error_msg += f"\n  ... 及其他 {len(errors) - 5} 个"
            message_parts.append(error_msg)

        return segments("\n\n".join(message_parts))
    finally:
        # 通道已确认接收动作后即可删除临时文件；异常和取消路径同样必须清理。
        for local_path in local_paths:
            with suppress(OSError):
                local_path.unlink(missing_ok=True)
