"""验证 Voice 插件的配置、TTS 音频边界、缓存和命令契约。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import urlsplit
from urllib.request import url2pathname

import pytest

from core.bounded_file_cache import FileCacheLimits
from core.bounded_http import BoundedHttpResponse, HttpStatusError
from core.message import PluginRequest
from core.safe_http import MAX_PROXY_URL_CHARS
from plugins.voice import main as voice
from tests.helpers.assertions import logged_events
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
        url           = "https://voice.test/",
        status        = 200,
        body          = body,
        media_type    = media_type,
        charset       = "utf-8" if media_type == "application/json" else None,
        headers       = {"Content-Type": media_type},
        wire_bytes    = len(body),
        decoded_bytes = len(body),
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


def test_settings_reject_malformed_layers_and_missing_key(tmp_path: Path) -> None:
    context = _context(tmp_path)
    for secrets in (None, [], {"plugins": []}, {"plugins": {"voice": []}}):
        context.secrets = secrets
        assert voice._get_settings(context) is None

    context.secrets = {"plugins": {"voice": {"subscription_key": " \n "}}}
    assert voice._get_settings(context) is None


def test_settings_use_safe_defaults_and_validate_proxy(tmp_path: Path) -> None:
    config = {
        "subscription_key": " key ",
        "region"          : "../../evil",
        "voice_name"      : "bad voice",
        "style"           : "bad<style",
        "role"            : 42,
        "proxy"           : "https://proxy.test:8443/",
    }
    settings = voice._get_settings(_context(tmp_path, config))

    assert settings is not None
    assert settings.subscription_key == "key"
    assert settings.region == voice.DEFAULT_REGION
    assert settings.voice_name == voice.DEFAULT_VOICE_NAME
    assert settings.style == voice.DEFAULT_STYLE
    assert settings.role == voice.DEFAULT_ROLE
    assert settings.proxy == "https://proxy.test:8443/"


@pytest.mark.parametrize(
    "proxy",
    [
        123,
        "",
        "ftp://proxy.test",
        "https://",
        "https://proxy.test/path",
        "https://proxy.test?key=value",
        "https://proxy.test/#fragment",
        "https://proxy.test:70000",
        "https://proxy.test\n",
        "x" * (MAX_PROXY_URL_CHARS + 1),
    ],
    ids=[
        "non-string",
        "empty",
        "wrong-scheme",
        "missing-host",
        "path",
        "query",
        "fragment",
        "bad-port",
        "control-char",
        "too-long",
    ],
)
def test_settings_ignore_invalid_proxy(tmp_path: Path, proxy: object) -> None:
    config   = {**VALID_CONFIG, "proxy": proxy}
    settings = voice._get_settings(_context(tmp_path, config))
    assert settings is not None
    assert settings.proxy is None


@pytest.mark.parametrize(
    ("payload", "expected"),
    [(b"ID3audio", True), (b"\xff\xfbaudio", True), (b"<html>", False), (b"", False)],
)
def test_mp3_header_detection(payload: bytes, expected: bool) -> None:
    assert voice._looks_like_mp3(payload) is expected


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
    assert kwargs["limits"] is voice._TTS_BODY_LIMITS
    assert kwargs["mime_policy"] is voice._TTS_MIME
    request_kwargs = kwargs["request_kwargs"]
    assert request_kwargs["proxy"] == "http://127.0.0.1:7890"
    assert request_kwargs["timeout"] is voice._AZURE_API_TIMEOUT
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


def test_cached_audio_handles_read_and_cleanup_failures(tmp_path, monkeypatch, caplog) -> None:
    path = tmp_path / "entry.mp3"
    path.write_bytes(b"invalid")
    cache = SimpleNamespace(get_any=lambda _names: path)
    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "open", MagicMock(side_effect=OSError("unreadable")))
        assert voice._get_cached_audio(cache, path.name) is None
    monkeypatch.setattr(Path, "unlink", MagicMock(side_effect=OSError("locked")))
    assert voice._get_cached_audio(cache, path.name) is None
    assert logged_events(caplog, "cache.corrupt_unlink_failed")


@pytest.mark.asyncio
async def test_tts_uses_cache_filled_while_waiting_for_same_key(
    monkeypatch, tmp_path: Path
) -> None:
    """同一句话并发合成：后到的请求等锁，拿到先到者填好的缓存，不再发第二次请求。"""

    started          = asyncio.Event()
    release          = asyncio.Event()
    calls: list[str] = []

    async def gated_request(_session, _method, _url, **_kwargs):
        calls.append("request")
        started.set()
        await release.wait()
        return _response(b"ID3audio", "audio/mpeg")

    monkeypatch.setattr(voice, "aiohttp_request_bounded", gated_request)
    context = _context(tmp_path)

    first = asyncio.create_task(voice.text_to_speech("singleflight", context))
    await asyncio.wait_for(started.wait(), timeout=5)
    second = asyncio.create_task(voice.text_to_speech("singleflight", context))
    await asyncio.sleep(0.05)
    assert not second.done()
    release.set()

    first_path, second_path = await asyncio.wait_for(asyncio.gather(first, second), timeout=5)

    assert first_path is not None
    assert second_path == first_path
    assert Path(second_path).read_bytes() == b"ID3audio"
    assert calls == ["request"]


@pytest.mark.asyncio
async def test_tts_handles_cache_store_rejection(monkeypatch, tmp_path: Path) -> None:
    _install_response(monkeypatch, _response(b"ID3audio", "audio/mpeg"))
    monkeypatch.setattr(
        voice,
        "_TTS_CACHE_LIMITS",
        FileCacheLimits(max_entries=8, max_bytes=4, ttl_seconds=60),
    )
    assert await voice.text_to_speech("cache rejection", _context(tmp_path)) is None
    assert list((tmp_path / "voice-data" / "audio").glob("*.mp3")) == []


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


@pytest.mark.asyncio
@pytest.mark.parametrize("exception", [HttpStatusError(401), RuntimeError("network failed")])
async def test_tts_handles_transport_failures(
    monkeypatch, tmp_path: Path, exception: Exception
) -> None:
    async def fail(*_args, **_kwargs):
        raise exception

    monkeypatch.setattr(voice, "aiohttp_request_bounded", fail)
    assert await voice.text_to_speech("hello", _context(tmp_path)) is None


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
async def test_handle_reports_overlong_text_before_synthesis(
    monkeypatch,
    tmp_path: Path,
) -> None:
    """用户输入超限属于参数错误，不应伪装成远程语音合成失败。"""
    calls = _install_response(monkeypatch, _response(b"ID3audio", "audio/mpeg"))

    result = await voice.handle(
        PluginRequest(
            command="tts", args="x" * (voice.MAX_TTS_TEXT_LENGTH + 1), event={"user_id": 1}
        ),
        _context(tmp_path),
    )

    assert "文字过长" in str(result)
    assert str(voice.MAX_TTS_TEXT_LENGTH) in str(result)
    assert "语音合成失败" not in str(result)
    assert calls == []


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
async def test_voice_same_key_is_singleflight_and_lock_registry_returns_to_zero(
    monkeypatch, tmp_path
):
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
    assert voice._TTS_LOCKS.active_key_count == 0


@pytest.mark.asyncio
async def test_voice_many_unique_completed_keys_do_not_accumulate(monkeypatch, tmp_path):
    async def fake_request(*_args, **_kwargs):
        return SimpleNamespace(body=b"ID3valid-audio")

    monkeypatch.setattr(voice, "aiohttp_request_bounded", fake_request)
    context = _voice_context(tmp_path)

    results = await asyncio.gather(
        *(voice.text_to_speech(f"text-{index}", context) for index in range(100))
    )

    assert all(result is not None for result in results)
    assert voice._TTS_LOCKS.active_key_count == 0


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
async def test_voice_tts_uses_identity_existing_cap_and_proxy(tmp_path: Path) -> None:
    response = AiohttpResponse(b"ID3audio-data", media_type="audio/mpeg")
    session = QueuedAiohttpSession(response)
    context = _voice_context_probe(tmp_path, session)

    output = await voice.text_to_speech("bounded voice", context)

    assert output is not None
    assert Path(output).read_bytes() == b"ID3audio-data"
    _, _, kwargs = session.requests[0]
    assert kwargs["headers"]["Accept-Encoding"] == "identity"
    assert kwargs["proxy"] == "http://127.0.0.1:7890"
    assert kwargs["timeout"] is voice._AZURE_API_TIMEOUT
    assert voice._TTS_BODY_LIMITS.max_wire_bytes == voice.MAX_AUDIO_BYTES
    assert voice._TTS_BODY_LIMITS.max_decoded_bytes == voice.MAX_AUDIO_BYTES
