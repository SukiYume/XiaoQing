"""QingPet 测试数据库与插件运行时 fixture。"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.sdk.interfaces import PluginCapabilities, PluginPrincipal
from tests.helpers.plugin_manager_test_support import shipped_commands


@pytest.fixture
def qingpet_db(tmp_path: Path):
    """创建独立 QingPet 数据库，并统一走公开清理入口。"""

    from plugins.qingpet.services.database import Database

    database = Database(str(tmp_path / "qingpet.db"))
    try:
        yield database
    finally:
        database.cleanup()


@pytest.fixture
def qingpet_sql() -> Callable[..., list[sqlite3.Row]]:
    """返回在数据库文件上执行一条语句的函数：另开连接，提交后关闭，返回全部结果行。"""

    def run(database, statement: str, params: tuple = ()) -> list[sqlite3.Row]:
        with closing(sqlite3.connect(database.db_path)) as connection:
            connection.row_factory = sqlite3.Row
            rows                   = connection.execute(statement, params).fetchall()
            connection.commit()
            return rows

    return run


@pytest.fixture
async def qingpet_runtime(tmp_path: Path):
    """经插件自己的 init 打开真实数据库；测试另开一个句柄读写同一个库文件。"""

    from plugins.qingpet import main as qingpet_main
    from plugins.qingpet.services.database import Database

    catalog = tuple(spec.catalog for spec in shipped_commands("qingpet", qingpet_main.handle))
    context = SimpleNamespace(
        data_dir            = tmp_path,
        get_command_catalog = lambda: catalog,
        command_invocation  = None,
        request_id          = "pet-test",
        capabilities        = PluginCapabilities(),
        principal=PluginPrincipal(kind="lifecycle"),
    )
    await qingpet_main.init(context)
    database = Database(str(tmp_path / "qingpet" / "qingpet.db"))
    try:
        yield context, database
    finally:
        database.cleanup()
        await qingpet_main.shutdown(context)
