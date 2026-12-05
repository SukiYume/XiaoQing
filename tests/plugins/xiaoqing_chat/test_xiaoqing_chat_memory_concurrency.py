# 验证并发记忆更新保留各会话新增内容。
import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest

from core.atomic_store import AtomicJsonStore
from core.plugin_base import write_json as real_write_json
from plugins.xiaoqing_chat.memory.memory import MemoryStore
from plugins.xiaoqing_chat.runtime_state import ChatRuntimeState


@pytest.mark.parametrize(
    ("chats", "expected_loads"), [(["g1"], 1), (["g1", "g2"], 2), (["g1", "g1"], 1)]
)
@pytest.mark.asyncio
async def test_cold_memory_load_threading_and_singleflight(tmp_path, chats, expected_loads):
    store   = MemoryStore(tmp_path)
    loop    = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    lock    = threading.Lock()
    calls   = 0
    for chat in set(chats):
        (tmp_path / f"{chat}.json").write_text("[]", encoding="utf-8")

    read = AtomicJsonStore.read_shared

    def slow_read(store, default):
        nonlocal calls
        with lock:
            calls += 1
            if calls == expected_loads:
                loop.call_soon_threadsafe(started.set)
        assert release.wait(5)
        return read(store, default)

    # 屏障放在磁盘读取这条边界上：冷加载在读盘时被卡住，其他并发的加载请求必须等它。
    with patch.object(AtomicJsonStore, "read_shared", new=slow_read):
        tasks = [asyncio.create_task(store.get_async(chat)) for chat in chats]
        try:
            await asyncio.wait_for(started.wait(), 2)
            assert all(not task.done() for task in tasks)
        finally:
            release.set()
            results = await asyncio.wait_for(asyncio.gather(*tasks), 5)
    assert calls == expected_loads
    assert results == [[] for _ in chats]


@pytest.mark.asyncio
async def test_evicted_borrowed_lock_and_waiter_keep_identity():
    state = ChatRuntimeState()
    old   = state.get_lock("old")
    for index in range(ChatRuntimeState._MAX_TRACKED_CHATS):
        state.set_last_observe_ts(f"new-{index}", 100)
    state.cleanup_stale_chats()
    assert state.get_lock("old") is old
    await old.acquire()
    waiter = asyncio.create_task(old.acquire())
    await asyncio.sleep(0)
    old.release()
    state.cleanup_stale_chats()
    assert state.get_lock("old") is old
    await waiter
    old.release()


@pytest.mark.asyncio
async def test_memory_store_get_async_loads_via_to_thread(tmp_path):
    chat_id = "threaded-load"
    store   = MemoryStore(tmp_path)
    store.persist(chat_id)
    (tmp_path / f"{chat_id}.json").write_text(
        '[{"role":"user","name":"Tester","parts":[{"kind":"text","text":"hello"}],"ts":1.0}]',
        encoding="utf-8",
    )
    read_threads: list[int] = []

    read = AtomicJsonStore.read_shared

    def recording_read(store, default):
        read_threads.append(threading.get_ident())
        return read(store, default)

    # 记下读盘发生在哪个线程：冷加载必须在工作线程里读，不能卡住事件循环所在的线程。
    with patch.object(AtomicJsonStore, "read_shared", new=recording_read):
        history = await store.get_async(chat_id)

    assert len(read_threads) == 1
    assert read_threads[0] != threading.get_ident()
    assert len(history) == 1
    assert history[0].content == "hello"


def _append(store: MemoryStore, chat_id: str, content: str) -> None:
    store.append(
        chat_id,
        role    = "user",
        name    = "Tester",
        user_id = 1,
        content = content,
    )


def test_reset_waits_for_old_snapshot_commit_then_removes_it(tmp_path, monkeypatch):
    store   = MemoryStore(tmp_path)
    chat_id = "g-reset-race"
    _append(store, chat_id, "old private history")
    writer_started      = threading.Event()
    allow_writer_commit = threading.Event()
    clear_started       = threading.Event()

    def blocking_write(path, payload):
        writer_started.set()
        assert allow_writer_commit.wait(timeout=5)
        real_write_json(path, payload)

    monkeypatch.setattr(
        "plugins.xiaoqing_chat.memory.memory.write_json",
        blocking_write,
    )

    def clear_memory():
        clear_started.set()
        store.clear(chat_id)

    with ThreadPoolExecutor(max_workers=2) as executor:
        persist_future = executor.submit(store.persist, chat_id)
        assert writer_started.wait(timeout=5)
        clear_future = executor.submit(clear_memory)
        assert clear_started.wait(timeout=5)
        assert not clear_future.done()
        allow_writer_commit.set()
        persist_future.result(timeout=5)
        clear_future.result(timeout=5)

    path = tmp_path / f"{chat_id}.json"
    assert not path.exists() or path.read_text(encoding="utf-8").strip() == "[]"
    assert MemoryStore(tmp_path).get(chat_id) == []


def test_new_message_after_reset_starts_new_generation_without_old_history(tmp_path):
    store   = MemoryStore(tmp_path)
    chat_id = "g-reset-new-message"
    _append(store, chat_id, "old history")
    store.persist(chat_id)

    store.clear(chat_id)
    store.clear(chat_id)
    store.persist(chat_id)
    assert MemoryStore(tmp_path).get(chat_id) == []

    _append(store, chat_id, "new history")
    store.persist(chat_id)

    reloaded = MemoryStore(tmp_path).get(chat_id)
    assert [message.content for message in reloaded] == ["new history"]
