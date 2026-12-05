from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from plugins.arxiv_filter.inference.shared import InferenceParams, build_paper_texts
from plugins.arxiv_filter.numerics import (
    build_interest_features,
    interest_feature_names,
    stable_softmax,
)
from plugins.arxiv_filter.train_model.interest_model import training_utils as interest_utils
from tests.helpers.arxiv_filter_test_support import (
    install_fake_encoder,
    write_knn_model,
)


def _load_data_prep_module(name: str, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """数据准备脚本把 feedparser 作为可选离线依赖，测试只注入最小替身。"""

    monkeypatch.setitem(sys.modules, "feedparser", SimpleNamespace())
    return importlib.import_module(f"plugins.arxiv_filter.train_model.data_prep.{name}")


def _load_knn_training_module() -> ModuleType:
    """仅在本地 ML 依赖完整时加载 KNN 训练入口。"""

    pytest.importorskip("torch")
    return importlib.import_module("plugins.arxiv_filter.train_model.interest_model.knn_arxiv")


@pytest.fixture
def inference_modules(
    monkeypatch: pytest.MonkeyPatch,
) -> SimpleNamespace:
    """为纯推理测试提供 CPU 设备接口。"""
    fake_torch = ModuleType("torch")
    fake_torch.cuda = SimpleNamespace(is_available=lambda: False)  # type: ignore[attr-defined]
    fake_torch.device = lambda name: name  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "torch", fake_torch)

    return SimpleNamespace(
        knn_backend = importlib.import_module("plugins.arxiv_filter.inference.knn_backend"),
        runner      = importlib.import_module("plugins.arxiv_filter.inference.runner"),
    )


def test_bert_loader_shuffles_training_but_not_validation() -> None:
    torch          = pytest.importorskip("torch")
    training_utils = importlib.import_module(
        "plugins.arxiv_filter.train_model.bert_model.training_utils"
    )
    dataset = list(range(6))

    training = training_utils.create_seeded_data_loader(
        dataset,
        collate_fn  = list,
        batch_size  = 2,
        random_seed = 17,
    )
    validation = training_utils.create_seeded_data_loader(
        dataset,
        collate_fn  = list,
        batch_size  = 2,
        random_seed = 17,
        shuffle     = False,
    )

    assert isinstance(training.sampler, torch.utils.data.RandomSampler)
    assert isinstance(validation.sampler, torch.utils.data.SequentialSampler)


def test_bert_training_bootstrap_builds_shared_resources_once(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    torch          = pytest.importorskip("torch")
    training_utils = importlib.import_module(
        "plugins.arxiv_filter.train_model.bert_model.training_utils"
    )
    frame = pd.DataFrame(
        {
            "title": [f"paper {index}" for index in range(8)],
            "label": [0, 1] * 4,
        }
    )
    csv_frame = frame.assign(label=frame["label"].astype(str))
    csv_frame.to_csv(tmp_path / "training.csv", index=False)
    loader_calls: list[dict[str, object]] = []
    splits      : list[pd.DataFrame]      = []

    class TokenizerFactory:
        @staticmethod
        def from_pretrained(model_name: str) -> object:
            assert model_name == "model/demo"
            return object()

    class Model:
        def __init__(self) -> None:
            self.device = None
            self.weight = torch.nn.Parameter(torch.zeros(1))

        def to(self, device: object) -> None:
            self.device = device

        def parameters(self) -> list[object]:
            return [self.weight]

    model = Model()

    class ModelFactory:
        @staticmethod
        def from_pretrained(model_name: str, *, num_labels: int) -> Model:
            assert (model_name, num_labels) == ("model/demo", 2)
            return model

    def create_loader(split: pd.DataFrame, *_args: object, **kwargs: object) -> list[object]:
        splits.append(split)
        loader_calls.append(kwargs)
        return [object(), object()]

    scheduler_calls: list[dict[str, int]] = []

    def create_scheduler(_optimizer: object, **kwargs: int) -> object:
        scheduler_calls.append(kwargs)
        return object()

    config = SimpleNamespace(
        random_seed       = 17,
        data_path         = tmp_path / "training.csv",
        validation_size   = 0.5,
        model_name        = "model/demo",
        max_len           = 64,
        batch_size        = 2,
        num_workers       = 0,
        learning_rate     = 2e-5,
        num_epochs        = 3,
        warmup_proportion = 0.5,
        output_dir        = tmp_path / "model",
    )

    runtime = training_utils.prepare_classifier_training(
        config,
        device          = torch.device("cpu"),
        classifier_name = "test classifier",
        prepare_frame   = lambda value: value.assign(
            label=training_utils.coerce_binary_labels(value["label"])
        ),
        create_loader     = create_loader,
        tokenizer_factory = TokenizerFactory,
        model_factory     = ModelFactory,
        scheduler_factory = create_scheduler,
    )

    train, validation = splits
    assert len(train) == len(validation) == 4
    assert train["label"].sum() == validation["label"].sum() == 2
    pd.testing.assert_frame_equal(pd.concat(splits).sort_index(), frame)
    assert isinstance(runtime.optimizer, torch.optim.AdamW)
    assert model.device == torch.device("cpu")
    assert isinstance(loader_calls[0]["sampler"], torch.utils.data.WeightedRandomSampler)
    assert loader_calls[1]["shuffle"] is False
    assert scheduler_calls == [{"num_warmup_steps": 3, "num_training_steps": 6}]
    assert config.output_dir.is_dir()
    assert "test classifier" in capsys.readouterr().out


def test_data_prep_month_ranges_preserve_inclusive_day_bounds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    step2 = _load_data_prep_module("step2_fetch_all_astro_ph", monkeypatch)

    assert step2.generate_monthly_ranges("2026-07-15", "2026-08-06") == [
        ("202607150000", "202607312359", 2607),
        ("202608010000", "202608062359", 2608),
    ]
    assert step2.generate_monthly_ranges("2026-08-06", "2026-08-06") == [
        ("202608060000", "202608062359", 2608)
    ]
    with pytest.raises(ValueError, match="start must not be after end"):
        step2.generate_monthly_ranges("2026-08-07", "2026-08-06")


def test_data_prep_rejects_invalid_dataset_before_overwriting_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    step3       = _load_data_prep_module("step3_build_dataset", monkeypatch)
    output_path = tmp_path / "training.csv"
    output_path.write_text("existing\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="为空"):
        step3._write_final_dataset(
            pd.DataFrame(columns=["arXiv ID", "Title", "Abstract", "label"]),
            output_path,
        )
    with pytest.raises(ValueError, match="缺少列"):
        step3._write_final_dataset(pd.DataFrame({"arXiv ID": ["2608.00001"]}), output_path)

    assert output_path.read_text(encoding="utf-8") == "existing\n"


def test_offline_month_rebuild_preserves_labels_and_last_good_dataset(tmp_path, monkeypatch):
    step2   = _load_data_prep_module("step2_fetch_all_astro_ph", monkeypatch)
    step3   = _load_data_prep_module("step3_build_dataset", monkeypatch)
    monthly = tmp_path / "monthly"
    monthly.mkdir()
    monkeypatch.setattr(step2, "MONTHLY_DIR", monthly)
    for key, value in {
        "CACHE_DIR"          : tmp_path,
        "OUTPUT_CSV"         : tmp_path / "training.csv",
        "POSITIVE_IDS_CSV"   : tmp_path / "positive.csv",
        "ABSTRACT_CACHE_FILE": tmp_path / "supplement.json",
    }.items():
        monkeypatch.setattr(step3, key, value)
    (tmp_path / "date_range.json").write_text(
        '{"start":"2026-08-01","end":"2026-08-03"}', encoding="utf-8"
    )
    step3.POSITIVE_IDS_CSV.write_text("arXiv ID\n2608.00010\n2608.00030\n", encoding="utf-8")
    abstract = "A sufficiently long abstract for training."
    first    = {"arxiv_id": "2608.00010", "title": "Positive", "abstract": abstract}
    other = dict(first, arxiv_id="2608.00020", title="Negative")
    start, end, month = step2.generate_monthly_ranges("2026-08-01", "2026-08-03")[0]
    # 先收到不完整的一页，下次从已保存的位置继续；只发布已取全的月份。
    monkeypatch.setattr(step2, "DATE_RANGE_FILE", tmp_path / "date_range.json")

    def download(api_start, api_end, *, initial_papers, start_offset, initial_total_results):
        assert (api_start, api_end) == (start, end)
        if start_offset == 0:
            return step2.FetchResult([first], False, 1, 3)
        assert initial_papers == [first] and start_offset == 1 and initial_total_results == 3
        return step2.FetchResult(initial_papers + [first, other], True, 3, 3)

    monkeypatch.setattr(step2, "fetch_month", download)
    step2.main()
    assert (monthly / f"{month}.partial.json").is_file() and not (
        monthly / f"{month}.json"
    ).exists()
    step2.main()
    assert (monthly / f"{month}.json").is_file() and not (
        monthly / f"{month}.partial.json"
    ).exists()
    monkeypatch.setattr(
        step2, "fetch_month", lambda *a, **kw: pytest.fail("完整月缓存应可离线复用")
    )
    step2.main()
    step3.save_abstract_cache({"2608.00030": {"title": "Supplement", "abstract": abstract}})
    step3.main()
    saved = step3.OUTPUT_CSV.read_bytes()
    dataset = pd.read_csv(step3.OUTPUT_CSV, dtype={"arXiv ID": str})
    assert list(zip(dataset["arXiv ID"], dataset["label"], strict=True)) == [
        ("2608.00010", 1),
        ("2608.00020", 0),
        ("2608.00030", 1),
    ]
    step3.save_abstract_cache({"2608.00030": {"title": "Supplement", "abstract": ""}})
    with pytest.raises(RuntimeError):
        step3.main()
    assert step3.OUTPUT_CSV.read_bytes() == saved


def test_knn_config_follows_custom_output_directory(tmp_path: Path) -> None:
    module     = _load_knn_training_module()
    output_dir = tmp_path / "model"

    default_cache = module.KNNConfig(output_dir=output_dir)
    explicit_cache = module.KNNConfig(
        output_dir    = output_dir,
        emb_cache_dir = tmp_path / "shared-cache",
    )

    assert default_cache.resolved_emb_cache_dir == output_dir / "emb_cache"
    assert explicit_cache.resolved_emb_cache_dir == tmp_path / "shared-cache"


def test_knn_training_reuses_known_embedding_dimension_and_saves_max_len(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module  = _load_knn_training_module()
    encoder = install_fake_encoder(monkeypatch)
    model   = module.KNNInterestModel(
        embedding_dim   = 2,
        max_len         = 128,
        neg_sample_size = 2,
    )
    frame = pd.DataFrame(
        {
            "Title"   : ["positive", "negative"],
            "Abstract": ["wanted", "ignored"],
            "label"   : [1, 0],
        }
    )
    model.fit(
        frame,
        precomputed_embeddings=np.array([[1.0, 0.0], [0.0, 1.0]], dtype=np.float32),
    )
    model.save(tmp_path)

    config = (tmp_path / "training_config.json").read_text(encoding="utf-8")
    # 已知向量维度、训练用的是预先算好的向量：不应加载编码器。
    assert encoder.loads == []
    assert '"max_len": 128' in config


def test_knn_offline_training_publishes_reusable_ranked_validation(tmp_path, monkeypatch):
    encoder = install_fake_encoder(monkeypatch)
    mod     = importlib.import_module("plugins.arxiv_filter.train_model.interest_model.knn_arxiv")
    source, output = tmp_path / "input.csv", tmp_path / "model"
    rows = [
        {
            "arXiv ID": f"2608.{i:05}",
            "Title"   : f"Pulsar {i}" if i % 2 else f"Galaxy {i}",
            "Abstract": "Synthetic training example",
            "label"   : i % 2,
        }
        for i in range(24)
    ]
    pd.DataFrame(rows).to_csv(source, index=False)
    config = mod.KNNConfig(
        input_path      = source,
        output_dir      = output,
        encoder_name    = "synthetic",
        val_size        = 0.25,
        k               = 2,
        neg_k           = 2,
        neg_sample_size = 4,
    )
    mod.main(config)
    report = output / "validation_scored.csv"
    scored = pd.read_csv(report, dtype={"arXiv ID": str})
    assert len(scored) == 6 and scored["rank"].tolist() == list(range(1, 7))
    assert scored["knn_score"].is_monotonic_decreasing
    assert scored["pred_label"].tolist() == scored["label"].tolist()
    assert set(scored["arXiv ID"]) <= {r["arXiv ID"] for r in rows}
    previous              = report.read_bytes()
    encoder.drop_last_row = True
    mod.main(config)
    assert report.read_bytes() == previous


def test_stable_softmax_is_finite_normalized_and_shift_invariant() -> None:
    values = np.array([[1000.0, 1001.0], [-1000.0, -999.0]])

    probabilities = stable_softmax(values)
    shifted       = stable_softmax(values + 10_000.0)

    assert np.isfinite(probabilities).all()
    assert np.allclose(probabilities.sum(axis=1), np.ones(2))
    assert np.allclose(probabilities, shifted)


def test_knn_backend_builds_normalized_text_and_applies_negative_penalty(
    inference_modules: SimpleNamespace,
) -> None:
    knn_backend = inference_modules.knn_backend
    frame       = pd.DataFrame(
        {
            "Title"   : ["  First\n title ", None],
            "Abstract": [" abstract\tvalue ", "second"],
        }
    )
    assert build_paper_texts(frame, "Title", "Abstract") == [
        "Title: First title\nAbstract: abstract value",
        "Title: \nAbstract: second",
    ]

    model = object.__new__(knn_backend.KNNInferenceModel)
    model.pos_embeddings = np.array([[1.0, 0.0], [0.0, 1.0]], dtype=np.float32)
    model.neg_embeddings = np.array([[-1.0, 0.0]], dtype=np.float32)
    model.k          = 1
    model.neg_k      = 1
    model.neg_weight = 0.5

    scores = model._score(np.array([[1.0, 0.0], [0.0, 1.0]], dtype=np.float32))

    assert np.allclose(scores, np.array([1.5, 1.0], dtype=np.float32))


def test_knn_backend_rejects_an_empty_interest_library(
    inference_modules: SimpleNamespace,
    tmp_path: Path,
) -> None:
    knn_backend = inference_modules.knn_backend
    (tmp_path / "meta.json").write_text(
        '{"encoder_name":"encoder","embed_dim":2,"k":1,"columns":{}}',
        encoding="utf-8",
    )
    np.save(tmp_path / "pos_embeddings.npy", np.empty((0, 2), dtype=np.float32))

    with pytest.raises(ValueError, match="at least one row"):
        knn_backend.KNNInferenceModel(str(tmp_path), batch_size=1)


def test_multi_interest_feature_builder_is_finite_and_preserves_contrast() -> None:
    centers = np.array([[1.0, 0.0], [0.0, 1.0]], dtype=np.float32)

    features, best_interest, max_sim = build_interest_features(
        np.array([[1.0, 0.0], [0.0, 1.0]], dtype=np.float32),
        centers,
        np.array([1.0, 0.0], dtype=np.float32),
        np.array([0.0, 1.0], dtype=np.float32),
    )

    assert features.shape == (2, len(interest_feature_names(2)))
    assert np.isfinite(features).all()
    assert np.allclose(features[:, -1], np.array([1.0, -1.0], dtype=np.float32))
    assert best_interest.tolist() == [0, 1]
    assert np.allclose(max_sim, np.ones(2))


def test_inference_runner_copies_input_and_publishes_backend_results(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    inference_modules: SimpleNamespace,
) -> None:
    runner = inference_modules.runner
    write_knn_model(tmp_path / "model", threshold=0.6, input_mode="title_only")
    # 与兴趣库向量 [1, 0] 的余弦相似度分别是 0.8 和 0.2。
    install_fake_encoder(
        monkeypatch,
        {"first": (0.8, 0.6), "second": (0.2, float(np.sqrt(1 - 0.2**2)))},
    )
    source = pd.DataFrame({"Title": ["first", "second"]})

    output, threshold = runner.run_inference_for_dataframe(
        source, model_path=str(tmp_path / "model")
    )

    assert output is not None
    assert output is not source
    assert "Probability" not in source.columns
    assert output["Probability"].tolist() == pytest.approx([0.8, 0.2])
    assert output["Prediction"].tolist() == [1, 0]
    assert threshold == 0.6
    assert runner.select_positives(output)["Title"].tolist() == ["first"]


def test_inference_runner_rejects_backend_result_count_mismatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    inference_modules: SimpleNamespace,
) -> None:
    write_knn_model(tmp_path / "model", input_mode="title_only")
    encoder               = install_fake_encoder(monkeypatch)
    encoder.drop_last_row = True
    data                  = pd.DataFrame({"Title": ["first", "second"]})

    with pytest.raises(ValueError, match="inference backend returned"):
        inference_modules.runner.run_inference_for_dataframe(
            data, model_path=str(tmp_path / "model")
        )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("model_path", ""),
        ("threshold", float("nan")),
        ("batch_size", True),
        ("batch_size", 0),
        ("max_len", -1),
        ("input_mode", "unknown"),
        ("model_type", "unknown"),
    ],
)
def test_inference_params_reject_invalid_runtime_values(field: str, value: object) -> None:
    values = {
        "model_path": "model",
        "threshold" : 0.5,
        "batch_size": 2,
        "max_len"   : 32,
        "input_mode": "title_abstract",
        "model_type": "knn",
    }
    values[field] = value

    with pytest.raises((TypeError, ValueError)):
        InferenceParams(**values)


@pytest.mark.parametrize(
    "backend_result",
    [
        ([0.5, float("nan")], [1, 0]),
        ([0.5, 0.4], [1, True]),
    ],
)
def test_inference_runner_rejects_malformed_backend_results(
    monkeypatch: pytest.MonkeyPatch,
    inference_modules: SimpleNamespace,
    backend_result: tuple[list[float], list[int]],
) -> None:
    params = InferenceParams("model", 0.5, 2, 32, model_type="knn")
    data = pd.DataFrame({"Title": ["first", "second"]})
    monkeypatch.setattr(
        inference_modules.knn_backend,
        "run_knn_inference",
        lambda *_args: backend_result,
    )

    with pytest.raises(ValueError, match="inference backend returned"):
        inference_modules.runner._dispatch_inference(params, data)


def test_interest_column_resolution_preserves_alias_order_and_required_errors() -> None:
    frame = pd.DataFrame(columns=["Paper Title", "Summary", "Target", "Article ID"])
    aliases = {
        "id"      : ["arxivid", "articleid"],
        "title"   : ["title", "papertitle"],
        "abstract": ["abstract", "summary"],
        "label"   : ["label", "target"],
    }

    assert interest_utils.resolve_columns(
        frame,
        aliases,
        required_fields = {"title", "abstract"},
        error_prefix    = "missing columns",
    ) == {
        "id"      : "Article ID",
        "title"   : "Paper Title",
        "abstract": "Summary",
        "label"   : "Target",
    }

    with pytest.raises(ValueError, match=r"missing columns.*候选：\['abstract', 'summary'\]"):
        interest_utils.resolve_columns(
            frame.drop(columns=["Summary"]),
            aliases,
            required_fields = {"abstract"},
            error_prefix    = "missing columns",
        )


def test_interest_split_supports_deterministic_random_and_time_policies() -> None:
    frame = pd.DataFrame(
        {
            "id"   : list(range(8)),
            "label": [0, 1] * 4,
            "date" : [f"2030-01-{day:02d}" for day in range(8, 0, -1)],
        }
    )
    train_a, validation_a = interest_utils.split_dataframe(
        frame,
        0.25,
        "random",
        seed      = 17,
        label_col = "label",
    )
    train_b, validation_b = interest_utils.split_dataframe(
        frame,
        0.25,
        "random",
        seed      = 17,
        label_col = "label",
    )
    assert train_a.equals(train_b)
    assert validation_a.equals(validation_b)
    assert sorted(validation_a["label"].tolist()) == [0, 1]

    time_train, time_validation = interest_utils.split_dataframe(
        frame,
        0.25,
        "time",
        date_col="date",
    )
    assert time_train["date"].tolist() == [
        "2030-01-01",
        "2030-01-02",
        "2030-01-03",
        "2030-01-04",
        "2030-01-05",
        "2030-01-06",
    ]
    assert time_validation["date"].tolist() == ["2030-01-07", "2030-01-08"]

    with pytest.raises(ValueError, match="unknown split_mode: other"):
        interest_utils.split_dataframe(
            frame,
            0.25,
            "other",
        )


def test_interest_metrics_cover_single_class_and_ranked_precision() -> None:
    assert interest_utils.best_fbeta_threshold(
        np.array([1, 1]),
        np.array([0.2, 0.8]),
    ) == (0.5, 0.0)

    threshold, score = interest_utils.best_fbeta_threshold(
        np.array([0, 0, 1, 1]),
        np.array([0.1, 0.4, 0.8, 0.9]),
        beta=2.0,
    )
    assert 0.0 <= threshold <= 1.0
    assert score == pytest.approx(1.0)
    assert (
        interest_utils.precision_at_k(
            np.array([0, 1, 1]),
            np.array([0.1, 0.9, 0.8]),
            2,
        )
        == 1.0
    )
    assert interest_utils.precision_at_k(np.array([]), np.array([]), 0) == 0.0


@pytest.mark.parametrize("labels", [[0, 2], [True, False], [0, float("nan")], []])
def test_training_label_normalization_rejects_non_binary_values(labels: list[object]) -> None:
    with pytest.raises(ValueError, match="only 0 and 1"):
        interest_utils.coerce_binary_labels(labels)


def test_embedding_validation_rejects_wrong_rows_dimensions_and_nan() -> None:
    with pytest.raises(ValueError, match="2 rows"):
        interest_utils.validate_embedding_matrix(np.ones((1, 2)), expected_rows=2)
    with pytest.raises(ValueError, match="dimension 3"):
        interest_utils.validate_embedding_matrix(
            np.ones((2, 2)),
            expected_rows = 2,
            expected_dim  = 3,
        )
    with pytest.raises(ValueError, match="finite"):
        interest_utils.validate_embedding_matrix(
            np.array([[0.0, float("nan")]]),
            expected_rows=1,
        )


def test_training_csv_reader_preserves_arxiv_id_trailing_zero(tmp_path: Path) -> None:
    path = tmp_path / "training.csv"
    path.write_text(
        "arXiv ID,Title,Abstract,label\n2410.03200,title,abstract,1\n",
        encoding="utf-8",
    )

    frame = interest_utils.read_training_csv(path)

    assert frame.loc[0, "arXiv ID"] == "2410.03200"
    assert frame.loc[0, "label"] == "1"


def test_multi_interest_artifact_predicts_distinct_papers(tmp_path, monkeypatch):
    import json

    import joblib
    from sklearn.linear_model import LogisticRegression

    from plugins.arxiv_filter.inference.runner import run_inference_for_dataframe

    basis = np.eye(2, dtype=np.float32)
    centers = basis[:1]
    features, _, _ = build_interest_features(basis, centers, basis[0], basis[1])
    classifier = LogisticRegression().fit(features, [1, 0])
    joblib.dump(
        {
            "encoder_name"    : "local-test",
            "n_interests"     : 1,
            "embedding_dim"   : 2,
            "interest_centers": centers,
            "pos_centroid"    : basis[0],
            "neg_centroid"    : basis[1],
            "classifier"      : classifier,
            "threshold"       : 0.5,
            "threshold_beta"  : 1.0,
            "cluster_keywords": ["pulsar"],
            "cluster_sizes"   : [1],
            "cluster_examples": [["pulsar"]],
            "feature_names"   : interest_feature_names(1),
            "columns"         : {},
        },
        tmp_path / "artifacts.joblib",
    )
    (tmp_path / "training_config.json").write_text(json.dumps({"model_type": "multi_interest"}))
    install_fake_encoder(monkeypatch)
    papers = pd.DataFrame({"Title": ["Survey A", "Survey B"], "Abstract": ["Pulsar", "galaxy"]})
    output, threshold = run_inference_for_dataframe(papers, str(tmp_path), threshold=0.5)
    assert threshold == 0.5 and output["Prediction"].tolist() == [1, 0]
    assert output["Probability"].tolist() == pytest.approx(classifier.predict_proba(features)[:, 1])


def test_local_bert_checkpoint_classifies_a_padded_batch(tmp_path, monkeypatch):
    import json

    torch        = pytest.importorskip("torch")
    transformers = pytest.importorskip("transformers")
    from tokenizers import Tokenizer
    from tokenizers.models import WordLevel
    from tokenizers.pre_tokenizers import Whitespace

    from plugins.arxiv_filter.inference.runner import run_inference_for_dataframe

    monkeypatch.setattr(torch.cuda, "is_available", lambda: False)
    vocab = {"[UNK]": 0, "[PAD]": 1, "radio": 2, "sky": 3}
    tokens = Tokenizer(WordLevel(vocab=vocab, unk_token="[UNK]"))
    tokens.pre_tokenizer = Whitespace()
    tokenizer            = transformers.PreTrainedTokenizerFast(
        tokenizer_object=tokens, unk_token="[UNK]", pad_token="[PAD]"
    )
    tokenizer.save_pretrained(tmp_path)
    config = transformers.BertConfig(
        vocab_size          = 4,
        hidden_size         = 8,
        intermediate_size   = 16,
        num_hidden_layers   = 1,
        num_attention_heads = 2,
        pad_token_id        = 1,
    )
    model = transformers.BertForSequenceClassification(config)
    with torch.no_grad():
        model.classifier.weight.zero_()
        model.classifier.bias.copy_(torch.tensor([0.0, 1.0]))
    model.save_pretrained(tmp_path)
    papers = pd.DataFrame({"Title": ["radio sky", "sky"], "Abstract": ["sky", ""]})
    for mode, threshold, prediction in (("title_only", 0.75, 0), ("title_abstract", 0.70, 1)):
        (tmp_path / "training_config.json").write_text(
            json.dumps({"model_type": "transformers", "input_mode": mode})
        )
        output, _ = run_inference_for_dataframe(papers, str(tmp_path), threshold=threshold)
        assert output["Probability"].tolist() == pytest.approx([0.73105858] * 2)
        assert output["Prediction"].tolist() == [prediction] * 2
