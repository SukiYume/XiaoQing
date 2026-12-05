"""传输包格式、清单和读取边界。"""

from __future__ import annotations

import hashlib
import io
import json
import threading
import zipfile

import httpx
import pytest

import tests.helpers.pendo_web_transfer_test_support as _fixture_support
from plugins.pendo.services.db import Database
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
from tests.helpers.pendo_web_transfer_test_support import (
    OWNER_ID,
    build_raw_bundle,
    build_sample_bundle_bytes,
    build_single_member_manifest,
    seed_items,
)

auth_headers = _fixture_support.auth_headers


@pytest.mark.asyncio
async def test_import_planning_and_transaction_do_not_block_event_loop(
    temp_db: Database, client, auth_headers, monkeypatch
):
    task = {
        "_type"  : "task",
        "_schema": 2,
        "id"     : "execute-offloop",
        "title"  : "线程响应性测试",
        "status" : "open",
    }
    bundle       = build_sample_bundle_bytes({"task": [task]})
    real_execute = temp_db.execute_import_bundle
    threads      = []
    event_thread = threading.get_ident()

    def execute(**kwargs):
        threads.append(threading.get_ident())
        return real_execute(**kwargs)

    monkeypatch.setattr(temp_db, "execute_import_bundle", execute)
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


def test_exported_records_preserve_business_fields_and_omit_owner(temp_db):
    seed_items(temp_db)
    records = [serialize_item(item) for item in temp_db.get_items(OWNER_ID)]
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
            manifest,
            [("data/tasks.ndjson", content), ("data/tasks.ndjson", content)],
        )

    with pytest.raises(BundleValidationError, match="Duplicate archive member"):
        read_bundle(buf)


def test_read_bundle_rejects_encrypted_archive_member_flag():
    manifest = build_manifest(
        {"types": [], "preset": "all", "start": None, "end": None},
        [],
        "Asia/Shanghai",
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
        {"types": [], "preset": "all", "start": None, "end": None},
        [],
        "Asia/Shanghai",
    )
    buf = build_raw_bundle(manifest, [("data/unlisted.ndjson", b"{}\n")])

    with pytest.raises(BundleValidationError, match="Unexpected archive member"):
        read_bundle(buf)


def test_read_bundle_rejects_excessive_archive_members():
    manifest = build_manifest(
        {"types": [], "preset": "all", "start": None, "end": None},
        [],
        "Asia/Shanghai",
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
        {"types": [], "preset": "all", "start": None, "end": None},
        [],
        "Asia/Shanghai",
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
