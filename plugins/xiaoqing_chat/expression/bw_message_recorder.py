"""按会话推进表达学习水位，把水位之后的新发言交给表达和黑话两个学习器。

每记下一条群友的新发言就看一次：水位之后群友的新发言攒够了，就取这一段作一批来学，学完把水位
推到这一批的末尾。持久化水位是“已经学过的发言到哪一刻为止”，跨重启保存。同一会话同时只有一个
学习任务，由后台任务的单飞登记保证。
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import replace
from typing import Any

from core.shared.log import LogEvent

from ..config.config import PersonalityConfig
from ..constants import (
    EXPRESSION_LEARN_MIN_INTERVAL,
    EXPRESSION_LEARN_MIN_MESSAGES,
    MESSAGE_CLOCK_LEAD_SECONDS,
)
from ..llm.gateway import LLMCallConfig
from ..memory.memory import MemoryStore, StoredMessage
from ..message_parts import build_text_message_parts, render_stored_message
from ..store_base import StoreBase
from .bw_expression_learner import learn_from_messages, upsert_learned
from .bw_expression_store import ExpressionStore
from .bw_jargon_miner import mine_jargon
from .bw_jargon_store import JargonStore

log = logging.getLogger(__name__)


class MessageRecorder(StoreBase):
    """保存各会话的抽取水位。"""

    def __init__(self) -> None:
        super().__init__()
        self._times: dict[str, float] | None = None

    def _drop_cache(self) -> None:
        self._times = None

    def _last_times(self) -> dict[str, float]:
        if self._times is None:
            saved = self._load_json_from_path_parts(
                "bw_learner", "message_recorder.json", default={}
            )
            self._times = saved.get("last_extraction_time", {})
        return self._times

    def _save(self) -> None:
        self._write_json_parts(
            "bw_learner", "message_recorder.json", data={"last_extraction_time": self._last_times()}
        )

    def get_last_time(self, chat_id: str) -> float:
        return self._last_times().get(chat_id, 0.0)

    def set_last_time(self, chat_id: str, ts: float) -> None:
        self._last_times()[chat_id] = ts
        self._save()

    def clear(self, chat_id: str) -> None:
        """删除一个会话的抽取水位。"""

        self._last_times().pop(chat_id, None)
        self._save()


# 一批最多学这么多条消息：窗口更长时只学最近的这些。
_WINDOW_MESSAGES = 60


async def _learning_window(
    *, chat_id: str, before_ts: float, memory_store: MemoryStore, recorder: MessageRecorder
) -> list[StoredMessage] | None:
    """水位到 ``before_ts``（不含这一刻）之间的聊天消息；离上一批太近或群友的新发言不够时返回 None。

    只取群友的话和她在聊天里的回复：命令、交给办事的请求和其它插件的输出不学。
    """

    last_ts = recorder.get_last_time(chat_id)
    if last_ts > time.time() + MESSAGE_CLOCK_LEAD_SECONDS:
        # 水位是消息时间，正常最多比本机时钟快这么多；再往后只能是系统墙钟被回拨过，
        # 不能让它一直封着这个会话：回到零水位重新取快照。
        last_ts = 0.0
        recorder.set_last_time(chat_id, last_ts)
    if before_ts - last_ts < EXPRESSION_LEARN_MIN_INTERVAL:
        return None
    window = []
    for message in await memory_store.get_async(chat_id):
        if not last_ts <= message.ts < before_ts or message.source_plugin not in (
            "",
            "xiaoqing_chat",
        ):
            continue
        plain = " ".join(str(part["text"]) for part in message.parts if part["kind"] == "text")
        plain = re.sub(r"\[(?:图片|表情包)[：:][^\]]*\]", "", plain).strip()
        if plain and not plain.startswith("/"):
            window.append(replace(message, parts=build_text_message_parts(plain)))
    if sum(message.role == "user" for message in window) < EXPRESSION_LEARN_MIN_MESSAGES:
        return None
    return window[-_WINDOW_MESSAGES:]


async def extract_and_learn(
    *,
    secrets: dict[str, Any],
    bot_name: str,
    chat_id: str,
    before_ts: float,
    memory_store: MemoryStore,
    expr_store: ExpressionStore,
    jargon_store: JargonStore,
    recorder: MessageRecorder,
    personality: PersonalityConfig,
    max_store: int,
    llm: LLMCallConfig,
) -> None:
    """取一批还没学过的发言，把表达、黑话和水位作为同轮结果推进。

    ``before_ts`` 是刚记下的那条发言的时刻：它自己留给下一批，到那时它交没交给办事已经有了结果。
    """

    generation = recorder.generation(chat_id)
    window     = await _learning_window(
        chat_id=chat_id, before_ts=before_ts, memory_store=memory_store, recorder=recorder
    )
    if window is None:
        return

    def step(name: str, **fields: Any) -> None:
        log.info(LogEvent(name, chat_id=chat_id, **fields))

    t0 = time.monotonic()
    step("bw.learn.extract.start", window_count=len(window))
    learned = await learn_from_messages(
        secrets=secrets, messages=window, llm=llm, bot_name=bot_name
    )
    changed = await upsert_learned(
        store               = expr_store,
        chat_id             = chat_id,
        learned             = learned,
        said                = [render_stored_message(m) for m in window if m.role == "user"],
        max_store           = max_store,
        secrets             = secrets,
        bot_name            = bot_name,
        personality         = personality,
        llm                 = llm,
        expected_generation = generation,
    )
    step("bw.learn.upsert.done", learned_count=len(learned), changed_count=changed)

    changed += await mine_jargon(
        secrets             = secrets,
        store               = jargon_store,
        chat_id             = chat_id,
        messages            = window,
        llm                 = llm,
        bot_name            = bot_name,
        expected_generation = generation,
    )
    with recorder.generation_guard(chat_id, generation) as current:
        if not current:
            return
        recorder.set_last_time(chat_id, before_ts)
    step("bw.learn.done", total=changed, elapsed_s=round(time.monotonic() - t0, 3))
