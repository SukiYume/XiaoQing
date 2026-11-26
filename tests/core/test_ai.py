# 验证统一 AI 服务的配置路由、模型调用与失败边界。
from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import aiohttp
import pytest
from PIL import Image

from core.ai import (
    AIConfigError,
    AIRequestError,
    complete_configured_route,
    declare_route_defaults,
    first_json_object,
    list_configured_models,
    resolve_route_config,
    transcribe_configured_route,
)
from core.ai_images import image_message_adapter
from core.capabilities import AIService


class _Body:
    def __init__(self, body: bytes) -> None:
        self.body = body

    async def iter_chunked(self, size: int) -> AsyncIterator[bytes]:
        for offset in range(0, len(self.body), max(1, size)):
            yield self.body[offset : offset + size]


class _Response:
    def __init__(self, status: int, payload: dict[str, Any] | None = None) -> None:
        body         = json.dumps(payload or {}).encode("utf-8")
        self.status  = status
        self.url     = ""
        self.headers = {
            "Content-Type"  : "application/json",
            "Content-Length": str(len(body)),
        }
        self.content_length = len(body)
        self.content        = _Body(body)
        self.closed         = False

    async def __aenter__(self) -> _Response:
        return self

    async def __aexit__(self, *_args: Any) -> None:
        self.closed = True

    def close(self) -> None:
        self.closed = True


class _Session:
    closed = False

    def __init__(self, *responses: _Response) -> None:
        self.responses                                    = list(responses)
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def request(self, method: str, url: str, **kwargs: Any) -> _Response:
        self.calls.append((method, url, kwargs))
        response     = self.responses.pop(0)
        response.url = url
        return response


def _completion(content: str = "ok", *, model: str = "remote-model") -> dict[str, Any]:
    return {
        "model"  : model,
        "choices": [
            {
                "message"      : {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("transcript", ["望远镜拍到了木星。", ""])
async def test_audio_route_uses_fresh_multipart_on_retry(transcript):
    config, secrets = _settings()
    config["ai"]["models"]["primary-text"]["modalities"] = ["audio"]
    config["plugins"]["demo"]["ai"]["routes"]["chat"].update(
        models                 = ["primary-text"],
        max_retry              = 1,
        retry_interval_seconds = 0,
    )
    session = _Session(_Response(503), _Response(200, {"text": transcript}))
    result  = await transcribe_configured_route(
        session      = session,
        config       = config,
        secrets      = secrets,
        plugin_name  = "demo",
        route_name   = "chat",
        audio        = b"audio bytes",
        audio_format = "mp3",
    )
    assert result == transcript
    assert len(session.calls) == 2
    forms = []
    for method, url, kwargs in session.calls:
        assert method == "POST" and url == "https://primary.example/v1/audio/transcriptions"
        assert "json" not in kwargs and "Content-Type" not in kwargs["headers"]
        assert kwargs["proxy"] == "http://proxy.example:8080"
        fields = {field[0]["name"]: field[2] for field in kwargs["data"]._fields}
        assert fields == {"model": "primary-model", "file": b"audio bytes"}
        forms.append(kwargs["data"])
    assert forms[0] is not forms[1]


@pytest.mark.asyncio
async def test_audio_route_validates_format_modalities_and_json_contract():
    config, secrets = _settings()

    async def call(audio=b"audio", audio_format="mp3", session=None):
        return await transcribe_configured_route(
            session      = session,
            config       = config,
            secrets      = secrets,
            plugin_name  = "demo",
            route_name   = "chat",
            audio        = audio,
            audio_format = audio_format,
        )

    for audio, audio_format in [(b"", "mp3"), (b"audio", "../../x"), ("audio", "mp3")]:
        with pytest.raises(AIConfigError):
            await call(audio, audio_format)
    with pytest.raises(AIConfigError):
        await call()
    config["ai"]["models"]["primary-text"]["modalities"] = ["audio"]
    config["plugins"]["demo"]["ai"]["routes"]["chat"].update(models=["primary-text"], max_retry=0)
    with pytest.raises(AIRequestError, match="invalid_response"):
        await call(session=_Session(_Response(200, {"text": 42})))


def _settings() -> tuple[dict[str, Any], dict[str, Any]]:
    config = {
        "ai": {
            "providers": {
                "primary": {
                    "api_base"     : "https://primary.example/v1",
                    "endpoint_path": "/chat/completions",
                    "proxy"        : "http://proxy.example:8080",
                },
                "backup": {
                    "api_base"     : "https://backup.example/api",
                    "endpoint_path": "/chat/completions",
                },
            },
            "models": {
                "primary-text": {
                    "provider"        : "primary",
                    "model"           : "primary-model",
                    "modalities"      : ["text"],
                    "request_defaults": {
                        "thinking": {"type": "disabled"},
                    },
                },
                "backup-text": {
                    "provider"  : "backup",
                    "model"     : "backup-model",
                    "modalities": ["text"],
                },
                "backup-vision": {
                    "provider"  : "backup",
                    "model"     : "vision-model",
                    "modalities": ["text", "image"],
                },
            },
        },
        "plugins": {
            "demo": {
                "ai": {
                    "routes": {
                        "chat": {
                            "models"                : ["primary-text", "backup-text"],
                            "temperature"           : 0.4,
                            "max_tokens"            : 128,
                            "timeout_seconds"       : 5,
                            "total_timeout_seconds" : 15,
                            "max_retry"             : 0,
                            "retry_interval_seconds": 0,
                            "request_defaults"      : {
                                "response_format": {"type": "json_object"},
                            },
                        },
                        "vision": {
                            "models"   : ["backup-vision"],
                            "max_retry": 0,
                        },
                    }
                }
            }
        },
    }
    secrets = {
        "ai": {
            "providers": {
                "primary": {"api_key": "<PRIMARY_API_KEY>"},
                "backup" : {"api_key": "<BACKUP_API_KEY>"},
            }
        }
    }
    return config, secrets


def test_ai_model_listing_preserves_order_without_exposing_credentials() -> None:
    config, secrets = _settings()

    models = list_configured_models(
        config      = config,
        secrets     = secrets,
        plugin_name = "demo",
        route_name  = "chat",
    )

    assert [model.name for model in models] == ["primary-text", "backup-text"]
    assert [model.provider for model in models] == ["primary", "backup"]
    assert all(not hasattr(model, "api_key") for model in models)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["direct", "fallback", "cached", "vision_unavailable"])
async def test_image_input_follows_the_selected_model_capability(tmp_path, mode) -> None:
    config, secrets = _settings()
    config["ai"]["models"]["primary-text"]["modalities"].append("image")
    routes    = config["plugins"]["demo"]["ai"]["routes"]
    responses = [_Response(200, _completion())] if mode == "direct" else [_Response(429)]
    if mode == "fallback":
        responses.append(_Response(200, _completion("第一行写着蓝色雨伞")))
    if mode == "vision_unavailable":
        routes.pop("vision")
    if mode != "direct":
        responses.append(_Response(200, _completion()))
    session = _Session(*responses)

    async def complete(**kwargs):
        return await complete_configured_route(
            session=session, config=config, secrets=secrets, plugin_name="demo", **kwargs
        )

    path = tmp_path / "photo.png"
    Image.new("RGB", (2, 2), "blue").save(path)
    ai      = AIService(complete, lambda **_: (), complete)
    content = "请读这张图"
    if mode == "cached":
        content += "\n[图片：第一行写着蓝色雨伞]"
    anchor   = {"role": "user", "content": content}
    messages = [{"role": "system", "content": "test"}, anchor]
    adapter  = await image_message_adapter(
        ai, [path], anchor, description_available=mode == "cached"
    )
    assert adapter is not None

    result = await ai.complete("chat", messages, adapt_messages=adapter)
    assert anchor["content"] == content
    payloads = [args["json"] for _, _, args in session.calls]
    assert payloads[0]["messages"][1]["content"][1]["image_url"]["url"].startswith(
        "data:image/png;base64,"
    )
    if mode == "direct":
        assert result.profile == "primary-text"
        assert len(payloads) == 1
        return

    assert result.profile == "backup-text"
    backup_content = payloads[-1]["messages"][1]["content"]
    assert isinstance(backup_content, str)
    assert "base64" not in backup_content
    if mode == "fallback":
        assert [p["model"] for p in payloads] == ["primary-model", "vision-model", "backup-model"]
        assert "第一行写着蓝色雨伞" in backup_content
        assert (await adapter(messages, ("text",)))[1]["content"] == backup_content
        assert len(session.calls) == 3
    else:
        assert len(payloads) == 2
        assert backup_content == content


@pytest.mark.asyncio
async def test_provider_names_the_output_budget_field() -> None:
    """有的接口只认 max_completion_tokens：在供应商上写一次，路由照常用 max_tokens。"""

    config, secrets = _settings()
    config["ai"]["providers"]["primary"]["max_tokens_field"] = "max_completion_tokens"
    config["ai"]["models"]["primary-text"]["request_defaults"] = {"reasoning_effort": "none"}
    session = _Session(_Response(200, _completion()))
    await complete_configured_route(
        session     = session,
        config      = config,
        secrets     = secrets,
        plugin_name = "demo",
        route_name  = "chat",
        messages    = [{"role": "user", "content": "hello"}],
        max_tokens  = 512,
        top_p       = 0.9,
    )
    payload = session.calls[0][2]["json"]
    assert payload["max_completion_tokens"] == 512
    assert "max_tokens" not in payload
    assert payload["reasoning_effort"] == "none"
    assert payload["temperature"] == 0.4
    assert payload["top_p"] == 0.9

    config["ai"]["providers"]["primary"]["max_tokens_field"] = "tokens"
    with pytest.raises(AIConfigError, match="max_tokens_field"):
        list_configured_models(
            config=config, secrets=secrets, plugin_name="demo", route_name="chat"
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("budget", [None, 512])
async def test_fixed_sampling_model_omits_sampling_parameters(budget) -> None:
    config, secrets = _settings()
    config["ai"]["providers"]["primary"]["max_tokens_field"] = "max_completion_tokens"
    config["ai"]["models"]["primary-text"]["fixed_sampling"] = True
    session = _Session(_Response(200, _completion()))
    await complete_configured_route(
        session     = session,
        config      = config,
        secrets     = secrets,
        plugin_name = "demo",
        route_name  = "chat",
        messages    = [{"role": "user", "content": "hello"}],
        max_tokens  = budget,
        top_p       = 0.9,
    )
    payload = session.calls[0][2]["json"]
    assert payload["max_completion_tokens"] == (128 if budget is None else budget)
    assert "max_tokens" not in payload
    assert "temperature" not in payload
    assert "top_p" not in payload


@pytest.mark.parametrize(
    "route",
    ["primary-text", ["primary-text", "backup-text"], {"models": "primary-text"}],
)
def test_route_may_be_written_as_just_its_models(route) -> None:
    config, secrets = _settings()
    config["plugins"]["demo"]["ai"]["routes"]["chat"] = route
    models                                            = list_configured_models(
        config=config, secrets=secrets, plugin_name="demo", route_name="chat"
    )
    expected = [route] if isinstance(route, str) else route
    expected = [expected["models"]] if isinstance(expected, dict) else expected
    assert [model.name for model in models] == expected
    # 只写模型时，调用参数取 Core 默认值。
    resolved = resolve_route_config(config, "demo", "chat")
    assert (resolved.timeout_seconds, resolved.total_timeout_seconds, resolved.max_retry) == (
        30.0,
        60.0,
        1,
    )
    assert resolved.temperature is None and resolved.max_tokens is None


def test_plugin_declared_defaults_fill_what_the_config_leaves_out() -> None:
    config, _secrets = _settings()
    routes         = config["plugins"]["demo"]["ai"]["routes"]
    routes["chat"] = ["primary-text"]
    declare_route_defaults(
        "demo",
        {"chat": {"temperature": 0.8, "max_tokens": 768, "timeout_seconds": 15, "max_retry": 2}},
    )
    try:
        declared = resolve_route_config(config, "demo", "chat")
        assert (declared.temperature, declared.max_tokens) == (0.8, 768)
        assert (declared.timeout_seconds, declared.total_timeout_seconds) == (15.0, 60.0)
        assert declared.max_retry == 2
        # 主配置里写明的优先；没写的仍取插件声明的。
        routes["chat"] = {"models": ["primary-text"], "temperature": 0.2}
        explicit       = resolve_route_config(config, "demo", "chat")
        assert (explicit.temperature, explicit.max_tokens) == (0.2, 768)
        # 别的插件、别的 route 不受影响。
        routes["other"] = ["primary-text"]
        assert resolve_route_config(config, "demo", "other").temperature is None
        # 用哪些模型只能在主配置里定。
        with pytest.raises(AIConfigError, match="unsupported keys: models"):
            declare_route_defaults("demo", {"chat": {"models": ["primary-text"]}})
        assert resolve_route_config(config, "demo", "chat").max_tokens == 768
    finally:
        declare_route_defaults("demo", {})


@pytest.mark.asyncio
async def test_ai_route_uses_first_model_and_merges_explicit_request_layers() -> None:
    config, secrets = _settings()
    session = _Session(_Response(200, _completion()))

    result = await complete_configured_route(
        session       = session,
        config        = config,
        secrets       = secrets,
        plugin_name   = "demo",
        route_name    = "chat",
        messages      = [{"role": "user", "content": "hello"}],
        top_p         = 0.9,
        extra_payload = {"seed": 7},
    )

    assert result.content == "ok"
    assert result.profile == "primary-text"
    assert result.provider == "primary"
    assert result.attempts == 1
    method, url, kwargs = session.calls[0]
    assert (method, url) == (
        "POST",
        "https://primary.example/v1/chat/completions",
    )
    assert kwargs["proxy"] == "http://proxy.example:8080"
    assert kwargs["headers"]["Authorization"] == "Bearer <PRIMARY_API_KEY>"
    assert kwargs["json"] == {
        "model"          : "primary-model",
        "messages"       : [{"role": "user", "content": "hello"}],
        "stream"         : False,
        "thinking"       : {"type": "disabled"},
        "response_format": {"type": "json_object"},
        "temperature"    : 0.4,
        "top_p"          : 0.9,
        "max_tokens"     : 128,
        "seed"           : 7,
    }


@pytest.mark.asyncio
async def test_ai_route_falls_back_in_order_after_rate_limit() -> None:
    config, secrets = _settings()
    session = _Session(
        _Response(429),
        _Response(200, _completion("backup", model="backup-model")),
    )

    result = await complete_configured_route(
        session     = session,
        config      = config,
        secrets     = secrets,
        plugin_name = "demo",
        route_name  = "chat",
        messages    = [{"role": "user", "content": "hello"}],
    )

    assert result.content == "backup"
    assert result.profile == "backup-text"
    assert result.attempts == 2
    assert [call[1] for call in session.calls] == [
        "https://primary.example/v1/chat/completions",
        "https://backup.example/api/chat/completions",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "message",
    [
        {"role": "assistant", "content": [{}]},
        {"role": "assistant", "content": [{"text": ""}]},
        {"role": "assistant", "content": [{"text": "   "}]},
        {"role": "assistant", "content": [None]},
        {"role": "assistant", "content": None, "tool_calls": [{}]},
    ],
)
async def test_ai_route_treats_structurally_nonempty_but_semantically_empty_parts_as_empty(
    message: dict[str, Any],
) -> None:
    config, secrets = _settings()
    empty_completion = {
        "choices": [
            {
                "message"      : message,
                "finish_reason": "stop",
            }
        ]
    }
    session = _Session(
        _Response(200, empty_completion),
        _Response(200, _completion("backup")),
    )

    result = await complete_configured_route(
        session     = session,
        config      = config,
        secrets     = secrets,
        plugin_name = "demo",
        route_name  = "chat",
        messages    = [{"role": "user", "content": "hello"}],
    )

    assert result.content == "backup"
    assert result.profile == "backup-text"
    assert len(session.calls) == 2


@pytest.mark.asyncio
async def test_ai_route_accepts_text_from_structured_content_parts() -> None:
    config, secrets = _settings()
    session = _Session(
        _Response(
            200,
            {
                "choices": [
                    {
                        "message": {
                            "role"   : "assistant",
                            "content": [{"type": "text", "text": "first"}, {"text": "second"}],
                        },
                        "finish_reason": "stop",
                    }
                ]
            },
        )
    )

    result = await complete_configured_route(
        session     = session,
        config      = config,
        secrets     = secrets,
        plugin_name = "demo",
        route_name  = "chat",
        messages    = [{"role": "user", "content": "hello"}],
    )

    assert result.content == "first\nsecond"


@pytest.mark.asyncio
async def test_ai_route_retries_a_model_before_using_the_next_profile() -> None:
    config, secrets = _settings()
    config["plugins"]["demo"]["ai"]["routes"]["chat"]["max_retry"] = 1
    session                                                        = _Session(
        _Response(500),
        _Response(500),
        _Response(200, _completion("backup")),
    )

    result = await complete_configured_route(
        session     = session,
        config      = config,
        secrets     = secrets,
        plugin_name = "demo",
        route_name  = "chat",
        messages    = [{"role": "user", "content": "hello"}],
    )

    assert result.profile == "backup-text"
    assert result.attempts == 3
    assert [call[1] for call in session.calls] == [
        "https://primary.example/v1/chat/completions",
        "https://primary.example/v1/chat/completions",
        "https://backup.example/api/chat/completions",
    ]


@pytest.mark.asyncio
async def test_ai_route_does_not_hide_authentication_failure_with_fallback() -> None:
    config, secrets = _settings()
    session = _Session(
        _Response(401),
        _Response(200, _completion("must-not-run")),
    )

    with pytest.raises(AIRequestError, match="ai_authentication") as captured:
        await complete_configured_route(
            session     = session,
            config      = config,
            secrets     = secrets,
            plugin_name = "demo",
            route_name  = "chat",
            messages    = [{"role": "user", "content": "hello"}],
        )

    assert captured.value.status == 401
    assert len(session.calls) == 1


@pytest.mark.asyncio
async def test_ai_pinned_model_is_strict_and_skips_other_profiles() -> None:
    config, secrets = _settings()
    session = _Session(_Response(200, _completion("pinned")))

    result = await complete_configured_route(
        session      = session,
        config       = config,
        secrets      = secrets,
        plugin_name  = "demo",
        route_name   = "chat",
        pinned_model = "backup-text",
        messages     = [{"role": "user", "content": "hello"}],
    )

    assert result.content == "pinned"
    assert result.profile == "backup-text"
    assert session.calls[0][1] == "https://backup.example/api/chat/completions"


@pytest.mark.asyncio
async def test_ai_route_rejects_modality_mismatch_before_network() -> None:
    config, secrets = _settings()
    session = _Session()

    with pytest.raises(AIConfigError, match="does not support"):
        await complete_configured_route(
            session             = session,
            config              = config,
            secrets             = secrets,
            plugin_name         = "demo",
            route_name          = "chat",
            required_modalities = ("text", "image"),
            messages            = [{"role": "user", "content": "image"}],
        )

    assert session.calls == []


def test_ai_route_requires_valid_references_and_provider_credentials() -> None:
    config, secrets = _settings()
    config["plugins"]["demo"]["ai"]["routes"]["chat"]["models"] = ["missing"]

    with pytest.raises(AIConfigError, match="config.ai.models.missing"):
        list_configured_models(
            config      = config,
            secrets     = secrets,
            plugin_name = "demo",
            route_name  = "chat",
        )

    config, secrets = _settings()
    del secrets["ai"]["providers"]["primary"]["api_key"]
    models = list_configured_models(
        config=config, secrets=secrets, plugin_name="demo", route_name="chat"
    )
    assert [model.name for model in models] == ["backup-text"]


def test_ai_route_rejects_reserved_payload_overrides() -> None:
    config, secrets = _settings()
    config["ai"]["models"]["primary-text"]["request_defaults"] = {"model": "injected"}

    with pytest.raises(AIConfigError, match="reserved"):
        list_configured_models(
            config      = config,
            secrets     = secrets,
            plugin_name = "demo",
            route_name  = "chat",
        )

    config, secrets = _settings()
    config["plugins"]["demo"]["ai"]["routes"]["chat"]["request_defaults"] = {"temperature": 1.9}
    with pytest.raises(AIConfigError, match="reserved"):
        list_configured_models(
            config      = config,
            secrets     = secrets,
            plugin_name = "demo",
            route_name  = "chat",
        )


@pytest.mark.asyncio
async def test_ai_request_rejects_reserved_extra_payload_before_network() -> None:
    config, secrets = _settings()
    session = _Session()

    with pytest.raises(AIConfigError, match="reserved"):
        await complete_configured_route(
            session       = session,
            config        = config,
            secrets       = secrets,
            plugin_name   = "demo",
            route_name    = "chat",
            messages      = [{"role": "user", "content": "hello"}],
            extra_payload = {"model": "must-not-override"},
        )

    assert session.calls == []


@pytest.mark.asyncio
async def test_ai_route_total_timeout_bounds_response_reading() -> None:
    class _SlowBody(_Body):
        async def iter_chunked(self, size: int) -> AsyncIterator[bytes]:
            await asyncio.sleep(1)
            async for chunk in super().iter_chunked(size):
                yield chunk

    config, secrets = _settings()
    config["plugins"]["demo"]["ai"]["routes"]["chat"]["total_timeout_seconds"] = 0.1
    response = _Response(200, _completion())
    response.content = _SlowBody(response.content.body)
    session = _Session(response)

    with pytest.raises(AIRequestError, match="ai_route_timeout"):
        await complete_configured_route(
            session     = session,
            config      = config,
            secrets     = secrets,
            plugin_name = "demo",
            route_name  = "chat",
            messages    = [{"role": "user", "content": "hello"}],
        )

    assert len(session.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["provider", "key", "empty", "whitespace"])
@pytest.mark.parametrize("provider", ["primary", "backup"])
async def test_ai_skips_missing_credentials_before_requests(provider: str, missing: str) -> None:
    config, secrets = _settings()
    providers = secrets["ai"]["providers"]
    if missing == "provider":
        del providers[provider]
    elif missing == "key":
        providers[provider] = {}
    else:
        providers[provider]["api_key"] = "" if missing == "empty" else "   "
    expected = "backup" if provider == "primary" else "primary"
    models   = list_configured_models(
        config=config, secrets=secrets, plugin_name="demo", route_name="chat"
    )
    assert [model.provider for model in models] == [expected]
    session = _Session(_Response(200, _completion()))
    result  = await complete_configured_route(
        session     = session,
        config      = config,
        secrets     = secrets,
        plugin_name = "demo",
        route_name  = "chat",
        messages    = [{"role": "user", "content": "hi"}],
    )
    assert result.provider == expected
    assert len(session.calls) == 1
    assert f"{expected}.example" in session.calls[0][1]


@pytest.mark.asyncio
async def test_ai_missing_pinned_key_and_empty_chain_fail_before_network() -> None:
    config, secrets = _settings()
    secrets["ai"]["providers"]["primary"]["api_key"] = ""
    session                                          = _Session()
    with pytest.raises(AIConfigError, match="pinned model.*missing API key"):
        await complete_configured_route(
            session      = session,
            config       = config,
            secrets      = secrets,
            plugin_name  = "demo",
            route_name   = "chat",
            pinned_model = "primary-text",
            messages     = [{"role": "user", "content": "hi"}],
        )
    with pytest.raises(AIConfigError, match="no models with an API key"):
        await complete_configured_route(
            session     = session,
            config      = config,
            secrets     = {},
            plugin_name = "demo",
            route_name  = "chat",
            messages    = [{"role": "user", "content": "hi"}],
        )
    assert session.calls == []


@pytest.mark.parametrize("broken", ["key_type", "url", "model_defaults"])
def test_ai_missing_key_preserves_structural_validation(broken: str) -> None:
    config, secrets = _settings()
    secrets["ai"]["providers"]["primary"]["api_key"] = ""
    if broken == "key_type":
        secrets["ai"]["providers"]["primary"]["api_key"] = 123
    elif broken == "url":
        config["ai"]["providers"]["primary"]["api_base"] = "invalid-url"
    else:
        config["ai"]["models"]["primary-text"]["request_defaults"] = {"model": "other"}
    with pytest.raises(AIConfigError):
        list_configured_models(
            config=config, secrets=secrets, plugin_name="demo", route_name="chat"
        )


@pytest.mark.asyncio
async def test_ai_route_settings_reach_payload_and_log_without_credentials(caplog) -> None:
    config, secrets = _settings()
    route = config["plugins"]["demo"]["ai"]["routes"]["chat"]
    route.update(
        temperature            = 0.23,
        top_p                  = 0.67,
        max_tokens             = 1456,
        timeout_seconds        = 9,
        total_timeout_seconds  = 25,
        max_retry              = 2,
        retry_interval_seconds = 0.75,
    )
    session = _Session(_Response(200, _completion()))
    with caplog.at_level("DEBUG", logger="core.ai"):
        await complete_configured_route(
            session     = session,
            config      = config,
            secrets     = secrets,
            plugin_name = "demo",
            route_name  = "chat",
            messages    = [{"role": "user", "content": "private message"}],
        )
    request = session.calls[0][2]
    assert request["json"]["temperature"] == 0.23
    assert request["json"]["top_p"] == 0.67
    assert request["json"]["max_tokens"] == 1456
    assert request["timeout"].total == 9
    assert "max_retry=2" in caplog.text
    assert "<PRIMARY_API_KEY>" not in caplog.text
    assert "private message" not in caplog.text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('{"action": "task"}', {"action": "task"}),
        ('  \n{"a": 1}\n ', {"a": 1}),
        ('```json\n{"a": 1}\n```', {"a": 1}),
        ('```JSON {"a": 1} ```', {"a": 1}),
        ('```\n{"a": 1}\n```', {"a": 1}),
        ('{"a": 1}\n```', {"a": 1}),
        ('好的，结果如下：{"a": {"b": 2}} 以上。', {"a": {"b": 2}}),
        ('先看 {不是 JSON} 再看 {"a": 1}', {"a": 1}),
        ('{"a": 1} {"b": 2}', {"a": 1}),
        ('{"s": "含 } 和 { 的字符串"}', {"s": "含 } 和 { 的字符串"}),
        ('[{"a": 1}]', {"a": 1}),
        ("{}", {}),
        # 说明文字里先出现了一个对象，答案在围栏块里：取围栏块里的。
        ('像 {"example": 0} 这样。\n```json\n{"a": 1}\n```', {"a": 1}),
        # 围栏块里没有对象时，回到全文里找。
        ('```\n没有对象\n```\n{"a": 1}', {"a": 1}),
    ],
)
def test_first_json_object_extracts_the_first_object(text: str, expected: dict[str, Any]) -> None:
    assert first_json_object(text) == expected


@pytest.mark.parametrize(
    "text", ["", "   ", "没有对象", "[1, 2]", '"字符串"', '{"a": 1', "{不是对象"]
)
def test_first_json_object_returns_none_without_an_object(text: str) -> None:
    assert first_json_object(text) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("max_retry", [0, 1, 2])
async def test_ai_route_retries_transport_errors_exactly_max_retry_times(
    monkeypatch: pytest.MonkeyPatch, max_retry: int
) -> None:
    attempts = 0

    async def fail_request(*_args, **_kwargs):
        nonlocal attempts
        attempts += 1
        raise aiohttp.ClientConnectionError("offline")

    async def no_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(
        "core.ai.aiohttp_request_bounded",
        fail_request,
    )
    monkeypatch.setattr("core.ai.asyncio.sleep", no_sleep)

    config = {
        "ai": {
            "providers": {
                "test": {
                    "api_base"     : "https://example.com",
                    "endpoint_path": "/chat/completions",
                }
            },
            "models": {
                "test-model": {
                    "provider"  : "test",
                    "model"     : "model",
                    "modalities": ["text"],
                }
            },
        },
        "plugins": {
            "demo": {
                "ai": {
                    "routes": {
                        "chat": {
                            "models"                : ["test-model"],
                            "max_retry"             : max_retry,
                            "retry_interval_seconds": 0.0,
                        }
                    }
                }
            }
        },
    }
    with pytest.raises(AIRequestError, match="ai_transport"):
        await complete_configured_route(
            session     = object(),
            config      = config,
            secrets     = {"ai": {"providers": {"test": {"api_key": "key"}}}},
            plugin_name = "demo",
            route_name  = "chat",
            messages    = [{"role": "user", "content": "hello"}],
        )

    assert attempts == 1 + max_retry


def test_image_payloads_are_scaled_down_and_capped(tmp_path) -> None:
    """大图缩到 2048 像素内再编码，执行循环每次重发的载荷有上限；小图原样保留。"""

    import base64
    import io

    from core.ai_images import MAX_IMAGE_EDGE, _load_images, image_data_url

    small = tmp_path / "small.png"
    Image.new("RGB", (40, 30), "blue").save(small)
    assert image_data_url(small).startswith("data:image/png;base64,")
    large = tmp_path / "large.png"
    Image.new("RGBA", (1200, 4000), (10, 20, 30, 128)).save(large)
    url = image_data_url(large)
    assert url.startswith("data:image/jpeg;base64,")
    with Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))) as scaled:
        assert max(scaled.size) == MAX_IMAGE_EDGE and scaled.mode == "RGB"

    paths = []
    for index in range(6):
        path = tmp_path / f"p{index}.png"
        Image.new("RGB", (8, 8), (index, 0, 0)).save(path)
        paths.append(path)
    assert len(_load_images([*paths, paths[0]])) == 4
