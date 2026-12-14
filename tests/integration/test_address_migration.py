"""从停写的 6.0.0 实例升级，用运行时的加载代码核对，再恢复原目录。"""

import json
import shutil
import sqlite3
import sys
from contextlib import closing

import pytest

from core.app.config import ConfigManager
from core.app.scheduling import load_settlement
from core.sdk.address import format_scope
from core.sdk.delivery import load_pending
from core.sdk.interfaces import DeliveryTarget
from plugins.ads_paper.storage import PaperStorage
from plugins.pendo.services.db import Database
from plugins.pendo.services.db_schema import configure_connection, initialize_schema
from plugins.qingpet.services.database import Database as PetDatabase
from plugins.qingpet.utils.constants import PetPersonality, PetStatus
from plugins.xiaoqing_chat.memory.client import Outbox, event_key
from plugins.xiaoqing_chat.memory.memory import MemoryStore
from scripts import check_schedule_targets
from scripts import migrate_addresses as migration

USER, GROUP = 1234567, 7654321
OWNER       = f"qq:{USER}"
PRIVATE     = format_scope("qq", "private", USER)
GROUP_SCOPE = format_scope("qq", "group", GROUP)
DEMO        = "demo_web_0123456789abcdef0123456789abcdef"


@pytest.fixture
def old_instance(tmp_path):
    """6.0.0 的平铺配置和几份结构不同的数据文件。"""

    root = tmp_path / "app"

    def put(name, value):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")

    (root / "logs").mkdir(parents=True)
    put(
        "config/config.json",
        {
            "enable_inbound_server": True,
            "default_group_ids"    : [GROUP],
            "plugins"              : {
                "codex"             : {"max_qq_text_chars": 5000},
                "pendo"             : {"web_port": 12345, "web_demo_enabled": True},
                "xiaoqing_companion": {"default_on": [f"u{USER}"]},
                "earthquake"        : {"schedules": {"poll": {"group_ids": [GROUP]}}},
            },
        },
    )
    put("config/secrets.json", {"admin_user_ids": [USER], "inbound_token": "sample"})
    put("data/ads_paper/author_identities.json", {str(USER): {"field": "author", "value": "Jane"}})
    put(
        "data/ads_paper/deadlines.json",
        {
            # 早期的截稿日期没有投递键，日期可以不补零
            "deadlines"  : [{"name": "ApJ", "date": "2026-2-1", "user": USER}],
            "withdrawals": {f"u{USER}:deadline:k": USER, "deadline:AAS:2026-01-09": USER},
        },
    )
    put("data/forget_pending.json", {"version": 1, "pending": {"chat": [f"u{USER}"]}})
    put(
        "data/xiaoqing_life/state.json",
        {"video_jobs": [{"key": f"0:{USER}"}, {"key": f"{GROUP}:{USER}"}], "habits": {}},
    )
    # 新版本不再读写的文件
    put("data/xiaoqing_life/state.json.bak", {"video_jobs": []})
    put("data/xiaoqing_life/snapshots.json", [])
    put(f"data/xiaoqing_chat/hippo_memorizer/u{USER}.json", {"text": "旧会话内容"})
    put(
        f"data/xiaoqing_chat/u{USER}.json",
        [
            {
                "role"    : "user",
                "name"    : "Q",
                "ts"      : 1700000000,
                "user_id" : USER,
                "local_id": "m1",
                # 用户原话里形如范围的文字保持原样
                "parts": [{"kind": "text", "text": f"u{USER}"}],
            }
        ],
    )
    put(
        "data/xiaoqing_chat/memory_outbox.json",
        {"chats": {f"u{USER}": {"generation": "", "pushed": ["chat:0:m1"]}}},
    )
    put(
        "data/xiaoqing_chat/media/library/index.json",
        {"entries": {"ab": {"media_hash": "ab", "source_chat_ids": [f"g{GROUP}"]}}},
    )
    # 停机时还有没发完的推送
    put(
        "data/earthquake/earthquake_delivery.json",
        {
            "version": 1,
            "pending": {
                "event_id" : "e1",
                "payload"  : [],
                "targets"  : [{"kind": "group", "id": GROUP}, {"kind": "group", "id": GROUP + 1}],
                "commit"   : {},
                "delivered": [f"group:{GROUP}"],
            },
        },
    )
    put(
        f"data/scheduled_receipts/xiaoqing_chat/g{GROUP}.0a1b.json",
        {
            "entry"    : "settle_delivery",
            "payload"  : {"chat_id": f"g{GROUP}", "generation": "", "drafted_at": 1.0, "text": "早"},
            "request"  : "r1",
            "mode"     : "broadcast",
            "groups"   : [GROUP],
            "ticket"   : None,
            "delivered": False,
            "ids"      : [],
        },
    )
    put(f"data/pendo/exports/{USER}/todo.md", "")
    put(
        "data/qingssh/servers.json",
        {
            "lab": {
                "host"     : "lab",
                "port"     : 22,
                "username" : "me",
                "auth_type": "password",
                "password" : "secret",
            }
        },
    )
    (root / "data/qingpet/qingpet").mkdir(parents=True)
    pets = root / "data/qingpet/qingpet/qingpet.db"
    PetDatabase(str(pets)).cleanup()
    with closing(sqlite3.connect(pets)) as db, db:
        db.executemany(
            "INSERT INTO pets(user_id, group_id, name, stage, status, personality) VALUES (?, ?, ?, '幼年', ?, ?)",
            [
                (str(USER), GROUP, "小黑", "DEAD", "SHY"),
                (str(USER), GROUP + 1, "小白", "已死亡", "怕生"),
            ],
        )
        db.execute("CREATE TABLE asset_ledger(user_id TEXT, reference_id TEXT)")
        db.execute("CREATE TABLE asset_reconciliation_checkpoints(group_id INTEGER)")
        db.execute("ALTER TABLE pets ADD COLUMN favorite_food TEXT")
        db.execute("PRAGMA user_version=8")
    with closing(sqlite3.connect(root / "running.db")) as db:
        db.execute("PRAGMA journal_mode=WAL")
        with db:
            configure_connection(db)
            initialize_schema(db.cursor())
            # 早期账目只有元金额，旧简报开关用另一个键名
            db.execute(
                "INSERT INTO items(id, type, owner_id, title, amount, ledger_date, created_at, updated_at)"
                " VALUES ('old', 'ledger', ?, '午饭', 12.5, '2026-01-02', '2026-01-02', '2026-01-02')",
                (str(USER),),
            )
            db.execute(
                "INSERT INTO user_settings(user_id, settings_json) VALUES (?, ?)",
                (str(USER), json.dumps({"daily_report_enabled": "off"})),
            )
            # 有人刚打开过网页演示空间
            db.execute(
                "INSERT INTO items(id, type, owner_id, title, created_at, updated_at)"
                " VALUES ('demo', 'note', ?, '样例', '2026-01-02', '2026-01-02')",
                (DEMO,),
            )
            db.execute("INSERT INTO user_settings(user_id) VALUES (?)", (DEMO,))
            db.execute(
                "INSERT INTO scheduled_delivery_outbox(task_name, owner_id, period_key, delivery_key, state, created_at, updated_at)"
                " VALUES ('digest', ?, 'day', 'old-key', 'sent', 'now', 'now')",
                (str(USER),),
            )
        # 停机时没有合并的 -wal 留在主文件旁边
        for suffix in ("", "-wal"):
            shutil.copy(root / f"running.db{suffix}", root / f"data/pendo/pendo.db{suffix}")
    return root


def run(monkeypatch, root, mode, output):
    options = ["--root", str(root), "--legacy-channel", "qq", "--output", str(output), mode]
    monkeypatch.setattr(sys, "argv", ["migrate_addresses", *options])
    migration.main()


def contents(root):
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def test_offline_upgrade_and_rollback(old_instance, tmp_path, monkeypatch):
    root, backup = old_instance, tmp_path / "backup"
    before = contents(root)
    run(monkeypatch, root, "--dry-run", tmp_path / "rehearsal")
    assert contents(root) == before
    run(monkeypatch, root, "--apply", backup)
    run(monkeypatch, root, "--apply", tmp_path / "unused")

    loaded = ConfigManager(root / "config/config.json", root / "config/secrets.json").snapshot()
    assert loaded.secrets["channels"]["qq"]["inbound_token"] == "sample"
    assert loaded.secrets["admin_user_ids"] == (OWNER,)
    assert loaded.config["channels"]["qq"]["default_group_ids"] == (str(GROUP),)
    plugins = loaded.config["plugins"]
    assert plugins["codex"] == {"max_delivery_text_chars": 5000}
    assert plugins["pendo"] == {"web_demo_enabled": True}
    assert loaded.config["web"]["port"] == 12345
    assert plugins["xiaoqing_companion"]["default_on"] == (PRIVATE,)
    assert plugins["earthquake"]["schedules"]["poll"]["group_ids"] == (f"qq:{GROUP}",)

    data    = root / "data"
    storage = PaperStorage(shutil.copytree(data / "ads_paper", tmp_path / "ads_paper"))
    assert storage.get_identity(OWNER)["value"] == "Jane"
    assert sorted(storage.withdrawals()) == [
        ("deadline:AAS:2026-01-09", OWNER),
        ("deadline:k", OWNER),
    ]
    (deadline,) = storage.get_deadlines(OWNER)
    assert (deadline["date"], deadline["offer_key"]) == ("2026-02-01", "deadline:ApJ:2026-2-1")
    for key, owner in storage.withdrawals():
        storage.confirm_withdrawal(key, owner)
    assert storage.withdrawals() == []
    pending = json.loads((data / "forget_pending.json").read_bytes())
    assert pending["pending"] == {"chat": [PRIVATE]}
    life = json.loads((data / "xiaoqing_life/state.json").read_bytes())
    assert [job["key"] for job in life.pop("video_jobs")] == [
        f"{PRIVATE}/{PRIVATE}",
        f"{GROUP_SCOPE}/{PRIVATE}",
    ]
    assert life == {}
    assert [path.name for path in (data / "xiaoqing_life").iterdir()] == ["state.json"]
    assert not (data / "xiaoqing_chat/hippo_memorizer").exists()
    stickers = json.loads((data / "xiaoqing_chat/media/library/index.json").read_bytes())
    assert stickers["entries"]["ab"]["source_chat_ids"] == [GROUP_SCOPE]
    assert (data / "pendo/exports" / PRIVATE / "todo.md").is_file()

    pending = load_pending(data / "earthquake/earthquake_delivery.json")
    assert [target.scope for target in pending.pending_targets()] == [
        format_scope("qq", "group", GROUP + 1)
    ]
    (receipt,) = (data / "scheduled_receipts/xiaoqing_chat").glob(f"{GROUP_SCOPE}.*.json")
    row, targets = load_settlement(receipt)
    assert row["payload"]["chat_id"] == GROUP_SCOPE
    assert targets == (DeliveryTarget("group", str(GROUP), "qq"),)

    history = MemoryStore()
    history.bind_data_dir(data / "xiaoqing_chat")
    (message,) = history.get(PRIVATE)
    assert (message.channel_id, message.target_id, message.person_id) == ("qq", str(USER), OWNER)
    assert message.content == f"u{USER}"
    assert Outbox(data / "xiaoqing_chat").pushed(PRIVATE, "") == {event_key(message)}

    pets  = PetDatabase(shutil.copy2(data / "qingpet/qingpet/qingpet.db", tmp_path))
    group = pets.find_group(f"qq:{GROUP}")
    pet   = pets.get_pet(OWNER, group)
    pets.cleanup()
    with closing(sqlite3.connect(tmp_path / "qingpet.db")) as conn:
        tables = migration.table_columns(conn)
    assert "asset_ledger" not in tables and "favorite_food" not in tables["pets"]
    assert (pet.status, pet.personality) == (PetStatus.NORMAL, PetPersonality.SHY)

    ledger = Database(shutil.copy2(data / "pendo/pendo.db", tmp_path))
    (row,) = ledger.get_items(OWNER, {"type": "ledger"})
    settings = ledger.get_user_settings(OWNER)
    assert ledger.get_items(DEMO) == []
    ledger.cleanup()
    assert (row.amount_cents, row.currency, row.account_name) == (1250, "CNY", "现金")
    assert settings["settings_json"]["daily_briefing_enabled"] is False
    server = json.loads((data / "qingssh/servers.json").read_bytes())["lab"]
    key    = server.pop("password_ref").removeprefix("passwords.")
    assert "password" not in server
    assert loaded.secrets["plugins"]["qingssh"]["passwords"] == {key: "secret"}

    extra = data / "new-write"
    extra.write_bytes(b"new")
    with pytest.raises(ValueError, match="新的写入"):
        run(monkeypatch, root, "--rollback", backup)
    extra.unlink()
    run(monkeypatch, root, "--rollback", backup)
    assert contents(root) == before


def test_leftover_address_stops_the_switch(old_instance, tmp_path, monkeypatch):
    """脚本不认识的字段里留有旧编号时，指出位置并保持原目录。"""

    before  = contents(old_instance)
    strange = old_instance / "data/xiaoqing_life/works.json"
    strange.write_text(json.dumps([{"asked_by": USER}]), encoding="utf-8")
    with pytest.raises(ValueError, match=r"xiaoqing_life/works\.json\[\]/asked_by"):
        run(monkeypatch, old_instance, "--apply", tmp_path / "backup")
    strange.unlink()
    assert contents(old_instance) == before


def test_damaged_file_is_named(old_instance, tmp_path, monkeypatch):
    damaged = old_instance / "data/ads_paper/notes.json"
    damaged.write_text('{"a": [', encoding="utf-8")
    with pytest.raises(ValueError, match=r"ads_paper/notes\.json"):
        run(monkeypatch, old_instance, "--apply", tmp_path / "backup")


def test_deploy_check_reads_the_old_production_config(tmp_path, monkeypatch, capsys):
    """生产还是 6.0.0 的配置时，没有变的目标不报差异，漏写的照样报出来。"""

    manifest = json.dumps(
        {
            "name"    : "news",
            "schedule": [{"id": "poll", "handler": "poll", "cron": {}, "delivery": "broadcast"}],
        }
    )
    old = {
        "default_group_ids": [GROUP],
        "enable_ws_client" : False,
        "plugins"          : {"news": {"schedules": {"poll": {"group_ids": [GROUP + 1]}}}},
    }
    new = {
        "channels": {"qq": {"type": "onebot", "default_group_ids": [str(GROUP)]}},
        "plugins" : {"news": {"schedules": {"poll": {"group_ids": [f"qq:{GROUP + 1}"]}}}},
    }
    snapshot = tmp_path / "snapshot"
    snapshot.write_text(
        f"config/config.json\0{json.dumps(old)}\0plugins/news/plugin.json\0{manifest}\0",
        encoding="utf-8",
    )
    (tmp_path / "plugins/news").mkdir(parents=True)
    (tmp_path / "plugins/news/plugin.json").write_text(manifest, encoding="utf-8")
    (tmp_path / "config").mkdir()

    def check(config):
        (tmp_path / "config/config.json").write_text(json.dumps(config), encoding="utf-8")
        options = ["--remote-snapshot", str(snapshot), "--root", str(tmp_path)]
        return check_schedule_targets.main(options), capsys.readouterr().out

    assert check(new)[0] == 0
    new["plugins"] = {}
    status, output = check(new)
    assert status == 1 and "news/poll" in output
