# 两端共用的微信镜像。分片游标用于增量读取，全局序号用于断线续传和顺序分诊。

import sqlite3
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path
from typing import Any

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS sync(
    id INTEGER PRIMARY KEY, seq INTEGER DEFAULT 0, imported INTEGER DEFAULT 0, handled INTEGER DEFAULT 0
);
INSERT OR IGNORE INTO sync(id) VALUES (1);
CREATE TABLE IF NOT EXISTS positions(
    shard TEXT, chat TEXT, sort_seq INTEGER, local_id INTEGER, PRIMARY KEY(shard,chat)
);
CREATE TABLE IF NOT EXISTS cutoff(chat TEXT PRIMARY KEY, sort_seq INTEGER, local_id INTEGER);

CREATE TABLE IF NOT EXISTS contacts(seq INTEGER PRIMARY KEY, chat TEXT, name TEXT);
CREATE TABLE IF NOT EXISTS sessions(seq INTEGER PRIMARY KEY, chat TEXT, name TEXT);
CREATE INDEX IF NOT EXISTS contact_chat ON contacts(chat);
CREATE INDEX IF NOT EXISTS session_chat ON sessions(chat);
CREATE TABLE IF NOT EXISTS messages(
    seq INTEGER PRIMARY KEY, shard TEXT, chat TEXT, local_id INTEGER, sort_seq INTEGER,
    server_id TEXT, time INTEGER, type INTEGER, sender TEXT, mine INTEGER, text TEXT,
    source TEXT, quote TEXT, revoke TEXT, hot INTEGER,
    UNIQUE(shard,chat,local_id,revoke)
);
CREATE UNIQUE INDEX IF NOT EXISTS server_message ON messages(chat,server_id,revoke)
    WHERE server_id NOT IN ('','0');
CREATE INDEX IF NOT EXISTS recent ON messages(sort_seq,local_id);
CREATE INDEX IF NOT EXISTS chat_recent ON messages(chat,sort_seq,local_id);
CREATE INDEX IF NOT EXISTS inbox ON messages(seq) WHERE hot=1;
CREATE VIRTUAL TABLE IF NOT EXISTS body USING fts5(
    text, content=messages, content_rowid=seq, tokenize=trigram
);
CREATE TRIGGER IF NOT EXISTS index_message AFTER INSERT ON messages BEGIN
    INSERT INTO body(rowid,text) VALUES (new.seq,new.text);
END;
"""

WITH_NAME = """
SELECT m.*, coalesce(
    nullif((SELECT name FROM sessions WHERE chat=m.chat ORDER BY seq DESC LIMIT 1),''),
    nullif((SELECT name FROM contacts WHERE chat=m.chat ORDER BY seq DESC LIMIT 1),''),
    m.chat
) AS name, CASE WHEN m.mine THEN '我' ELSE coalesce(
    nullif((SELECT name FROM contacts WHERE chat=m.sender ORDER BY seq DESC LIMIT 1),''),
    m.sender
) END AS sender_name FROM messages m
"""


def message(row: sqlite3.Row) -> dict[str, Any]:
    return {**row, "kind": "message", "mine": bool(row["mine"]), "hot": bool(row["hot"])}


class Mirror:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path           = path
        self.db             = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    def positions(self, shard: str) -> dict[str, tuple[int, int]]:
        rows = self.db.execute(
            "SELECT chat,sort_seq,local_id FROM positions WHERE shard=?", (shard,)
        )
        return {chat: (sort_seq, local_id) for chat, sort_seq, local_id in rows}

    def finish_import(self) -> None:
        # 每会话取所有分片中最大的二元组，后续重启继续沿用首次水位。
        with self.db:
            if self.db.execute("UPDATE sync SET imported=1 WHERE imported=0").rowcount:
                self.db.execute("""
                    INSERT OR REPLACE INTO cutoff
                    SELECT chat,sort_seq,local_id FROM positions ORDER BY sort_seq,local_id
                """)

    def imported(self) -> bool:
        return bool(self.db.execute("SELECT imported FROM sync").fetchone()[0])

    def cursor(self) -> int:
        return int(self.db.execute("SELECT seq FROM sync").fetchone()[0])

    def ingest(self, rows: Iterable[dict[str, Any]]) -> None:
        self._store(rows, remote=False)

    def receive(self, rows: list[dict[str, Any]]) -> None:
        self._store(rows, remote=True)

    def _advance(self, row: dict[str, Any], imported: bool) -> bool:
        # 分片读取进度单调推进。分诊资格只与首次切换水位比较，保留乱序到达的新消息。
        self.db.execute(
            """
            INSERT INTO positions VALUES (:shard,:chat,:sort_seq,:local_id)
            ON CONFLICT(shard,chat) DO UPDATE SET sort_seq=:sort_seq,local_id=:local_id
            WHERE (sort_seq,local_id)<(:sort_seq,:local_id)
            """,
            row,
        )
        if not imported:
            return False
        previous = self.db.execute(
            "SELECT sort_seq,local_id FROM cutoff WHERE chat=?", (row["chat"],)
        ).fetchone()
        return previous is None or (row["sort_seq"], row["local_id"]) > tuple(previous)

    def _store(self, rows: Iterable[dict[str, Any]], *, remote: bool) -> None:
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            seq, imported = self.db.execute("SELECT seq,imported FROM sync").fetchone()
            for row in rows:
                if remote:
                    if row["seq"] <= seq:
                        continue
                    if row["seq"] != seq + 1:
                        raise ValueError(f"微信同步缺少序号 {seq + 1}")

                kind = row["kind"]
                if kind in ("contact", "session"):
                    # 名称变动保留独立序号，重连时可以顺序补齐。
                    if not remote:
                        last = self.db.execute(
                            f"SELECT name FROM {kind}s WHERE chat=? ORDER BY seq DESC LIMIT 1",
                            (row["chat"],),
                        ).fetchone()
                        if last and last[0] == row["name"]:
                            continue
                    self.db.execute(
                        f"INSERT INTO {kind}s VALUES (?,?,?)", (seq + 1, row["chat"], row["name"])
                    )
                elif kind == "message":
                    hot = row["hot"] if remote else self._advance(row, imported)
                    # 原地撤回和原文共用 local_id，通过 revoke 分开保存。
                    inserted = self.db.execute(
                        """
                        INSERT INTO messages VALUES (
                            :seq,:shard,:chat,:local_id,:sort_seq,:server_id,:time,:type,:sender,
                            :mine,:text,:source,:quote,:revoke,:hot
                        ) ON CONFLICT DO NOTHING
                        """,
                        {**row, "seq": seq + 1, "hot": hot},
                    )
                    if not inserted.rowcount:
                        if remote:
                            raise ValueError(f"微信同步序号 {seq + 1} 与现有消息重复")
                        continue
                else:
                    raise ValueError(f"未知镜像记录类型 {kind}")
                seq += 1
            self.db.execute("UPDATE sync SET seq=?", (seq,))

    def batch(self, after: int, limit: int = 200) -> list[dict[str, Any]]:
        # 同时有新数据写入时，三张表仍读取同一段连续序号。
        end     = min(self.cursor(), after + limit)
        records = []
        for kind in ("message", "contact", "session"):
            rows = self.db.execute(f"SELECT * FROM {kind}s WHERE seq>? AND seq<=?", (after, end))
            for row in rows:
                records.append(
                    message(row) if kind == "message" else {**row, "kind": kind, "hot": False}
                )
        return sorted(records, key=lambda record: record["seq"])

    def pending(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self.db.execute(
            """SELECT * FROM messages WHERE hot=1 AND seq>(SELECT handled FROM sync)
               ORDER BY seq LIMIT ?""",
            (limit,),
        )
        return [message(row) for row in rows]

    def handled(self, seq: int) -> None:
        """推进消费水位。由调用方提交，和这批消息带来的改动在同一个事务里。"""

        self.db.execute("UPDATE sync SET handled=max(handled,?)", (seq,))

    def find(self, seq: int) -> dict[str, Any]:
        return message(self.db.execute(WITH_NAME + " WHERE seq=?", (seq,)).fetchone())

    def history(self, row: dict[str, Any], limit: int = 8) -> list[dict[str, Any]]:
        """同一会话里早于 ``row`` 的最近几条消息，按时间先后排列。"""

        rows = self.db.execute(
            WITH_NAME
            + """ WHERE m.chat=? AND (sort_seq,local_id)<(?,?) AND revoke=''
                  ORDER BY sort_seq DESC,local_id DESC LIMIT ?""",
            (row["chat"], row["sort_seq"], row["local_id"], limit),
        )
        return [message(item) for item in reversed(rows.fetchall())]

    def search(self, query: str = "", *, chat: str = "", limit: int = 10) -> list[dict[str, Any]]:
        """按正文检索，不给关键词时取最近几条。使用自己的连接，可以在任意线程调用。"""

        sql    = WITH_NAME + " WHERE 1"
        params = []
        if chat:
            sql += " AND m.chat=?"
            params.append(chat)
        if len(query) >= 3:
            sql += " AND seq IN (SELECT rowid FROM body WHERE body MATCH ?)"
            params.append('"' + query.replace('"', '""') + '"')
        elif query:
            # 三元分词无法索引一两个字的短语，直接匹配正文。
            sql += " AND instr(lower(text),lower(?))"
            params.append(query)
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            rows           = db.execute(
                sql + " ORDER BY sort_seq DESC,local_id DESC,seq DESC LIMIT ?", (*params, limit)
            )
            return [message(row) for row in rows]
