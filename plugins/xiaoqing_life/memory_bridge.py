"""把她在网上的经历、睡前日记和自己查明白的事发布到统一记忆（xiaoqing_memory）。

每次定时检查时，把游标之后新增的条目用稳定 ID 写进 ``memory.record``（第一次运行时全量发布一次）。
统一记忆把它们记在 ``global``、来源记为网页文字（日记是整理产出），夜间整理时写进她的自我页；
来源链里有网页文字的内容不会交给有命令执行能力的 agent。聊天每轮取用网上生活仍走 ``life.turn_context``。

统一记忆不在、超时或出错时什么也不做，游标不前移，下次再发。
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from core.sdk.interfaces import PluginContextProtocol
from core.shared.log import LogEvent

from .config import LifeConfig
from .knowledge import VERIFIED
from .lifecycle import is_experience
from .stores import LifeStore
from .turn_context import diary_key
from .wind_down import JOURNAL_KEEP_DAYS

log = logging.getLogger(__name__)

CURSOR_KEY     = "memory_cursor"
_CHUNK         = 40
_TIMEOUT       = 5.0
_SOURCE_LABELS = {"bili": "B站", "zhihu": "知乎", "weibo": "微博", "wiki": "维基", "baike": "百科"}


def _source_label(source: str) -> str:
    for key, label in _SOURCE_LABELS.items():
        if source.startswith(key):
            return label
    return ""


def episode_op(episode: dict[str, Any], cfg: LifeConfig) -> dict[str, Any] | None:
    title    = episode["title"].strip()
    reaction = episode["reaction"].strip()
    if not (title or reaction):
        return None
    where = _source_label(episode["source"])
    video = episode.get("video") or {}
    verb  = "看了"
    if video:
        # 真的看了视频时说清看完了还是只看了一部分，自我页里“看了那个视频”才不会说过头。
        watched  = sum(w["end"] - w["start"] for w in video["windows"])
        complete = watched >= float(video["duration"]) - 1 and video["complete"]
        verb     = "看完了" if complete else "看了一部分"
    text = f"在{where}{verb}「{title}」" if where else f"{verb}「{title}」"
    if reaction:
        text += f"：{reaction}"
    if felt := episode.get("resonance"):
        text += f"；有一刻让她{felt['emotion']}：{felt['why']}"
    return {
        "op"         : "add",
        "kind"       : "episode",
        "key"        : episode["id"],
        "text"       : text[:120],
        "observed_at": episode["at"],
        "keep_days"  : cfg.episode_keep_days,
        "data"       : {
            "title"  : title[:60],
            "feeling": episode["feeling"],
            "topics" : [topic[:16] for topic in episode["topics"]][:6],
            "thread" : episode["thread_id"],
        },
    }


def diary_op(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "op"         : "add",
        "kind"       : "self.diary",
        "key"        : diary_key(entry),
        "text"       : entry["text"][:300],
        "observed_at": entry["at"],
        "keep_days"  : JOURNAL_KEEP_DAYS,
        "data"       : {
            "day"     : entry["day"],
            "episodes": entry["episode_ids"][:8],
        },
    }


def learning_op(row: dict[str, Any], cfg: LifeConfig) -> dict[str, Any]:
    text, topic = row["text"], row["topic"]
    return {
        "op"         : "add",
        "kind"       : "world.learning",
        "key"        : row["id"],
        "text"       : (f"关于{topic}：{text}" if topic else text)[:160],
        "observed_at": row["created_at"],
        "keep_days"  : cfg.learning_keep_days,
        "data"       : {
            "topic"   : topic,
            "verified": row["confidence"] == VERIFIED,
            "sources" : row["sources"],
        },
    }


def pending_ops(store: LifeStore, cfg: LifeConfig, cursor: float) -> list[dict[str, Any]]:
    """游标之后的新条目。研究时读到的条目不单独发：她在查的事由日记那一句和查明白后的收获代表。"""

    episodes = (episode_op(e, cfg) for e in store.episodes if e["at"] > cursor and is_experience(e))
    return [
        *(op for op in episodes if op is not None),
        *(diary_op(j) for j in store.journal if j["kind"] == "diary" and j["at"] > cursor),
        *(learning_op(row, cfg) for row in store.learnings if row["created_at"] > cursor),
    ]


async def publish(
    context: PluginContextProtocol,
    store: LifeStore,
    cfg: LifeConfig,
    now: float,
    *,
    settled: bool,
) -> int:
    """发布游标之后的新条目；全部写成功才把游标移到 ``now``。返回发布的条数。

    ``settled`` 为假表示还有一次上网或睡前整理在跑：它稍后写下的经历、日记和查明白的事带的是它
    开始时的时间，可能不晚于现在，游标这时前移，这些条目就再也发不出去。所以这时只发已经写下的，
    游标不动；下一次照常再发一遍，记忆按稳定 ID 更新同一条。
    """

    service = context.capabilities.memory
    if service is None:
        return 0
    cursor = store.state.get(CURSOR_KEY, 0.0)
    ops    = pending_ops(store, cfg, cursor)
    for start in range(0, len(ops), _CHUNK):
        try:
            result = await asyncio.wait_for(
                service.record({"scope": "global", "ops": ops[start : start + _CHUNK]}),
                timeout=_TIMEOUT,
            )
        except Exception as exc:
            log.warning(LogEvent("memory_publish.skipped", error=exc))
            return 0
        if result is None or result.get("error") or result.get("rejected"):
            return 0
    if settled and ops and now > cursor:
        await store.mutate(lambda s: s.state.__setitem__(CURSOR_KEY, now))
    if ops:
        log.info(LogEvent("memory_publish", items=len(ops)))
    return len(ops)
