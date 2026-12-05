"""导出范围、预览和下载。"""

from __future__ import annotations

import io
import json
import zipfile
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest

import tests.helpers.pendo_web_transfer_test_support as _fixture_support
from plugins.pendo.services.db import Database
from plugins.pendo.web.api import transfer as transfer_api
from tests.helpers.pendo_web_transfer_test_support import (
    OWNER_ID,
    seed_items,
)

auth_headers = _fixture_support.auth_headers


def test_export_preview_rejects_reversed_custom_range(client: Any, auth_headers: dict):
    response = client.post(
        "/api/transfer/export/preview",
        headers = auth_headers,
        json    = {
            "selection": {
                "types" : ["task"],
                "preset": "custom",
                "start" : "2026-03-31",
                "end"   : "2026-03-01",
            }
        },
    )

    assert response.status_code == 422
    assert "before end" in response.json()["message"]


def test_resolve_range_supports_quarter_to_date():
    start, end = transfer_api.resolve_range(
        transfer_api.ExportSelection(types=["task"], preset="quarter"),
        now=datetime(2026, 3, 30, 9, 0, 0, tzinfo=ZoneInfo("Asia/Shanghai")),
    )

    assert start.isoformat() == "2026-01-01"
    assert end.isoformat() == "2026-03-30"


@pytest.mark.parametrize(
    "payload",
    [
        {"selection": {"types": ["task"], "preset": "all", "extra": True}},
        {"selection": {"types": ["task"], "preset": "all"}, "extra": True},
    ],
)
def test_export_requests_reject_unknown_fields(
    client: Any, auth_headers: dict[str, str], payload: dict[str, Any]
) -> None:
    """导出请求的外层和选择层都不静默吞掉拼错的字段。"""

    response = client.post(
        "/api/transfer/export/preview",
        headers = auth_headers,
        json    = payload,
    )

    assert response.status_code == 422


def test_export_preview_returns_counts_by_type_and_filters_by_time_field(
    client: Any, temp_db: Database, auth_headers: dict
):
    seed_items(temp_db)

    response = client.post(
        "/api/transfer/export/preview",
        headers = auth_headers,
        json    = {
            "selection": {
                "types" : ["event", "task", "ledger", "note", "diary"],
                "preset": "custom",
                "start" : "2026-03-01",
                "end"   : "2026-03-31",
            }
        },
    )

    assert response.status_code == 200
    body = response.json()["data"]
    assert body["counts"] == {"event": 1, "task": 2, "ledger": 1, "note": 1, "diary": 1}
    assert body["total"] == 6 and body["warnings"] == []


def test_export_download_returns_bundle_with_manifest(
    client: Any, temp_db: Database, auth_headers: dict
):
    seed_items(temp_db)

    response = client.post(
        "/api/transfer/export/download",
        headers = auth_headers,
        json    = {
            "selection": {
                "types" : ["task", "note"],
                "preset": "custom",
                "start" : "2026-03-01",
                "end"   : "2026-03-31",
            }
        },
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/zip")
    assert ".pendo.zip" in response.headers["content-disposition"]

    with zipfile.ZipFile(io.BytesIO(response.content), "r") as zf:
        names = set(zf.namelist())
        assert "manifest.json" in names
        assert "data/tasks.ndjson" in names
        assert "data/notes.ndjson" in names
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["selection"]["types"] == ["task", "note"]
        assert manifest["bundle_id"]
        assert {entry["type"]: entry["count"] for entry in manifest["files"]} == {
            "task": 2,
            "note": 1,
        }
    log = temp_db.get_transfer_logs(OWNER_ID)[0]
    assert log["action"] == "export" and set(log["types"]) == {"task", "note"}


def test_export_download_includes_event_collections_for_event_graph(
    client: Any, temp_db: Database, auth_headers: dict
):
    temp_db.create_event_collection(
        {
            "id"        : "conf_2026",
            "owner_id"  : OWNER_ID,
            "kind"      : "multi_node",
            "title"     : "FRB2026会议",
            "category"  : "学术",
            "notes"     : "整体会议",
            "start_time": "2026-03-05T09:00:00",
            "end_time"  : "2026-04-01T10:00:00",
        }
    )
    temp_db.insert_item(
        {
            "id"                   : "conf_2026_m01",
            "owner_id"             : OWNER_ID,
            "type"                 : "event",
            "title"                : "摘要截止",
            "category"             : "学术",
            "start_time"           : "2026-03-05T09:00:00",
            "event_role"           : "multi_node_child",
            "event_collection_id"  : "conf_2026",
            "event_collection_kind": "multi_node",
            "event_index"          : 1,
            "event_node_key"       : "m01",
        }
    )

    response = client.post(
        "/api/transfer/export/download",
        headers = auth_headers,
        json    = {
            "selection": {
                "types" : ["event"],
                "preset": "custom",
                "start" : "2026-03-01",
                "end"   : "2026-03-31",
            }
        },
    )

    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        event      = json.loads(archive.read("data/events.ndjson"))
        collection = json.loads(archive.read("data/event_collections.ndjson"))
    assert event["event_collection_id"] == collection["id"] == "conf_2026"
    assert event["event_collection_kind"] == collection["kind"] == "multi_node"
    assert collection["_type"] == "event_collection" and collection["title"] == "FRB2026会议"


def test_legacy_task_values_remain_in_the_export(client, temp_db, auth_headers):
    seed_items(temp_db)
    with temp_db.get_connection() as conn:
        conn.execute("UPDATE items SET priority = 99 WHERE type = 'task'")
    request = {"selection": {"types": ["task"], "preset": "all"}}
    preview = client.post("/api/transfer/export/preview", json=request, headers=auth_headers)
    assert preview.status_code == 200
    assert preview.json()["data"]["counts"]["task"] == 3
    assert len(preview.json()["data"]["warnings"]) == 3
    result = client.post("/api/transfer/export/download", json=request, headers=auth_headers)
    assert result.status_code == 200
    with zipfile.ZipFile(io.BytesIO(result.content)) as archive:
        assert len(archive.read("data/tasks.ndjson").splitlines()) == 3


def test_upload_limit_applies_to_streamed_bodies(client, auth_headers, monkeypatch):
    monkeypatch.setattr(transfer_api, "MAX_UPLOAD_SIZE", 32)
    response = client.post(
        "/api/transfer/import/inspect", headers=auth_headers, content=iter([b"x" * 16] * 4)
    )
    assert response.status_code == 413
