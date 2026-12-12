#!/usr/bin/env python
"""
多兴趣 (sentence-transformers) 模型推理后端。

输入：InferenceParams + DataFrame (含 Title 列，可选 Abstract 列)
输出：(probs: list[float], preds: list[int])
"""

from dataclasses import dataclass
from pathlib import Path
from typing import cast

import joblib
import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression

from ..numerics import build_interest_features, interest_feature_names
from .shared import (
    InferenceParams,
    encode_normalized,
    load_sentence_encoder,
    paper_texts_for_mode,
    run_cached_embedding_model,
)

# =============================================================================
# Artifacts
# =============================================================================


@dataclass(frozen=True, slots=True)
class ModelArtifacts:
    """``artifacts.joblib`` 的内容；训练脚本用同一个类写出，推理从这里读回。

    ``threshold``、``threshold_beta`` 和 ``cluster_*`` 只供训练报告使用，推理阈值来自
    ``training_config.json`` 的 ``optimal_threshold``。
    """

    encoder_name    : str
    n_interests     : int
    embedding_dim   : int
    interest_centers: np.ndarray
    pos_centroid    : np.ndarray
    neg_centroid    : np.ndarray | None
    classifier      : LogisticRegression
    threshold       : float
    threshold_beta  : float
    cluster_keywords: list[str]
    cluster_sizes   : list[int]
    cluster_examples: list[list[str]]
    feature_names   : list[str]
    columns         : dict[str, str | None]


# =============================================================================
# 推理模型
# =============================================================================


class MultiInterestInferenceModel:
    def __init__(self, model_dir: str, batch_size: int = 256, max_len: int | None = None):
        self.batch_size = batch_size
        self.artifacts  = ModelArtifacts(**joblib.load(Path(model_dir) / "artifacts.joblib"))
        if self.artifacts.feature_names != interest_feature_names(self.artifacts.n_interests):
            # 列数相同、顺序不同时分类器照样给分，只能在这里看出来。
            raise ValueError("feature_names do not match the multi-interest feature layout")
        self.encoder = load_sentence_encoder(self.artifacts.encoder_name, max_len)

    def predict_proba(self, df: pd.DataFrame, input_mode: str = "title_abstract") -> np.ndarray:
        """返回每篇论文的正类概率 (1-d array)。"""
        artifacts              = self.artifacts
        texts                  = paper_texts_for_mode(df, artifacts.columns, input_mode)
        embeddings: np.ndarray = encode_normalized(self.encoder, texts, self.batch_size)
        features, _, _ = build_interest_features(
            embeddings.astype(np.float32),
            artifacts.interest_centers,
            artifacts.pos_centroid,
            artifacts.neg_centroid,
        )
        # sklearn 的运行时返回是 ndarray，但其泛型在当前 stubs 中退化为 Any。
        return cast(np.ndarray, artifacts.classifier.predict_proba(features)[:, 1])


# =============================================================================
# 统一入口
# =============================================================================


def run_multi_interest_inference(
    params: InferenceParams, data: pd.DataFrame
) -> tuple[list[float], list[int]]:
    """被 runner.py 调用，返回 (probs, preds)。"""

    return run_cached_embedding_model(params, data, MultiInterestInferenceModel)
