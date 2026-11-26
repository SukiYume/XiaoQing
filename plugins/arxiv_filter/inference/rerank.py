"""按一本账（一个人或一个群）自己的论文反馈，对当天筛出的论文做近邻重排。

主分类器只有一个；每本账各排各的，排法只看这本账自己的反馈：每篇论文的分数加上它和标为相关的
最近一篇的相似度，减去和标为不相关的最近一篇的相似度。句向量用 ``model.knn_path`` 指向的 k-NN
兴趣模型的编码器（和推理共用一份模型缓存）。当天的候选只有标题，反馈也按标题编码，两边一致。
"""

from typing import Any

import numpy as np

from .knn_backend import _MODEL_CACHE, KNNInferenceModel
from .shared import cached_embedding_model, clean_paper_text, resolve_params, topk_mean_similarity

# 相关的加分、不相关的减分；同一篇和两边都相近时两项相抵。
VERDICT_SIGNS = {"relevant": 1.0, "irrelevant": -1.0}


def _titles(items: list[dict[str, Any]]) -> list[str]:
    return [f"Title: {clean_paper_text(item['title'])}" for item in items]


def rerank(
    candidates: list[dict[str, Any]], feedback: list[dict[str, Any]], knn_path: str
) -> list[dict[str, Any]]:
    """按反馈重排候选，返回重排后的候选。

    ``candidates`` 是当天的论文 ``{"arxiv_id", "title", "score"}``；``feedback`` 是这本账的反馈
    ``{"title", "verdict"}``，``verdict`` 是 ``relevant`` 或 ``irrelevant``。分数相同时保持原顺序。
    """

    model   = cached_embedding_model(resolve_params(knn_path), _MODEL_CACHE, KNNInferenceModel)
    query   = model.encode(_titles(candidates))
    adjusts = np.zeros(len(candidates))
    for verdict, sign in VERDICT_SIGNS.items():
        marked = [item for item in feedback if item["verdict"] == verdict]
        if marked:
            adjusts += sign * topk_mean_similarity(query, model.encode(_titles(marked)), 1)
    scores = [paper["score"] + adjust for paper, adjust in zip(candidates, adjusts, strict=True)]
    order = sorted(range(len(candidates)), key=lambda index: -scores[index])
    return [candidates[index] for index in order]
