"""离线转换一个已停写的 XiaoQing 实例。源文件仅在验证完成后整目录换位。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.sdk.address import (
    channel_name,
    format_owner_id,
    format_scope,
    owner_scope,
    parse_owner_id,
    parse_scope,
)
from core.shared.atomic_store import atomic_write_text
from plugins.qingpet.services.database_identity import reference_owner

DIGITS    = re.compile(r"[1-9][0-9]*")
SHORT     = re.compile(r"[ug][1-9][0-9]*")
DATABASES = {
    "identity.sqlite3"          : "identity",
    "pendo/pendo.db"            : "pendo",
    "qingpet/qingpet/qingpet.db": "qingpet",
}
MARKER          = ".address-format"
ONEBOT_SETTINGS = (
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
ONEBOT_SECRETS = ("inbound_token", "onebot_token")
FANOUT_FILES   = {"chime_delivery.json", "earthquake_delivery.json"}
ADDRESS_FILES  = {
    "xiaoqing_agent",
    "xiaoqing_memory",
    "xiaoqing_chat",
    "xiaoqing_companion",
    "xiaoqing_life",
    "codex",
    "smalltalk",
    "example_source",
    "ads_paper",
    "xiaoai",
    "arxiv_filter",
    "scheduled_receipts",
    "chat",
}


def distinct(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key after address conversion")
        result[key] = value
    return result


def read(path: Path) -> Any:
    return json.loads(path.read_text("utf-8-sig"), object_pairs_hook=distinct)


def save(path: Path, value: Any) -> None:
    atomic_write_text(path, json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def linked(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def files(root: Path):
    for path in root.rglob("*"):
        if linked(path):
            raise ValueError(f"linked path inside migration input: {path.relative_to(root)}")
        if path.is_file():
            yield path


class Addresses:
    def __init__(self, legacy: str, data: Path, destination: Path):
        self.legacy            = channel_name(legacy)
        self.data              = data
        self.destination       = destination
        self.counts            = Counter()
        self.labels            = {}
        self.peers             = set()
        self.delivery_keys     = {}
        self.missing_workspace = None
        self.event_keys        = {}

    def owner(self, value):
        raw = str(value)
        if DIGITS.fullmatch(raw):
            self.peers.add(raw)
            return format_owner_id(self.legacy, raw)
        parse_owner_id(raw)
        return raw

    def scope(self, value: str) -> str:
        if SHORT.fullmatch(value):
            self.peers.add(value[1:])
            return format_scope(self.legacy, "private" if value[0] == "u" else "group", value[1:])
        if value != "global":
            parse_scope(value)
        return value

    def subject(self, key: str) -> str:
        prefix, _, body = key.partition(":")
        if prefix == "person" and DIGITS.fullmatch(body):
            return "person:" + self.owner(body)
        if prefix == "group" and (DIGITS.fullmatch(body) or body.startswith("-")):
            return "group:" + self.scope("g" + body)
        return key

    def progress(self, key: str, targets: list[dict]) -> str:
        for t in targets:
            if key == f"{t['kind']}:{t['id']}" and t["channel_id"] == self.legacy:
                return format_scope(self.legacy, t["kind"], t["id"])
        return self.scope(key)

    def move_channel(self, document, fields):
        values = {key: document.pop(key) for key in fields if key in document}
        if not values:
            return
        target = document.setdefault("channels", {}).setdefault(self.legacy, {})
        if fields == ONEBOT_SETTINGS:
            if target.setdefault("type", "onebot") != "onebot":
                raise ValueError("flat OneBot settings conflict with channel type")
        for key, value in values.items():
            if key == "default_group_ids":
                value = list(map(str, value))
                if key in target:
                    target[key] = list(map(str, target[key]))
            if target.setdefault(key, value) != value:
                raise ValueError(f"conflicting channel setting {key}")

    def config(self, directory: Path, *, relocate_codex=False):
        config_file  = directory / "config.json"
        secrets_file = directory / "secrets.json"
        cfg          = read(config_file)
        secrets      = read(secrets_file)
        self.move_channel(cfg, ONEBOT_SETTINGS)
        if self.legacy not in cfg.get("channels", {}):
            raise ValueError("unknown legacy channel instance")
        if any(k in secrets for k in ONEBOT_SECRETS):
            if cfg["channels"][self.legacy]["type"] != "onebot":
                raise ValueError("flat OneBot credentials conflict with channel type")
            self.move_channel(secrets, ONEBOT_SECRETS)
        if relocate_codex:
            codex = cfg["plugins"]["codex"]
            cwd   = Path(codex["default_cwd"])
            if (
                not cwd.is_absolute()
                or cwd.exists()
                or [Path(v) for v in codex["allowed_cwd_roots"]] != [cwd]
            ):
                raise ValueError(
                    "expected a missing default workspace and one matching allowed root"
                )
            self.missing_workspace = cwd
            (self.data / "codex/workspaces").mkdir(parents=True, exist_ok=False)
            codex["default_cwd"]       = str(self.destination / "codex/workspaces")
            codex["allowed_cwd_roots"] = [codex["default_cwd"]]
            self.counts["relocated_workspaces"] += 1
        self.cfg = cfg
        for settings in cfg["channels"].values():
            if "default_group_ids" in settings:
                settings["default_group_ids"] = list(map(str, settings["default_group_ids"]))
        if "identity_links" in cfg:
            links = distinct(
                (self.owner(k), self.owner(v)) for k, v in cfg["identity_links"].items()
            )
            if set(links).intersection(links.values()):
                raise ValueError("ambiguous identity links")
            cfg["identity_links"] = links
        for name, section in cfg.get("plugins", {}).items():
            if not isinstance(section, dict):
                continue
            schedules = section.get("schedules", {})
            groups    = list(schedules.values())
            if name == "xiaoqing_chat":
                groups.append(section.get("proactive", {}))
            for rule in groups:
                if "group_ids" in rule:
                    rule["group_ids"] = [self.owner(k) for k in rule["group_ids"]]
            key = "default_on" if name == "xiaoqing_companion" else "offer_scopes"
            if key in section:
                section[key] = [self.scope(k) for k in section[key]]
        for path, obj in [(config_file, cfg), (secrets_file, secrets)]:
            if "admin_user_ids" in obj:
                obj["admin_user_ids"] = [self.owner(k) for k in obj["admin_user_ids"]]
            # 保持部署者的布局、注释字段和所有无关配置的原始文本。
            original = read(path)
            if obj != original:
                if original.keys() != obj.keys():
                    save(path, obj)
                    self.counts["configs"] += 1
                    continue
                text   = path.read_text("utf-8-sig")
                tokens = list(
                    re.finditer(
                        r'"(?:\\.|[^"\\])*"|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false|null', text
                    )
                )
                before = list(self.atoms(original))
                after  = list(self.atoms(obj))
                for token, left, right in reversed(list(zip(tokens, before, after, strict=True))):
                    if left != right:
                        text = (
                            text[: token.start()]
                            + json.dumps(right, ensure_ascii=False)
                            + text[token.end() :]
                        )
                if json.loads(text) != obj:
                    raise ValueError("config validation failed")
                path.write_text(text, encoding="utf-8")
                self.counts["configs"] += 1

    def atoms(self, obj):
        if isinstance(obj, dict):
            for key, value in obj.items():
                yield key
                yield from self.atoms(value)
        elif isinstance(obj, list):
            for value in obj:
                yield from self.atoms(value)
        else:
            yield obj

    def qingpet(self, db, tables):
        groups = {
            v
            for t, cols in tables.items()
            if "group_id" in cols
            for (v,) in db.execute(f'SELECT DISTINCT group_id FROM "{t}" WHERE group_id != 0')
        }
        mapping = {-i: self.scope(s) for i, s in db.execute("SELECT id,scope FROM channel_groups")}
        for key in groups:
            if key > 0:
                mapping[key] = self.scope(f"g{key}")
            elif key not in mapping:
                raise ValueError("unmapped internal group")
        db.execute("DELETE FROM channel_groups")
        db.executemany("INSERT INTO channel_groups(id,scope) VALUES (?,?)", mapping.items())
        self.counts["pet_groups"] += len(mapping)
        for t in ("visit_settlements", "minigame_settlements"):
            if db.execute(f"SELECT 1 FROM {t} LIMIT 1").fetchone():
                raise ValueError(
                    "opaque game request hashes require reconciliation before switching"
                )

    def pendo(self, db):
        from plugins.pendo.services.db_reminders import ReminderRepositoryMixin

        key  = ReminderRepositoryMixin.scheduled_delivery_key
        rows = db.execute(
            "SELECT task_name,owner_id,period_key,delivery_key,state FROM scheduled_delivery_outbox"
        ).fetchall()
        for task, user, period, old, state in rows:
            if state == "leased" or old != key(task, user, period):
                raise ValueError("unsettled or unrecognized scheduled delivery")
            new                     = key(task, self.owner(user), period)
            self.delivery_keys[old] = new
            db.execute(
                "UPDATE scheduled_delivery_outbox SET delivery_key=? WHERE delivery_key=?",
                (new, old),
            )
        self.counts["deliveries"] += len(rows)
        if db.execute("SELECT 1 FROM reminder_logs WHERE state='claimed' LIMIT 1").fetchone():
            raise ValueError("unsettled reminder claim")
        db.execute(
            "UPDATE widget_token_registry SET revoked_at=unixepoch() WHERE revoked_at IS NULL"
        )
        self.counts["widgets_revoked"] += db.execute("SELECT changes()").fetchone()[0]

    def database(self, path: Path, plugin: str):
        with closing(sqlite3.connect(path)) as db:
            if plugin == "pendo":
                from plugins.pendo.services.db_schema import configure_connection, initialize_schema

                configure_connection(db)
                db.execute("BEGIN IMMEDIATE")
                initialize_schema(db.cursor())
                # 地址重写保留日程集合版本，避免投影触发器把每个节点当成用户编辑。
                db.execute("DROP TRIGGER event_collection_version_update")
            elif plugin == "qingpet":
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version not in (7, 8):
                    raise ValueError("expected QingPet schema 7 or 8 before address migration")
                db.execute("BEGIN IMMEDIATE")
                db.execute(
                    "CREATE TABLE IF NOT EXISTS channel_groups(id INTEGER PRIMARY KEY, scope TEXT NOT NULL UNIQUE)"
                )
                db.execute("PRAGMA user_version=9")
            tables = {
                t: {r[0] for r in db.execute("SELECT name FROM pragma_table_info(?)", (t,))}
                for (t,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
                if t.isidentifier()
            }
            with db:
                if plugin == "qingpet":
                    self.qingpet(db, tables)
                if plugin == "pendo":
                    self.pendo(db)
                accounts = {}
                for t, columns in tables.items():
                    if t.startswith("items_fts"):
                        continue
                    owners = {
                        c
                        for c in columns
                        if c in {"user_id", "owner_id", "recipient", "sender"}
                        or c.endswith(("_user_id", "_owner_id"))
                    }
                    for column in sorted(owners):
                        for (old,) in db.execute(
                            f'SELECT DISTINCT "{column}" FROM "{t}" WHERE "{column}" IS NOT NULL AND "{column}" != ?',
                            ("",),
                        ).fetchall():
                            if not column.isidentifier():
                                raise ValueError("invalid schema")
                            if str(old).startswith("demo:"):
                                continue
                            new = self.owner(old)
                            if accounts.setdefault(new, str(old)) != str(old):
                                raise ValueError("mixed account representations in one database")
                            if new != old:
                                self.counts[plugin + "_owner_rows"] += db.execute(
                                    f'UPDATE "{t}" SET "{column}"=? WHERE "{column}"=?', (new, old)
                                ).rowcount
                    if plugin == "pendo" and t in ("items", "event_collections"):
                        for rowid, value in db.execute(
                            f'SELECT rowid,context FROM "{t}" WHERE context IS NOT NULL AND context != ?',
                            ("",),
                        ).fetchall():
                            ctx = json.loads(value)
                            if isinstance(ctx, dict):
                                if ctx.get("group_id"):
                                    ctx.setdefault("channel_id", self.legacy)
                                    ctx["group_id"] = str(ctx["group_id"])
                                if ctx.get("_reminder_origin"):
                                    ctx["_reminder_origin"] = self.owner(ctx["_reminder_origin"])
                                if ctx != json.loads(value):
                                    db.execute(
                                        f'UPDATE "{t}" SET context=? WHERE rowid=?',
                                        (json.dumps(ctx, ensure_ascii=False), rowid),
                                    )
                    if plugin == "qingpet" and {"reference_id", "user_id"} <= columns:
                        for rowid, ref, user in db.execute(
                            f'SELECT rowid,reference_id,user_id FROM "{t}" WHERE reference_id IS NOT NULL'
                        ).fetchall():
                            account = reference_owner(ref)
                            if account is None or account == user:
                                continue
                            channel, raw = parse_owner_id(user)
                            if channel != self.legacy or account != raw:
                                raise ValueError("inconsistent asset owner reference")
                            db.execute(
                                f'UPDATE "{t}" SET reference_id=? WHERE rowid=?',
                                (ref[: -len(raw)] + user, rowid),
                            )
                if plugin == "pendo":
                    from plugins.pendo.services.db_schema import _create_event_projection_triggers

                    _create_event_projection_triggers(db.cursor())
                if plugin == "identity":
                    links = self.cfg.get("identity_links", {})
                    rows  = db.execute(
                        "SELECT alias_owner_id,primary_owner_id FROM owner_link_registry"
                    ).fetchall()
                    combined = distinct([*links.items(), *rows])
                    if set(combined).intersection(combined.values()):
                        raise ValueError("identity links conflict")
            if (
                db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
                or db.execute("PRAGMA foreign_key_check").fetchall()
            ):
                raise ValueError("database consistency check failed")
            self.counts["databases"] += 1

    def label(self, name):
        if name.startswith("agent-") and (
            SHORT.fullmatch(name[6:]) or name[6:].startswith(("u-", "g-"))
        ):
            from plugins.codex.main import agent_session_label

            result            = agent_session_label(self.scope(name[6:]))
            self.labels[name] = result
            return result
        return name

    def reference(self, raw):
        path = Path(raw)
        if self.missing_workspace and path == self.missing_workspace:
            return str(self.destination / "codex/workspaces")
        parts = list(path.parts)
        for plugin in ("xiaoqing_agent", "codex"):
            if plugin not in parts:
                continue
            start = parts.index(plugin)
            if (
                start
                and parts[start - 1].lower() != "data"
                and not path.is_relative_to(self.destination)
            ):
                continue
            tail = parts[start:]
            if ".." in tail:
                raise ValueError("unsafe attachment reference")
            if not self.data.joinpath(*tail).exists():
                self.counts["unavailable_references"] += 1
                return raw
            if len(tail) > 2 and tail[1] == "workspaces":
                tail[2] = self.scope(tail[2])
            if len(tail) > 2 and tail[1] == "session":
                tail[2] = self.label(tail[2])
            return str(self.destination.joinpath(*tail))
        return raw

    def field(self, name, value, plugin):
        if isinstance(value, list):
            return [self.field(name, v, plugin) for v in value]
        if isinstance(value, dict):
            return self.record(value, plugin)
        if not isinstance(value, (str, int)) or not value or type(value) is bool:
            return value
        if name in (
            "scope",
            "chat_id",
            "chat",
            "origin_scope",
            "scope_chat_id",
            "route",
            "principal_scope",
            "source_scope",
            "target_scope",
            "scopes",
            "recipient_scope",
            "conversation_scope",
        ):
            if SHORT.fullmatch(str(value)):
                return self.scope(value)
        if name in ("subject", "forgotten_subjects", "subjects") and isinstance(value, str):
            return self.subject(value)
        if name in (
            "owner_id",
            "person_id",
            "recipient",
            "_reminder_origin",
            "notify_user_id",
            "owner",
        ):
            if DIGITS.fullmatch(str(value)):
                return self.owner(value)
        if name in (
            "user_id",
            "group_id",
            "target_id",
            "owner_user_id",
            "target_group_id",
            "self_id",
        ):
            return str(value)
        if name == "label" and plugin == "codex":
            return self.label(value)
        if name in (
            "workspace",
            "files",
            "artifacts",
            "cwd",
            "path",
            "image_path",
            "file_path",
            "absolute_path",
        ) and plugin in ("codex", "xiaoqing_agent"):
            return self.reference(value)
        if name in ("delivery_key", "key") and value in self.delivery_keys:
            return self.delivery_keys[value]
        return value

    def record(self, obj, plugin):
        item = dict(obj)
        if plugin == "scheduled_receipts" and "groups" in item and "targets" not in item:
            item["targets"] = [{"id": g, "kind": "group"} for g in item.pop("groups")]
        if (
            "targets" in item
            and isinstance(item["targets"], list)
            and ("delivered" in item or plugin == "scheduled_receipts")
        ):
            targets = item["targets"]
            for target in targets:
                target.setdefault("channel_id", self.legacy)
                target["id"] = str(target["id"])
                format_scope(target["channel_id"], target["kind"], target["id"])
            if isinstance(item.get("delivered"), list):
                item["delivered"] = [self.progress(k, targets) for k in item["delivered"]]
            if item.get("claim"):
                raise ValueError("unconfirmed fanout claim, reconcile before migration")
            if item.get("delivered", False) is None and item.get("ticket"):
                raise ValueError("unconfirmed receipt, reconcile before migration")
        if "claim" in item and isinstance(item["claim"], str) and "." in item["claim"]:
            scope, suffix = item["claim"].split(".", 1)
            if SHORT.fullmatch(scope):
                item["claim"] = self.scope(scope) + "." + suffix
        if plugin == "xiaoqing_agent" and "task_id" in item and "chat" in item:
            addr = parse_scope(self.scope(item["chat"]))
            item.setdefault("channel_id", addr.channel_id)
            if item.get("user_id"):
                item.setdefault("person_id", format_owner_id(item["channel_id"], item["user_id"]))
        if plugin == "codex" and ("user_id" in item or "group_id" in item):
            item.setdefault("channel_id", self.legacy)
        if plugin == "xiaoqing_agent" and "exempt" in item:
            item["exempt"] = distinct((self.owner(k), v) for k, v in item["exempt"].items())
        mapped = []
        for k, v in item.items():
            if SHORT.fullmatch(k):
                k = self.scope(k)
            elif k.startswith("private:") and plugin == "xiaoqing_chat":
                k = self.scope("u" + k[8:])
            elif plugin == "xiaoqing_memory":
                k = self.subject(k)
            elif plugin == "xiaoai" and re.match(r"message:\d+:", k):
                _, who, msg = k.split(":", 2)
                k = f"message:{self.scope('u' + who)}:{msg}"
            if k in {
                "args",
                "arguments",
                "command_args",
                "message",
                "segments",
                "request_text",
                "content",
                "text",
                "result",
                "response",
                "prompt",
                "data_raw",
                "headers",
                "cookies",
                "credentials",
                "token",
                "raw",
                "environment",
                "env",
            }:
                mapped.append((k, v))
            else:
                mapped.append((k, self.field(k, v, plugin)))
        return distinct(mapped)

    def event_key(self, scope, key, *, channel=None, target=None, event_id=None, refs=None):
        """历史、记忆和待发箱共用同一事件身份。私聊范围属于主账号，路由属于消息来源。"""
        if not re.fullmatch(r"chat:(?:0|[0-9a-f]{8}):[^:]+", key):
            return key
        scope = self.scope(scope)
        if (scope, key) not in self.event_keys:
            address = parse_scope(scope)
            source = channel_name(channel or address.channel_id)
            uid = event_id or hashlib.sha256(f"{scope}\0{key}".encode()).hexdigest()[:32]
            self.event_keys[scope, key] = (
                f"chat:{source}:{uid}",
                source,
                target or address.target_id,
            )
        mapped, source, peer = self.event_keys[scope, key]
        if channel and channel != source or event_id and mapped != f"chat:{source}:{event_id}":
            raise ValueError("conflicting chat event sources")
        if refs is not None:
            refs.update(channel_id=source, target_id=peer)
        return mapped

    def message_key(self, scope, event):
        refs         = event.setdefault("refs", {})
        event["key"] = self.event_key(
            scope,
            event["key"],
            channel = refs.get("channel_id"),
            target  = refs.get("target_id"),
            refs    = refs,
        )

    def history(self, scope, rows):
        addr       = parse_scope(self.scope(scope))
        generation = self.data / "xiaoqing_chat" / "person_profiles" / scope / ".generation"
        stamp      = generation.read_text("utf-8").strip() if generation.exists() else ""
        marker     = hashlib.sha1(stamp.encode()).hexdigest()[:8] if stamp else "0"
        keys       = set()
        for row in rows:
            row.setdefault("channel_id", addr.channel_id)
            row.setdefault(
                "target_id",
                (
                    row.get("user_id")
                    if addr.kind == "private" and row.get("role") == "user"
                    else None
                )
                or addr.target_id,
            )
            if row.get("user_id"):
                person = format_owner_id(row["channel_id"], row["user_id"])
                if addr.kind == "private":
                    person = format_owner_id(addr.channel_id, addr.target_id)
                row.setdefault("person_id", person)
            if row.get("local_id"):
                old    = f"chat:{marker}:{row['local_id']}"
                mapped = self.event_key(
                    scope,
                    old,
                    channel  = row["channel_id"],
                    target   = row["target_id"],
                    event_id = row.get("event_id"),
                )
                if not row.get("event_id"):
                    row["event_id"] = mapped.rsplit(":", 1)[1]
            if not row.get("event_id"):
                raise ValueError("missing local id for chat event, cannot verify delivery")
            key = row["channel_id"], row["event_id"]
            if key in keys:
                raise ValueError("duplicate chat event key")
            keys.add(key)
            for part in row.get("parts", []):
                if part.get("kind") == "qq_face":
                    part["kind"] = "builtin_sticker"
                if "marker" in part:
                    part["marker"] = (
                        part["marker"]
                        .replace("[想发QQ表情", "[想发内置表情")
                        .replace("[QQ表情", "[内置表情")
                    )
        self.counts["chat_rows"] += len(rows)

    def memory(self, rel, rows):
        if rel.parts[1] == "events":
            for item in rows:
                addr  = parse_scope(self.scope(item["scope"]))
                actor = item.get("actor", {})
                if actor.get("user_id"):
                    user = addr.target_id if addr.kind == "private" else actor["user_id"]
                    actor.setdefault("person_id", format_owner_id(addr.channel_id, user))
                if item.get("key", "").startswith("chat:"):
                    self.message_key(item["scope"], item)
            self.counts["memory_events"] += len(rows)
        elif rel.parts[1] == "notes":
            for note in rows:
                subject = self.subject(note["subject"])
                if subject.startswith("person:"):
                    note.setdefault("data", {})["person_id"] = subject.removeprefix("person:")
                for ref in note.get("sources", []):
                    if ref.get("type") == "legacy":
                        ref["key"] = re.sub(
                            r"^topic:([ug]\d+):",
                            lambda m: "topic:" + self.scope(m[1]) + ":",
                            ref.get("key", ""),
                        )

    def outbox(self, obj):
        for scope, entry in obj["chats"].items():
            for event in entry.get("events", []):
                self.message_key(scope, event)
            entry["pushed"] = [self.event_key(scope, key) for key in entry.get("pushed", [])]
            for op in entry.get("ops", []):
                if op.get("source_key"):
                    op["source_key"] = self.event_key(scope, op["source_key"])

    def paper(self, name, obj):
        if name == "author_identities.json":
            return distinct((self.owner(k), v) for k, v in obj.items())
        if name in {"writing_ideas.json", "paper_notes.json"}:
            records = [row for section in obj.values() for row in section]
        elif name == "research_topics.json":
            records = obj.get("keywords", [])
        elif name == "deadlines.json":
            records = obj.get("deadlines", [])
            if "withdrawals" in obj:
                pending = []
                for key, value in obj["withdrawals"].items():
                    owner  = self.owner(value)
                    prefix = owner_scope(owner)
                    bare   = key.removeprefix(f"u{value}:").removeprefix(prefix + ":")
                    pending.append((f"{prefix}:{bare}", owner))
                obj["withdrawals"] = distinct(pending)
        else:
            return obj
        for row in records:
            if "user" in row:
                row["user"] = self.owner(row["user"])
        return obj

    def video_and_watch(self, rel, obj):
        plugin = rel.parts[0]
        name   = rel.name.removesuffix(".bak")
        if plugin == "xiaoqing_life" and name == "state.json":
            for job in obj.get("video_jobs", []):
                old = re.fullmatch(r"(0|[1-9]\d*):([1-9]\d*)", job["key"])
                if old:
                    group, user = old.groups()
                    actor      = self.scope("u" + user)
                    scope      = actor if group == "0" else self.scope("g" + group)
                    job["key"] = f"{scope}/{actor}"
            return obj
        if plugin == "xiaoqing_chat" and name == "watch_requests.json":
            for people in obj.values():
                for person in people:
                    person["chat_id"]   = self.scope(person["chat_id"])
                    person["recipient"] = self.scope(person.get("recipient") or person["chat_id"])
            return obj
        payload = obj["payload"]
        payload.pop("reasoning", None)
        origin = payload.pop("watch_origin", "") or payload.get("recipient")
        if origin:
            payload["recipient"] = self.scope(origin)
        return self.record(obj, plugin)

    def quota(self, obj):
        users = Counter()
        for key, count in obj["users"].items():
            if type(count) is not int or count < 0:
                raise ValueError("invalid quota bucket")
            users[self.owner(key)] += count
        obj["users"] = dict(users)
        return obj

    def document(self, rel, obj):
        plugin = rel.parts[0]
        name   = rel.name.removesuffix(".bak")
        if plugin == "chat":
            return self.quota(obj) if name == "chat_quota.json" else obj
        if (plugin, name) in {
            ("xiaoqing_life", "state.json"),
            ("xiaoqing_chat", "watch_requests.json"),
        } or rel.parts[:2] == ("scheduled_receipts", "xiaoqing_chat"):
            return self.video_and_watch(rel, obj)
        if name == "forget_pending.json":
            obj["pending"] = {k: [self.scope(s) for s in v] for k, v in obj["pending"].items()}
            return obj
        if plugin == "ads_paper":
            return self.paper(name, obj)
        if plugin == "codex" and name == "sessions.json":
            sessions = []
            for key, row in obj["sessions"].items():
                row["label"] = self.label(key)
                row.setdefault(
                    "channel_id",
                    self.legacy if row.get("owner_user_id") or row.get("target_group_id") else "",
                )
                sessions.append((row["label"], self.record(row, plugin)))
            return {"schema_version": 2, "sessions": distinct(sessions)}
        if plugin == "xiaoqing_memory":
            self.memory(rel, obj)
        if plugin == "xiaoqing_chat" and len(rel.parts) == 2:
            if name == "memory_outbox.json":
                self.outbox(obj)
            elif re.fullmatch(r"[ug](?:\d+|-.*)", Path(name).stem):
                self.history(Path(name).stem, obj)
        if plugin == "xiaoqing_life" and rel.parts[1] == "secrets":
            if name == "bilibili.json" and obj.get("owner"):
                obj["owner"] = self.owner(obj["owner"])
            return obj
        if plugin == "xiaoai" and name == "speaker.json":
            if obj.get("notify_user_id"):
                obj["notify_user_id"] = self.owner(obj["notify_user_id"])
            return obj
        if plugin == "user_schedules.json" or name == "user_schedules.json":
            for row in obj["schedules"]:
                row["owner"] = self.owner(row["owner"])
                row.pop("recipient", None)
            return obj
        if plugin == "xiaoqing_chat" and name == "memory_outbox.json":
            obj.pop("migrated", None)
        if plugin == "smalltalk":
            if name == "QA_audit.json":
                for item in obj["entries"]:
                    item["owner"] = self.owner(item["owner"])
                    if m := re.fullmatch(r"(private|group)_(\d+)", item["scope"]):
                        item["scope"] = format_scope(self.legacy, m[1], m[2])
            return obj
        return self.field("", obj, plugin)

    def json_files(self, *, repair=False):
        # 先从聊天原始记录建立事件映射，随后转换长时记忆和已推送索引。
        def order(path):
            rel     = path.relative_to(self.data)
            history = (
                rel.parts[0] == "xiaoqing_chat"
                and len(rel.parts) == 2
                and path.name.startswith(("u", "g"))
            )
            return (
                0 if history else 1 if rel.parts[0] == "xiaoqing_memory" else 2,
                path.name.endswith(".bak"),
                rel,
            )

        for path in sorted(files(self.data), key=order):
            rel    = path.relative_to(self.data)
            plugin = rel.parts[0]
            name   = path.name.removesuffix(".bak")
            if (
                "workspaces" in rel.parts
                or "backups" in rel.parts
                or not name.endswith((".json", ".jsonl"))
            ):
                continue
            chat_receipt = rel.parts[:2] == ("scheduled_receipts", "xiaoqing_chat")
            if (
                repair
                and not chat_receipt
                and (plugin, name)
                not in {
                    ("xiaoqing_life", "state.json"),
                    ("xiaoqing_chat", "watch_requests.json"),
                    ("chat", "chat_quota.json"),
                }
            ):
                continue
            if plugin == "xiaoai" and not (name == "speaker.json" or "request" in name):
                continue
            if (
                plugin not in ADDRESS_FILES
                and name not in ("user_schedules.json", "forget_pending.json")
                and "delivery" not in name
            ):
                continue
            if plugin == "codex" and name not in ("sessions.json", "conversation.jsonl"):
                continue
            if (
                plugin == "xiaoqing_life"
                and "watch" not in name
                and name not in {"bilibili.json", "state.json"}
            ):
                continue
            lines = name.endswith(".jsonl")
            text  = path.read_text("utf-8-sig")
            if lines:
                raw = [
                    json.loads(line, object_pairs_hook=distinct)
                    for line in text.splitlines()
                    if line.strip()
                ]
            else:
                raw = json.loads(text, object_pairs_hook=distinct)
            before = json.dumps(raw, ensure_ascii=False)
            result = self.document(rel, raw)
            if chat_receipt:
                scope = result["payload"]["chat_id"]
                parse_scope(scope)
                dest = path.with_name(scope + "." + path.name.partition(".")[2])
                self.rename(path, dest)
                path = dest
            if json.dumps(result, ensure_ascii=False) != before:
                if lines:
                    atomic_write_text(
                        path,
                        "".join(
                            json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n"
                            for row in result
                        ),
                    )
                else:
                    save(path, result)
                self.counts["documents"] += 1

    def cursors(self):
        directory = self.data / "minecraft/log_cursors"
        if not directory.exists():
            return
        servers = self.cfg.get("plugins", {}).get("minecraft", {}).get("servers", {})
        names   = {}
        for server in servers.values():
            if not server.get("log_file"):
                continue
            path = Path(server["log_file"]).expanduser()
            if not path.is_absolute():
                path = Path(__file__).resolve().parents[1] / "plugins/minecraft" / path
            for kind in ("group", "private"):
                prefix = f"{path.resolve()}\0{kind}\0"
                for peer in self.peers:
                    for old in (peer, self.owner(peer)):
                        key        = hashlib.sha256((prefix + old).encode()).hexdigest()
                        names[key] = hashlib.sha256(
                            (prefix + self.owner(peer)).encode()
                        ).hexdigest()
        for p in directory.glob("*.json*"):
            old = p.name.split(".")[0]
            if old not in names:
                raise ValueError("unresolved Minecraft cursor, supply the original path and target")
            self.rename(p, p.with_name(p.name.replace(old, names[old], 1)))

    def rename(self, path, target):
        if path == target:
            return
        if target.exists() or len(target.name) > 255:
            raise ValueError("migration path collision or name too long")
        target.parent.mkdir(parents=True, exist_ok=True)
        path.rename(target)
        self.counts["paths"] += 1

    def paths(self):
        for path in sorted(self.data.rglob("*"), key=lambda p: -len(p.parts)):
            rel    = path.relative_to(self.data)
            plugin = rel.parts[0]
            if ("workspaces" in rel.parts and len(rel.parts) > 3) or "backups" in rel.parts:
                continue
            name = path.name
            if plugin == "xiaoqing_chat" and name.removesuffix(".bak") == "qq_face_catalog.json":
                name = name.replace("qq_face_catalog", f"stickers.{self.legacy}")
            elif plugin == "codex":
                for old, new in self.labels.items():
                    name = re.sub(
                        rf"(?<![A-Za-z0-9_]){re.escape(old)}(?=$|-job-|-\d{{8}}-)", new, name
                    )
            elif (
                plugin == "xiaoqing_agent"
                and len(rel.parts) == 3
                and rel.parts[1] == "sessions"
                and (m := re.fullmatch(r"([ug]\d+)-(\d+)(\.json(?:\.bak)?)", name))
            ):
                self.rename(path, path.parent / self.scope(m[1]) / (self.scope("u" + m[2]) + m[3]))
                continue
            elif plugin in {"color", "smalltalk"} and (
                m := re.fullmatch(
                    r"(custom_colors_|QA_)(group|private)_(\d+)(\.json(?:\.bak)?)", name
                )
            ):
                name = m[1] + format_scope(self.legacy, m[2], m[3]) + m[4]
            elif plugin == "ads_paper" and (
                m := re.fullmatch(r"references_(\d+)(\.bib(?:\.bak)?)", name)
            ):
                name = "references_" + self.scope("u" + m[1]) + m[2]
            elif plugin in ADDRESS_FILES:
                name = re.sub(r"^[ug][1-9]\d*(?=\.|$)", lambda m: self.scope(m[0]), name)
            self.rename(path, path.with_name(name))

    def logs(self, folder: Path):
        # 仅处理日志器输出的结构化地址字段。外部进程输出和消息文本保留原文。
        pattern = re.compile(
            rb"(?<!\S)(user_id|group_id|target_id|user|group|owner|owner_id|person_id|scope|chat_id|chat|recipient)=([ug]?[1-9]\d*)(?=\s|,|$)"
        )

        def replace(match):
            key, raw = match[1], match[2].decode()
            new = self.scope(raw) if SHORT.fullmatch(raw) else self.owner(raw)
            self.counts["log_addresses"] += 1
            return key + b"=" + new.encode()

        for path in files(folder):
            if not path.name.startswith(
                ("xiaoqing.log", "xiaoqing_error.log", "bot-monitor.log", "bot-monitor-error.log")
            ):
                continue
            output = []
            for line in path.read_bytes().splitlines(keepends=True):
                if (
                    re.match(rb"\d{4}-\d\d-\d\d ", line)
                    and b"[" in line
                    and b"channel_id=" not in line
                ):
                    body = re.split(
                        rb"(?=\s(?:text|message|body|content|prompt|args|query|raw_message)=)",
                        line,
                        maxsplit=1,
                    )
                    line = pattern.sub(replace, body[0]) + b"".join(body[1:])
                output.append(line)
            path.write_bytes(b"".join(output))


def roots(root: Path) -> dict[str, Path]:
    config  = root / "config"
    data    = root / read(config / "config.json").get("data_root", "data")
    targets = {"config": config, "data": data, "logs": root / "logs"}
    for path in targets.values():
        if not path.is_dir() or path.resolve() != path.absolute() or linked(path):
            raise ValueError("expected real, separate config, data and logs directories")
        if (
            path == root
            or path in root.parents
            or any(path in other.parents for other in targets.values())
        ):
            raise ValueError("overlapping migration roots")
    if len(set(targets.values())) != 3:
        raise ValueError("duplicate migration root")
    return targets


def fingerprint(paths):
    result = hashlib.sha256()
    for name, folder in paths.items():
        for path in sorted(files(folder)):
            # 只有旁边存在真实 SQLite 文件时，才跳过共享索引和空 WAL。
            if path.name.endswith("-shm") or (
                path.name.endswith("-wal") and not path.stat().st_size
            ):
                database = path.with_name(path.name[:-4])
                if database.is_file():
                    with database.open("rb") as stream:
                        if stream.read(16) == b"SQLite format 3\0":
                            continue
            result.update(
                json.dumps([name, path.relative_to(folder).as_posix(), digest(path)]).encode()
            )
    return result.hexdigest()


def readonly(path: Path):
    wal     = path.with_name(path.name + "-wal")
    options = "?mode=ro" if wal.exists() and wal.stat().st_size else "?mode=ro&immutable=1"
    return sqlite3.connect(path.as_uri() + options, uri=True)


def snapshot(paths, out: Path):
    dbs      = {paths["data"] / name for name in DATABASES}
    sidecars = {Path(str(path) + suffix) for path in dbs for suffix in ("-wal", "-shm")}

    def copy(src, dst):
        if Path(src) not in dbs:
            return shutil.copy2(src, dst)
        with closing(readonly(Path(src))) as rd, closing(sqlite3.connect(dst)) as wr:
            rd.execute("PRAGMA query_only=ON")
            rd.backup(wr)
        return dst

    result = {}
    for name, path in paths.items():
        target = out / name
        shutil.copytree(
            path,
            target,
            copy_function = copy,
            ignore        = lambda base, names: [n for n in names if Path(base, n) in sidecars],
        )
        result[name] = target
    return result


def verify_paper(path: Path, name: str) -> None:
    if name == "author_identities.json":
        for owner in read(path):
            parse_owner_id(owner)
        return
    groups = {"deadlines.json": "deadlines", "research_topics.json": "keywords"}
    if name not in groups and name not in {"writing_ideas.json", "paper_notes.json"}:
        return
    document = read(path)
    sections = [document.get(groups[name], [])] if name in groups else document.values()
    for section in sections:
        for record in section:
            if "user" in record:
                parse_owner_id(record["user"])
    if name == "deadlines.json":
        for key, owner in document.get("withdrawals", {}).items():
            if not key.startswith(owner_scope(owner) + ":"):
                raise ValueError("unconverted withdrawal")


def verify_owner_records(plugin, name, path):
    from core.app.scheduling import load_settlement
    from plugins.xiaoqing_life.stores import video_job_scopes

    if plugin == "scheduled_receipts" and name.endswith(".json"):
        row, _ = load_settlement(path)
        if path.parent.name == "xiaoqing_chat":
            from plugins.xiaoqing_chat.life.proactive import Outgoing

            out = Outgoing(**row["payload"])
            if out.chat_id != path.name.partition(".")[0]:
                raise ValueError("chat receipt owner mismatch")
            if out.watch_request:
                parse_scope(out.recipient)
    if plugin == "xiaoqing_life" and name == "state.json":
        jobs = read(path).get("video_jobs", [])
        if not isinstance(jobs, list):
            raise ValueError("invalid video_jobs")
        for job in jobs:
            video_job_scopes(job["key"])
    if plugin == "chat" and name == "chat_quota.json":
        usage = read(path)
        for actor, used in usage["users"].items():
            parse_owner_id(actor)
            if type(used) is not int or used < 0:
                raise ValueError("invalid quota bucket")
        if type(usage["total"]) is not int or sum(usage["users"].values()) != usage["total"]:
            raise ValueError("inconsistent quota usage")
    if plugin == "xiaoqing_chat" and name == "watch_requests.json":
        for people in read(path).values():
            for person in people:
                parse_scope(person["chat_id"])
                parse_scope(person["recipient"])


def verify_documents(data: Path):
    from core.sdk.delivery import load_pending

    sources = {}
    pushed  = []
    for path in files(data):
        rel    = path.relative_to(data)
        plugin = rel.parts[0]
        if "backups" in rel.parts or "workspaces" in rel.parts:
            continue
        if plugin in ADDRESS_FILES and SHORT.fullmatch(path.name.partition(".")[0]):
            raise ValueError("unconverted scope path")
        name = path.name.removesuffix(".bak")
        if name in FANOUT_FILES:
            load_pending(path)
        if name == "forget_pending.json":
            for scopes in read(path)["pending"].values():
                for scope in scopes:
                    parse_scope(scope)
        if plugin == "ads_paper":
            verify_paper(path, name)
        if name == "user_schedules.json":
            for item in read(path)["schedules"]:
                parse_owner_id(item["owner"])
                if "recipient" in item:
                    parse_owner_id(item["recipient"])
        if (
            plugin == "xiaoqing_chat"
            and len(rel.parts) == 2
            and re.fullmatch(r"[ug]-.*\.json", name)
        ):
            parse_scope(Path(name).stem)
            for row in read(path):
                format_scope(row["channel_id"], "private", row["target_id"])
                if path.name == name:
                    key      = (Path(name).stem, row["event_id"])
                    channels = sources.setdefault(key, set())
                    if row["channel_id"] in channels:
                        raise ValueError("duplicate chat event key")
                    channels.add(row["channel_id"])
                if not row["event_id"]:
                    raise ValueError("chat event has no id")
        if plugin == "xiaoqing_chat" and path.name == "memory_outbox.json":
            for scope, entry in read(path)["chats"].items():
                parse_scope(scope)
                pushed.extend(
                    (scope, key) for key in entry.get("pushed", []) if key.startswith("chat:")
                )
        if plugin == "xiaoqing_agent" and rel.parts[1] == "sessions" and name.endswith(".json"):
            if len(rel.parts) != 4 or parse_scope(Path(name).stem).kind != "private":
                raise ValueError("invalid agent session")
            parse_scope(rel.parts[2])
        if plugin == "xiaoqing_memory" and rel.parts[1] == "events" and name.endswith(".jsonl"):
            parse_scope(rel.parts[2])
            for line in path.read_text("utf-8").splitlines():
                item = json.loads(line)
                if item["scope"] != rel.parts[2]:
                    raise ValueError("event outside its scope")
                if item["actor"].get("user_id"):
                    parse_owner_id(item["actor"]["person_id"])
        verify_owner_records(plugin, name, path)

    for scope, key in pushed:
        _, channel, event_id = key.split(":", 2)
        if not event_id or channel_name(channel) not in sources.get((scope, event_id), {channel}):
            raise ValueError("inconsistent pushed chat key")


def verify(paths):
    if (paths["data"] / MARKER).read_text(encoding="utf-8").strip() != "1":
        raise ValueError("unsupported address format")
    from core.app.config import ConfigManager

    checked = ConfigManager(
        paths["config"] / "config.json", paths["config"] / "secrets.json"
    ).snapshot()
    if checked.config_status.value != "valid" or checked.secrets_status.value != "valid":
        raise ValueError("runtime configuration invalid")
    verify_documents(paths["data"])
    cfg     = read(paths["config"] / "config.json")
    secrets = read(paths["config"] / "secrets.json")
    from core.channels import builtin_adapter
    from core.runtime.identity import admin_accounts

    admin_accounts(secrets)
    if any(key in cfg for key in ONEBOT_SETTINGS) or any(key in secrets for key in ONEBOT_SECRETS):
        raise ValueError("unconverted OneBot configuration")
    if not cfg.get("channels"):
        raise ValueError("no configured channels")
    for name, settings in cfg["channels"].items():
        adapter = builtin_adapter(settings["type"])
        adapter.validate_credentials(settings, secrets.get("channels", {}).get(name, {}))
    for section in cfg.get("plugins", {}).values():
        if isinstance(section, dict):
            for rule in section.get("schedules", {}).values():
                for group in rule.get("group_ids", []):
                    parse_owner_id(group)
    for file, kind in DATABASES.items():
        path = paths["data"] / file
        if not path.exists():
            continue
        with closing(readonly(path)) as conn:
            if kind == "pendo":
                from plugins.pendo.services.db_schema import configure_connection

                configure_connection(conn)
                from plugins.pendo.services.db_reminders import ReminderRepositoryMixin

                for task, owner, period, key in conn.execute(
                    "SELECT task_name,owner_id,period_key,delivery_key FROM scheduled_delivery_outbox"
                ):
                    if key != ReminderRepositoryMixin.scheduled_delivery_key(task, owner, period):
                        raise ValueError("stale periodic delivery key")
            if (
                conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]
                or conn.execute("PRAGMA foreign_key_check").fetchall()
            ):
                raise ValueError("invalid database")
            if kind == "qingpet":
                for owner, ref in conn.execute(
                    "SELECT user_id,reference_id FROM asset_ledger WHERE reference_id IS NOT NULL"
                ):
                    if reference_owner(ref) not in (None, owner):
                        raise ValueError("inconsistent asset owner reference")
                if conn.execute("PRAGMA user_version").fetchone()[0] != 9:
                    raise ValueError("unsupported QingPet schema")
                for (scope,) in conn.execute("SELECT scope FROM channel_groups"):
                    if parse_scope(scope).kind != "group":
                        raise ValueError("invalid group")
                if conn.execute(
                    "SELECT 1 FROM users LEFT JOIN channel_groups g ON g.id=users.group_id WHERE g.id IS NULL LIMIT 1"
                ).fetchone():
                    raise ValueError("unmapped user group")
            for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'"):
                if not table.isidentifier():
                    continue
                for (column,) in conn.execute("SELECT name FROM pragma_table_info(?)", (table,)):
                    if column in {"owner_id", "user_id", "recipient", "sender"} or column.endswith(
                        ("_user_id", "_owner_id")
                    ):
                        for (value,) in conn.execute(
                            f'SELECT DISTINCT "{column}" FROM "{table}" WHERE "{column}" IS NOT NULL'
                        ):
                            if value:
                                parse_owner_id(value)
    if (paths["data"] / MARKER).read_text(encoding="utf-8").strip() != "1":
        raise ValueError("missing address format marker")


def stopped(logs: Path):
    for marker in logs.glob("xiaoqing-*.pid.json"):
        pid = int(read(marker)["process_id"])
        if pid <= 0:
            raise ValueError("invalid service pid file")
        if sys.platform == "win32":
            result = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                check          = True,
                capture_output = True,
            )
            if f'","{pid}","'.encode() not in result.stdout:
                continue
        else:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                continue
        raise ValueError("stop the bot and monitor before migration")


def install(root, paths, stage, out, state, *, rollback=False):
    lock   = root / ".address-migration.lock"
    backup = out / ("replaced" if rollback else "original")
    source, target = ("after", "before") if rollback else ("before", "after")
    with lock.open("x", encoding="utf-8") as stream:
        stream.write(str(out))
    safe = True
    try:
        stopped(paths["logs"])
        if fingerprint(paths) != state[source] or fingerprint(stage) != state[target]:
            raise ValueError("source or backup changed; preserve new writes and reconcile manually")
        safe = False
        try:
            swap(paths, stage, backup)
            try:
                if not rollback:
                    verify(paths)
                if (
                    fingerprint(paths) != state[target]
                    or fingerprint({k: backup / k for k in paths}) != state[source]
                ):
                    raise ValueError("post-install hash mismatch")
                final = {**state, "status": "restored" if rollback else "active"}
                save(out / "state.json", final)
                if read(out / "state.json") != final:
                    raise ValueError("migration state not persisted")
                state.update(final)
                safe = True
            except BaseException:
                for name, path in reversed(paths.items()):
                    path.rename(stage[name])
                    (backup / name).rename(path)
                raise
        except BaseException:
            safe = (
                all(p.is_dir() for p in (*paths.values(), *stage.values()))
                and fingerprint(paths) == state[source]
                and fingerprint(stage) == state[target]
                and read(out / "state.json") == state
            )
            raise
    finally:
        if safe:
            lock.unlink()


def restore(root, paths, output: Path):
    state = read(output / "state.json")
    if state["roots"] != {k: str(v) for k, v in paths.items()} or state["status"] != "active":
        raise ValueError("not a matching active backup")
    install(root, paths, {k: output / "original" / k for k in paths}, output, state, rollback=True)


def swap(paths, stage, backup):
    # 上次切换完整回退后会留下空目录，允许在同一份备份上重试。
    backup.mkdir(exist_ok=True)
    if backup.resolve() != backup.absolute() or any(backup.iterdir()):
        raise ValueError("backup directory must be empty and local")
    moved = []
    try:
        for name, path in paths.items():
            path.rename(backup / name)
            moved.append(name)
            stage[name].rename(path)
    except BaseException:
        for name in reversed(moved):
            if paths[name].exists():
                paths[name].rename(stage[name])
            (backup / name).rename(paths[name])
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--legacy-channel")
    parser.add_argument(
        "--repair", action="store_true", help="修复已标记目录中的旧视频任务、回话地址与聊天额度"
    )
    parser.add_argument(
        "--relocate-missing-codex-workspace",
        action = "store_true",
        help   = "将已不存在且与唯一允许目录一致的 Codex 工作目录迁到 data_root/codex/workspaces",
    )
    parser.add_argument("--output", type=Path, help="独立的空目录，正式切换时保存原件与恢复信息")
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--dry-run", "--rehearse", action="store_true")
    for action in ("apply", "verify", "rollback"):
        modes.add_argument("--" + action, action="store_true")
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    paths = roots(root)
    lock  = root / ".address-migration.lock"
    if lock.exists():
        raise ValueError("migration lock exists, inspect before continuing")
    marked = (paths["data"] / MARKER).exists()
    if (paths["data"] / "identity.recovery").exists():
        raise ValueError("recover the interrupted identity transaction first")
    if args.repair and (not marked or args.rollback or args.verify):
        parser.error("--repair requires a marked directory and --dry-run or --apply")
    if args.rollback:
        if not args.output:
            parser.error("--rollback requires --output")
        restore(root, paths, args.output.resolve(strict=True))
        print("restored")
        return
    if args.verify or (marked and not args.repair):
        verify(paths)
        print("verified, changes=0")
        return
    if not args.legacy_channel or not args.output:
        parser.error("conversion requires --legacy-channel and --output")
    out = args.output.resolve()
    if any(out.is_relative_to(p) or out.anchor != p.anchor for p in paths.values()):
        raise ValueError("output must be separate and on the same volume")
    stopped(paths["logs"])
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    before    = fingerprint(paths)
    stage     = snapshot(paths, out / "candidate")
    migration = Addresses(args.legacy_channel, stage["data"], paths["data"])
    if args.repair:
        if args.legacy_channel not in read(stage["config"] / "config.json")["channels"]:
            raise ValueError("unknown legacy channel instance")
        migration.json_files(repair=True)
    else:
        migration.config(stage["config"], relocate_codex=args.relocate_missing_codex_workspace)
        for filename, plugin in DATABASES.items():
            db = stage["data"] / filename
            if db.exists():
                if args.apply:
                    (out / "sqlite").mkdir(exist_ok=True)
                    shutil.copy2(db, out / "sqlite" / db.name)
                migration.database(db, plugin)
        migration.json_files()
        migration.cursors()
        migration.paths()
        migration.logs(stage["logs"])
        (stage["data"] / MARKER).write_text("1\n", encoding="utf-8")
    verify(stage)
    state = {
        "roots" : {k: str(v) for k, v in paths.items()},
        "before": before,
        "after" : fingerprint(stage),
        "counts": migration.counts,
        "status": "staged",
    }
    save(out / "state.json", state)
    if args.apply:
        install(root, paths, stage, out, state)
    print(json.dumps({"status": state["status"], "counts": migration.counts}, sort_keys=True))


if __name__ == "__main__":
    main()
