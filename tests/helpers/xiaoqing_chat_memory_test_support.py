"""给聊天测试接上一个真的统一记忆：临时目录里的 xiaoqing_memory，和 Core 一样写入调用方与范围。"""

from __future__ import annotations

from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from core.runtime.context import bind_scoped_service
from plugins.xiaoqing_memory import main as memory_main
from plugins.xiaoqing_memory.store import MemoryStore
from tests.helpers.plugin_manager_test_support import shipped_manifest
from tests.helpers.settings_snapshot import plugin_test_context

MEMORY_METHODS = tuple(item.callback for item in shipped_manifest("xiaoqing_memory").services)


class MemoryHarness:
    def __init__(self, root: Path) -> None:
        self.context = plugin_test_context(
            root,
            "xiaoqing_memory",
            data_dir = root / "xiaoqing_memory",
            config   = {"bot_name": "小青", "plugins": {"xiaoqing_memory": {"enabled": True}}},
        )

    @property
    def store(self) -> MemoryStore:
        return memory_main.get_runtime(self.context).store

    def service(self, scope: str, caller: str = "xiaoqing_chat") -> SimpleNamespace:
        identity = {
            "caller"         : caller,
            "principal_kind" : "user" if scope else "system",
            "principal_scope": scope,
        }
        calls = {
            name: bind_scoped_service(
                partial(getattr(memory_main, name), context=self.context), identity
            )
            for name in MEMORY_METHODS
        }
        return SimpleNamespace(**calls)


def chat_context(harness: MemoryHarness, data_dir: Path, scope: str, **extra: Any) -> Any:
    """只带统一记忆能力的聊天上下文（投递后抽取、主动开口等后台路径用）。"""

    return SimpleNamespace(
        data_dir=data_dir, capabilities=SimpleNamespace(memory=harness.service(scope)), **extra
    )


def put_history(state: Any, chat_id: str, messages: list[Any]) -> list[Any]:
    """把消息放进聊天的近期历史（推送给统一记忆的就是这份），返回刚放进去的那几条。"""

    for message in messages:
        state.memory_store.append(
            chat_id,
            role          = message.role,
            name          = message.name,
            user_id       = message.user_id,
            content       = message.content,
            ts            = message.ts,
            source_plugin = message.source_plugin,
        )
    return state.memory_store.get(chat_id)[-len(messages) :] if messages else []


async def self_texts(harness: MemoryHarness, scope: str) -> list[str]:
    """从统一记忆签发给当前会话的服务读取自述。"""
    result = await harness.service(scope).recall({"purpose": "self", "self_limit": 12})
    return [entry["text"] for entry in (*result["self_entries"], *result["stories"])]
