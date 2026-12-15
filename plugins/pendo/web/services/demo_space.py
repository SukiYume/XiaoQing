"""为 Pendo Web 公共访客创建、校验并回收隔离的临时演示空间。"""

from __future__ import annotations

import threading
import uuid
from collections import deque
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Final

from ...config import PendoConfig
from ...services.db import Database
from ...utils.identifiers import new_internal_id
from .bundle_import import inspect_bundle_bytes

_DEMO_PREFIX         : Final = "demo_web_"
_DEMO_TEMPLATE_PATH  : Final = Path(__file__).resolve().parent / "assets" / "demo_bundle.pendo.zip"
_DEMO_TEMPLATE_ANCHOR: Final = date(2026, 4, 8)
_DATE_FIELDS         : Final = ("ledger_date", "diary_date", "plan_date")
_DATETIME_FIELDS     : Final = (
    "created_at",
    "updated_at",
    "start_time",
    "end_time",
    "deadline_at",
    "entry_time",
    "completed_at",
    "cancelled_at",
    "last_viewed",
    "deleted_at",
)
_DEMO_CREATE_LOCK                          = threading.Lock()
_DEMO_REQUESTS: dict[str, deque[datetime]] = {}


class DemoCapacityError(RuntimeError):
    """匿名演示请求超过速率或活动会话容量时抛出。"""


def _is_demo_owner(owner_id: str) -> bool:
    """判断所有者是否属于演示空间保留命名域。"""

    return owner_id.startswith(_DEMO_PREFIX)


def _coerce_expiry(value: object) -> datetime | None:
    """解析演示过期时间；它是用户能经设置接口改写的值，非字符串或坏格式均视为无效。"""

    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except (OverflowError, ValueError):
        return None


def _is_not_after(moment: datetime, reference: datetime) -> bool:
    """``moment`` 不晚于 ``reference``；两者可以一个不带时区、一个带时区，无法比较时按“不晚于”处理。

    演示过期时间以不带时区的本地时间写入，``datetime.now()`` 同样不带时区；带时区的值
    （手工写入或来自别的写入方）则按绝对时刻比较。
    """

    try:
        if (moment.utcoffset() is None) == (reference.utcoffset() is None):
            return moment <= reference
        return moment.astimezone(UTC) <= reference.astimezone(UTC)
    except (OSError, OverflowError, TypeError, ValueError):
        return True


def _is_live_demo(settings: dict[str, Any], now: datetime) -> bool:
    """设置标明这是演示空间且还没过期；没有可用的过期时间时失败关闭，按已过期处理。"""

    expires_at = _coerce_expiry(settings.get("demo_expires_at"))
    return (
        settings.get("demo_mode") is True
        and expires_at is not None
        and not _is_not_after(expires_at, now)
    )


def purge_demo_owner(db: Database, owner_id: str) -> None:
    """只对演示命名域执行硬删除，并清空该所有者的全部持久数据。"""

    if not _is_demo_owner(owner_id):
        return

    conn   = db.get_connection()
    cursor = conn.cursor()
    with conn:
        # 先按所有者子查询清除无外键约束的条目附属数据，避免动态占位符上限。
        cursor.execute(
            "DELETE FROM reminder_logs WHERE item_id IN (SELECT id FROM items WHERE owner_id = ?)",
            (owner_id,),
        )
        cursor.execute(
            "DELETE FROM items_fts WHERE id IN (SELECT id FROM items WHERE owner_id = ?)",
            (owner_id,),
        )
        cursor.execute("DELETE FROM items WHERE owner_id = ?", (owner_id,))
        cursor.execute("DELETE FROM event_collections WHERE owner_id = ?", (owner_id,))
        cursor.execute("DELETE FROM scheduled_delivery_outbox WHERE owner_id = ?", (owner_id,))
        cursor.execute("DELETE FROM user_settings WHERE user_id = ?", (owner_id,))
        cursor.execute("DELETE FROM operation_logs WHERE user_id = ?", (owner_id,))
        cursor.execute("DELETE FROM transfer_logs WHERE owner_id = ?", (owner_id,))
        cursor.execute("DELETE FROM imported_bundles WHERE owner_id = ?", (owner_id,))
        cursor.execute("DELETE FROM widget_token_registry WHERE owner_id = ?", (owner_id,))
        cursor.execute("DELETE FROM calendar_subscriptions WHERE owner_id = ?", (owner_id,))


def purge_expired_demo_users(db: Database) -> int:
    """回收过期或设置损坏的演示用户，避免其永久占用容量。"""

    now  = datetime.now()
    rows = db.get_connection().execute(
        "SELECT user_id FROM user_settings WHERE user_id LIKE ?", (f"{_DEMO_PREFIX}%",)
    )
    owner_ids = [row["user_id"] for row in rows]

    expired_ids = [
        owner_id
        for owner_id, settings in db.get_user_settings_batch(owner_ids).items()
        if not _is_live_demo(settings["settings_json"], now)
    ]
    for owner_id in expired_ids:
        purge_demo_owner(db, owner_id)
    return len(expired_ids)


def demo_available(db: Database, owner_id: str) -> bool:
    """``owner_id`` 是还没过期的演示空间；过期的由定时清理回收。"""

    if not _is_demo_owner(owner_id):
        return False
    return _is_live_demo(db.get_user_settings(owner_id)["settings_json"], datetime.now())


def _shift_date_text(value: str, days: int) -> str:
    """把模板里的纯日期平移到当前演示窗口。"""

    return (date.fromisoformat(value) + timedelta(days=days)).isoformat()


def _shift_datetime_text(value: str, days: int) -> str:
    """把模板里的 ISO 时间平移到当前演示窗口。"""

    return (datetime.fromisoformat(value) + timedelta(days=days)).isoformat()


def _transform_demo_record(
    record: dict[str, Any], id_map: dict[str, str], days: int
) -> dict[str, Any]:
    """复制模板条目，同时平移日期并重写条目 ID 与内部引用。"""

    transformed = {**record, "id": id_map[record["id"]]}
    for fields, shift in (
        (_DATE_FIELDS, _shift_date_text),
        (_DATETIME_FIELDS, _shift_datetime_text),
    ):
        for field in fields:
            if transformed.get(field):
                transformed[field] = shift(transformed[field], days)
    if "remind_times" in transformed:
        transformed["remind_times"] = [
            _shift_datetime_text(value, days) for value in transformed["remind_times"]
        ]
    if "related_items" in transformed:
        transformed["related_items"] = [
            id_map.get(value, value) for value in transformed["related_items"]
        ]
    return transformed


def _seed_demo_items(db: Database, owner_id: str, now: datetime) -> None:
    """为一个新演示所有者批量写入经平移和隔离后的模板条目。"""

    _, records, _ = inspect_bundle_bytes(_DEMO_TEMPLATE_PATH.read_bytes())
    delta_days = (now.date() - _DEMO_TEMPLATE_ANCHOR).days
    id_map     = {record["id"]: new_internal_id() for record in records}
    items      = [_transform_demo_record(record, id_map, delta_days) for record in records]
    db.batch_insert_items(items, owner_id)


def _recent_demo_requests(client_key: str, now: datetime) -> deque[datetime]:
    """清理所有过期限流桶，并返回该客户端一小时窗口内的请求时刻。"""

    cutoff = now - timedelta(hours=1)
    for key, request_times in tuple(_DEMO_REQUESTS.items()):
        while request_times and request_times[0] <= cutoff:
            request_times.popleft()
        if not request_times:
            del _DEMO_REQUESTS[key]

    return _DEMO_REQUESTS.get(client_key, deque())


def create_demo_session(db: Database, *, client_key: str) -> str:
    """在容量和单客户端速率限制内创建隔离、带样例数据的演示空间，返回它的所有者编号。"""

    now = datetime.now()
    with _DEMO_CREATE_LOCK:
        purge_expired_demo_users(db)
        request_times = _recent_demo_requests(client_key, now)
        if len(request_times) >= PendoConfig.WEB_DEMO_REQUESTS_PER_HOUR:
            raise DemoCapacityError("Demo creation rate limit exceeded; please try again later")
        conn   = db.get_connection()
        active = conn.execute(
            "SELECT COUNT(*) FROM user_settings WHERE user_id LIKE ?", (f"{_DEMO_PREFIX}%",)
        ).fetchone()[0]
        if active >= PendoConfig.WEB_DEMO_MAX_ACTIVE_SESSIONS:
            raise DemoCapacityError("Demo capacity is currently full; please try again later")

        owner_id = f"{_DEMO_PREFIX}{uuid.uuid4().hex}"
        expires_at = now + timedelta(hours=PendoConfig.WEB_DEMO_EXPIRE_HOURS)
        db.update_user_settings(
            owner_id,
            {
                "timezone"        : PendoConfig.DEFAULT_TIMEZONE,
                "default_category": PendoConfig.DEFAULT_CATEGORY,
                "settings_json"   : {
                    "reminder_enabled"      : False,
                    "daily_briefing_enabled": False,
                    "demo_mode"             : True,
                    "demo_expires_at"       : expires_at.replace(microsecond=0).isoformat(),
                },
            },
        )
        try:
            _seed_demo_items(db, owner_id, now)
        except Exception:
            purge_demo_owner(db, owner_id)
            raise
        request_times.append(now)
        _DEMO_REQUESTS[client_key] = request_times

    return owner_id
