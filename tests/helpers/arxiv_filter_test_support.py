"""arxiv_filter 插件测试共用的假 arXiv 世界：页面、模型目录、句向量编码器。

真实边界只有三处：arXiv 页面（``requests.request``）、可选的 sentence_transformers / torch
库、插件自己的 config.json 位置。其余——日期解析、模型类型选择、k-NN 打分、结果格式化、
缓存与投递——都走插件的真实代码。
"""

from __future__ import annotations

import datetime
import importlib
import json
import sys
from collections.abc import Callable, Mapping, Sequence
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
import requests
from urllib3.response import HTTPResponse

arxiv_filter_utils = importlib.import_module("plugins.arxiv_filter.utils")

_MONTH_NAMES = (
    "January February March April May June July August September October November December".split()
)


def html_response(*, body: bytes, content_type: str) -> requests.Response:
    response                         = requests.Response()
    response.status_code             = 200
    response.url                     = "https://arxiv.org/list/astro-ph/new"
    response.headers["Content-Type"] = content_type
    response.raw = HTTPResponse(body=BytesIO(body), preload_content=False)
    return response


def install_fake_encoder(monkeypatch, vectors=None):
    """注入可复现的二维句向量，训练、序列化和推断由插件完成。"""
    log = SimpleNamespace(loads=[], drop_last_row=False)
    keyed = {key.lower(): vector for key, vector in (vectors or {"pulsar": [1, 0]}).items()}

    def load(name):
        log.loads.append(name)

        def encode(texts, **kwargs):
            rows = [
                next((v for key, v in keyed.items() if key in text.lower()), [0, 1])
                for text in texts
            ]
            return np.asarray(rows[:-1] if log.drop_last_row else rows, dtype=np.float32)

        return SimpleNamespace(get_sentence_embedding_dimension=lambda: 2, encode=encode)

    monkeypatch.setitem(
        sys.modules, "sentence_transformers", SimpleNamespace(SentenceTransformer=load)
    )
    monkeypatch.setitem(
        sys.modules, "torch", SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False))
    )
    return log


def write_knn_model(
    model_dir: Path, *, threshold: float = 0.5, input_mode: str = "title_abstract"
) -> None:
    """写出一个能被真实 k-NN 后端加载的最小模型：兴趣库只有 [1, 0] 一条。"""

    model_dir.mkdir(parents=True, exist_ok=True)
    (model_dir / "training_config.json").write_text(
        json.dumps({"model_type": "knn", "optimal_threshold": threshold, "input_mode": input_mode}),
        encoding="utf-8",
    )
    (model_dir / "meta.json").write_text(
        json.dumps(
            {
                "encoder_name": "fake-encoder",
                "embed_dim"   : 2,
                "k"           : 1,
                "neg_k"       : 0,
                "neg_weight"  : 0.5,
            }
        ),
        encoding="utf-8",
    )
    np.save(model_dir / "pos_embeddings.npy", np.array([[1.0, 0.0]], dtype=np.float32))


def save_tiny_bert(directory: Path) -> Any:
    """在 ``directory`` 存一个极小的 BERT 分类模型和分词器（词表只有 radio、sky），返回模型。"""

    transformers = importlib.import_module("transformers")
    tokenizers   = importlib.import_module("tokenizers")
    vocab        = {"[UNK]": 0, "[PAD]": 1, "radio": 2, "sky": 3}
    tokens = tokenizers.Tokenizer(tokenizers.models.WordLevel(vocab=vocab, unk_token="[UNK]"))
    tokens.pre_tokenizer = tokenizers.pre_tokenizers.Whitespace()
    transformers.PreTrainedTokenizerFast(
        tokenizer_object=tokens, unk_token="[UNK]", pad_token="[PAD]"
    ).save_pretrained(directory)
    config = transformers.BertConfig(
        vocab_size          = len(vocab),
        hidden_size         = 8,
        intermediate_size   = 16,
        num_hidden_layers   = 1,
        num_attention_heads = 2,
        pad_token_id        = 1,
    )
    model = transformers.BertForSequenceClassification(config)
    model.save_pretrained(directory)
    return model


def _listing_html(list_date: str, titles: Sequence[str]) -> bytes:
    """arXiv astro-ph/new 页面：日期标题加每篇论文的标题和摘要；没有论文时不含 <dl>。"""

    day     = datetime.date.fromisoformat(list_date)
    heading = f"Showing new listings for Monday, {day.day} {_MONTH_NAMES[day.month - 1]} {day.year}"
    entries = "".join(
        f'<dt><a href="/abs/2607.{index:05d}">arXiv:2607.{index:05d}</a></dt>'
        f'<dd><div class="list-title">Title: {title}</div>'
        f'<p class="mathjax">Abstract of {title}.</p></dd>'
        for index, title in enumerate(titles, 1)
    )
    body = f"<dl>{entries}</dl>" if titles else ""
    return f"<!doctype html><html><body><h3>{heading}</h3>{body}</body></html>".encode()


def use_plugin_config(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, overrides: Mapping[str, Mapping[str, object]]
) -> None:
    """让真实的 ``load_plugin_config`` 读取临时目录里的 config.json：随插件发布的配置，按分组换上 ``overrides``。

    插件只从 utils.py 旁边读这一个文件，没有别的注入口。
    """

    shipped = json.loads(
        Path(arxiv_filter_utils.__file__).with_name("config.json").read_text("utf-8")
    )
    config = {group: {**values, **overrides.get(group, {})} for group, values in shipped.items()}
    config_dir = tmp_path / "plugin-config"
    config_dir.mkdir(exist_ok=True)
    (config_dir / "config.json").write_text(json.dumps(config), encoding="utf-8")
    monkeypatch.setattr(arxiv_filter_utils, "__file__", str(config_dir / "utils.py"))


class ArxivWorld:
    """页面上有哪些论文、模型是什么，都由测试决定；默认页面只有一篇不含 pulsar 的论文，
    即没有任何正例。``requests`` 记录每次抓取。"""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        *,
        list_date: str,
        titles: Sequence[str] = ("Quiet galaxy survey",),
    ) -> None:
        self.list_date                                  = list_date
        self.titles                                     = tuple(titles)
        self.requests: list[str]                        = []
        self.request_barrier: Callable[[], None] | None = None
        self.request_error: Exception | None            = None
        self.model_dir                                  = tmp_path / "model"
        write_knn_model(self.model_dir)
        install_fake_encoder(monkeypatch)
        monkeypatch.setenv("ARXIV_MODEL_PATH", str(self.model_dir))
        monkeypatch.delenv("ARXIV_PROXY", raising=False)
        monkeypatch.setattr(requests, "request", self._request)

    def _request(self, _method: str, url: str, **_kwargs: object) -> requests.Response:
        self.requests.append(url)
        if self.request_barrier is not None:
            self.request_barrier()
        if self.request_error is not None:
            raise self.request_error
        return html_response(
            body=_listing_html(self.list_date, self.titles), content_type="text/html; charset=UTF-8"
        )
