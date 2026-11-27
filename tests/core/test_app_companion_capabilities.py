"""主动素材账本的桥：``companion.offer`` 对在 uses_services 里声明了它的任何插件开放，其余三项只给聊天；
调用方名字由 Core 写入，伪造无效。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

import tests.helpers.app_test_support as _fixture_support
from core.models import PluginManifest
from tests.helpers.app_test_support import (
    PROBE,
    UNUSED_COMMAND_SOURCE,
    XiaoQingApp,
    load_test_plugin,
    plugin_context_for,
    service_declaration,
    user_principal,
)
from tests.helpers.paths import REPOSITORY_ROOT

temp_app_root                               = _fixture_support.temp_app_root
_isolate_process_global_plugin_import_state = (
    _fixture_support._isolate_process_global_plugin_import_state
)

SERVICES = [
    {"name": "companion.offer", "callback": "offer"},
    service_declaration("companion.material", "material", ("xiaoqing_chat",)),
    service_declaration("companion.report_outcome", "report_outcome", ("xiaoqing_chat",)),
    service_declaration("companion.enabled_scopes", "enabled_scopes", ("xiaoqing_chat",)),
]
CHAT_SERVICES = ["companion.material", "companion.report_outcome", "companion.enabled_scopes"]

COMPANION_SOURCE = """
from tests.helpers.plugin_probe import PROBE

def _answer(method, payload, context):
    PROBE.log("companion").append((method, payload, context.plugin_name))
    return {"method": method}

async def offer(payload, context):
    return _answer("offer", payload, context)

async def material(payload, context):
    return _answer("material", payload, context)

async def report_outcome(payload, context):
    return _answer("report_outcome", payload, context)

async def enabled_scopes(payload, context):
    return _answer("enabled_scopes", payload, context)
"""


async def _install(app: XiaoQingApp) -> list:
    """装入账本和一个 Core 不认识的来源插件 ``mail_demo``；返回账本收到的 ``(方法, 载荷, 所有者)``。"""

    await load_test_plugin(app, "xiaoqing_companion", COMPANION_SOURCE, services=SERVICES)
    await load_test_plugin(
        app, "mail_demo", UNUSED_COMMAND_SOURCE, uses_services=["companion.offer"]
    )
    return PROBE.log("companion")


@pytest.mark.unit
def test_offer_is_open_to_declaring_plugins_and_the_others_stay_closed() -> None:
    shipped = json.loads(
        (REPOSITORY_ROOT / "plugins" / "xiaoqing_companion" / "plugin.json").read_text("utf-8")
    )
    assert PluginManifest.model_validate(shipped).services
    assert PluginManifest(name="xiaoqing_companion", services=SERVICES).services
    for source in ("arxiv_filter", "ads_paper", "codex", "pendo"):
        manifest = json.loads(
            (REPOSITORY_ROOT / "plugins" / source / "plugin.json").read_text("utf-8")
        )
        assert "companion.offer" in PluginManifest.model_validate(manifest).uses_services, source
    PluginManifest(name="mail_demo", uses_services=["companion.offer"])
    PluginManifest(name="xiaoqing_chat", uses_services=CHAT_SERVICES)
    # 开关后告诉聊天只有账本能调
    PluginManifest(name="xiaoqing_companion", uses_services=["chat.ledger_switched"])
    with pytest.raises(ValidationError):
        PluginManifest(name="mail_demo", uses_services=["chat.ledger_switched"])

    offer, material, _report, _scopes = SERVICES
    for payload in (
        *({"name": "mail_demo", "uses_services": [service]} for service in CHAT_SERVICES),
        {"name": "xiaoqing_companion", "services": [{**offer, "callers": ["mail_demo"]}]},
        {"name": "xiaoqing_companion", "services": [{**material, "callers": None}]},
        {"name": "xiaoqing_companion", "services": [{**material, "callers": ["mail_demo"]}]},
        {"name": "mail_demo", "services": [offer]},
    ):
        with pytest.raises(ValidationError):
            PluginManifest.model_validate(payload)


@pytest.mark.asyncio
@pytest.mark.unit
async def test_declaring_plugin_offers_with_the_caller_core_writes(temp_app_root: Path) -> None:
    app  = XiaoQingApp(temp_app_root)
    seen = await _install(app)

    for principal in (user_principal(app, 7), app.identity_service.issue(kind="scheduled_system")):
        companion = app.plugin_manager.build_context(
            "mail_demo", principal.user_id, None, None, principal
        ).capabilities.companion
        assert companion is not None
        assert await companion.offer({"scope": "u7", "caller": "xiaoqing_chat"}) == {
            "method": "offer"
        }
        method, payload, owner = seen[-1]
        assert (method, owner) == ("offer", "xiaoqing_companion")
        assert payload == {"scope": "u7", "caller": "mail_demo"}
        with pytest.raises(RuntimeError):
            await companion.material({"scope": "u7"})


@pytest.mark.asyncio
@pytest.mark.unit
async def test_undeclared_plugin_gets_no_capability_and_core_refuses_its_calls(
    temp_app_root: Path,
) -> None:
    app  = XiaoQingApp(temp_app_root)
    seen = await _install(app)
    await load_test_plugin(app, "quiet_demo", UNUSED_COMMAND_SOURCE)
    assert app.plugin_manager.build_context("quiet_demo").capabilities.companion is None

    # 上下文里硬塞进声明也没用：Core 按它当前加载的 plugin.json 判断，没声明就拒绝
    forced = plugin_context_for(
        app, "quiet_demo", uses_services=frozenset({"companion.offer"})
    ).capabilities.companion
    with pytest.raises(PermissionError):
        await forced.offer({"scope": "u7"})
    assert seen == []


@pytest.mark.asyncio
@pytest.mark.unit
async def test_material_outcomes_and_switches_only_answer_xiaoqing_chat(
    temp_app_root: Path,
) -> None:
    app  = XiaoQingApp(temp_app_root)
    seen = await _install(app)
    await load_test_plugin(app, "xiaoqing_chat", UNUSED_COMMAND_SOURCE, uses_services=CHAT_SERVICES)

    chat = app.plugin_manager.build_context("xiaoqing_chat").capabilities.companion
    assert await chat.material({"scope": "g300"}) == {"method": "material"}
    await chat.report_outcome({"scope": "g300", "spoken": [], "caller": "mail_demo"})
    assert await chat.enabled_scopes({}) == {"method": "enabled_scopes"}
    assert [(method, payload["caller"]) for method, payload, _owner in seen] == [
        ("material", "xiaoqing_chat"),
        ("report_outcome", "xiaoqing_chat"),
        ("enabled_scopes", "xiaoqing_chat"),
    ]
    with pytest.raises(RuntimeError):
        await chat.offer({"scope": "g300"})

    forced = plugin_context_for(
        app, "mail_demo", uses_services=frozenset(CHAT_SERVICES)
    ).capabilities.companion
    with pytest.raises(PermissionError):
        await forced.material({"scope": "g300"})
    with pytest.raises(PermissionError):
        await forced.enabled_scopes({})
    assert len(seen) == 3
