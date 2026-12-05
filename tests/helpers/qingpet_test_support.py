"""QingPet 测试辅助：在真实 SQLite 库上制造存储层写入失败；像 Core 一样解析后调用任务处理器。"""

from __future__ import annotations

import sqlite3

from core.router import resolve_catalog_invocation
from plugins.qingpet import main as qingpet_main
from plugins.qingpet.commands.advanced_commands import handle_task
from plugins.qingpet.services.database import Database
from tests.helpers.command_catalog_test_support import shipped_commands

QINGPET_ROOT = shipped_commands("qingpet", qingpet_main.handle)[0].catalog


def fail_updates_to(database: Database, table: str) -> None:
    """让之后对 ``table`` 的所有更新都失败，模拟存储层写入失败；事务应整体回滚。"""

    connection = database._get_connection()
    connection.execute(
        f"""CREATE TRIGGER fail_{table}_write BEFORE UPDATE ON {table}
            BEGIN SELECT RAISE(ABORT, 'injected {table} write failure'); END"""
    )
    connection.commit()


def task_via_core(user_id: str, group_id: int, args: str, db: Database) -> tuple[bool, str]:
    """按 plugin.json 的目录解析 ``/宠物 task <args>``，再把解析结果交给任务处理器。"""

    invocation = resolve_catalog_invocation(QINGPET_ROOT, f"task {args}")
    return handle_task(
        user_id, group_id, invocation.remainder_after(1), db, command_invocation=invocation
    )


class FailingStatement:
    def __init__(self, connection: sqlite3.Connection, fragment: str, occurrence: int = 1):
        self.connection = connection
        self.fragment   = " ".join(fragment.upper().split())
        self.occurrence = occurrence
        self.matches    = 0

    def execute(self, sql, parameters=()):
        normalized = " ".join(str(sql).upper().split())
        if self.fragment in normalized:
            self.matches += 1
            if self.matches == self.occurrence:
                raise sqlite3.OperationalError("injected statement failure")
        return self.connection.execute(sql, parameters)

    def __getattr__(self, name):
        return getattr(self.connection, name)


class FailingCommit:
    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection
        self.failed     = False

    def commit(self):
        if not self.failed:
            self.failed = True
            raise sqlite3.OperationalError("injected commit failure")
        return self.connection.commit()

    def __getattr__(self, name):
        return getattr(self.connection, name)
