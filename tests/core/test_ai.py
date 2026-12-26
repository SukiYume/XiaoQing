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
    REASONING_ITEMS,
    AIConfigError,
    AIRequestError,
    complete_configured_route,
    declare_route_defaults,
    embed_configured_route,
    first_json_object,
    image_message_adapter,
    list_configured_models,
    resolve_route_config,
    route_in_config,
    transcribe_configured_route,
)
from core.sdk.capabilities import AIService
from tests.helpers.http import (
    QueuedAiohttpSession,
    aiohttp_json_response,
    aiohttp_text_response,
    json_session,
)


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
    config["ai"]["routes"]["demo.chat"].update(
        models="primary/primary-model", max_retry=1, retry_interval_seconds=0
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


async def test_audio_route_validates_size_and_json_contract(ai_settings):
    config, secrets = ai_settings
    config["ai"]["routes"]["demo.chat"]["models"] = "primary-text"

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
    config["ai"]["routes"]["demo.chat"]["models"] = "primary/primary-model"
    rows = [{"index": 1, "embedding": [0, 1]}, {"index": 0, "embedding": [0.6, 0.8]}]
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
async def test_embedding_route_validates_count_and_json_contract(ai_settings, data):
    config, secrets = ai_settings
    config["ai"]["routes"]["demo.chat"]["models"] = "primary-text"

    with pytest.raises(AIConfigError):
        await _embed(QueuedAiohttpSession(), config, secrets, [])
    with pytest.raises(AIRequestError, match="invalid_response"):
        await _embed(json_session({"data": data}), config, secrets, ["甲", "乙"])


@pytest.fixture
def ai_settings() -> tuple[dict[str, Any], dict[str, Any]]:
    config = {
        "ai": {
            "providers": {
                "primary": {
                    "api_base": "https://primary.example/v1",
                    "proxy"   : "http://proxy.example:8080",
                },
                "backup": {"api_base": "https://backup.example/api"},
            },
            "models": {
                "primary-text": {
                    "model"           : "primary/primary-model",
                    "request_defaults": {"top_k": 20},
                },
                "backup-text"  : "backup/backup-model",
                "backup-vision": {"model": "backup/vision-model", "vision": True},
            },
            "routes": {
                "demo.chat": {
                    "models"                : ["primary-text", "backup-text"],
                    "temperature"           : 0.4,
                    "max_tokens"            : 128,
                    "timeout_seconds"       : 5,
                    "total_timeout_seconds" : 15,
                    "max_retry"             : 0,
                    "retry_interval_seconds": 0,
                    "request_defaults"      : {"response_format": {"type": "json_object"}},
                },
                "demo.vision": {"models": ["backup-vision"], "max_retry": 0},
            },
        }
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
    config["ai"]["models"]["primary-text"]["vision"] = True
    routes                                           = config["ai"]["routes"]
    responses                                        = (
        [aiohttp_json_response(_completion())]
        if mode == "direct"
        else [aiohttp_json_response({}, status=429)]
    )
    if mode == "fallback":
        responses.append(aiohttp_json_response(_completion("第一行写着蓝色雨伞")))
    if mode == "vision_unavailable":
        routes.pop("demo.vision")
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


@pytest.mark.parametrize(
    ("provider", "model", "sent", "absent"),
    [
        (
            {"api": "deepseek"},
            "primary-text",
            {"thinking": {"type": "disabled"}, "max_tokens": 512},
            ("reasoning_effort",),
        ),
        (
            {"api": "deepseek"},
            "primary-text@on",
            {"thinking": {"type": "enabled"}, "max_tokens": 512},
            ("reasoning_effort",),
        ),
        (
            {"api_base": "https://api.deepseek.com"},
            "primary-text@high",
            {"thinking": {"type": "enabled"}, "reasoning_effort": "high"},
            (),
        ),
        (
            {"api": "zhipu"},
            "primary-text",
            {"thinking": {"type": "disabled"}},
            ("reasoning_effort",),
        ),
        (
            {"api": "zhipu"},
            "primary-text@none",
            {"thinking": {"type": "disabled"}},
            ("reasoning_effort",),
        ),
        (
            {"api_base": "https://open.bigmodel.cn/api/paas/v4"},
            "primary-text@medium",
            {"thinking": {"type": "enabled"}, "max_tokens": 512},
            ("reasoning_effort",),
        ),
        ({}, "primary-text", {"max_tokens": 512}, ("reasoning_effort", "thinking")),
        ({}, "primary-text@off", {"max_tokens": 512}, ("reasoning_effort", "thinking")),
        ({}, "primary-text@low", {"reasoning_effort": "low"}, ("thinking",)),
        ({"api": "openai_chat"}, "primary-text@on", {"reasoning_effort": "medium"}, ("thinking",)),
        (
            {"api": "openai_chat"},
            "primary-text@xhigh",
            {"reasoning_effort": "xhigh"},
            ("thinking",),
        ),
    ],
)
async def test_protocol_family_decides_how_thinking_and_the_output_budget_are_sent(
    ai_settings, provider, model, sent, absent
):
    """部署者只写思考档位；Chat Completions 的各家接口用哪个字段表达它，由供应商的协议家族决定，
    没写档位和写了 ``none`` 发出的请求相同。家族取自供应商的 ``api``，没写时按接口域名认，
    认不出的是通用兼容接口。"""

    config, secrets = ai_settings
    config["ai"]["providers"]["primary"].update(provider)
    config["ai"]["routes"]["demo.chat"]["models"] = model
    session                                       = json_session(_completion())
    await _chat(session, config, secrets, max_tokens=512, top_p=0.9)
    _method, url, kwargs = session.requests[0]
    payload = kwargs["json"]
    assert url.endswith("/chat/completions")
    assert {key: payload.get(key) for key in sent} == sent
    assert not set(absent) & set(payload)
    assert (payload["temperature"], payload["top_p"]) == (0.4, 0.9)


def test_plugin_declared_defaults_fill_what_the_config_leaves_out(ai_settings):
    config, _secrets = ai_settings
    routes              = config["ai"]["routes"]
    routes["demo.chat"] = ["primary-text"]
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
        routes["demo.chat"] = {"models": ["primary-text"], "temperature": 0.2}
        explicit            = resolve_route_config(config, "demo", "chat")
        assert (explicit.temperature, explicit.max_tokens) == (0.2, 768)
        # 别的 route 不受影响。
        routes["demo.other"] = ["primary-text", "backup-text"]
        other                = resolve_route_config(config, "demo", "other")
        assert other.temperature is None
        assert other.model_names == ("primary-text", "backup-text")
        # 用哪些模型只能在主配置里定。
        with pytest.raises(AIConfigError, match="unsupported keys: models"):
            declare_route_defaults("demo", {"chat": {"models": ["primary-text"]}})
        assert resolve_route_config(config, "demo", "chat").max_tokens == 768
    finally:
        declare_route_defaults("demo", {})


def test_plugin_route_wins_over_the_global_route_of_the_same_name(ai_settings):
    """插件的一条 route 先找专属的 ``<插件>.<route>``，没有再用全局同名的；别的插件专属的不算。"""

    config, _secrets = ai_settings
    config["ai"]["routes"]["chat"] = "backup-text"

    assert resolve_route_config(config, "demo", "chat").model_names == (
        "primary-text",
        "backup-text",
    )
    shared = resolve_route_config(config, "other", "chat")
    assert (shared.model_names, shared.temperature) == (("backup-text",), None)
    assert route_in_config(config, "other", "chat")
    assert not route_in_config(config, "other", "vision")
    with pytest.raises(AIConfigError, match="other.vision"):
        resolve_route_config(config, "other", "vision")
    with pytest.raises(AIConfigError, match="demo.chat"):
        resolve_route_config(config, "other", "demo.chat")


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
        "top_k"          : 20,
        "response_format": {"type": "json_object"},
        "temperature"    : 0.4,
        "top_p"          : 0.9,
        "max_tokens"     : 128,
        "seed"           : 7,
    }


@pytest.mark.parametrize("status,retries", [(429, 0), (500, 1), (402, 0)])
async def test_ai_exhausts_retry_budget_before_fallback(ai_settings, status, retries):
    config, secrets = ai_settings
    config["ai"]["routes"]["demo.chat"]["max_retry"] = retries
    session                                          = QueuedAiohttpSession(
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


@pytest.mark.parametrize(
    ("body", "media_type", "category"),
    [
        (
            '{"error": {"code": "context_length_exceeded", "message": "This model\'s maximum'
            ' context length is 8192 tokens."}}',
            "application/json",
            "request_too_large",
        ),
        (
            '{"error": {"code": "1261", "message": "Prompt 超长"}}',
            "application/json",
            "request_too_large",
        ),
        (
            '{"error": {"message": "temperature must be at most 2"}}',
            "application/json",
            "invalid_request",
        ),
        ("<html>Bad Request</html>", "text/html", "invalid_request"),
    ],
)
async def test_ai_tells_an_overlong_context_from_other_bad_requests_and_retries_neither(
    ai_settings, body, media_type, category
):
    """接口用 400 报上下文超长时归为 request_too_large，其余 400 仍是 invalid_request；
    都不重试、不换模型，异常里没有响应正文。"""

    config, secrets = ai_settings
    config["ai"]["routes"]["demo.chat"]["max_retry"] = 2
    session                                          = QueuedAiohttpSession(
        aiohttp_text_response(body, media_type=media_type, status=400),
        aiohttp_json_response(_completion("must-not-run")),
    )

    with pytest.raises(AIRequestError) as captured:
        await _chat(session, config, secrets)

    assert (captured.value.category, captured.value.status) == (category, 400)
    assert str(captured.value) == f"ai_{category}"
    assert len(session.requests) == 1


@pytest.mark.parametrize("pinned", ["backup-text", "backup-text@high", "backup-vision"])
async def test_ai_pinned_model_is_strict_and_skips_other_profiles(ai_settings, pinned):
    """route 里的模型和 ``config.ai.models`` 里登记的简称（可带思考档位）都能固定，只用它一个。"""

    config, secrets = ai_settings
    session = json_session(_completion("pinned"))

    result = await _chat(session, config, secrets, pinned_model=pinned)

    assert result.content == "pinned"
    assert result.profile == pinned
    assert [url for _, url, _ in session.requests] == [
        "https://backup.example/api/chat/completions"
    ]
    (model,) = list_configured_models(
        config=config, secrets=secrets, plugin_name="demo", route_name="chat", pinned_model=pinned
    )
    assert (model.name, model.provider) == (pinned, "backup")


@pytest.mark.parametrize(
    "pinned", ["backup/backup-model", "unlisted", "unlisted@high", "backup-text@max", "backup text"]
)
async def test_ai_pinned_model_must_be_in_the_route_or_a_registered_alias(ai_settings, pinned):
    config, secrets = ai_settings
    session = QueuedAiohttpSession()

    with pytest.raises(AIConfigError, match="not allowed by this route"):
        await _chat(session, config, secrets, pinned_model=pinned)
    with pytest.raises(AIConfigError, match="not allowed by this route"):
        list_configured_models(
            config       = config,
            secrets      = secrets,
            plugin_name  = "demo",
            route_name   = "chat",
            pinned_model = pinned,
        )

    assert session.requests == []


async def test_ai_route_rejects_modality_mismatch_before_network(ai_settings):
    config, secrets = ai_settings
    session = QueuedAiohttpSession()

    with pytest.raises(AIConfigError, match="does not support"):
        await _chat(
            session, config, secrets, content="image", required_modalities=("text", "image")
        )

    assert session.requests == []


@pytest.mark.parametrize(
    ("section", "name", "value", "where"),
    [
        ("routes", "demo.chat", "missing", "config.ai.models.missing"),
        ("routes", "demo.chat", "nowhere/some-model", "config.ai.providers.nowhere"),
        ("models", "primary-text", {"model": "primary-model"}, "primary-text.model"),
        ("models", "primary-text", {"model": "primary/primary-model", "visoin": True}, "visoin"),
        ("models", "primary-text", {"model": "primary/m", "vision": "yes"}, "primary-text.vision"),
        (
            "models",
            "primary-text",
            {"model": "primary/m", "thinking": "max"},
            "primary-text.thinking",
        ),
        (
            "providers",
            "primary",
            {"api_base": "https://primary.example/v1", "api": "x"},
            "primary.api",
        ),
        ("providers", "primary", {"api_base": "https://primary.example/v1", "path": "/v2"}, "path"),
    ],
)
def test_ai_route_names_the_model_or_provider_entry_that_is_wrong(
    ai_settings, section, name, value, where
):
    config, secrets = ai_settings
    config["ai"][section][name] = value

    with pytest.raises(AIConfigError, match=where):
        list_configured_models(
            config=config, secrets=secrets, plugin_name="demo", route_name="chat"
        )


@pytest.mark.parametrize("api", ["deepseek", "zhipu"])
def test_deepseek_and_zhipu_have_no_xhigh_thinking_level(ai_settings, api):
    config, secrets = ai_settings
    config["ai"]["providers"]["primary"]["api"]   = api
    config["ai"]["routes"]["demo.chat"]["models"] = "primary-text@xhigh"

    with pytest.raises(AIConfigError, match="primary-text@xhigh"):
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


@pytest.mark.parametrize(
    "models", [[], ["primary-text", "primary-text"], [None], "primary text", "primary-text@max"]
)
def test_route_needs_a_non_empty_list_of_distinct_model_references(ai_settings, models):
    config, _ = ai_settings
    config["ai"]["routes"]["demo.chat"]["models"] = models
    with pytest.raises(AIConfigError, match="config.ai.routes.demo.chat.models"):
        resolve_route_config(config, "demo", "chat")


@pytest.mark.parametrize(
    ("reference", "upstream", "thinking", "effort"),
    [
        ("flash", "deepseek-flash", "disabled", None),
        ("deepseek/deepseek-v4", "deepseek-v4", "disabled", None),
        ("deepseek/deepseek-v4@low", "deepseek-v4", "enabled", "low"),
        ("pro", "deepseek-pro", "enabled", "high"),
        ("pro@off", "deepseek-pro", "disabled", None),
        ("thinker", "deepseek-thinker", "enabled", None),
        ("thinker@medium", "deepseek-thinker", "enabled", "medium"),
        ("thinker@none", "deepseek-thinker", "disabled", None),
    ],
)
async def test_model_reference_is_an_alias_or_a_provider_model_and_may_set_thinking(
    ai_settings, reference, upstream, thinking, effort
):
    """route 里的模型写简称或 ``<供应商>/<模型>``；末尾的 ``@<档位>`` 盖过简称自己的思考档位。
    供应商叫 deepseek，接口地址是中转站，协议家族按名字认。"""

    config, secrets = ai_settings
    config["ai"]["providers"]["deepseek"]  = {"api_base": "https://relay.example/v1"}
    secrets["ai"]["providers"]["deepseek"] = {"api_key": "<DEEPSEEK_API_KEY>"}
    config["ai"]["models"].update(
        flash   = "deepseek/deepseek-flash",
        pro     = "deepseek/deepseek-pro@high",
        thinker = {"model": "deepseek/deepseek-thinker", "thinking": True},
    )
    config["ai"]["routes"]["demo.chat"]["models"] = reference
    session                                       = json_session(_completion())

    result = await _chat(session, config, secrets)

    payload = session.requests[0][2]["json"]
    assert result.profile == reference
    assert (payload["model"], payload["thinking"]) == (upstream, {"type": thinking})
    assert payload.get("reasoning_effort") == effort


def test_ai_route_rejects_reserved_payload_overrides(ai_settings):
    config, secrets = ai_settings
    config["ai"]["models"]["primary-text"]["request_defaults"] = {"model": "injected"}

    with pytest.raises(AIConfigError, match="reserved"):
        list_configured_models(
            config=config, secrets=secrets, plugin_name="demo", route_name="chat"
        )

    config, secrets = ai_settings
    config["ai"]["routes"]["demo.chat"]["request_defaults"] = {"temperature": 1.9}
    with pytest.raises(AIConfigError, match="reserved"):
        list_configured_models(
            config=config, secrets=secrets, plugin_name="demo", route_name="chat"
        )


_READ_FILE = {
    "type"    : "function",
    "function": {
        "name"       : "read_file",
        "description": "读文件",
        "parameters" : {
            "type"      : "object",
            "properties": {"path": {"type": "string"}, "limit": {"type": "integer"}},
            "required"  : ["path"],
        },
    },
}


_PLAN_SCHEMA = {"name": "plan", "schema": {"type": "object", "properties": {}}}


def _read_call(call_id: str, path: str = "a.txt") -> dict[str, Any]:
    arguments = f'{{"path": "{path}"}}'
    return {
        "id"      : call_id,
        "type"    : "function",
        "function": {"name": "read_file", "arguments": arguments},
    }


def _reasoning(item_id: str, chars: int = 40) -> dict[str, Any]:
    return {"id": item_id, "type": "reasoning", "summary": [], "encrypted_content": "c" * chars}


def _responses_reply(*output: dict[str, Any], incomplete: str = "") -> dict[str, Any]:
    return {
        "status"            : "incomplete" if incomplete else "completed",
        "incomplete_details": {"reason": incomplete} if incomplete else None,
        "output"            : list(output),
        "usage"             : {
            "input_tokens"         : 900,
            "input_tokens_details" : {"cached_tokens": 600},
            "output_tokens"        : 70,
            "output_tokens_details": {"reasoning_tokens": 25},
            "total_tokens"         : 970,
        },
    }


def _openai_primary(config: dict[str, Any]) -> None:
    """primary 换成 OpenAI 协议，demo.chat 只用它的一个模型，思考档位 medium。"""

    config["ai"]["providers"]["primary"]["api"] = "openai"
    config["ai"]["models"]["primary-text"]      = "primary/primary-model"
    config["ai"]["routes"]["demo.chat"]         = {
        "models"     : "primary-text@medium",
        "temperature": 0.4,
        "max_tokens" : 128,
        "max_retry"  : 0,
    }


@pytest.mark.parametrize(
    ("provider", "entry", "model", "reasoning", "sampled"),
    [
        ({"api": "openai"}, {}, "primary-text@none", {"effort": "none"}, True),
        (
            {"api_base": "https://api.openai.com/v1"},
            {"thinking": False},
            "primary-text",
            {"effort": "none"},
            True,
        ),
        ({"api": "openai"}, {}, "primary-text", None, False),
        (
            {"api": "openai"},
            {"thinking": "none"},
            "primary-text@medium",
            {"effort": "medium"},
            False,
        ),
        ({"api": "openai"}, {}, "primary-text@on", {"effort": "medium"}, False),
        ({"api": "openai"}, {}, "primary-text@xhigh", {"effort": "xhigh"}, False),
    ],
)
async def test_openai_thinking_level_decides_the_reasoning_field_and_sampling(
    ai_settings, provider, entry, model, reasoning, sampled
):
    """``openai`` 家族的模型都走 Responses。写了 ``none`` 才关闭思考并带采样参数；写了档位按档位请求，
    route 里的档位盖过简称的；没写档位时不带 ``reasoning``，由上游按模型默认处理。"""

    config, secrets = ai_settings
    config["ai"]["providers"]["primary"].update(provider)
    config["ai"]["models"]["primary-text"].update(entry)
    config["ai"]["routes"]["demo.chat"]["models"] = model
    session                                       = json_session(
        _responses_reply({"type": "message", "content": [{"type": "output_text", "text": "ok"}]})
    )

    await _chat(session, config, secrets, max_tokens=512, top_p=0.9)

    _method, url, kwargs = session.requests[0]
    payload = kwargs["json"]
    assert url.endswith("/responses")
    assert payload.get("reasoning") == reasoning
    assert (payload.get("temperature"), payload.get("top_p")) == (
        (0.4, 0.9) if sampled else (None, None)
    )
    assert payload["max_output_tokens"] == 512


async def test_openai_model_is_called_through_responses(ai_settings):
    """OpenAI 的模型走 Responses：请求换成它的形状，响应读起来和 Chat Completions 一样。
    同一个模型此前的推理项原样带回，别的模型留下的不带；几十万字的密文照常解析。"""

    config, secrets = ai_settings
    _openai_primary(config)
    earlier  = _reasoning("rs_0")
    messages = [
        {"role": "system", "content": "按步骤办事"},
        {
            "role"   : "user",
            "content": [
                {"type": "text", "text": "看图再读文件"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
            ],
        },
        {
            "role"         : "assistant",
            "content"      : "先读第一个",
            "tool_calls"   : [_read_call("call_1")],
            REASONING_ITEMS: {"model": "primary-model", "items": [earlier]},
        },
        {"role": "tool", "tool_call_id": "call_1", "name": "read_file", "content": "第一行"},
        {
            "role"             : "assistant",
            "content"          : "",
            "reasoning_content": "想了想",
            "tool_calls"       : [_read_call("call_2")],
            REASONING_ITEMS    : {"model": "other-model", "items": [_reasoning("rs_x")]},
        },
        {"role": "tool", "tool_call_id": "call_2", "name": "read_file", "content": None},
    ]
    produced = _reasoning("rs_1", chars=300_000)
    session = json_session(
        _responses_reply(
            produced,
            {"type": "message", "content": [{"type": "output_text", "text": "再读一个"}]},
            {
                "type"     : "function_call",
                "id"       : "fc_1",
                "call_id"  : "call_3",
                "name"     : "read_file",
                "arguments": '{"path": "b.txt"}',
            },
        )
    )

    result = await complete_configured_route(
        session       = session,
        config        = config,
        secrets       = secrets,
        plugin_name   = "demo",
        route_name    = "chat",
        messages      = messages,
        tools         = [_READ_FILE],
        tool_choice   = {"type": "function", "function": {"name": "read_file"}},
        extra_payload = {"response_format": {"type": "json_schema", "json_schema": _PLAN_SCHEMA}},
    )

    _method, url, kwargs = session.requests[0]
    assert url == "https://primary.example/v1/responses"
    assert kwargs["json"] == {
        "model": "primary-model",
        "input": [
            {"role": "system", "content": "按步骤办事"},
            {
                "role"   : "user",
                "content": [
                    {"type": "input_text", "text": "看图再读文件"},
                    {"type": "input_image", "image_url": "data:image/png;base64,AAAA"},
                ],
            },
            earlier,
            {"role": "assistant", "content": "先读第一个"},
            {
                "type"     : "function_call",
                "call_id"  : "call_1",
                "name"     : "read_file",
                "arguments": '{"path": "a.txt"}',
            },
            {"type": "function_call_output", "call_id": "call_1", "output": "第一行"},
            {
                "type"     : "function_call",
                "call_id"  : "call_2",
                "name"     : "read_file",
                "arguments": '{"path": "a.txt"}',
            },
            {"type": "function_call_output", "call_id": "call_2", "output": ""},
        ],
        "store"            : False,
        "include"          : ["reasoning.encrypted_content"],
        "reasoning"        : {"effort": "medium"},
        "max_output_tokens": 128,
        "tools"            : [{"type": "function", "strict": False, **_READ_FILE["function"]}],
        "tool_choice"      : {"type": "function", "name": "read_file"},
        "text"             : {"format": {"type": "json_schema", **_PLAN_SCHEMA}},
    }
    message = result.response["choices"][0]["message"]
    assert (result.content, result.finish_reason) == ("再读一个", "tool_calls")
    assert message["tool_calls"] == [_read_call("call_3", "b.txt")]
    assert message[REASONING_ITEMS] == {"model": "primary-model", "items": [produced]}
    assert result.response["usage"] == {
        "prompt_tokens"            : 900,
        "prompt_tokens_details"    : {"cached_tokens": 600},
        "completion_tokens"        : 70,
        "completion_tokens_details": {"reasoning_tokens": 25},
        "total_tokens"             : 970,
    }


@pytest.mark.parametrize(
    ("reason", "finish"), [("max_output_tokens", "length"), ("content_filter", "content_filter")]
)
async def test_responses_output_cut_short_keeps_what_arrived_and_says_why(
    ai_settings, reason, finish
):
    """输出撞到长度上限时结束原因是 length，和 Chat Completions 一样，调用方按同一套办法处理半截输出。"""

    config, secrets = ai_settings
    _openai_primary(config)
    half = {
        "type"     : "function_call",
        "call_id"  : "call_1",
        "name"     : "write_file",
        "arguments": '{"path": "a.txt", "content": "写到一半',
    }
    session = json_session(_responses_reply(_reasoning("rs_1"), half, incomplete=reason))

    result = await _chat(session, config, secrets)

    [call] = result.response["choices"][0]["message"]["tool_calls"]
    assert result.finish_reason == finish
    assert call["function"] == {"name": "write_file", "arguments": half["arguments"]}


@pytest.mark.parametrize(
    ("data", "category"),
    [
        ({}, "invalid_response"),
        ({"output": "text"}, "invalid_response"),
        ({"output": [{"type": "message", "content": "text"}]}, "invalid_response"),
        (_responses_reply(_reasoning("rs_1"), incomplete="max_output_tokens"), "empty_response"),
    ],
)
async def test_responses_reply_without_text_or_calls_is_a_failed_request(
    ai_settings, data, category
):
    config, secrets = ai_settings
    _openai_primary(config)

    with pytest.raises(AIRequestError) as captured:
        await _chat(json_session(data), config, secrets)

    assert captured.value.category == category


@pytest.mark.parametrize(
    ("backup", "prior_reasoning", "padded"),
    [("backup-text@high", False, True), ("backup-text", True, True), ("backup-text", False, False)],
)
async def test_falling_back_from_responses_to_chat_completions_keeps_the_history_acceptable(
    ai_settings, backup, prior_reasoning, padded
):
    """OpenAI 的模型做过几步后换到 Chat Completions 的模型：推理项不发过去。备用模型开了思考，
    或历史里已有 ``reasoning_content`` 时，带工具调用却没有这个键的模型消息补一个空的。"""

    config, secrets = ai_settings
    _openai_primary(config)
    config["ai"]["providers"]["backup"]["api"]    = "deepseek"
    config["ai"]["routes"]["demo.chat"]["models"] = ["primary-text@medium", backup]
    item                                          = _reasoning("rs_1")
    step                                          = {
        "role"         : "assistant",
        "content"      : "",
        "tool_calls"   : [_read_call("call_1")],
        REASONING_ITEMS: {"model": "primary-model", "items": [item]},
    }
    messages = [
        {"role": "user", "content": "读两个文件"},
        step,
        {"role": "tool", "tool_call_id": "call_1", "content": "第一行"},
    ]
    if prior_reasoning:
        messages += [
            {
                "role"             : "assistant",
                "content"          : "",
                "reasoning_content": "接着读第二个",
                "tool_calls"       : [_read_call("call_2", "b.txt")],
            },
            {"role": "tool", "tool_call_id": "call_2", "content": "第二行"},
        ]
    session = QueuedAiohttpSession(
        aiohttp_json_response({}, status=503), aiohttp_json_response(_completion("读完了"))
    )

    result = await complete_configured_route(
        session     = session,
        config      = config,
        secrets     = secrets,
        plugin_name = "demo",
        route_name  = "chat",
        messages    = messages,
        tools       = [_READ_FILE],
    )

    (_, first_url, first), (_, second_url, second) = session.requests
    assert result.profile == backup
    assert first_url.endswith("/responses") and item in first["json"]["input"]
    assert second_url == "https://backup.example/api/chat/completions"
    sent = second["json"]["messages"]
    assert all(REASONING_ITEMS not in message for message in sent)
    assert sent[1].get("reasoning_content") == ("" if padded else None)
    assert sent[1]["tool_calls"] == step["tool_calls"]
    # 调用方手里的消息没有被改动：回到原来的模型时推理项还在。
    assert step[REASONING_ITEMS]["items"] == [item] and "reasoning_content" not in step


async def test_ai_route_total_timeout_bounds_response_reading(ai_settings):
    class _SlowBody:
        async def iter_chunked(self, size: int) -> AsyncIterator[bytes]:
            await asyncio.sleep(1)
            yield b"{}"

    config, secrets = ai_settings
    config["ai"]["routes"]["demo.chat"]["total_timeout_seconds"] = 0.1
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
    with pytest.raises(AIConfigError, match="pinned model.*missing API key"):
        list_configured_models(
            config       = config,
            secrets      = secrets,
            plugin_name  = "demo",
            route_name   = "chat",
            pinned_model = "primary-text@high",
        )
    with pytest.raises(AIConfigError, match="no models with an API key"):
        await _chat(session, config, {}, content="hi")
    assert session.requests == []


async def test_ai_route_settings_reach_payload_and_log_without_credentials(ai_settings, caplog):
    config, secrets = ai_settings
    route = config["ai"]["routes"]["demo.chat"]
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
    config["ai"]["providers"]["primary"]["api_base"] = f"http://{canary}/v1"
    config["ai"]["routes"]["demo.chat"]["models"]    = ["primary-text"]
    with pytest.raises(AIRequestError, match="^ai_transport$") as caught:
        await _chat(FailingSession(), config, secrets)

    assert canary not in str(caught.value)
