"""Pendo 传输测试共享 fixture、导入和私有 helper。"""

from __future__ import annotations

import io
import json
import zipfile
from typing import Any

import pytest

from plugins.pendo.services.db import Database
from plugins.pendo.web.services.transfer_bundle import (
    BUNDLE_PATHS,
    build_manifest,
    encode_records,
    write_bundle,
)
from tests.helpers.web_test_support import log_in

OWNER_ID = "u-transfer"


@pytest.fixture()
def auth_headers(client: Any, web: Any) -> dict[str, str]:
    """测试用户登录后写请求要带的请求头。"""

    return log_in(client, web, OWNER_ID)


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
    """和导出接口一样打包。"""

    return write_bundle(
        build_manifest({"types": list(records_by_type)}, timezone_name),
        {BUNDLE_PATHS[kind]: encode_records(rows) for kind, rows in records_by_type.items()},
    )


def build_raw_bundle(*members: tuple[str, bytes], **manifest: Any) -> bytes:
    """原样写入给出的成员，内容可以故意写错；``manifest`` 覆盖清单里的同名字段。"""

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        content = {**build_manifest({"types": []}, "Asia/Shanghai"), **manifest}
        archive.writestr("manifest.json", json.dumps(content))
        for path, payload in members:
            archive.writestr(path, payload)
    return buffer.getvalue()
