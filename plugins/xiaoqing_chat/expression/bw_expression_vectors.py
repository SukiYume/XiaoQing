"""群友说法的语义向量：向向量路由要向量，压成短字符串存进说法记录，取用时和对方那句话比相似度。

学习器给审核通过的说法各算一条向量存下来，之后每轮只算对方那句话的一条。向量取 ``_DIMENSIONS`` 维，
每个分量存成一个字节，一句说法约 0.7 KB。存下的向量只能和同一个模型算出的向量比。
"""

from __future__ import annotations

import asyncio
import base64
import logging
import math
import operator
import struct
from collections.abc import Mapping, Sequence
from typing import Any

from core.sdk.ai import AIError, AIRequestError
from core.shared.log import LogEvent

from ..llm.gateway import ai_disabled

log = logging.getLogger(__name__)

EMBEDDING_ROUTE = "embedding"
# 让接口把向量降到的维数。在 215 个真实群聊时刻上比过：512 维挑出的说法和 1536 维一样贴合，
# 256 维明显变差；分量存成一个字节不影响挑选。
_DIMENSIONS = 512


async def embed_texts(
    secrets: Mapping[str, Any], texts: Sequence[str], *, wait_seconds: float | None = None
) -> list[list[float]] | None:
    """几段文字各自的单位向量，顺序与 ``texts`` 相同；拿不到时返回 ``None``，调用方退回不用向量的做法。

    ``wait_seconds`` 是最多等多久，不给时只受向量路由自己的超时约束。AI 能力不可用时直接返回；
    没配向量路由、等不到或请求失败时记一条日志。
    """

    if ai_disabled(secrets):
        return None
    try:
        async with asyncio.timeout(wait_seconds):
            vectors = await secrets["_ai"].embed(EMBEDDING_ROUTE, texts, dimensions=_DIMENSIONS)
    except (AIError, TimeoutError) as exc:
        reason = exc.category if isinstance(exc, AIRequestError) else None
        log.info(
            LogEvent(
                "expression.embed.unavailable", texts=len(texts), error=exc, reason_code=reason
            )
        )
        return None
    units = []
    for vector in vectors:
        norm = math.hypot(*vector)
        units.append([value / norm for value in vector])
    return units


def pack_vector(vector: Sequence[float]) -> str:
    """单位向量压成存进说法记录的字符串：每个分量乘 127 取整成一个有符号字节，再转 base64。"""

    quantized = struct.pack(f"{len(vector)}b", *(round(value * 127) for value in vector))
    return base64.b64encode(quantized).decode("ascii")


def similarity(query: Sequence[float], packed: str) -> float:
    """单位向量 ``query`` 与一条存下的向量（``pack_vector`` 的结果）的余弦相似度；两边维数相同。"""

    quantized  = base64.b64decode(packed)
    stored     = struct.unpack(f"{len(quantized)}b", quantized)
    dot: float = sum(map(operator.mul, query, stored))
    return dot / 127
