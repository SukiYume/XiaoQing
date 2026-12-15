"""Pendo 设置：网页设置接口、聊天端设置命令，以及设置对新建条目的影响。"""

from __future__ import annotations

import asyncio

import pytest

from plugins.pendo.commands.settings import handle_settings_result
from plugins.pendo.web.api import settings as settings_api
from tests.helpers.app_test_support import log_in
from tests.helpers.assertions import assert_http_error as _assert_http_error
from tests.helpers.pendo_test_support import pendo_context


def test_settings_http_rejects_unknown_fields_and_returns_owner_settings(client, web, db):
    """真实 HTTP 层应拒绝未知键（含开关以外的扩展键），并返回认证所有者的设置。"""

    owner_id = "qq:1001"
    headers  = log_in(client, web, owner_id)
    db.update_user_settings(owner_id, {"timezone": "Asia/Tokyo"})
    defaults = client.get("/api/settings")
    invalid = client.put("/api/settings", json={"unknown_setting": True}, headers=headers)
    wrong_type = client.put("/api/settings", json={"settings_json": []}, headers=headers)
    unknown_toggle = client.put(
        "/api/settings", json={"settings_json": {"demo_mode": True}}, headers=headers
    )

    assert defaults.status_code == 200
    assert defaults.json()["data"]["timezone"] == "Asia/Tokyo"
    assert invalid.status_code == wrong_type.status_code == unknown_toggle.status_code == 422
    assert client.get("/api/settings").json()["data"] == defaults.json()["data"]


def test_settings_update_rejects_empty_and_skips_normalized_noop(db):
    """空补丁返回 422，相同值不能写库或增加设置版本。"""

    owner_id = "owner-settings-noop"
    db.update_user_settings(
        owner_id, {"timezone": "Asia/Shanghai", "settings_json": {"reminder_enabled": True}}
    )
    version_before = db.get_user_settings(owner_id)["version"]
    _assert_http_error(
        422,
        lambda: settings_api.update_settings(
            settings_api.SettingsUpdate(), owner_id=owner_id, db=db
        ),
    )
    settings_api.update_settings(
        settings_api.SettingsUpdate(
            timezone=" Asia/Shanghai ", settings_json={"reminder_enabled": True}
        ),
        owner_id = owner_id,
        db       = db,
    )

    assert db.get_user_settings(owner_id)["version"] == version_before


def test_settings_update_persists_normalized_patch_and_rejects_invalid_ones(db):
    """真实变化应持久化；非法钟点和开关以外的键返回 422，什么都不写。"""

    owner_id = "owner-settings-update"
    response = settings_api.update_settings(
        settings_api.SettingsUpdate(
            timezone          = " Asia/Shanghai ",
            daily_report_time = "8:15",
            settings_json     = {"reminder_enabled": "off"},
        ),
        owner_id = owner_id,
        db       = db,
    )
    data = response["data"]
    assert data["timezone"] == "Asia/Shanghai"
    assert data["daily_report_time"] == "08:15"
    assert data["settings_json"]["reminder_enabled"] is False

    for patch in (
        settings_api.SettingsUpdate(daily_report_time="25:00"),
        settings_api.SettingsUpdate(settings_json={"extension_only": "新值"}),
        settings_api.SettingsUpdate(settings_json={"reminder_enabled": True, "demo_mode": True}),
    ):
        _assert_http_error(
            422, lambda patch=patch: settings_api.update_settings(patch, owner_id=owner_id, db=db)
        )
    settings = db.get_user_settings(owner_id)
    assert settings["daily_report_time"] == "08:15"
    assert settings["settings_json"]["reminder_enabled"] is False
    assert {"extension_only", "demo_mode"}.isdisjoint(settings["settings_json"])


def test_web_saved_settings_reflect_in_plugin_settings_output(db):
    """Web 保存的设置应原样反映到聊天端设置说明。"""

    owner_id = "u-settings-plugin"

    db.update_user_settings(
        owner_id,
        {
            "timezone"         : "Asia/Shanghai",
            "quiet_hours_start": "23:00",
            "quiet_hours_end"  : "07:00",
            "daily_report_time": "08:00",
            "diary_remind_time": "21:30",
            "settings_json"    : {
                "reminder_enabled"         : False,
                "daily_briefing_enabled"   : False,
                "ai_sensitive_data_consent": True,
            },
        },
    )
    message = asyncio.run(handle_settings_result(owner_id, "", db))[1]

    assert "🔔 提醒: 关闭" in message
    assert "🗓️ 每日简报: 关闭 (08:00)" in message
    assert "🤖 日记 AI 数据共享: 允许" in message


def test_plugin_settings_ai_privacy_alias_updates_same_consent_key(db):
    """AI 隐私的别名 ai_privacy 写同一个设置键，不产生重复配置。"""

    owner_id = "u-settings-ai-alias"
    ok, _message = asyncio.run(handle_settings_result(owner_id, "ai_privacy off", db))

    custom = db.get_user_settings(owner_id)["settings_json"]
    assert ok
    assert custom["ai_sensitive_data_consent"] is False
    assert "ai_privacy" not in custom


def test_plugin_settings_quiet_hours_are_written_atomically(db):
    """合法静默时段应一次写入起止时间，允许两侧空白，钟点补零写成 HH:MM。"""

    owner_id = "u-settings-quiet-hours"
    message  = asyncio.run(handle_settings_result(owner_id, "quiet_hours 23:00 - 7:00", db))[1]

    settings = db.get_user_settings(owner_id)
    assert "🔕 静默时段: 23:00 - 07:00" in message
    assert settings["quiet_hours_start"] == "23:00"
    assert settings["quiet_hours_end"] == "07:00"


@pytest.mark.parametrize(
    "command",
    (
        "timezone ../../etc/passwd",
        "daily_report 24:00",
        "diary_remind 9:60",
        "reminder maybe",
        "quiet_hours 23:00-07:00-extra",
        # Core 按空白解析不到设置项，停在 settings 上；插件也不把它当成 timezone。
        "-- timezone Asia/Tokyo",
        '"timezone" Asia/Tokyo',
    ),
)
def test_plugin_settings_invalid_values_do_not_change_defaults(db, command: str):
    """非法值必须失败关闭，不能把半成品配置写入数据库。"""

    owner_id = f"u-settings-invalid-{command.split()[0]}"
    before   = db.get_user_settings(owner_id)

    ok, _message = asyncio.run(handle_settings_result(owner_id, command, db))

    assert not ok
    assert db.get_user_settings(owner_id) == before


def test_note_and_event_handlers_apply_persisted_default_category(db):
    """聊天端创建笔记和日程时都应使用用户持久化的默认分类。"""
    from plugins.pendo.handlers.event import EventHandler
    from plugins.pendo.handlers.note import NoteHandler
    from plugins.pendo.services.ai_parser import AIParser
    from plugins.pendo.services.reminder import ReminderService

    owner_id = "u-handler-default-category"
    db.update_user_settings(owner_id, {"default_category": "工作手稿"})

    note_result = asyncio.run(NoteHandler(db).create_note(owner_id, "默认分类笔记"))

    handler      = EventHandler(db, AIParser(db, pendo_context()), ReminderService(db))
    record       = '{"kind": "single", "title": "默认分类日程", "start_time": "2030-01-02T09:00"}'
    event_result = asyncio.run(handler.record_event(owner_id, record, pendo_context()))

    assert note_result["status"] == "success"
    assert event_result["status"] == "success"
    note  = db.get_item(str(note_result["item_id"]), owner_id)
    event = db.get_item(str(event_result["item_id"]), owner_id)
    assert note is not None and note.category == "工作手稿"
    assert event is not None and event.category == "工作手稿"
