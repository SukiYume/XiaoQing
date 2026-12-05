"""验证 Voice 插件的配置、TTS 音频边界、缓存和命令契约。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlsplit
from urllib.request import url2pathname

import pytest

from core.bounded_http import BoundedHttpResponse
from core.message import PluginRequest
from plugins.voice import main as voice
from tests.helpers.http import AiohttpResponse, QueuedAiohttpSession
from tests.helpers.settings_snapshot import with_settings_reader

VALID_CONFIG = {
    "subscription_key": "test-key",
    "region"          : "southeastasia",
    "voice_name"      : "zh-CN-XiaomoNeural",
    "style"           : "cheerful",
    "role"            : "Girl",
    "proxy"           : "",
}


def _context(tmp_path: Path, config: object = VALID_CONFIG) -> SimpleNamespace:
    """构造只含 Voice 实际读取字段的测试上下文。"""

    return with_settings_reader(
        SimpleNamespace(
            data_dir     = tmp_path / "voice-data",
            http_session = object(),
            secrets      = {"plugins": {"voice": config}},
        )
    )


def _response(body: bytes, media_type: str) -> BoundedHttpResponse:
    return BoundedHttpResponse(
        url        = "https://voice.test/",
        status     = 200,
        body       = body,
        media_type = media_type,
        charset    = "utf-8" if media_type == "application/json" else None,
        headers    = {"Content-Type": media_type},
        wire_bytes = len(body),
    )


def _install_response(
    monkeypatch: pytest.MonkeyPatch,
    response: BoundedHttpResponse,
) -> list[tuple[object, str, str, dict[str, object]]]:
    calls: list[tuple[object, str, str, dict[str, object]]] = []

    async def fake_request(session, method, url, **kwargs):
        calls.append((session, method, url, kwargs))
        return response

    monkeypatch.setattr(voice, "aiohttp_request_bounded", fake_request)
    return calls


@pytest.mark.asyncio
async def test_tts_builds_escaped_bounded_request(monkeypatch, tmp_path: Path) -> None:
    config  = {**VALID_CONFIG, "proxy": "http://127.0.0.1:7890"}
    context = _context(tmp_path, config)
    calls   = _install_response(monkeypatch, _response(b"ID3audio", "audio/mpeg"))

    output = await voice.text_to_speech("  <你好&  ", context)

    assert output is not None
    assert Path(output).read_bytes() == b"ID3audio"
    session, method, url, kwargs = calls[0]
    assert session is context.http_session
    assert method == "POST"
    assert urlsplit(url).scheme == "https"
    assert urlsplit(url).path == "/cognitiveservices/v1"
    assert kwargs["accept_encoding"] == "identity"
    request_kwargs = kwargs["request_kwargs"]
    assert request_kwargs["proxy"] == "http://127.0.0.1:7890"
    assert b"&lt;\xe4\xbd\xa0\xe5\xa5\xbd&amp;" in request_kwargs["data"]


@pytest.mark.asyncio
async def test_tts_cache_reuses_valid_audio_and_separates_voice_settings(
    monkeypatch,
    tmp_path: Path,
) -> None:
    context = _context(tmp_path, dict(VALID_CONFIG))
    calls   = _install_response(monkeypatch, _response(b"ID3cached", "audio/mpeg"))

    first                                        = await voice.text_to_speech("同一句话", context)
    second                                       = await voice.text_to_speech("同一句话", context)
    context.secrets["plugins"]["voice"]["style"] = "sad"
    third                                        = await voice.text_to_speech("同一句话", context)

    assert first == second
    assert first != third
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_tts_replaces_corrupt_cached_audio(monkeypatch, tmp_path: Path) -> None:
    context = _context(tmp_path)
    calls   = _install_response(monkeypatch, _response(b"ID3fresh", "audio/mpeg"))

    first = await voice.text_to_speech("修复缓存", context)
    assert first is not None
    Path(first).write_bytes(b"<html>")
    second = await voice.text_to_speech("修复缓存", context)

    assert second == first
    assert Path(second).read_bytes() == b"ID3fresh"
    assert len(calls) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    ["", "   ", None, "x" * (voice.MAX_TTS_TEXT_LENGTH + 1)],
    ids=["empty", "whitespace", "non-string", "too-long"],
)
async def test_tts_rejects_invalid_text_before_http(
    monkeypatch,
    tmp_path: Path,
    text: object,
) -> None:
    request = AsyncMock()
    monkeypatch.setattr(voice, "aiohttp_request_bounded", request)

    assert await voice.text_to_speech(text, _context(tmp_path)) is None
    request.assert_not_awaited()


@pytest.mark.asyncio
async def test_tts_rejects_missing_key_and_invalid_audio(monkeypatch, tmp_path: Path) -> None:
    calls = _install_response(monkeypatch, _response(b"not-an-mp3", "audio/mpeg"))

    assert await voice.text_to_speech("hello", _context(tmp_path, {})) is None
    assert await voice.text_to_speech("hello", _context(tmp_path)) is None
    assert len(calls) == 1
    assert list((tmp_path / "voice-data" / "audio").glob("*.mp3")) == []


def _record_file(result: object) -> Path:
    """从命令 / 服务返回的 record 消息段取出音频文件的本地路径。"""

    assert isinstance(result, list)
    assert len(result) == 1
    assert result[0]["type"] == "record"
    return Path(url2pathname(urlsplit(result[0]["data"]["file"]).path))


@pytest.mark.asyncio
async def test_handle_covers_help_empty_success_and_failure(monkeypatch, tmp_path: Path) -> None:
    context = _context(tmp_path)
    event   = {"user_id": 1}
    calls   = _install_response(monkeypatch, _response(b"ID3audio", "audio/mpeg"))

    assert "文字转语音" in str(
        await voice.handle(PluginRequest(command="tts", args="帮助", event=event), context)
    )
    assert "请输入" in str(
        await voice.handle(PluginRequest(command="tts", args="", event=event), context)
    )

    invalid_help = await voice.handle(
        PluginRequest(command="tts", args="help extra", event=event), context
    )
    assert "不接受额外参数" in str(invalid_help)
    assert calls == []

    result = await voice.handle(PluginRequest(command="tts", args=" 你好 ", event=event), context)
    audio = _record_file(result)
    assert audio.parent == (tmp_path / "voice-data" / "audio").resolve()
    assert audio.read_bytes() == b"ID3audio"
    assert len(calls) == 1
    assert "你好".encode() in calls[0][3]["request_kwargs"]["data"]

    _install_response(monkeypatch, _response(b"<html>", "audio/mpeg"))
    assert "语音合成失败" in str(
        await voice.handle(PluginRequest(command="tts", args="失败", event=event), context)
    )


@pytest.mark.asyncio
async def test_service_callback_builds_record_or_returns_none(monkeypatch, tmp_path: Path) -> None:
    context = _context(tmp_path)
    _install_response(monkeypatch, _response(b"ID3audio", "audio/mpeg"))

    assert _record_file(await voice.convert_text_to_voice("hello", context)).read_bytes() == (
        b"ID3audio"
    )

    _install_response(monkeypatch, _response(b"<html>", "audio/mpeg"))
    assert await voice.convert_text_to_voice("another", context) is None


def _voice_context(tmp_path: Path) -> SimpleNamespace:
    return with_settings_reader(
        SimpleNamespace(
            data_dir     = tmp_path / "voice-data",
            http_session = object(),
            secrets      = {
                "plugins": {
                    "voice": {
                        "subscription_key": "secret",
                        "region"          : "southeastasia",
                        "voice_name"      : "zh-CN-XiaomoNeural",
                        "style"           : "cheerful",
                        "role"            : "Girl",
                    }
                }
            },
        )
    )


@pytest.mark.asyncio
async def test_concurrent_synthesis_charges_one_external_request(monkeypatch, tmp_path):
    calls = 0

    async def fake_request(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.01)
        return SimpleNamespace(body=b"ID3valid-audio")

    monkeypatch.setattr(voice, "aiohttp_request_bounded", fake_request)
    context = _voice_context(tmp_path)

    results = await asyncio.gather(*(voice.text_to_speech("same text", context) for _ in range(20)))

    assert calls == 1
    assert len(set(results)) == 1
    assert results[0] is not None


def _voice_context_probe(tmp_path: Path, session: QueuedAiohttpSession) -> SimpleNamespace:
    return with_settings_reader(
        SimpleNamespace(
            secrets={
                "plugins": {
                    "voice": {
                        "subscription_key": "secret",
                        "region"          : "eastasia",
                        "voice_name"      : "zh-CN-XiaomoNeural",
                        "style"           : "cheerful",
                        "role"            : "Girl",
                        "proxy"           : "http://127.0.0.1:7890",
                    }
                }
            },
            data_dir     = tmp_path,
            http_session = session,
        )
    )


@pytest.mark.asyncio
async def test_synthesis_uses_configured_proxy_and_saves_mp3(tmp_path: Path) -> None:
    response = AiohttpResponse(b"ID3audio-data", media_type="audio/mpeg")
    session = QueuedAiohttpSession(response)
    context = _voice_context_probe(tmp_path, session)

    output = await voice.text_to_speech("bounded voice", context)

    assert output is not None
    assert Path(output).read_bytes() == b"ID3audio-data"
    _, _, kwargs = session.requests[0]
    assert kwargs["headers"]["Accept-Encoding"] == "identity"
    assert kwargs["proxy"] == "http://127.0.0.1:7890"
