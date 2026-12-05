"""模型输出的 JSON 解析和聊天模型网关：取 JSON 对象、提取回复正文、返回所用的模型配置、错误透传。"""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from plugins.xiaoqing_chat.llm.llm_config import LLMCallConfig
from plugins.xiaoqing_chat.utils.json_parsing import parse_first_json_object, parse_first_json_value


@pytest.mark.parametrize(
    "text",
    [
        pytest.param('note {"items": [{"k": 1}], "facts": [{"k": 2}]} done', id="embedded-object"),
        pytest.param(
            '<think>先想一下</think>\n```json\n{suitable: true, reason: "ok",}\n```',
            id="think-prefix",
        ),
    ],
)
def test_json_parsing_helper_rejects_text_that_is_not_a_bare_object(text: str) -> None:
    assert parse_first_json_object(text) is None


@pytest.mark.parametrize(
    ("payload", "root_kind"),
    [
        ('{"text":"右括号 } 与转义引号 \\"","nested":{"items":[{"k":1}]}}', "object"),
        ('[{"text":"右方括号 ] 与转义引号 \\"","nested":[[1],2]}]', "array"),
    ],
)
def test_json_root_scanner_handles_nested_values_and_escaped_delimiters(
    payload: str,
    root_kind: str,
) -> None:
    parse = parse_first_json_object if root_kind == "object" else parse_first_json_value
    assert parse(payload) == json.loads(payload)


@pytest.mark.parametrize(
    ("payload", "root_kind"),
    [
        ('{"ok":true} trailing', "object"),
        ('{"text":"unterminated}', "object"),
        ('[{"ok":true}] trailing', "array"),
        ('[{"text":"unterminated}]', "array"),
    ],
)
def test_json_root_scanner_rejects_trailing_or_unterminated_input(
    payload: str,
    root_kind: str,
) -> None:
    parse = parse_first_json_object if root_kind == "object" else parse_first_json_value
    assert parse(payload) is None


def test_llm_content_extractor_preserves_untrusted_think_prefix() -> None:
    from plugins.xiaoqing_chat.llm.gateway import extract_response_content

    data = {
        "choices": [
            {
                "message": {
                    "reasoning_content": "这里不应该参与解析",
                    "content"          : '<think>内部思考</think>\n{"answer":"最终"}',
                }
            }
        ]
    }

    assert extract_response_content(data) == '<think>内部思考</think>\n{"answer":"最终"}'


@pytest.mark.asyncio
async def test_gateway_returns_response_and_the_profile_that_served_it() -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from core.ai import AICompletionResult
    from plugins.xiaoqing_chat.llm.gateway import (
        chat_completions_raw_with_profile,
    )

    service = SimpleNamespace(
        complete=AsyncMock(
            return_value=AICompletionResult(
                response      = {"choices": [{"message": {"content": "ok"}}]},
                profile       = "fallback-profile",
                provider      = "provider",
                model         = "actual-model",
                finish_reason = "stop",
                attempts      = 2,
            )
        )
    )
    response, used_profile = await chat_completions_raw_with_profile(
        secrets                = {"_ai": service, "_route": "chat"},
        messages               = [{"role": "user", "content": "hi"}],
        temperature            = 0.2,
        top_p                  = 0.9,
        max_tokens             = 32,
        timeout_seconds        = 1.0,
        max_retry              = 0,
        retry_interval_seconds = 0.0,
    )

    assert response["choices"][0]["message"]["content"] == "ok"
    assert used_profile == "fallback-profile"
    assert "model" not in service.complete.await_args.kwargs


@pytest.mark.asyncio
async def test_gateway_propagates_non_404_errors_without_retrying() -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from core.ai import AIRequestError
    from plugins.xiaoqing_chat.llm.gateway import (
        chat_completions_raw_with_profile,
    )

    service = SimpleNamespace(
        complete=AsyncMock(side_effect=AIRequestError("authentication", status=401))
    )
    with pytest.raises(AIRequestError, match="ai_authentication"):
        await chat_completions_raw_with_profile(
            secrets                = {"_ai": service, "_route": "chat"},
            messages               = [{"role": "user", "content": "hi"}],
            temperature            = 0.2,
            top_p                  = 0.9,
            max_tokens             = 32,
            timeout_seconds        = 1.0,
            max_retry              = 0,
            retry_interval_seconds = 0.0,
        )

    service.complete.assert_awaited_once()


@pytest.mark.asyncio
async def test_xiaoqing_gateway_delegates_retry_policy_to_core() -> None:
    from core.ai import AICompletionResult
    from plugins.xiaoqing_chat.llm.gateway import complete_raw

    service = SimpleNamespace(
        complete=AsyncMock(
            return_value=AICompletionResult(
                response      = {"choices": [{"message": {"content": "ok"}}]},
                profile       = "primary",
                provider      = "provider",
                model         = "model",
                finish_reason = "stop",
                attempts      = 1,
            )
        )
    )
    controls = LLMCallConfig(timeout_seconds=3.0, max_retry=2, retry_interval_seconds=0.5)
    await complete_raw(
        secrets     = {"_ai": service, "_route": "chat"},
        messages    = [{"role": "user", "content": "hi"}],
        temperature = 0.7,
        top_p       = 0.9,
        max_tokens  = 128,
        **controls.request_controls(),
    )

    kwargs = service.complete.await_args.kwargs
    assert kwargs["max_retry"] == 2
    assert kwargs["retry_interval_seconds"] == 0.5
    assert kwargs["timeout_seconds"] == 3.0
    assert kwargs["total_timeout_seconds"] == controls.total_timeout_seconds


@pytest.mark.asyncio
async def test_gateway_forwards_extra_payload_without_streaming() -> None:
    from core.ai import AICompletionResult
    from plugins.xiaoqing_chat.llm.gateway import complete_raw

    service = SimpleNamespace(
        complete=AsyncMock(
            return_value=AICompletionResult(
                response      = {"choices": [{"message": {"content": "ok"}}]},
                profile       = "primary",
                provider      = "provider",
                model         = "model",
                finish_reason = "stop",
                attempts      = 1,
            )
        )
    )
    messages = [{"role": "user", "content": "hi"}]

    await complete_raw(
        secrets                = {"_ai": service, "_route": "chat"},
        messages               = messages,
        temperature            = 0.7,
        top_p                  = 0.9,
        max_tokens             = 128,
        timeout_seconds        = 3.0,
        max_retry              = 0,
        retry_interval_seconds = 0.5,
        extra_payload          = {
            "thinking"        : {"type": "enabled"},
            "reasoning_effort": "high",
        },
    )

    kwargs = service.complete.await_args.kwargs
    assert kwargs["extra_payload"] == {
        "thinking"        : {"type": "enabled"},
        "reasoning_effort": "high",
    }
    assert service.complete.await_args.args[1] == messages


@pytest.mark.asyncio
async def test_xiaoqing_uses_safe_core_model_metadata(tmp_path) -> None:
    from core.ai import AIModelInfo
    from core.interfaces import PluginCapabilities
    from plugins.xiaoqing_chat.chat_runtime import ai_route_context
    from plugins.xiaoqing_chat.config.config import load_xiaoqing_chat_config
    from plugins.xiaoqing_chat.runtime_state import get_state

    state      = get_state()
    old_active = state.global_active_provider
    state.set_global_provider(None)
    try:
        config = {
            "plugins": {
                "xiaoqing_chat": {
                    "ai": {
                        "routes": {"chat": {"models": ["deepseek-flash"], "timeout_seconds": 23}},
                        "model_aliases": {"deepseek": "deepseek-flash"},
                    },
                }
            }
        }
        service = SimpleNamespace(
            list_models=lambda route, **kwargs: (
                AIModelInfo(
                    "deepseek-flash",
                    "deepseek",
                    "deepseek-v4-flash",
                    ("text",),
                ),
            )
        )
        from tests.helpers.settings_snapshot import with_settings_reader

        context = with_settings_reader(
            SimpleNamespace(
                config  = config,
                secrets = {"plugins": {"xiaoqing_chat": {"api_key": "<LEGACY_API_KEY>"}}},
                capabilities=PluginCapabilities(ai=service),
            )
        )

        secrets = ai_route_context(context)
        loaded  = load_xiaoqing_chat_config(
            context_config = config,
            plugin_dir     = tmp_path,
        )
    finally:
        state.set_global_provider(old_active)

    assert secrets["model"] == "deepseek-v4-flash"
    assert secrets["_profile"] == "deepseek-flash"
    assert secrets["_pinned_model"] is None
    assert "api_key" not in secrets and "api_base" not in secrets
    assert loaded.llm_config("chat").timeout_seconds == 23


@pytest.mark.asyncio
async def test_explicit_reasoning_route_ignores_chat_pin():
    from plugins.xiaoqing_chat.llm.gateway import complete_raw

    service = SimpleNamespace(complete=AsyncMock())
    await complete_raw(
        secrets  = {"_ai": service, "_route": "chat", "_pinned_model": "chatgpt"},
        route    = "reasoning",
        messages = [{"role": "user", "content": "plan"}],
    )
    assert service.complete.await_args.args[0] == "reasoning"
    assert service.complete.await_args.kwargs["pinned_model"] is None
    await complete_raw(
        secrets  = {"_ai": service, "_route": "chat", "_pinned_model": "chatgpt"},
        messages = [{"role": "user", "content": "chat"}],
    )
    assert service.complete.await_args.args[0] == "chat"
    assert service.complete.await_args.kwargs["pinned_model"] == "chatgpt"
