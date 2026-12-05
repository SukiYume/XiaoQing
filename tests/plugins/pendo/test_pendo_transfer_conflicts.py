"""导入时区、冲突和分页。"""

from __future__ import annotations

import io
from typing import Any

import pytest

import tests.helpers.pendo_web_transfer_test_support as _fixture_support
from plugins.pendo.services.db import Database
from plugins.pendo.web.services.transfer_bundle import read_bundle
from tests.helpers.pendo_web_transfer_test_support import (
    OWNER_ID,
    build_sample_bundle_bytes,
)

auth_headers = _fixture_support.auth_headers


def test_transfer_logs_endpoint(client: Any, temp_db: Database, auth_headers: dict):
    temp_db.log_transfer(
        owner_id       = OWNER_ID,
        action         = "export",
        filename       = "test.pendo.zip",
        types          = ["task"],
        record_count   = 5,
        result_summary = {"counts": {"task": 5}},
    )

    response = client.get("/api/transfer/logs", headers=auth_headers)

    assert response.status_code == 200
    body = response.json()["data"]
    assert len(body["logs"]) >= 1
    assert body["logs"][0]["action"] == "export"


def test_import_source_timezone_normalizes_naive_and_aware_datetimes_to_utc():
    from plugins.pendo.web.services.bundle_import import inspect_bundle_bytes

    bundle = build_sample_bundle_bytes(
        {
            "event": [
                {
                    "_type"     : "event",
                    "_schema"   : 2,
                    "id"        : "tz-event",
                    "title"     : "DST transition",
                    "start_time": "2026-03-08T01:30:00",
                    "end_time"  : "2026-03-08T03:30:00",
                    "created_at": "2026-03-07T20:00:00-08:00",
                    "updated_at": "2026-03-08T04:00:00",
                }
            ]
        },
        timezone_name="America/New_York",
    )

    _parsed, records, errors = inspect_bundle_bytes(bundle)

    assert errors == []
    assert records[0]["start_time"] == "2026-03-08T06:30:00+00:00"
    assert records[0]["end_time"] == "2026-03-08T07:30:00+00:00"
    assert records[0]["created_at"] == "2026-03-08T04:00:00+00:00"
    assert records[0]["updated_at"] == "2026-03-08T08:00:00+00:00"


@pytest.mark.parametrize(
    "local_time,expected_message",
    [
        ("2026-03-08T02:30:00", "Nonexistent local time"),
        ("2026-11-01T01:30:00", "Ambiguous local time"),
    ],
)
def test_import_source_timezone_rejects_unrepresentable_dst_wall_times(
    local_time: str,
    expected_message: str,
):
    from plugins.pendo.web.services.bundle_import import inspect_bundle_bytes

    bundle = build_sample_bundle_bytes(
        {
            "event": [
                {
                    "_type"     : "event",
                    "_schema"   : 2,
                    "id"        : "bad-dst",
                    "title"     : "bad DST",
                    "start_time": local_time,
                }
            ]
        },
        timezone_name="America/New_York",
    )

    _parsed, records, errors = inspect_bundle_bytes(bundle)

    assert records == []
    assert len(errors) == 1
    assert expected_message in errors[0]["message"]


def test_all_import_endpoints_reject_total_record_limit_across_files(
    client: Any,
    temp_db: Database,
    auth_headers: dict,
    monkeypatch,
):
    from plugins.pendo.web.services import transfer_bundle

    monkeypatch.setattr(transfer_bundle, "MAX_IMPORT_RECORDS", 20_000)
    tasks  = [{"_type": "task", "_schema": 2} for _ in range(10_001)]
    notes  = [{"_type": "note", "_schema": 2} for _ in range(10_000)]
    bundle = build_sample_bundle_bytes({"task": tasks, "note": notes})
    before = temp_db.get_connection().execute("SELECT COUNT(*) FROM items").fetchone()[0]

    for path in ("/api/transfer/import/inspect", "/api/transfer/import/execute"):
        response = client.post(path, headers=auth_headers, content=bundle)
        assert response.status_code == 413, (path, response.text)
    after = temp_db.get_connection().execute("SELECT COUNT(*) FROM items").fetchone()[0]
    assert after == before


def test_total_record_limit_accepts_exact_boundary_across_files():
    tasks  = [{"_type": "task", "_schema": 2} for _ in range(10_000)]
    notes  = [{"_type": "note", "_schema": 2} for _ in range(10_000)]
    bundle = build_sample_bundle_bytes({"task": tasks, "note": notes})

    parsed = read_bundle(io.BytesIO(bundle))

    assert sum(summary["count"] for summary in parsed.file_summaries) == 20_000


@pytest.mark.parametrize("query", ["limit=0", "limit=101", "offset=-1"])
def test_transfer_logs_http_query_constraints_return_422(
    client: Any, auth_headers: dict[str, str], query: str
) -> None:
    """HTTP 层在进入数据库前拒绝越界日志分页。"""

    response = client.get(f"/api/transfer/logs?{query}", headers=auth_headers)
    assert response.status_code == 422
