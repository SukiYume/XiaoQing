import asyncio
import importlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import NoReturn
from unittest.mock import AsyncMock

import pytest

import tests.helpers.app_test_support as _fixture_support
from core.constants import now_in_configured_timezone
from core.interfaces import DeliveryTarget, PluginCapabilities, PluginPrincipal
from core.message import PluginRequest
from tests.helpers.app_test_support import LoggedLines, app_with_plugin_commands, event_fields
from tests.helpers.arxiv_filter_test_support import (
    ArxivWorld,
    install_fake_encoder,
    use_plugin_config,
)
from tests.helpers.assertions import public_error_reply, text_segments_text
from tests.helpers.companion_test_support import CompanionHarness
from tests.helpers.settings_snapshot import with_settings_reader

arxiv_codex_summary = importlib.import_module("plugins.arxiv_filter.codex_summary")
arxiv_filter        = importlib.import_module("plugins.arxiv_filter.main")


@pytest.fixture
def mock_context(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    return with_settings_reader(
        SimpleNamespace(
            plugin_dir    = tmp_path,
            data_dir      = data_dir,
            config        = {},
            request_texts = (),
            principal     = PluginPrincipal(
                kind              = "scheduled_system",
                schedule_delivery = "broadcast",
                delivery_targets  = (DeliveryTarget("group", 101),),
            ),
            capabilities = PluginCapabilities(),
            state        = {},
            list_plugins = lambda: ["arxiv_filter", "xiaoqing_companion"],
        )
    )


@pytest.fixture
def mock_event():
    """模拟事件"""
    return {"user_id": 12345, "group_id": 123456789, "message_type": "group"}


def _today(context) -> str:
    return now_in_configured_timezone(context).date().isoformat()


async def _drain_codex_sidecar(context) -> None:
    """等待筛选结果派生出的 Codex 摘要后台任务结束。"""

    await asyncio.gather(*list(context.state.get("arxiv_background_tasks", ())))


@pytest.mark.parametrize(
    "payload",
    [
        "{broken",
        "[]",
        '{"last_sent_date": 123}',
        '{"last_sent_date": "not-a-date"}',
        '{"offers_pending_date": "not-a-date"}',
    ],
)
def test_corrupt_status_fails_closed(temp_data_dir, payload):
    """损坏状态不能退化为“今天尚未发送”，否则定时任务可能重复群发。"""

    status_path = arxiv_filter._get_status_file_path(temp_data_dir)
    status_path.write_text(payload, encoding="utf-8")
    business_date = "2026-08-06"

    with pytest.raises(arxiv_filter._StatusFileError):
        arxiv_filter._load_update_status(temp_data_dir)
    with pytest.raises(arxiv_filter._StatusFileError):
        arxiv_filter._claim_send_today(temp_data_dir, business_date)
    assert not arxiv_filter._claim_path(temp_data_dir, business_date).exists()


@pytest.mark.asyncio
async def test_handle_default_returns_papers_for_the_listing_date(
    mock_context, mock_event, tmp_path, monkeypatch
):
    """默认命令按 arXiv 页面上的列表日期筛选并回复论文"""
    ArxivWorld(monkeypatch, tmp_path, list_date="2026-08-06", titles=["Pulsar timing"])

    result = await arxiv_filter.handle(
        PluginRequest(command="arxiv", args="", event=mock_event), mock_context
    )

    assert result is not None
    result_text = str(result)
    assert "Pulsar timing" in result_text
    assert "2026-08-06" in result_text


@pytest.mark.asyncio
async def test_handle_enables_codex_sidecar_only_when_core_grants_it(
    mock_context,
    mock_event,
    tmp_path,
    monkeypatch,
):
    # 能不能附带 Codex 摘要由 Core 按 /codex 的声明决定，插件只看能力是否发出。
    ArxivWorld(monkeypatch, tmp_path, list_date="2026-08-06", titles=["Pulsar timing"])
    service = AsyncMock(return_value="queued")
    mock_context.principal = PluginPrincipal(kind="user", user_id=12345, group_id=123456789)
    mock_context.capabilities = PluginCapabilities(
        is_bot_admin        = True,
        codex_arxiv_summary = service,
    )

    await arxiv_filter.handle(
        PluginRequest(command="arxiv", args="", event=mock_event), mock_context
    )
    await _drain_codex_sidecar(mock_context)

    service.assert_awaited_once_with(
        date  = "2026-08-06",
        links = ["https://arxiv.org/abs/2607.00001"],
    )

    mock_context.state = {}
    mock_context.capabilities = PluginCapabilities(is_bot_admin=True)
    await arxiv_filter.handle(
        PluginRequest(command="arxiv", args="", event=mock_event), mock_context
    )

    assert not mock_context.state.get("arxiv_background_tasks")
    service.assert_awaited_once()


@pytest.mark.parametrize(
    ("probabilities", "predictions"),
    [
        ([], [1]),
        ([1.0], []),
        ([float("nan")], [1]),
        ([0.8], [2]),
        ([0.8], [True]),
    ],
)
def test_inference_rejects_invalid_backend_output(monkeypatch, probabilities, predictions):
    from plugins.arxiv_filter.inference import knn_backend, runner

    params = SimpleNamespace(model_type="knn", input_mode="title_only", threshold=0.5, batch_size=1)
    monkeypatch.setattr(knn_backend, "run_knn_inference", lambda *_: (probabilities, predictions))
    with pytest.raises(ValueError):
        runner._dispatch_inference(params, runner.pd.DataFrame({"Title": ["Pulsar timing"]}))


@pytest.mark.asyncio
async def test_scheduled_zero_targets_skip_before_claim_or_inference(
    mock_context,
    tmp_path,
    monkeypatch,
):
    world = ArxivWorld(monkeypatch, tmp_path, list_date=_today(mock_context))
    mock_context.principal = PluginPrincipal(kind="scheduled_system", delivery_targets=())
    mock_context.capabilities = PluginCapabilities(is_system=True)

    assert await arxiv_filter.scheduled_check(mock_context) == []
    assert await arxiv_filter.scheduled_final_check(mock_context) == []

    assert world.requests == []
    assert list(mock_context.data_dir.glob("claim-*")) == []


ME    = 10001  # 给过论文反馈的人
OWNER = 10002  # 部署配置 offer_scopes 里写的人
GROUP = 20001  # 定时推送的目标群
# 当天的列表：第 1、2、3 篇的向量分别是 (0.8, 0.6)、(0.6, 0.8)、(1, 0)，兴趣库只有 (1, 0)，
# 三篇都是正例，原分数从高到低是第 3、1、2 篇。
TITLES  = ("Accretion burst", "Magnetar flare", "Pulsar timing")
VECTORS = {"pulsar": (1.0, 0.0), "accretion": (0.8, 0.6), "magnetar": (0.6, 0.8)}


def _papers_world(monkeypatch, tmp_path, context) -> ArxivWorld:
    """今天的列表是 ``TITLES``；k-NN 模型同时给重排当编码器。"""

    world = ArxivWorld(monkeypatch, tmp_path, list_date=_today(context), titles=TITLES)
    install_fake_encoder(monkeypatch, VECTORS)
    use_plugin_config(monkeypatch, tmp_path, {"model": {"knn_path": str(world.model_dir)}})
    return world


def _schedule(context, companion) -> None:
    """定时任务的身份：推送到 ``GROUP``，部署配置让 ``OWNER`` 的账本也收论文。"""

    context.principal = PluginPrincipal(
        kind="scheduled_system", delivery_targets=(DeliveryTarget("group", GROUP),)
    )
    context.capabilities = PluginCapabilities(is_system=True, companion=companion)
    context.config = {"plugins": {"arxiv_filter": {"offer_scopes": (f"u{OWNER}",)}}}


def _titles(harness: CompanionHarness, scope: str) -> list[str]:
    return [offer["title"] for offer in harness.inbox(scope)]


def _flaky_ledger(harness: CompanionHarness, failing: set[str]) -> SimpleNamespace:
    """真的账本，只是递进 ``failing`` 里那几本时不答复（和账本超时、出错时一样，``offer_material`` 得到 None）。"""

    ledger = harness.service("arxiv_filter")

    async def offer(payload):
        if payload["scope"] in failing:
            raise TimeoutError
        return await ledger.offer(payload)

    return SimpleNamespace(offer=offer)


@pytest.mark.asyncio
@pytest.mark.parametrize("final_ack", [True, None])
async def test_scheduled_push_offers_top_papers_once_per_paper(
    mock_context, tmp_path, monkeypatch, final_ack
):
    _papers_world(monkeypatch, tmp_path, mock_context)
    harness = CompanionHarness(tmp_path, f"g{GROUP}", f"u{OWNER}")
    _schedule(mock_context, harness.service("arxiv_filter"))

    first = await arxiv_filter.scheduled_check(mock_context)

    assert "Magnetar flare" in str(first), "推送的列表照旧有全部论文"
    for scope in (f"g{GROUP}", f"u{OWNER}"):
        offers = harness.inbox(scope)
        assert [offer["title"] for offer in offers] == ["Pulsar timing", "Accretion burst"]
        assert [offer["tags"] for offer in offers] == [["astro-ph", "pulsar"], ["astro-ph"]]
        paper = offers[0]
        assert (paper["source"], paper["kind"], paper["dedupe_key"]) == (
            "arxiv_filter",
            "paper",
            "2607.00003",
        )
        assert paper["source_ref"] == "https://arxiv.org/abs/2607.00003"
        assert "Pulsar timing" in paper["detail"] and paper["source_ref"] in paper["detail"]
        assert paper["due_at"] is None
        fresh = paper["expires_at"] - paper["offered_at"]
        assert fresh == pytest.approx(arxiv_filter.PAPER_FRESH_SECONDS, abs=1)

    # 推送没送达、下一轮定时检查重跑：同一篇论文不会再进一次账本
    await first[0].receipt.record(False)
    retried = await arxiv_filter.scheduled_check(mock_context)
    assert retried
    await retried[0].receipt.record(final_ack)
    assert await arxiv_filter.scheduled_check(mock_context) == []
    assert _titles(harness, f"g{GROUP}") == ["Pulsar timing", "Accretion burst"]


@pytest.mark.asyncio
@pytest.mark.parametrize("ledger", ["offer_scopes", "feedback"])
async def test_without_push_groups_the_ledgers_still_get_papers_once_a_day(
    mock_context, tmp_path, monkeypatch, ledger
):
    world   = _papers_world(monkeypatch, tmp_path, mock_context)
    harness = CompanionHarness(tmp_path, f"u{OWNER}")
    if ledger == "offer_scopes":
        mock_context.config = {"plugins": {"arxiv_filter": {"offer_scopes": (f"u{OWNER}",)}}}
    else:
        # 他在私聊里看过今天的列表，记了一条反馈
        event = {"user_id": OWNER, "message_type": "private"}
        mock_context.principal = PluginPrincipal(kind="user", user_id=OWNER, is_private=True)
        await arxiv_filter.handle(
            PluginRequest(command="arxiv", args="", event=event), mock_context
        )
        await arxiv_filter.handle(
            PluginRequest(command="arxiv", args="feedback 2 相关", event=event), mock_context
        )

    # 纯私聊部署：定时任务没有广播群
    codex = AsyncMock(return_value="queued")
    mock_context.principal = PluginPrincipal(kind="scheduled_system", delivery_targets=())
    mock_context.capabilities = PluginCapabilities(
        is_system           = True,
        companion           = harness.service("arxiv_filter"),
        codex_arxiv_summary = codex,
    )

    assert await arxiv_filter.scheduled_check(mock_context) == [], "没有群就没有群消息"
    await _drain_codex_sidecar(mock_context)

    assert [offer["kind"] for offer in harness.inbox(f"u{OWNER}")] == ["paper", "paper"]
    codex.assert_not_awaited()
    assert arxiv_filter._should_send_today(mock_context.data_dir, _today(mock_context)) is False
    assert list(mock_context.data_dir.glob("claim-*")) == []

    # 今天已经递过：之后的定时检查不再抓取、不再筛选
    fetched = len(world.requests)
    assert await arxiv_filter.scheduled_check(mock_context) == []
    assert len(world.requests) == fetched


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", ["removed", "unreadable"])
async def test_pending_offers_use_the_delivery_snapshot(
    mock_context, tmp_path, monkeypatch, damage
):
    world   = _papers_world(monkeypatch, tmp_path, mock_context)
    harness = CompanionHarness(tmp_path, f"g{GROUP}", f"u{OWNER}")
    failing = {f"u{OWNER}"}
    _schedule(mock_context, _flaky_ledger(harness, failing))
    pushed = await arxiv_filter.scheduled_check(mock_context)
    await pushed[0].receipt.record(True)
    fetched = len(world.requests)

    # 删除或破坏反馈页面的候选缓存，未收到的用户仍从投递快照补齐。
    failing.clear()
    candidates = mock_context.data_dir / "candidates" / f"{_today(mock_context)}.json"
    if damage == "removed":
        candidates.unlink()
    else:
        candidates.write_text("{broken", encoding="utf-8")
    assert await arxiv_filter.scheduled_check(mock_context) == []
    assert _titles(harness, f"u{OWNER}") == _titles(harness, f"g{GROUP}")
    assert len(_titles(harness, f"u{OWNER}")) == 2
    assert len(world.requests) == fetched
    assert arxiv_filter._should_send_today(mock_context.data_dir, _today(mock_context)) is False


@pytest.mark.asyncio
async def test_feedback_reranks_only_its_own_ledger(mock_context, tmp_path, monkeypatch):
    _papers_world(monkeypatch, tmp_path, mock_context)
    harness = CompanionHarness(tmp_path, f"g{GROUP}", f"u{ME}")
    event   = {"user_id": ME, "message_type": "private"}

    # 私聊里看过今天的列表，标第 2 篇相关、第 3 篇不相关；agent 代办时原话由 Core 交来
    mock_context.principal = PluginPrincipal(kind="user", user_id=ME, is_private=True)
    await arxiv_filter.handle(PluginRequest(command="arxiv", args="", event=event), mock_context)
    liked = await arxiv_filter.handle(
        PluginRequest(command="arxiv", args="feedback 2 相关", event=event), mock_context
    )
    mock_context.request_texts = ("第一篇和我做的没关系",)
    await arxiv_filter.handle(
        PluginRequest(command="arxiv", args="反馈 2607.00003v2 不相关", event=event),
        mock_context,
    )
    assert "Magnetar flare" in str(liked) and "相关" in str(liked)

    lines    = (mock_context.data_dir / "feedback" / f"u{ME}.jsonl").read_text("utf-8")
    recorded = [json.loads(line) for line in lines.splitlines()]
    assert [(entry["arxiv_id"], entry["verdict"]) for entry in recorded] == [
        ("2607.00002", "relevant"),
        ("2607.00003", "irrelevant"),
    ]
    assert recorded[0]["words"] == "2 相关"
    assert recorded[1]["words"] == "第一篇和我做的没关系"
    assert recorded[1]["title"] == "Pulsar timing"

    _schedule(mock_context, harness.service("arxiv_filter"))
    await arxiv_filter.scheduled_check(mock_context)

    assert _titles(harness, f"u{ME}") == ["Magnetar flare", "Accretion burst"]
    assert _titles(harness, f"g{GROUP}") == ["Pulsar timing", "Accretion burst"], (
        "私聊里的反馈不改变群里的排序"
    )


temp_app_root = _fixture_support.temp_app_root


restore_logging = _fixture_support.restore_logging


logged_lines = _fixture_support.logged_lines


CANARY = "SECRET_CANARY"


SENSITIVE_ERROR = (
    f"用户原话 {CANARY} "
    f"Authorization: Bearer {CANARY} token={CANARY} Cookie: session={CANARY} "
    f'{{"api_key": "{CANARY}"}} '
    f"https://user:password@example.test/api?token={CANARY} "
    rf"C:\Users\user\{CANARY}.txt /home/user/{CANARY}"
)


_FORBIDDEN = (CANARY, "Authorization", "Cookie", "user:password", "C:\\Users\\user", "/home/user")


def _leaking_sync(*_args: object, **_kwargs: object) -> NoReturn:
    raise RuntimeError(SENSITIVE_ERROR)


@pytest.mark.asyncio
async def test_arxiv_public_unexpected_error_never_echoes_internal_details(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    logged_lines: LoggedLines,
    temp_app_root: Path,
) -> None:
    # 数据源日期与模型推理各抛一次带探针的异常，核对回复和两条日志的关联。
    monkeypatch.setattr(arxiv_filter, "_check_arxiv_update_date", _leaking_sync)
    monkeypatch.setattr(arxiv_filter, "_inference_func", _leaking_sync)
    monkeypatch.setenv("ARXIV_MODEL_PATH", str(tmp_path))
    monkeypatch.setattr(arxiv_filter, "load_plugin_config", lambda: {})
    app = app_with_plugin_commands(temp_app_root, "arxiv_filter", arxiv_filter.handle)
    try:
        response = await app.dispatcher.run_command_text(
            "/arxiv", user_id=1, group_id=None, request_id="arxiv", operation_id="canary"
        )
    finally:
        await app.scheduler.shutdown_async()

    text  = text_segments_text(response)
    reply = public_error_reply(text)
    assert reply["type_name"] == "RuntimeError"
    assert reply["request_id"] == "arxiv.command.canary"
    assert logged_lines.request_ids_of("public_error") == ["arxiv.command.canary"] * 2
    log_text = "\n".join(logged_lines.lines())
    for component in ("arxiv_filter.source_date", "dispatcher.command.arxiv_filter.arxiv"):
        message = logged_lines.line_with(f"component={component}")["message"]
        name, fields = event_fields(message)
        assert name == "public_error"
        assert fields["category"] == "internal"
        assert fields["error"] == "RuntimeError"
        if component == "dispatcher.command.arxiv_filter.arxiv":
            assert fields["error.at"] == reply["location"]
    for forbidden in _FORBIDDEN:
        assert forbidden not in text and forbidden not in log_text
