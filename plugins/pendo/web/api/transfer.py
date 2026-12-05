"""Pendo 数据导出、导入预检、执行与传输审计接口。"""

from __future__ import annotations

import io
import json
import logging
from datetime import date, datetime
from typing import Annotated, Any, Final, Literal, cast
from urllib.parse import unquote
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, StrictStr, ValidationError
from starlette.concurrency import run_in_threadpool

from core.log import LogEvent
from core.plugin_base import has_control_characters

from ...config import PendoConfig
from ...services.db import Database, ImportDependencyError
from ...utils.time_utils import is_valid_timezone, parse_strict_day
from ...utils.validators import get_item_normalizer
from ..deps import get_current_user, get_db
from ..services.bundle_import import inspect_bundle_bytes
from ..services.transfer_bundle import (
    EVENT_COLLECTION_TYPE,
    SUPPORTED_TYPES,
    TIME_FIELD_BY_TYPE,
    BundleRecordLimitError,
    BundleValidationError,
    ParsedBundle,
    build_manifest,
    bundle_file_path,
    compute_sha256,
    encode_records,
    serialize_event_collection,
    serialize_item,
    write_bundle,
)
from ..utils import parse_iso_date, preset_range

router     = APIRouter()
log        = logging.getLogger(__name__)
JsonObject = dict[str, Any]
# 上传大小限制：100 MB；同时约束记录数量，防止小体积压缩包展开成
# 不受控的 Python/SQLite 工作量。
MAX_UPLOAD_SIZE          : Final = 100 * 1024 * 1024
MAX_UPLOAD_FILENAME_CHARS: Final = 255


class ExportSelection(BaseModel):  # type: ignore[misc]
    """导出类型、日期范围和解释日期时间所用的时区。"""

    model_config = ConfigDict(extra="forbid")

    types   : list[str] = Field(default_factory=list)
    preset  : str = Field(default="all", max_length=20)
    start   : str | None = Field(default=None, max_length=10)
    end     : str | None = Field(default=None, max_length=10)
    timezone: str = Field(default=PendoConfig.DEFAULT_TIMEZONE, max_length=128)


class ExportRequest(BaseModel):  # type: ignore[misc]
    """导出预览与下载共用的请求。"""

    model_config = ConfigDict(extra="forbid")
    selection: ExportSelection


class ImportOptionsModel(BaseModel):  # type: ignore[misc]
    """导入请求头允许的严格选项；不接受宽松布尔或未知字段。"""

    model_config = ConfigDict(extra="forbid")

    types         : list[StrictStr] | None           = None
    invalid_policy: Literal["abort", "skip_invalid"] = "abort"


def _resolve_timezone(timezone: str | None) -> ZoneInfo:
    """解析 IANA 时区；空白值使用 Pendo 默认时区。"""

    name = str(timezone or "").strip() or PendoConfig.DEFAULT_TIMEZONE
    if len(name) > 128:
        raise HTTPException(status_code=422, detail="Invalid timezone")
    if not is_valid_timezone(name):
        raise HTTPException(status_code=422, detail=f"Invalid timezone: {name}")
    return ZoneInfo(name)


def resolve_range(
    selection: ExportSelection, now: datetime | None = None
) -> tuple[date | None, date | None]:
    """把导出预设解析为所选时区内的闭区间日期。"""

    zone = _resolve_timezone(selection.timezone)
    if now is not None and now.tzinfo is None:
        raise HTTPException(
            status_code=422,
            detail="Range clock must be timezone-aware; host local time is not a valid fallback",
        )
    current = now.astimezone(zone) if now else datetime.now(zone)
    preset  = selection.preset.strip()
    if preset == "all":
        return None, None
    if (bounds := preset_range(preset, current.date())) is not None:
        return bounds
    if preset != "custom":
        raise HTTPException(status_code=422, detail=f"Unsupported export preset: {preset}")
    if not selection.start or not selection.end:
        raise HTTPException(status_code=422, detail="Custom range requires start and end")
    start = _parse_date(selection.start)
    end   = _parse_date(selection.end)
    if start > end:
        raise HTTPException(status_code=422, detail="Custom range start must be before end")
    return start, end


def _parse_date(value: str) -> date:
    """严格解析 ``YYYY-MM-DD`` 日期。"""

    parsed = parse_strict_day(value.strip())
    if parsed is None:
        raise HTTPException(status_code=422, detail=f"Invalid date: {value}")
    return parsed


def _extract_item_date(
    item: object,
    item_type: str,
    zone: ZoneInfo | None = None,
) -> date | None:
    """按条目类型选择导出范围所依据的日期字段。"""

    if item_type == "task":
        primary = (
            getattr(item, "plan_date", None)
            or getattr(item, "deadline_at", None)
            or getattr(item, "created_at", None)
        )
        return parse_iso_date(primary, zone)
    field_name = TIME_FIELD_BY_TYPE[item_type]
    value      = getattr(item, field_name, None)
    return parse_iso_date(value, zone)


def item_matches_range(
    item: object,
    item_type: str,
    start: date | None,
    end: date | None,
    zone: ZoneInfo | None = None,
) -> bool:
    """判断条目是否与导出闭区间相交。"""

    if start is None or end is None:
        return True
    if item_type == "event":
        start_date = parse_iso_date(getattr(item, "start_time", None), zone)
        end_date   = parse_iso_date(getattr(item, "end_time", None), zone)
        if start_date is None:
            return False
        end_date = end_date or start_date
        return start_date <= end and end_date >= start
    item_date = _extract_item_date(item, item_type, zone)
    if item_date is None:
        return False
    return start <= item_date <= end


def query_items_for_types(
    db: Database, owner_id: str, selected_types: list[str]
) -> dict[str, list[Any]]:
    """按类型完整分页读取条目，避免数据库默认页大小截断导出。"""

    result: dict[str, list[Any]] = {}
    for item_type in selected_types:
        if item_type not in SUPPORTED_TYPES:
            raise HTTPException(status_code=422, detail=f"Unsupported item type: {item_type}")
        # 共用数据库的完整分页读取契约：坏记录被跳过时也不会提前结束、漏掉后续正常数据。
        result[item_type] = db.get_all_items(owner_id, {"type": item_type}, page_size=1000)
    return result


def _normalize_selection(selection: ExportSelection) -> list[str]:
    """验证、去重并保留用户选择的类型顺序。"""

    normalized_types: list[str] = []
    for item_type in selection.types:
        if item_type not in SUPPORTED_TYPES:
            raise HTTPException(status_code=422, detail=f"Unsupported item type: {item_type}")
        if item_type not in normalized_types:
            normalized_types.append(item_type)
    if not normalized_types:
        raise HTTPException(status_code=422, detail="At least one type must be selected")
    return normalized_types


def _export_record_warning(record: JsonObject) -> str | None:
    """校验历史记录能否通过当前规范；导出仍保留原始序列化内容。"""

    item_type  = record.get("_type")
    normalizer = get_item_normalizer(str(item_type or ""))
    if not normalizer:
        return None
    try:
        normalizer(record, True)
        return None
    except (ValueError, TypeError, KeyError):
        return f"{item_type}/{record.get('id', '?')}: 记录字段校验失败"


def _collect_event_collection_records(
    db: Database,
    owner_id: str,
    event_records: list[JsonObject],
    export_warnings: list[str],
) -> list[JsonObject]:
    """批量补齐事件图集合头，并为已丢失集合保留可定位告警。"""

    collection_sources: dict[str, JsonObject] = {}
    for record in event_records:
        collection_id = str(record.get("event_collection_id") or "").strip()
        if collection_id:
            collection_sources.setdefault(collection_id, record)
    collections = db.get_event_collections_by_ids(owner_id, list(collection_sources))
    collection_records: list[JsonObject] = []
    for collection_id, source_record in collection_sources.items():
        collection = collections.get(collection_id)
        if collection:
            collection_records.append(serialize_event_collection(collection))
        else:
            export_warnings.append(
                f"event/{source_record.get('id', '?')}: missing event collection {collection_id}"
            )
    return collection_records


def _build_export_dataset(
    db: Database, owner_id: str, selection: ExportSelection
) -> tuple[dict[str, list[JsonObject]], dict[str, int], tuple[date | None, date | None], list[str]]:
    """构建范围过滤后的导出记录、计数和兼容性告警。"""

    selected_types = _normalize_selection(selection)
    start, end = resolve_range(selection)
    zone          = _resolve_timezone(selection.timezone)
    items_by_type = query_items_for_types(db, owner_id, selected_types)

    records_by_type: dict[str, list[JsonObject]] = {}
    counts         : dict[str, int]              = {}
    export_warnings: list[str]                   = []
    for item_type, items in items_by_type.items():
        matched: list[JsonObject] = []
        for item in items:
            if not item_matches_range(item, item_type, start, end, zone):
                continue
            record  = serialize_item(item)
            warning = _export_record_warning(record)
            if warning:
                export_warnings.append(warning)
            matched.append(record)
        records_by_type[item_type] = matched
        counts[item_type]          = len(matched)
    if "event" in records_by_type:
        collection_records = _collect_event_collection_records(
            db,
            owner_id,
            records_by_type["event"],
            export_warnings,
        )
        if collection_records:
            records_by_type[EVENT_COLLECTION_TYPE] = collection_records
            counts[EVENT_COLLECTION_TYPE]          = len(collection_records)
    return records_by_type, counts, (start, end), export_warnings


def _build_bundle_bytes(
    records_by_type: dict[str, list[JsonObject]],
    selection: ExportSelection,
    start: date | None,
    end: date | None,
) -> bytes:
    """以记录本身为唯一计数真值，生成带校验清单的 ZIP。"""

    file_entries: list[JsonObject] = []
    for item_type, records in records_by_type.items():
        file_entries.append(
            {
                "path"  : bundle_file_path(item_type),
                "type"  : item_type,
                "count" : len(records),
                "sha256": compute_sha256(encode_records(records)),
            }
        )

    manifest = build_manifest(
        {
            "types" : list(records_by_type.keys()),
            "preset": selection.preset,
            "start" : start.isoformat() if start else None,
            "end"   : end.isoformat() if end else None,
        },
        file_entries,
        selection.timezone,
    )
    buffer = io.BytesIO()
    write_bundle(buffer, manifest, records_by_type)
    return buffer.getvalue()


def _parse_import_options(options: str | None) -> dict[str, Any]:
    """解析并严格校验导入请求头，拒绝隐式布尔转换和未知选项。"""

    if not options:
        return {}
    try:
        parsed = json.loads(options)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=422, detail="Invalid import options JSON") from exc
    if not isinstance(parsed, dict):
        raise HTTPException(status_code=422, detail="Import options must be an object")
    try:
        model = ImportOptionsModel.model_validate(parsed)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail="Invalid import options") from exc

    normalized = cast(dict[str, Any], model.model_dump(exclude_unset=True))
    if "types" in normalized:
        selected_types = normalized["types"]
        if selected_types is None:
            raise HTTPException(status_code=422, detail="Import types must be a string array")
        normalized["types"] = list(dict.fromkeys(selected_types))
    return normalized


def _upload_filename(request: Request) -> str | None:
    """解码上传文件名请求头；只用于审计展示，编码不合法或过长时在读请求体之前拒绝。"""

    raw = request.headers.get("x-transfer-filename", "")
    try:
        filename = unquote(raw, encoding="utf-8", errors="strict").strip()
    except UnicodeDecodeError as exc:
        raise HTTPException(status_code=422, detail="Invalid upload filename") from exc
    if len(filename) > MAX_UPLOAD_FILENAME_CHARS or has_control_characters(filename):
        raise HTTPException(status_code=422, detail="Invalid upload filename")
    return filename or None


def _upload_too_large() -> HTTPException:
    """上传体超过大小上限时的 413。"""

    return HTTPException(
        status_code = 413,
        detail      = f"文件大小超过限制（最大 {MAX_UPLOAD_SIZE // (1024 * 1024)} MB）",
    )


async def _read_upload_body(request: Request) -> bytes:
    """读取请求体，并在解析压缩包前执行声明值和实际值双重限流。"""

    content_length = request.headers.get("content-length")
    if content_length:
        try:
            size = int(content_length)
        except (ValueError, TypeError):
            size = 0
        if size > MAX_UPLOAD_SIZE:
            raise _upload_too_large()

    # 边接收边累计：缺少或谎报 Content-Length 时，越界即停止读取，超限流量不会先整体驻留内存。
    chunks: list[bytes] = []
    received            = 0
    async for chunk in request.stream():
        received += len(chunk)
        if received > MAX_UPLOAD_SIZE:
            raise _upload_too_large()
        chunks.append(chunk)
    file_bytes = b"".join(chunks)
    if not file_bytes:
        raise HTTPException(status_code=422, detail="Uploaded bundle is empty")
    return file_bytes


def _inspect_bundle_data(
    file_bytes: bytes,
) -> tuple[ParsedBundle, list[JsonObject], list[JsonObject]]:
    """把传输包限制/格式错误转换为稳定的 HTTP 状态。"""

    try:
        return cast(
            tuple[ParsedBundle, list[JsonObject], list[JsonObject]],
            inspect_bundle_bytes(file_bytes),
        )
    except BundleRecordLimitError as exc:
        raise HTTPException(status_code=413, detail="Bundle contains too many records") from exc
    except BundleValidationError as exc:
        raise HTTPException(status_code=422, detail="导入包格式或内容校验失败") from exc


def _selected_import_types(options: dict[str, Any], parsed: ParsedBundle) -> list[str]:
    """按 bundle 可用类型过滤显式选择；未提供选择时导入全部可用类型。"""

    available = [
        summary["type"] for summary in parsed.file_summaries if summary["type"] in SUPPORTED_TYPES
    ]
    if "types" not in options:
        return available
    requested           = cast(list[str], options["types"])
    selected: list[str] = []
    for item_type in requested:
        if item_type not in available:
            continue
        if item_type not in selected:
            selected.append(item_type)
    if not selected:
        raise HTTPException(
            status_code=422, detail="At least one import type must match the bundle"
        )
    return selected


@router.post("/transfer/export/preview")
def preview_export(
    body: ExportRequest,
    owner_id: str = Depends(get_current_user),
    db: Database  = Depends(get_db),
) -> JsonObject:
    """预览导出范围、各类型计数和历史记录兼容性告警。"""

    records_by_type, counts, (start, end), export_warnings = _build_export_dataset(
        db, owner_id, body.selection
    )
    return {
        "ok"  : True,
        "data": {
            "selection": {
                "types" : list(records_by_type.keys()),
                "preset": body.selection.preset,
                "start" : start.isoformat() if start else None,
                "end"   : end.isoformat() if end else None,
            },
            "counts"  : counts,
            "total"   : sum(counts.values()),
            "warnings": export_warnings,
        },
        "message": "",
    }


@router.post("/transfer/export/download")
def download_export(
    body: ExportRequest,
    owner_id: str = Depends(get_current_user),
    db: Database  = Depends(get_db),
) -> Response:
    """生成传输包并在同一成功路径记录导出审计。"""

    records_by_type, counts, (start, end), export_warnings = _build_export_dataset(
        db, owner_id, body.selection
    )
    bundle_bytes = _build_bundle_bytes(records_by_type, body.selection, start, end)
    export_day   = datetime.now(_resolve_timezone(body.selection.timezone)).strftime("%Y-%m-%d")
    filename     = f"pendo-export-{export_day}.pendo.zip"

    total = sum(counts.values())
    db.log_transfer(
        owner_id       = owner_id,
        action         = "export",
        filename       = filename,
        types          = list(records_by_type.keys()),
        record_count   = total,
        result_summary = {"counts": counts, "warnings_count": len(export_warnings)},
    )

    return Response(
        content    = bundle_bytes,
        media_type = "application/zip",
        headers    = {"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/transfer/import/inspect")
async def inspect_import(
    request: Request,
    owner_id: str = Depends(get_current_user),
    db: Database  = Depends(get_db),
) -> JsonObject:
    """在线程池解析传输包，并返回文件、错误和少量样例摘要。"""

    file_bytes = await _read_upload_body(request)
    parsed, valid_records, errors = await run_in_threadpool(_inspect_bundle_data, file_bytes)

    bundle_id        = parsed.manifest.get("bundle_id")
    already_imported = (
        await run_in_threadpool(db.has_imported_bundle, owner_id, bundle_id) if bundle_id else False
    )

    return {
        "ok"  : True,
        "data": {
            "summary": {
                "types": [
                    summary["type"]
                    for summary in parsed.file_summaries
                    if summary["type"] in SUPPORTED_TYPES
                ],
                "files": len(parsed.file_summaries),
            },
            "files" : parsed.file_summaries,
            "counts": {
                "valid"        : len(valid_records) + len(parsed.event_collections),
                "errors"       : len(errors),
                "total_samples": len(valid_records),
            },
            "bundle_id"       : bundle_id,
            "already_imported": already_imported,
            "warnings"        : parsed.warnings,
            "errors"          : errors,
            "samples"         : [
                {key: record.get(key) for key in ("type", "id", "title")}
                for record in valid_records[:5]
            ],
        },
        "message": "",
    }


def _execute_import_sync(
    file_bytes: bytes,
    parsed_options: JsonObject,
    owner_id: str,
    db: Database,
    filename: str | None,
) -> JsonObject:
    parsed, valid_records, errors = _inspect_bundle_data(file_bytes)
    selected      = sorted(_selected_import_types(parsed_options, parsed))
    ambiguous_ids = any(error.get("code") == "duplicate_source_id" for error in errors)
    if ambiguous_ids or (errors and parsed_options.get("invalid_policy") != "skip_invalid"):
        raise HTTPException(
            status_code=422, detail={"errors": errors, "message": "Import validation failed"}
        )
    bundle_id = parsed.manifest.get("bundle_id")
    try:
        details = db.execute_import_bundle(
            owner_id=owner_id,
            bundle_id=bundle_id,
            bundle_key="id:" + bundle_id if bundle_id else "sha256:" + compute_sha256(file_bytes),
            items=valid_records,
            collections=parsed.event_collections if "event" in selected else [],
            types=selected,
            errors=errors,
            filename=filename,
        )
    except ImportDependencyError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        log.error(LogEvent("import.transaction_failed", error=exc))
        raise HTTPException(
            status_code=500, detail="导入事务失败，已全部回滚；请检查导入预检结果或稍后重试"
        ) from exc
    return {
        "ok"  : True,
        "data": {
            "summary": {"types": selected},
            "counts" : {
                "valid" : len(valid_records) + len(parsed.event_collections),
                "errors": len(errors),
            },
            "bundle_id": bundle_id,
            "warnings" : parsed.warnings,
            "errors"   : errors,
            "results"  : {key: len(value) for key, value in details.items()},
            "details"  : details,
        },
        "message": "",
    }


@router.post("/transfer/import/execute")
async def execute_import(
    request: Request,
    x_transfer_options: Annotated[str | None, Header(max_length=4096)] = None,
    owner_id: str = Depends(get_current_user),
    db: Database  = Depends(get_db),
) -> JsonObject:
    """读取并解析 bundle，在 SQLite 写事务中匹配当前所有者的记录并提交。"""

    parsed_options = _parse_import_options(x_transfer_options)
    filename       = _upload_filename(request)
    file_bytes     = await _read_upload_body(request)
    return cast(
        JsonObject,
        await run_in_threadpool(
            _execute_import_sync, file_bytes, parsed_options, owner_id, db, filename
        ),
    )


@router.get("/transfer/logs")
def get_transfer_logs(
    owner_id: str = Depends(get_current_user),
    db: Database  = Depends(get_db),
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> JsonObject:
    """分页读取当前所有者的迁移操作审计日志。"""

    logs = db.get_transfer_logs(owner_id, limit=limit, offset=offset)
    return {
        "ok"     : True,
        "data"   : {"logs": logs},
        "message": "",
    }
