"""Pendo 测试共用的数据库、时钟、命令目录与投递回执。"""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from core.sdk.interfaces import PluginCapabilities
from core.shared.log import MetricsCollector
from plugins.pendo.config import PendoConfig
from plugins.pendo.utils import db_ops
from tests.helpers.plugin_manager_test_support import shipped_commands


@contextmanager
def managed_pendo_database(tmp_path: Path):
    """创建独立 Pendo 数据库，并确保连接在测试结束时关闭。"""

    from plugins.pendo.services.db import Database

    database = Database(str(tmp_path / "pendo.db"))
    try:
        yield database
    finally:
        database.cleanup()


def reset_pendo_runtime_config() -> None:
    """复位测试修改的进程内配置，不给生产配置类增加测试入口。"""

    PendoConfig._runtime_settings = PendoConfig._RUNTIME_DEFAULTS


def log_operation(db, user_id, action, item_type=None, item_id=None, details=None) -> None:
    """直接写入一条操作日志，供撤销和清理用例准备数据。"""

    with db.transaction() as conn:
        db._log_operation_with_cursor(
            conn.cursor(),
            user_id   = user_id,
            action    = action,
            item_type = item_type,
            item_id   = item_id,
            details   = details,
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

    db_ops.set_database_singleton(db)
    try:
        yield pendo_context(data_dir=data_dir, **attributes)
    finally:
        db_ops.set_database_singleton(None)


def reject_inserts(db: Any, table: str, message: str, *, action: str | None = None) -> str:
    """让存储层拒绝向 ``table`` 插入行并以 ``message`` 中止，模拟写入在前序改动之后失败。

    给出 ``action`` 时只拒绝 ``action`` 列等于它的行（用于操作日志）。返回触发器名，
    测试要“恢复存储”时用 ``DROP TRIGGER`` 删掉它。
    """

    name       = f"reject_{table}_{action or 'insert'}"
    guard      = f"WHEN NEW.action = '{action}' " if action is not None else ""
    connection = db.get_connection()
    with connection:
        connection.execute(
            f"CREATE TRIGGER {name} BEFORE INSERT ON {table} "
            f"{guard}BEGIN SELECT RAISE(ABORT, '{message}'); END"
        )
    return name


def seed_sent_reminder(db, item_id: str, remind_time: str) -> None:
    """领用并确认一次提醒，构造已发送的历史记录。"""
    token = db.claim_reminder(item_id, remind_time)
    assert token and db.complete_reminder_claim(item_id, remind_time, token)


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


def assert_cny_aggregate(actual: Any, expected: dict[str, int | float]) -> None:
    """兼验选中币种、各币种汇总和已有整数分计算结果。"""
    assert actual == {**expected, "currency": "CNY", "by_currency": {"CNY": expected}}


# 保留真实数据库的默认值、校验、事务和返回 ID。
def insert_item(db, owner_id, kind, title, **fields):
    return db.insert_item({"owner_id": owner_id, "type": kind, "title": title, **fields})
