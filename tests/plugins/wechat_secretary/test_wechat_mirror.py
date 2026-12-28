# 镜像的跨分片检索、冷热切分、原子续传与消费水位。

from contextlib import closing
from pathlib import Path

import pytest

from plugins.wechat_secretary.mirror import Mirror
from tests.helpers.wechat_test_support import message


def test_search_and_cutoff(tmp_path: Path) -> None:
    path    = tmp_path / "mirror.sqlite3"
    history = [
        {"kind": "contact", "chat": "room", "name": "联系人"},
        message(6, sort_seq=9, shard="b"),
        message(1),
        {"kind": "session", "chat": "room", "name": "讨论组"},
    ]
    with closing(Mirror(path)) as mirror:
        mirror.ingest(history)
        mirror.ingest(history)
        mirror.finish_import()
        assert mirror.cursor() == 4
        assert mirror.pending() == []
        assert mirror.positions("a") == {"room": (1, 1)}
        assert mirror.positions("b") == {"room": (9, 6)}
        assert [r["local_id"] for r in mirror.search('的"文献')] == [6, 1]
        assert mirror.search("讨论", chat="room", limit=1)[0]["name"] == "讨论组"
        assert not mirror.search("讨论", chat="other")
        assert not mirror.search("会 OR *")
        mirror.ingest([message(5, sort_seq=9), message(7, sort_seq=9)])
    with closing(Mirror(path)) as mirror:
        mirror.finish_import()
        mirror.ingest([message(5), message(2, chat="other"), message(10, server_id="7")])
        assert mirror.positions("a") == {"room": (10, 10), "other": (2, 2)}
        assert [r["local_id"] for r in mirror.pending()] == [7, 2]


def test_atomic_resume_and_in_place_revoke(tmp_path: Path) -> None:
    path = tmp_path / "remote.sqlite3"
    with closing(Mirror(tmp_path / "local.sqlite3")) as local, closing(Mirror(path)) as remote:
        local.ingest([message(1)])
        local.finish_import()
        new = [
            {"kind": "contact", "chat": "room", "name": "同事"},
            message(2),
            message(2, text="撤回", revoke="2"),
            message(3, mine=True),
        ]
        local.ingest(new)
        local.ingest(new)
        first = local.batch(0, 3)
        with pytest.raises(ValueError):
            remote.receive(first[::2])
        assert remote.cursor() == 0
        assert not remote.search("文献讨论会")
        remote.receive(first)
        remote.receive(first)
        assert remote.cursor() == 3
        remote.receive(local.batch(remote.cursor()))
        assert local.batch(0) == remote.batch(0)
        assert [row["seq"] for row in remote.pending()] == [3, 4, 5]
        with remote.db:
            remote.handled(3)
    with closing(Mirror(path)) as remote:
        revoke, echo = remote.pending()
        assert remote.find(revoke["seq"])["name"] == "同事" and revoke["revoke"] == "2"
        assert echo["mine"] is True
        remote.handled(5)
        assert remote.pending() == []
