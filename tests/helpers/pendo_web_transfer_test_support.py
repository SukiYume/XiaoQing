"""Pendo 传输测试共享 fixture、导入和私有 helper。"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from typing import Any

import pytest

from plugins.pendo.services.db import Database
from plugins.pendo.web.api.transfer import ExportSelection, _build_bundle_bytes
from plugins.pendo.web.auth import issue_login_code
from plugins.pendo.web.services import transfer_bundle as transfer_bundle_module
from plugins.pendo.web.services.transfer_bundle import (
    build_manifest,
)

OWNER_ID = "u-transfer"


@pytest.fixture()
def auth_headers(client: Any) -> dict[str, str]:
    """换取测试用户的 CSRF 令牌。"""

    code = issue_login_code(OWNER_ID)
    response = client.post("/api/auth/exchange", json={"code": code})
    assert response.status_code == 200
    return {"X-CSRF-Token": response.json()["data"]["csrf_token"]}


def seed_items(db: Database) -> None:
    """写入覆盖五类条目和范围内外日期的导出样本。"""

    for month in ("02", "03"):
        day      = f"2026-{month}-09"
        stamp    = f"{day}T10:00:00+08:00"
        label    = "in" if month == "03" else "out"
        task_id  = f"task_due_{label}"
        event_id = f"event_{label}"
        common   = {"owner_id": OWNER_ID, "created_at": stamp, "updated_at": stamp}
        rows     = {
            event_id: {
                "type"        : "event",
                "start_time"  : stamp,
                "end_time"    : f"{day}T11:00:00+08:00",
                "participants": ["A", "B"],
                "timezone"    : "Asia/Shanghai",
            },
            task_id: {
                "type"        : "task",
                "plan_date"   : day,
                "deadline_at" : stamp,
                "status"      : "open",
                "remind_times": [stamp],
            },
            f"ledger_{label}": {
                "type"            : "ledger",
                "ledger_date"     : day,
                "transaction_type": "expense",
                "amount"          : 23.5,
            },
            f"note_{label}": {
                "type"         : "note",
                "content"      : "关联记录",
                "references"   : [{"kind": "item", "id": task_id}],
                "related_items": [event_id],
            },
            f"diary_{label}": {
                "type"       : "diary",
                "diary_date" : day,
                "content"    : "日记正文",
                "mood"       : "happy",
                "mood_score" : 8,
                "weather"    : "sunny",
                "template_id": "tpl-1",
            },
        }
        if month == "03":
            rows["task_fallback_created"] = {"type": "task", "status": "open"}
        for item_id, fields in rows.items():
            db.insert_item(dict(common, id=item_id, title=item_id, **fields))


def build_sample_bundle_bytes(
    records_by_type: dict[str, list[dict[str, Any]]], *, timezone_name: str = "Asia/Shanghai"
) -> bytes:
    return _build_bundle_bytes(
        records_by_type,
        ExportSelection(types=list(records_by_type), timezone=timezone_name),
        None,
        None,
    )


def build_raw_bundle(
    manifest: object,
    members: list[tuple[str, str | bytes]],
) -> io.BytesIO:
    """构造可包含故意异常成员的原始 ZIP，供读取边界测试使用。"""

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        for path, content in members:
            zf.writestr(path, content)
    buf.seek(0)
    return buf


def build_single_member_manifest(
    item_type: str,
    content: bytes,
    *,
    count: int = 1,
) -> dict[str, Any]:
    """为单个普通数据文件构造完整且自洽的清单。"""

    return build_manifest(
        {"types": [item_type], "preset": "all", "start": None, "end": None},
        [
            {
                "path"  : transfer_bundle_module.TYPE_FILE_NAMES[item_type],
                "type"  : item_type,
                "count" : count,
                "sha256": hashlib.sha256(content).hexdigest(),
            }
        ],
        "Asia/Shanghai",
    )
