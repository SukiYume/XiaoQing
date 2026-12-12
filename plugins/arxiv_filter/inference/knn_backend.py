#!/usr/bin/env python
"""
k-NN 兴趣模型推理后端。

原理：加载训练时保存的正样本 embedding 库（pos_embeddings.npy），
对每篇新论文计算它与库中最相似 k 篇论文的平均余弦相似度，
减去与最相似若干负样本的惩罚，得到最终推荐得分。

不依赖任何聚类，彻底消除 FRB/WD/Pulsar 分布失衡问题：
每篇历史正样本都直接参与相似度计算，稀有话题同样被覆盖。
"""

import json
import logging
from pathlib import Path
from typing import Any, cast

import numpy as np
import pandas as pd

from core.shared.log import LogEvent

from .shared import (
    InferenceParams,
    encode_normalized,
    knn_scores,
    load_sentence_encoder,
    paper_texts_for_mode,
    run_cached_embedding_model,
)

log = logging.getLogger(__name__)


def _load_embedding_matrix(path: Path, *, expected_dim: int, name: str) -> np.ndarray:
    """加载并验证可信模型目录中的二维有限浮点 embedding。"""

    matrix = np.load(path, allow_pickle=False)
    if matrix.ndim != 2 or matrix.shape[0] == 0 or matrix.shape[1] != expected_dim:
        raise ValueError(
            f"{name} must have shape (n, {expected_dim}) with at least one row; got {matrix.shape}"
        )
    if not np.issubdtype(matrix.dtype, np.number) or not np.isfinite(matrix).all():
        raise ValueError(f"{name} must contain only finite numeric values")
    return cast(np.ndarray, matrix.astype(np.float32, copy=False))


# =============================================================================
# 推理模型
# =============================================================================


class KNNInferenceModel:
    """
    加载已训练的 k-NN 兴趣模型并对新论文打分。

    文件布局（model_dir/）：
      pos_embeddings.npy    — 全部正样本 embedding，(n_pos, D) float32
      neg_embeddings.npy    — 负样本子集 embedding，(n_neg, D) float32（可选）
      meta.json             — encoder_name / embed_dim / k / neg_k / neg_weight / columns
      training_config.json  — 与推理层约定的元数据（推理阈值取自其中的 optimal_threshold）
    """

    def __init__(self, model_dir: str, batch_size: int = 256, max_len: int | None = None):
        directory       = Path(model_dir)
        self.batch_size = batch_size

        # ── 加载元数据 ──────────────────────────────────────────────────
        meta                         = json.loads((directory / "meta.json").read_text("utf-8"))
        self.embed_dim: int          = meta["embed_dim"]
        self.k: int                  = meta["k"]
        self.neg_k: int              = meta["neg_k"]
        self.neg_weight: float       = meta["neg_weight"]
        self.columns: dict[str, Any] = meta["columns"]

        # ── 加载 embedding 库 ───────────────────────────────────────────
        self.pos_embeddings = _load_embedding_matrix(
            directory / "pos_embeddings.npy", expected_dim=self.embed_dim, name="pos_embeddings"
        )
        rows, dim = self.pos_embeddings.shape
        log.info(LogEvent("embeddings.loaded", kind="pos", rows=rows, dim=dim))

        neg_path = directory / "neg_embeddings.npy"
        if neg_path.exists():
            self.neg_embeddings: np.ndarray | None = _load_embedding_matrix(
                neg_path, expected_dim=self.embed_dim, name="neg_embeddings"
            )
            rows, dim = self.neg_embeddings.shape
            log.info(LogEvent("embeddings.loaded", kind="neg", rows=rows, dim=dim))
        else:
            self.neg_embeddings = None
            log.info(LogEvent("embeddings.neg_missing"))

        # ── 加载编码器 ──────────────────────────────────────────────────
        self.encoder = load_sentence_encoder(meta["encoder_name"], max_len)

    # ------------------------------------------------------------------
    # Encoding
    # ------------------------------------------------------------------

    def encode(self, texts: list[str]) -> np.ndarray:
        embeddings = encode_normalized(self.encoder, texts, self.batch_size)
        return cast(np.ndarray, embeddings.astype(np.float32))

    # ------------------------------------------------------------------
    # 得分计算
    # ------------------------------------------------------------------

    def _score(self, query_emb: np.ndarray) -> np.ndarray:
        """
        query_emb: (n, D) normalized → scores: (n,) float32

        score_i = mean(top_k_pos_sims_i) - neg_weight * mean(top_k_neg_sims_i)
        """
        return knn_scores(
            query_emb,
            self.pos_embeddings,
            self.neg_embeddings,
            k          = self.k,
            neg_k      = self.neg_k,
            neg_weight = self.neg_weight,
        )

    # ------------------------------------------------------------------
    # 对外接口
    # ------------------------------------------------------------------

    def predict_proba(self, df: pd.DataFrame, input_mode: str = "title_abstract") -> np.ndarray:
        """返回每篇论文的推荐得分 (1-d float32 array)。"""
        return self._score(self.encode(paper_texts_for_mode(df, self.columns, input_mode)))


# =============================================================================
# 统一入口（被 runner.py 调用）
# =============================================================================


def run_knn_inference(params: InferenceParams, data: pd.DataFrame) -> tuple[list[float], list[int]]:
    """被 runner.py 调用，返回 (probs, preds)。"""

    return run_cached_embedding_model(params, data, KNNInferenceModel)
