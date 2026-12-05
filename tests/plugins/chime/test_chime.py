"""CHIME/FRB 插件的运行时契约与状态测试。"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.delivery import load_pending
from core.message import PluginRequest
from plugins.chime import main as chime
from tests.helpers.app_test_support import run_targeted_schedule
from tests.helpers.assertions import logged_events
from tests.helpers.filesystem_faults import fail_replace_onto
from tests.helpers.http import AiohttpResponse, QueuedAiohttpSession
from tests.helpers.settings_snapshot import with_settings_reader


@pytest.fixture
def chime_context(tmp_path: Path) -> SimpleNamespace:
    data_dir = tmp_path / "chime-data"
    data_dir.mkdir()
    return SimpleNamespace(
        data_dir     = data_dir,
        state        = {},
        http_session = MagicMock(),
        request_id   = "test-chime",
    )


def _payload(
    name: str      = "FRB20260714A",
    timestamp: str = "2026-07-14T00:00:00",
    *,
    pulse_key: str = "260714",
) -> dict[str, dict]:
    return {
        name: {
            pulse_key: {
                "timestamp": {"value": timestamp},
                "dm"       : {"value": "123.4"},
                "snr"      : {"value": "18.0"},
            },
            "ra" : {"value": "12:34:56"},
            "dec": {"value": "+01:02:03"},
        }
    }


def _frb(
    name: str      = "FRB20260714A",
    timestamp: str = "2026-07-14T00:00:00",
) -> chime.FRBData:
    data = _payload(name, timestamp)
    return chime.FRBData(name, data[name])


def _history_path(context: SimpleNamespace) -> Path:
    return context.data_dir / "chime_history.json"


def _write_history(context: SimpleNamespace, mapping: object) -> None:
    """把历史基线按插件自己的文件名写进真实数据目录（紧凑排版，便于发现被重写）。"""
    _history_path(context).write_text(json.dumps(mapping, separators=(",", ":")), encoding="utf-8")


def _read_history(context: SimpleNamespace) -> dict[str, str]:
    return json.loads(_history_path(context).read_text(encoding="utf-8"))


class _GatedResponse(AiohttpResponse):
    """HTTP 响应在进入时先停在屏障上，用来在网络边界制造并发的冷请求。"""

    def __init__(self, body: bytes, entered: asyncio.Event, release: asyncio.Event) -> None:
        super().__init__(body, media_type="application/json")
        self._entered = entered
        self._release = release

    async def __aenter__(self) -> AiohttpResponse:
        self._entered.set()
        await self._release.wait()
        return self


class TestChimeParsingAndHistory:
    def test_parse_skips_invalid_records_without_logging_raw_name(
        self,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        malicious_name       = "FRB-BAD\nSECRET"
        data                 = _payload()
        data[malicious_name] = _payload("FRB-BAD")["FRB-BAD"]

        with caplog.at_level(logging.DEBUG):
            parsed = chime.parse_frb_data(data)

        assert [item.name for item in parsed] == ["FRB20260714A"]
        [skipped] = logged_events(caplog, "catalog.entries_invalid")
        assert skipped.fields["invalid_count"] == 1
        assert "SECRET" not in caplog.text

    def test_parse_rejects_an_oversized_catalog(self) -> None:
        catalog: dict[str, dict] = {}
        for index in range(5_000):
            catalog.update(_payload(f"FRB{index:05d}"))
        assert len(chime.parse_frb_data(catalog)) == 5_000

        catalog.update(_payload("FRB05000"))
        assert chime.parse_frb_data(catalog) == []

    def test_find_updates_uses_chronology_and_merge_never_regresses(self) -> None:
        old = {
            "FRB-A"      : "2026-07-14T00:00:00",
            "FRB-B"      : "2026-07-14T00:00:00",
            "FRB-MISSING": "2026-07-10T00:00:00",
        }
        current = [
            _frb("FRB-A", "2026-07-15T00:00:00"),
            _frb("FRB-B", "2026-07-13T00:00:00"),
            _frb("FRB-NEW", "2026-07-14T12:00:00"),
        ]

        new_repeaters, new_pulses = chime.find_updates(current, old)
        merged = chime.merge_history(old, current)

        assert [item.name for item in new_repeaters] == ["FRB-NEW"]
        assert [item.name for item in new_pulses] == ["FRB-A"]
        assert merged == {
            "FRB-A"      : "2026-07-15T00:00:00",
            "FRB-B"      : "2026-07-14T00:00:00",
            "FRB-MISSING": "2026-07-10T00:00:00",
            "FRB-NEW"    : "2026-07-14T12:00:00",
        }


@pytest.mark.asyncio
async def test_list_command_sorts_latest_frbs_without_reading_history(
    monkeypatch: pytest.MonkeyPatch,
    chime_context: SimpleNamespace,
) -> None:
    _history_path(chime_context).write_text("{broken", encoding="utf-8")
    data = {}
    data.update(_payload("FRB-A", "2026-07-13T00:00:00"))
    data.update(_payload("FRB-B", "2026-07-15T00:00:00"))
    data.update(_payload("FRB-C", "2026-07-14T00:00:00"))
    data.update(_payload("FRB-D", "2026-07-12T00:00:00"))
    data.update(_payload("FRB-E", "2026-07-11T00:00:00"))
    data.update(_payload("FRB-F", "2026-07-10T00:00:00"))
    monkeypatch.setattr(chime, "fetch_chime_repeaters", AsyncMock(return_value=data))

    result = await chime.handle(
        PluginRequest(command="chime", args="list", event={}), chime_context
    )

    text = str(result)
    assert text.index("FRB-B") < text.index("FRB-A")
    assert "FRB-F" not in text
    assert "共 6 个" in text


@pytest.mark.asyncio
async def test_catalog_cache_coalesces_concurrent_cold_requests(
    monkeypatch: pytest.MonkeyPatch,
    chime_context: SimpleNamespace,
) -> None:
    chime_context.state = {}
    monkeypatch.setattr(chime, "_CATALOG_FETCH_LOCK", asyncio.Lock())
    entered = asyncio.Event()
    release = asyncio.Event()
    data    = _payload()
    session = QueuedAiohttpSession(
        _GatedResponse(json.dumps(data).encode("utf-8"), entered, release),
    )
    chime_context.http_session = session

    first = asyncio.create_task(chime.fetch_chime_repeaters(chime_context))
    await entered.wait()
    second = asyncio.create_task(chime.fetch_chime_repeaters(chime_context))
    await asyncio.sleep(0)

    assert len(session.requests) == 1
    release.set()
    assert await asyncio.gather(first, second) == [data, data]
    assert len(session.requests) == 1


@pytest.mark.asyncio
async def test_specific_frb_query_is_case_insensitive(
    monkeypatch: pytest.MonkeyPatch,
    chime_context: SimpleNamespace,
) -> None:
    monkeypatch.setattr(chime, "fetch_chime_repeaters", AsyncMock(return_value=_payload()))

    result = await chime.handle(
        PluginRequest(command="chime", args="frb20260714a", event={}), chime_context
    )

    assert "FRB: FRB20260714A" in str(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("args", ["unknown-subcommand", "list extra", "--help"])
async def test_invalid_command_returns_local_help_without_fetching(
    args: str,
    monkeypatch: pytest.MonkeyPatch,
    chime_context: SimpleNamespace,
) -> None:
    fetch = AsyncMock()
    monkeypatch.setattr(chime, "fetch_chime_repeaters", fetch)

    result = await chime.handle(PluginRequest(command="chime", args=args, event={}), chime_context)

    assert "CHIME" in str(result)
    if args == "unknown-subcommand":
        assert "未知命令" in str(result)
    fetch.assert_not_awaited()


@pytest.mark.asyncio
async def test_unavailable_catalog_returns_stable_message(
    monkeypatch: pytest.MonkeyPatch,
    chime_context: SimpleNamespace,
) -> None:
    monkeypatch.setattr(chime, "fetch_chime_repeaters", AsyncMock(return_value=None))

    result = await chime.handle(PluginRequest(command="chime", args="", event={}), chime_context)

    assert "无法获取" in str(result)


@pytest.mark.asyncio
async def test_manual_preview_never_saves_history(
    monkeypatch: pytest.MonkeyPatch,
    chime_context: SimpleNamespace,
) -> None:
    data = _payload(timestamp="2026-07-15T00:00:00")
    _write_history(chime_context, {"FRB20260714A": "2026-07-14T00:00:00"})
    before = _history_path(chime_context).read_bytes()
    monkeypatch.setattr(chime, "fetch_chime_repeaters", AsyncMock(return_value=data))

    result = await chime.handle(PluginRequest(command="chime", args="", event={}), chime_context)

    assert "检测到新脉冲" in str(result)
    assert _history_path(chime_context).read_bytes() == before
    assert not (chime_context.data_dir / "chime_delivery.json").exists()


@pytest.mark.asyncio
async def test_scheduled_chime_commits_history_only_after_delivery(
    monkeypatch: pytest.MonkeyPatch,
    chime_context: SimpleNamespace,
) -> None:
    chime_context.default_groups = lambda: [123]
    chime_context.send_action = AsyncMock(return_value=False)
    monkeypatch.setattr(chime, "fetch_chime_repeaters", AsyncMock(return_value=_payload()))

    await run_targeted_schedule(chime, chime.scheduled_check, chime_context)
    assert not _history_path(chime_context).exists()
    retained = load_pending(chime_context.data_dir / "chime_delivery.json")
    assert retained is not None
    assert retained.delivered == set()

    chime_context.send_action = AsyncMock(return_value=True)
    await run_targeted_schedule(chime, chime.scheduled_check, chime_context)

    assert _read_history(chime_context) == {"FRB20260714A": "2026-07-14T00:00:00"}
    assert load_pending(chime_context.data_dir / "chime_delivery.json") is None


@pytest.mark.asyncio
async def test_scheduled_chime_uses_at_most_once_policy_for_unknown_delivery(
    monkeypatch: pytest.MonkeyPatch,
    chime_context: SimpleNamespace,
    caplog: pytest.LogCaptureFixture,
) -> None:
    chime_context.default_groups = lambda: [123]
    chime_context.send_action = AsyncMock(return_value=None)
    monkeypatch.setattr(chime, "fetch_chime_repeaters", AsyncMock(return_value=_payload()))

    with caplog.at_level(logging.WARNING):
        await run_targeted_schedule(chime, chime.scheduled_check, chime_context)

    assert _read_history(chime_context) == {"FRB20260714A": "2026-07-14T00:00:00"}
    assert load_pending(chime_context.data_dir / "chime_delivery.json") is None
    chime_context.send_action.assert_awaited_once()


@pytest.mark.asyncio
async def test_scheduled_update_without_target_keeps_history(
    monkeypatch: pytest.MonkeyPatch,
    chime_context: SimpleNamespace,
) -> None:
    chime_context.default_groups = lambda: []
    chime_context.send_action    = AsyncMock()
    monkeypatch.setattr(chime, "fetch_chime_repeaters", AsyncMock(return_value=_payload()))

    await run_targeted_schedule(chime, chime.scheduled_check, chime_context)

    assert not _history_path(chime_context).exists()
    assert load_pending(chime_context.data_dir / "chime_delivery.json") is None


@pytest.mark.asyncio
async def test_scheduled_corrupt_history_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    chime_context: SimpleNamespace,
) -> None:
    send = AsyncMock(return_value=True)
    chime_context.default_groups = lambda: [123]
    chime_context.send_action    = send
    monkeypatch.setattr(chime, "fetch_chime_repeaters", AsyncMock(return_value=_payload()))
    _history_path(chime_context).write_text("[]", encoding="utf-8")

    assert await chime.scheduled_check(chime_context) == []
    send.assert_not_awaited()
    assert _history_path(chime_context).read_text(encoding="utf-8") == "[]"
    assert not (chime_context.data_dir / "chime_delivery.json").exists()


@pytest.mark.asyncio
async def test_delivery_ack_persistence_failure_stops_fanout(
    monkeypatch: pytest.MonkeyPatch,
    chime_context: SimpleNamespace,
) -> None:
    chime_context.default_groups = lambda: [101, 202]
    chime_context.send_action = AsyncMock(return_value=True)
    path = chime_context.data_dir / "chime_delivery.json"
    chime.create_pending(
        path,
        event_id = "chime:test-ack",
        payload  = list(chime.segments("message")),
        targets  = chime.default_group_targets(chime_context),
        commit   = {"history": {"FRB-A": "2026-07-14T00:00:00"}},
    )

    async def fail_after_send(_action):
        fail_replace_onto(monkeypatch, "chime_delivery.json", "disk failed")
        return True

    chime_context.send_action.side_effect = fail_after_send

    await run_targeted_schedule(chime, chime.scheduled_check, chime_context)
    assert chime_context.send_action.await_count == 1
    persisted = load_pending(path)
    assert persisted is not None
    assert persisted.delivered == set()


def _chime_context(tmp_path: Path, groups: list[int]) -> SimpleNamespace:
    return SimpleNamespace(
        data_dir       = tmp_path,
        state          = {},
        default_groups = lambda: groups,
        send_action    = AsyncMock(),
    )


def _chime_payload() -> dict:
    return {
        "FRB20260714A": {
            "260714": {
                "timestamp": {"value": "2026-07-14T00:00:00"},
                "dm"       : {"value": "123.4"},
                "snr"      : {"value": "18.0"},
            },
            "ra" : {"value": "12:34:56"},
            "dec": {"value": "+01:02:03"},
        }
    }


@pytest.mark.asyncio
async def test_chime_partial_fanout_retries_only_unacknowledged_group(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = _chime_context(tmp_path, [101, 202])
    fetch = AsyncMock(return_value=_chime_payload())
    monkeypatch.setattr(chime, "fetch_chime_repeaters", fetch)
    context.send_action = AsyncMock(side_effect=[True, False])

    await run_targeted_schedule(chime, chime.scheduled_check, context)

    pending = load_pending(tmp_path / "chime_delivery.json")
    assert pending is not None
    assert pending.delivered == {"group:101"}
    assert chime.load_history(context) == {}

    context.send_action = AsyncMock(return_value=True)
    await run_targeted_schedule(chime, chime.scheduled_check, context)

    assert fetch.await_count == 1
    assert context.send_action.await_count == 1
    assert context.send_action.await_args.args[0]["params"]["group_id"] == 202
    assert chime.load_history(context) == {"FRB20260714A": "2026-07-14T00:00:00"}
    assert load_pending(tmp_path / "chime_delivery.json") is None


@pytest.mark.asyncio
async def test_corrupt_chime_fanout_fails_closed_without_resending(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = _chime_context(tmp_path, [101, 202])
    fetch = AsyncMock(return_value=_chime_payload())
    monkeypatch.setattr(chime, "fetch_chime_repeaters", fetch)
    context.send_action = AsyncMock(side_effect=[True, False])
    await run_targeted_schedule(chime, chime.scheduled_check, context)
    (tmp_path / "chime_delivery.json").write_text("{broken", encoding="utf-8")

    context.send_action = AsyncMock(return_value=True)
    await run_targeted_schedule(chime, chime.scheduled_check, context)

    context.send_action.assert_not_awaited()
    assert fetch.await_count == 1
    assert chime.load_history(context) == {}


@pytest.mark.asyncio
async def test_chime_commit_before_outbox_clear_does_not_resend(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = _chime_context(tmp_path, [101])
    fetch = AsyncMock(return_value=_chime_payload())
    monkeypatch.setattr(chime, "fetch_chime_repeaters", fetch)
    real_replace = os.replace
    crashes      = 0

    def replace_that_crashes_once_history_is_committed(src, dst, *args, **kwargs) -> None:
        # 在 OS 层模拟崩溃：历史基线已落盘后，第一次改写发送队列文件失败。
        nonlocal crashes
        if Path(dst).name == "chime_delivery.json" and chime.load_history(context) and not crashes:
            crashes += 1
            raise OSError("crash before outbox clear")
        real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", replace_that_crashes_once_history_is_committed)
    context.send_action = AsyncMock(return_value=True)

    await run_targeted_schedule(chime, chime.scheduled_check, context)
    assert crashes == 1
    assert context.send_action.await_count == 1
    assert chime.load_history(context) == {"FRB20260714A": "2026-07-14T00:00:00"}

    context.send_action = AsyncMock(return_value=True)
    await run_targeted_schedule(chime, chime.scheduled_check, context)

    context.send_action.assert_not_awaited()
    assert fetch.await_count == 1
    assert load_pending(tmp_path / "chime_delivery.json") is None


def _context(tmp_path: Path, session: QueuedAiohttpSession, *, proxy: str = "") -> SimpleNamespace:
    return with_settings_reader(
        SimpleNamespace(
            http_session = session,
            data_dir     = tmp_path,
            state        = {},
            secrets      = {"plugins": {"github": {"proxy": proxy}}},
        )
    )


@pytest.mark.asyncio
async def test_chime_reads_bounded_json(tmp_path: Path) -> None:
    response = AiohttpResponse(
        b'{"FRB1":{"240101":{"timestamp":{"value":"new"}}}}',
        url        = chime.CHIME_API_URL,
        media_type = "application/json",
    )
    session = QueuedAiohttpSession(response)

    result = await chime.fetch_chime_repeaters(_context(tmp_path, session))

    assert result == {"FRB1": {"240101": {"timestamp": {"value": "new"}}}}
    method, url, kwargs = session.requests[0]
    assert method == "POST"
    assert url == chime.CHIME_API_URL
    assert kwargs["allow_redirects"] is False
    assert kwargs["auto_decompress"] is False
    assert kwargs["timeout"] == 30
