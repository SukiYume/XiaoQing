"""从 Pendo 数据库删掉日程和日程集合各自的 ``timezone`` 列。一次性脚本，各部署升级完后删除。

Pendo 只按用户设置里的时区（``user_settings.timezone``）解释和显示时间，日程（``items``）和日程集合
（``event_collections``）不再各存一个时区。时间戳本来就按 UTC 保存，这一步只删这两列，不改任何值。

每个部署运行一次：停掉机器人，把数据库复制一份留作回退，然后在部署的源码目录运行::

    python scripts/migrate_pendo_single_timezone.py data/pendo/pendo.db

再启动新版本。列已经删掉时脚本只报告，不再改动。删列用 SQLite 的 ``ALTER TABLE ... DROP COLUMN``，
需要 SQLite 3.35 或更新的版本。
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

# 要删掉 timezone 列的表；user_settings.timezone 就是用户时区，保留
TABLES = ("items", "event_collections")


def drop_timezone_columns(db_path: Path) -> list[str]:
    """在一个事务里删掉 ``TABLES`` 中还在的 ``timezone`` 列，返回删过列的表。"""

    with closing(sqlite3.connect(db_path, isolation_level=None)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        dropped = [
            table
            for table in TABLES
            if "timezone" in {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        ]
        for table in dropped:
            conn.execute(f"ALTER TABLE {table} DROP COLUMN timezone")
        conn.execute("COMMIT")
    return dropped


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="从 Pendo 数据库删掉日程和日程集合的 timezone 列")
    parser.add_argument("db_path", type=Path, help="Pendo 数据库，部署里是 data/pendo/pendo.db")
    args = parser.parse_args(argv)
    if sqlite3.sqlite_version_info < (3, 35, 0):
        print(
            f"删列需要 SQLite 3.35 或更新的版本，当前是 {sqlite3.sqlite_version}", file=sys.stderr
        )
        return 2
    # sqlite3.connect 遇到不存在的路径会新建空库，路径写错时要先拦下
    if not args.db_path.is_file():
        print(f"找不到数据库：{args.db_path}", file=sys.stderr)
        return 2
    dropped = drop_timezone_columns(args.db_path)
    if dropped:
        print(f"已删掉 timezone 列：{'、'.join(dropped)}")
    else:
        print("timezone 列已经不在，没有改动。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
