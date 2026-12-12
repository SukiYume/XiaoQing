"""传输包格式、清单和读取边界。"""

from __future__ import annotations

import hashlib
import io
import json
import threading
import zipfile
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest

from plugins.pendo.web.api import transfer as transfer_api
from plugins.pendo.web.api.transfer import ExportSelection, _build_bundle_bytes
from plugins.pendo.web.services import transfer_bundle as transfer_bundle_module
from plugins.pendo.web.services.bundle_import import inspect_bundle_bytes
from plugins.pendo.web.services.transfer_bundle import (
    BundleValidationError,
    build_manifest,
    read_bundle,
    serialize_item,
    write_bundle,
)
from tests.helpers.pendo_test_support import insert_item
from tests.helpers.pendo_web_transfer_test_support import (
    OWNER_ID,
    build_raw_bundle,
    build_sample_bundle_bytes,
    build_single_member_manifest,
    seed_items,
)


async def test_import_planning_and_transaction_do_not_block_event_loop(
    db, client, auth_headers, monkeypatch
):
    task = {
        "_type"  : "task",
        "_schema": 2,
        "id"     : "execute-offloop",
        "title"  : "线程响应性测试",
        "status" : "open",
    }
    bundle       = build_sample_bundle_bytes({"task": [task]})
    real_execute = db.execute_import_bundle
    threads      = []
    event_thread = threading.get_ident()

    def execute(**kwargs):
        threads.append(threading.get_ident())
        return real_execute(**kwargs)

    monkeypatch.setattr(db, "execute_import_bundle", execute)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=client.app),
        base_url = str(client.base_url),
        cookies  = client.cookies,
    ) as api:
        response = await api.post(
            "/api/transfer/import/execute", headers=auth_headers, content=bundle
        )
    assert response.status_code == 200, response.text
    assert threads and all(thread != event_thread for thread in threads)
    assert response.json()["data"]["results"]["inserted"] == 1


def test_exported_records_preserve_business_fields_and_omit_owner(db):
    seed_items(db)
    records = [serialize_item(item) for item in db.get_items(OWNER_ID)]
    assert {row["_type"] for row in records} == {"event", "task", "ledger", "note", "diary"}
    assert all(row["_schema"] == 2 and "owner_id" not in row for row in records)
    by_id = {row["id"]: row for row in records}
    assert by_id["event_in"]["participants"] == ["A", "B"]
    assert by_id["ledger_in"]["amount_cents"] == 2350
    assert by_id["note_in"]["related_items"] == ["event_in"]
    assert by_id["note_in"]["references"][0]["id"] == "task_due_in"
    assert by_id["task_due_in"]["remind_times"]
    assert by_id["diary_in"]["mood"] == "happy"


def test_external_bundle_can_omit_optional_type_and_checksums():
    content  = b'{"id":"external","title":"task"}\n'
    manifest = build_manifest({"types": ["task"]}, [{"path": "data/tasks.ndjson"}], "Asia/Shanghai")
    parsed   = read_bundle(build_raw_bundle(manifest, [("data/tasks.ndjson", content)]))
    assert parsed.records_by_type["task"][0]["id"] == "external" and not parsed.errors
    assert len(parsed.warnings) == 2
    assert "sha256" in parsed.warnings[0] and "count" in parsed.warnings[1]


@pytest.mark.parametrize("limit", ["MAX_IMPORT_RECORDS", "MAX_BUNDLE_RECORDS"])
def test_read_bundle_enforces_runtime_record_limit_without_declared_count(monkeypatch, limit):
    monkeypatch.setattr(transfer_bundle_module, limit, 0)
    content  = b'\n{"_type":"task","_schema":2}\n'
    manifest = build_manifest(
        {"types": ["task"], "preset": "all", "start": None, "end": None},
        [
            {
                "path"  : "data/tasks.ndjson",
                "type"  : "task",
                "sha256": hashlib.sha256(content).hexdigest(),
            }
        ],
        "Asia/Shanghai",
    )

    with pytest.raises(transfer_bundle_module.BundleRecordLimitError):
        read_bundle(build_raw_bundle(manifest, [("data/tasks.ndjson", content)]))


def test_read_bundle_rejects_missing_declared_member():
    content  = b'{"_type":"task","_schema":2}\n'
    manifest = build_single_member_manifest("task", content)

    with pytest.raises(BundleValidationError, match="Bundle is missing data/tasks.ndjson"):
        read_bundle(build_raw_bundle(manifest, []))


def test_read_bundle_rejects_checksum_mismatch():
    expected = b'{"_type":"task","_schema":2,"id":"expected"}\n'
    actual   = b'{"_type":"task","_schema":2,"id":"changed"}\n'
    manifest = build_single_member_manifest("task", expected)

    with pytest.raises(BundleValidationError, match="Checksum mismatch"):
        read_bundle(build_raw_bundle(manifest, [("data/tasks.ndjson", actual)]))


def test_read_bundle_rejects_invalid_member_utf8():
    content  = b"\xff\n"
    manifest = build_single_member_manifest("task", content)

    with pytest.raises(BundleValidationError, match="not valid UTF-8"):
        read_bundle(build_raw_bundle(manifest, [("data/tasks.ndjson", content)]))


def test_read_bundle_rejects_duplicate_archive_member():
    content  = b'{"_type":"task","_schema":2,"id":"task_1"}\n'
    manifest = build_single_member_manifest("task", content)
    with pytest.warns(UserWarning, match="Duplicate name"):
        buf = build_raw_bundle(
            manifest, [("data/tasks.ndjson", content), ("data/tasks.ndjson", content)]
        )

    with pytest.raises(BundleValidationError, match="Duplicate archive member"):
        read_bundle(buf)


def test_read_bundle_rejects_encrypted_archive_member_flag():
    manifest = build_manifest(
        {"types": [], "preset": "all", "start": None, "end": None}, [], "Asia/Shanghai"
    )
    archive        = bytearray(build_raw_bundle(manifest, []).getvalue())
    central_header = archive.find(b"PK\x01\x02")
    assert central_header >= 0
    flag_offset = central_header + 8
    flags = int.from_bytes(archive[flag_offset : flag_offset + 2], "little") | 0x1
    archive[flag_offset : flag_offset + 2] = flags.to_bytes(2, "little")

    with pytest.raises(BundleValidationError, match="Encrypted archive member"):
        read_bundle(io.BytesIO(archive))


def test_read_bundle_maps_corrupt_member_crc_to_validation_error():
    content  = b'{"_type":"task","_schema":2,"id":"crc-corruption"}\n'
    manifest = build_single_member_manifest("task", content)
    buf      = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        zf.writestr("data/tasks.ndjson", content)
    archive        = bytearray(buf.getvalue())
    content_offset = archive.find(content)
    assert content_offset >= 0
    archive[content_offset] ^= 0x1

    with pytest.raises(BundleValidationError, match="Cannot read archive member"):
        read_bundle(io.BytesIO(archive))


def test_read_bundle_rejects_unmanifested_archive_member():
    manifest = build_manifest(
        {"types": [], "preset": "all", "start": None, "end": None}, [], "Asia/Shanghai"
    )
    buf = build_raw_bundle(manifest, [("data/unlisted.ndjson", b"{}\n")])

    with pytest.raises(BundleValidationError, match="Unexpected archive member"):
        read_bundle(buf)


def test_read_bundle_rejects_excessive_archive_members():
    manifest = build_manifest(
        {"types": [], "preset": "all", "start": None, "end": None}, [], "Asia/Shanghai"
    )
    members = [
        (f"data/unlisted-{index}.ndjson", b"{}\n")
        for index in range(transfer_bundle_module.MAX_ARCHIVE_MEMBERS)
    ]
    buf = build_raw_bundle(manifest, members)

    with pytest.raises(BundleValidationError, match="too many archive members"):
        read_bundle(buf)


def test_write_bundle_enforces_per_file_size_limit(monkeypatch):
    manifest = build_manifest(
        {"types": ["task"], "preset": "all", "start": None, "end": None},
        [{"path": "data/tasks.ndjson", "type": "task"}],
        "Asia/Shanghai",
    )
    monkeypatch.setattr(transfer_bundle_module, "MAX_BUNDLE_MEMBER_BYTES", 0)

    with pytest.raises(BundleValidationError, match="maximum file size"):
        write_bundle(io.BytesIO(), manifest, {"task": [{"_type": "task", "_schema": 2}]})


def test_write_bundle_enforces_uncompressed_size_limit(monkeypatch):
    manifest = build_manifest(
        {"types": [], "preset": "all", "start": None, "end": None}, [], "Asia/Shanghai"
    )
    monkeypatch.setattr(transfer_bundle_module, "MAX_BUNDLE_UNCOMPRESSED_BYTES", 0)

    with pytest.raises(BundleValidationError, match="maximum uncompressed size"):
        write_bundle(io.BytesIO(), manifest, {})


def test_unsupported_record_fields_report_original_line():
    content  = b'\n{"title":"event","milestones":[]}\n'
    manifest = build_single_member_manifest("event", content)
    parsed   = read_bundle(build_raw_bundle(manifest, [("data/events.ndjson", content)]))
    assert parsed.records_by_type == {}
    assert parsed.errors[0]["line"] == 2
    assert parsed.errors[0]["message"] == "Unsupported field for event: milestones"


def test_bundle_unicode_and_large_export_round_trip():
    records = [
        {
            "_type"  : "note",
            "_schema": 2,
            "id"     : str(i),
            "title"  : "n",
            "content": "a\u2028b\u2029c\x85d",
        }
        for i in range(20001)
    ]
    payload = _build_bundle_bytes({"note": records}, ExportSelection(types=["note"]), None, None)
    _parsed, imported, errors = inspect_bundle_bytes(payload)
    assert errors == []
    assert len(imported) == 20001
    assert all(record["content"] == "a\u2028b\u2029c\x85d" for record in imported)


def test_bundle_inspection_hides_low_level_validation_details(client, auth_headers):
    response = client.post(
        "/api/transfer/import/inspect", headers=auth_headers, content=b"not-a-zip"
    )
    assert response.status_code == 422
    assert response.json()["message"] == "导入包格式或内容校验失败"


def test_execute_import_rejects_oversized_options_header(client, auth_headers):
    """导入选项头在 JSON 解析前受长度限制。"""

    response = client.post(
        "/api/transfer/import/execute",
        headers = {**auth_headers, "X-Transfer-Options": '{"mode":"skip"}' + " " * 4097},
        content = b"unused",
    )

    assert response.status_code == 422
    assert any(error["type"] == "string_too_long" for error in response.json()["errors"])


def test_inspect_preserves_source_lines_and_retries_only_valid_rows(client, db, auth_headers):
    rows = [
        b"{broken-json",
        json.dumps({"title": "有效笔记"}).encode(),
        json.dumps({"title": "过长笔记", "content": "长" * 50001}, ensure_ascii=False).encode(),
        b'{"title":""}',
    ]
    content = b"\n".join(rows) + b"\n"
    manifest = build_single_member_manifest("note", content, count=len(rows))
    path   = manifest["files"][0]["path"]
    bundle = build_raw_bundle(manifest, [(path, content)]).getvalue()

    def preview():
        response = client.post("/api/transfer/import/inspect", headers=auth_headers, content=bundle)
        assert response.status_code == 200
        return response.json()["data"]

    first = preview()
    assert first["summary"]["types"] == ["note"]
    assert first["bundle_id"] == manifest["bundle_id"] and not first["already_imported"]
    assert first["counts"]["valid"] == 1 and first["samples"][0]["title"] == "有效笔记"
    assert sorted((e["path"], e["line"]) for e in first["errors"]) == [
        (path, 1),
        (path, 3),
        (path, 4),
    ]
    assert db.count_items(OWNER_ID) == 0
    rejected = client.post("/api/transfer/import/execute", headers=auth_headers, content=bundle)
    assert rejected.status_code == 422 and db.count_items(OWNER_ID) == 0

    # 合法子集在一次提交中入库；审计端保留经过单次解码的原始文件名。
    from urllib.parse import quote

    name    = "备份📦%20.zip"
    headers = {
        **auth_headers,
        "X-Transfer-Options" : '{"invalid_policy":"skip_invalid"}',
        "X-Transfer-Filename": quote(name, safe=""),
    }
    accepted = client.post("/api/transfer/import/execute", headers=headers, content=bundle)
    assert accepted.status_code == 200
    assert accepted.json()["data"]["results"]["inserted"] == 1
    assert preview()["already_imported"] and db.count_items(OWNER_ID) == 1
    assert db.get_transfer_logs(OWNER_ID)[0]["filename"] == name


def test_export_preview_rejects_reversed_custom_range(client, auth_headers):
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
def test_export_requests_reject_unknown_fields(client, auth_headers, payload: dict[str, Any]):
    """导出请求的外层和选择层都不静默吞掉拼错的字段。"""

    response = client.post("/api/transfer/export/preview", headers=auth_headers, json=payload)

    assert response.status_code == 422


def test_export_preview_returns_counts_by_type_and_filters_by_time_field(client, db, auth_headers):
    seed_items(db)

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


def test_export_download_returns_bundle_with_manifest(client, db, auth_headers):
    seed_items(db)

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
    log = db.get_transfer_logs(OWNER_ID)[0]
    assert log["action"] == "export" and set(log["types"]) == {"task", "note"}


def test_export_download_includes_event_collections_for_event_graph(client, db, auth_headers):
    db.create_event_collection(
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
    insert_item(
        db,
        OWNER_ID,
        "event",
        "摘要截止",
        id                    = "conf_2026_m01",
        category              = "学术",
        start_time            = "2026-03-05T09:00:00",
        event_role            = "multi_node_child",
        event_collection_id   = "conf_2026",
        event_collection_kind = "multi_node",
        event_index           = 1,
        event_node_key        = "m01",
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


def test_legacy_task_values_remain_in_the_export(client, db, auth_headers):
    seed_items(db)
    with db.get_connection() as conn:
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
