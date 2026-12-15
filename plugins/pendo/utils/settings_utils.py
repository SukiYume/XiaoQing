"""聊天命令与 Web 端共享的用户设置规范化逻辑。"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any, Final

from ..config import PendoConfig
from .time_utils import is_valid_timezone

if TYPE_CHECKING:
    from ..services.db import Database


DEFAULT_SETTINGS_JSON: Final[dict[str, bool]] = {
    "reminder_enabled"         : True,
    "daily_briefing_enabled"   : True,
    "ai_sensitive_data_consent": False,
}

PLUGIN_SETTINGS_HELP_LINES = (
    "• /pendo settings [view|show] - 查看当前设置",
    "• /pendo settings reminder on/off - 开关提醒(也支持 开/关)",
    "  - 例: /pendo settings reminder on",
    "• /pendo settings timezone <IANA时区> - 设置时区",
    "  - 例: /pendo settings timezone Asia/Shanghai",
    "• /pendo settings quiet_hours <开始>-<结束> - 静默时段",
    "  - 例: /pendo settings quiet_hours 23:00-07:00",
    "• /pendo settings daily_report <HH:MM> - 每日简报时间",
    "  - 例: /pendo settings daily_report 08:30",
    "• /pendo settings daily_briefing on/off - 开关每日简报",
    "  - 例: /pendo settings daily_briefing off",
    "• /pendo settings diary_remind <HH:MM> - 日记提醒时间",
    "  - 例: /pendo settings diary_remind 21:30",
    "• /pendo settings ai_consent on/off - 是否允许把日记正文发送给已配置的外部 AI",
    "  - 例: /pendo settings ai_consent off",
)

# 统一的布尔值解析字符串集合，供 _setting_toggle 和 parse_toggle_value 共用
_TRUTHY = frozenset({"on", "true", "1", "yes", "是", "开启", "开"})
_FALSY  = frozenset({"off", "false", "0", "no", "否", "关闭", "关"})


def _setting_toggle(key: str, value: Any) -> bool:
    """把开关值转为布尔；只接受布尔、0/1 和明确的开关别名，``None`` 取默认值。"""
    if value is None:
        return DEFAULT_SETTINGS_JSON[key]
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in _TRUTHY:
            return True
        if normalized in _FALSY:
            return False
    raise ValueError("setting toggle must be on/off, true/false or 1/0")


def normalize_hhmm(value: str) -> str:
    """把 ``H:M`` 钟点写成补零的 24 小时 ``HH:MM``，``8:5`` 得到 ``08:05``；不是钟点时抛 ``ValueError``。"""
    return datetime.strptime(value.strip(), "%H:%M").strftime("%H:%M")


def normalize_timezone(value: str) -> str:
    """去掉首尾空白的 IANA 时区名；系统时区库里没有时抛 ``ValueError``。"""
    name = value.strip()
    if not is_valid_timezone(name):
        raise ValueError("Invalid timezone")
    return name


def normalize_settings_patch(patch: dict[str, Any]) -> dict[str, Any]:
    """校验设置补丁里的开关并转为布尔，其他扩展键原样保留。"""
    return {
        key: _setting_toggle(key, value) if key in DEFAULT_SETTINGS_JSON else value
        for key, value in patch.items()
    }


def parse_toggle_value(value: str) -> tuple[bool, bool | str]:
    """解析中英文开关文本，返回是否有效及对应结果。"""
    normalized = value.strip().lower()
    if normalized in _TRUTHY:
        return True, True
    if normalized in _FALSY:
        return True, False
    return False, "请指定 on 或 off"


def format_plugin_settings_message(settings: dict[str, Any]) -> str:
    """从统一规范化结果生成聊天端设置说明。"""
    custom   = settings["settings_json"]
    reminder = "开启" if custom["reminder_enabled"] else "关闭"
    briefing = "开启" if custom["daily_briefing_enabled"] else "关闭"
    return "\n".join(
        [
            "⚙️ 当前设置",
            f"\n🌍 时区: {settings['timezone']}",
            f"🔕 静默时段: {settings['quiet_hours_start']} - {settings['quiet_hours_end']}",
            f"🔔 提醒: {reminder}",
            f"🗓️ 每日简报: {briefing} ({settings['daily_report_time']})",
            f"📝 日记提醒: {settings['diary_remind_time']}",
            f"🤖 日记 AI 数据共享: {'允许' if custom['ai_sensitive_data_consent'] else '禁止'}",
            "\n修改设置:",
            *PLUGIN_SETTINGS_HELP_LINES[1:],
        ]
    )


def resolve_default_category(db: Database, user_id: str) -> str:
    """优先返回用户设置的默认分类，没有设置时使用插件默认值。"""
    category = str(db.get_user_settings(user_id).get("default_category") or "").strip()
    return category or PendoConfig.DEFAULT_CATEGORY
