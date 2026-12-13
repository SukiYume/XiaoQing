"""通过已加载的插件验证素材授权、投递回执、租约恢复和按会话遗忘。"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.sdk.plugin_base import retract_material
from core.shared.atomic_store import AtomicJsonStore
from plugins.xiaoqing_companion import ledger
from plugins.xiaoqing_companion.config import CompanionConfig, parse_companion_config
from tests.helpers import group_scope, private_scope
from tests.helpers.app_test_support import (
    PROBE,
    UNUSED_COMMAND_SOURCE,
    XiaoQingApp,
    load_shipped_plugin,
    load_test_plugin,
    set_app_config,
    user_principal,
)
from tests.helpers.assertions import logged_events
from tests.helpers.asyncio_tools import wait_until

ME     = 10001  # 私聊里的普通用户
FRIEND = 10002  # 另一个普通用户
MEMBER = 10003  # 群里的普通成员
ADMIN  = 12345  # 测试配置里的 Bot 管理员
GROUP  = 20001
NOW    = 1_800_000_000.0  # 直接调账本函数时的“现在”，Unix 秒
HOUR   = 3600.0


async def _app(
    temp_app_root: Path,
    options: dict[str, Any] | None = None,
    *,
    chat_source: str = UNUSED_COMMAND_SOURCE,
    services: tuple  = (),
) -> XiaoQingApp:
    """装好账本、两个来源插件和聊天替身；``options`` 是 ``plugins.xiaoqing_companion`` 的配置。"""

    app = XiaoQingApp(temp_app_root)
    set_app_config(app, plugins={"xiaoqing_companion": options or {}})
    await load_shipped_plugin(app, "xiaoqing_companion")
    for source in ("mail_demo", "calendar_demo"):
        await load_test_plugin(
            app,
            source,
            UNUSED_COMMAND_SOURCE,
            uses_services=["companion.offer", "companion.retract"],
        )
    await load_test_plugin(
        app,
        "xiaoqing_chat",
        chat_source,
        services      = list(services),
        uses_services = [
            "companion.material",
            "companion.claim",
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


def _put(
    directory: Path, cfg: CompanionConfig, key: str, now: float = NOW, **fields: Any
) -> dict[str, Any]:
    """直接调账本：来源插件（``caller``，默认 ``mail_demo``）在 ``now`` 往 ``{private_scope(ME)}`` 递一条素材，返回回答。"""

    payload = {**_offer(private_scope(ME), key), "caller": "mail_demo", **fields}
    return ledger.offer(directory, cfg, payload, now)


def _claim(
    directory: Path, cfg: CompanionConfig, ids: list[str], now: float = NOW
) -> dict[str, Any]:
    """直接调账本：聊天在 ``now`` 认领 ``{private_scope(ME)}`` 里的这几条。"""

    return ledger.claim(directory, cfg, {"scope": private_scope(ME), "ids": ids}, now)


def _report(
    directory: Path, cfg: CompanionConfig, now: float = NOW, **fields: Any
) -> dict[str, Any]:
    """直接调账本：聊天在 ``now`` 报回 ``{private_scope(ME)}`` 的结局（``spoken``、``engaged`` 等编号列表，``token``）。"""

    return ledger.report_outcome(directory, cfg, {"scope": private_scope(ME), **fields}, now)


def _waiting(directory: Path, cfg: CompanionConfig, now: float = NOW) -> list[str]:
    """``{private_scope(ME)}`` 在 ``now`` 给聊天的素材编号（``companion.material``），按排序。"""

    offers = ledger.material(directory, cfg, {"scope": private_scope(ME)}, now)["offers"]
    return [item["id"] for item in offers]


async def test_ledgers_start_off_and_drop_what_is_offered(temp_app_root):
    app  = await _app(temp_app_root)
    mail = _companion(app, "mail_demo")
    chat = _companion(app, "xiaoqing_chat")

    assert await mail.offer(_offer(private_scope(ME), "m1")) == {"accepted": False, "reason": "off"}
    assert await chat.material({"scope": private_scope(ME)}) == {"enabled": False, "offers": []}
    assert "账本 u-2-qq-geydambr：关着（按配置的默认）" in await _say(app, "/companion", ME)

    await _say(app, "/companion on", ME)
    after = await chat.material({"scope": private_scope(ME)})
    assert after == {"enabled": True, "offers": []}, "关着时递来的不会留下"


async def test_default_on_comes_from_config_and_an_own_switch_wins(temp_app_root, caplog):
    caplog.set_level(logging.WARNING)
    app  = await _app(temp_app_root, {"default_on": [private_scope(ME), "123456789"]})
    chat = _companion(app, "xiaoqing_chat")

    assert (await chat.material({"scope": private_scope(ME)}))["enabled"] is True
    assert (await chat.material({"scope": private_scope(FRIEND)}))["enabled"] is False
    (warning,) = logged_events(caplog, "config.default_on_invalid")[-1:]
    assert warning.fields["invalid_count"] == 1, "写错的范围对不上任何账本，要让部署者看到"

    assert "关上了" in await _say(app, "/companion off", ME)
    assert (await chat.material({"scope": private_scope(ME)}))["enabled"] is False
    status = await _say(app, "/companion status", ME)
    assert "账本 u-2-qq-geydambr：关着" in status and "按配置的默认" not in status
    await _say(app, "/主动 开", ME)
    assert (await chat.material({"scope": private_scope(ME)}))["enabled"] is True


async def test_who_may_view_and_switch_which_ledger(temp_app_root):
    app  = await _app(temp_app_root)
    chat = _companion(app, "xiaoqing_chat")

    async def enabled(scope: str) -> bool:
        return bool((await chat.material({"scope": scope}))["enabled"])

    # 私聊里每个人开关自己的，不能动别人的
    assert "打开了" in await _say(app, "/companion on", ME)
    assert "只有 Bot 管理员" in await _say(app, f"/companion off {private_scope(ME)}", FRIEND)
    assert "只有 Bot 管理员" in await _say(app, f"/companion status {private_scope(ME)}", FRIEND)
    assert await enabled(private_scope(ME)) and not await enabled(private_scope(FRIEND))

    # 群里成员能看本群的，开关要群主、群管理员或 Bot 管理员
    assert "账本 g-2-qq-giydambr：关着" in await _say(app, "/companion", MEMBER, GROUP)
    assert "群主、群管理员或 Bot 管理员" in await _say(app, "/companion on", MEMBER, GROUP)
    assert not await enabled(group_scope(GROUP))
    assert "打开了" in await _say(app, "/companion on", MEMBER, GROUP, "admin")
    assert "关上了" in await _say(app, "/companion off", MEMBER, GROUP, "owner")
    assert "打开了" in await _say(app, "/companion on", ADMIN, GROUP)
    assert await enabled(group_scope(GROUP))

    # Bot 管理员在私聊里可以写范围管任何一本，在群里不能把别的账本带进来
    assert "账本 u-2-qq-geydambr：开着" in await _say(
        app, f"/companion status {private_scope(ME)}", ADMIN
    )
    assert "关上了" in await _say(app, f"/companion off {group_scope(GROUP)}", ADMIN)
    assert not await enabled(group_scope(GROUP))
    assert "只有 Bot 管理员" in await _say(
        app, f"/companion status {private_scope(ME)}", ADMIN, GROUP
    )
    assert "范围写成" in await _say(app, "/companion status global", ADMIN)
    assert "/companion on" in await _say(app, "/companion maybe", ME)


# 聊天替身：记下账本经 chat.ledger_switched 告诉它的开关。
SWITCH_STUB = """
from tests.helpers.plugin_manager_test_support import PROBE

async def ledger_switched(payload, context):
    PROBE.log("switched").append((payload["scope"], payload["on"]))
"""


async def test_every_switch_tells_chat_and_still_works_without_chat(temp_app_root):
    app = await _app(
        temp_app_root,
        chat_source = SWITCH_STUB,
        services    = ({"name": "chat.ledger_switched", "callback": "ledger_switched"},),
    )
    await load_test_plugin(app, "pendo", UNUSED_COMMAND_SOURCE, uses_services=["companion.switch"])

    # 命令（自己的、Bot 管理员写了范围的）和 Pendo Web 的开关都告诉聊天：哪本账、开关后的状态
    await _say(app, "/companion on", ME)
    await _say(app, f"/companion off {group_scope(GROUP)}", ADMIN)
    web = app.plugin_manager.build_context("pendo", ME, None, None, user_principal(app, ME))
    assert (await web.capabilities.companion.switch({"on": False}))["enabled"] is False
    assert PROBE.log("switched") == [
        (private_scope(ME), True),
        (group_scope(GROUP), False),
        (private_scope(ME), False),
    ]

    # 聊天不在时开关照样生效
    await app.plugin_manager.unload_plugin("xiaoqing_chat")
    assert "打开了" in await _say(app, "/companion on", ME)
    assert "账本 u-2-qq-geydambr：开着" in await _say(app, "/companion", ME)
    assert len(PROBE.log("switched")) == 3


@pytest.mark.parametrize(
    "damage",
    ["primary_missing", "primary_corrupt", "both_corrupt", "primary_not_object", "both_not_object"],
)
@pytest.mark.parametrize("writer", ["previous_version", "this_version"])
def test_a_ledger_whose_file_is_lost_or_damaged_comes_back_off(
    tmp_path, caplog, writer: str, damage: str
):
    caplog.set_level(logging.WARNING)
    cfg   = parse_companion_config({"default_on": [private_scope(ME)]})
    store = AtomicJsonStore(tmp_path / f"{private_scope(ME)}.json")
    kept  = _put(tmp_path, cfg, "m1")["id"]
    ledger.switch(tmp_path, private_scope(FRIEND), True, NOW)

    # 配置默认开、本人明确关上的存档：上一版的备份是上一代（主文件关、备份开），这一版的与主文件同一代
    if writer == "previous_version":
        store.write({**store.read({}), "enabled": True})
        store.write({**store.read({}), "enabled": False})
    else:
        ledger.switch(tmp_path, private_scope(ME), False, NOW)

    # 写坏成截断的 JSON，或者语法合法、根不是对象的 []；both 连备份一起
    broken = "[]" if damage.endswith("not_object") else "{"
    if damage == "primary_missing":
        store.path.unlink()
    else:
        store.path.write_text(broken, encoding="utf-8")
    if damage.startswith("both"):
        store.backup_path.write_text(broken, encoding="utf-8")

    # 全新的一次枚举：明确关上的账本不在开着的名单里，另一本照常在；恢复出的“关”落了盘、记了警告
    assert ledger.enabled_scopes(tmp_path, cfg, {}, NOW) == {"scopes": [private_scope(FRIEND)]}
    assert json.loads(store.path.read_text(encoding="utf-8"))["enabled"] is False
    assert logged_events(caplog, "ledger_recovered_off")

    # 其余内容照备份恢复：再打开时，关上之前收下的素材还在（两份都坏了时没有可恢复的）
    ledger.switch(tmp_path, private_scope(ME), True, NOW)
    assert _waiting(tmp_path, cfg) == ([] if damage.startswith("both") else [kept])


async def test_offer_contract_dedupes_per_source_and_answers_malformed_fields(
    temp_app_root,
):
    app      = await _app(temp_app_root, {"default_on": [private_scope(ME)]})
    mail     = _companion(app, "mail_demo")
    calendar = _companion(app, "calendar_demo")
    chat     = _companion(app, "xiaoqing_chat")

    first = await mail.offer(
        {**_offer(private_scope(ME), "m1"), "caller": "xiaoqing_chat", "detail": "进度"}
    )
    again = await mail.offer({**_offer(private_scope(ME), "m1"), "title": "换了标题"})
    other = await calendar.offer(_offer(private_scope(ME), "m1"))
    assert first["accepted"] is True
    assert again == {
        "accepted" : False,
        "reason"   : "duplicate",
        "id"       : first["id"],
        "in_flight": False,
    }
    assert other["accepted"] is True, "去重按（来源插件, dedupe_key）"

    offers = (await chat.material({"scope": private_scope(ME)}))["offers"]
    assert [(item["source"], item["title"]) for item in offers] == [
        ("mail_demo", "邮件 m1"),
        ("calendar_demo", "邮件 m1"),
    ], "来源是 Core 写的调用方，载荷里伪造的无效"
    assert offers[0]["detail"] == "进度" and offers[0]["importance"] == 0.5

    for bad in (
        {"title": ""},
        {"scope": "global"},
        {"expires_at": float("inf")},
        {"media": {"caption": "缺路径"}},
    ):
        answer = await mail.offer({**_offer(private_scope(ME), "bad"), **bad})
        assert set(answer) == {"error"}, bad
    late = await calendar.offer({**_offer(private_scope(ME), "late"), "expires_at": 1.0})
    assert late == {"accepted": False, "reason": "expired"}
    assert len(await _ids(chat, private_scope(ME))) == 2

    # 说过的离开收件箱后仍算重复：来源的定时任务每一轮都会再递同一件事
    await chat.report_outcome({"scope": private_scope(ME), "spoken": [first["id"]]})
    repeat = await mail.offer(_offer(private_scope(ME), "m1"))
    assert repeat == {
        "accepted" : False,
        "reason"   : "duplicate",
        "id"       : first["id"],
        "in_flight": False,
    }

    # 过了保留期就不再记得说过，再递来的照常收下
    cfg       = parse_companion_config({"default_on": [private_scope(ME)]})
    directory = app.plugin_manager.build_context("xiaoqing_companion").data_dir / "ledgers"
    payload   = {**_offer(private_scope(ME), "m1"), "caller": "mail_demo"}
    later     = time.time() + ledger.SPOKEN_KEEP_SECONDS + HOUR
    assert ledger.offer(directory, cfg, payload, later)["accepted"] is True


async def test_each_source_has_a_daily_cap_and_the_inbox_keeps_the_best(temp_app_root):
    options = {
        "default_on"                   : [private_scope(ME)],
        "max_offers_per_source_per_day": 2,
        "max_inbox_offers"             : 3,
    }
    app      = await _app(temp_app_root, options)
    mail     = _companion(app, "mail_demo")
    calendar = _companion(app, "calendar_demo")
    chat     = _companion(app, "xiaoqing_chat")

    low = await mail.offer({**_offer(private_scope(ME), "m1"), "importance": 0.2})
    await mail.offer({**_offer(private_scope(ME), "m2"), "importance": 0.3})
    over = await mail.offer({**_offer(private_scope(ME), "m3"), "importance": 0.1})
    assert over == {"accepted": False, "reason": "daily_limit"}, (
        "到了来源的上限，新来的排在最后就不收"
    )
    best = await mail.offer({**_offer(private_scope(ME), "m4"), "importance": 0.9})
    assert best["accepted"] is True, "排得更高的让这个来源排在最后的那条让位"
    assert low["id"] not in await _ids(chat, private_scope(ME))

    top    = await calendar.offer({**_offer(private_scope(ME), "c1"), "importance": 0.9})
    second = await calendar.offer({**_offer(private_scope(ME), "c2"), "importance": 0.8})
    assert second["accepted"] is True, "收件箱满了时排在最后的那条让位"
    assert await _ids(chat, private_scope(ME)) == [best["id"], top["id"], second["id"]]

    tail = await mail.offer({**_offer(private_scope(ME), "m5"), "importance": 0.1})
    assert tail == {"accepted": False, "reason": "inbox_full"}, "新来的排在最后就不收"


def test_claimed_material_is_never_displaced(tmp_path):
    full   = parse_companion_config({"default_on": [private_scope(ME)], "max_inbox_offers": 2})
    capped = parse_companion_config(
        {"default_on": [private_scope(ME)], "max_offers_per_source_per_day": 1}
    )
    low = _put(tmp_path, full, "m1", importance=0.1)["id"]
    _claim(tmp_path, full, [low])

    # 收件箱满了：让位的是未认领里排在最后的那条，认领着的排得再低也留着
    _put(tmp_path, full, "c1", caller="calendar_demo", importance=0.2)
    top = _put(tmp_path, full, "c2", caller="calendar_demo", importance=0.9)["id"]
    assert [item["id"] for item in ledger.read(tmp_path, private_scope(ME), NOW)["inbox"]] == [
        low,
        top,
    ]

    # 来源的上限到了：这个来源只有认领着的那条，新来的排得再高也不收
    assert _put(tmp_path, capped, "m2", importance=0.9) == {
        "accepted": False,
        "reason"  : "daily_limit",
    }


def test_claimed_material_is_in_flight_until_its_outcome_or_the_lease_ends(tmp_path):
    cfg    = parse_companion_config({"default_on": [private_scope(ME)]})
    first  = _put(tmp_path, cfg, "m1")["id"]
    second = _put(tmp_path, cfg, "m2")["id"]

    # 认领下的在途：不再给聊天，同一件事再递来回在途的 duplicate，也不能再认领一次
    held = _claim(tmp_path, cfg, [first, "nope"])
    assert (held["enabled"], held["claimed"]) == (True, [first]) and held["token"]
    assert _waiting(tmp_path, cfg) == [second]
    assert _put(tmp_path, cfg, "m1") == {
        "accepted" : False,
        "reason"   : "duplicate",
        "id"       : first,
        "in_flight": True,
    }
    assert _claim(tmp_path, cfg, [first]) == {"enabled": True, "claimed": [], "token": ""}

    # 投递失败或结果未知时带着认领的 token 放开：立刻回到收件箱，再递来的是不在途的 duplicate；
    # 不带 token 的放开不了任何一件
    assert _report(tmp_path, cfg, released=[first])["released"] == 0
    released = _report(tmp_path, cfg, released=[first, second], token=held["token"])
    assert released == {"enabled": True, "spoken": 0, "engaged": 0, "declined": 0, "released": 1}
    assert _waiting(tmp_path, cfg) == [first, second]
    assert _put(tmp_path, cfg, "m1")["in_flight"] is False
    with pytest.raises(ledger.PayloadError):
        _report(tmp_path, cfg, released=[first], token=7)

    # 一直没有结局的，租约到了回到收件箱；关着的账本不给认领
    _claim(tmp_path, cfg, [first])
    lease_end = NOW + ledger.CLAIM_LEASE_SECONDS
    assert _waiting(tmp_path, cfg, lease_end - 1) == [second]
    assert _waiting(tmp_path, cfg, lease_end) == [first, second]
    ledger.switch(tmp_path, private_scope(ME), False, NOW)
    assert _claim(tmp_path, cfg, [second]) == {"enabled": False, "claimed": [], "token": ""}


def test_a_late_release_frees_only_a_claim_its_own_sender_still_holds(tmp_path):
    cfg       = parse_companion_config({"default_on": [private_scope(ME)]})
    offer     = _put(tmp_path, cfg, "m1")["id"]
    lease_end = NOW + ledger.CLAIM_LEASE_SECONDS

    # A 认领后一直没有结局，租约到了；B 重新认领同一件，拿到另一个 token
    first  = _claim(tmp_path, cfg, [offer])
    second = _claim(tmp_path, cfg, [offer], lease_end)
    assert second["claimed"] == [offer] and second["token"] != first["token"]

    # A 迟到的失败回执放不开 B 的认领：它还在途，第三个发送者认领不到
    late = _report(tmp_path, cfg, lease_end + 1, released=[offer], token=first["token"])
    assert late["released"] == 0
    assert _claim(tmp_path, cfg, [offer], lease_end + 2)["claimed"] == []

    # B 自己的回执放得开
    own = _report(tmp_path, cfg, lease_end + 3, released=[offer], token=second["token"])
    assert own["released"] == 1
    assert _waiting(tmp_path, cfg, lease_end + 3) == [offer]


def test_a_closed_ledger_still_knows_what_was_said_or_is_being_said(tmp_path):
    cfg = parse_companion_config({"default_on": [private_scope(ME)]})
    said, sending = (_put(tmp_path, cfg, key)["id"] for key in ("m1", "m2"))
    _put(tmp_path, cfg, "m3")
    _report(tmp_path, cfg, spoken=[said])
    _claim(tmp_path, cfg, [sending])
    ledger.switch(tmp_path, private_scope(ME), False, NOW)

    # 说过的、在途的不论开关都回 duplicate：她已经说了或者正在说
    assert _put(tmp_path, cfg, "m1") == {
        "accepted" : False,
        "reason"   : "duplicate",
        "id"       : said,
        "in_flight": False,
    }
    assert _put(tmp_path, cfg, "m2") == {
        "accepted" : False,
        "reason"   : "duplicate",
        "id"       : sending,
        "in_flight": True,
    }

    # 收件箱里等着的关着时不会说，和新来的一样回 off
    for key in ("m3", "m4"):
        assert _put(tmp_path, cfg, key) == {"accepted": False, "reason": "off"}, key


async def test_retracting_only_removes_unclaimed_offers_of_the_calling_source(
    temp_app_root,
):
    scope    = private_scope(ME)
    app      = await _app(temp_app_root, {"default_on": [scope]})
    mail     = _companion(app, "mail_demo")
    calendar = _companion(app, "calendar_demo")
    chat     = _companion(app, "xiaoqing_chat")
    await mail.offer(_offer(scope, "m1"))
    theirs = (await calendar.offer(_offer(scope, "m1")))["id"]
    busy   = (await mail.offer(_offer(scope, "m2")))["id"]
    held   = await chat.claim({"scope": scope, "ids": [busy]})

    # 未认领的直接撤回；已在途的按真实回执结算，不撤回；放开后回到收件箱。
    assert await mail.retract({"scope": scope, "dedupe_key": "m1"}) == {"retracted": 1}
    assert await mail.retract({"scope": scope, "dedupe_key": "m2"}) == {"retracted": 0}
    await chat.report_outcome({"scope": scope, "released": [busy], "token": held["token"]})
    assert set(await _ids(chat, scope)) == {theirs, busy}
    assert await mail.retract({"scope": scope, "dedupe_key": "m2"}) == {"retracted": 1}
    assert await _ids(chat, scope) == [theirs]
    for bad in ({"scope": "global", "dedupe_key": "m1"}, {"scope": scope, "dedupe_key": ""}):
        assert set(await mail.retract(bad)) == {"error"}, bad

    # 来源插件经 retract_material 撤，写法和 offer_material 一样：没有这项能力时是 None
    system = app.identity_service.issue(kind="scheduled_system")
    context = app.plugin_manager.build_context("calendar_demo", principal=system)
    assert await retract_material(context, {"scope": scope, "dedupe_key": "m1"}) == {"retracted": 1}
    assert await retract_material(SimpleNamespace(), {"scope": scope, "dedupe_key": "m1"}) is None
    assert await _ids(chat, scope) == []


async def test_outcomes_count_spoken_engaged_and_declined_per_source_and_kind(
    temp_app_root,
):
    scope = group_scope(GROUP)
    app   = await _app(temp_app_root, {"default_on": [scope]})
    mail  = _companion(app, "mail_demo")
    chat  = _companion(app, "xiaoqing_chat")
    none  = {"enabled": True, "spoken": 0, "engaged": 0, "declined": 0, "released": 0}

    first, second, third = [
        (await mail.offer(_offer(scope, key)))["id"] for key in ("m1", "m2", "m3")
    ]
    other = (await mail.offer({**_offer(scope, "m4"), "kind": "digest"}))["id"]

    said = await chat.report_outcome({"scope": scope, "spoken": [first, second, third, "nope"]})
    assert said == {**none, "spoken": 3}
    assert await _ids(chat, scope) == [other], "说过的离开收件箱"
    heard = await chat.report_outcome(
        {"scope": scope, "engaged": [first, other], "declined": [second]}
    )
    assert heard == {**none, "engaged": 1, "declined": 1}, "没说过的不算有人接"
    again = await chat.report_outcome(
        {"scope": scope, "spoken": [first], "engaged": [second], "declined": [first]}
    )
    assert again == none, "重复报不计，每条只记一个结局"
    wrong = await chat.report_outcome({"scope": scope, "declined": first})
    assert set(wrong) == {"error"}

    status = await _say(app, "/companion status", MEMBER, GROUP)
    assert "mail_demo · reply_needed：说了 3 次，有人接 1 次，推开 1 次" in status
    assert "还没说的素材 1 条" in status

    # 关着时照样记：话已经说出去了。再打开时说过的不再给出，来源再递来回 duplicate
    await _say(app, "/companion off", ADMIN, GROUP)
    muted = await chat.report_outcome({"scope": scope, "spoken": [other], "engaged": [third]})
    assert muted == {**none, "enabled": False, "spoken": 1, "engaged": 1}
    await _say(app, "/companion on", ADMIN, GROUP)
    assert await _ids(chat, scope) == []
    again_offered = await mail.offer({**_offer(scope, "m4"), "kind": "digest"})
    assert again_offered["reason"] == "duplicate"


async def test_person_and_group_ledgers_never_mix(temp_app_root):
    scopes = [private_scope(ME), private_scope(FRIEND), group_scope(GROUP)]
    app    = await _app(temp_app_root, {"default_on": scopes})
    mail   = _companion(app, "mail_demo")
    chat   = _companion(app, "xiaoqing_chat")

    offered = {scope: (await mail.offer(_offer(scope, "same-key")))["id"] for scope in scopes}
    for scope in scopes:
        assert await _ids(chat, scope) == [offered[scope]]
    wrong = await chat.report_outcome(
        {"scope": group_scope(GROUP), "spoken": [offered[private_scope(ME)]]}
    )
    assert wrong["spoken"] == 0, "一本账的编号在另一本里不认"
    assert await _ids(chat, private_scope(ME)) == [offered[private_scope(ME)]]


async def test_forget_deletes_exactly_one_ledger(temp_app_root):
    app     = await _app(temp_app_root)
    module  = app.plugin_manager.get("xiaoqing_companion").module
    context = app.plugin_manager.build_context("xiaoqing_companion")
    mail    = _companion(app, "mail_demo")
    chat    = _companion(app, "xiaoqing_chat")
    await _say(app, "/companion on", ME)
    await _say(app, "/companion on", ADMIN, GROUP)
    await mail.offer(_offer(private_scope(ME), "m1"))
    kept = (await mail.offer(_offer(group_scope(GROUP), "m1")))["id"]

    await module.forget(private_scope(ME), context)
    assert await chat.material({"scope": private_scope(ME)}) == {"enabled": False, "offers": []}
    assert "关着（按配置的默认）" in await _say(app, "/companion", ME)
    assert await _ids(chat, group_scope(GROUP)) == [kept]
    for scope in ("global", "../g-2-qq-giydambr", "u0"):
        with pytest.raises(ValueError):
            await module.forget(scope, context)


# /companion status 取的四个来源的替身：都按 Core 签发的主体回答，看得出拿到的是谁的那份。
MEMORY_STUB = """
async def page(payload, context):
    scope = payload["principal_scope"]
    sections = [{"title": "近期安排", "items": [{"text": "周一组会"}]}]
    return {"scope": scope, "page": {"brief": f"《{scope} 的页》", "sections": sections}}
"""
ARXIV_STUB = """
from tests.helpers.plugin_manager_test_support import PROBE

async def feedback_summary(payload, context):
    if gate := PROBE.slots.get("delay"):
        await gate.wait()
    if context.principal.scope != "u-2-qq-geydambr":
        raise RuntimeError("feedback file is unreadable")
    return {"relevant": 3, "irrelevant": 1}
"""
CHAT_STUB = """
async def rhythm(payload, context):
    return {"messages": 300, "hours": [9, 21, 22, 23]}
"""
AGENT_STUB = """
from tests.helpers.plugin_manager_test_support import PROBE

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
        await load_test_plugin(
            app,
            name,
            source,
            services=[{"name": service, "callback": callback}],
        )
    return app


async def test_status_gathers_what_each_plugin_keeps_for_the_callers_own_scope(
    temp_app_root,
):
    app = await _app_with_sources(temp_app_root)

    mine = await _say(app, "/companion status", ME)
    assert mine.startswith("《u-2-qq-geydambr 的页》"), "记忆页放在最前"
    assert mine.index("近期安排") < mine.index("周一组会") < mine.index("账本"), "每节带标题"
    for line in (
        "账本 u-2-qq-geydambr：关着（按配置的默认），还没说的素材 0 条",
        "论文反馈：相关 3 篇，不相关 1 篇",
        "节律：通常 9–10 点、21–24 点有人在（按 300 条消息）",
        "定时任务：1 条，最近一条",
        "等你点头的事：1 件",
    ):
        assert line in mine, line

    # 群里看的是本群的；agent 的那份只在私聊里给。取不到的来源（这里论文反馈出错）这一段不显示
    group = await _say(app, "/companion status", MEMBER, GROUP)
    assert group.startswith("《g-2-qq-giydambr 的页》") and "节律" in group
    assert "论文反馈" not in group and "定时任务" not in group
    assert "论文反馈" not in await _say(app, "/companion status", FRIEND)
    assert PROBE.log("agent") == [private_scope(ME), private_scope(FRIEND)]

    # Bot 管理员看别人的账本时只有账本：别的插件只给发命令的人自己的那份
    other = await _say(app, f"/companion status {private_scope(ME)}", ADMIN)
    assert other == "账本 u-2-qq-geydambr：关着（按配置的默认），还没说的素材 0 条"


def test_tags_and_media_ride_along_and_only_the_tags_are_remembered(tmp_path):
    cfg   = parse_companion_config({"default_on": [private_scope(ME)]})
    media = {"path": " D:/memes/cat.png ", "caption": " 一只猫 "}
    meme = _put(tmp_path, cfg, "m1", tags=[" Meme", "fun", "MEME"], media=media)["id"]
    plain = _put(tmp_path, cfg, "m2")["id"]

    # 给聊天的素材带着收下时整理过的标签（去空白、小写、去重）和图片
    offers = {
        item["id"]: item
        for item in ledger.material(tmp_path, cfg, {"scope": private_scope(ME)}, NOW)["offers"]
    }
    assert offers[meme]["tags"] == ["meme", "fun"]
    assert offers[meme]["media"] == {"path": "D:/memes/cat.png", "caption": "一只猫"}
    assert (offers[plain]["tags"], offers[plain]["media"]) == ([], None)

    # 说过的记标签不记图片；文件里只有收件箱、认领和说过的明细，统计都是读时聚合的
    _report(tmp_path, cfg, spoken=[meme], engaged=[meme])
    (said,) = ledger.read(tmp_path, private_scope(ME), NOW)["spoken"]
    assert said["tags"] == ["meme", "fun"] and "media" not in said
    stored = json.loads((tmp_path / f"{private_scope(ME)}.json").read_text(encoding="utf-8"))
    assert set(stored) == {"inbox", "claims", "spoken"}
    assert ledger.view(tmp_path, cfg, {"scope": private_scope(ME)}, NOW)["tag_outcomes"] == {
        "meme": {"spoken": 1, "engaged": 1, "declined": 0},
        "fun" : {"spoken": 1, "engaged": 1, "declined": 0},
    }


def test_expiry_daily_window_and_verdict_wait_follow_the_clock(tmp_path):
    cfg = parse_companion_config(
        {"default_on": [private_scope(ME)], "max_offers_per_source_per_day": 1}
    )
    expires = NOW + HOUR

    short = _put(tmp_path, cfg, "c1", caller="calendar_demo", expires_at=expires)["id"]
    assert _waiting(tmp_path, cfg, NOW + HOUR / 2) == [short]
    assert _waiting(tmp_path, cfg, NOW + 2 * HOUR) == [], "过期的去掉"

    # 过期之后原样再递一次就知道说没说：没说过的回 expired，说过的回 duplicate
    told = _put(tmp_path, cfg, "n1", caller="notes_demo", expires_at=expires)["id"]
    _report(tmp_path, cfg, NOW + HOUR / 2, spoken=[told])
    again = {"now": NOW + 2 * HOUR, "expires_at": expires}
    assert _put(tmp_path, cfg, "c1", caller="calendar_demo", **again)["reason"] == "expired"
    assert _put(tmp_path, cfg, "n1", caller="notes_demo", **again) == {
        "accepted" : False,
        "reason"   : "duplicate",
        "id"       : told,
        "in_flight": False,
    }

    first = _put(tmp_path, cfg, "m1")["id"]
    assert _put(tmp_path, cfg, "m2", NOW + 23 * HOUR)["reason"] == "daily_limit"
    later = _put(tmp_path, cfg, "m3", NOW + 25 * HOUR)["id"]
    assert _waiting(tmp_path, cfg, NOW + 25 * HOUR) == [first, later], (
        "每个来源每天的上限按最近 24 小时算"
    )

    assert _report(tmp_path, cfg, NOW + 26 * HOUR, spoken=[first, later])["spoken"] == 2
    heard = _report(tmp_path, cfg, NOW + 29 * HOUR, engaged=[first])
    late = _report(tmp_path, cfg, NOW + 51 * HOUR, declined=[later])
    assert (heard["engaged"], late["declined"]) == (1, 0), "结局一天内没报回来就不再等"

    # 24 小时上限也计入同一来源最近 24 小时内已经说出的条数
    assert _put(tmp_path, cfg, "m4", NOW + 27 * HOUR)["reason"] == "daily_limit"


# 状态快照取的三个来源的替身：Pendo 说此刻忙；agent 记下 Core 以谁的主体调用它（论文反馈用上面的 ARXIV_STUB，
# 只给 u-2-qq-geydambr 本人）；答得太慢的那一版两项都等一分钟。
PENDO_SUMMARY_STUB = """
async def day_summary(payload, context):
    return {
        "date"                 : "2030-01-01",
        "event_count"          : 2,
        "upcoming"             : [{"time": "14:00", "title": "组会"}],
        "open_tasks"           : 3,
        "overdue_tasks"        : 1,
        "busy_now"             : True,
        "next_event_in_minutes": 15,
    }
"""
AGENT_SUMMARY_STUB = """
from tests.helpers.plugin_manager_test_support import PROBE

async def summary(payload, context):
    if gate := PROBE.slots.get("delay"):
        await gate.wait()
    principal = context.principal
    PROBE.log("agent").append((principal.scope, principal.unattended))
    return {"schedules": 2, "approvals": 1}
"""
CONTEXT_SOURCES = (
    ("pendo", "pendo.day_summary", "day_summary"),
    ("arxiv_filter", "arxiv.feedback", "feedback_summary"),
    ("xiaoqing_agent", "agent.summary", "summary"),
)


async def test_context_snapshot_gathers_each_source_and_skips_the_ones_that_fail(
    temp_app_root,
):
    scope = private_scope(ME)
    app   = XiaoQingApp(temp_app_root)
    set_app_config(app, plugins={"xiaoqing_companion": {"default_on": [scope, group_scope(GROUP)]}})
    await load_shipped_plugin(app, "xiaoqing_companion")
    await load_test_plugin(
        app, "mail_demo", UNUSED_COMMAND_SOURCE, uses_services=["companion.offer"]
    )
    await load_test_plugin(
        app,
        "xiaoqing_chat",
        UNUSED_COMMAND_SOURCE,
        uses_services=["companion.context", "companion.report_outcome"],
    )

    for (name, service, callback), source in zip(
        CONTEXT_SOURCES, (PENDO_SUMMARY_STUB, ARXIV_STUB, AGENT_SUMMARY_STUB), strict=True
    ):
        declaration = {"name": service, "callback": callback}
        await load_test_plugin(app, name, source, services=[declaration])
    mail = _companion(app, "mail_demo")
    chat = _companion(app, "xiaoqing_chat")
    oid  = (await mail.offer(_offer(scope, "m1")))["id"]
    await chat.report_outcome({"scope": scope, "spoken": [oid], "engaged": [oid]})

    # 聊天的定时任务（系统主体）来取：论文反馈和 agent 的条数由 Core 以这个人的无人值守私聊主体去取
    snap = await chat.context({"scope": scope})
    assert (snap["enabled"], snap["busy_now"]) == (True, True)
    assert snap["schedule"]["upcoming"] == [{"time": "14:00", "title": "组会"}]
    assert snap["paper_feedback"] == {"relevant": 3, "irrelevant": 1}
    assert snap["agent"] == {"schedules": 2, "approvals": 1}
    assert snap["engagement"] == {
        "mail_demo": {"reply_needed": {"spoken": 1, "engaged": 1, "declined": 0}}
    }
    assert PROBE.log("agent") == [(scope, True)]
    assert "14:00 组会" in snap["summary"] and "较忙" in snap["summary"]

    # 两个来源答得太慢：每段至多等两秒、几段同时等，这两段是 None，日程照常
    PROBE.slots["delay"] = asyncio.Event()
    started              = time.perf_counter()
    slow                 = await chat.context({"scope": scope})
    assert time.perf_counter() - started < 3.5
    assert (slow["paper_feedback"], slow["agent"]) == (None, None)
    assert (slow["schedule"], slow["busy_now"]) == (snap["schedule"], True)

    # 三个插件都不在：只剩账本自己的互动倾向；群里本来就没有这三段
    for name, _service, _callback in CONTEXT_SOURCES:
        await app.plugin_manager.unload_plugin(name)
    bare = await chat.context({"scope": scope})
    assert (bare["schedule"], bare["paper_feedback"], bare["agent"]) == (None, None, None)
    assert bare["busy_now"] is False and bare["engagement"] == snap["engagement"]
    group = await chat.context({"scope": group_scope(GROUP)})
    assert (group["schedule"], group["paper_feedback"], group["agent"]) == (None, None, None)

    # 关账后是一份空快照
    await _say(app, "/companion off", ME)
    assert await chat.context({"scope": scope}) == {
        "enabled"       : False,
        "busy_now"      : False,
        "summary"       : "",
        "schedule"      : None,
        "paper_feedback": None,
        "agent"         : None,
        "engagement"    : {},
    }


# 聊天替身：记下账本经 chat.urgent_offer 告诉它的素材，等测试放行才返回。
URGENT_STUB = """
from tests.helpers.plugin_manager_test_support import PROBE

async def urgent_offer(payload, context):
    PROBE.log("urgent").append(payload)
    await PROBE.slots["release"].wait()
"""


async def test_urgent_offers_tell_chat_without_waiting_and_are_kept_without_chat(
    temp_app_root, caplog
):
    caplog.set_level(logging.INFO)
    scope = private_scope(ME)
    app   = await _app(
        temp_app_root,
        {"default_on": [scope]},
        chat_source = URGENT_STUB,
        services    = ({"name": "chat.urgent_offer", "callback": "urgent_offer"},),
    )
    PROBE.slots["release"] = asyncio.Event()
    mail                   = _companion(app, "mail_demo")

    # 不够急的（重要度不到 0.9、两小时后才到期）不通知
    await mail.offer({**_offer(scope, "m1"), "importance": 0.8})
    await mail.offer({**_offer(scope, "m2"), "due_at": time.time() + 2 * HOUR})

    # 高优的、半小时内到期的收下就回，不等聊天；再递来的重复不通知
    urgent = [
        (await asyncio.wait_for(mail.offer({**_offer(scope, key), **fields}), 1))["id"]
        for key, fields in (("m3", {"importance": 0.9}), ("m4", {"due_at": time.time() + 20 * 60}))
    ]
    await mail.offer({**_offer(scope, "m3"), "importance": 0.9})
    await wait_until(lambda: len(PROBE.log("urgent")) == 2, timeout=1.0)
    PROBE.slots["release"].set()
    told = {(payload["scope"], payload["offer_id"]) for payload in PROBE.log("urgent")}
    assert told == {(scope, offer_id) for offer_id in urgent}

    # 聊天不在：照样收下，只记一条 INFO
    await app.plugin_manager.unload_plugin("xiaoqing_chat")
    caplog.clear()
    assert (await mail.offer({**_offer(scope, "m5"), "importance": 1.0}))["accepted"] is True
    await wait_until(lambda: bool(logged_events(caplog, "peer_unavailable")), timeout=1.0)
    assert len(PROBE.log("urgent")) == 2


async def test_shutdown_preserves_urgent_offer_for_a_private_status_followup(tmp_path):
    import dataclasses
    from unittest.mock import AsyncMock

    from core.sdk.interfaces import PluginPrincipal
    from core.sdk.message import PluginRequest
    from plugins.xiaoqing_companion import main
    from tests.helpers.companion_test_support import CompanionHarness
    from tests.helpers.plugin_manager_test_support import shipped_commands

    scope         = private_scope(ME)
    harness       = CompanionHarness(tmp_path)
    context       = harness.context
    context.state = {}
    context.principal = PluginPrincipal(kind="user", user_id=ME, is_private=True)
    context.get_command_catalog = lambda: (
        shipped_commands("xiaoqing_companion", main.handle)[0].catalog,
    )
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def notify(payload):
        assert payload["scope"] == scope and payload["offer_id"]
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    schedule = {
        "event_count"          : 1,
        "upcoming"             : [{"time": "11:00", "title": "合成约会"}],
        "open_tasks"           : 2,
        "overdue_tasks"        : 1,
        "busy_now"             : True,
        "next_event_in_minutes": 10,
    }
    papers               = {"relevant": 2, "irrelevant": 1}
    context.capabilities = dataclasses.replace(
        context.capabilities,
        services={
            "chat.urgent_offer": notify,
            "chat.rhythm"      : AsyncMock(return_value={"messages": 4, "hours": [9, 10, 15]}),
            "agent.overview"   : AsyncMock(
                return_value={"schedules": [{"next_run_at": NOW}], "approvals": [1]}
            ),
            "pendo.day_summary": AsyncMock(return_value=schedule),
            "arxiv.feedback"   : AsyncMock(return_value=papers),
            "memory.page"      : AsyncMock(side_effect=TimeoutError("记忆暂离线")),
        },
        person_services={
            "agent.summary" : AsyncMock(return_value={"schedules": 1, "approvals": 1}),
            "arxiv.feedback": AsyncMock(return_value=papers),
        },
    )

    async def command(args):
        request = PluginRequest(command="companion", args=args, event={"user_id": ME})
        return (await main.handle(request, context))[0]["data"]["text"]

    assert "打开" in await command("on")
    answer = await harness.service("mail_demo").offer({**_offer(scope, "urgent"), "importance": 1})
    await asyncio.wait_for(started.wait(), 2)
    await main.shutdown(context)
    assert cancelled.is_set()
    chat = harness.service()
    assert await _ids(chat, scope) == [answer["id"]]
    assert (await chat.report_outcome({"scope": scope, "spoken": [answer["id"]]}))["spoken"] == 1
    assert (await chat.report_outcome({"scope": scope, "engaged": [answer["id"]]}))["engaged"] == 1
    status = await command("status")
    assert all(
        text in status
        for text in ["合成约会", "逾期 1 项", "9–11 点", "等你点头的事：1 件", "mail_demo"]
    )
    snapshot = await main.context_snapshot({"scope": scope}, context)
    assert snapshot["busy_now"] and "10 分钟" in snapshot["summary"]
    assert papers == snapshot["paper_feedback"] and "mail_demo" in snapshot["engagement"]
    assert "只有 Bot 管理员" in await command(f"status {private_scope(FRIEND)}")
    assert "关上" in await command("off")
    assert not (await main.context_snapshot({"scope": scope}, context))["enabled"]
    await main.forget(scope, context)
    assert not harness.inbox(scope)
