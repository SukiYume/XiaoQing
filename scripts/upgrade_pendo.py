"""把 6.0.0 的 Pendo 数据库改成当前的数据形式，由 ``migrate_addresses.py`` 调用。

在传入的连接上执行，不提交；重复执行不再改动任何行。6.0.0 读取时兼容的旧写法在这里一次改好，
运行时只认一种形式。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections import Counter, defaultdict
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from plugins.pendo.services.db_schema import initialize_schema
from plugins.pendo.utils.validators import parse_ledger_transaction_type

DEFAULT_ZONE     = ZoneInfo("Asia/Shanghai")
DEFAULT_CATEGORY = "未分类"
# 网页天气选项存过带装饰符号的取值。
WEATHER_TEXT = {
    "☀️ 晴": "晴",
    "⛅ 多云": "多云",
    "🌧️ 雨": "雨",
    "❄️ 雪": "雪",
    "🌫️ 雾": "雾",
    "💨 风" : "风",
}
TYPE_TIMES = {
    "event" : ("start_time", "end_time"),
    "task"  : ("deadline_at", "completed_at", "cancelled_at"),
    "note"  : ("last_viewed",),
    "diary" : ("entry_time",),
    "ledger": (),
}
REMINDER_TIMES = (
    "fire_at_utc",
    "sent_at",
    "last_sent_at",
    "confirmed_at",
    "claim_expires_at",
    "next_attempt_at",
)
TOGGLES  = ("reminder_enabled", "daily_briefing_enabled", "ai_sensitive_data_consent")
TRUTHY   = frozenset({"on", "true", "1", "yes", "是", "开启", "开"})
FALSY    = frozenset({"off", "false", "0", "no", "否", "关闭", "关"})
TRIGGERS = (
    "event_collection_version_update",
    "event_collection_projection_insert",
    "event_collection_projection_update",
    "event_collection_projection_delete",
)
# 列表字段里每个元素的现行形式；标签是文本，引用带条目 ID，模板问答两个键都在。
LIST_SHAPES = {
    "tags"      : lambda values: [str(tag) for tag in values],
    "references": lambda values: [
        {**ref, "id": str(ref["id"])} for ref in values if isinstance(ref, dict) and ref.get("id")
    ],
    "template_answers": lambda values: [
        {key: str(row.get(key) or "") for key in ("prompt", "answer")}
        for row in values
        if isinstance(row, dict) and (row.get("prompt") or row.get("answer"))
    ],
}
# 集合的起止时间取有效子日程的首末时刻，与投影触发器的算法一致。
CHILD_BOUNDS = """
    SELECT event_collection_id AS id, MIN(start_time) AS first, MAX(COALESCE(end_time, start_time)) AS last
    FROM items WHERE type = 'event' AND deleted = 0 AND event_collection_id IS NOT NULL
    GROUP BY event_collection_id
"""


def upgrade_pendo(db: sqlite3.Connection) -> Counter:
    """改写旧数据，再建出当前的表、索引和触发器；返回各步改动的行数。"""

    counts: Counter = Counter()
    # 触发器会把数据改写当成用户编辑而递增集合版本，先删掉，由 initialize_schema 重建。
    for name in TRIGGERS:
        db.execute(f"DROP TRIGGER IF EXISTS {name}")
    _settings(db, counts)
    zones = _zones(db)
    _collections(db, zones, counts)
    _items(db, zones, counts)
    _reminders(db, zones, counts)
    _undo_logs(db, counts)
    initialize_schema(db.cursor())
    counts["pendo_imported_bundles"] += db.execute(
        """INSERT OR IGNORE INTO imported_bundles(owner_id, bundle_id, imported_at)
           SELECT owner_id, bundle_id, MIN(created_at) FROM transfer_logs
           WHERE action = 'import' AND bundle_id != '' GROUP BY owner_id, bundle_id"""
    ).rowcount
    counts["pendo_collection_bounds"] += db.execute(
        f"""UPDATE event_collections SET start_time = bounds.first, end_time = bounds.last,
                   version = version + 1
            FROM ({CHILD_BOUNDS}) AS bounds
            WHERE bounds.id = event_collections.id AND deleted = 0
              AND (start_time, end_time) IS NOT (bounds.first, bounds.last)"""
    ).rowcount
    for table in ("schema_migrations", "login_code_registry", "web_session_registry"):
        db.execute(f"DROP TABLE IF EXISTS {table}")
    return +counts


def _rows(db: sqlite3.Connection, sql: str) -> list[dict[str, Any]]:
    """按列名取回全部行；调用方的连接可能没有设置 row_factory。"""

    cursor = db.execute(sql)
    names  = [column[0] for column in cursor.description]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def _update(db: sqlite3.Connection, table: str, key: str, row: dict, changes: dict) -> bool:
    """只写真正变化的列；没有变化时返回假。"""

    changes = {name: value for name, value in changes.items() if row[name] != value}
    if changes:
        assignments = ", ".join(f'"{name}" = ?' for name in changes)
        db.execute(
            f"UPDATE {table} SET {assignments} WHERE {key} = ?", (*changes.values(), row[key])
        )
    return bool(changes)


def _json(text: Any, kind: type) -> Any:
    """解码 JSON 文本；损坏或类型不符时返回 ``None``，原文保持不动。"""

    try:
        value = json.loads(text or "")
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, kind) else None


def _utc(text: Any, zone: ZoneInfo, *, is_end: bool = False) -> Any:
    """UTC 秒级 ISO 文本；没有偏移的按 ``zone`` 的墙钟解释，空串和解析不了的变成空值。"""

    if text in (None, ""):
        return None
    try:
        value  = str(text).strip().replace("Z", "+00:00")
        moment = datetime.fromisoformat(
            f"{value}T23:59:59" if is_end and len(value) == 10 else value
        )
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=zone)
        return moment.astimezone(UTC).isoformat(timespec="seconds")
    except (OverflowError, ValueError):
        return None


def _stamps(row: dict[str, Any], zone: ZoneInfo) -> dict[str, Any]:
    """创建、更新和删除时间；创建和更新时间缺一个时用另一个补上。"""

    created, updated = _utc(row["created_at"], zone), _utc(row["updated_at"], zone)
    created = created or updated or "1970-01-01T00:00:00+00:00"
    return {
        "created_at": created,
        "updated_at": updated or created,
        "deleted_at": _utc(row["deleted_at"], zone),
    }


def _zone(name: Any, fallback: ZoneInfo) -> ZoneInfo:
    try:
        return ZoneInfo(name) if name else fallback
    except (TypeError, ValueError, KeyError):
        return fallback


def _zones(db: sqlite3.Connection) -> dict[str, ZoneInfo]:
    """各用户设置的时区；没有设置的用默认时区。"""

    zones: dict[str, ZoneInfo] = defaultdict(lambda: DEFAULT_ZONE)
    for owner, name in db.execute("SELECT user_id, timezone FROM user_settings"):
        zones[owner] = _zone(name, DEFAULT_ZONE)
    return zones


def _settings(db: sqlite3.Connection, counts: Counter) -> None:
    """旧的简报开关改成新键名，开关取值统一为布尔，去掉已移除的设置项。"""

    for row in _rows(db, "SELECT user_id, settings_json FROM user_settings"):
        if row["settings_json"] is None:
            continue
        stored   = _json(row["settings_json"], dict)
        settings = {key: value for key, value in (stored or {}).items() if key != "privacy_mode"}
        legacy   = settings.pop("daily_report_enabled", None)
        if settings.get("daily_briefing_enabled") is None and legacy is not None:
            settings["daily_briefing_enabled"] = legacy
        for key in TOGGLES:
            word = str(settings.get(key)).strip().lower()
            if key not in settings or isinstance(settings[key], bool):
                continue
            if word in TRUTHY | FALSY:
                settings[key] = word in TRUTHY
            else:
                # 无法识别的取值一直按默认值读取，去掉后结果相同。
                del settings[key]
        if settings != stored:
            changes = {"settings_json": json.dumps(settings, ensure_ascii=False)}
            counts["pendo_settings"] += _update(db, "user_settings", "user_id", row, changes)


def _collections(db: sqlite3.Connection, zones: dict[str, ZoneInfo], counts: Counter) -> None:
    """日程集合的时间换成 UTC，分类去掉首尾空白。"""

    for row in _rows(db, "SELECT * FROM event_collections"):
        owner   = zones[row["owner_id"]]
        zone    = _zone(row["timezone"], owner)
        changes = _stamps(row, owner) | {
            "start_time": _utc(row["start_time"], zone),
            "end_time"  : _utc(row["end_time"], zone, is_end=True),
            "category"  : (row["category"] or "").strip() or DEFAULT_CATEGORY,
        }
        counts["pendo_collections"] += _update(db, "event_collections", "id", row, changes)


def _items(db: sqlite3.Connection, zones: dict[str, ZoneInfo], counts: Counter) -> None:
    """条目的时间换成 UTC，并把各类型缺省的取值补成写入端现在给出的值。"""

    recategorized = []
    for row in _rows(db, "SELECT * FROM items"):
        kind    = row["type"]
        owner   = zones[row["owner_id"]]
        zone    = _zone(row["timezone"], owner) if kind == "event" else owner
        changes = _stamps(row, owner) | {
            name: _utc(row[name], zone, is_end=name == "end_time")
            for name in TYPE_TIMES.get(kind, ())
        }
        changes["category"] = (row["category"] or "").strip() or DEFAULT_CATEGORY
        if row["remind_times"] is not None:
            reminders = _json(row["remind_times"], list)
            times     = list(dict.fromkeys(_utc(value, zone) for value in reminders or []))
            times     = [time for time in times if time]
            if times != reminders:
                changes["remind_times"] = json.dumps(times, ensure_ascii=False)
        for name, reshape in LIST_SHAPES.items():
            values = _json(row[name], list)
            if values is not None and reshape(values) != values:
                changes[name] = json.dumps(reshape(values), ensure_ascii=False)
        if kind == "event":
            grouped = row["event_collection_id"]
            role    = (
                "recurring_occurrence"
                if row["event_collection_kind"] == "recurring"
                else "multi_node_child"
            )
            changes["timezone"]   = row["timezone"] or zone.key
            changes["event_role"] = row["event_role"] or (role if grouped else "single")
        elif kind == "task":
            changes["status"]    = row["status"] or "open"
            changes["priority"]  = row["priority"] if row["priority"] in range(1, 6) else 3
            changes["plan_date"] = (row["plan_date"] or "").strip()[:10] or None
            if changes["status"] == "done":
                changes["completed_at"] = changes["completed_at"] or changes["updated_at"]
        elif kind == "diary":
            changes["weather"] = WEATHER_TEXT.get(row["weather"], row["weather"])
        elif kind == "ledger":
            changes |= _ledger(row)
        if _update(db, "items", "id", row, changes):
            counts["pendo_items"] += 1
            if changes["category"] != row["category"]:
                recategorized.append((changes["category"], row["id"]))
    if (
        recategorized
        and db.execute("SELECT 1 FROM sqlite_master WHERE name = 'items_fts'").fetchone()
    ):
        db.executemany("UPDATE items_fts SET category = ? WHERE id = ?", recategorized)


def _ledger(row: dict[str, Any]) -> dict[str, Any]:
    """补齐账目的整数分、元镜像和缺省字段。"""

    kind  = parse_ledger_transaction_type(row["transaction_type"]) or "expense"
    cents = row["amount_cents"]
    if cents is None:
        # 与 SQL 的 ROUND 一样四舍五入到分。
        cents = int((row["amount"] or 0) * 100 + 0.5)
    return {
        "amount_cents"    : cents,
        "amount"          : cents / 100 if row["amount"] is None else row["amount"],
        "currency"        : (row["currency"] or "").strip().upper() or "CNY",
        "transaction_type": kind,
        "ledger_category" : (row["ledger_category"] or "").strip()
        or ("转账" if kind == "transfer" else "其他"),
        "account_name"        : (row["account_name"] or "").strip() or "现金",
        "counter_account_name": (row["counter_account_name"] or "").strip()
        or ("未指定账户" if kind == "transfer" else ""),
        "merchant": row["merchant"] or "",
        "remark"  : row["remark"] or "",
    }


def _reminders(db: sqlite3.Connection, zones: dict[str, ZoneInfo], counts: Counter) -> None:
    """提醒键换成 UTC，同一提醒点的多行合并成一行，并补上未来提醒缺少的队列行。"""

    now = datetime.now(UTC).isoformat(timespec="seconds")
    items = {
        row["id"]: row
        for row in _rows(
            db, "SELECT id, owner_id, type, timezone, deleted, remind_times FROM items"
        )
    }
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in _rows(db, "SELECT * FROM reminder_logs ORDER BY id"):
        item = items.get(row["item_id"])
        zone = zones[item["owner_id"]] if item else DEFAULT_ZONE
        if item and item["type"] == "event":
            zone = _zone(item["timezone"], zone)
        groups[row["item_id"], _utc(row["remind_time"], zone)].append(row)
        row["times"] = {name: _utc(row[name], zone) for name in REMINDER_TIMES}
    for (_, remind_time), rows in groups.items():
        if remind_time is None:
            db.executemany("DELETE FROM reminder_logs WHERE id = ?", [(row["id"],) for row in rows])
            counts["pendo_reminders"] += len(rows)
            continue
        first, *rest = rows
        times = [row["times"] for row in rows]
        sent = min((value["sent_at"] for value in times if value["sent_at"]), default=None)
        last_sent = max(value["last_sent_at"] or value["sent_at"] or "" for value in times) or None
        confirmed = max(value["confirmed_at"] or "" for value in times) or None
        changes   = {
            **times[0],
            "remind_time" : remind_time,
            "sent_at"     : sent,
            "last_sent_at": last_sent,
            "confirmed_at": confirmed,
            # 待发送的提醒才进入到期队列。
            "fire_at_utc": times[0]["fire_at_utc"] or (None if sent or confirmed else remind_time),
        }
        if rest:
            answered                = [row for row in rows if row["confirmed_at"]] or rows
            changes["user_action"]  = max(row["user_action"] or "" for row in answered) or None
            changes["repeat_count"] = sum(row["sent_at"] is not None for row in rows)
            db.executemany("DELETE FROM reminder_logs WHERE id = ?", [(row["id"],) for row in rest])
        if first["state"] == "pending" and (sent or confirmed):
            changes["state"] = "confirmed" if confirmed else "sent"
        counts["pendo_reminders"] += _update(db, "reminder_logs", "id", first, changes) + len(rest)
    for item in items.values():
        if item["deleted"] or item["type"] not in ("event", "task"):
            continue
        for time in _json(item["remind_times"], list) or []:
            if time > now and (item["id"], time) not in groups:
                db.execute(
                    """INSERT INTO reminder_logs
                       (item_id, remind_time, fire_at_utc, state, repeat_count, failure_count)
                       VALUES (?, ?, ?, 'pending', 0, 0)""",
                    (item["id"], time, time),
                )
                counts["pendo_reminder_queue"] += 1


def _undo_logs(db: sqlite3.Connection, counts: Counter) -> None:
    """批量删除补上批次标识，集合删除补上子日程，没有版本号的编辑快照清掉（一直不能撤销）。"""

    batches: dict[tuple, str] = defaultdict(lambda: uuid.uuid4().hex)
    for row in _rows(db, "SELECT * FROM operation_logs"):
        action  = row["action"]
        details = _json(row["details"] or "{}", dict)
        if details is None:
            continue
        if action in ("delete_task", "delete_note") and not details.get("delete_batch_id"):
            batch = (row["user_id"], action, row["item_type"], row["created_at"])
            details["delete_batch_id"] = batches[batch]
        elif action == "delete_event_collection" and "child_ids" not in details:
            details["child_ids"] = [
                child[0]
                for child in db.execute(
                    """SELECT id FROM items WHERE owner_id = ? AND event_collection_id = ? AND deleted = 1
                       ORDER BY event_index, start_time, id""",
                    (row["user_id"], row["item_id"]),
                )
            ]
        elif "old_values" in details and type(details.get("after_version")) is not int:
            for key in ("old_values", "updates", "children"):
                details.pop(key, None)
            details["snapshot_redacted"] = True
        else:
            continue
        changes = {"details": json.dumps(details, ensure_ascii=False)}
        counts["pendo_undo_logs"] += _update(db, "operation_logs", "id", row, changes)
