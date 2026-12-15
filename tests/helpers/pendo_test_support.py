"""Pendo 测试共用的数据库、时钟、命令目录、投递回执、网页客户端和导入导出样本。"""

import io
import json
import re
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from core.sdk.interfaces import PluginCapabilities
from core.shared.log import MetricsCollector
from plugins.pendo.config import PendoConfig
from plugins.pendo.models.item import ITEM_TYPE_CLASS_MAP, ItemType
from plugins.pendo.services.db import Database
from plugins.pendo.utils import db_ops
from plugins.pendo.utils.identifiers import new_internal_id
from plugins.pendo.utils.time_utils import (
    TimezoneHelper,
    normalize_item_datetimes_for_storage,
    utc_now_iso,
)
from plugins.pendo.utils.validators import normalize_item_fields
from plugins.pendo.web.deps import get_current_user, get_db
from plugins.pendo.web.services.transfer_bundle import (
    BUNDLE_PATHS,
    build_manifest,
    encode_records,
    write_bundle,
)
from tests.helpers.app_test_support import log_in
from tests.helpers.plugin_manager_test_support import shipped_commands


@contextmanager
def managed_pendo_database(tmp_path: Path):
    """创建独立 Pendo 数据库，并确保连接在测试结束时关闭。"""

    database = Database(str(tmp_path / "pendo.db"))
    try:
        yield database
    finally:
        database.cleanup()


def log_operation(db, user_id, action, item_type=None, item_id=None, details=None) -> None:
    """直接往日志表写一行，供撤销和清理用例准备数据。"""

    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO operation_logs (user_id, action, item_type, item_id, details, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, action, item_type, item_id, json.dumps(details or {}), utc_now_iso()),
        )


class _ClockType(type):
    """让真实的 ``datetime`` 实例通过对冻结类的 ``isinstance`` 检查。"""

    def __instancecheck__(cls, obj: object) -> bool:
        return isinstance(obj, datetime)


def freeze_pendo_clock(
    monkeypatch: pytest.MonkeyPatch, instant: datetime, *modules: Any
) -> SimpleNamespace:
    """时钟是产品之外的边界：把 ``modules`` 里的 ``datetime.now`` 固定在 ``instant``。

    返回的时钟可以改写 ``instant`` 来推进时间；带时区的 ``now(tz)`` 按 ``tz`` 换算，
    不带时区的 ``now()`` 取 ``instant`` 的本地墙钟。
    """

    clock = SimpleNamespace(instant=instant)

    class _FrozenDateTime(datetime, metaclass=_ClockType):
        @classmethod
        def now(cls, tz=None):
            if tz is not None:
                return clock.instant.astimezone(tz)
            return clock.instant.replace(tzinfo=None)

    for module in modules:
        monkeypatch.setattr(module, "datetime", _FrozenDateTime)
    return clock


def freeze_pendo_reminder_clock(
    monkeypatch: pytest.MonkeyPatch, instant: datetime
) -> SimpleNamespace:
    """冻结提醒与定时任务链路读取当前时刻的全部模块（时间工具、提醒服务、定时命令、提醒存储）。"""

    from plugins.pendo.commands import scheduled as scheduled_module
    from plugins.pendo.services import db_reminders
    from plugins.pendo.services import reminder as reminder_module
    from plugins.pendo.utils import time_utils

    return freeze_pendo_clock(
        monkeypatch, instant, time_utils, reminder_module, scheduled_module, db_reminders
    )


class ScriptedAi:
    """模型边界替身：每次 ``complete`` 都返回最近一次 ``say`` 设定的 JSON 文本。"""

    def __init__(self) -> None:
        self.complete = AsyncMock(return_value=SimpleNamespace(content=None))

    def say(self, payload: dict[str, Any]) -> None:
        self.complete.return_value = SimpleNamespace(
            content=json.dumps(payload, ensure_ascii=False)
        )


def pendo_catalog():
    from plugins.pendo import main as pendo

    return tuple(spec.catalog for spec in shipped_commands("pendo", pendo.handle))


def pendo_context(**attributes: Any) -> SimpleNamespace:
    """补齐 Pendo 读取的上下文字段：默认没有会话、没有可选能力，也没有当前用户。

    ``attributes`` 是测试要观察或改变的字段，例如 ``send_action`` 或 ``capabilities``。
    """

    defaults = {
        "state"              : {},
        "metrics"            : MetricsCollector(),
        "capabilities"       : PluginCapabilities(),
        "current_channel_id" : "qq",
        "current_user_id"    : None,
        "request_id"         : None,
        "session_manager"    : None,
        "command_invocation" : None,
        "get_command_catalog": pendo_catalog,
        "create_session"     : AsyncMock(),
        "end_session"        : AsyncMock(return_value=True),
        "send_action"        : AsyncMock(return_value=True),
    }
    return SimpleNamespace(**defaults | attributes)


@contextmanager
def pendo_service_context(db: Any, data_dir: Path, **attributes: Any) -> Iterator[SimpleNamespace]:
    """真实服务集合的运行上下文：把 ``db`` 装成 Pendo 数据库单例，退出时清掉。"""

    db_ops.claim_database_singleton(db)
    try:
        yield pendo_context(data_dir=data_dir, **attributes)
    finally:
        db_ops.detach_database_singleton()


def reject_inserts(
    db: Any, table: str, message: str, *, action: str | None = None, item_id: str | None = None
) -> str:
    """让存储层拒绝向 ``table`` 插入行并以 ``message`` 中止，模拟写入在前序改动之后失败。

    给出 ``action`` 或 ``item_id`` 时，只拒绝对应列等于它的行。返回触发器名，
    测试要“恢复存储”时用 ``DROP TRIGGER`` 删掉它。
    """

    conditions = [
        f"NEW.{column} = '{value}'"
        for column, value in (("action", action), ("item_id", item_id))
        if value is not None
    ]
    name       = re.sub(r"\W", "_", f"reject_{table}_{action or item_id or 'insert'}")
    guard      = f"WHEN {' AND '.join(conditions)} " if conditions else ""
    connection = db.get_connection()
    with connection:
        connection.execute(
            f"CREATE TRIGGER {name} BEFORE INSERT ON {table} "
            f"{guard}BEGIN SELECT RAISE(ABORT, '{message}'); END"
        )
    return name


def seed_sent_reminder(db, item_id: str, remind_time: str) -> None:
    """领用并确认一次提醒，构造已发送的历史记录。"""
    token = db.claim_reminder(item_id, remind_time, now=datetime.now(UTC))
    assert token and db.complete_reminder(item_id, remind_time, token)


async def settle_pendo_deliveries(deliveries, context, delivered=True):
    """用交付对象发布的两个命名入口确认租约并提交给定的传输回执。"""
    from plugins.pendo import main as pendo

    for delivery in deliveries:
        if delivery.settle:
            assert await getattr(pendo, delivery.confirm)(delivery.payload, context)
            await getattr(pendo, delivery.settle)(delivery.payload, delivered, [], {}, context)
    return deliveries


def read_scheduled_delivery(
    db: Any, task_name: str, owner_id: str, period_key: str
) -> dict[str, Any] | None:
    """测试侧直接读取调度 Outbox，不为只读断言扩张生产仓储接口。"""

    query = (
        "SELECT * FROM scheduled_delivery_outbox WHERE task_name=? AND owner_id=? AND period_key=?"
    )
    row = db.get_connection().execute(query, (task_name, owner_id, period_key)).fetchone()
    return dict(row) if row is not None else None


# 按给出的字段写入一条条目，返回它的 ID；没给的字段取条目模型的默认值。时间字段和聊天、网页写入
# 一样，不带偏移的按用户时区读；账目的整数分、币种和账户由账目规范化补齐。
def insert_record(db, record):
    zone      = TimezoneHelper.get_user_timezone(record["owner_id"], db)
    data      = normalize_item_datetimes_for_storage(record, record["type"], zone)
    item_type = ItemType(data["type"])
    if item_type is ItemType.LEDGER:
        data = normalize_item_fields(data)
    item = ITEM_TYPE_CLASS_MAP[item_type](**{**data, "type": item_type})
    db.insert_item(item)
    return item.id


def insert_item(db, owner_id, kind, title, **fields):
    return insert_record(db, {"owner_id": owner_id, "type": kind, "title": title, **fields})


def insert_collection(db, owner_id, kind, title, children=(), **fields):
    """写入一个日程集合头和给出的节点（``EventItem``），返回集合 ID；没给的共用字段取表的默认值。"""

    collection = {
        "id"      : new_internal_id(),
        "owner_id": owner_id,
        "kind"    : kind,
        "title"   : title,
        "category": PendoConfig.DEFAULT_CATEGORY,
        **fields,
    }
    db.create_event_collection(collection, children)
    return collection["id"]


@contextmanager
def api_client(db: Database, owner_id: str, *routers: APIRouter) -> Iterator[TestClient]:
    """跳过登录，让请求以 ``owner_id`` 的身份访问 ``routers``。"""

    app = FastAPI()
    for router in routers:
        app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: owner_id
    app.dependency_overrides[get_db]           = lambda: db
    with TestClient(app) as client:
        yield client


OWNER_ID = "u-transfer"


@pytest.fixture()
def auth_headers(client: Any, web: Any) -> dict[str, str]:
    """测试用户登录后写请求要带的请求头。"""

    return log_in(client, web, OWNER_ID)


def seed_items(db: Database) -> None:
    """写入覆盖五类条目和范围内外日期的导出样本。"""

    for month in ("02", "03"):
        day      = f"2026-{month}-09"
        stamp    = f"{day}T10:00:00+08:00"
        label    = "in" if month == "03" else "out"
        task_id  = f"task_due_{label}"
        event_id = f"event_{label}"
        common   = {"created_at": stamp, "updated_at": stamp}
        rows     = {
            event_id: {
                "type"        : "event",
                "start_time"  : stamp,
                "end_time"    : f"{day}T11:00:00+08:00",
                "participants": ["A", "B"],
            },
            task_id: {
                "type"        : "task",
                "plan_date"   : day,
                "deadline_at" : stamp,
                "status"      : "open",
                "remind_times": [stamp],
            },
            f"ledger_{label}": {
                "type"            : "ledger",
                "ledger_date"     : day,
                "transaction_type": "expense",
                "amount"          : 23.5,
            },
            f"note_{label}": {
                "type"         : "note",
                "content"      : "关联记录",
                "references"   : [{"kind": "item", "id": task_id}],
                "related_items": [event_id],
            },
            f"diary_{label}": {
                "type"       : "diary",
                "diary_date" : day,
                "content"    : "日记正文",
                "mood"       : "happy",
                "mood_score" : 8,
                "weather"    : "sunny",
                "template_id": "tpl-1",
            },
        }
        if month == "03":
            rows["task_fallback_created"] = {"type": "task", "status": "open"}
        for item_id, fields in rows.items():
            insert_item(db, OWNER_ID, fields.pop("type"), item_id, **common, id=item_id, **fields)


def sample_manifest(types: list[str], timezone_name: str = "Asia/Shanghai") -> dict[str, Any]:
    """选择了 ``types`` 全部时间范围的清单，和导出接口写出的一样。"""

    selection = {"types": types, "preset": "all", "start": None, "end": None}
    return build_manifest(selection, timezone_name)


def build_sample_bundle_bytes(
    records_by_type: dict[str, list[dict[str, Any]]], *, timezone_name: str = "Asia/Shanghai"
) -> bytes:
    """和导出接口一样打包。"""

    return write_bundle(
        sample_manifest(list(records_by_type), timezone_name),
        {BUNDLE_PATHS[kind]: encode_records(rows) for kind, rows in records_by_type.items()},
    )


def build_raw_bundle(*members: tuple[str, bytes], **manifest: Any) -> bytes:
    """原样写入给出的成员，内容可以故意写错；``manifest`` 覆盖清单里的同名字段。"""

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        content = {**sample_manifest([]), **manifest}
        archive.writestr("manifest.json", json.dumps(content))
        for path, payload in members:
            archive.writestr(path, payload)
    return buffer.getvalue()
