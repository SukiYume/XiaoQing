"""xiaoqing_chat 测试共用的上下文、剧本模型、统一记忆、主动开口现场和识图替身。"""

import asyncio
import hashlib
import inspect
import itertools
import json
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from functools import partial
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from core.sdk.address import parse_scope
from core.sdk.ai import AICompletionResult, AIError, AIModelInfo
from core.sdk.interfaces import ForgetOutcome, PluginCapabilities, PluginPrincipal
from plugins.xiaoqing_chat import main as xiaoqing_chat
from plugins.xiaoqing_chat.chat_runtime import HandlerContext
from plugins.xiaoqing_chat.config.config import load_xiaoqing_chat_config
from plugins.xiaoqing_chat.generation_limiter import GenerationLimitExceeded
from plugins.xiaoqing_chat.media.event_media import render_event_media
from plugins.xiaoqing_chat.media_registry import current_media_store
from plugins.xiaoqing_chat.memory.memory import StoredMessage
from plugins.xiaoqing_chat.reply_generator import ReplyDraft, generate_reply_draft
from plugins.xiaoqing_chat.reply_payload import SmalltalkTurn
from plugins.xiaoqing_chat.runtime_state import ChatRuntimeState, bound_state, get_state
from plugins.xiaoqing_chat.turn_generation import ensure_user_message_recorded
from plugins.xiaoqing_memory import main as memory_main
from plugins.xiaoqing_memory.store import MemoryStore
from tests.helpers import group_scope
from tests.helpers.app_test_support import deliver_schedule, schedule_delivery_app
from tests.helpers.assertions import logged_events
from tests.helpers.companion_test_support import CompanionHarness
from tests.helpers.http import PNG_BYTES, image_bytes
from tests.helpers.plugin_manager_test_support import shipped_commands, shipped_manifest
from tests.helpers.settings_snapshot import plugin_test_context, principal_in

_MEMORY_METHODS = tuple(item.callback for item in shipped_manifest("xiaoqing_memory").services)


class MemoryHarness:
    """真的统一记忆：临时目录里的 xiaoqing_memory，和 Core 一样写入调用方与范围。"""

    def __init__(self, root: Path) -> None:
        self.context = plugin_test_context(
            root,
            "xiaoqing_memory",
            data_dir = root / "xiaoqing_memory",
            config   = {"bot_name": "小青", "plugins": {"xiaoqing_memory": {"enabled": True}}},
        )

    @property
    def store(self) -> MemoryStore:
        return memory_main.get_runtime(self.context).store

    def service(self, scope: str, caller: str = "xiaoqing_chat") -> SimpleNamespace:
        context = replace(self.context, caller=caller, principal=principal_in(scope))
        calls = {
            name: partial(getattr(memory_main, name), context=context) for name in _MEMORY_METHODS
        }
        return SimpleNamespace(**calls)


def put_history(state: Any, chat_id: str, messages: list[Any]) -> list[Any]:
    """把消息放进聊天的近期历史（推送给统一记忆的就是这份），返回刚放进去的那几条。"""

    for message in messages:
        state.memory_store.append(
            chat_id,
            role          = message.role,
            name          = message.name,
            user_id       = message.user_id,
            content       = message.content,
            ts            = message.ts,
            source_plugin = message.source_plugin,
        )
    return state.memory_store.get(chat_id)[-len(messages) :] if messages else []


async def self_texts(harness: MemoryHarness, scope: str) -> list[str]:
    """从统一记忆签发给当前会话的服务读取自述。"""
    result = await harness.service(scope).recall({"purpose": "self", "self_limit": 12})
    return [entry["text"] for entry in (*result["self_entries"], *result["stories"])]


def reset_chat_state() -> None:
    """聊天插件的运行时状态和媒体注册表是进程内单例：清掉后下一次用到时重新创建。"""

    get_state.cache_clear()
    current_media_store.cache_clear()


def set_context_principal(
    context, event: dict[str, Any], *, group_role: str = "member", is_bot_admin: bool = False
) -> None:
    group_id          = event.get("group_id")
    context.principal = PluginPrincipal(
        kind         = "user",
        user_id      = event.get("user_id"),
        group_id     = group_id,
        is_bot_admin = is_bot_admin,
        is_private   = group_id in (None, ""),
        group_role   = group_role if group_id not in (None, "") else "unknown",
    )

    async def forget():
        await xiaoqing_chat.forget(context.principal.scope, context)
        return ForgetOutcome()

    context.capabilities = PluginCapabilities(
        is_bot_admin = is_bot_admin,
        ai           = provider_test_ai(),
        scope_forget = forget,
        memory=SimpleNamespace(search=AsyncMock(return_value=None)),
    )
    aliases        = {"deepseek": "deepseek-flash", "glm": "glm-5.2"}
    context.config = {
        **context.config,
        "plugins": {"xiaoqing_chat": {"ai": {"model_aliases": aliases}}},
    }


def provider_test_ai() -> SimpleNamespace:
    models = (
        AIModelInfo("deepseek-flash", "deepseek", "deepseek-chat", ("text",)),
        AIModelInfo("glm-5.2", "zhipu", "glm-5.2", ("text",)),
    )
    return SimpleNamespace(list_models=lambda route, **kwargs: models, complete=AsyncMock())


async def ack_reply_delivery(result, *, delivered: bool = True):
    receipt = getattr(result, "delivery_receipt", None)
    assert receipt is not None
    await receipt.record(delivered)
    return receipt


def chat_context(tmp_path: Path):
    """构造带独立数据目录的聊天上下文。"""
    return plugin_test_context(
        tmp_path,
        "xiaoqing_chat",
        config              = {"bot_name": "小青"},
        secrets             = {"openai_api_key": "test_key"},
        http_session        = AsyncMock(),
        current_user_id     = 12345,
        current_group_id    = 67890,
        get_command_catalog = lambda: tuple(
            spec.catalog for spec in shipped_commands("xiaoqing_chat", xiaoqing_chat.handle)
        ),
        request_id="test-request-123",
    )


@pytest.fixture
async def mock_context(tmp_path):
    context = chat_context(tmp_path)
    try:
        yield context
    finally:
        model = context.capabilities.ai
        await settle_chat_background(
            context, model if isinstance(model, ScriptedChatModel) else None
        )


@pytest.fixture
def sample_group_event(sample_private_event):
    return chat_message_event(
        sample_private_event,
        "/xc 你好",
        message_type = "group",
        group_id     = 67890,
        sender       = {**sample_private_event["sender"], "role": "member", "card": ""},
    )


@dataclass(frozen=True)
class ModelCall:
    """剧本模型收到的一次调用；``kind`` 是它被识别成的调用种类。"""

    kind    : str
    messages: list[dict[str, Any]]
    kwargs  : dict[str, Any]  # 路由之外随请求发出的其余参数（pinned_model、extra_payload 等）

    @property
    def text(self) -> str:
        return "\n".join(str(message.get("content", "")) for message in self.messages)


_ScriptAnswer = str | Sequence[str] | Callable[[ModelCall], "str | Awaitable[str]"]


class ScriptedChatModel:
    """按路由提供测试回答，支持固定文本、依次返回的列表和可等待回调。"""

    def __init__(self, **script: _ScriptAnswer) -> None:
        self._script = dict(script)
        self.calls: list[ModelCall] = []
        self.unscripted: list[ModelCall] = []
        self.models = (AIModelInfo("scripted-chat", "scripted", "scripted-model", ("text",)),)

    def calls_of(self, kind: str) -> list[ModelCall]:
        return [call for call in self.calls if call.kind == kind]

    def list_models(self, route: str, **_kwargs: Any) -> tuple[AIModelInfo, ...]:
        return self.models

    async def complete(
        self, route: str, messages: list[dict[str, Any]], **kwargs: Any
    ) -> AICompletionResult:
        call = ModelCall("reply" if route == "chat" else route, list(messages), dict(kwargs))
        self.calls.append(call)
        text     = await self._answer(call)
        response = {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}
        return AICompletionResult(response, "scripted-chat", "stop")

    async def _answer(self, call: ModelCall) -> str:
        script = self._script.get(call.kind)
        if script is None:
            self.unscripted.append(call)
            return ""
        if callable(script):
            answer = script(call)
            return str(await answer if inspect.isawaitable(answer) else answer)
        if isinstance(script, str):
            return script
        index = len(self.calls_of(call.kind)) - 1
        return script[min(index, len(script) - 1)]


# 一轮对话里除被测行为之外都固定下来的部署配置：不受当前时刻影响（作息、发送延迟）、
# 过了冷却就摆可发素材、不额外起后台模型任务（生活记录、表达学习）。想测的开关由各测试再叠加覆盖。
QUIET_CHAT_CONFIG: dict[str, Any] = {
    "io_persist_debounce_seconds": 0.0,
    "humanize"                   : {"enable_typing_delay": False},
    "expression"                 : {"enable_expression_learning": False},
    "media"                      : {"offer_probability": 1.0},
    "life"                       : {
        "enable_schedule_state"       : False,
        "enable_daily_life"           : False,
        "enable_self_timeline"        : False,
        "enable_open_loops"           : False,
        "enable_private_closing_guard": False,
    },
}
# 群里没人叫她时，是否接话只看掷骰子：概率 1 必接，概率 0 必不接。
GROUP_GATE_OPEN  : dict[str, Any] = {"reply_probability_base": 1.0}
GROUP_GATE_CLOSED: dict[str, Any] = {"reply_probability_base": 0.0}


def scripted_chat_context(context, model: ScriptedChatModel, *config: dict[str, Any]):
    """给当前插件上下文配置剧本模型和本次聊天设置；``config`` 逐个叠在安静设置上，按小节合并。"""
    context.capabilities = PluginCapabilities(ai=model)
    merged: dict[str, Any] = {}
    for layer in (QUIET_CHAT_CONFIG, *config):
        for key, value in layer.items():
            merged[key] = {**merged.get(key, {}), **value} if isinstance(value, dict) else value
    context.config = {**dict(context.config), "plugins": {"xiaoqing_chat": merged}}
    return context


def chat_message_event(event: dict[str, Any], text: str, **overrides: Any) -> dict[str, Any]:
    """基于样例事件造一条 ``text`` 消息：事件时间取现在（它会成为聊天记录里的发言时间）。"""

    return {
        **event,
        "time"       : int(time.time()),
        "message"    : [{"type": "text", "data": {"text": text}}],
        "raw_message": text,
        **overrides,
    }


def history_message(
    content: str, *, ts: float, role: str = "user", local_id: str = ""
) -> StoredMessage:
    return StoredMessage(
        role     = role,
        name     = "小青" if role == "assistant" else "群友",
        content  = content,
        ts       = ts,
        local_id = local_id,
    )


def user_message(text: str, ts: float, *, user_id: int = 7, name: str = "阿梨") -> StoredMessage:
    """聊天记录里的一条用户发言。"""

    return StoredMessage(role="user", name=name, ts=ts, user_id=user_id, content=text)


def bot_message(text: str, ts: float, *, source: str = "xiaoqing_chat") -> StoredMessage:
    """聊天记录里她自己（由 ``source`` 这个插件）说的一句。"""

    return StoredMessage(role="assistant", name="小青", ts=ts, content=text, source_plugin=source)


def bot_replies(chat_id: str) -> list[StoredMessage]:
    """聊天记录里小青说过的话。"""

    return [
        message for message in get_state().memory_store.get(chat_id) if message.role == "assistant"
    ]


async def chat_slot_is_free(chat_id: str, user_id: int) -> bool:
    """同会话的生成名额空着、也没有还没结算的回复在占用。"""

    try:
        async with asyncio.timeout(1):
            async with get_state().generation_limiter.admit(
                chat_id                    = chat_id,
                user_id                    = str(user_id),
                max_global                 = 4,
                max_per_chat               = 1,
                max_per_user               = 4,
                max_calls_per_user_per_day = 200,
                chat_wait_seconds          = 0.0,
            ):
                return True
    except GenerationLimitExceeded:
        return False


async def settle_chat_background(context, model: ScriptedChatModel | None = None) -> None:
    """用插件自己的关闭流程收尾：后台落盘和任务都结束；再检查剧本模型有没有收到没写剧本的调用。"""

    await xiaoqing_chat.shutdown(context)
    if model is not None:
        assert not model.unscripted, f"unscripted model calls: {[c.kind for c in model.unscripted]}"


async def draft_reply(
    context,
    event: dict,
    *,
    text: str,
    forced: bool                   = False,
    session_generation: str | None = None,
) -> ReplyDraft | None:
    """用真实的运行时配置和状态直接起草一条回复（模型调用由 ``context`` 里的剧本模型回答）。"""

    hctx = HandlerContext.from_event(event, context)
    turn = SmalltalkTurn(
        hctx               = hctx,
        event              = event,
        text               = text,
        forced             = forced,
        force_reason       = "",
        mood_text          = "",
        started_at         = time.monotonic(),
        session_generation = session_generation,
        local_id           = await ensure_user_message_recorded(
            text, event, context, hctx.runtime, state=hctx.state
        ),
    )
    return await generate_reply_draft(turn)


# ── 主动开口：定时检查的现场 ───────────────────────────────────────────────
#
# 主动开口从定时任务的处理函数 ``scheduled_proactive`` 进入，走真实的运行时状态、统一记忆、
# 主动素材账本、聊天记录和投递回执；边界上只有剧本模型、网上生活能力和假时钟。

# 2027-01-15 周五 16:00（上海）：在活跃时段内，默认人设卡里这会儿是自由时间。
NOW  = 1_800_000_000.0
HOUR = 3600.0
# 每个现场用不同的数据目录编号，同一个测试里连续起多个现场互不串。
SCENE_IDS = itertools.count()


@dataclass
class Clock:
    now: float = NOW

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(monkeypatch) -> Clock:
    fake = Clock()
    monkeypatch.setattr(time, "time", lambda: fake.now)
    return fake


@pytest.fixture
def no_swallowed_errors(caplog):
    """定时任务的处理函数会吞掉异常只记日志；没有预期中的失败时，不能让异常悄悄把测试变成“没开口”。"""

    yield
    assert not logged_events(caplog, "public_error")


@dataclass
class Run:
    """一次定时检查的结果和现场。"""

    deliveries: list[Any]
    model     : ScriptedChatModel
    state     : ChatRuntimeState
    life      : Any
    context   : Any

    @property
    def delivery(self) -> Any:
        return self.deliveries[0] if self.deliveries else None

    def draft_material(self) -> str:
        """起草时她看到的材料（用户消息）。"""

        return str(self.model.calls_of("reply")[0].messages[1]["content"])


def scene(
    context,
    tmp_path,
    model: ScriptedChatModel,
    *,
    life: Any                               = None,
    memory: Any                             = None,
    companion: CompanionHarness | None      = None,
    groups: tuple[int, ...]                 = (),
    config: dict[str, Any] | None           = None,
    proactive_config: dict[str, Any] | None = None,
) -> ChatRuntimeState:
    """一个全新的现场：运行时状态和数据目录都是新的，模型是剧本模型，主动开口打开。

    ``companion`` 为 None 时没装 xiaoqing_companion。
    """

    reset_chat_state()
    # 和 Core 一样，插件的数据目录在插件运行前就建好
    context.data_dir = tmp_path / f"scene{next(SCENE_IDS)}"
    context.data_dir.mkdir(parents=True)
    scripted_chat_context(
        context, model, {"proactive": {"enabled": True, **(proactive_config or {})}}, config or {}
    )
    context.capabilities = replace(
        context.capabilities,
        memory       = memory,
        life_context = life,
        companion    = companion.service() if companion is not None else None,
    )
    context.default_groups = lambda: list(groups)
    return bound_state(context)


async def proactive_run(
    context,
    tmp_path,
    history: list[StoredMessage],
    *,
    reply: Any                         = None,
    reasoning: Any                     = None,
    scope: str                         = group_scope(42),
    life: Any                          = None,
    harness: MemoryHarness | None      = None,
    companion: CompanionHarness | None = None,
    seed: Any                          = None,
    config: dict[str, Any] | None      = None,
    **proactive_config: Any,
) -> Run:
    """写入指定会话的历史，运行一次主动检查。"""

    model = ScriptedChatModel(reply=reply, reasoning=reasoning)
    harness = harness or MemoryHarness(tmp_path / f"memory{next(SCENE_IDS)}")
    state   = scene(
        context,
        tmp_path,
        model,
        life             = life,
        memory           = harness.service(""),
        companion        = companion,
        groups           = (parse_scope(scope).target_id,) if scope.startswith("g") else (),
        config           = config,
        proactive_config = proactive_config,
    )
    put_history(state, scope, history)
    if seed is not None:
        seed(state)
    deliveries = await xiaoqing_chat.scheduled_proactive(context)
    return Run(deliveries, model, state, life, context)


async def deliver(context, *deliveries, outcome=True, on_send=None):
    """经真实 Core 结算发送回执；测试可在传输等待期间改变会话。"""
    sent = []

    async def send(action, wait_ws_seconds=0.0):
        sent.append(action)
        if on_send is not None:
            await on_send()
        if (receipt := action.receipt) is not None:
            if outcome is True:
                receipt.add_message_id(1000 + len(sent))
            await receipt.record(outcome)
        return outcome

    app       = schedule_delivery_app(xiaoqing_chat, context, send)
    mode      = "reply" if any(d.payload.get("watch_request") for d in deliveries) else "targeted"
    principal = PluginPrincipal(
        kind              = "scheduled_system",
        schedule_delivery = mode,
        delivery_targets  = tuple(d.target for d in deliveries if d.target.kind == "group"),
    )
    await deliver_schedule(app, "xiaoqing_chat", list(deliveries), principal)
    return sent


async def commit(run: Run) -> None:
    """投递确认：经 Core 的确认、发送和结算，之后等后台落盘和抽取收尾。"""

    assert await deliver(run.context, run.delivery), "这条没通过发前确认"
    await settle_chat_background(run.context, run.model)


# 视觉模型调用的边界：识图请求都经这个网关函数发出，测试在这里替换它。
VISION_GATEWAY = "plugins.xiaoqing_chat.media.event_media_analysis.complete_raw"


def serve_media(payload: bytes, content_type: str = "image/png"):
    """公网下载这条边界上的替身：任何图片地址都返回 ``payload``。"""

    return patch(
        "plugins.xiaoqing_chat.media.sources.fetch_public_bytes",
        new=AsyncMock(
            return_value=SimpleNamespace(body=payload, headers={"Content-Type": content_type})
        ),
    )


async def render_event_media_text(event, *, context, runtime) -> str:
    """把生产渲染结果投影成便于断言的标记文本。"""

    rendered = await render_event_media(event, context=context, runtime=runtime)
    return "\n".join(item.marker for item in rendered if item.marker.strip()).strip()


def write_png(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(PNG_BYTES)
    return path


def seed_stickers(context, chat_id: str, *stickers: dict[str, Any]) -> list[str]:
    """在表情库里放几张 ``chat_id`` 这个会话可用的表情，返回各自的哈希。

    每张给 ``name``（画面描述）和 ``tags``，可以再给 ``label`` / ``usage``（从网上生活导入的梗图才有）。
    """

    library_dir = Path(context.data_dir) / "media" / "library"
    library_dir.mkdir(parents=True, exist_ok=True)
    entries = {}
    for index, sticker in enumerate(stickers):
        image = image_bytes("PNG", (index, 20, 30), size=(8, 8))
        media_hash = hashlib.sha256(image).hexdigest()
        path       = library_dir / f"{media_hash}.png"
        path.write_bytes(image)
        entries[media_hash] = {
            "media_hash"       : media_hash,
            "file_path"        : f"media/library/{media_hash}.png",
            "description"      : sticker["name"],
            "emotion_tags"     : sticker["tags"],
            "label"            : sticker.get("label", ""),
            "usage"            : sticker.get("usage", ""),
            "usage_count"      : 0,
            "last_used_ts"     : 0.0,
            "marker"           : f"[表情包：{'，'.join(sticker['tags'])}]",
            "source"           : "auto",
            "perceptual_hash"  : "",
            "file_size"        : len(image),
            "file_mtime_ns"    : path.stat().st_mtime_ns,
            "last_collected_ts": 0.0,
            "seen_count"       : 0,
            "source_chat_ids"  : [chat_id],
            "visibility"       : "chat",
        }
    (library_dir / "index.json").write_text(
        json.dumps({"entries": entries}, ensure_ascii=False), encoding="utf-8"
    )
    return list(entries)


def animated_gif_bytes() -> bytes:
    from PIL import Image

    colors = [(255, 255, 255, 0), (255, 120, 120, 255), (120, 255, 120, 255)]
    first, *others = [Image.new("RGBA", (24, 24), color) for color in colors]
    buffer = BytesIO()
    first.save(
        buffer, format="GIF", save_all=True, append_images=others, duration=80, loop=0, disposal=2
    )
    return buffer.getvalue()


def raw_media_response(content: str) -> AICompletionResult:
    return AICompletionResult(
        {"choices": [{"message": {"content": content}}]}, "vision-test", "stop"
    )


# 识图路由的调用参数：快速超时、不重试，调用方用 ``vision_route`` 逐项覆盖。
_VISION_ROUTE: dict[str, Any] = {
    "models"                : ["vision-test"],
    "timeout_seconds"       : 5,
    "max_retry"             : 0,
    "retry_interval_seconds": 0.1,
    "temperature"           : 0.2,
    "top_p"                 : 0.9,
    "max_tokens"            : 800,
}


def make_media_runtime(vision_route: dict[str, Any] | None = None, **media_overrides):
    """经配置加载入口造出识图路由和媒体设置：``vision_route`` 覆盖识图调用参数，其余关键字覆盖媒体设置。"""

    route = {**_VISION_ROUTE, **(vision_route or {})}
    cfg   = load_xiaoqing_chat_config(
        context_config = {"ai": {"routes": {"vision": route}}},
        plugin_dir     = Path("absent"),
    )
    media_cfg                                = cfg.media
    media_cfg.max_media_per_message          = 3
    media_cfg.max_analyze_bytes              = 1024 * 1024
    media_cfg.enable_emoji_refine_background = False
    media_cfg.enable_meme_cultural_hint      = False
    media_cfg.offer_probability              = 1.0
    for key, value in media_overrides.items():
        setattr(media_cfg, key, value)
    return SimpleNamespace(cfg=cfg)


@pytest.fixture
def media_context(tmp_path: Path):
    names  = ("glm-4.6v-flash", "glm-4.6v", "glm-4v-flash", "glm-4.1v-thinking-flash")
    models = tuple(AIModelInfo(name, "zhipu", name, ("text", "image")) for name in names)
    vision = SimpleNamespace(
        list_models=lambda route, **kwargs: models,
        complete=AsyncMock(side_effect=AIError("test route call not stubbed")),
    )
    context = chat_context(tmp_path)
    context.plugin_dir.mkdir(parents=True)
    context.data_dir.mkdir(parents=True)
    context.capabilities = PluginCapabilities(ai=vision)
    return context
