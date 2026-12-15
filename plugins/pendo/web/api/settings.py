"""提供 Pendo 用户设置的读取、校验与幂等更新端点。"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from core.sdk.web import web_visitor

from ...config import DIARY_TEMPLATES
from ...services.db import Database
from ...utils.settings_utils import DEFAULT_SETTINGS_JSON, normalize_settings_patch
from ...utils.time_utils import is_valid_timezone
from ...utils.validators import validate_category
from ..deps import get_current_user, get_db
from ..utils import zoned_iso

router = APIRouter()


class SettingsUpdate(BaseModel):  # type: ignore[misc]
    """允许 Web 端更新的设置字段；未知字段必须显式失败。"""

    model_config = ConfigDict(extra="forbid")

    timezone         : str | None            = None
    quiet_hours_start: str | None            = None
    quiet_hours_end  : str | None            = None
    daily_report_time: str | None            = None
    diary_remind_time: str | None            = None
    default_category : str | None            = None
    settings_json    : dict[str, Any] | None = None


def _normalize_settings_payload(updates: dict[str, Any]) -> dict[str, Any]:
    """规范一个设置补丁，不改动调用方传入的字典。"""

    normalized = dict(updates)

    timezone = normalized.get("timezone")
    if timezone is not None:
        timezone = timezone.strip()
        if not is_valid_timezone(timezone):
            raise ValueError("Invalid timezone")
        normalized["timezone"] = timezone

    for field in ("quiet_hours_start", "quiet_hours_end", "daily_report_time", "diary_remind_time"):
        if normalized.get(field) is not None:
            # 规范为零填充的 24 小时 HH:MM。
            try:
                parsed = datetime.strptime(normalized[field].strip(), "%H:%M")
            except ValueError as exc:
                raise ValueError(f"Invalid {field}, expected HH:MM") from exc
            normalized[field] = parsed.strftime("%H:%M")

    if normalized.get("default_category") is not None:
        category                       = normalized["default_category"].strip()
        normalized["default_category"] = validate_category(category or "未分类")

    if (custom := normalized.get("settings_json")) is not None:
        # 网页只能改三个开关；演示空间的到期时间等键由程序自己写，不接受网页写入。
        if unknown := sorted(set(custom) - DEFAULT_SETTINGS_JSON.keys()):
            raise ValueError(f"Unknown settings_json keys: {', '.join(unknown)}")
        normalized["settings_json"] = normalize_settings_patch(custom)

    return normalized


def _settings_response(settings: dict[str, Any]) -> dict[str, Any]:
    """设置的接口写法：保存时间按设置里的时区写成带偏移的 ISO 文本。"""

    payload = dict(settings)
    if payload.get("updated_at"):
        payload["updated_at"] = zoned_iso(payload["updated_at"], ZoneInfo(payload["timezone"]))
    return payload


def _settings_patch_changes(current: dict[str, Any], updates: dict[str, Any]) -> bool:
    """判断规范化补丁是否会改变标量设置或 JSON 扩展键。"""

    custom = current["settings_json"]
    return any(
        any(custom.get(name) != item for name, item in value.items())
        if key == "settings_json"
        else current[key] != value
        for key, value in updates.items()
    )


@router.get("/settings")
def get_settings(
    request: Request, owner_id: str = Depends(get_current_user), db: Database = Depends(get_db)
) -> dict[str, object]:
    """返回当前所有者的持久化设置或完整默认值。"""

    settings = _settings_response(db.get_user_settings(owner_id))
    visitor  = web_visitor(request)
    has_sub  = visitor is not None and (
        db.get_connection()
        .execute("SELECT 1 FROM calendar_subscriptions WHERE owner_id = ?", (visitor.account,))
        .fetchone()
        is not None
    )
    settings["calendar_subscription_active"] = has_sub
    return {"ok": True, "data": settings, "message": ""}


@router.put("/settings")
def update_settings(
    body: SettingsUpdate, owner_id: str = Depends(get_current_user), db: Database = Depends(get_db)
) -> dict[str, object]:
    """校验设置补丁，仅在实际变化时写库并增加版本。"""

    updates: dict[str, Any] = body.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(status_code=422, detail="No settings fields to update")
    try:
        updates = _normalize_settings_payload(updates)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    current = db.get_user_settings(owner_id)
    if not _settings_patch_changes(current, updates):
        return {"ok": True, "data": _settings_response(current), "message": "无变化"}
    db.update_user_settings(owner_id, updates)
    settings = _settings_response(db.get_user_settings(owner_id))
    return {"ok": True, "data": settings, "message": "设置已更新"}


config_router = APIRouter()


@config_router.get("/config/diary/templates")
def get_diary_templates() -> dict[str, object]:
    """按配置顺序返回日记模板及其提示。"""

    templates = [
        {
            "id"     : template_id,
            "name"   : template_data["name"],
            "prompts": template_data["prompts"],
        }
        for template_id, template_data in DIARY_TEMPLATES.items()
    ]
    return {"ok": True, "data": {"templates": templates}, "message": ""}
