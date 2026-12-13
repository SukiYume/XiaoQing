"""传输包格式、清单和读取边界。"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from datetime import date

import pytest

from plugins.pendo.handlers.event import EventHandler
from plugins.pendo.services.ai_parser import AIParser
from plugins.pendo.services.reminder import ReminderService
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
from plugins.pendo.web.utils import preset_range
from tests.helpers.pendo_test_support import insert_item
from tests.helpers.pendo_web_transfer_test_support import (
    OWNER_ID,
    build_raw_bundle,
    build_single_member_manifest,
    seed_items,
)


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


_TASK_MEMBER = b'{"_type":"task","_schema":2,"id":"expected"}\n'


@pytest.mark.parametrize(
    ("declared", "members", "message"),
    [
        (_TASK_MEMBER, [], "Bundle is missing data/tasks.ndjson"),
        (
            _TASK_MEMBER,
            [("data/tasks.ndjson", _TASK_MEMBER.replace(b"expected", b"changed"))],
            "Checksum mismatch",
        ),
        (b"\xff\n", [("data/tasks.ndjson", b"\xff\n")], "not valid UTF-8"),
        (None, [("data/unlisted.ndjson", b"{}\n")], "Unexpected archive member"),
    ],
    ids=["missing-member", "checksum-mismatch", "invalid-utf8", "unlisted-member"],
)
def test_read_bundle_rejects_members_that_disagree_with_the_manifest(declared, members, message):
    if declared is None:
        manifest = build_manifest({"types": []}, [], "Asia/Shanghai")
    else:
        manifest = build_single_member_manifest("task", declared)

    with pytest.raises(BundleValidationError, match=message):
        read_bundle(build_raw_bundle(manifest, members))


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


@pytest.mark.parametrize(
    ("limit", "message"),
    [
        ("MAX_BUNDLE_MEMBER_BYTES", "maximum file size"),
        ("MAX_BUNDLE_UNCOMPRESSED_BYTES", "maximum uncompressed size"),
    ],
)
def test_write_bundle_enforces_size_limits(monkeypatch, limit, message):
    manifest = build_manifest(
        {"types": ["task"]}, [{"path": "data/tasks.ndjson", "type": "task", "count": 1}], "UTC"
    )
    monkeypatch.setattr(transfer_bundle_module, limit, 0)

    with pytest.raises(BundleValidationError, match=message):
        write_bundle(manifest, {"data/tasks.ndjson": b'{"_type":"task"}\n'})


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


def test_quarter_preset_runs_from_quarter_start_to_today():
    start, end = preset_range("quarter", date(2026, 3, 30))

    assert (start.isoformat(), end.isoformat()) == ("2026-01-01", "2026-03-30")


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


async def test_record_that_cannot_be_imported_is_exported_with_a_warning(client, db, auth_headers):
    """聊天里可以把开始时间改到结束时间之后；这条日程照样导出，预览提前给出提示。"""

    event_id = insert_item(
        db,
        OWNER_ID,
        "event",
        "改期的会",
        start_time = "2030-01-01T10:00:00",
        end_time   = "2030-01-01T11:00:00",
    )
    handler = EventHandler(db, AIParser(db=db), ReminderService(db))
    edited = await handler.edit_event(OWNER_ID, f"{event_id} 时间改到 2030-01-01 15:00")
    assert edited["status"] == "success"
    request = {"selection": {"types": ["event"], "preset": "all"}}
    preview = client.post("/api/transfer/export/preview", json=request, headers=auth_headers)
    assert preview.json()["data"]["counts"]["event"] == 1
    assert len(preview.json()["data"]["warnings"]) == 1
    result = client.post("/api/transfer/export/download", json=request, headers=auth_headers)
    with zipfile.ZipFile(io.BytesIO(result.content)) as archive:
        assert len(archive.read("data/events.ndjson").splitlines()) == 1


def test_upload_limit_applies_to_streamed_bodies(client, auth_headers, monkeypatch):
    monkeypatch.setattr(transfer_api, "MAX_UPLOAD_SIZE", 32)
    response = client.post(
        "/api/transfer/import/inspect", headers=auth_headers, content=iter([b"x" * 16] * 4)
    )
    assert response.status_code == 413
