#!/usr/bin/env python
"""
推理模块公共配置与工具。

职责：
- 解析模型路径（显式参数 > ARXIV_MODEL_PATH > config.json 的 model.path）
- 加载 training_config.json
- 根据 model_type / input_mode 构建统一的 InferenceParams
- 训练和推理共用的文本拼接、句向量编码和 k-NN 打分
"""

import hashlib
import importlib
import json
import logging
import math
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from core.log import LogEvent

from ..utils import load_plugin_config

log = logging.getLogger(__name__)

_PLUGIN_DIR                 = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_CONTENT_HASH_LIMIT_BYTES   = 1024 * 1024
_NON_RUNTIME_ARTIFACT_NAMES = {"validation_scored.csv"}
_NON_RUNTIME_ARTIFACT_DIRS  = {"emb_cache", "__pycache__"}
_INPUT_MODES                = frozenset({"title_only", "title_abstract"})
_MODEL_TYPES                = frozenset({"transformers", "multi_interest", "knn"})


# =============================================================================
# 数据类
# =============================================================================


@dataclass(frozen=True, slots=True)
class InferenceParams:
    model_path          : str
    threshold           : float
    batch_size          : int
    max_len             : int
    input_mode          : str        = "title_abstract"  # "title_only" | "title_abstract"
    model_type          : str        = "transformers"  # "transformers" | "multi_interest" | "knn"
    artifact_fingerprint: str | None = None

    def __post_init__(self) -> None:
        """在进入任一推理后端前统一拦截非法运行参数。"""

        if not isinstance(self.model_path, str) or not self.model_path.strip():
            raise ValueError("model_path must be a non-empty string")
        if isinstance(self.threshold, bool) or not isinstance(self.threshold, (int, float)):
            raise TypeError("threshold must be a finite number")
        if not math.isfinite(float(self.threshold)):
            raise ValueError("threshold must be a finite number")
        for field_name in ("batch_size", "max_len"):
            value = getattr(self, field_name)
            if type(value) is not int or value <= 0:
                raise ValueError(f"{field_name} must be a positive integer")
        if self.input_mode not in _INPUT_MODES:
            raise ValueError("input_mode must be 'title_only' or 'title_abstract'")
        if self.model_type not in _MODEL_TYPES:
            raise ValueError("unsupported model_type")
        if self.artifact_fingerprint is not None and (
            not isinstance(self.artifact_fingerprint, str) or not self.artifact_fingerprint.strip()
        ):
            raise ValueError("artifact_fingerprint must be a non-empty string or null")


def clean_paper_text(value: object) -> str:
    """把论文文本转成单行、无首尾空白的字符串。"""
    if pd.isna(value):
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def build_paper_texts(
    dataframe: pd.DataFrame,
    title_column: str | None,
    abstract_column: str | None,
) -> list[str]:
    """按模型约定拼接标题和摘要；标题列是所有后端的必需输入。"""
    if title_column is None or title_column not in dataframe.columns:
        raise ValueError("Input data must contain a title column")
    titles = dataframe[title_column].fillna("").astype(str).tolist()
    if abstract_column is None or abstract_column not in dataframe.columns:
        return [f"Title: {clean_paper_text(title)}" for title in titles]

    abstracts = dataframe[abstract_column].fillna("").astype(str).tolist()
    # 摘要为空时不留行尾空格：训练和推理看到的是同一串字符。
    return [
        f"Title: {clean_paper_text(title)}\nAbstract: {clean_paper_text(abstract)}".strip()
        for title, abstract in zip(titles, abstracts, strict=True)
    ]


def paper_texts_for_mode(
    dataframe: pd.DataFrame, columns: Mapping[str, Any], input_mode: str
) -> list[str]:
    """按模型训练时记下的列名取标题（和摘要），拼成编码器的输入文本。"""

    if input_mode not in _INPUT_MODES:
        raise ValueError("unsupported input_mode")
    # 列名解析：优先用训练时记录的列名，fallback 到通用候选。
    title_col    = resolve_dataframe_column(dataframe, columns.get("title"), ("Title", "title"))
    abstract_col = None
    if input_mode != "title_only":
        abstract_col = resolve_dataframe_column(
            dataframe, columns.get("abstract"), ("Abstract", "abstract")
        )
        if abstract_col is None:
            raise ValueError("title_abstract input requires an abstract column")
    return build_paper_texts(dataframe, title_col, abstract_col)


def load_sentence_encoder(encoder_name: str, max_len: int | None) -> Any:
    """创建句向量编码器并设好截断长度。

    sentence-transformers 是可选依赖，用到时才导入。训练和推理都从这里拿编码器，
    ``max_len`` 才真正控制两边的编码输入。
    """

    encoder = importlib.import_module("sentence_transformers").SentenceTransformer(encoder_name)
    if max_len is not None:
        encoder.max_seq_length = int(max_len)
    return encoder


def encode_normalized(
    encoder: Any, texts: list[str], batch_size: int, *, show_progress: bool = False
) -> np.ndarray:
    """把文本编码成归一化的句向量；有 CUDA 时用半精度。训练和推理共用。"""

    torch              = importlib.import_module("torch")
    kw: dict[str, Any] = {
        "batch_size"          : batch_size,
        "show_progress_bar"   : show_progress,
        "convert_to_numpy"    : True,
        "normalize_embeddings": True,
    }
    if torch.cuda.is_available():
        with torch.amp.autocast("cuda"):
            embeddings = encoder.encode(texts, **kw)
    else:
        embeddings = encoder.encode(texts, **kw)
    result: np.ndarray = np.asarray(embeddings)
    return result


def resolve_dataframe_column(
    dataframe: pd.DataFrame,
    trained_column: str | None,
    fallbacks: tuple[str, ...],
) -> str | None:
    """优先使用训练元数据中的列名，否则依次尝试通用列名。"""
    if trained_column and trained_column in dataframe.columns:
        return trained_column
    return next((column for column in fallbacks if column in dataframe.columns), None)


def model_artifact_fingerprint(model_path: str) -> str:
    """Return a cheap, deterministic fingerprint for a model artifact tree.

    Small files are content-hashed so configuration or lightweight artifact
    replacements cannot reuse an old in-process model.  Large weight files use
    their size and nanosecond mtime to avoid hashing multi-gigabyte checkpoints
    on every inference request.
    """

    root   = Path(model_path).resolve()
    digest = hashlib.sha256()
    digest.update(str(root).encode("utf-8", errors="surrogatepass"))
    if not root.exists():
        digest.update(b"\0missing")
        return digest.hexdigest()

    paths = (
        [root]
        if root.is_file()
        else sorted(
            path
            for path in root.rglob("*")
            if path.is_file()
            and path.name not in _NON_RUNTIME_ARTIFACT_NAMES
            and not _NON_RUNTIME_ARTIFACT_DIRS.intersection(path.relative_to(root).parts)
        )
    )
    for path in paths:
        stat     = path.stat()
        relative = path.name if root.is_file() else path.relative_to(root).as_posix()
        digest.update(relative.encode("utf-8", errors="surrogatepass"))
        digest.update(f"\0{stat.st_size}\0{stat.st_mtime_ns}\0".encode())
        if stat.st_size <= _CONTENT_HASH_LIMIT_BYTES:
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(128 * 1024), b""):
                    digest.update(chunk)
    return digest.hexdigest()


def runtime_artifact_fingerprint(model_path: str) -> str:
    """覆盖实际运行资产的指纹：training_config 指到模型目录之外时，外置目录也参与散列。

    只扫描配置目录时，外置资产更新、外层配置不变，当日结果缓存和已加载模型都会继续复用旧版本。
    """

    outer = model_artifact_fingerprint(model_path)
    try:
        runtime = resolve_multi_interest_model_path(model_path, load_training_config(model_path))
    except (OSError, ValueError):
        return outer
    root   = Path(model_path).resolve()
    target = Path(runtime).resolve()
    if target == root or root in target.parents:
        return outer
    digest = hashlib.sha256()
    digest.update(outer.encode())
    digest.update(b"\0runtime\0")
    digest.update(model_artifact_fingerprint(str(target)).encode())
    return digest.hexdigest()


def topk_mean_similarity(
    query: np.ndarray,
    references: np.ndarray,
    k: int,
    *,
    chunk_rows: int = 1024,
) -> np.ndarray:
    """每个查询与参考集最相似 k 项的平均相似度。

    按查询分块计算，单块矩阵为 chunk_rows×S；用 ``np.partition`` 取 top-k，不对整行排序。
    结果与整矩阵 ``np.sort(...)[:, -k:].mean(axis=1)`` 一致。
    """

    k = min(int(k), references.shape[0])
    output: np.ndarray = np.empty(len(query), dtype=np.float64)
    for start in range(0, len(query), chunk_rows):
        sims = query[start : start + chunk_rows] @ references.T
        top = np.partition(sims, sims.shape[1] - k, axis=1)[:, -k:]
        output[start : start + chunk_rows] = top.mean(axis=1)
    return output


def knn_scores(
    query: np.ndarray,
    pos_embeddings: np.ndarray,
    neg_embeddings: np.ndarray | None,
    *,
    k: int,
    neg_k: int,
    neg_weight: float,
) -> np.ndarray:
    """k-NN 兴趣得分：``mean(top-k 正样本相似度) - neg_weight * mean(top-neg_k 负样本相似度)``。

    没有负样本库、``neg_k`` 为 0 或 ``neg_weight`` 为 0 时不扣负样本惩罚。
    训练端的阈值搜索和线上推理用同一个公式。
    """

    scores = topk_mean_similarity(query, pos_embeddings, k)
    if neg_embeddings is not None and neg_k > 0 and neg_weight > 0:
        scores = scores - neg_weight * topk_mean_similarity(query, neg_embeddings, neg_k)
    result: np.ndarray = scores.astype(np.float32)
    return result


def resolve_artifact_fingerprint(
    params: InferenceParams,
    runtime_model_path: str | None = None,
) -> str:
    """复用入口已计算的指纹；独立后端调用才自行扫描模型目录。"""

    if params.artifact_fingerprint is not None:
        return params.artifact_fingerprint
    return model_artifact_fingerprint(runtime_model_path or params.model_path)


# =============================================================================
# 模型路径解析
# =============================================================================


def _join_plugin_path(path: str) -> str:
    return path if os.path.isabs(path) else os.path.join(_PLUGIN_DIR, path)


def _non_empty_path(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    return value.strip()


def _mapping(value: object, field_name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{field_name} must be a JSON object")
    return value


def _finite_float(value: object, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a finite number")
    resolved = float(value)
    if not math.isfinite(resolved):
        raise ValueError(f"{field_name} must be a finite number")
    return resolved


def positive_int(value: object, field_name: str) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{field_name} must be a positive integer")
    return value


def validated_columns(value: object) -> dict[str, Any]:
    """模型记录的列名映射：键是字符串，值是字符串或 null。"""

    if not isinstance(value, Mapping) or any(
        not isinstance(key, str) or (item is not None and not isinstance(item, str))
        for key, item in value.items()
    ):
        raise ValueError("columns must map strings to strings or null")
    return dict(value)


def resolve_model_path(
    model_path: str | None = None, *, model_config: Mapping[str, Any] | None = None
) -> str:
    """解析并返回模型目录的绝对路径。

    优先级：
    1. 显式传入的 model_path
    2. ARXIV_MODEL_PATH 环境变量
    3. config.json 中的 model.path；未设置时为插件目录下的 best_model
    """
    if model_config is None:
        config       = _mapping(load_plugin_config(), "plugin config")
        model_config = _mapping(config.get("model", {}), "model config")
    configured_value = model_config.get("path")
    configured       = (
        _non_empty_path(configured_value, "model.path")
        if configured_value is not None
        else "best_model"
    )
    if model_path is not None:
        return _join_plugin_path(_non_empty_path(model_path, "model_path"))
    environment_path = os.environ.get("ARXIV_MODEL_PATH", "").strip()
    if environment_path:
        return _join_plugin_path(environment_path)

    resolved = _join_plugin_path(configured)
    if configured_value is not None and not os.path.isdir(resolved):
        log.error(LogEvent("model.path_unavailable"))
    return resolved


# =============================================================================
# training_config.json 加载与检测
# =============================================================================


def load_training_config(model_path: str) -> dict[str, Any]:
    """加载模型目录中的 training_config.json，不存在返回空字典。"""
    cfg_file = os.path.join(model_path, "training_config.json")
    if not os.path.exists(cfg_file):
        return {}
    with open(cfg_file, encoding="utf-8") as f:
        payload = json.load(f)
    if not isinstance(payload, dict):
        raise ValueError("training_config.json must contain a JSON object")
    log.info(LogEvent("training_config.loaded"))
    return payload


def detect_model_type(training_config: Mapping[str, Any]) -> str:
    """从 training_config 判断模型类型: 'knn' | 'multi_interest' | 'transformers'"""
    mt = str(training_config.get("model_type", "")).strip().lower()
    if mt.startswith("knn"):
        return "knn"
    if "multi_interest" in mt:
        return "multi_interest"
    tv = str(training_config.get("train_version", "")).strip().lower()
    if tv.startswith("knn"):
        return "knn"
    if tv.startswith("multi_interest"):
        return "multi_interest"
    return "transformers"


def resolve_multi_interest_model_path(
    model_path: str,
    training_config: Mapping[str, Any],
) -> str:
    """多兴趣模型可能把 artifacts 放在子目录，从 training_config 中解析实际路径。"""
    for key in ("multi_interest_model_path", "runtime_model_path", "artifacts_path", "model_path"):
        val = training_config.get(key)
        if isinstance(val, str) and val.strip():
            if os.path.isabs(val):
                return val
            return os.path.normpath(os.path.join(model_path, val))
    return model_path


def remember_model(cache: dict[Any, Any], cache_key: tuple[Any, ...], model: Any) -> None:
    """登记刚加载的模型；缓存键的第一项是模型路径，同一路径的旧版本一并淘汰。"""

    for stale_key in [key for key in cache if key[0] == cache_key[0]]:
        cache.pop(stale_key, None)
    cache[cache_key] = model


def cached_embedding_model(
    params: InferenceParams,
    cache: dict[tuple[str, str, int, int], Any],
    factory: Callable[..., Any],
) -> Any:
    """k-NN 与多兴趣后端共用的模型缓存：按（真实路径、产物指纹、批大小、最大长度）取已加载的模型。

    没有时用 ``factory`` 加载并登记；同一路径加载新版本时淘汰旧缓存。
    """

    runtime_path = resolve_multi_interest_model_path(
        params.model_path, load_training_config(params.model_path)
    )
    resolved_path = str(Path(runtime_path).resolve())
    cache_key     = (
        resolved_path,
        resolve_artifact_fingerprint(params, resolved_path),
        int(params.batch_size),
        int(params.max_len),
    )
    model = cache.get(cache_key)
    if model is None:
        model = factory(runtime_path, batch_size=params.batch_size, max_len=params.max_len)
        remember_model(cache, cache_key, model)
    return model


def run_cached_embedding_model(
    params: InferenceParams,
    data: pd.DataFrame,
    cache: dict[tuple[str, str, int, int], Any],
    factory: Callable[..., Any],
) -> tuple[list[float], list[int]]:
    """k-NN 与多兴趣后端共用的推理入口：取缓存的模型打分，分数不低于阈值的判为正例。"""

    model = cached_embedding_model(params, cache, factory)
    probs = model.predict_proba(data, input_mode=params.input_mode).astype(float).tolist()
    return probs, [1 if p >= params.threshold else 0 for p in probs]


# =============================================================================
# 一站式参数解析
# =============================================================================


def resolve_params(
    model_path: str | None  = None,
    threshold: float | None = None,
    batch_size: int | None  = None,
    max_len: int | None     = None,
    *,
    artifact_fingerprint: str | None = None,
) -> InferenceParams:
    """解析所有推理参数，自动从 training_config / plugin config 读取默认值。"""
    plugin_config = _mapping(load_plugin_config(), "plugin config")
    plugin_cfg    = _mapping(plugin_config.get("model", {}), "model config")
    resolved_path = resolve_model_path(model_path, model_config=plugin_cfg)
    tcfg = load_training_config(resolved_path)

    model_type = detect_model_type(tcfg)
    input_mode = tcfg.get("input_mode", "title_abstract")
    if not isinstance(input_mode, str):
        raise ValueError("input_mode must be 'title_only' or 'title_abstract'")
    threshold_value = (
        threshold
        if threshold is not None
        else tcfg.get("optimal_threshold", plugin_cfg.get("threshold", 0.5))
    )
    batch_size_value = batch_size if batch_size is not None else plugin_cfg.get("batch_size", 32)
    max_len_value    = (
        max_len if max_len is not None else tcfg.get("max_len", plugin_cfg.get("max_len", 512))
    )

    return InferenceParams(
        model_path           = resolved_path,
        threshold            = _finite_float(threshold_value, "threshold"),
        batch_size           = positive_int(batch_size_value, "batch_size"),
        max_len              = positive_int(max_len_value, "max_len"),
        input_mode           = input_mode,
        model_type           = model_type,
        artifact_fingerprint = artifact_fingerprint,
    )
