"""Pendo ZIP 传输包的清单、记录序列化与安全读取。"""

from __future__ import annotations

import hashlib
import io
import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType
from typing import Any, BinaryIO, Final, cast
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile, ZipInfo

from ...models.item import Item
from ...utils.time_utils import is_valid_timezone
from ...utils.validators import (
    COMMON_ITEM_FIELDS,
    EVENT_COLLECTION_FIELDS,
    SUPPORTED_ITEM_TYPES,
    TYPE_SPECIFIC_ITEM_FIELDS,
)

TRANSFER_FORMAT              : Final = "pendo-bundle"
TRANSFER_VERSION             : Final = 2
MAX_BUNDLE_MANIFEST_BYTES    : Final = 1 * 1024 * 1024
MAX_BUNDLE_MEMBER_BYTES      : Final = 50 * 1024 * 1024
MAX_BUNDLE_UNCOMPRESSED_BYTES: Final = 100 * 1024 * 1024
MAX_BUNDLE_RECORDS           : Final = 100_000
MAX_IMPORT_RECORDS           : Final = MAX_BUNDLE_RECORDS * (len(SUPPORTED_ITEM_TYPES) + 1)
SUPPORTED_TYPES              : Final[frozenset[str]] = frozenset(SUPPORTED_ITEM_TYPES)
EVENT_COLLECTION_TYPE        : Final = "event_collection"
# v2 的数据文件固定：五类条目各一个，外加一个日程集合文件。
TYPE_FILE_NAMES: Final[Mapping[str, str]] = MappingProxyType(
    {
        "event" : "data/events.ndjson",
        "task"  : "data/tasks.ndjson",
        "ledger": "data/ledger.ndjson",
        "note"  : "data/notes.ndjson",
        "diary" : "data/diary.ndjson",
    }
)
BUNDLE_PATHS: Final[Mapping[str, str]] = MappingProxyType(
    {**TYPE_FILE_NAMES, EVENT_COLLECTION_TYPE: "data/event_collections.ndjson"}
)
# 一个清单加全部数据文件。
MAX_ARCHIVE_MEMBERS: Final = len(BUNDLE_PATHS) + 1
# 宽松导入允许记录省略 ``_type``，此映射从固定文件名恢复类型。
FILE_NAME_TO_TYPE: Final[Mapping[str, str]] = MappingProxyType(
    {path: item_type for item_type, path in BUNDLE_PATHS.items()}
)
# 导出范围按哪个字段取日期；日程按起止区间、待办按计划日（回退截止日、创建日）另行处理，不在此表。
TIME_FIELD_BY_TYPE: Final[Mapping[str, str]] = MappingProxyType(
    {"ledger": "ledger_date", "note": "created_at", "diary": "diary_date"}
)
COMMON_FIELDS    : Final[frozenset[str]] = frozenset(COMMON_ITEM_FIELDS) - {"type", "owner_id"}
COLLECTION_FIELDS: Final[frozenset[str]] = frozenset(EVENT_COLLECTION_FIELDS) - {
    "owner_id",
    "version",
}
TYPE_FIELDS: Final[Mapping[str, frozenset[str]]] = MappingProxyType(
    {item_type: frozenset(fields) for item_type, fields in TYPE_SPECIFIC_ITEM_FIELDS.items()}
)
RESERVED_IMPORT_FIELDS: Final[frozenset[str]] = frozenset(
    {"_type", "_schema", "owner_id", "_bundle_line"}
)


class BundleValidationError(ValueError):
    """传输包结构、清单或记录格式不符合约定。"""


class BundleRecordLimitError(BundleValidationError):
    """传输包内的总记录数超过单次导入上限。"""


@dataclass(slots=True)
class ParsedBundle:
    """已解析的传输包及逐行校验结果。"""

    manifest         : dict[str, Any]
    records_by_type  : dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    event_collections: list[dict[str, Any]] = field(default_factory=list)
    file_summaries   : list[dict[str, Any]] = field(default_factory=list)
    errors           : list[dict[str, Any]] = field(default_factory=list)
    warnings         : list[str] = field(default_factory=list)


def dict_copy_or_empty(value: object) -> dict[str, Any]:
    """字典的浅拷贝；不是字典的值（缺失、损坏）按空字典处理。"""

    return dict(value) if isinstance(value, dict) else {}


def compute_sha256(bytes_: bytes) -> str:
    """计算传输文件使用的十六进制 SHA-256。"""

    return hashlib.sha256(bytes_).hexdigest()


def build_manifest(
    selection: dict[str, Any], files: list[dict[str, Any]], timezone: str
) -> dict[str, Any]:
    """根据导出选择和文件摘要构建 v2 清单。"""

    return {
        "format"     : TRANSFER_FORMAT,
        "version"    : TRANSFER_VERSION,
        "bundle_id"  : uuid.uuid4().hex,
        "exported_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "source"     : {"app": "pendo-web", "timezone": timezone},
        "selection"  : {
            # event_collection 是 event 的伴随元数据，不作为独立用户选择项写入清单。
            "types" : [t for t in selection["types"] if t != EVENT_COLLECTION_TYPE],
            "preset": selection.get("preset", "all"),
            "start" : selection.get("start"),
            "end"   : selection.get("end"),
        },
        "files"           : files,
        "attachments_mode": "metadata_only",
    }


def _business_fields(
    raw: dict[str, Any], item_type: str, *, importing: bool = False
) -> dict[str, Any]:
    """只保留类型允许的业务字段；导入时遇到未知字段报错，并带上记录所在行。"""

    allowed = (
        COLLECTION_FIELDS
        if item_type == EVENT_COLLECTION_TYPE
        else COMMON_FIELDS | TYPE_FIELDS[item_type]
    )
    if importing:
        unexpected = raw.keys() - allowed - RESERVED_IMPORT_FIELDS
        if unexpected:
            raise BundleValidationError(f"Unsupported field for {item_type}: {min(unexpected)}")
    result            = {key: value for key, value in raw.items() if key in allowed}
    result["context"] = dict_copy_or_empty(result.get("context"))
    if importing and "_bundle_line" in raw:
        result["_bundle_line"] = raw["_bundle_line"]
    return result


def serialize_item(item: Item) -> dict[str, Any]:
    """只导出当前类型的业务字段，所有者由目标账户决定。"""
    item_type = item.type.value
    fields    = _business_fields(item.to_dict(), item_type)
    return {"_type": item_type, "_schema": TRANSFER_VERSION, **fields}


def serialize_event_collection(collection: dict[str, Any]) -> dict[str, Any]:
    """导出日程集合头的业务字段。"""

    return {
        "_type"  : EVENT_COLLECTION_TYPE,
        "_schema": TRANSFER_VERSION,
        **_business_fields(collection, EVENT_COLLECTION_TYPE),
    }


def encode_records(records: list[dict[str, Any]]) -> bytes:
    """把记录编码为 UTF-8 NDJSON：每行一条，非空时以换行结尾。"""

    lines = [json.dumps(record, ensure_ascii=False) for record in records]
    return ("\n".join(lines) + "\n" if lines else "").encode("utf-8")


def write_bundle(manifest: dict[str, Any], members: dict[str, bytes]) -> bytes:
    """把清单和各数据文件（路径到内容）写成 ZIP；总量超过导入上限时拒绝，保证导出可再导入。"""

    manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
    if any(entry["count"] > MAX_BUNDLE_RECORDS for entry in manifest["files"]):
        raise BundleValidationError("Bundle data file has too many records")
    if any(len(payload) > MAX_BUNDLE_MEMBER_BYTES for payload in members.values()):
        raise BundleValidationError("Bundle data file exceeds maximum file size")
    if len(manifest_bytes) + sum(map(len, members.values())) > MAX_BUNDLE_UNCOMPRESSED_BYTES:
        raise BundleValidationError("Bundle exceeds maximum uncompressed size")
    buffer = io.BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", manifest_bytes)
        for path, payload in members.items():
            zf.writestr(path, payload)
    return buffer.getvalue()


def read_bundle(fileobj: BinaryIO) -> ParsedBundle:
    """读取 ``.pendo.zip``，并返回合法记录、逐行错误和宽松模式警告。

    外部工具可省略文件摘要中的 ``sha256``、``count``，也可省略记录中的
    ``_type``、``_schema``；缺失摘要会产生警告，已提供但不匹配的摘要仍会
    作为结构错误拒绝。所有未在清单声明的 ZIP 成员都会被拒绝。
    """

    fileobj.seek(0)
    try:
        with ZipFile(fileobj, "r") as zf:
            infos    = _index_archive_members(zf)
            manifest = _read_manifest(zf, infos)
            files    = _manifest_files(manifest)
            _validate_archive_layout(infos, files)

            result    = ParsedBundle(manifest)
            remaining = MAX_IMPORT_RECORDS
            for path, item_type, entry in files:
                records, count, errors, warnings = _read_record_member(
                    zf, infos[path], entry, item_type, remaining_records=remaining
                )
                remaining -= count
                if item_type == EVENT_COLLECTION_TYPE:
                    result.event_collections = records
                elif records:
                    result.records_by_type[item_type] = records
                result.errors.extend(errors)
                result.warnings.extend(warnings)
                result.file_summaries.append(
                    {"path": path, "type": item_type, "count": count, "valid": len(records)}
                )
            return result
    except BundleValidationError:
        raise
    except (BadZipFile, EOFError, NotImplementedError, OSError, RuntimeError) as exc:
        raise BundleValidationError("Invalid bundle zip") from exc


def _index_archive_members(zf: ZipFile) -> dict[str, ZipInfo]:
    """建立不丢失重复项的成员索引，并拒绝加密或异常成员数量。"""

    members = zf.infolist()
    if len(members) > MAX_ARCHIVE_MEMBERS:
        raise BundleValidationError("Bundle contains too many archive members")

    infos: dict[str, ZipInfo] = {}
    for info in members:
        if info.filename in infos:
            raise BundleValidationError(f"Duplicate archive member: {info.filename}")
        if info.flag_bits & 0x1:
            raise BundleValidationError(
                f"Encrypted archive member is not supported: {info.filename}"
            )
        infos[info.filename] = info
    return infos


def _read_member_bytes(zf: ZipFile, info: ZipInfo, *, max_bytes: int) -> bytes:
    """读取成员内容；ZIP 头里的声明大小可以造假，所以按实际读到的字节数限界。"""

    try:
        with zf.open(info) as member:
            payload = member.read(max_bytes + 1)
    except (BadZipFile, EOFError, NotImplementedError, OSError, RuntimeError) as exc:
        raise BundleValidationError(f"Cannot read archive member: {info.filename}") from exc
    if len(payload) > max_bytes:
        raise BundleValidationError(f"{info.filename} exceeds maximum file size")
    return payload


def _read_manifest(zf: ZipFile, infos: dict[str, ZipInfo]) -> dict[str, Any]:
    """读取清单，并校验导入要用到的根字段：格式版本、包标识、附件模式和来源时区。"""

    info = infos.get("manifest.json")
    if info is None:
        raise BundleValidationError("Bundle is missing manifest.json")
    payload = _read_member_bytes(zf, info, max_bytes=MAX_BUNDLE_MANIFEST_BYTES)
    try:
        manifest: object = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BundleValidationError("Bundle manifest is not valid UTF-8 JSON") from exc
    if not isinstance(manifest, dict):
        raise BundleValidationError("Bundle manifest must be a JSON object")
    if manifest.get("format") != TRANSFER_FORMAT:
        raise BundleValidationError("Unsupported bundle format")
    version = manifest.get("version")
    if type(version) is not int or version != TRANSFER_VERSION:
        raise BundleValidationError("Unsupported bundle version")
    bundle_id = manifest.get("bundle_id")
    if bundle_id is not None and (
        not isinstance(bundle_id, str) or not bundle_id.strip() or len(bundle_id) > 256
    ):
        raise BundleValidationError("Bundle id must be a non-empty string")
    attachments_mode = manifest.get("attachments_mode", "metadata_only")
    if attachments_mode != "metadata_only":
        raise BundleValidationError(f"Unsupported attachments mode: {attachments_mode}")
    source        = manifest.get("source")
    timezone_name = source.get("timezone") if isinstance(source, dict) else None
    if not isinstance(timezone_name, str) or not is_valid_timezone(timezone_name):
        raise BundleValidationError("Bundle manifest source timezone is invalid")
    return cast(dict[str, Any], manifest)


def _manifest_files(manifest: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    """校验清单里的文件条目，返回 ``(路径, 类型, 条目)``；类型可省略，按固定文件名恢复。"""

    files = manifest.get("files")
    if not isinstance(files, list):
        raise BundleValidationError("Bundle manifest files must be a list")
    parsed    : list[tuple[str, str, dict[str, Any]]] = []
    seen_paths: set[str]                              = set()
    for entry in files:
        if not isinstance(entry, dict):
            raise BundleValidationError("Bundle manifest files must contain objects")
        path, declared_type = entry.get("path"), entry.get("type") or ""
        if not isinstance(path, str) or not isinstance(declared_type, str):
            raise BundleValidationError("Bundle manifest file path and type must be strings")
        item_type = declared_type or FILE_NAME_TO_TYPE.get(path, "")
        if BUNDLE_PATHS.get(item_type) != path:
            raise BundleValidationError(f"Invalid file entry in manifest: {path}")
        if path in seen_paths:
            raise BundleValidationError(f"Duplicate bundle file path: {path}")
        seen_paths.add(path)

        expected_count = entry.get("count")
        if expected_count is not None:
            if type(expected_count) is not int or expected_count < 0:
                raise BundleValidationError(f"Invalid count for {path}")
            if expected_count > MAX_BUNDLE_RECORDS:
                raise BundleValidationError(f"{path} has too many records")
        if not isinstance(entry.get("sha256", ""), str):
            raise BundleValidationError(f"Invalid sha256 for {path}")
        parsed.append((path, item_type, entry))
    return parsed


def _validate_archive_layout(
    infos: dict[str, ZipInfo], files: list[tuple[str, str, dict[str, Any]]]
) -> None:
    """核对清单与 ZIP 成员一一对应，并累计未压缩大小和声明行数。"""

    declared = {"manifest.json", *(path for path, _, _ in files)}
    if missing := declared - infos.keys():
        raise BundleValidationError(f"Bundle is missing {min(missing)}")
    if unexpected := infos.keys() - declared:
        raise BundleValidationError(f"Unexpected archive member: {min(unexpected)}")
    for path, _, _ in files:
        if infos[path].file_size > MAX_BUNDLE_MEMBER_BYTES:
            raise BundleValidationError(f"{path} exceeds maximum file size")
    if sum(infos[path].file_size for path in declared) > MAX_BUNDLE_UNCOMPRESSED_BYTES:
        raise BundleValidationError("Bundle exceeds maximum uncompressed size")
    if sum(entry.get("count") or 0 for _, _, entry in files) > MAX_IMPORT_RECORDS:
        raise BundleRecordLimitError("Bundle contains too many total records")


def _parse_record_line(line: str, *, item_type: str, path: str, line_number: int) -> dict[str, Any]:
    """解析单行 NDJSON，并补齐允许省略的类型与格式版本。"""

    record = json.loads(line)
    if not isinstance(record, dict):
        raise BundleValidationError(f"Record in {path}:{line_number} must be a JSON object")

    record_type = record.get("_type")
    if record_type is None:
        record["_type"] = item_type
    elif record_type != item_type:
        raise BundleValidationError(f"Record type mismatch in {path}:{line_number}")

    record_schema = record.get("_schema")
    if record_schema is None:
        record["_schema"] = TRANSFER_VERSION
    elif type(record_schema) is not int or record_schema != TRANSFER_VERSION:
        raise BundleValidationError(f"Unsupported schema in {path}:{line_number}")

    record["_bundle_line"] = line_number
    fields = _business_fields(record, item_type, importing=True)
    return fields if item_type == EVENT_COLLECTION_TYPE else {"type": item_type, **fields}


def _read_record_member(
    zf: ZipFile, info: ZipInfo, entry: dict[str, Any], item_type: str, *, remaining_records: int
) -> tuple[list[dict[str, Any]], int, list[dict[str, Any]], list[str]]:
    """读取一个 NDJSON 成员，保留合法行并收集可定位的逐行错误。"""

    path = info.filename
    file_bytes = _read_member_bytes(zf, info, max_bytes=MAX_BUNDLE_MEMBER_BYTES)
    warnings: list[str] = []
    expected_sha        = entry.get("sha256")
    if expected_sha is None:
        warnings.append(f"{path}: 缺少 sha256 校验和，跳过完整性检查")
    elif expected_sha.lower() != compute_sha256(file_bytes):
        raise BundleValidationError(f"Checksum mismatch for {path}")

    try:
        file_lines = file_bytes.decode("utf-8").split("\n")
    except UnicodeDecodeError as exc:
        raise BundleValidationError(f"{path} is not valid UTF-8") from exc

    records: list[dict[str, Any]] = []
    errors : list[dict[str, Any]] = []
    line_count                    = 0
    for line_number, line in enumerate(file_lines, start=1):
        if not line.strip():
            continue
        line_count += 1
        if line_count > MAX_BUNDLE_RECORDS:
            raise BundleRecordLimitError(f"{path} has too many records")
        if line_count > remaining_records:
            raise BundleRecordLimitError("Bundle contains too many total records")
        try:
            records.append(
                _parse_record_line(line, item_type=item_type, path=path, line_number=line_number)
            )
        except ValueError as exc:
            errors.append(
                {"path": path, "line": line_number, "type": item_type, "message": str(exc)}
            )

    expected_count = entry.get("count")
    if expected_count is None:
        warnings.append(f"{path}: 缺少 count 字段，跳过行数校验")
    elif line_count != expected_count:
        raise BundleValidationError(f"Count mismatch for {path}")
    return records, line_count, errors, warnings
