"""把 Pendo 数据库改成只用用户时区。一次性脚本，各部署升级完后删除。

Pendo 只按用户设置里的时区（``user_settings.timezone``）解释和显示时间，库里的时间都按 UTC 保存。这一步做两件事：

- 删掉日程（``items``）和日程集合（``event_collections``）各自的 ``timezone`` 列，时间戳本来就是 UTC，不改值；
- 早期写入的导入导出记录时间（``transfer_logs.created_at``、``imported_bundles.imported_at``）不带偏移，
  按该用户的时区读，换成 UTC。这些值当时按服务器本地时间写入，服务器时区和用户时区不同时，换算后的
  这几条记录会差出两个时区之差，只影响导入导出记录的显示。

每个部署运行一次：停掉机器人，把数据库复制一份留作回退，然后在部署的源码目录运行::

    python scripts/migrate_pendo_single_timezone.py data/pendo/pendo.db

再启动新版本。已经迁移过的数据库再运行时脚本只报告，不再改动。删列用 SQLite 的
``ALTER TABLE ... DROP COLUMN``，需要 SQLite 3.35 或更新的版本。
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

# 要删掉 timezone 列的表；user_settings.timezone 就是用户时区，保留
TABLES = ("items", "event_collections")
# 可能存着不带偏移的时间的 (表, 列)
LEGACY_TIMES = (("transfer_logs", "created_at"), ("imported_bundles", "imported_at"))
# 没有设置记录的用户用 Pendo 的默认时区
DEFAULT_TIMEZONE = "Asia/Shanghai"


def migrate(db_path: Path) -> tuple[list[str], int]:
    """在一个事务里删掉 timezone 列、把不带偏移的记录时间换成 UTC，返回 (删过列的表, 换过的时间条数)。"""

    with closing(sqlite3.connect(db_path, isolation_level=None)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        dropped = [
            table
            for table in TABLES
            if "timezone" in {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        ]
        for table in dropped:
            conn.execute(f"ALTER TABLE {table} DROP COLUMN timezone")

        zones     = dict(conn.execute("SELECT user_id, timezone FROM user_settings"))
        converted = 0
        for table, column in LEGACY_TIMES:
            rows = conn.execute(f"SELECT rowid, owner_id, {column} FROM {table}").fetchall()
            for rowid, owner_id, value in rows:
                parsed = datetime.fromisoformat(value)
                if parsed.tzinfo is not None:
                    continue
                zone = ZoneInfo(zones.get(owner_id) or DEFAULT_TIMEZONE)
                utc = parsed.replace(tzinfo=zone).astimezone(UTC).isoformat(timespec="seconds")
                conn.execute(f"UPDATE {table} SET {column} = ? WHERE rowid = ?", (utc, rowid))
                converted += 1
        conn.execute("COMMIT")
    return dropped, converted


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="把 Pendo 数据库改成只用用户时区")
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
    dropped, converted = migrate(args.db_path)
    if not dropped and not converted:
        print("已经迁移过，没有改动。")
        return 0
    print(f"已删掉 timezone 列：{'、'.join(dropped) or '无'}；换成 UTC 的记录时间：{converted} 条")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
