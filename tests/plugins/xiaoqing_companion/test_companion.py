"""主动素材账本：开关与权限、开关后告诉聊天、主文件坏了时的恢复、开着的账本有哪些、收素材的约定、上限、
过期、排序、结局统计、人和群各一本、忘掉一本、status 汇总各插件为同一个范围记着的东西。

经真实加载路径装入随仓库发行的插件。递素材的是 Core 不认识的两个来源插件 ``mail_demo`` 和
``calendar_demo``，取素材、回报结局的是只声明了这两项的 ``xiaoqing_chat`` 替身；命令按真实身份
经 Core 的命令路由执行。依赖时间的规则直接调账本函数并给定时刻。
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

import pytest

import tests.helpers.app_test_support as _fixture_support
from plugins.xiaoqing_companion import ledger
from plugins.xiaoqing_companion.config import parse_companion_config
from tests.helpers.app_test_support import (
    PROBE,
    UNUSED_COMMAND_SOURCE,
    XiaoQingApp,
    load_shipped_plugin,
    load_test_plugin,
    service_declaration,
    set_app_config,
    user_principal,
)
from tests.helpers.assertions import logged_events

temp_app_root                               = _fixture_support.temp_app_root
_isolate_process_global_plugin_import_state = (
    _fixture_support._isolate_process_global_plugin_import_state
)

ME     = 10001  # 私聊里的普通用户
FRIEND = 10002  # 另一个普通用户
MEMBER = 10003  # 群里的普通成员
ADMIN  = 12345  # 测试配置里的 Bot 管理员
GROUP  = 20001
NOW    = 1_800_000_000.0  # 直接调账本函数时的“现在”，Unix 秒
HOUR   = 3600.0


async def _app(temp_app_root: Path, options: dict[str, Any] | None = None) -> XiaoQingApp:
    """装好账本、两个来源插件和聊天替身；``options`` 是 ``plugins.xiaoqing_companion`` 的配置。"""

    app = XiaoQingApp(temp_app_root)
    set_app_config(app, plugins={"xiaoqing_companion": options or {}})
    await load_shipped_plugin(app, "xiaoqing_companion")
    for source in ("mail_demo", "calendar_demo"):
        await load_test_plugin(
            app, source, UNUSED_COMMAND_SOURCE, uses_services=["companion.offer"]
        )
    await load_test_plugin(
        app,
        "xiaoqing_chat",
        UNUSED_COMMAND_SOURCE,
        uses_services=[
            "companion.material",
            "companion.report_outcome",
            "companion.enabled_scopes",
        ],
    )
    return app


def _companion(app: XiaoQingApp, plugin: str) -> Any:
    """``plugin`` 在定时任务里拿到的账本能力。"""

    system = app.identity_service.issue(kind="scheduled_system")
    return app.plugin_manager.build_context(plugin, principal=system).capabilities.companion


async def _say(
    app: XiaoQingApp, text: str, user_id: int, group_id: int | None = None, role: str = "member"
) -> str:
    """以 ``user_id`` 的身份发一条命令（群里带上群内身份），返回回复的文字。"""

    reply = await app.dispatcher.run_command_text(
        text, user_id=user_id, group_id=group_id, request_id=None, group_role=role
    )
    return "".join(str(segment["data"].get("text", "")) for segment in reply)


def _offer(scope: str, key: str) -> dict[str, Any]:
    """一条只带必填字段的素材；用例按需要用 ``{**_offer(...), 字段: 值}`` 补上别的字段。"""

    return {"scope": scope, "kind": "reply_needed", "title": f"邮件 {key}", "dedupe_key": key}


async def _ids(chat: Any, scope: str) -> list[str]:
    return [item["id"] for item in (await chat.material({"scope": scope}))["offers"]]


@pytest.mark.asyncio
async def test_ledgers_start_off_and_drop_what_is_offered(temp_app_root: Path) -> None:
    app  = await _app(temp_app_root)
    mail = _companion(app, "mail_demo")
    chat = _companion(app, "xiaoqing_chat")

    assert await mail.offer(_offer(f"u{ME}", "m1")) == {"accepted": False, "reason": "off"}
    assert await chat.material({"scope": f"u{ME}"}) == {"enabled": False, "offers": []}
    assert "账本 u10001：关着（按配置的默认）" in await _say(app, "/companion", ME)

    await _say(app, "/companion on", ME)
    after = await chat.material({"scope": f"u{ME}"})
    assert after == {"enabled": True, "offers": []}, "关着时递来的不会留下"


@pytest.mark.asyncio
async def test_default_on_comes_from_config_and_an_own_switch_wins(
    temp_app_root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    app  = await _app(temp_app_root, {"default_on": [f"u{ME}", "123456789"]})
    chat = _companion(app, "xiaoqing_chat")

    assert (await chat.material({"scope": f"u{ME}"}))["enabled"] is True
    assert (await chat.material({"scope": f"u{FRIEND}"}))["enabled"] is False
    (warning,) = logged_events(caplog, "config.default_on_invalid")[-1:]
    assert warning.fields["invalid_count"] == 1, "写错的范围对不上任何账本，要让部署者看到"

    assert "关上了" in await _say(app, "/companion off", ME)
    assert (await chat.material({"scope": f"u{ME}"}))["enabled"] is False
    status = await _say(app, "/companion status", ME)
    assert "账本 u10001：关着" in status and "按配置的默认" not in status
    await _say(app, "/主动 开", ME)
    assert (await chat.material({"scope": f"u{ME}"}))["enabled"] is True


@pytest.mark.asyncio
async def test_enabled_scopes_lists_default_on_and_switched_on_ledgers(temp_app_root: Path) -> None:
    app  = await _app(temp_app_root, {"default_on": [f"u{ME}", f"g{GROUP}"]})
    chat = _companion(app, "xiaoqing_chat")
    assert await chat.enabled_scopes({}) == {"scopes": [f"g{GROUP}", f"u{ME}"]}

    await _say(app, "/companion off", ME)
    await _say(app, "/companion on", FRIEND)
    assert await chat.enabled_scopes({}) == {"scopes": [f"g{GROUP}", f"u{FRIEND}"]}
    await _say(app, "/companion off", FRIEND)
    assert await chat.enabled_scopes({}) == {"scopes": [f"g{GROUP}"]}


@pytest.mark.asyncio
async def test_who_may_view_and_switch_which_ledger(temp_app_root: Path) -> None:
    app  = await _app(temp_app_root)
    chat = _companion(app, "xiaoqing_chat")

    async def enabled(scope: str) -> bool:
        return bool((await chat.material({"scope": scope}))["enabled"])

    # 私聊里每个人开关自己的，不能动别人的
    assert "打开了" in await _say(app, "/companion on", ME)
    assert "只有 Bot 管理员" in await _say(app, f"/companion off u{ME}", FRIEND)
    assert "只有 Bot 管理员" in await _say(app, f"/companion status u{ME}", FRIEND)
    assert await enabled(f"u{ME}") and not await enabled(f"u{FRIEND}")

    # 群里成员能看本群的，开关要群主、群管理员或 Bot 管理员
    assert "账本 g20001：关着" in await _say(app, "/companion", MEMBER, GROUP)
    assert "群主、群管理员或 Bot 管理员" in await _say(app, "/companion on", MEMBER, GROUP)
    assert not await enabled(f"g{GROUP}")
    assert "打开了" in await _say(app, "/companion on", MEMBER, GROUP, "admin")
    assert "关上了" in await _say(app, "/companion off", MEMBER, GROUP, "owner")
    assert "打开了" in await _say(app, "/companion on", ADMIN, GROUP)
    assert await enabled(f"g{GROUP}")

    # Bot 管理员在私聊里可以写范围管任何一本，在群里不能把别的账本带进来
    assert "账本 u10001：开着" in await _say(app, f"/companion status u{ME}", ADMIN)
    assert "关上了" in await _say(app, f"/companion off g{GROUP}", ADMIN)
    assert not await enabled(f"g{GROUP}")
    assert "只有 Bot 管理员" in await _say(app, f"/companion status u{ME}", ADMIN, GROUP)
    assert "范围写成" in await _say(app, "/companion status global", ADMIN)
    assert "/companion on" in await _say(app, "/companion maybe", ME)


# 聊天替身：记下账本经 chat.ledger_switched 告诉它的开关。
SWITCH_STUB = """
from tests.helpers.plugin_probe import PROBE

async def ledger_switched(payload, context):
    PROBE.log("switched").append((payload["scope"], payload["on"]))
"""


@pytest.mark.asyncio
async def test_every_switch_tells_chat_and_still_works_without_chat(temp_app_root: Path) -> None:
    app = await _app(temp_app_root)
    await load_test_plugin(
        app,
        "xiaoqing_chat",
        SWITCH_STUB,
        services=[
            service_declaration("chat.ledger_switched", "ledger_switched", ("xiaoqing_companion",))
        ],
    )
    await load_test_plugin(app, "pendo", UNUSED_COMMAND_SOURCE, uses_services=["companion.switch"])

    # 命令（自己的、Bot 管理员写了范围的）和 Pendo Web 的开关都告诉聊天：哪本账、开关后的状态
    await _say(app, "/companion on", ME)
    await _say(app, f"/companion off g{GROUP}", ADMIN)
    web = app.plugin_manager.build_context("pendo", ME, None, None, user_principal(app, ME))
    assert (await web.capabilities.companion.switch({"on": False}))["enabled"] is False
    assert PROBE.log("switched") == [(f"u{ME}", True), (f"g{GROUP}", False), (f"u{ME}", False)]

    # 聊天不在时开关照样生效
    await app.plugin_manager.unload_plugin("xiaoqing_chat")
    assert "打开了" in await _say(app, "/companion on", ME)
    assert "账本 u10001：开着" in await _say(app, "/companion", ME)
    assert len(PROBE.log("switched")) == 3


@pytest.mark.asyncio
async def test_a_damaged_ledger_file_recovers_the_last_switch(temp_app_root: Path) -> None:
    app  = await _app(temp_app_root)
    mail = _companion(app, "mail_demo")
    chat = _companion(app, "xiaoqing_chat")
    path = (
        app.plugin_manager.build_context("xiaoqing_companion").data_dir / "ledgers" / f"u{ME}.json"
    )

    # 开着时收过素材、之后关上：主文件坏了按备份恢复，开关仍是最后设的“关”
    await _say(app, "/companion on", ME)
    kept = (await mail.offer(_offer(f"u{ME}", "m1")))["id"]
    await _say(app, "/companion off", ME)
    path.write_text("{", encoding="utf-8")
    assert await chat.material({"scope": f"u{ME}"}) == {"enabled": False, "offers": []}
    assert await chat.enabled_scopes({}) == {"scopes": []}

    # 再打开：关着之前收下的素材还在
    await _say(app, "/companion on", ME)
    path.write_text("{", encoding="utf-8")
    assert await _ids(chat, f"u{ME}") == [kept]


@pytest.mark.asyncio
async def test_offer_contract_dedupes_per_source_and_answers_malformed_fields(
    temp_app_root: Path,
) -> None:
    app      = await _app(temp_app_root, {"default_on": [f"u{ME}"]})
    mail     = _companion(app, "mail_demo")
    calendar = _companion(app, "calendar_demo")
    chat     = _companion(app, "xiaoqing_chat")

    first = await mail.offer(
        {**_offer(f"u{ME}", "m1"), "caller": "xiaoqing_chat", "detail": "进度"}
    )
    again = await mail.offer({**_offer(f"u{ME}", "m1"), "title": "换了标题"})
    other = await calendar.offer(_offer(f"u{ME}", "m1"))
    assert first["accepted"] is True
    assert again == {"accepted": False, "reason": "duplicate", "id": first["id"]}
    assert other["accepted"] is True, "去重按（来源插件, dedupe_key）"

    offers = (await chat.material({"scope": f"u{ME}"}))["offers"]
    assert [(item["source"], item["title"]) for item in offers] == [
        ("mail_demo", "邮件 m1"),
        ("calendar_demo", "邮件 m1"),
    ], "来源是 Core 写的调用方，载荷里伪造的无效"
    assert offers[0]["detail"] == "进度" and offers[0]["importance"] == 0.5

    # 递错了的回一个说明，不抛异常：账本的熔断不会被一个写错的来源触发，别的来源照常能递
    for bad in (
        {"title": ""},
        {"dedupe_key": "x" * 201},
        {"kind": 7},
        {"importance": 1.5},
        {"importance": True},
        {"due_at": "明天"},
        {"expires_at": float("inf")},
        {"scope": "global"},
    ):
        answer = await mail.offer({**_offer(f"u{ME}", "bad"), **bad})
        assert set(answer) == {"error"}, bad
    late = await calendar.offer({**_offer(f"u{ME}", "late"), "expires_at": 1.0})
    assert late == {"accepted": False, "reason": "expired"}
    assert len(await _ids(chat, f"u{ME}")) == 2

    # 说过的离开收件箱后仍算重复：来源的定时任务每一轮都会再递同一件事
    await chat.report_outcome({"scope": f"u{ME}", "spoken": [first["id"]]})
    repeat = await mail.offer(_offer(f"u{ME}", "m1"))
    assert repeat == {"accepted": False, "reason": "duplicate", "id": first["id"]}

    # 过了保留期就不再记得说过，再递来的照常收下
    cfg       = parse_companion_config({"default_on": [f"u{ME}"]})
    directory = app.plugin_manager.build_context("xiaoqing_companion").data_dir / "ledgers"
    payload   = {**_offer(f"u{ME}", "m1"), "caller": "mail_demo"}
    later     = time.time() + ledger.SPOKEN_KEEP_SECONDS + HOUR
    assert ledger.offer(directory, cfg, payload, later)["accepted"] is True


@pytest.mark.asyncio
async def test_each_source_has_a_daily_cap_and_the_inbox_keeps_the_best(
    temp_app_root: Path,
) -> None:
    options  = {"default_on": [f"u{ME}"], "max_offers_per_source_per_day": 2, "max_inbox_offers": 3}
    app      = await _app(temp_app_root, options)
    mail     = _companion(app, "mail_demo")
    calendar = _companion(app, "calendar_demo")
    chat     = _companion(app, "xiaoqing_chat")

    low  = await mail.offer({**_offer(f"u{ME}", "m1"), "importance": 0.2})
    mid  = await mail.offer({**_offer(f"u{ME}", "m2"), "importance": 0.3})
    over = await mail.offer({**_offer(f"u{ME}", "m3"), "importance": 0.9})
    assert over == {"accepted": False, "reason": "daily_limit"}

    top    = await calendar.offer({**_offer(f"u{ME}", "c1"), "importance": 0.9})
    second = await calendar.offer({**_offer(f"u{ME}", "c2"), "importance": 0.8})
    assert second["accepted"] is True, "收件箱满了时排在最后的那条让位"
    assert await _ids(chat, f"u{ME}") == [top["id"], second["id"], mid["id"]]
    assert low["id"] not in await _ids(chat, f"u{ME}")

    tail = await mail.offer({**_offer(f"u{ME}", "m4"), "importance": 0.1})
    assert tail == {"accepted": False, "reason": "inbox_full"}, "新来的排在最后就不收"


@pytest.mark.asyncio
async def test_outcomes_count_spoken_and_engaged_per_source_and_kind(
    temp_app_root: Path,
) -> None:
    scope = f"g{GROUP}"
    app   = await _app(temp_app_root, {"default_on": [scope]})
    mail  = _companion(app, "mail_demo")
    chat  = _companion(app, "xiaoqing_chat")

    first  = (await mail.offer(_offer(scope, "m1")))["id"]
    second = (await mail.offer(_offer(scope, "m2")))["id"]
    other  = (await mail.offer({**_offer(scope, "m3"), "kind": "digest"}))["id"]

    said = await chat.report_outcome({"scope": scope, "spoken": [first, second, "nope"]})
    assert said == {"enabled": True, "spoken": 2, "engaged": 0}
    assert await _ids(chat, scope) == [other], "说过的离开收件箱"
    heard = await chat.report_outcome({"scope": scope, "engaged": [first, other]})
    assert heard == {"enabled": True, "spoken": 0, "engaged": 1}, "没说过的不算有人接"
    again = await chat.report_outcome({"scope": scope, "spoken": [first], "engaged": [first]})
    assert again == {"enabled": True, "spoken": 0, "engaged": 0}, "重复报不计"
    wrong = await chat.report_outcome({"scope": scope, "spoken": first})
    assert set(wrong) == {"error"}

    status = await _say(app, "/companion status", MEMBER, GROUP)
    assert "mail_demo · reply_needed：说了 2 次，有人接 1 次" in status
    assert "还没说的素材 1 条" in status

    await _say(app, "/companion off", ADMIN, GROUP)
    muted = await chat.report_outcome({"scope": scope, "engaged": [second]})
    assert muted == {"enabled": False, "spoken": 0, "engaged": 0}, "关着时不统计"


@pytest.mark.asyncio
async def test_person_and_group_ledgers_never_mix(temp_app_root: Path) -> None:
    scopes = [f"u{ME}", f"u{FRIEND}", f"g{GROUP}"]
    app    = await _app(temp_app_root, {"default_on": scopes})
    mail   = _companion(app, "mail_demo")
    chat   = _companion(app, "xiaoqing_chat")

    offered = {scope: (await mail.offer(_offer(scope, "same-key")))["id"] for scope in scopes}
    for scope in scopes:
        assert await _ids(chat, scope) == [offered[scope]]
    wrong = await chat.report_outcome({"scope": f"g{GROUP}", "spoken": [offered[f"u{ME}"]]})
    assert wrong["spoken"] == 0, "一本账的编号在另一本里不认"
    assert await _ids(chat, f"u{ME}") == [offered[f"u{ME}"]]


@pytest.mark.asyncio
async def test_forget_deletes_exactly_one_ledger(temp_app_root: Path) -> None:
    app     = await _app(temp_app_root)
    module  = app.plugin_manager.get("xiaoqing_companion").module
    context = app.plugin_manager.build_context("xiaoqing_companion")
    mail    = _companion(app, "mail_demo")
    chat    = _companion(app, "xiaoqing_chat")
    await _say(app, "/companion on", ME)
    await _say(app, "/companion on", ADMIN, GROUP)
    await mail.offer(_offer(f"u{ME}", "m1"))
    kept = (await mail.offer(_offer(f"g{GROUP}", "m1")))["id"]

    await module.forget(f"u{ME}", context)
    assert await chat.material({"scope": f"u{ME}"}) == {"enabled": False, "offers": []}
    assert "关着（按配置的默认）" in await _say(app, "/companion", ME)
    assert await _ids(chat, f"g{GROUP}") == [kept]
    for scope in ("global", "../g20001", "u0"):
        with pytest.raises(ValueError):
            await module.forget(scope, context)


# /companion status 取的四个来源的替身：都按 Core 签发的主体回答，看得出拿到的是谁的那份。
MEMORY_STUB = """
async def page(payload, context):
    scope = payload["principal_scope"]
    return {"version": 1, "scope": scope, "page": f"《{scope} 的页》"}
"""
ARXIV_STUB = """
async def feedback_summary(payload, context):
    if context.principal.scope != "u10001":
        raise RuntimeError("feedback file is unreadable")
    return {"relevant": 3, "irrelevant": 1}
"""
CHAT_STUB = """
async def rhythm(payload, context):
    return {"messages": 300, "hours": [9, 21, 22, 23]}
"""
AGENT_STUB = """
from tests.helpers.plugin_probe import PROBE

async def overview(payload, context):
    PROBE.log("agent").append(context.principal.scope)
    return {
        "running"  : [],
        "recent"   : [],
        "approvals": [{"id": "a1", "what": "[a1]（写入） /companion off", "expires_at": 1.0}],
        "schedules": [{"id": "s1", "task": "查新文章", "next_run_at": 1800000000.0, "repeat": ""}],
    }
"""


async def _app_with_sources(temp_app_root: Path) -> XiaoQingApp:
    """账本加上记忆、论文筛选、聊天和 agent 的替身，各自导出 /companion status 要的那项服务。"""

    app = XiaoQingApp(temp_app_root)
    await load_shipped_plugin(app, "xiaoqing_companion")
    for name, source, service, callback in (
        ("xiaoqing_memory", MEMORY_STUB, "memory.page", "page"),
        ("arxiv_filter", ARXIV_STUB, "arxiv.feedback", "feedback_summary"),
        ("xiaoqing_chat", CHAT_STUB, "chat.rhythm", "rhythm"),
        ("xiaoqing_agent", AGENT_STUB, "agent.overview", "overview"),
    ):
        callers = (
            ["pendo", "xiaoqing_companion"]
            if name in {"xiaoqing_memory", "xiaoqing_agent"}
            else ["xiaoqing_companion"]
        )
        await load_test_plugin(
            app,
            name,
            source,
            services=[{"name": service, "callback": callback, "callers": callers}],
        )
    return app


@pytest.mark.asyncio
async def test_status_gathers_what_each_plugin_keeps_for_the_callers_own_scope(
    temp_app_root: Path,
) -> None:
    app = await _app_with_sources(temp_app_root)

    mine = await _say(app, "/companion status", ME)
    assert mine.startswith("《u10001 的页》"), "记忆页原样放在最前"
    for line in (
        "账本 u10001：关着（按配置的默认），还没说的素材 0 条",
        "论文反馈：相关 3 篇，不相关 1 篇",
        "节律：通常 9–10 点、21–24 点有人在（按 300 条消息）",
        "定时任务：1 条，最近一条",
        "等你点头的事：1 件",
    ):
        assert line in mine, line

    # 群里看的是本群的；agent 的那份只在私聊里给。取不到的来源（这里论文反馈出错）这一段不显示
    group = await _say(app, "/companion status", MEMBER, GROUP)
    assert group.startswith("《g20001 的页》") and "节律" in group
    assert "论文反馈" not in group and "定时任务" not in group
    assert "论文反馈" not in await _say(app, "/companion status", FRIEND)
    assert PROBE.log("agent") == [f"u{ME}", f"u{FRIEND}"]

    # Bot 管理员看别人的账本时只有账本：别的插件只给发命令的人自己的那份
    other = await _say(app, f"/companion status u{ME}", ADMIN)
    assert other == "账本 u10001：关着（按配置的默认），还没说的素材 0 条"


def test_ranking_puts_near_due_first_then_weighs_importance_by_outcomes(tmp_path: Path) -> None:
    cfg = parse_companion_config({"default_on": [f"u{ME}"]})

    def offer(key: str, kind: str, importance: float, due_at: float | None) -> str:
        fields  = {"kind": kind, "importance": importance, "due_at": due_at, "caller": "mail_demo"}
        payload = {**_offer(f"u{ME}", key), **fields}
        return str(ledger.offer(tmp_path, cfg, payload, NOW)["id"])

    def order(now: float) -> list[str]:
        offers = ledger.material(tmp_path, cfg, {"scope": f"u{ME}"}, now)["offers"]
        return [item["id"] for item in offers]

    paper   = offer("p1", "paper", 0.6, None)
    meeting = offer("s1", "schedule", 0.1, NOW + HOUR)
    overdue = offer("t1", "todo", 0.1, NOW - HOUR)
    later   = offer("s2", "schedule", 0.4, NOW + 10 * HOUR)
    assert order(NOW) == [overdue, meeting, paper, later]

    # 论文类说了四次都没人接，比例降到 1/6：同样的重要度排到不急的日程后面
    spoken = [offer(f"p{n}", "paper", 0.6, None) for n in range(2, 6)]
    ledger.report_outcome(tmp_path, cfg, {"scope": f"u{ME}", "spoken": spoken}, NOW)
    assert order(NOW) == [overdue, meeting, later, paper]

    # 九小时后不急的那条也临近了
    assert order(NOW + 9 * HOUR)[:3] == [overdue, meeting, later]


def test_expiry_daily_window_and_verdict_wait_follow_the_clock(tmp_path: Path) -> None:
    cfg   = parse_companion_config({"default_on": [f"u{ME}"], "max_offers_per_source_per_day": 1})
    scope = {"scope": f"u{ME}"}

    def offer(source: str, key: str, now: float, expires_at: float | None) -> dict[str, Any]:
        payload = {**_offer(f"u{ME}", key), "expires_at": expires_at, "caller": source}
        return ledger.offer(tmp_path, cfg, payload, now)

    def ids(now: float) -> list[str]:
        return [item["id"] for item in ledger.material(tmp_path, cfg, scope, now)["offers"]]

    short = offer("calendar_demo", "c1", NOW, NOW + HOUR)["id"]
    assert ids(NOW + HOUR / 2) == [short]
    assert ids(NOW + 2 * HOUR) == [], "过期的去掉"

    # 过期之后原样再递一次就知道说没说：没说过的回 expired，说过的回 duplicate
    told = offer("notes_demo", "n1", NOW, NOW + HOUR)["id"]
    ledger.report_outcome(tmp_path, cfg, {**scope, "spoken": [told]}, NOW + HOUR / 2)
    assert offer("calendar_demo", "c1", NOW + 2 * HOUR, NOW + HOUR)["reason"] == "expired"
    assert offer("notes_demo", "n1", NOW + 2 * HOUR, NOW + HOUR) == {
        "accepted": False,
        "reason"  : "duplicate",
        "id"      : told,
    }

    first = offer("mail_demo", "m1", NOW, None)["id"]
    assert offer("mail_demo", "m2", NOW + 23 * HOUR, None)["reason"] == "daily_limit"
    later = offer("mail_demo", "m3", NOW + 25 * HOUR, None)["id"]
    assert ids(NOW + 25 * HOUR) == [first, later], "每个来源每天的上限按最近 24 小时算"

    said = ledger.report_outcome(
        tmp_path, cfg, {**scope, "spoken": [first, later]}, NOW + 26 * HOUR
    )
    assert said["spoken"] == 2
    heard = ledger.report_outcome(tmp_path, cfg, {**scope, "engaged": [first]}, NOW + 29 * HOUR)
    late  = ledger.report_outcome(tmp_path, cfg, {**scope, "engaged": [later]}, NOW + 51 * HOUR)
    assert (heard["engaged"], late["engaged"]) == (1, 0), "结局一天内没报回来就不再等"


def test_an_offer_drafted_before_expiry_and_reported_after_still_counts(tmp_path: Path) -> None:
    cfg     = parse_companion_config({"default_on": [f"u{ME}"]})
    scope   = {"scope": f"u{ME}"}
    expires = NOW + HOUR

    def offer(key: str, now: float) -> dict[str, Any]:
        payload = {**_offer(f"u{ME}", key), "expires_at": expires, "caller": "notes_demo"}
        return ledger.offer(tmp_path, cfg, payload, now)

    # 聊天在过期前取走两条起草；过期后它们不再给出，别的素材先写进了账本
    told  = offer("n1", NOW)["id"]
    stale = offer("n2", NOW)["id"]
    assert [item["id"] for item in ledger.material(tmp_path, cfg, scope, NOW)["offers"]] == [
        told,
        stale,
    ]
    other = ledger.offer(tmp_path, cfg, {**_offer(f"u{ME}", "m1"), "caller": "mail_demo"}, expires)
    assert [item["id"] for item in ledger.view(tmp_path, cfg, scope, expires)["offers"]] == [
        other["id"]
    ]

    # 确认发出后才报说出：照样记上、计一次说过，之后同一件事再递来回 duplicate
    said = ledger.report_outcome(tmp_path, cfg, {**scope, "spoken": [told]}, expires + 60)
    assert said == {"enabled": True, "spoken": 1, "engaged": 0}
    assert ledger.read(tmp_path, f"u{ME}", expires + 60)["outcomes"]["notes_demo"] == {
        "reply_needed": {"spoken": 1, "engaged": 0}
    }
    assert offer("n1", expires + 120) == {"accepted": False, "reason": "duplicate", "id": told}

    # 过期一天以上才报的不再认
    late = expires + ledger.VERDICT_WAIT_SECONDS + 1
    assert ledger.report_outcome(tmp_path, cfg, {**scope, "spoken": [stale]}, late)["spoken"] == 0
