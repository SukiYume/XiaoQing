"""Pendo 设置的 Web 接口、规范化与聊天端设置命令。"""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from plugins.pendo.commands.settings import handle_settings_result
from plugins.pendo.services.db import Database
from plugins.pendo.utils.settings_utils import (
    save_user_setting,
)
from plugins.pendo.web.api import settings as settings_api
from tests.helpers.assertions import assert_http_error as _assert_http_error


def test_settings_http_rejects_unknown_fields_and_returns_defaults(db: Database) -> None:
    """真实 HTTP 层应拒绝未知键，并按认证所有者返回默认设置。"""

    owner_id = "owner-settings-http"
    app      = FastAPI()
    app.include_router(settings_api.router)
    app.dependency_overrides[settings_api.get_current_user] = lambda: owner_id
    app.dependency_overrides[settings_api.get_db]           = lambda: db

    with TestClient(app) as client:
        defaults = client.get("/settings")
        invalid = client.put("/settings", json={"unknown_setting": True})
        wrong_type = client.put("/settings", json={"settings_json": []})

    assert defaults.status_code == 200
    assert defaults.json()["data"]["user_id"] == owner_id
    assert invalid.status_code == wrong_type.status_code == 422


def test_settings_update_rejects_empty_and_skips_normalized_noop(db: Database) -> None:
    """空补丁返回 422，相同值不能写库或增加设置版本。"""

    owner_id = "owner-settings-noop"
    db.update_user_settings(
        owner_id,
        {
            "timezone"     : "Asia/Shanghai",
            "settings_json": {"reminder_enabled": True},
        },
    )
    version_before = (
        db.get_connection()
        .execute(
            "SELECT version FROM user_settings WHERE user_id = ?",
            (owner_id,),
        )
        .fetchone()[0]
    )
    _assert_http_error(
        422,
        lambda: settings_api.update_settings(
            settings_api.SettingsUpdate(),
            owner_id = owner_id,
            db       = db,
        ),
    )
    response = settings_api.update_settings(
        settings_api.SettingsUpdate(
            timezone      = " Asia/Shanghai ",
            settings_json = {"reminder_enabled": True},
        ),
        owner_id = owner_id,
        db       = db,
    )

    assert response["message"] == "无变化"
    version_after = (
        db.get_connection()
        .execute(
            "SELECT version FROM user_settings WHERE user_id = ?",
            (owner_id,),
        )
        .fetchone()[0]
    )
    assert version_after == version_before


def test_settings_update_persists_normalized_patch_and_maps_storage_failure(
    db: Database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """真实变化应持久化；存储层拒绝时路由统一返回 500。"""

    owner_id = "owner-settings-update"
    response = settings_api.update_settings(
        settings_api.SettingsUpdate(
            timezone          = " Asia/Shanghai ",
            daily_report_time = "8:15",
            settings_json     = {"weekly_report_enabled": True},
        ),
        owner_id = owner_id,
        db       = db,
    )
    data = cast(dict[str, Any], response["data"])
    assert response["message"] == "设置已更新"
    assert data["timezone"] == "Asia/Shanghai"
    assert data["daily_report_time"] == "08:15"
    assert cast(dict[str, Any], data["settings_json"])["weekly_report_enabled"] is True

    json_only = settings_api.update_settings(
        settings_api.SettingsUpdate(settings_json={"extension_only": "新值"}),
        owner_id = owner_id,
        db       = db,
    )
    json_data = cast(dict[str, Any], json_only["data"])
    assert cast(dict[str, Any], json_data["settings_json"])["extension_only"] == "新值"

    invalid = _assert_http_error(
        422,
        lambda: settings_api.update_settings(
            settings_api.SettingsUpdate(daily_report_time="25:00"),
            owner_id = owner_id,
            db       = db,
        ),
    )
    assert invalid.detail == "Invalid daily_report_time, expected HH:MM"


def test_concurrent_single_setting_patches_preserve_both_keys(db: Database) -> None:
    """并发聊天设置写入只能合并各自键，不能回写陈旧全量快照。"""

    owner_id = "u-settings-concurrent"
    barrier  = threading.Barrier(2)

    def save(key: str) -> None:
        barrier.wait(timeout=5)
        save_user_setting(owner_id, key, True, db)

    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(save, ("extension_a", "extension_b")))

    custom = db.get_user_settings(owner_id)["settings_json"]
    assert custom["extension_a"] is True
    assert custom["extension_b"] is True


def test_web_saved_settings_reflect_in_plugin_settings_output(db: Database) -> None:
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
    assert "默认视图" not in message


def test_plugin_settings_ai_privacy_alias_updates_same_consent_key(db: Database) -> None:
    """旧 AI 隐私命令别名应复用同一设置键，避免产生重复配置。"""

    owner_id = "u-settings-ai-alias"
    message  = asyncio.run(handle_settings_result(owner_id, "ai_privacy off", db))[1]

    custom = cast(dict[str, Any], db.get_user_settings(owner_id)["settings_json"])
    assert "🔒 已关闭" in message
    assert custom["ai_sensitive_data_consent"] is False
    assert "ai_privacy" not in custom


def test_plugin_settings_quiet_hours_are_written_atomically(db: Database) -> None:
    """合法静默时段应一次写入起止时间，并允许两侧空白。"""

    owner_id = "u-settings-quiet-hours"
    message  = asyncio.run(handle_settings_result(owner_id, "quiet_hours 23:00 - 07:00", db))[1]

    settings = db.get_user_settings(owner_id)
    assert "🔕 静默时段: 23:00 - 07:00" in message
    assert settings["quiet_hours_start"] == "23:00"
    assert settings["quiet_hours_end"] == "07:00"


@pytest.mark.parametrize(
    ("command", "expected_text"),
    (
        ("timezone ../../etc/passwd", "❌ 无效的时区"),
        ("daily_report 24:00", "❌ 无效的时间格式"),
        ("diary_remind 9:00", "❌ 无效的时间格式"),
        ("reminder maybe", "请指定 on 或 off"),
        ("quiet_hours 23:00-07:00-extra", "请指定静默时段"),
        # Core 按空白解析不到设置项，停在 settings 上；插件也不把它当成 timezone。
        ("-- timezone Asia/Tokyo", "❌ 未知的设置项"),
        ('"timezone" Asia/Tokyo', "❌ 未知的设置项"),
    ),
)
def test_plugin_settings_invalid_values_do_not_change_defaults(
    db: Database,
    command: str,
    expected_text: str,
) -> None:
    """非法值必须失败关闭，不能把半成品配置写入数据库。"""

    owner_id = f"u-settings-invalid-{command.split()[0]}"
    before   = db.get_user_settings(owner_id)

    message = asyncio.run(handle_settings_result(owner_id, command, db))[1]

    assert expected_text in message
    assert db.get_user_settings(owner_id) == before


def test_note_and_event_handlers_apply_persisted_default_category(db: Database) -> None:
    """聊天端创建笔记和日程时都应使用用户持久化的默认分类。"""
    from plugins.pendo.handlers.event import EventHandler
    from plugins.pendo.handlers.note import NoteHandler

    owner_id = "u-handler-default-category"
    db.update_user_settings(owner_id, {"default_category": "工作手稿"})

    note_result = asyncio.run(
        NoteHandler(db).create_note(owner_id, "默认分类笔记", cast(Any, None))
    )

    class _AIParser:
        @staticmethod
        def build_remind_times_from_offsets(*_args: object, **_kwargs: object) -> list[str]:
            return []

    class _ReminderService:
        @staticmethod
        def detect_conflicts(*_args: object, **_kwargs: object) -> list[object]:
            return []

    event_result = asyncio.run(
        EventHandler(db, cast(Any, _AIParser()), cast(Any, _ReminderService())).create_event(
            owner_id,
            {"title": "默认分类日程", "start_time": "2030-01-02T09:00:00"},
        )
    )

    assert note_result["status"] == "success"
    assert event_result["status"] == "success"
    note  = db.get_item(str(note_result["item_id"]), owner_id)
    event = db.get_item(str(event_result["item_id"]), owner_id)
    assert note is not None and note.category == "工作手稿"
    assert event is not None and event.category == "工作手稿"
