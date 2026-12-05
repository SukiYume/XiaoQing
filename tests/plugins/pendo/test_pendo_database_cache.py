"""Pendo 数据库缓存行为：LRU 淘汰、更新后失效、并发读写不回写旧快照。"""

from threading import Event, Thread

import pytest

from tests.helpers.sqlite_test_support import trace_sql_statements


def test_least_recently_read_item_is_queried_again_after_eviction(db):
    db.CACHE_MAX_SIZE = 3
    ids = [db.insert_item({"type": "note", "owner_id": "u", "title": f"笔记{i}"}) for i in range(4)]
    for index in (0, 1, 2, 0, 3):
        assert db.get_item(ids[index]).title == f"笔记{index}"
    with trace_sql_statements(db.get_connection()) as queries:
        assert db.get_item(ids[0]).title == "笔记0"
        assert db.get_item(ids[1]).title == "笔记1"
    assert len(queries) == 1 and ids[1] in queries[0]


def test_update_without_owner_id_invalidates_user_list_cache(db):
    item_id = db.insert_item(
        {
            "title"   : "原始标题",
            "owner_id": "user1",
            "type"    : "note",
        }
    )
    assert db.get_items("user1", {"type": "note"}, 100)[0].title == "原始标题"

    db.update_item(item_id, {"title": "新标题"})

    items = db.get_items("user1", {"type": "note"}, 100)
    assert len(items) == 1
    assert items[0].title == "新标题"


@pytest.mark.parametrize("kind", ["item", "items", "settings"])
def test_cache_rejects_concurrent_old_snapshot(db, monkeypatch, kind):
    iid = db.insert_item({"owner_id": "u", "type": "note", "title": "before"})
    if kind == "settings":
        db.update_user_settings("u", {"timezone": "Asia/Shanghai"})

        def read():
            return db.get_user_settings("u")

        def write():
            return db.update_user_settings("u", {"timezone": "America/Los_Angeles"})

        def value(row):
            return row["timezone"]
    elif kind == "items":

        def read():
            return db.get_items("u")

        def write():
            return db.update_item(iid, {"title": "after"}, "u")

        def value(rows):
            return rows[0].title
    else:

        def read():
            return db.get_item(iid, "u")

        def write():
            return db.update_item(iid, {"title": "after"}, "u")

        def value(row):
            return row.title

    db.cache_clear()
    fetched, release = (Event(), Event())
    original = db._cache_set

    def delayed(key, data):
        from threading import current_thread

        if key.startswith(kind + "|") and current_thread().name == "old-reader":
            fetched.set()
            assert release.wait(5)
        original(key, data)

    monkeypatch.setattr(db, "_cache_set", delayed)
    thread = Thread(target=read, name="old-reader")
    thread.start()
    try:
        assert fetched.wait(5)
        write()
    finally:
        release.set()
        thread.join(5)
    assert value(read()) == ("America/Los_Angeles" if kind == "settings" else "after")


def test_event_collection_reads_fresh_child_projection(db):
    cid = db.create_event_collection(
        {"owner_id": "u", "kind": "multi_node", "title": "before"},
        children=[("child", {"title": "child", "start_time": "2030-01-01T10:00:00+00:00"})],
    )
    before = db.get_event_collection(cid, "u")
    db.update_item("child", {"start_time": "2030-02-01T10:00:00+00:00"}, "u")
    after = db.get_event_collection(cid, "u")
    assert after["version"] > before["version"]
    assert after["start_time"] == "2030-02-01T10:00:00+00:00"
