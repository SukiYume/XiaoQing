# 镜像的检索、会话列表、原子续传、消费水位和分诊档位。

from contextlib import closing
from pathlib import Path

import pytest

from plugins.wechat_secretary.mirror import Mirror
from tests.helpers.wechat_test_support import message

LATER = 4_000_000_000  # 晚于镜像第一次启动的发送时间


def test_only_messages_after_first_start_are_hot(tmp_path: Path) -> None:
    path = tmp_path / "mirror.sqlite3"
    history = [message(6, shard="b"), message(1)]
    with closing(Mirror(path)) as mirror:
        mirror.ingest(history)
        mirror.ingest(history)
        assert mirror.cursor() == 2
        assert mirror.positions("a") == {"room": 1} and mirror.positions("b") == {"room": 6}
        # 历史还没导完时，新来信已经可以消费。
        mirror.ingest([message(7, time=LATER)])
        assert mirror.progress() == (3, False)
    with closing(Mirror(path)) as mirror:
        mirror.finish_import()
        # 晚到的历史仍然是历史。
        mirror.ingest([message(3, shard="c"), message(2, chat="other", time=LATER)])
        assert mirror.progress() == (5, True)
        assert [(row["chat"], row["text"]) for row in mirror.pending()] == [
            ("room", message(7)["text"]),
            ("other", message(2)["text"]),
        ]


def test_search_and_chats(tmp_path: Path) -> None:
    with closing(Mirror(tmp_path / "mirror.sqlite3")) as mirror:
        mirror.ingest(
            [
                {"kind": "contact", "chat": "room", "name": "同事"},
                message(1),
                message(4, text="改到三点", mine=True),
                message(2, chat="other", text="另一场文献讨论会"),
                message(3, chat="other", server_id="2", revoke=True, text="撤回了一条消息"),
                {"kind": "contact", "chat": "room", "name": "张工"},
            ]
        )
        assert [row["chat"] for row in mirror.search("文献讨论会")] == ["other", "room"]
        assert [row["sender_name"] for row in mirror.search("三点")] == ["我"]
        assert [row["text"] for row in mirror.search('的"文献', chat="room")] == [
            message(1)["text"]
        ]
        assert not mirror.search("文献讨论会", chat="missing") and not mirror.search("会 OR *")
        assert [(row["name"], row["text"], row["revoked"]) for row in mirror.chats()] == [
            ("张工", "改到三点", 0),
            ("other", "另一场文献讨论会", 1),
        ]
        assert [row["text"] for row in mirror.recent("room")] == [message(1)["text"], "改到三点"]
        assert [row["revoked"] for row in mirror.recent("other")] == [1]


def test_atomic_resume(tmp_path: Path) -> None:
    path = tmp_path / "remote.sqlite3"
    local = Mirror(tmp_path / "local.sqlite3", searchable=False)
    with closing(local), closing(Mirror(path)) as remote:
        local.ingest(
            [
                message(1),
                {"kind": "contact", "chat": "room", "name": "同事"},
                message(2, time=LATER),
                message(2, time=LATER, text="撤回", revoke=True),
                message(3, time=LATER, mine=True),
            ]
        )
        first = local.batch(0, 3)
        with pytest.raises(ValueError):
            remote.receive(first[::2])
        assert remote.cursor() == 0 and not remote.search("文献讨论会")
        remote.receive(first)
        remote.receive(first)
        assert remote.cursor() == 3
        remote.receive(local.batch(remote.cursor(), 100))
        assert local.batch(0, 100) == remote.batch(0, 100)
        assert [row["seq"] for row in remote.pending()] == [3, 4, 5]
        with remote.db:
            remote.handled(3)
    with closing(Mirror(path)) as remote:
        revoke, echo = remote.pending()
        assert remote.find(revoke["seq"])["name"] == "同事" and revoke["revoke"]
        assert echo["mine"]
        remote.handled(5)
        assert remote.pending() == []


def test_tier_defaults(tmp_path: Path) -> None:
    with closing(Mirror(tmp_path / "mirror.sqlite3")) as mirror:
        tiers = {
            "wxid_a"       : "all",
            "12@openim"    : "all",
            "team@chatroom": "mention",
            "gh_news"      : "mute",
            "weixin"       : "mute",
            "filehelper"   : "mute",
            "@placeholder" : "mute",
        }
        assert {chat: mirror.tier(chat) for chat in tiers} == tiers
