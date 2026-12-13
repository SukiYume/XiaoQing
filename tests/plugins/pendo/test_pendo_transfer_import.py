"""导入执行、关系重写和审计。"""

from __future__ import annotations

import io
import json
from typing import Any

import pytest

from plugins.pendo.web.api import transfer as transfer_api
from plugins.pendo.web.auth import issue_login_code
from plugins.pendo.web.services.transfer_bundle import read_bundle
from tests.helpers.pendo_test_support import insert_item, reject_inserts
from tests.helpers.pendo_web_transfer_test_support import (
    OWNER_ID,
    build_raw_bundle,
    build_sample_bundle_bytes,
    build_single_member_manifest,
)


def _bundle(**groups):
    """按真实备份格式打包，测试只填写决定行为的业务字段。"""
    return build_sample_bundle_bytes(
        {
            kind: [{"_type": kind, "_schema": 2, **row} for row in rows]
            for kind, rows in groups.items()
        }
    )


_TASK_BUNDLE = _bundle(task=[{"id": "edge-task", "title": "任务"}])


def _post(client, headers, bundle, **options):
    return client.post(
        "/api/transfer/import/execute",
        content = bundle,
        headers = {**headers, "X-Transfer-Options": json.dumps(options)},
    )


def test_import_preserves_existing_ids_and_excludes_unselected_types(client, db, auth_headers):
    insert_item(db, OWNER_ID, "task", "旧任务", id="existing")
    bundle = _bundle(
        task=[{"id": "existing", "title": "新任务"}], note=[{"id": "excluded", "title": "笔记"}]
    )
    response = _post(client, auth_headers, bundle, types=["task"])
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["results"] == {"inserted": 0, "skipped": 1, "failed": 0}
    (skipped,) = data["details"]["skipped"]
    assert skipped["id"] == "existing" and "同 ID" in skipped["reason"]
    assert db.get_item("existing", owner_id=OWNER_ID).title == "旧任务"
    assert db.count_items(OWNER_ID) == 1


def test_partial_import_restores_same_relationships_as_full_import(client, db, auth_headers):
    bundle = _bundle(
        task = [{"id": "source-task", "title": "任务"}],
        note = [
            {
                "id"           : "source-note",
                "title"        : "笔记",
                "references"   : [{"kind": "item", "id": "source-task"}],
                "related_items": ["source-task"],
            }
        ],
    )
    insert_item(db, "foreign", "task", "其他用户", id="source-task")
    blocked = _post(client, auth_headers, bundle, types=["note"])
    assert blocked.status_code == 422 and "source-task" in blocked.json()["message"]
    assert db.count_items(OWNER_ID) == 0 and db.get_transfer_logs(OWNER_ID) == []

    graphs = []
    for owner, selections in (
        (OWNER_ID, [["task"], ["note"]]),
        ("full-import", [["task", "note"]]),
    ):
        client.cookies.clear()
        login = client.post("/api/auth/exchange", json={"code": issue_login_code(owner, db=db)})
        assert login.status_code == 200
        headers = {"X-CSRF-Token": login.json()["data"]["csrf_token"]}
        for types in selections:
            result = _post(client, headers, bundle, types=types)
            assert result.status_code == 200
            assert result.json()["data"]["results"] == {
                "inserted": len(types),
                "skipped" : 0,
                "failed"  : 0,
            }
        assert _import(client, headers, bundle) == {"inserted": 0, "skipped": 2, "failed": 0}
        items   = db.get_items(owner)
        sources = {item.id: item.context["import"]["source_id"] for item in items}
        note    = next(item for item in items if item.title == "笔记")
        graphs.append(
            (
                [sources[item["id"]] for item in note.references],
                [sources[key] for key in note.related_items],
            )
        )
    assert graphs[0] == graphs[1] == (["source-task"], ["source-task"])


@pytest.mark.parametrize("policy", ["abort", "skip_invalid"])
def test_duplicate_source_ids_show_lines_and_block_import(client, db, auth_headers, policy):
    bundle = _bundle(
        task=[
            {"id": "same", "title": "一"},
            {"id": "same", "title": "二"},
            {"id": "unique", "title": "三"},
        ]
    )
    preview = client.post("/api/transfer/import/inspect", headers=auth_headers, content=bundle)
    data = preview.json()["data"]
    assert preview.status_code == 200 and data["counts"]["valid"] == 1
    assert [(e["path"], e["line"], e["code"]) for e in data["errors"]] == [
        ("data/tasks.ndjson", 1, "duplicate_source_id"),
        ("data/tasks.ndjson", 2, "duplicate_source_id"),
    ]
    rejected = _post(client, auth_headers, bundle, invalid_policy=policy)
    assert rejected.status_code == 422 and rejected.json()["message"]["errors"] == data["errors"]
    assert db.count_items(OWNER_ID) == 0 and db.get_transfer_logs(OWNER_ID) == []


@pytest.mark.parametrize("has_bundle_id", [True, False])
def test_anonymous_rows_match_their_own_bundle_and_original_line(
    client, auth_headers, has_bundle_id
):
    def bundle(title):
        task    = {"_type": "task", "_schema": 2, "title": title}
        records = [task, {**task, "id": "task@line:1"}]
        member  = "".join(json.dumps(record) + "\n" for record in records).encode()
        manifest = build_single_member_manifest("task", member, count=2)
        if not has_bundle_id:
            manifest.pop("bundle_id")
        return build_raw_bundle(manifest, [(manifest["files"][0]["path"], member)]).getvalue()

    first, second = bundle("旅行"), bundle("买菜")
    assert _import(client, auth_headers, first) == {"inserted": 2, "skipped": 0, "failed": 0}
    assert _import(client, auth_headers, second) == {"inserted": 1, "skipped": 1, "failed": 0}
    assert _import(client, auth_headers, first) == {"inserted": 0, "skipped": 2, "failed": 0}


def test_concurrent_imports_report_committed_skip_list(db):
    from concurrent.futures import ThreadPoolExecutor

    bundle = _TASK_BUNDLE

    def execute():
        return transfer_api._execute_import_sync(bundle, {}, OWNER_ID, db, None)["data"]

    with ThreadPoolExecutor(max_workers=2) as workers:
        first, second = [
            future.result() for future in [workers.submit(execute), workers.submit(execute)]
        ]
    added, skipped = sorted([first, second], key=lambda result: result["results"]["skipped"])
    assert added["results"]["inserted"] == 1
    assert skipped["results"]["skipped"] == 1
    assert skipped["details"]["skipped"][0]["id"] == added["details"]["inserted"][0]["id"]
    assert db.count_items(OWNER_ID) == 1


@pytest.mark.parametrize("other_owner", [True, False], ids=["another-owner", "soft-deleted"])
def test_unavailable_id_is_remapped_without_touching_its_owner(
    client, db, auth_headers, other_owner
):
    owner = "other-user" if other_owner else OWNER_ID
    insert_item(db, owner, "task", "旧记录", id="external")
    if not other_owner:
        db.delete_item("external", owner_id=owner)
    bundle = _bundle(task=[{"id": "external", "title": "重新导入"}])
    assert _import(client, auth_headers, bundle)["inserted"] == 1
    (imported,) = db.get_items(OWNER_ID, filters={"type": "task"})
    assert imported.title == "重新导入" and imported.id != "external"
    if other_owner:
        assert db.get_item("external", owner_id=owner).title == "旧记录"


def test_five_type_zip_round_trip_to_another_owner(client, db, auth_headers):
    from tests.helpers.pendo_web_transfer_test_support import seed_items

    seed_items(db)
    insert_item(
        db,
        OWNER_ID,
        "ledger",
        "美元账",
        id               = "usd",
        currency         = "USD",
        amount           = 12.34,
        amount_cents     = 1234,
        transaction_type = "expense",
        ledger_date      = "2026-03-08",
    )
    insert_item(
        db,
        OWNER_ID,
        "task",
        "行程取消",
        id           = "cancelled",
        status       = "cancelled",
        cancelled_at = "2026-03-07T10:30:00+00:00",
    )
    source   = db.get_items(OWNER_ID)
    types    = ["event", "ledger", "note", "diary", "task"]
    response = client.post(
        "/api/transfer/export/download",
        headers = auth_headers,
        json    = {"selection": {"types": types, "preset": "all"}},
    )
    assert response.status_code == 200
    bundle = response.content
    owner  = "backup-recipient"
    client.cookies.clear()
    login = client.post("/api/auth/exchange", json={"code": issue_login_code(owner, db=db)})
    assert login.status_code == 200
    headers = {"X-CSRF-Token": login.json()["data"]["csrf_token"]}
    assert _import(client, headers, bundle) == {"inserted": len(source), "skipped": 0, "failed": 0}
    copied = db.get_items(owner)
    assert {item.type.value for item in copied} == set(types)
    by_source = {item.context["import"]["source_id"]: item for item in copied}
    assert set(by_source) == {item.id for item in source}
    assert all(
        by_source[item.id].title == item.title and by_source[item.id].id != item.id
        for item in source
    )
    for item in source:
        if item.type.value == "ledger":
            clone = by_source[item.id]
            assert (clone.amount_cents, clone.currency) == (item.amount_cents, item.currency)
    assert (by_source["usd"].amount_cents, by_source["usd"].currency) == (1234, "USD")
    assert by_source["cancelled"].cancelled_at == "2026-03-07T10:30:00+00:00"
    note = by_source["note_in"]
    assert note.references[0]["id"] == by_source["task_due_in"].id
    assert by_source["event_in"].id in note.related_items
    assert db.get_item("note_in", owner_id=OWNER_ID).references[0]["id"] == "task_due_in"
    assert _import(client, headers, bundle) == {"inserted": 0, "skipped": len(source), "failed": 0}


def test_import_execute_restores_event_collection_before_leaf_events(client, db, auth_headers):
    bundle_bytes = _bundle(
        event_collection=[
            {
                "id"        : "bundle_conf",
                "kind"      : "multi_node",
                "title"     : "导入会议",
                "start_time": "2026-03-05T09:00:00",
                "end_time"  : "2026-04-01T10:00:00",
            }
        ],
        event=[
            {
                "id"                   : "bundle_conf_m01",
                "title"                : "摘要截止",
                "start_time"           : "2026-03-05T09:00:00",
                "event_role"           : "multi_node_child",
                "event_collection_id"  : "bundle_conf",
                "event_collection_kind": "multi_node",
                "event_index"          : 1,
                "event_node_key"       : "m01",
            }
        ],
    )

    inspect_response = client.post(
        "/api/transfer/import/inspect", headers=auth_headers, content=bundle_bytes
    )
    assert inspect_response.status_code == 200
    inspect_data = inspect_response.json()["data"]
    assert inspect_data["summary"]["types"] == ["event"]
    assert inspect_data["counts"]["valid"] == 2
    assert inspect_data["counts"]["total_samples"] == 1
    assert any(file["type"] == "event_collection" for file in inspect_data["files"])

    assert _import(client, auth_headers, bundle_bytes)["inserted"] == 2
    (event,) = db.get_items(OWNER_ID, filters={"type": "event"})
    collection = db.get_event_collection(event.event_collection_id, OWNER_ID)
    assert collection is not None
    assert collection["title"] == "导入会议"
    assert collection["id"] != "bundle_conf"
    assert collection["context"]["import"]["source_id"] == "bundle_conf"
    assert event.id != "bundle_conf_m01"
    assert event.context["import"]["source_id"] == "bundle_conf_m01"
    assert event.event_collection_id == collection["id"]
    assert event.event_collection_kind == "multi_node"


def test_audit_failure_rolls_back_rows_and_bundle_marker(client, db, auth_headers):
    # 审计是事务最后一步。此时条目和导入标记都已经尝试写入。
    trigger = reject_inserts(db, "transfer_logs", "C:/private/db SQL failed")
    bundle = _bundle(task=[{"id": "t1", "title": "任务一"}, {"id": "t2", "title": "任务二"}])
    response = _post(client, auth_headers, bundle)
    assert response.status_code == 500
    assert "导入事务失败" in response.json()["message"]
    assert "C:/private" not in response.text and "SQL failed" not in response.text
    assert db.count_items(OWNER_ID) == 0 and db.get_transfer_logs(OWNER_ID) == []
    db.get_connection().execute(f"DROP TRIGGER {trigger}")
    assert _import(client, auth_headers, bundle)["inserted"] == 2
    (audit,) = db.get_transfer_logs(OWNER_ID)
    assert audit["action"] == "import" and audit["record_count"] == 2 and audit["bundle_id"]


def _export_all(client: Any, auth_headers: dict) -> bytes:
    response = client.post(
        "/api/transfer/export/download",
        headers = auth_headers,
        json    = {"selection": {"types": ["event", "note"], "preset": "all"}},
    )
    assert response.status_code == 200
    return bytes(response.content)


def _import(client: Any, auth_headers: dict, bundle: bytes) -> dict[str, int]:
    response = client.post("/api/transfer/import/execute", headers=auth_headers, content=bundle)
    assert response.status_code == 200
    return dict(response.json()["data"]["results"])


def test_import_restores_own_backup_without_duplicates(client, db, auth_headers):
    insert_item(db, OWNER_ID, "note", "原笔记", id="own-note", content="正文")
    collection_id = db.create_event_collection(
        {
            "id"        : "own-collection",
            "owner_id"  : OWNER_ID,
            "kind"      : "multi_node",
            "title"     : "出差",
            "timezone"  : "Asia/Shanghai",
            "start_time": "2031-05-01T09:00:00",
            "end_time"  : "2031-05-03T18:00:00",
        },
        [
            (
                f"own-node-{index}",
                {
                    "owner_id"  : OWNER_ID,
                    "type"      : "event",
                    "title"     : title,
                    "timezone"  : "Asia/Shanghai",
                    "start_time": start,
                },
            )
            for index, (title, start) in enumerate(
                [("出发", "2031-05-01T09:00:00"), ("返程", "2031-05-03T18:00:00")], 1
            )
        ],
    )
    bundle = _export_all(client, auth_headers)
    db.delete_item("own-note", owner_id=OWNER_ID)

    results = _import(client, auth_headers, bundle)

    # 仍在的日程和集合跳过；删掉的那条笔记从备份里补回来。
    assert results == {"inserted": 1, "skipped": 3, "failed": 0}
    assert db.count_items(OWNER_ID, {"type": "event"}) == 2
    assert db.count_items(OWNER_ID, {"type": "note"}) == 1
    assert len(db.get_collection_events(collection_id, OWNER_ID)) == 2

    again = _import(client, auth_headers, bundle)
    assert again == {"inserted": 0, "skipped": 4, "failed": 0}


def test_transfer_logs_endpoint(client, db, auth_headers):
    db.log_transfer(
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
    local_time: str, expected_message: str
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
    client, db, auth_headers, monkeypatch
):
    from plugins.pendo.web.services import transfer_bundle

    monkeypatch.setattr(transfer_bundle, "MAX_IMPORT_RECORDS", 20_000)
    tasks  = [{"_type": "task", "_schema": 2} for _ in range(10_001)]
    notes  = [{"_type": "note", "_schema": 2} for _ in range(10_000)]
    bundle = build_sample_bundle_bytes({"task": tasks, "note": notes})
    before = db.get_connection().execute("SELECT COUNT(*) FROM items").fetchone()[0]

    for path in ("/api/transfer/import/inspect", "/api/transfer/import/execute"):
        response = client.post(path, headers=auth_headers, content=bundle)
        assert response.status_code == 413, (path, response.text)
    after = db.get_connection().execute("SELECT COUNT(*) FROM items").fetchone()[0]
    assert after == before


def test_total_record_limit_accepts_exact_boundary_across_files():
    tasks  = [{"_type": "task", "_schema": 2} for _ in range(10_000)]
    notes  = [{"_type": "note", "_schema": 2} for _ in range(10_000)]
    bundle = build_sample_bundle_bytes({"task": tasks, "note": notes})

    parsed = read_bundle(io.BytesIO(bundle))

    assert sum(summary["count"] for summary in parsed.file_summaries) == 20_000


def _upload(path: str, status: int, text: str = "", **headers: str):
    return pytest.param("POST", path, {"headers": headers, "content": _TASK_BUNDLE}, status, text)


def _export(selection: dict[str, Any], **extra: Any):
    return pytest.param(
        "POST", "/export/preview", {"json": {"selection": selection, **extra}}, 422, ""
    )


_REVERSED_RANGE = {
    "types" : ["task"],
    "preset": "custom",
    "start" : "2026-03-31",
    "end"   : "2026-03-01",
}


@pytest.mark.parametrize(
    ("method", "path", "request_args", "status", "expected_text"),
    [
        pytest.param(
            "POST", "/import/inspect", {"content": b"not-a-zip"}, 422, "导入包格式或内容校验失败"
        ),
        pytest.param(
            "POST",
            "/import/inspect",
            {"headers": {"Content-Length": str(200 << 20)}, "content": b"x"},
            413,
            "",
        ),
        _upload("/import/execute", 422, "string_too_long", **{"X-Transfer-Options": " " * 4097}),
        _upload(
            "/import/execute",
            422,
            "At least one import type",
            **{"X-Transfer-Options": '{"types":["event"]}'},
        ),
        _upload("/import/execute", 422, "", **{"X-Transfer-Filename": "%ff%fe.zip"}),
        _upload("/import/execute", 422, "", **{"X-Transfer-Filename": "a" * 300}),
        _upload("/import/execute", 422, "", **{"X-Transfer-Filename": "bad%0Aname.zip"}),
        _export(_REVERSED_RANGE),
        _export({"types": ["task"], "extra": 1}),
        _export({"types": ["task"]}, extra=1),
        pytest.param("GET", "/logs?limit=0", {}, 422, ""),
        pytest.param("GET", "/logs?limit=101", {}, 422, ""),
        pytest.param("GET", "/logs?offset=-1", {}, 422, ""),
    ],
)
def test_transfer_endpoints_reject_bad_requests_without_touching_data(
    client, db, auth_headers, method, path, request_args, status, expected_text
):
    """非法的上传体、选项头、文件名、导出选择和分页参数都在写库之前被拒绝。"""

    headers  = {**auth_headers, **request_args.get("headers", {})}
    response = client.request(
        method, f"/api/transfer{path}", **{**request_args, "headers": headers}
    )

    assert response.status_code == status
    assert expected_text in response.text
    assert db.count_items(OWNER_ID) == 0 and db.get_transfer_logs(OWNER_ID) == []
