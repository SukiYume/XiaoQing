#!/usr/bin/env python
"""
推理统一入口。

职责：
- 根据 model_type 自动分发到 transformers / multi_interest / knn 后端
- 把结果整理成论文列表，供插件 main.py 和命令行入口 ``python -m plugins.arxiv_filter.inference`` 使用
"""

import logging
from typing import Any

import pandas as pd

from core.shared.log import LogEvent

from ..arxiv_today import get_today_arxiv
from .shared import InferenceParams, resolve_params, run_cached_embedding_model

log = logging.getLogger(__name__)


# =============================================================================
# 分发推理
# =============================================================================


def _dispatch_inference(
    params: InferenceParams, data: pd.DataFrame
) -> tuple[list[float], list[int]]:
    """根据 params.model_type 调用对应的后端。"""
    log.info(
        LogEvent(
            "inference.params",
            model_type = params.model_type,
            input_kind = params.input_mode,
            threshold  = round(params.threshold, 4),
            batch_size = params.batch_size,
        )
    )

    if params.model_type == "knn":
        from .knn_backend import KNNInferenceModel

        return run_cached_embedding_model(params, data, KNNInferenceModel)
    if params.model_type == "multi_interest":
        from .multi_interest_backend import MultiInterestInferenceModel

        return run_cached_embedding_model(params, data, MultiInterestInferenceModel)

    import torch

    from .transformers_backend import run_transformers_inference

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    return run_transformers_inference(params, data, device)


# =============================================================================
# 高层 API
# =============================================================================


def run_inference_for_dataframe(
    data: pd.DataFrame,
    model_path: str | None  = None,
    threshold: float | None = None,
    batch_size: int | None  = None,
    max_len: int | None     = None,
) -> tuple[pd.DataFrame, float]:
    """对给定的 DataFrame 执行推理，返回 (带 Probability/Prediction 列的 df, threshold)。"""
    params = resolve_params(model_path, threshold, batch_size, max_len)
    probs, preds = _dispatch_inference(params, data)

    output                = data.copy()
    output["Probability"] = probs
    output["Prediction"]  = preds
    return output, params.threshold


def run_single_paper_inference(
    title: str,
    abstract: str,
    model_path: str | None  = None,
    threshold: float | None = None,
    batch_size: int | None  = None,
    max_len: int | None     = None,
) -> tuple[list[float], list[int], InferenceParams]:
    """对单篇论文执行推理，返回 (probs, preds, params)。"""
    params = resolve_params(model_path, threshold, batch_size, max_len)
    sample = pd.DataFrame([{"Title": title, "Abstract": abstract}])
    probs, preds = _dispatch_inference(params, sample)
    return probs, preds, params


def positive_papers(scored: pd.DataFrame) -> list[dict[str, Any]]:
    """判为正例的论文 ``{"arxiv_id", "title", "score"}``，顺序同列表，分数保留四位小数。"""

    positives = scored.loc[scored["Prediction"] == 1]
    return [
        {"arxiv_id": arxiv_id, "title": title, "score": round(score, 4)}
        for arxiv_id, title, score in zip(
            positives["arXiv ID"], positives["Title"], positives["Probability"], strict=True
        )
    ]


def todays_positive_papers() -> list[dict[str, Any]] | None:
    """筛出今天列表里感兴趣的论文；列表里一篇论文都没有时返回 None。"""

    data = get_today_arxiv()
    if data.empty:
        return None
    scored, _ = run_inference_for_dataframe(data)
    return positive_papers(scored)
