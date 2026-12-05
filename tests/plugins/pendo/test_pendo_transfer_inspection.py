"""导入检查和选项验证。"""

from __future__ import annotations

import json
from typing import Any

import tests.helpers.pendo_web_transfer_test_support as _fixture_support
from tests.helpers.pendo_web_transfer_test_support import (
    OWNER_ID,
    build_raw_bundle,
    build_single_member_manifest,
)

auth_headers = _fixture_support.auth_headers


def test_bundle_inspection_hides_low_level_validation_details(client, auth_headers):
    response = client.post(
        "/api/transfer/import/inspect", headers=auth_headers, content=b"not-a-zip"
    )
    assert response.status_code == 422
    assert response.json()["message"] == "导入包格式或内容校验失败"


def test_execute_import_rejects_oversized_options_header(
    client: Any, auth_headers: dict[str, str]
) -> None:
    """导入选项头在 JSON 解析前受长度限制。"""

    response = client.post(
        "/api/transfer/import/execute",
        headers = {**auth_headers, "X-Transfer-Options": '{"mode":"skip"}' + " " * 4097},
        content = b"unused",
    )

    assert response.status_code == 422
    assert any(error["type"] == "string_too_long" for error in response.json()["errors"])


def test_inspect_preserves_source_lines_and_retries_only_valid_rows(client, temp_db, auth_headers):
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
    assert temp_db.count_items(OWNER_ID) == 0
    rejected = client.post("/api/transfer/import/execute", headers=auth_headers, content=bundle)
    assert rejected.status_code == 422 and temp_db.count_items(OWNER_ID) == 0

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
    assert preview()["already_imported"] and temp_db.count_items(OWNER_ID) == 1
    assert temp_db.get_transfer_logs(OWNER_ID)[0]["filename"] == name
