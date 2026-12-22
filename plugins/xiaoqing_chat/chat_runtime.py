"""插件运行时访问：配置热加载、AI 路由上下文、屏蔽规则、会话锁，以及说话人排着的定时任务。"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.sdk.plugin_base import resolve_bot_name
from core.shared.log import LogEvent

from .chat_event import event_chat_id
from .config.config import XiaoQingChatConfig, behavior_config_path, load_xiaoqing_chat_config
from .life.schedule import configure_wall_clock, format_local
from .persona import persona_card_path
from .runtime_state import CachedRuntime, ChatRuntime, ChatRuntimeState, bound_state
from .runtime_state import get_state as _state

log = logging.getLogger(__name__)


def _mtime_ns(path: Path) -> int:
    return path.stat().st_mtime_ns if path.exists() else -1


def _persona_mtime(plugin_dir: Path, cfg: XiaoQingChatConfig) -> int:
    return _mtime_ns(persona_card_path(plugin_dir, cfg.personality.persona_file))


def chat_lock(chat_id: str) -> asyncio.Lock:
    """取得指定会话的异步锁。"""
    return _state().chat_locks.setdefault(chat_id, asyncio.Lock())


def optional_capability(context: Any, name: str) -> Any:
    """框架提供给插件的某项能力（如 ``life_context``）；没有这项能力时是 ``None``。"""

    return getattr(getattr(context, "capabilities", None), name, None)


def optional_service(context: Any, name: str) -> Any:
    return (optional_capability(context, "services") or {}).get(name)


# 取说话人排着的定时任务最多等多久；取不到就当没有。
_SCHEDULES_TIMEOUT_SECONDS = 2.0


async def scheduled_lines(context: Any, chat_id: str) -> list[str]:
    """说话人在这个会话里排着、到时候由她去办的事（agent 的定时任务：私聊里是他的全部，群里是他在
    这个群排的），每条一行“- 时间（怎么重复）：要做的事”。

    她答应以后再办，有它撑着才算数：私聊的回复、办事回复的抽取都用这一份；取到的同时记成这个
    会话最近一次的（``recent_scheduled_lines``）。agent 不在、关着或没排着的事时为空。
    """

    agent = optional_service(context, "agent.schedules")
    if agent is None:
        return []
    try:
        entries = await asyncio.wait_for(agent({}), _SCHEDULES_TIMEOUT_SECONDS)
    except Exception as exc:
        log.info(LogEvent("smalltalk.agent.schedules_unavailable", error=exc))
        entries = []
    lines = [
        f"- {format_local('%m月%d日 %H:%M', float(entry['next_run_at']))}"
        + (f"（{entry['repeat']}）" if entry.get("repeat") else "")
        + f"：{entry['task']}"
        for entry in entries
    ]
    _state().set_scheduled_lines(chat_id, lines)
    return lines


def recent_scheduled_lines(chat_id: str) -> list[str]:
    """这个会话最近一次取到的定时任务；没取过时为空。

    agent 的后台结果由 Core 以生命周期身份交给聊天，那时取不了定时任务，抽取用这一份
    （agent 接手的一轮转到后台时刚取过）。
    """

    return _state().get_scheduled_lines(chat_id)


def configured_bot_name(context: Any) -> str:
    """读取并规范化当前机器人名称。"""
    return resolve_bot_name(context.get_settings_snapshot().config.get("bot_name"))


def load_runtime(context: Any) -> ChatRuntime:
    """加载或返回缓存的运行配置；行为配置文件或人设卡改动、Core 写入密钥使设置版本变化时重新加载。

    ``config/config.json`` 只在启动时读取，改了要重启。
    """
    settings = context.get_settings_snapshot()
    configure_wall_clock(settings.config.get("timezone"))
    plugin_dir: Path = context.plugin_dir
    config_key       = str(plugin_dir)
    config_mtime     = _mtime_ns(behavior_config_path(plugin_dir))

    state  = _state()
    cached = state.runtime_cache.get(config_key)
    # 改配置文件或人设卡都在下一条消息生效。
    if (
        cached is not None
        and cached.revision == settings.revision
        and cached.mtime == (config_mtime, _persona_mtime(plugin_dir, cached.runtime.cfg))
    ):
        return cached.runtime

    try:
        cfg = load_xiaoqing_chat_config(context_config=settings.config, plugin_dir=plugin_dir)
        # ban_regex 在配置校验时已经确认都能编译。
        runtime = ChatRuntime(cfg=cfg, compiled_ban_regex=[re.compile(p) for p in cfg.ban_regex])
    except Exception as exc:
        if cached is None:
            raise
        log.error(LogEvent("config.reload_retained_previous", error=exc))
        return cached.runtime
    state.runtime_cache[config_key] = CachedRuntime(
        runtime, (config_mtime, _persona_mtime(plugin_dir, cfg)), settings.revision
    )
    return runtime


def ai_route_context(context: Any, *, chat_id: str | None = None) -> dict[str, Any]:
    """返回不含凭据的 AI route 句柄和当前模型选择。

    provider 地址、密钥、模型参数和默认 fallback 链都由 core 管理。这里仅把公开模型
    profile 映射成 ``/xc 模型`` 沿用的短名称。没有运行时覆盖时不固定模型，因此 core
    会按 route 列表自动降级；管理员显式切换后才通过 ``_pinned_model`` 严格固定。
    """

    ai_service = context.capabilities.ai
    if ai_service is None:
        return {
            "model"         : "",
            "_ai"           : None,
            "_route"        : "chat",
            "_pinned_model" : None,
            "_provider_name": "",
            "_providers"    : {},
            "_default"      : "",
        }

    model_infos = ai_service.list_models("chat")
    by_profile  = {item.name: item for item in model_infos}

    plugin_config  = context.get_settings_snapshot().plugin_config("xiaoqing_chat")
    ai_config      = plugin_config.get("ai", {})
    aliases_config = ai_config.get("model_aliases", {}) if isinstance(ai_config, Mapping) else {}

    aliases: dict[str, str] = {}
    if isinstance(aliases_config, Mapping):
        for raw_alias, raw_profile in aliases_config.items():
            alias   = str(raw_alias or "").strip()
            profile = str(raw_profile or "").strip()
            if alias and profile in by_profile and alias not in aliases:
                aliases[alias] = profile

    # 没有显式短名称的 profile 仍可直接选择，避免配置新增模型后管理命令看不到。
    for info in model_infos:
        if info.name not in aliases.values():
            aliases[info.name] = info.name

    providers = {
        alias: {
            "profile"   : profile,
            "provider"  : by_profile[profile].provider,
            "model"     : by_profile[profile].model,
            "modalities": list(by_profile[profile].modalities),
        }
        for alias, profile in aliases.items()
    }
    primary_profile    = model_infos[0].name if model_infos else ""
    configured_default = next(
        (alias for alias, profile in aliases.items() if profile == primary_profile), ""
    )

    state                = _state()
    active               = state.resolve_provider_name(chat_id, list(providers), configured_default)
    active_config        = providers.get(active, {})
    local_override       = state.get_chat_provider(chat_id) if chat_id is not None else None
    global_override      = state.global_active_provider
    is_explicit_override = active in {local_override, global_override}

    return {
        "model"         : active_config.get("model", ""),
        "_ai"           : ai_service,
        "_route"        : "chat",
        "_pinned_model" : active_config.get("profile") if is_explicit_override else None,
        "_provider_name": active,
        "_providers"    : providers,
        "_default"      : configured_default,
    }


def is_ignored_text(text: str, runtime: ChatRuntime) -> bool:
    """根据屏蔽词和正则规则判断是否忽略文本。"""
    s = text.strip()
    if not s:
        return True
    for w in runtime.cfg.ban_words:
        if w and w in s:
            return True
    return any(regex.search(s) for regex in runtime.compiled_ban_regex)


@dataclass(frozen=True)
class HandlerContext:
    """入口处一次性解析出的不可变请求上下文。"""

    chat_id : str
    runtime : ChatRuntime
    state   : ChatRuntimeState
    secrets : dict[str, Any]
    data_dir: Path
    bot_name: str
    context : Any

    @classmethod
    def from_event(cls, event: dict[str, Any], context: Any) -> HandlerContext:
        return cls.for_chat(event_chat_id(event), context)

    @classmethod
    def for_chat(cls, chat_id: str, context: Any) -> HandlerContext:
        """``chat_id`` 这个会话的请求上下文；没有入站事件的服务调用直接用它。"""

        return cls(
            chat_id = chat_id,
            runtime = load_runtime(context),
            state   = bound_state(context),
            secrets=ai_route_context(context, chat_id=chat_id),
            data_dir = context.data_dir,
            bot_name = configured_bot_name(context),
            context  = context,
        )


async def companion_call(
    context: Any, method: str, payload: dict[str, Any], *, timeout: float
) -> dict[str, Any] | None:
    """调用 xiaoqing_companion 的一项服务；插件不在、超时、出错或回了 ``error`` 时是 None（记一条日志）。"""

    capability = optional_capability(context, "companion")
    if capability is None:
        return None
    try:
        result = await asyncio.wait_for(getattr(capability, method)(payload), timeout=timeout)
    except Exception as exc:
        log.info(LogEvent("companion.unavailable", method=method, error=exc))
        return None
    if not isinstance(result, dict) or "error" in result:
        log.info(LogEvent("companion.refused", method=method))
        return None
    return result
