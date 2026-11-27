"""QingPet 测试辅助：在真实 SQLite 库上制造存储层写入失败；像 Core 一样解析后调用任务处理器。"""

from __future__ import annotations

from core.router import resolve_catalog_invocation
from plugins.qingpet import main as qingpet_main
from plugins.qingpet.commands.advanced_commands import handle_task
from plugins.qingpet.services.database import Database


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

    invocation = resolve_catalog_invocation(qingpet_main._local_catalog_root(), f"task {args}")
    return handle_task(
        user_id, group_id, invocation.remainder_after(1), db, command_invocation=invocation
    )
