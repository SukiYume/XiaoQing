"""通过 Azure Speech 提供有界的文字转语音能力。"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape
from xml.sax.saxutils import quoteattr

import aiohttp

from core.sdk.interfaces import PluginContextProtocol
from core.sdk.message import PluginRequest
from core.sdk.plugin_base import Segments, audio, segments
from core.sdk.public_errors import log_public_error
from core.sdk.router import get_context_command_root
from core.shared.atomic_store import BoundedFileCache, FileCacheLimits
from core.shared.bounded_http import (
    BodyLimits,
    BoundedHttpError,
    HttpStatusError,
    MimePolicy,
    aiohttp_request_bounded,
    validated_proxy_url,
)
from core.shared.lifecycle import AsyncKeyedLockPool
from core.shared.log import LogEvent
from core.shared.text import has_control_characters

log = logging.getLogger(__name__)

DEFAULT_REGION     = "southeastasia"
DEFAULT_VOICE_NAME = "zh-CN-XiaomoNeural"
DEFAULT_STYLE      = "cheerful"
DEFAULT_ROLE       = "Girl"

MAX_TTS_TEXT_LENGTH = 500
MAX_AUDIO_BYTES     = 10 * 1024 * 1024
MAX_CACHE_BYTES     = 256 * 1024 * 1024

_AZURE_API_TIMEOUT = aiohttp.ClientTimeout(total=60, connect=10, sock_read=45)
_KEY_PATTERN          = re.compile(r"[^\x00-\x1f\x7f]{1,512}")
_REGION_PATTERN       = re.compile(r"[a-z0-9-]{1,32}\Z")
_VOICE_NAME_PATTERN   = re.compile(r"[A-Za-z0-9-]{1,128}\Z")
_VOICE_OPTION_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,64}\Z")
_HELP_TEXT            = "🔊 文字转语音\n用法：/语音 <文本>\n别名：/念、/tts\n示例：/语音 你好，我是小青"

_VOICE_SEMAPHORE  = asyncio.Semaphore(2)
_TTS_LOCKS        = AsyncKeyedLockPool()
_TTS_CACHE_LIMITS = FileCacheLimits(
    max_entries=2_048, max_bytes=MAX_CACHE_BYTES, ttl_seconds=7 * 24 * 60 * 60
)
_TTS_BODY_LIMITS = BodyLimits(max_wire_bytes=MAX_AUDIO_BYTES, max_decoded_bytes=MAX_AUDIO_BYTES)
_TTS_MIME = MimePolicy(
    exact=frozenset({"application/octet-stream"}), type_prefixes=frozenset({"audio/"})
)


@dataclass(frozen=True, slots=True)
class _VoiceSettings:
    """经过收窄的 Azure Speech 配置，避免原始 secret 值进入 URL 或 SSML。"""

    subscription_key: str
    region          : str
    voice_name      : str
    style           : str
    role            : str
    proxy           : str | None


# ---------------------------------------------------------------------------
# 配置读取与输入收窄
# ---------------------------------------------------------------------------


def _config_text(value: object, pattern: re.Pattern[str], default: str) -> str:
    """收窄短字符串配置；不符合 ``pattern`` 的值回退到默认值。"""

    text = value.strip() if isinstance(value, str) else ""
    return text if pattern.fullmatch(text) else default


def _get_proxy(config: Mapping[str, object]) -> str | None:
    """只接受结构完整的 HTTP(S) 代理地址。"""

    value = config.get("proxy")
    if not isinstance(value, str) or has_control_characters(value):
        return None
    try:
        return validated_proxy_url(value.strip())
    except ValueError:
        return None


def _get_settings(context: PluginContextProtocol) -> _VoiceSettings | None:
    """构造 TTS 配置；缺少订阅密钥时明确返回 ``None``。"""

    config           = context.get_settings_snapshot().plugin_secrets("voice")
    subscription_key = _config_text(config.get("subscription_key"), _KEY_PATTERN, "")
    if not subscription_key:
        return None
    return _VoiceSettings(
        subscription_key=subscription_key,
        region=_config_text(config.get("region"), _REGION_PATTERN, DEFAULT_REGION),
        voice_name=_config_text(config.get("voice_name"), _VOICE_NAME_PATTERN, DEFAULT_VOICE_NAME),
        style=_config_text(config.get("style"), _VOICE_OPTION_PATTERN, DEFAULT_STYLE),
        role=_config_text(config.get("role"), _VOICE_OPTION_PATTERN, DEFAULT_ROLE),
        proxy=_get_proxy(config),
    )


# ---------------------------------------------------------------------------
# 音频缓存与 Azure TTS 请求
# ---------------------------------------------------------------------------


def _looks_like_mp3(payload: bytes) -> bool:
    """检查常见 ID3 或 MPEG 音频帧头，拒绝 HTML/JSON 等伪音频响应。"""

    return payload.startswith(b"ID3") or (
        len(payload) >= 2 and payload[0] == 0xFF and payload[1] & 0xE0 == 0xE0
    )


async def text_to_speech(text: str, context: PluginContextProtocol) -> str | None:
    """把有限文本转换为本地 MP3；失败时返回 ``None``。"""

    normalized_text = text.strip()
    if not normalized_text or len(normalized_text) > MAX_TTS_TEXT_LENGTH:
        log.warning(LogEvent("tts.text_rejected", text_length=len(normalized_text)))
        return None

    settings = _get_settings(context)
    if settings is None:
        log.warning(LogEvent("config.missing", setting="subscription_key"))
        return None

    try:
        # 正文与全部音色设置都进缓存键，配置切换后不会误命中。
        material = "\0".join(
            (normalized_text, settings.region, settings.voice_name, settings.style, settings.role)
        )
        cache_key   = hashlib.sha256(material.encode("utf-8")).hexdigest()
        filename    = f"tts_{cache_key}.mp3"
        cache       = BoundedFileCache(Path(context.data_dir) / "audio", _TTS_CACHE_LIMITS)
        output_file = await asyncio.to_thread(cache.get_any, (filename,))
        if output_file is not None:
            return str(output_file.resolve())

        # 所有属性和用户正文都经过 XML 转义，配置不能改变 SSML 结构。
        ssml = (
            '<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" '
            'xmlns:mstts="https://www.w3.org/2001/mstts" xml:lang="zh-CN">'
            f"<voice name={quoteattr(settings.voice_name)}>"
            f"<mstts:express-as role={quoteattr(settings.role)} "
            f"style={quoteattr(settings.style)}>"
            f"{xml_escape(normalized_text)}"
            "</mstts:express-as></voice></speak>"
        )
        url     = f"https://{settings.region}.tts.speech.microsoft.com/cognitiveservices/v1"
        headers = {
            "Ocp-Apim-Subscription-Key": settings.subscription_key,
            "X-Microsoft-OutputFormat" : "audio-24khz-96kbitrate-mono-mp3",
            "Content-Type"             : "application/ssml+xml",
            "User-Agent"               : "XiaoQing/1.0",
        }

        async with _TTS_LOCKS.hold(cache_key):
            # 等待同键请求期间，先发请求的协程可能已经填好缓存。
            output_file = await asyncio.to_thread(cache.get_any, (filename,))
            if output_file is not None:
                return str(output_file.resolve())

            request_kwargs: dict[str, Any] = {
                "data"   : ssml.encode("utf-8"),
                "timeout": _AZURE_API_TIMEOUT,
            }
            if settings.proxy is not None:
                request_kwargs["proxy"] = settings.proxy
            async with _VOICE_SEMAPHORE:
                try:
                    response = await aiohttp_request_bounded(
                        context.http_session,
                        "POST",
                        url,
                        limits          = _TTS_BODY_LIMITS,
                        mime_policy     = _TTS_MIME,
                        headers         = headers,
                        request_kwargs  = request_kwargs,
                        accept_encoding = "identity",
                    )
                except HttpStatusError as exc:
                    log.warning(LogEvent("azure.http_error", status=exc.status))
                    return None

            content = response.body
            if not _looks_like_mp3(content):
                log.warning(LogEvent("azure.audio_invalid", bytes=len(content)))
                return None
            output_file, _created = await asyncio.to_thread(cache.put_if_absent, filename, content)
            if output_file is None:
                log.warning(LogEvent("audio.cache_budget_exceeded", bytes=len(content)))
                return None
            log.info(LogEvent("tts.done", bytes=len(content)))
            return str(output_file.resolve())
    except (aiohttp.ClientError, TimeoutError, BoundedHttpError) as exc:
        log.warning(LogEvent("azure.request_failed", error=exc))
        return None
    except Exception as exc:
        log_public_error(context, exc, component="voice.tts")
        return None


# ---------------------------------------------------------------------------
# 聊天命令与插件服务
# ---------------------------------------------------------------------------


async def handle(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    """处理 TTS 命令；命令别名已由插件清单统一解析。"""

    text = request.args.strip()
    text_parts = text.split(maxsplit=1)
    root = get_context_command_root(context, "voice.tts")
    node = root.resolve_child(text_parts[0]) if text_parts and root is not None else None
    if node is not None and node.name == "help":
        if len(text_parts) == 1:
            return segments(_HELP_TEXT)
        return segments("❌ help 子命令不接受额外参数\n用法: /语音 help")
    if not text:
        return segments("请输入要转换的文字，例如：/语音 你好")
    if len(text) > MAX_TTS_TEXT_LENGTH:
        return segments(f"文字过长，请控制在 {MAX_TTS_TEXT_LENGTH} 个字符以内")
    audio_path = await text_to_speech(text, context)
    if audio_path is None:
        return segments("语音合成失败")
    return [audio(audio_path)]


async def convert_text_to_voice(
    payload: dict[str, Any], context: PluginContextProtocol
) -> Segments | None:
    """``voice.synthesize_text`` 服务：把载荷里的 ``text`` 转换为语音消息段。"""

    audio_path = await text_to_speech(payload["text"], context)
    return [audio(audio_path)] if audio_path is not None else None
