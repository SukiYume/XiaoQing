"""从停写的实例升级，使用运行时消费者核对，最后恢复原文件。"""

import json
import sys

import pytest

from core.sdk.address import format_scope, owner_scope
from plugins.ads_paper.storage import PaperStorage
from plugins.xiaoqing_chat.memory.client import Outbox, event_key
from plugins.xiaoqing_chat.memory.memory import MemoryStore
from scripts import migrate_addresses as migration


def test_offline_upgrade_and_rollback(tmp_path, monkeypatch):
    root = tmp_path / "app"
    out  = tmp_path / "backup"
    for name in ("data", "logs", "config"):
        (root / name).mkdir(parents=True)

    def run(mode):
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "migrate_addresses",
                "--root",
                str(root),
                "--legacy-channel",
                "qq",
                "--output",
                str(out),
                mode,
            ],
        )
        migration.main()

    def put(path, obj):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(obj), encoding="utf-8")

    data   = root / "data"
    chat   = data / "xiaoqing_chat"
    papers = data / "ads_paper"
    put(
        root / "config/config.json",
        {
            "channels"             : {"tg": {"type": "telegram", "mode": "polling"}},
            "enable_inbound_server": True,
            "default_group_ids"    : [456],
            "identity_links"       : {"tg:77": 123},
        },
    )
    secrets = root / "config/secrets.json"
    put(
        secrets,
        {
            "admin_user_ids": [123],
            "inbound_token" : "sample",
            "channels"      : {"tg": {"bot_token": "sample"}},
        },
    )
    put(papers / "author_identities.json", {"123": {"field": "author", "value": "Jane"}})
    put(papers / "deadlines.json", {"deadlines": [], "withdrawals": {"u123:deadline:k": "123"}})
    put(papers / "writing_ideas.json", {"u123": [{"user": 123, "content": "u123"}]})
    for name in ("forget_pending.json", "forget_pending.json.bak"):
        put(data / name, {"version": 1, "pending": {"chat": ["u123"]}})
    put(
        chat / "u123.json",
        [
            {
                "role"      : "user",
                "name"      : "Q",
                "ts"        : 1700000000,
                "user_id"   : "77",
                "channel_id": "tg",
                "target_id" : "77",
                "local_id"  : "m1",
                "parts"     : [{"kind": "text", "text": "hi"}],
            }
        ],
    )
    put(
        chat / "memory_outbox.json",
        {"chats": {"u123": {"generation": "", "pushed": ["chat:0:m1"]}}},
    )
    life = data / "xiaoqing_life"
    for name in ("state.json", "state.json.bak"):
        put(life / name, {"video_jobs": [{"key": "0:123"}, {"key": "456:123"}]})
    before = migration.fingerprint(migration.roots(root))
    run("--apply")
    run("--verify")
    run("--apply")
    assert migration.read(secrets)["channels"]["qq"]["inbound_token"] == "sample"
    owner = "qq:123"
    scope = owner_scope(owner)
    for path in life.glob("state.json*"):
        jobs = migration.read(path)["video_jobs"]
        assert [row["key"] for row in jobs] == [
            f"{scope}/{scope}",
            f"{format_scope('qq', 'group', 456)}/{scope}",
        ]
    storage = PaperStorage(papers)
    assert storage.get_identity(owner)["value"] == "Jane"
    assert storage.withdrawals() == [("deadline:k", owner)]
    assert migration.read(papers / "writing_ideas.json") == {
        "u123": [{"user": owner, "content": "u123"}]
    }
    for path in data.glob("forget_pending.json*"):
        assert migration.read(path) == {"version": 1, "pending": {"chat": [scope]}}
    history = MemoryStore()
    history.bind_data_dir(chat)
    (message,) = history.get(scope)
    assert (message.channel_id, message.target_id, message.person_id) == ("tg", "77", owner)
    assert Outbox(chat).pushed(scope, "") == {event_key(message)}

    extra = data / "report-shm"
    extra.write_bytes(b"new")
    with pytest.raises(ValueError, match="changed"):
        run("--rollback")
    assert extra.read_bytes() == b"new"
    extra.rename(tmp_path / extra.name)
    run("--rollback")
    assert migration.fingerprint(migration.roots(root)) == before
