"""聊天侧接统一记忆：推送队列不丢不重、失败后重推、重置后换代、旧数据只导入一次、记忆不在时当空。"""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

import pytest

from plugins.xiaoqing_chat.memory import client as memory_client
from plugins.xiaoqing_chat.memory.person_profile import clear_profiles_and_memory
from plugins.xiaoqing_chat.runtime_state import ChatRuntimeState
from tests.helpers.xiaoqing_chat_memory_test_support import MemoryHarness


class FlakyMemory:
    """转发给真的记忆服务；``down`` 为真时像插件不在一样抛错。"""

    def __init__(self, inner: Any) -> None:
        self.inner                       = inner
        self.down                        = False
        self.calls: list[dict[str, Any]] = []

    async def record(self, payload: dict[str, Any]) -> Any:
        self.calls.append(payload)
        if self.down:
            raise RuntimeError("memory plugin unavailable")
        return await self.inner.record(payload)


def _setup(tmp_path, chat_id: str = "g1"):
    state = ChatRuntimeState()
    state.memory_store.bind_data_dir(tmp_path)
    harness = MemoryHarness(tmp_path)
    flaky   = FlakyMemory(harness.service(chat_id))
    context = SimpleNamespace(data_dir=tmp_path, capabilities=SimpleNamespace(memory=flaky))
    return state, harness, flaky, context


def _say(state, chat_id: str, text: str, local_id: str, *, bot: bool = False) -> None:
    state.memory_store.append(
        chat_id,
        role          = "assistant" if bot else "user",
        name          = "小青" if bot else "阿梨",
        user_id       = None if bot else 7,
        content       = text,
        local_id      = local_id,
        ts            = time.time(),
        source_plugin = "xiaoqing_chat" if bot else "",
    )


@pytest.mark.asyncio
async def test_outbox_pushes_each_message_once_and_retries_after_failure(tmp_path) -> None:
    state, harness, flaky, context = _setup(tmp_path)
    _say(state, "g1", "在吗", "m1")
    _say(state, "g1", "在的", "m2", bot=True)
    await memory_client.push_pending(context, state, "g1", bot_name="小青")
    assert [event.text for event in harness.store.events.events("g1")] == ["在吗", "在的"]
    assert harness.store.events.events("g1")[1].origin == "self"

    assert await memory_client.push_pending(context, state, "g1", bot_name="小青") is None
    flaky.down = True
    _say(state, "g1", "今天好冷", "m3")
    assert await memory_client.push_pending(context, state, "g1", bot_name="小青") is None
    flaky.down = False
    _say(state, "g1", "多穿点", "m4", bot=True)
    await memory_client.push_pending(context, state, "g1", bot_name="小青")
    texts = [event.text for event in harness.store.events.events("g1")]
    assert texts == ["在吗", "在的", "今天好冷", "多穿点"], "失败的那条补推上了，没有重复"
    assert len(flaky.calls[-1]["events"]) == 2


@pytest.mark.asyncio
async def test_reset_starts_a_new_generation_and_pushes_again(tmp_path) -> None:
    """重置：记忆插件清掉这个范围（Core 的忘掉一个范围），聊天侧换代际、丢掉推过的键，同一个本地编号照常再推。"""

    state, harness, _flaky, context = _setup(tmp_path, "u7")
    context.capabilities.memory = harness.service("u7")
    _say(state, "u7", "我叫阿梨", "m1")
    await memory_client.push_pending(context, state, "u7", bot_name="小青")
    assert len(harness.store.events.events("u7")) == 1
    clear_profiles_and_memory(tmp_path, "u7", None)
    state.memory_store.clear("u7")
    harness.store.forget_scope("u7")
    await memory_client.forget_pushed(tmp_path, "u7")
    assert harness.store.events.events("u7") == []
    _say(state, "u7", "我叫阿梨", "m1")
    await memory_client.push_pending(context, state, "u7", bot_name="小青")
    assert [event.text for event in harness.store.events.events("u7")] == ["我叫阿梨"], (
        "重置后同一个本地编号换了代际，照常写入"
    )


@pytest.mark.asyncio
async def test_recall_without_memory_is_empty() -> None:
    result = await memory_client.recall(
        SimpleNamespace(capabilities=SimpleNamespace()), purpose="reply", chat_id="g1"
    )
    assert result is memory_client.EMPTY_RECALL and not result.available
