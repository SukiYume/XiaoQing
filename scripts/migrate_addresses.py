"""把 6.0.0 实例的配置和数据离线升级到通道地址格式。一次性脚本，各实例升级完后删除。

先把整个旧部署目录另外复制一份。``--rollback`` 只恢复 ``config`` 和数据目录，要退回 6.0.0 还得从这份
复制里换回旧程序和旧的公开配置，它们会被同步覆盖。

停掉机器人、监控和其他写入进程，把程序换成新版本。``sync_to_remote.sh`` 会带来新格式的公开配置，
密钥仍是部署机上的旧文件，脚本会一起处理。然后在部署机的源码目录依次运行::

    python scripts/migrate_addresses.py --root . --legacy-channel qq --dry-run --output work/check-addresses
    python scripts/migrate_addresses.py --root . --legacy-channel qq --apply --output work/backups/addresses
    python scripts/migrate_addresses.py --root . --verify

``--output`` 是同一磁盘上尚未创建的目录，里面有密钥和私有数据，确认升级无误后删除。启动后重新签发
Pendo Widget 令牌，并用 ``/adnmb feed add`` 重新添加 A 岛订阅（匿名标识由账号算出，账号写法变了）。

转换过程：

1. 把 ``config`` 和数据目录复制到 ``<output>/candidate``，原目录全程不打开。
2. 在副本上删掉新版本不再读写的文件和字段，再转换配置、数据库、JSON 文件和文件名。聊天正文、日志和
   历史备份保留原文，Pendo 网页演示空间清掉。
3. 用运行时的加载代码校验副本，并按形状扫描旧地址残留，有残留就报出位置。
4. ``--apply`` 时整目录换位，原目录留在 ``<output>/original``。中途失败会自动换回，换不回去时留下
   ``.address-migration.lock``，应用不会启动，按锁文件里的路径核对后再解除。

启动机器人之前可以把 ``--apply`` 换成 ``--rollback`` 恢复原目录。机器人写过数据后会拒绝回滚。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import uuid
from collections import Counter
from contextlib import closing
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.sdk.address import (
    channel_name,
    format_owner_id,
    format_scope,
    parse_owner_id,
    parse_scope,
)
from core.shared.atomic_store import atomic_write_text
from plugins.codex.main import agent_session_label
from plugins.qingpet.services.database_identity import reference_owner
from plugins.qingpet.utils.constants import PetPersonality, PetStatus
from scripts.upgrade_pendo import upgrade_pendo

MARKER     = ".address-format"
LOCK       = ".address-migration.lock"
PENDO_DB   = "pendo/pendo.db"
QINGPET_DB = "qingpet/qingpet/qingpet.db"

# 6.0.0 的账号是 QQ 号，至少五位。u/g 加编号是私聊和群的范围，private:/group: 加编号是投递目标。
NUMBER   = r"[1-9]\d{4,}"
DIGITS   = re.compile(NUMBER)
SCOPE    = re.compile(rf"(topic:)?([ug])({NUMBER})(?=$|[.:])")
TARGET   = re.compile(rf"(private|group):({NUMBER})")
PERSON   = re.compile(rf"person:({NUMBER})")
OLD_NAME = re.compile(rf"(?:^[ug]|_private_|_group_|agent-[ug]|references_){NUMBER}(?=$|[.-])")

# 取值是账号编号的字段补上通道名，取值是通道内编号的字段保留原编号。
OWNER_FIELDS = {"owner", "owner_id", "person_id", "recipient", "notify_user_id", "user"}
PEER_FIELDS  = {
    "user_id",
    "group_id",
    "target_id",
    "owner_user_id",
    "target_group_id",
    "self_id",
}
# 用户原话、模型输出和命令参数保留原文。
FREE_TEXT = {
    "args",
    "arguments",
    "command_args",
    "message",
    "segments",
    "request_text",
    "request_texts",
    "content",
    "text",
    "result",
    "response",
    "prompt",
    "headers",
    "cookies",
    "token",
    "raw",
}
# 这些插件的 JSON 按字段名转换账号和编号，其他插件只按范围的形状检查。
ADDRESS_PLUGINS = {
    "ads_paper",
    "arxiv_filter",
    "chat",
    "chime",
    "codex",
    "earthquake",
    "example_source",
    "scheduled_receipts",
    "smalltalk",
    "xiaoai",
    "xiaoqing_agent",
    "xiaoqing_chat",
    "xiaoqing_companion",
    "xiaoqing_life",
    "xiaoqing_memory",
}
# 新版本不再读写的文件和目录（相对数据目录）：状态文件的副本和隔离件，已停用功能留下的聊天内容。
RETIRED_PATHS = (
    "**/*.json.bak",
    "**/*.json.corrupt*",
    "arxiv_filter/claim-*",
    "earthquake/earthquake.checkpoint.json",
    "earthquake/earthquake.json.recovery-required",
    "xiaoqing_chat/action_history",
    "xiaoqing_chat/bw_learner/reflect_trackers.json",
    "xiaoqing_chat/bw_learner/reflector_state.json",
    "xiaoqing_chat/fact_extraction",
    "xiaoqing_chat/goal_state",
    "xiaoqing_chat/heartflow",
    "xiaoqing_chat/hippo_memorizer",
    "xiaoqing_chat/life/open_loops",
    "xiaoqing_chat/life/self_timeline.json",
    "xiaoqing_chat/pfc_state",
    "xiaoqing_chat/plan_reply_log",
    "xiaoqing_chat/review_sessions",
    "xiaoqing_chat/thinking_back",
    "xiaoqing_chat/vdb",
    "xiaoqing_life/frontier.json",
    "xiaoqing_life/snapshots.json",
)
# 生活插件各文件里不再读写的字段。
RETIRED_LIFE_FIELDS = {
    "state.json": {
        "habits",
        "judged_replies",
        "last_reward",
        "last_session_at",
        "preferences",
        "repairs",
        "shown",
        "topic_penalty",
    },
    "threads.json": {
        "depth",
        "events",
        "methods_used",
        "next_action",
        "parent_id",
        "resume_hint",
    },
    "episodes.json"  : {"aspects", "dense_moment", "duration_s"},
    "learnings.json" : {"last_used"},
    "methods.json"   : {"from_thread", "last_used", "uses", "wins"},
    "resonances.json": {"last_used", "moment", "quote_from"},
}
RETIRED_EVIDENCE_FIELDS = {"aspect_dislike", "aspect_like", "mixed"}
ONEBOT_SETTINGS         = (
    "default_group_ids",
    "enable_ws_client",
    "enable_inbound_server",
    "napcat_account",
    "onebot_ws_uri",
    "onebot_http_base",
    "ws_queue_size",
    "inbound_ws_uri",
    "inbound_http_base",
    "inbound_trusted_tls_proxy",
    "inbound_ws_max_workers",
    "inbound_ws_broadcast_timeout_seconds",
    "connect_notification",
    "connect_notification_min_interval_seconds",
)
ONEBOT_SECRETS  = ("inbound_token", "onebot_token")
RENAMED_OPTIONS = {
    "qingssh": {
        f"qq_{name}": f"delivery_{name}"
        for name in (
            "max_actions",
            "max_text_chars",
            "max_message_chars",
            "head_chars",
            "tail_chars",
            "send_interval_seconds",
            "send_timeout_seconds",
        )
    },
    "codex": {
        "max_qq_text_chars": "max_delivery_text_chars",
        "max_qq_images"    : "max_delivery_images",
    },
}


def distinct(pairs):
    """合并键值对，转换后撞键时报错。"""

    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key after address conversion")
        result[key] = value
    return result


def read_rows(path: Path) -> Any:
    text = path.read_text("utf-8-sig")
    try:
        if ".jsonl" in path.name:
            return [json.loads(line) for line in text.splitlines() if line.strip()]
        return json.loads(text)
    except ValueError as exc:
        raise ValueError(f"{path} 不是完整的 JSON：{exc}") from exc


def write_rows(path: Path, value: Any) -> None:
    if ".jsonl" in path.name:
        text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in value)
    else:
        text = json.dumps(value, ensure_ascii=False, indent=2) + "\n"
    atomic_write_text(path, text)


def data_files(data: Path):
    """数据目录里由程序读写的文件。工作目录里的用户文件和历史备份保持原样。"""

    for path in sorted(data.rglob("*")):
        parts = path.relative_to(data).parts
        if path.is_file() and "workspaces" not in parts and "backups" not in parts:
            yield path


def json_files(data: Path):
    for path in data_files(data):
        if path.suffix in {".json", ".jsonl"}:
            yield path


# ───────────────────────────── 转换 ─────────────────────────────


class Converter:
    def __init__(self, legacy: str, data: Path) -> None:
        self.legacy        = channel_name(legacy)
        self.data          = data
        self.counts        = Counter()
        self.peers         = set()  # 转换过的编号，用来检查有没有漏掉的裸编号
        self.delivery_keys = {}  # Pendo 周期投递的旧键到新键，数据库和回执共用
        self.plugin        = ""  # 正在转换的文件属于哪个插件

    def owner(self, value: Any) -> str:
        self.peers.add(str(value))
        return format_owner_id(self.legacy, value)

    def scope(self, kind: str, number: Any) -> str:
        self.peers.add(str(number))
        return format_scope(self.legacy, "group" if kind[0] == "g" else "private", number)

    def text(self, value: str) -> str:
        """按整串的形状转换范围、投递目标、人物主题、Codex 会话名和工作目录路径。"""

        if match := TARGET.fullmatch(value):
            scope = self.scope(*match.groups())
            # 长期记忆用 group:<范围> 表示群主题，其他地方是投递目标。
            return f"group:{scope}" if self.plugin == "xiaoqing_memory" else scope
        if match := PERSON.fullmatch(value):
            return "person:" + self.owner(match[1])
        if match := SCOPE.match(value):
            value = (match[1] or "") + self.scope(match[2], match[3]) + value[match.end() :]
        return re.sub(
            rf"(?:(?<=agent-)|(?<=workspaces/)|(?<=workspaces\\))([ug])({NUMBER})(?![\w])",
            self._nested,
            value,
        )

    def _nested(self, match: re.Match[str]) -> str:
        scope = self.scope(match[1], match[2])
        if match.string[: match.start()].endswith("agent-"):
            return agent_session_label(scope).removeprefix("agent-")
        return scope

    def value(self, value: Any, field: str = "") -> Any:
        if field in FREE_TEXT:
            return value
        if isinstance(value, dict):
            return distinct((self.text(k), self.value(v, k)) for k, v in value.items())
        if isinstance(value, list):
            return [self.value(item, field) for item in value]
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            return value
        if field in OWNER_FIELDS and DIGITS.fullmatch(str(value)):
            return self.owner(value)
        if field in PEER_FIELDS and value:
            if DIGITS.fullmatch(str(value)):
                self.peers.add(str(value))
            return str(value)
        return self.text(value) if isinstance(value, str) else value

    # ── 配置 ──

    def config(self, directory: Path) -> dict[str, Any]:
        paths     = (directory / "config.json", directory / "secrets.json")
        originals = [read_rows(path) for path in paths]
        documents = self.settings(*originals)
        for path, original, document in zip(paths, originals, documents, strict=True):
            if document != original:
                self.counts["configs"] += 1
                rewrite_config(path, original, document)
        return documents[0]

    def settings(self, cfg, secret) -> tuple[dict[str, Any], dict[str, Any]]:
        """公开配置和密钥的新写法，传入的原件不变。"""

        cfg, secret = json.loads(json.dumps(cfg)), json.loads(json.dumps(secret))
        for document, fields in ((cfg, ONEBOT_SETTINGS), (secret, ONEBOT_SECRETS)):
            flat = {key: document.pop(key) for key in fields if key in document}
            if not flat:
                continue
            channel = document.setdefault("channels", {}).setdefault(self.legacy, {})
            if document is cfg:
                channel.setdefault("type", "onebot")
            for key, value in flat.items():
                if channel.setdefault(key, value) != value:
                    raise ValueError(f"conflicting channel setting {key}")
        if self.legacy not in cfg.get("channels", {}):
            raise ValueError("unknown legacy channel instance")
        for settings in cfg["channels"].values():
            if "default_group_ids" in settings:
                settings["default_group_ids"] = [
                    str(group) for group in settings["default_group_ids"]
                ]
        plugins = cfg.get("plugins", {})
        for name, section in plugins.items():
            if not isinstance(section, dict):
                continue
            renamed       = RENAMED_OPTIONS.get(name, {})
            plugins[name] = distinct((renamed.get(k, k), v) for k, v in section.items())
            for rule in [*section.get("schedules", {}).values(), section.get("proactive", {})]:
                if "group_ids" in rule:
                    rule["group_ids"] = [
                        self.owner(group) if DIGITS.fullmatch(str(group)) else group
                        for group in rule["group_ids"]
                    ]
            for key in ("default_on", "offer_scopes"):
                if key in section:
                    plugins[name][key] = [self.text(scope) for scope in section[key]]
        if "admin_user_ids" in secret:
            secret["admin_user_ids"] = [
                self.owner(user) if DIGITS.fullmatch(str(user)) else user
                for user in secret["admin_user_ids"]
            ]
        return cfg, secret

    # ── 数据库 ──

    def pendo(self, path: Path) -> None:
        from plugins.pendo.services.db_reminders import ReminderRepositoryMixin
        from plugins.pendo.services.db_schema import (
            _create_event_projection_triggers,
            configure_connection,
        )

        delivery_key = ReminderRepositoryMixin.scheduled_delivery_key
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA journal_mode=DELETE")
            configure_connection(db)
            with db:
                self.counts.update(upgrade_pendo(db))
                self.drop_demo_spaces(db)
                # 地址重写不算用户编辑，日程集合的版本保持不变。
                db.execute("DROP TRIGGER event_collection_version_update")
                for task, user, period, old in db.execute(
                    "SELECT task_name, owner_id, period_key, delivery_key FROM scheduled_delivery_outbox"
                ).fetchall():
                    new                     = delivery_key(task, self.owner(user), period)
                    self.delivery_keys[old] = new
                    db.execute(
                        "UPDATE scheduled_delivery_outbox SET delivery_key=? WHERE delivery_key=?",
                        (new, old),
                    )
                self.owner_columns(db)
                for table in ("items", "event_collections"):
                    for row, raw in db.execute(
                        f"SELECT rowid, context FROM {table} WHERE context > ''"
                    ).fetchall():
                        context = json.loads(raw)
                        if not isinstance(context, dict):
                            continue
                        if context.get("group_id"):
                            context["channel_id"] = self.legacy
                            context["group_id"]   = str(context["group_id"])
                        if origin := context.get("_reminder_origin"):
                            context["_reminder_origin"] = self.owner(origin)
                        db.execute(
                            f"UPDATE {table} SET context=? WHERE rowid=?",
                            (json.dumps(context, ensure_ascii=False), row),
                        )
                # Widget 令牌的签名包含旧账号，升级后重新签发。
                self.counts["widgets_revoked"] += db.execute(
                    "UPDATE widget_token_registry SET revoked_at=unixepoch() WHERE revoked_at IS NULL"
                ).rowcount
                _create_event_projection_triggers(db.cursor())

    def drop_demo_spaces(self, db: sqlite3.Connection) -> None:
        """网页演示空间是几小时就过期的样例数据，账号也不属于任何通道，升级时清掉。"""

        demo = "LIKE 'demo_web_%'"
        for table, key in (("reminder_logs", "item_id"), ("items_fts", "id")):
            db.execute(
                f"DELETE FROM {table} WHERE {key} IN (SELECT id FROM items WHERE owner_id {demo})"
            )
        for table, columns in table_columns(db).items():
            for column in filter(is_owner_column, columns):
                self.counts["demo_rows"] += db.execute(
                    f'DELETE FROM "{table}" WHERE "{column}" {demo}'
                ).rowcount

    def qingpet(self, path: Path) -> None:
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA journal_mode=DELETE")
            if (version := db.execute("PRAGMA user_version").fetchone()[0]) not in (7, 8):
                raise ValueError(f"expected QingPet schema 7 or 8, got {version}")
            with db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS channel_groups(id INTEGER PRIMARY KEY, scope TEXT NOT NULL UNIQUE)"
                )
                groups = {
                    group
                    for table, columns in table_columns(db).items()
                    if "group_id" in columns
                    for (group,) in db.execute(
                        f'SELECT DISTINCT group_id FROM "{table}" WHERE group_id > 0'
                    )
                }
                db.executemany(
                    "INSERT INTO channel_groups(id, scope) VALUES (?, ?)",
                    [(group, self.scope("g", group)) for group in sorted(groups)],
                )
                self.owner_columns(db)
                # 早期的宠物记录存的是枚举成员名，还有过一种已经取消的死亡状态。
                db.execute(
                    "UPDATE pets SET status=? WHERE status IN ('DEAD', '已死亡')",
                    (PetStatus.NORMAL.value,),
                )
                for column, members in (("status", PetStatus), ("personality", PetPersonality)):
                    db.executemany(
                        f"UPDATE pets SET {column}=? WHERE {column}=?",
                        [(member.value, member.name) for member in members],
                    )
                for row, reference, user in db.execute(
                    "SELECT rowid, reference_id, user_id FROM asset_ledger WHERE reference_id IS NOT NULL"
                ).fetchall():
                    raw = reference_owner(reference)
                    if raw is None:
                        continue
                    if user != format_owner_id(self.legacy, raw):
                        raise ValueError("inconsistent asset owner reference")
                    db.execute(
                        "UPDATE asset_ledger SET reference_id=? WHERE rowid=?",
                        (reference.removesuffix(raw) + user, row),
                    )
                db.execute("PRAGMA user_version=9")
                self.counts["pet_groups"] += len(groups)

    def owner_columns(self, db: sqlite3.Connection) -> None:
        for table, columns in table_columns(db).items():
            for column in filter(is_owner_column, columns):
                for (old,) in db.execute(
                    f'SELECT DISTINCT "{column}" FROM "{table}" WHERE "{column}" > \'\''
                ).fetchall():
                    if DIGITS.fullmatch(str(old)):
                        self.counts["owner_rows"] += db.execute(
                            f'UPDATE "{table}" SET "{column}"=? WHERE "{column}"=?',
                            (self.owner(old), old),
                        ).rowcount

    # ── JSON 文件 ──

    def documents(self) -> None:
        special = {
            ("ads_paper", "author_identities.json"): lambda rows: distinct(
                (self.owner(user), row) for user, row in rows.items()
            ),
            ("ads_paper", "deadlines.json")         : self.deadlines,
            ("chat", "chat_quota.json")             : self.quota,
            ("codex", "sessions.json")              : self.codex_sessions,
            ("codex", "conversation.jsonl")         : self.codex_events,
            ("smalltalk", "QA_audit.json")          : self.smalltalk_audit,
            ("xiaoai", "requests.json")             : self.xiaoai_requests,
            ("xiaoai", "speaker.json")              : self.speaker,
            ("xiaoai", "device-requests.json")      : self.xiaoai_requests,
            ("xiaoqing_agent", "approvals.json")    : self.approvals,
            ("xiaoqing_chat", "jargon.json")        : self.jargon,
            ("xiaoqing_chat", "memory_outbox.json") : self.outbox,
            ("xiaoqing_chat", "watch_requests.json"): self.watch_requests,
            ("xiaoqing_life", "state.json")         : self.life_state,
        }
        for path in json_files(self.data):
            try:
                self.document(path, special)
            except (AttributeError, KeyError, TypeError, ValueError) as exc:
                raise ValueError(
                    f"{path.relative_to(self.data).as_posix()} 无法转换：{type(exc).__name__} {exc}"
                ) from exc

    def document(self, path: Path, special) -> None:
        parts  = path.relative_to(self.data).parts
        plugin = parts[0]
        name   = path.name
        if len(parts) > 1 and plugin not in ADDRESS_PLUGINS:
            return
        self.plugin = plugin
        rows        = special.get((plugin, name), lambda rows: rows)(read_rows(path))
        if plugin == "scheduled_receipts":
            rows = self.receipt(parts[1], rows)
        elif name in {"chime_delivery.json", "earthquake_delivery.json"}:
            rows = self.fanout(rows)
        elif plugin == "xiaoqing_agent" and parts[1] in {"tasks", "transcripts"}:
            rows = self.agent_tasks(rows)
        elif plugin == "xiaoqing_chat" and len(parts) == 2 and SCOPE.match(name):
            rows = self.history(name.partition(".")[0], rows)
        elif plugin == "xiaoqing_life":
            rows = self.life_fields(name, rows)
        elif plugin == "xiaoqing_memory" and parts[1] == "events":
            rows = [self.memory_event(row) for row in rows]
        elif plugin == "xiaoqing_memory" and parts[1] == "notes":
            rows = [self.memory_note(row) for row in rows]
        after = self.value(rows)
        # 上面的转换会改动读进来的对象，和文件里的原文比较才知道有没有变化。
        if after != read_rows(path):
            write_rows(path, after)
            self.counts["documents"] += 1

    def deadlines(self, document):
        """截稿日期补上投递键并写成 ISO 日期，待撤回的键补上所属范围。"""

        for row in document.get("deadlines", []):
            row.setdefault("offer_key", f"deadline:{row['name']}:{row['date']}")
            row["date"] = datetime.strptime(row["date"], "%Y-%m-%d").date().isoformat()
        if "withdrawals" in document:
            document["withdrawals"] = {
                key if SCOPE.match(key) else f"u{user}:{key}": self.owner(user)
                for key, user in document["withdrawals"].items()
            }
        return document

    def quota(self, document):
        document["users"] = {self.owner(user): used for user, used in document["users"].items()}
        return document

    def approvals(self, document):
        document["exempt"] = {
            self.owner(user): keys for user, keys in document.get("exempt", {}).items()
        }
        return document

    def codex_sessions(self, document):
        for row in document["sessions"].values():
            bound             = row.get("owner_user_id") or row.get("target_group_id")
            row["channel_id"] = self.legacy if bound else ""
        return {"sessions": document["sessions"]}

    def codex_events(self, rows):
        for row in rows:
            if "user_id" in row or "group_id" in row:
                row["channel_id"] = self.legacy
            for target in row.get("delivery_targets") or ():
                target["channel_id"] = self.legacy
        return rows

    def smalltalk_audit(self, document):
        for entry in document["entries"]:
            kind, _, number = entry["scope"].partition("_")
            entry["scope"] = self.scope(kind, number)
        return document

    def xiaoai_requests(self, document):
        def key(text: str) -> str:
            prefix, _, rest = text.partition(":")
            user, _, message = rest.partition(":")
            return f"message:{self.scope('u', user)}:{message}" if prefix == "message" else text

        return {key(text): moment for text, moment in document.items()}

    def speaker(self, profile):
        token = self.data / "xiaoai" / "token.json"
        if token.exists():
            profile.setdefault("account_id", str(read_rows(token)["userId"]))
        return profile

    def jargon(self, rows):
        # 各会话的次数和来源没有读取方，运行时不再保存。
        return [
            {key: value for key, value in row.items() if key not in {"chat_id_counts", "source"}}
            for row in rows
        ]

    def life_fields(self, name, rows):
        for row in [rows] if name == "state.json" else rows if isinstance(rows, list) else []:
            for field in RETIRED_LIFE_FIELDS.get(name, ()):
                row.pop(field, None)
        if name == "interests.json":
            for entry in rows.values():
                for evidence in entry["evidence"]:
                    for field in RETIRED_EVIDENCE_FIELDS:
                        evidence.pop(field, None)
        return rows

    def life_state(self, document):
        for job in document.get("video_jobs", []):
            group, _, user = job["key"].partition(":")
            actor      = self.scope("u", user)
            job["key"] = f"{actor if group == '0' else self.scope('g', group)}/{actor}"
        return document

    def watch_requests(self, document):
        for people in document.values():
            for person in people:
                person["recipient"] = person["chat_id"]
        return document

    def receipt(self, plugin, row):
        """定时投递的结算记录。确认阶段中断的记录照原状态转换，启动后按未知结果结算。"""

        groups         = row.pop("groups")
        row["targets"] = [
            {"id": str(group), "kind": "group", "channel_id": self.legacy} for group in groups
        ]
        if plugin == "xiaoqing_chat":
            for retired in ("reasoning", "watch_origin"):
                row["payload"].pop(retired, None)
            if row["payload"].get("watch_request"):
                row["payload"]["recipient"] = row["payload"]["chat_id"]
        for holder in (row["payload"], row["ticket"] or {}):
            if holder.get("delivery_key") in self.delivery_keys:
                holder["delivery_key"] = self.delivery_keys[holder["delivery_key"]]
        return row

    def fanout(self, document):
        if pending := document.get("pending"):
            for target in pending["targets"]:
                target.update(id=str(target["id"]), channel_id=self.legacy)
        return document

    def agent_tasks(self, document):
        for task in document["tasks"] if "tasks" in document else [document["task"]]:
            task["channel_id"] = self.legacy
            if task.get("user_id"):
                task["person_id"] = str(task["user_id"])
        return document

    def event_id(self, old_scope: str, key: str) -> str:
        """聊天记录、长期记忆和待写队列按旧范围和旧键得到同一个事件编号。"""

        return hashlib.sha256(f"{self.text(old_scope)}\0{key}".encode()).hexdigest()[:32]

    def event_key(self, old_scope: str, key: str) -> str:
        return f"chat:{self.legacy}:{self.event_id(old_scope, key)}"

    def chat_event(self, old_scope: str, event) -> None:
        if event.get("key", "").startswith("chat:"):
            event["key"] = self.event_key(old_scope, event["key"])
            event.setdefault("refs", {}).update(
                channel_id=self.legacy, target_id=old_scope.lstrip("ug")
            )

    def history(self, old_scope, rows):
        generation = self.data / "xiaoqing_chat" / "person_profiles" / old_scope / ".generation"
        stamp      = generation.read_text("utf-8").strip() if generation.exists() else ""
        marker     = hashlib.sha1(stamp.encode()).hexdigest()[:8] if stamp else "0"
        for row in rows:
            row["channel_id"] = self.legacy
            row["target_id"]  = old_scope[1:]
            row["event_id"]   = self.event_id(old_scope, f"chat:{marker}:{row['local_id']}")
            if row.get("user_id"):
                row["person_id"] = str(row["user_id"])
            for part in row.get("parts", []):
                if part.get("kind") == "qq_face":
                    part["kind"] = "builtin_sticker"
                if "marker" in part:
                    part["marker"] = re.sub(r"\[(想发)?QQ表情", r"[\1内置表情", part["marker"])
        self.counts["chat_rows"] += len(rows)
        return rows

    def outbox(self, document):
        document.pop("migrated", None)
        for scope, entry in document["chats"].items():
            entry["pushed"] = [self.event_key(scope, key) for key in entry.get("pushed", [])]
            for event in entry.get("events", []):
                self.chat_event(scope, event)
            for op in entry.get("ops", []):
                if op.get("source_key"):
                    op["source_key"] = self.event_key(scope, op["source_key"])
        return document

    def memory_event(self, event):
        actor = event.get("actor", {})
        if actor.get("user_id"):
            actor["person_id"] = str(actor["user_id"])
        self.chat_event(event["scope"], event)
        self.counts["memory_events"] += 1
        return event

    def memory_note(self, note):
        if match := PERSON.fullmatch(note["subject"]):
            note.setdefault("data", {})["person_id"] = match[1]
        return note

    # ── 停用的文件 ──

    def retire(self) -> None:
        for pattern in RETIRED_PATHS:
            for path in list(self.data.glob(pattern)):
                if {"backups", "workspaces"} & set(path.relative_to(self.data).parts):
                    continue
                if path.is_dir():
                    shutil.rmtree(path)
                else:
                    path.unlink()
                self.counts["retired"] += 1

    # ── 文件名 ──

    def names(self) -> None:
        for path in sorted(self.data.rglob("*"), key=lambda p: -len(p.parts)):
            parts = path.relative_to(self.data).parts
            if "backups" in parts or "workspaces" in parts[:-2]:
                continue
            target = path.with_name(self.name(path.name))
            if (
                parts[:2] == ("pendo", "exports")
                and len(parts) == 3
                and DIGITS.fullmatch(path.name)
            ):
                target = path.with_name(self.scope("u", path.name))
            if parts[:2] == ("xiaoqing_agent", "sessions") and (
                match := re.fullmatch(rf"([ug]{NUMBER})-({NUMBER})(\..+)", path.name)
            ):
                target = path.parent / self.text(match[1]) / (self.scope("u", match[2]) + match[3])
            if target != path:
                target.parent.mkdir(exist_ok=True)
                if target.exists():
                    raise ValueError(f"{path.relative_to(self.data)} collides after conversion")
                path.rename(target)
                self.counts["paths"] += 1

    def name(self, name: str) -> str:
        if name == "qq_face_catalog.json":
            return f"stickers.{self.legacy}.json"
        name = re.sub(
            rf"^(custom_colors|QA)_(private|group)_({NUMBER})",
            lambda m: f"{m[1]}_{self.scope(m[2], m[3])}",
            name,
        )
        name = re.sub(
            rf"^references_({NUMBER})", lambda m: "references_" + self.scope("u", m[1]), name
        )
        return self.text(name)

    def ssh_passwords(self, secrets: Path) -> None:
        """服务器索引里的明文密码移进插件密钥，索引只留引用。"""

        index = self.data / "qingssh" / "servers.json"
        if not index.exists():
            return
        servers, document = read_rows(index), read_rows(secrets)
        plain = [server for server in servers.values() if "password" in server]
        for server in plain:
            password = server.pop("password")
            if password and not server.get("password_ref"):
                key = uuid.uuid4().hex
                server["password_ref"] = f"passwords.{key}"
                plugin = document.setdefault("plugins", {}).setdefault("qingssh", {})
                plugin.setdefault("passwords", {})[key] = password
        if plain:
            write_rows(index, servers)
            write_rows(secrets, document)
            self.counts["ssh_passwords"] += len(plain)

    def minecraft_cursors(self, cfg: dict[str, Any]) -> None:
        """日志游标的文件名是日志路径、会话类型和编号的哈希，按已知编号重算。"""

        folder  = self.data / "minecraft" / "log_cursors"
        cursors = list(folder.glob("*.json"))
        renamed = {}
        for server in cfg.get("plugins", {}).get("minecraft", {}).get("servers", {}).values():
            if not server.get("log_file"):
                continue
            log = Path(server["log_file"]).expanduser().resolve()
            for kind in ("group", "private"):
                for peer in self.peers:
                    old, new = (
                        hashlib.sha256(f"{log}\0{kind}\0{target}".encode()).hexdigest()
                        for target in (peer, format_owner_id(self.legacy, peer))
                    )
                    renamed[old] = new
        for path in cursors:
            digest, _, suffix = path.name.partition(".")
            if digest not in renamed:
                # 认不出来源的游标只影响重连后从哪一行读起，删掉后从日志末尾开始。
                path.unlink()
                continue
            path.rename(path.with_name(f"{renamed[digest]}.{suffix}"))


def upgraded_config(text: str) -> str:
    """6.0.0 的公开配置换成现在的写法，供部署前比对推送目标。已经是新写法时原样返回。"""

    config = json.loads(text)
    if not isinstance(config, dict) or "default_group_ids" not in config:
        return text
    return json.dumps(Converter("qq", Path()).settings(config, {})[0])


def table_columns(db: sqlite3.Connection) -> dict[str, list[str]]:
    tables = db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'items_fts%'"
    ).fetchall()
    return {
        table: [row[0] for row in db.execute("SELECT name FROM pragma_table_info(?)", (table,))]
        for (table,) in tables
    }


def is_owner_column(name: str) -> bool:
    return name in {"user_id", "owner_id", "recipient", "sender"} or name.endswith(
        ("_user_id", "_owner_id")
    )


def rewrite_config(path: Path, original, document) -> None:
    """键的结构没变时只替换改过的值，保留手写的布局。"""

    def atoms(value):
        if isinstance(value, dict):
            for key, child in value.items():
                yield key
                yield from atoms(child)
        elif isinstance(value, list):
            for child in value:
                yield from atoms(child)
        else:
            yield value

    if original.keys() != document.keys():
        write_rows(path, document)
        return
    text   = path.read_text("utf-8-sig")
    number = r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?"
    tokens = list(re.finditer(rf'"(?:\\.|[^"\\])*"|{number}|true|false|null', text))
    pairs = zip(tokens, atoms(original), atoms(document), strict=True)
    for token, old, new in reversed(list(pairs)):
        if old != new:
            replacement = json.dumps(new, ensure_ascii=False)
            text = text[: token.start()] + replacement + text[token.end() :]
    atomic_write_text(path, text)


# ───────────────────────────── 校验 ─────────────────────────────


def leftovers(data: Path, peers: set[str] = frozenset()):
    """按形状找没有转换的旧地址，给出文件和 JSON 路径。``peers`` 里的编号还要检查裸编号。"""

    def walk(value, field, where):
        if field in FREE_TEXT:
            return
        if isinstance(value, dict):
            for key, child in value.items():
                if is_old(key, "") or key in peers:
                    yield where + " 的键"
                if key == "id" and "channel_id" in value:
                    # 投递目标旁边写着通道，编号本来就是通道内的原始编号。
                    continue
                yield from walk(child, key, f"{where}/{key if not is_old(key, '') else '*'}")
        elif isinstance(value, list):
            for child in value:
                yield from walk(child, field, where + "[]")
        elif isinstance(value, (str, int)) and is_old(str(value), field):
            yield where

    def is_old(value, field):
        return bool(
            SCOPE.match(value)
            or TARGET.fullmatch(value)
            or PERSON.fullmatch(value)
            or (value in peers and field not in PEER_FIELDS)
        )

    for path in data_files(data):
        relative = path.relative_to(data)
        if any(OLD_NAME.search(part) for part in relative.parts):
            yield f"文件名 {relative.parent.as_posix()}"
    for path in json_files(data):
        relative = path.relative_to(data).as_posix()
        yield from walk(read_rows(path), "", re.sub(r"[ug]-\d+-[\w-]+", "*", relative))


def verify_documents(data: Path) -> None:
    from core.app.scheduling import load_settlement
    from core.sdk.delivery import load_pending
    from plugins.ads_paper.storage import PaperStorage
    from plugins.xiaoqing_chat.life.proactive import Outgoing
    from plugins.xiaoqing_chat.memory.client import event_key
    from plugins.xiaoqing_chat.memory.memory import MemoryStore

    for path in (data / "scheduled_receipts").glob("*/*.json"):
        row, _ = load_settlement(path)
        if path.parent.name == "xiaoqing_chat":
            Outgoing(**row["payload"])
    for path in (data / "chime/chime_delivery.json", data / "earthquake/earthquake_delivery.json"):
        load_pending(path)
    chat, history = data / "xiaoqing_chat", MemoryStore()
    if chat.is_dir():
        history.bind_data_dir(chat)
        outbox = chat / "memory_outbox.json"
        chats  = read_rows(outbox)["chats"] if outbox.exists() else {}
        for path in chat.glob("[ug]-*.json"):
            saved = [
                event_key(message) for message in history.get(parse_scope(path.stem) and path.stem)
            ]
            if len(set(saved)) != len(saved) or len(saved) != len(read_rows(path)):
                raise ValueError(f"unreadable or duplicate chat history in {path.name}")
            pushed = set(chats.get(path.stem, {}).get("pushed", []))
            if pushed and not pushed.intersection(saved):
                raise ValueError(f"pushed keys do not match {path.name}")
    if (data / "ads_paper").is_dir():
        PaperStorage(data / "ads_paper").withdrawals()


def verify_databases(data: Path) -> None:
    from plugins.pendo.services.db_reminders import ReminderRepositoryMixin

    for name in (PENDO_DB, QINGPET_DB):
        if not (data / name).exists():
            continue
        with closing(sqlite3.connect((data / name).as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError(f"{name} is damaged")
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError(f"{name} has broken references")
            for table, columns in table_columns(db).items():
                for column in filter(is_owner_column, columns):
                    for (owner,) in db.execute(
                        f'SELECT DISTINCT "{column}" FROM "{table}" WHERE "{column}" > \'\''
                    ):
                        parse_owner_id(owner)
            if name == PENDO_DB:
                for task, owner, period, key in db.execute(
                    "SELECT task_name, owner_id, period_key, delivery_key FROM scheduled_delivery_outbox"
                ):
                    if key != ReminderRepositoryMixin.scheduled_delivery_key(task, owner, period):
                        raise ValueError("stale periodic delivery key")
            else:
                for owner, reference in db.execute(
                    "SELECT user_id, reference_id FROM asset_ledger WHERE reference_id IS NOT NULL"
                ):
                    if reference_owner(reference) not in (None, owner):
                        raise ValueError("inconsistent asset owner reference")


def verify(paths: dict[str, Path], peers: set[str] = frozenset()) -> None:
    from core.app.config import ConfigManager
    from core.channels import builtin_adapter
    from core.runtime.identity import admin_accounts

    config, data = paths["config"], paths["data"]
    if (data / MARKER).read_text(encoding="utf-8").strip() != "1":
        raise ValueError("unsupported address format")
    loaded = ConfigManager(config / "config.json", config / "secrets.json").snapshot()
    if {loaded.config_status.value, loaded.secrets_status.value} != {"valid"}:
        raise ValueError("runtime configuration invalid")
    flat = [key for key in ONEBOT_SETTINGS if key in loaded.config]
    flat += [key for key in ONEBOT_SECRETS if key in loaded.secrets]
    if flat:
        raise ValueError(f"unconverted OneBot configuration: {', '.join(flat)}")
    admin_accounts(loaded.secrets)
    credentials = loaded.secrets.get("channels", {})
    for name, settings in loaded.config["channels"].items():
        # 适配器在构造时检查自己的凭据，这里不启动它。
        runtime = SimpleNamespace(credentials_valid=True, http_session=None, receive=None)
        builtin_adapter(settings["type"])(name, settings, credentials.get(name, {}), runtime)
    if found := sorted(Counter(leftovers(data, peers)).items()):
        raise ValueError(
            "未转换的旧地址：\n" + "\n".join(f"  {n} 处 {where}" for where, n in found)
        )
    verify_documents(data)
    verify_databases(data)


# ───────────────────────────── 切换与回滚 ─────────────────────────────


def live_paths(root: Path) -> dict[str, Path]:
    config = root / "config"
    data   = root / read_rows(config / "config.json").get("data_root", "data")
    for path in (config, data):
        if not path.is_dir() or path.resolve() != path.absolute():
            raise ValueError(f"{path} 不是普通目录")
    return {"config": config, "data": data}


def listing(paths: dict[str, Path]) -> list[list[Any]]:
    """目录里每个文件的位置、大小和修改时间，用来判断有没有新的写入。

    只读打开数据库也会留下 ``-shm`` 和空的 ``-wal``，这两种不算内容。
    """

    rows = []
    for name, folder in paths.items():
        for path in sorted(folder.rglob("*")):
            info = path.stat()
            if path.is_dir() or path.name.endswith("-shm"):
                continue
            if info.st_size or not path.name.endswith("-wal"):
                rows.append(
                    [name, path.relative_to(folder).as_posix(), info.st_size, info.st_mtime_ns]
                )
    return rows


def require_stopped(logs: Path) -> None:
    for marker in logs.glob("xiaoqing-*.pid.json"):
        pid = int(read_rows(marker)["process_id"])
        if sys.platform == "win32":
            query = ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"]
            output = subprocess.run(query, check=True, capture_output=True).stdout
            running = f'"{pid}"'.encode() in output
        else:
            try:
                os.kill(pid, 0)
                running = True
            except ProcessLookupError:
                running = False
        if running:
            raise ValueError("stop the bot and monitor before migration")


def switch(root: Path, out: Path, moves: list[tuple[Path, Path]], finish) -> None:
    """依次改名完成整目录换位，再用 ``finish`` 校验并记下状态。

    任何一步失败都按相反顺序换回；换不回去时留下锁文件，应用不会启动。
    """

    lock = root / LOCK
    with lock.open("x", encoding="utf-8") as stream:
        stream.write(str(out))
    done = []
    try:
        for source, target in moves:
            source.rename(target)
            done.append((source, target))
        finish()
    except BaseException:
        for source, target in reversed(done):
            target.rename(source)
        lock.unlink()
        raise
    lock.unlink()


def rollback(root: Path, paths: dict[str, Path], out: Path) -> None:
    state = read_rows(out / "state.json")
    if state["status"] != "active" or state["roots"] != {k: str(v) for k, v in paths.items()}:
        raise ValueError("not a matching active backup")
    if listing(paths) != state["after"]:
        raise ValueError("升级后的目录已有新的写入，请人工核对后再恢复")
    (out / "replaced").mkdir(exist_ok=True)  # 上次恢复到一半又换回来时会留下空目录
    moves = []
    for name, path in paths.items():
        moves += [(path, out / "replaced" / name), (out / "original" / name, path)]
    switch(
        root, out, moves, lambda: write_rows(out / "state.json", {**state, "status": "restored"})
    )


def convert(paths: dict[str, Path], out: Path, legacy: str) -> tuple[dict[str, Path], Converter]:
    # 已经停机，数据库连同没有合并的 -wal 一起按文件复制；只打开副本，原库保持原样。
    stage = {
        name: Path(shutil.copytree(path, out / "candidate" / name)) for name, path in paths.items()
    }
    converter = Converter(legacy, stage["data"])
    converter.retire()
    cfg = converter.config(stage["config"])
    if (stage["data"] / PENDO_DB).exists():
        converter.pendo(stage["data"] / PENDO_DB)
    if (stage["data"] / QINGPET_DB).exists():
        converter.qingpet(stage["data"] / QINGPET_DB)
    converter.documents()
    converter.ssh_passwords(stage["config"] / "secrets.json")
    converter.minecraft_cursors(cfg)
    converter.names()
    (stage["data"] / MARKER).write_text("1\n", encoding="utf-8")
    verify(stage, converter.peers)
    return stage, converter


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, required=True, help="包含 config 的运行目录")
    parser.add_argument("--legacy-channel", help="旧编号所属的通道名，例如 qq")
    parser.add_argument(
        "--output", type=Path, help="同一磁盘上尚未创建的目录，保存副本、原目录和状态"
    )
    modes = parser.add_mutually_exclusive_group(required=True)
    for mode in ("dry-run", "apply", "verify", "rollback"):
        modes.add_argument("--" + mode, action="store_true")
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    paths = live_paths(root)
    if (root / LOCK).exists():
        raise ValueError("migration lock exists, inspect before continuing")
    if args.verify or (not args.rollback and (paths["data"] / MARKER).exists()):
        verify(paths)
        print("verified, changes=0")
        return
    if not args.output or not (args.rollback or args.legacy_channel):
        parser.error("--output is required, conversion also requires --legacy-channel")
    out = args.output.resolve()
    require_stopped(root / "logs")
    if args.rollback:
        rollback(root, paths, out)
        print("restored")
        return
    if any(out.is_relative_to(path) for path in paths.values()):
        raise ValueError("output must be outside the config and data directories")
    out.mkdir(mode=0o700, parents=True)
    before = listing(paths)
    stage, converter = convert(paths, out, args.legacy_channel)
    state = {
        "status": "active" if args.apply else "staged",
        "roots" : {name: str(path) for name, path in paths.items()},
        "counts": converter.counts,
    }
    if args.apply:
        if listing(paths) != before:
            raise ValueError("source changed during conversion, stop every writer and retry")
        (out / "original").mkdir()
        moves = []
        for name, path in paths.items():
            moves += [(path, out / "original" / name), (stage[name], path)]

        def finish() -> None:
            # 校验会打开数据库，之后的状态才能作为回滚依据。
            verify(paths)
            write_rows(out / "state.json", {**state, "after": listing(paths)})

        switch(root, out, moves, finish)
    else:
        write_rows(out / "state.json", state)
    print(json.dumps({"status": state["status"], "counts": converter.counts}, sort_keys=True))


if __name__ == "__main__":
    main()
