"""统一 AI 服务的配置路由、模型调用与失败边界。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import Mock

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from PIL import Image

from core.sdk.ai import (
    AIConfigError,
    AIRequestError,
    complete_configured_route,
    declare_route_defaults,
    embed_configured_route,
    first_json_object,
    image_message_adapter,
    list_configured_models,
    resolve_route_config,
    transcribe_configured_route,
)
from core.sdk.capabilities import AIService
from tests.helpers.http import QueuedAiohttpSession, aiohttp_json_response, json_session


def _completion(content: str = "ok", *, model: str = "remote-model") -> dict[str, Any]:
    return {
        "model"  : model,
        "choices": [
            {"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}
        ],
    }


@pytest.mark.parametrize("transcript", ["望远镜拍到了木星。", ""])
async def test_audio_route_retries_with_the_same_complete_multipart(ai_settings, transcript):
    config, secrets = ai_settings
    config["ai"]["models"]["primary-text"]["modalities"] = ["audio"]
    config["plugins"]["demo"]["ai"]["routes"]["chat"].update(
        models=["primary-text"], max_retry=1, retry_interval_seconds=0
    )
    forms = []

    async def receive(request):
        fields = await request.post()
        forms.append((fields["model"], fields["file"].file.read()))
        return web.json_response({"text": transcript}, status=503 if len(forms) == 1 else 200)

    app = web.Application()
    app.router.add_post("/v1/audio/transcriptions", receive)
    async with TestServer(app) as server, aiohttp.ClientSession() as session:
        config["ai"]["providers"]["primary"].update(api_base=str(server.make_url("/v1")), proxy="")
        result = await transcribe_configured_route(
            session     = session,
            config      = config,
            secrets     = secrets,
            plugin_name = "demo",
            route_name  = "chat",
            audio       = b"audio bytes",
        )
    assert result == transcript
    assert forms == [("primary-model", b"audio bytes")] * 2


async def test_audio_route_validates_size_modalities_and_json_contract(ai_settings):
    config, secrets = ai_settings

    async def call(audio=b"audio", session=None):
        return await transcribe_configured_route(
            session     = session,
            config      = config,
            secrets     = secrets,
            plugin_name = "demo",
            route_name  = "chat",
            audio       = audio,
        )

    with pytest.raises(AIConfigError):
        await call(b"")
    with pytest.raises(AIConfigError):
        await call()
    config["ai"]["models"]["primary-text"]["modalities"] = ["audio"]
    config["plugins"]["demo"]["ai"]["routes"]["chat"].update(models=["primary-text"], max_retry=0)
    with pytest.raises(AIRequestError, match="invalid_response"):
        await call(session=json_session({"text": 42}))


async def _embed(session, config, secrets, texts, **options):
    return await embed_configured_route(
        session     = session,
        config      = config,
        secrets     = secrets,
        plugin_name = "demo",
        route_name  = "chat",
        texts       = texts,
        **options,
    )


async def test_embedding_route_returns_one_vector_per_text_in_request_order(ai_settings):
    config, secrets = ai_settings
    config["ai"]["models"]["primary-text"]["modalities"] = ["embedding"]
    config["plugins"]["demo"]["ai"]["routes"]["chat"].update(models=["primary-text"])
    rows    = [{"index": 1, "embedding": [0, 1]}, {"index": 0, "embedding": [0.6, 0.8]}]
    session = QueuedAiohttpSession(
        aiohttp_json_response({"data": rows}), aiohttp_json_response({"data": rows})
    )

    assert await _embed(session, config, secrets, ["甲", "乙"]) == [[0.6, 0.8], [0.0, 1.0]]
    await _embed(session, config, secrets, ["甲", "乙"], dimensions=2)
    method, url, kwargs = session.requests[0]
    assert (method, url) == ("POST", "https://primary.example/v1/embeddings")
    assert kwargs["proxy"] == "http://proxy.example:8080"
    assert kwargs["headers"]["Authorization"] == "Bearer <PRIMARY_API_KEY>"
    assert kwargs["json"] == {"model": "primary-model", "input": ["甲", "乙"]}
    assert session.requests[1][2]["json"]["dimensions"] == 2


@pytest.mark.parametrize(
    "data",
    [
        [{"index": 0, "embedding": [0.6, 0.8]}],
        [{"index": 0, "embedding": [0.6, 0.8]}, {"index": 1, "embedding": []}],
        [{"index": 0, "embedding": [0.6, 0.8]}, {"index": 1, "embedding": ["x"]}],
        [{"index": 0, "embedding": [0.6, 0.8]}, {"index": 1}],
    ],
)
async def test_embedding_route_validates_count_modalities_and_json_contract(ai_settings, data):
    config, secrets = ai_settings

    with pytest.raises(AIConfigError):
        await _embed(QueuedAiohttpSession(), config, secrets, [])
    with pytest.raises(AIConfigError, match="does not support"):
        await _embed(QueuedAiohttpSession(), config, secrets, ["甲", "乙"])
    config["ai"]["models"]["primary-text"]["modalities"] = ["embedding"]
    config["plugins"]["demo"]["ai"]["routes"]["chat"].update(models=["primary-text"], max_retry=0)
    with pytest.raises(AIRequestError, match="invalid_response"):
        await _embed(json_session({"data": data}), config, secrets, ["甲", "乙"])


@pytest.fixture
def ai_settings() -> tuple[dict[str, Any], dict[str, Any]]:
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
            "chains": {"ordered": ["primary-text", "backup-text"]},
            "models": {
                "primary-text": {
                    "provider"        : "primary",
                    "model"           : "primary-model",
                    "modalities"      : ["text"],
                    "request_defaults": {"thinking": {"type": "disabled"}},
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
                            "models"                : "ordered",
                            "temperature"           : 0.4,
                            "max_tokens"            : 128,
                            "timeout_seconds"       : 5,
                            "total_timeout_seconds" : 15,
                            "max_retry"             : 0,
                            "retry_interval_seconds": 0,
                            "request_defaults"      : {"response_format": {"type": "json_object"}},
                        },
                        "vision": {"models": ["backup-vision"], "max_retry": 0},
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


async def _chat(session, config, secrets, *, content="hello", **overrides):
    return await complete_configured_route(
        session     = session,
        config      = config,
        secrets     = secrets,
        plugin_name = "demo",
        route_name  = "chat",
        messages    = [{"role": "user", "content": content}],
        **overrides,
    )


def test_ai_model_listing_preserves_order_without_exposing_credentials(ai_settings):
    config, secrets = ai_settings

    models = list_configured_models(
        config=config, secrets=secrets, plugin_name="demo", route_name="chat"
    )

    assert [model.name for model in models] == ["primary-text", "backup-text"]
    assert [model.provider for model in models] == ["primary", "backup"]
    assert all(not hasattr(model, "api_key") for model in models)


@pytest.mark.parametrize("mode", ["direct", "fallback", "cached", "vision_unavailable"])
async def test_image_input_follows_the_selected_model_capability(ai_settings, tmp_path, mode):
    config, secrets = ai_settings
    config["ai"]["models"]["primary-text"]["modalities"].append("image")
    routes    = config["plugins"]["demo"]["ai"]["routes"]
    responses = (
        [aiohttp_json_response(_completion())]
        if mode == "direct"
        else [aiohttp_json_response({}, status=429)]
    )
    if mode == "fallback":
        responses.append(aiohttp_json_response(_completion("第一行写着蓝色雨伞")))
    if mode == "vision_unavailable":
        routes.pop("vision")
    if mode != "direct":
        responses.append(aiohttp_json_response(_completion()))
    session = QueuedAiohttpSession(*responses)

    async def complete(**kwargs):
        return await complete_configured_route(
            session=session, config=config, secrets=secrets, plugin_name="demo", **kwargs
        )

    path = tmp_path / "photo.png"
    Image.new("RGB", (2, 2), "blue").save(path)
    ai      = AIService(complete, lambda **_: (), complete, complete)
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
    payloads = [args["json"] for _, _, args in session.requests]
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
        assert len(session.requests) == 3
    else:
        assert len(payloads) == 2
        assert backup_content == content


async def test_provider_names_the_output_budget_field(ai_settings):
    """有的接口只认 max_completion_tokens：在供应商上写一次，路由照常用 max_tokens。"""

    config, secrets = ai_settings
    config["ai"]["providers"]["primary"]["max_tokens_field"]   = "max_completion_tokens"
    config["ai"]["models"]["primary-text"]["request_defaults"] = {"reasoning_effort": "none"}
    session                                                    = json_session(_completion())
    await _chat(session, config, secrets, max_tokens=512, top_p=0.9)
    payload = session.requests[0][2]["json"]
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


@pytest.mark.parametrize("budget", [None, 512])
async def test_fixed_sampling_model_omits_sampling_parameters(ai_settings, budget):
    config, secrets = ai_settings
    config["ai"]["providers"]["primary"]["max_tokens_field"] = "max_completion_tokens"
    config["ai"]["models"]["primary-text"]["fixed_sampling"] = True
    session                                                  = json_session(_completion())
    await _chat(session, config, secrets, max_tokens=budget, top_p=0.9)
    payload = session.requests[0][2]["json"]
    assert payload["max_completion_tokens"] == (128 if budget is None else budget)
    assert "max_tokens" not in payload
    assert "temperature" not in payload
    assert "top_p" not in payload


def test_plugin_declared_defaults_fill_what_the_config_leaves_out(ai_settings):
    config, _secrets = ai_settings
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
        routes["other"] = "ordered"
        other           = resolve_route_config(config, "demo", "other")
        assert other.temperature is None
        assert other.model_names == ("primary-text", "backup-text")
        # 用哪些模型只能在主配置里定。
        with pytest.raises(AIConfigError, match="unsupported keys: models"):
            declare_route_defaults("demo", {"chat": {"models": ["primary-text"]}})
        assert resolve_route_config(config, "demo", "chat").max_tokens == 768
    finally:
        declare_route_defaults("demo", {})


async def test_ai_route_uses_first_model_and_merges_explicit_request_layers(ai_settings):
    config, secrets = ai_settings
    session = json_session(_completion())

    result = await _chat(session, config, secrets, top_p=0.9, extra_payload={"seed": 7})

    assert result.content == "ok"
    assert result.profile == "primary-text"
    method, url, kwargs = session.requests[0]
    assert (method, url) == ("POST", "https://primary.example/v1/chat/completions")
    assert kwargs["allow_redirects"] is False
    assert kwargs["auto_decompress"] is False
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


@pytest.mark.parametrize("status,retries", [(429, 0), (500, 1), (402, 0)])
async def test_ai_exhausts_retry_budget_before_fallback(ai_settings, status, retries):
    config, secrets = ai_settings
    config["plugins"]["demo"]["ai"]["routes"]["chat"]["max_retry"] = retries
    session                                                        = QueuedAiohttpSession(
        *(aiohttp_json_response({}, status=status) for _ in range(retries + 1)),
        aiohttp_json_response(_completion("backup", model="backup-model")),
    )
    result = await _chat(session, config, secrets)
    assert (result.content, result.profile) == ("backup", "backup-text")
    assert [call[1] for call in session.requests] == [
        *(["https://primary.example/v1/chat/completions"] * (retries + 1)),
        "https://backup.example/api/chat/completions",
    ]


async def test_ai_route_accepts_text_from_structured_content_parts(ai_settings):
    config, secrets = ai_settings
    session = json_session(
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
        }
    )

    result = await _chat(session, config, secrets)

    assert result.content == "first\nsecond"


async def test_ai_route_does_not_hide_authentication_failure_with_fallback(ai_settings):
    config, secrets = ai_settings
    session = QueuedAiohttpSession(
        aiohttp_json_response({}, status=401), aiohttp_json_response(_completion("must-not-run"))
    )

    with pytest.raises(AIRequestError, match="ai_authentication") as captured:
        await _chat(session, config, secrets)

    assert captured.value.status == 401
    assert len(session.requests) == 1


async def test_ai_pinned_model_is_strict_and_skips_other_profiles(ai_settings):
    config, secrets = ai_settings
    session = json_session(_completion("pinned"))

    result = await _chat(session, config, secrets, pinned_model="backup-text")

    assert result.content == "pinned"
    assert result.profile == "backup-text"
    assert session.requests[0][1] == "https://backup.example/api/chat/completions"


async def test_ai_route_rejects_modality_mismatch_before_network(ai_settings):
    config, secrets = ai_settings
    session = QueuedAiohttpSession()

    with pytest.raises(AIConfigError, match="does not support"):
        await _chat(
            session, config, secrets, content="image", required_modalities=("text", "image")
        )

    assert session.requests == []


def test_ai_route_rejects_missing_model(ai_settings):
    config, secrets = ai_settings
    config["ai"]["chains"]["ordered"] = ["missing"]

    with pytest.raises(AIConfigError, match="config.ai.models.missing"):
        list_configured_models(
            config=config, secrets=secrets, plugin_name="demo", route_name="chat"
        )


def test_ai_route_omits_provider_without_credentials(ai_settings):
    config, secrets = ai_settings
    del secrets["ai"]["providers"]["primary"]["api_key"]
    models = list_configured_models(
        config=config, secrets=secrets, plugin_name="demo", route_name="chat"
    )
    assert [model.name for model in models] == ["backup-text"]


@pytest.mark.parametrize("chain", [[], "primary-text", ["primary-text", "primary-text"], [None]])
def test_shared_chain_requires_distinct_profiles(ai_settings, chain):
    config, _ = ai_settings
    config["ai"]["chains"]["ordered"] = chain
    with pytest.raises(AIConfigError, match="config.ai.chains.ordered"):
        resolve_route_config(config, "demo", "chat")


async def test_short_profile_selects_its_name_and_defaults_to_text(ai_settings):
    config, secrets = ai_settings
    config["ai"]["models"]["quick"]                   = {"provider": "primary"}
    config["plugins"]["demo"]["ai"]["routes"]["chat"] = "quick"
    session                                           = json_session(_completion())
    result                                            = await _chat(session, config, secrets)
    assert result.profile == session.requests[0][2]["json"]["model"] == "quick"
    config["ai"]["chains"]["quick"] = ["primary-text"]
    with pytest.raises(AIConfigError, match="conflicts"):
        resolve_route_config(config, "demo", "chat")


def test_ai_route_rejects_reserved_payload_overrides(ai_settings):
    config, secrets = ai_settings
    config["ai"]["models"]["primary-text"]["request_defaults"] = {"model": "injected"}

    with pytest.raises(AIConfigError, match="reserved"):
        list_configured_models(
            config=config, secrets=secrets, plugin_name="demo", route_name="chat"
        )

    config, secrets = ai_settings
    config["plugins"]["demo"]["ai"]["routes"]["chat"]["request_defaults"] = {"temperature": 1.9}
    with pytest.raises(AIConfigError, match="reserved"):
        list_configured_models(
            config=config, secrets=secrets, plugin_name="demo", route_name="chat"
        )


async def test_ai_route_total_timeout_bounds_response_reading(ai_settings):
    class _SlowBody:
        async def iter_chunked(self, size: int) -> AsyncIterator[bytes]:
            await asyncio.sleep(1)
            yield b"{}"

    config, secrets = ai_settings
    config["plugins"]["demo"]["ai"]["routes"]["chat"]["total_timeout_seconds"] = 0.1
    response = aiohttp_json_response(_completion())
    response.content = _SlowBody()
    session = QueuedAiohttpSession(response)

    with pytest.raises(AIRequestError, match="ai_route_timeout"):
        await _chat(session, config, secrets)

    assert len(session.requests) == 1


@pytest.mark.parametrize("missing", ["provider", "key", "empty", "whitespace"])
@pytest.mark.parametrize("provider", ["primary", "backup"])
async def test_ai_skips_missing_credentials_before_requests(
    ai_settings, provider: str, missing: str
):
    config, secrets = ai_settings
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
    session = json_session(_completion())
    await _chat(session, config, secrets, content="hi")
    assert len(session.requests) == 1
    assert f"{expected}.example" in session.requests[0][1]


async def test_ai_missing_pinned_key_and_empty_chain_fail_before_network(ai_settings):
    config, secrets = ai_settings
    secrets["ai"]["providers"]["primary"]["api_key"] = ""
    session                                          = QueuedAiohttpSession()
    with pytest.raises(AIConfigError, match="pinned model.*missing API key"):
        await _chat(session, config, secrets, content="hi", pinned_model="primary-text")
    with pytest.raises(AIConfigError, match="no models with an API key"):
        await _chat(session, config, {}, content="hi")
    assert session.requests == []


async def test_ai_route_settings_reach_payload_and_log_without_credentials(ai_settings, caplog):
    config, secrets = ai_settings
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
    session = json_session(_completion())
    with caplog.at_level("DEBUG", logger="core.sdk.ai"):
        await _chat(session, config, secrets, content="private message")
    request = session.requests[0][2]
    assert request["json"]["temperature"] == 0.23
    assert request["json"]["top_p"] == 0.67
    assert request["json"]["max_tokens"] == 1456
    assert request["timeout"].total == 9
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
def test_first_json_object_extracts_the_first_object(text: str, expected: dict[str, Any]):
    assert first_json_object(text) == expected


@pytest.mark.parametrize(
    "text", ["", "   ", "没有对象", "[1, 2]", '"字符串"', '{"a": 1', "{不是对象"]
)
def test_first_json_object_returns_none_without_an_object(text: str):
    assert first_json_object(text) is None


async def test_image_payloads_are_scaled_down_and_capped(tmp_path):
    """大图缩到 2048 像素内再编码，执行循环每次重发的载荷有上限；小图原样保留。"""

    import base64
    import io

    from core.sdk.ai import MAX_IMAGE_EDGE, image_data_url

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
    anchor  = {"role": "user", "content": "这几张图"}
    adapter = await image_message_adapter(
        Mock(spec=AIService), [*paths, paths[0]], anchor, description_available=False
    )
    [message] = await adapter([anchor], ("text", "image"))
    assert len([item for item in message["content"] if item["type"] == "image_url"]) == 4


async def test_ai_transport_error_does_not_expose_private_provider(ai_settings):
    canary = "private-llm-canary.internal:18443"

    class FailingSession:
        def request(self, *_args: Any, **_kwargs: Any):
            raise aiohttp.ClientConnectionError(f"Cannot connect to host {canary}")

    config, secrets = ai_settings
    config["ai"]["providers"]["primary"]["api_base"]            = f"http://{canary}/v1"
    config["plugins"]["demo"]["ai"]["routes"]["chat"]["models"] = ["primary-text"]
    with pytest.raises(AIRequestError, match="^ai_transport$") as caught:
        await _chat(FailingSession(), config, secrets)

    assert canary not in str(caught.value)
