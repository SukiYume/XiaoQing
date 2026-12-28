# 两端共用的微信镜像。本机按全局序号追加，远端从同一个序号断点续传，再按序号顺序消费。

import sqlite3
from collections.abc import Iterable, Sequence
from contextlib import closing
from pathlib import Path
from typing import Any

# 首次同步时，一批消息连同全文索引可能要写好几秒。其他连接最多等这么久（秒）的锁。
LOCK_TIMEOUT = 30.0

# started 是本机第一次启动的时刻。发送时间不晚于它的消息都算历史，什么时候导入都不分诊。
SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS sync(
    id INTEGER PRIMARY KEY, started INTEGER, seq INTEGER DEFAULT 0,
    imported INTEGER DEFAULT 0, handled INTEGER DEFAULT 0
);
INSERT OR IGNORE INTO sync(id,started) VALUES (1,CAST(strftime('%s','now') AS INTEGER));
CREATE TABLE IF NOT EXISTS positions(
    shard TEXT, chat TEXT, local_id INTEGER, PRIMARY KEY(shard,chat)
);

CREATE TABLE IF NOT EXISTS contacts(seq INTEGER PRIMARY KEY, chat TEXT, name TEXT);
CREATE INDEX IF NOT EXISTS contact_chat ON contacts(chat);
CREATE TABLE IF NOT EXISTS messages(
    seq INTEGER PRIMARY KEY, chat TEXT, sort_seq INTEGER, server_id TEXT, time INTEGER,
    type INTEGER, sender TEXT, mine INTEGER, mentioned INTEGER, text TEXT,
    quote TEXT, quote_id TEXT, revoke INTEGER, hot INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS server_message ON messages(chat,server_id,revoke)
    WHERE server_id<>'';
"""

# 只有远端检索和分诊。本机不建这些索引，导入历史时少写一半。
SEARCH = """
CREATE TABLE IF NOT EXISTS tiers(chat TEXT PRIMARY KEY, tier TEXT);
CREATE INDEX IF NOT EXISTS recent ON messages(sort_seq);
CREATE INDEX IF NOT EXISTS chat_recent ON messages(chat,sort_seq);
CREATE INDEX IF NOT EXISTS inbox ON messages(seq) WHERE hot=1;
CREATE VIRTUAL TABLE IF NOT EXISTS body USING fts5(
    text, content=messages, content_rowid=seq, tokenize=trigram, columnsize=0
);
CREATE TRIGGER IF NOT EXISTS index_message AFTER INSERT ON messages BEGIN
    INSERT INTO body(rowid,text) VALUES (new.seq,new.text);
END;
"""

WITH_NAME = """
SELECT m.*, coalesce(
    nullif((SELECT name FROM contacts WHERE chat=m.chat ORDER BY seq DESC LIMIT 1),''), m.chat
) AS name, CASE WHEN m.mine THEN '我' ELSE coalesce(
    nullif((SELECT name FROM contacts WHERE chat=m.sender ORDER BY seq DESC LIMIT 1),''), m.sender
) END AS sender_name, EXISTS(
    SELECT 1 FROM messages r
    WHERE r.chat=m.chat AND r.server_id=m.server_id AND r.revoke=1 AND r.server_id<>''
) AS revoked FROM messages m
"""

TIERS   = ("all", "mention", "mute")
_SYSTEM = {
    "weixin",
    "filehelper",
    "fmessage",
    "newsapp",
    "mphelper",
    "medianote",
    "notifymessage",
    "brandsessionholder",
    "brandservicesessionholder",
}


def default_tier(chat: str) -> str:
    """没有单独设置过的会话按种类定档：私聊每条都分诊，群聊只看点名，系统号和公众号只归档。"""

    if chat.endswith("@chatroom"):
        return "mention"
    # 以 @ 开头的是微信自己的折叠入口，不是联系人。
    return "mute" if chat in _SYSTEM or chat.startswith(("gh_", "@")) else "all"


def _insert(db: sqlite3.Connection, row: dict[str, Any]) -> bool:
    if row["kind"] == "contact":
        # 改名另占一个序号，断线续传时按顺序补齐，查询取最后一个。
        db.execute("INSERT INTO contacts VALUES (:seq,:chat,:name)", row)
        return True
    if row["kind"] != "message":
        raise ValueError(f"未知镜像记录类型 {row['kind']}")
    inserted = db.execute(
        """INSERT INTO messages VALUES (
               :seq,:chat,:sort_seq,:server_id,:time,:type,:sender,:mine,:mentioned,:text,
               :quote,:quote_id,:revoke,:hot
           ) ON CONFLICT DO NOTHING""",
        row,
    )
    return inserted.rowcount == 1


class Mirror:
    def __init__(self, path: Path, *, searchable: bool = True):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.db = sqlite3.connect(path, timeout=LOCK_TIMEOUT)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA + SEARCH if searchable else SCHEMA)

    def close(self) -> None:
        self.db.close()

    # ───────────────────────────── 本机导入 ─────────────────────────────

    def started(self) -> int:
        return int(self.db.execute("SELECT started FROM sync").fetchone()[0])

    def positions(self, shard: str) -> dict[str, int]:
        return dict(
            self.db.execute(
                "SELECT chat,local_id FROM positions WHERE shard=?", (shard,)
            ).fetchall()
        )

    def names(self) -> dict[str, str]:
        return dict(self.db.execute("SELECT chat,name FROM contacts ORDER BY seq").fetchall())

    def finish_import(self) -> None:
        with self.db:
            self.db.execute("UPDATE sync SET imported=1")

    def progress(self) -> tuple[int, bool]:
        """最新序号，以及本机的历史是否已经全部导入。"""

        seq, imported = self.db.execute("SELECT seq,imported FROM sync").fetchone()
        return seq, bool(imported)

    def cursor(self) -> int:
        return self.progress()[0]

    def ingest(self, rows: Iterable[dict[str, Any]]) -> None:
        """本机导入一个库的新内容。消息和分片读取进度在同一个事务里提交。"""

        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            seq, started = self.db.execute("SELECT seq,started FROM sync").fetchone()
            tails: dict[tuple[str, str], int] = {}
            for row in rows:
                hot = False
                if row["kind"] == "message":
                    hot        = row["time"] > started
                    key        = (row["shard"], row["chat"])
                    tails[key] = max(tails.get(key, 0), row["local_id"])
                seq += _insert(self.db, {**row, "seq": seq + 1, "hot": hot})
            self.db.executemany(
                """INSERT INTO positions VALUES (?,?,?)
                   ON CONFLICT DO UPDATE SET local_id=max(local_id,excluded.local_id)""",
                [(*key, local_id) for key, local_id in tails.items()],
            )
            self.db.execute("UPDATE sync SET seq=?", (seq,))

    # ───────────────────────────── 同步 ─────────────────────────────

    def batch(self, after: int, limit: int) -> list[dict[str, Any]]:
        # 同时有新数据写入时，两张表仍读取同一段连续序号。
        end     = min(self.cursor(), after + limit)
        records = [
            {**row, "kind": kind}
            for kind in ("message", "contact")
            for row in self.db.execute(
                f"SELECT * FROM {kind}s WHERE seq>? AND seq<=?", (after, end)
            )
        ]
        return sorted(records, key=lambda record: record["seq"])

    def receive(self, rows: Sequence[dict[str, Any]]) -> None:
        """远端接收一批。已有的序号跳过，缺号时整批回滚。写全文索引较慢，用自己的连接，可以在线程里执行。"""

        with closing(sqlite3.connect(self.path, timeout=LOCK_TIMEOUT)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            seq = db.execute("SELECT seq FROM sync").fetchone()[0]
            for row in rows:
                if row["seq"] <= seq:
                    continue
                if row["seq"] != seq + 1:
                    raise ValueError(f"微信同步缺少序号 {seq + 1}")
                if not _insert(db, row):
                    raise ValueError(f"微信同步序号 {seq + 1} 与现有消息重复")
                seq += 1
            db.execute("UPDATE sync SET seq=?", (seq,))

    # ───────────────────────────── 远端消费 ─────────────────────────────

    def tier(self, chat: str) -> str:
        row = self.db.execute("SELECT tier FROM tiers WHERE chat=?", (chat,)).fetchone()
        return row["tier"] if row else default_tier(chat)

    def pending(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self.db.execute(
            """SELECT * FROM messages WHERE hot=1 AND seq>(SELECT handled FROM sync)
               ORDER BY seq LIMIT ?""",
            (limit,),
        )
        return [dict(row) for row in rows]

    def handled(self, seq: int) -> None:
        """推进消费水位。由调用方提交，和这批消息带来的改动在同一个事务里。"""

        self.db.execute("UPDATE sync SET handled=max(handled,?)", (seq,))

    def find(self, seq: int) -> dict[str, Any]:
        return dict(self.db.execute(WITH_NAME + " WHERE seq=?", (seq,)).fetchone())

    def context(self, batch: Sequence[int]) -> list[dict[str, Any]]:
        """``batch`` 里的来信，加上同会话里第一条之前 8 条、之后 20 条没有撤回的，按时间排列。"""

        first = self.find(batch[0])
        place = (first["chat"], first["sort_seq"], first["seq"])
        rows  = self.db.execute(
            WITH_NAME
            + f""" WHERE seq IN ({",".join("?" * len(batch))}) OR seq IN (
                SELECT seq FROM messages WHERE chat=? AND (sort_seq,seq)<(?,?) AND revoke=0
                ORDER BY sort_seq DESC,seq DESC LIMIT 8
            ) OR seq IN (
                SELECT seq FROM messages WHERE chat=? AND (sort_seq,seq)>(?,?) AND revoke=0
                ORDER BY sort_seq,seq LIMIT 20
            ) ORDER BY sort_seq,seq""",
            (*batch, *place, *place),
        )
        return [dict(row) for row in rows if row["seq"] in batch or not row["revoked"]]

    def latest(self) -> int | None:
        """最新一条消息的发送时间。"""

        row = self.db.execute("SELECT time FROM messages ORDER BY sort_seq DESC LIMIT 1").fetchone()
        return row["time"] if row else None

    # ───────────────────────────── 查询，可以在任意线程调用 ─────────────────────────────

    def _query(self, condition: str, params: Sequence[Any]) -> list[dict[str, Any]]:
        with closing(sqlite3.connect(self.path, timeout=LOCK_TIMEOUT)) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute(WITH_NAME + condition, params)]

    def chats(self) -> list[dict[str, Any]]:
        """每个会话最新的一条消息，按时间从新到旧排列。"""

        rows = self._query(
            """ JOIN (SELECT chat,max(sort_seq) AS top FROM messages WHERE revoke=0 GROUP BY chat) t
                ON m.chat=t.chat AND m.sort_seq=t.top WHERE m.revoke=0
                ORDER BY sort_seq DESC,seq DESC""",
            (),
        )
        latest: dict[str, dict[str, Any]] = {}
        for row in rows:
            latest.setdefault(row["chat"], row)
        return list(latest.values())

    def recent(self, chat: str, limit: int = 15) -> list[dict[str, Any]]:
        """一个会话最近的几条消息，按时间先后排列。"""

        rows = self._query(
            " WHERE m.chat=? AND revoke=0 ORDER BY sort_seq DESC,seq DESC LIMIT ?", (chat, limit)
        )
        return rows[::-1]

    def search(self, query: str, *, chat: str = "", limit: int = 10) -> list[dict[str, Any]]:
        """按正文检索，从新到旧排列。"""

        condition         = " WHERE revoke=0"
        params: list[Any] = []
        if chat:
            condition += " AND m.chat=?"
            params.append(chat)
        if len(query) >= 3:
            condition += " AND seq IN (SELECT rowid FROM body WHERE body MATCH ?)"
            params.append('"' + query.replace('"', '""') + '"')
        else:
            # 三元分词无法索引一两个字的短语，直接匹配正文。
            condition += " AND instr(lower(text),lower(?))"
            params.append(query)
        return self._query(condition + " ORDER BY sort_seq DESC,seq DESC LIMIT ?", (*params, limit))
