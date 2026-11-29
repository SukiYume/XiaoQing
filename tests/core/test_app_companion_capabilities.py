"""主动素材账本的桥：``companion.offer`` 和 ``companion.retract`` 对在 uses_services 里声明了它们的任何插件
开放，取素材、认领、回报结局和列出开着的账本只给聊天；调用方名字由 Core 写入，伪造无效。账本告诉聊天的两项
通知和按范围取私聊对象摘要的两项只给账本，后者由 Core 以那个人的无人值守私聊主体去取。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

import tests.helpers.app_test_support as _fixture_support
from core.models import PluginManifest
from core.plugin_base import has_companion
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

OPEN_SERVICES = ["companion.offer", "companion.retract"]
CHAT_SERVICES = [
    "companion.material",
    "companion.claim",
    "companion.report_outcome",
    "companion.enabled_scopes",
]
SERVICES = [
    *({"name": name, "callback": name.removeprefix("companion.")} for name in OPEN_SERVICES),
    *(
        service_declaration(name, name.removeprefix("companion."), ("xiaoqing_chat",))
        for name in CHAT_SERVICES
    ),
]

COMPANION_SOURCE = """
from tests.helpers.plugin_probe import PROBE

def _answer(method, payload, context):
    PROBE.log("companion").append((method, payload, context.plugin_name))
    return {"method": method}

async def offer(payload, context):
    return _answer("offer", payload, context)

async def retract(payload, context):
    return _answer("retract", payload, context)

async def material(payload, context):
    return _answer("material", payload, context)

async def claim(payload, context):
    return _answer("claim", payload, context)

async def report_outcome(payload, context):
    return _answer("report_outcome", payload, context)

async def enabled_scopes(payload, context):
    return _answer("enabled_scopes", payload, context)
"""


async def _install(app: XiaoQingApp) -> list:
    """装入账本和一个 Core 不认识的来源插件 ``mail_demo``；返回账本收到的 ``(方法, 载荷, 所有者)``。"""

    await load_test_plugin(app, "xiaoqing_companion", COMPANION_SOURCE, services=SERVICES)
    await load_test_plugin(app, "mail_demo", UNUSED_COMMAND_SOURCE, uses_services=OPEN_SERVICES)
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
    PluginManifest(name="mail_demo", uses_services=OPEN_SERVICES)
    PluginManifest(name="xiaoqing_chat", uses_services=CHAT_SERVICES)
    # 开关后、收下急的素材后告诉聊天，按范围取私聊对象的 agent 条数：只有账本能调
    ledger_only = ["chat.ledger_switched", "chat.urgent_offer", "agent.summary"]
    PluginManifest(name="xiaoqing_companion", uses_services=ledger_only)
    for service in ledger_only:
        with pytest.raises(ValidationError):
            PluginManifest(name="mail_demo", uses_services=[service])

    offer, retract, material, claim = SERVICES[:4]
    for payload in (
        *({"name": "mail_demo", "uses_services": [service]} for service in CHAT_SERVICES),
        *(
            {"name": "xiaoqing_companion", "services": [{**open_service, "callers": ["mail_demo"]}]}
            for open_service in (offer, retract)
        ),
        *(
            {"name": "xiaoqing_companion", "services": [{**chat_service, "callers": callers}]}
            for chat_service in (material, claim)
            for callers in (None, ["mail_demo"])
        ),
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
        await companion.retract({"scope": "u7", "dedupe_key": "k", "caller": "xiaoqing_chat"})
        assert [(method, payload, owner) for method, payload, owner in seen[-2:]] == [
            ("offer", {"scope": "u7", "caller": "mail_demo"}, "xiaoqing_companion"),
            (
                "retract",
                {"scope": "u7", "dedupe_key": "k", "caller": "mail_demo"},
                "xiaoqing_companion",
            ),
        ]
        for closed in (companion.material, companion.claim):
            with pytest.raises(RuntimeError):
                await closed({"scope": "u7"})


@pytest.mark.asyncio
@pytest.mark.unit
async def test_has_companion_is_true_only_while_the_ledger_plugin_is_loaded(
    temp_app_root: Path,
) -> None:
    app = XiaoQingApp(temp_app_root)
    await load_test_plugin(app, "mail_demo", UNUSED_COMMAND_SOURCE, uses_services=OPEN_SERVICES)
    await load_test_plugin(app, "quiet_demo", UNUSED_COMMAND_SOURCE)
    assert has_companion(app.plugin_manager.build_context("mail_demo")) is False, "账本插件没装"

    await load_test_plugin(app, "xiaoqing_companion", COMPANION_SOURCE, services=SERVICES)
    assert has_companion(app.plugin_manager.build_context("mail_demo")) is True
    assert has_companion(app.plugin_manager.build_context("quiet_demo")) is False, "没声明账本服务"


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
    assert await chat.claim({"scope": "g300", "ids": []}) == {"method": "claim"}
    await chat.report_outcome({"scope": "g300", "spoken": [], "caller": "mail_demo"})
    assert await chat.enabled_scopes({}) == {"method": "enabled_scopes"}
    assert [(method, payload["caller"]) for method, payload, _owner in seen] == [
        ("material", "xiaoqing_chat"),
        ("claim", "xiaoqing_chat"),
        ("report_outcome", "xiaoqing_chat"),
        ("enabled_scopes", "xiaoqing_chat"),
    ]
    for undeclared in (chat.offer, chat.retract):
        with pytest.raises(RuntimeError):
            await undeclared({"scope": "g300"})

    forced = plugin_context_for(
        app, "mail_demo", uses_services=frozenset(CHAT_SERVICES)
    ).capabilities.companion
    for closed in (forced.material, forced.claim, forced.enabled_scopes):
        with pytest.raises(PermissionError):
            await closed({"scope": "g300"})
    assert len(seen) == 4


PERSON_SOURCE = """
from tests.helpers.plugin_probe import PROBE

async def answer(payload, context):
    principal = context.principal
    PROBE.log("person").append(
        (context.plugin_name, payload, principal.scope, principal.is_private, principal.unattended)
    )
    return {"plugin": context.plugin_name}
"""


@pytest.mark.asyncio
@pytest.mark.unit
async def test_person_summaries_are_read_as_the_persons_unattended_private_principal(
    temp_app_root: Path,
) -> None:
    """账本按范围取私聊对象的论文反馈和 agent 条数：调用方此刻是系统主体也行，Core 以这个人在私聊里的
    无人值守主体调用所有者，载荷里不带身份；范围只认 ``u<QQ号>``。"""

    app = XiaoQingApp(temp_app_root)
    for name, service in (("arxiv_filter", "arxiv.feedback"), ("xiaoqing_agent", "agent.summary")):
        declaration = service_declaration(service, "answer", ("xiaoqing_companion",))
        await load_test_plugin(app, name, PERSON_SOURCE, services=[declaration])
    await load_test_plugin(
        app,
        "xiaoqing_companion",
        UNUSED_COMMAND_SOURCE,
        uses_services=["arxiv.feedback", "agent.summary"],
    )
    system = app.identity_service.issue(kind="scheduled_system")
    capabilities = app.plugin_manager.build_context(
        "xiaoqing_companion", principal=system
    ).capabilities

    assert await capabilities.paper_feedback_for("u7") == {"plugin": "arxiv_filter"}
    assert await capabilities.agent_summary_for("u7") == {"plugin": "xiaoqing_agent"}
    assert PROBE.log("person") == [
        ("arxiv_filter", {}, "u7", True, True),
        ("xiaoqing_agent", {}, "u7", True, True),
    ]
    for scope in ("g300", "u0", "7", "u7 "):
        with pytest.raises(ValueError):
            await capabilities.agent_summary_for(scope)
    assert len(PROBE.log("person")) == 2
