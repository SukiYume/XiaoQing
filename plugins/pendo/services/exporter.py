"""
Pendo Markdown 导出服务。

聊天端只提供导出（导入由 Web 端的传输流程完成）：
- `/pendo export <filename> [range] [type]`
- 生成单个 Markdown 档案文件
- 由上层命令处理器负责将文件通过通道发给用户
"""

from __future__ import annotations

import logging
import re
import time
from contextvars import ContextVar
from datetime import datetime, tzinfo
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from core.sdk.address import owner_scope
from core.sdk.plugin_base import atomic_write_text
from core.shared.log import LogEvent

from ..models.item import DiaryItem, EventItem, Item, LedgerItem, NoteItem, TaskItem
from ..utils.currency import currency_label
from ..utils.error_handlers import error_result, success_result
from ..utils.formatters import PRIORITY_NAMES, collection_node_title
from ..utils.identifiers import new_internal_id, public_id
from ..utils.time_utils import CALENDAR_RANGE_KEYWORDS, TimezoneHelper, parse_search_date_range
from ..utils.validators import shell_tokens

if TYPE_CHECKING:
    from .db import Database

log                                  = logging.getLogger(__name__)
_EXPORT_TIMEZONE: ContextVar[tzinfo] = ContextVar(
    "pendo_export_timezone", default=TimezoneHelper.DEFAULT_TZ
)


_MAX_EXPORT_STEM_CHARS  = 80
_WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{index}" for index in range(1, 10)}
    | {f"LPT{index}" for index in range(1, 10)}
)


def _sanitize_export_filename(raw_name: str) -> str:
    """清洗导出文件名，保留可读性并强制 .md 后缀。"""
    name = (raw_name or "").strip().strip('"').strip("'")
    if not name:
        return ""
    name = re.sub(r"[<>:\"/\\|?*\x00-\x1f]+", "_", name).strip(" .")
    if not name:
        return ""
    stem = name[:-3] if name.lower().endswith(".md") else name
    # 文件系统单个文件名上限约 255 字节；Windows 还保留 CON、NUL 等设备名。
    stem = stem[:_MAX_EXPORT_STEM_CHARS].strip(" .")
    if not stem:
        return ""
    if stem.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES:
        stem = f"_{stem}"
    return f"{stem}.md"


class ExporterService:
    """Pendo 导出服务。"""

    _ALL_WORDS      : ClassVar[frozenset[str]] = frozenset({"all", "全部", "*"})
    _EXPORT_TYPE_MAP: ClassVar[dict[str, str]] = {
        "event" : "event",
        "todo"  : "task",
        "task"  : "task",
        "note"  : "note",
        "ledger": "ledger",
        "diary" : "diary",
        "all"   : "all",
        "全部"    : "all",
        "*"     : "all",
    }
    _TYPE_ORDER : ClassVar[tuple[str, ...]] = ("event", "task", "note", "ledger", "diary")
    _TYPE_LABELS: ClassVar[dict[str, str]]  = {
        "event" : "日程",
        "task"  : "待办",
        "note"  : "笔记",
        "ledger": "记账",
        "diary" : "日记",
    }
    _TYPE_EXPORT_NAMES: ClassVar[dict[str, str]] = {
        "event" : "event",
        "task"  : "todo",
        "note"  : "note",
        "ledger": "ledger",
        "diary" : "diary",
    }
    _TYPE_SUMMARY_HINTS: ClassVar[dict[str, str]] = {
        "event" : "按开始时间归档，保留地点、提醒、日程集合与节点上下文。",
        "task"  : "按计划日期、截止时间或创建时间排序，保留优先级、提醒与完成状态。",
        "note"  : "按创建时间归档，保留分类、标签与关联条目信息。",
        "ledger": "按记账日期归档，突出收支方向、金额与分类。",
        "diary" : "按日记日期归档，保留天气、地点、心情等记录。",
    }

    def __init__(self, db: Database, export_root: Path) -> None:
        self.db           = db
        self._export_root = export_root

    def prune_uploads(self) -> None:
        """每日清理失去上传回执或进程中断后遗留一天的交付快照。"""
        deadline = time.time() - 24 * 60 * 60
        for path in (self._export_root / ".uploads").glob("*.md"):
            try:
                if re.fullmatch(r"[0-9a-f]{32}\.md", path.name) and path.stat().st_mtime < deadline:
                    path.unlink(missing_ok=True)
            except FileNotFoundError:
                continue
            except OSError as exc:
                log.warning(LogEvent("export.snapshot_cleanup_failed", error=exc))

    def export_markdown(self, user_id: str, args: str, *, upload: bool = False) -> dict[str, Any]:
        """导出为单个 Markdown 档案文件。"""
        token = _EXPORT_TIMEZONE.set(TimezoneHelper.get_user_timezone(user_id, self.db))
        try:
            return self._export_markdown(user_id, args, upload)
        finally:
            _EXPORT_TIMEZONE.reset(token)

    def _export_markdown(self, user_id: str, args: str, upload: bool) -> dict[str, Any]:
        """在调用级时区上下文中收集并渲染档案。"""
        params = self._parse_export_args(args)
        if params.get("status") == "error":
            return params

        items = self._collect_items(
            user_id        = user_id,
            selected_types = params["types"],
            start_date     = params["start_date"],
            end_date       = params["end_date"],
        )
        if not items:
            return success_result(
                f"没有找到符合条件的数据\n文件名: {params['filename']}\n"
                f"时间范围: {params['range_label']}\n类型: {params['type_label']}"
            )

        export_dir = self._export_root / owner_scope(user_id)
        file_path  = export_dir / params["filename"]

        counts   = self._build_counts(items)
        markdown = self._render_markdown_document(user_id, items, params, counts)
        atomic_write_text(file_path, markdown)
        # 通道按路径读取文件；并发同名导出各自持有一次上传的快照。
        upload_path = self._export_root / ".uploads" / f"{new_internal_id()}.md" if upload else None
        if upload_path is not None:
            atomic_write_text(upload_path, markdown)
        self._log_export(user_id, params, file_path, items, counts)

        return success_result(
            (
                f"已导出 {len(items)} 条记录到 `{params['filename']}`\n"
                f"时间范围: {params['range_label']}\n"
                f"类型: {params['type_label']}"
            ),
            file_path    = str(file_path.resolve()),
            file_name    = params["filename"],
            upload_path  = str(upload_path.resolve()) if upload_path is not None else None,
            counts       = counts,
            record_count = len(items),
            range_label  = params["range_label"],
            type_label   = params["type_label"],
        )

    def _parse_export_args(self, args: str) -> dict[str, Any]:
        try:
            tokens = [
                token.strip() for token in shell_tokens(args or "", "导出参数") if token.strip()
            ]
        except ValueError as exc:
            return error_result(str(exc))
        if tokens and tokens[0].lower() == "md":
            tokens = tokens[1:]

        if not tokens:
            return error_result(
                "请提供导出文件名。\n\n"
                "示例:\n"
                "/pendo export 我的档案\n"
                "/pendo export 工作回顾 last30d event,todo\n"
                "/pendo export 账本快照 2026-03 ledger"
            )

        filename = _sanitize_export_filename(tokens[0])
        if not filename:
            return error_result("导出文件名无效，请换一个更简单的名字")

        rest        = tokens[1:]
        range_token = None
        if rest and self._looks_like_range_spec(rest[0]):
            range_token = rest.pop(0)

        type_token = ",".join(rest) if rest else None

        range_info = self._parse_range_spec(range_token)
        if range_info.get("status") == "error":
            return range_info

        type_info = self._parse_type_spec(type_token)
        if type_info.get("status") == "error":
            return type_info

        return {
            "status"     : "success",
            "filename"   : filename,
            "start_date" : range_info["start_date"],
            "end_date"   : range_info["end_date"],
            "range_label": range_info["label"],
            "types"      : type_info["types"],
            "type_label" : type_info["label"],
        }

    def _looks_like_range_spec(self, token: str) -> bool:
        normalized = (token or "").strip().lower()
        if not normalized:
            return False
        if normalized in self._ALL_WORDS or normalized in CALENDAR_RANGE_KEYWORDS:
            return True
        if ".." in normalized:
            return True
        return re.fullmatch(r"last\d+d|\d{4}|\d{4}-\d{2}|\d{4}-\d{2}-\d{2}", normalized) is not None

    def _parse_range_spec(self, token: str | None) -> dict[str, Any]:
        normalized = (token or "").strip()
        if not normalized or normalized.lower() in self._ALL_WORDS:
            return {"status": "success", "start_date": None, "end_date": None, "label": "全部时间"}

        start_date, end_date = parse_search_date_range(
            normalized, TimezoneHelper.now(_EXPORT_TIMEZONE.get()).replace(tzinfo=None)
        )
        if not start_date or not end_date:
            return error_result(f"无法解析时间范围: {normalized}")

        return {
            "status": "success",
            "start_date": start_date,
            "end_date": end_date,
            "label": f"{self._format_time_value(start_date)} .. {self._format_time_value(end_date)}",
        }

    def _parse_type_spec(self, token: str | None) -> dict[str, Any]:
        normalized = (token or "").strip()
        if not normalized:
            types = list(self._TYPE_ORDER)
            return {"status": "success", "types": types, "label": "全部类型"}

        parts = [part.strip().lower() for part in re.split(r"[,，+/|]", normalized) if part.strip()]
        if not parts:
            return error_result(f"无法解析类型筛选: {token}")

        selected: list[str] = []
        for part in parts:
            mapped = self._EXPORT_TYPE_MAP.get(part)
            if mapped is None:
                allowed = ", ".join(self._TYPE_EXPORT_NAMES[t] for t in self._TYPE_ORDER)
                return error_result(f"未知导出类型: {part}\n可选类型: {allowed}")
            if mapped == "all":
                selected = list(self._TYPE_ORDER)
                break
            if mapped not in selected:
                selected.append(mapped)

        if not selected:
            selected = list(self._TYPE_ORDER)

        ordered = [item_type for item_type in self._TYPE_ORDER if item_type in selected]
        label   = "、".join(self._TYPE_LABELS[item_type] for item_type in ordered)
        return {"status": "success", "types": ordered, "label": label}

    def _collect_items(
        self, user_id: str, selected_types: list[str], start_date: str | None, end_date: str | None
    ) -> list[Item]:
        items: list[Item] = []
        start_dt          = self._parse_datetime(start_date)
        end_dt            = self._parse_datetime(end_date)
        for item_type in selected_types:
            type_items = self.db.get_all_items(user_id, filters={"type": item_type}, page_size=500)
            for item in type_items:
                if start_dt is not None and end_dt is not None:
                    item_dt = self._get_sort_datetime(item)
                    if item_dt is None or not start_dt <= item_dt <= end_dt:
                        continue
                items.append(item)
        return items

    def _get_sort_datetime(self, item: Item) -> datetime | None:
        candidates: tuple[str | None, ...] = (item.created_at,)
        if isinstance(item, EventItem):
            candidates = (item.start_time, item.created_at)
        elif isinstance(item, TaskItem):
            candidates = (item.plan_date, item.deadline_at, item.created_at)
        elif isinstance(item, LedgerItem):
            candidates = (item.ledger_date, item.created_at)
        elif isinstance(item, DiaryItem):
            candidates = (item.entry_time, item.diary_date, item.created_at)
        return next(
            (parsed for raw in candidates if (parsed := self._parse_datetime(raw)) is not None),
            None,
        )

    def _parse_datetime(self, value: str | None) -> datetime | None:
        if not value:
            return None

        text = str(value).strip()
        if not text:
            return None

        try:
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
                dt = datetime.strptime(text, "%Y-%m-%d")
            else:
                dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None

        if dt.tzinfo is not None:
            # 范围与显示均采用当前导出用户的时区，再比较日历墙钟。
            return dt.astimezone(_EXPORT_TIMEZONE.get()).replace(tzinfo=None)
        return dt

    def _build_counts(self, items: list[Item]) -> dict[str, int]:
        counts = dict.fromkeys(self._TYPE_ORDER, 0)
        for item in items:
            counts[item.type.value] += 1
        return counts

    def _render_markdown_document(
        self, user_id: str, items: list[Item], params: dict[str, Any], counts: dict[str, int]
    ) -> str:
        now = TimezoneHelper.now(_EXPORT_TIMEZONE.get()).isoformat(timespec="seconds")
        sections: list[str] = []

        header = [
            f"# Pendo 导出档案 · {Path(params['filename']).stem}",
            "",
            "> 这是一份可读性优先的 Markdown 档案，适合备份、分享和归档。",
            ">",
            f"> - 导出时间: {now}",
            f"> - 用户标识: {user_id}",
            f"> - 时间范围: {params['range_label']}",
            f"> - 类型筛选: {params['type_label']}",
            f"> - 总条目数: {len(items)}",
            "",
            "## 导出摘要",
            "",
            "| 类型 | 数量 | 说明 |",
            "| --- | ---: | --- |",
        ]
        for item_type in self._TYPE_ORDER:
            if counts[item_type] <= 0:
                continue
            header.append(
                f"| {self._TYPE_LABELS[item_type]} (`{self._TYPE_EXPORT_NAMES[item_type]}`) | "
                f"{counts[item_type]} | {self._TYPE_SUMMARY_HINTS[item_type]} |"
            )
        header.extend(["", "---", "", "## 目录", ""])

        for item_type in self._TYPE_ORDER:
            if counts[item_type] <= 0:
                continue
            header.append(
                f"- [{self._TYPE_LABELS[item_type]} · {counts[item_type]} 条]"
                f"(#{self._TYPE_LABELS[item_type]})"
            )

        for item_type in self._TYPE_ORDER:
            type_items = [item for item in items if item.type.value == item_type]
            if not type_items:
                continue
            sections.append(self._render_type_section(item_type, type_items))

        footer = ["---", "", "_由 Pendo 导出生成。此文件为静态快照，不会随原始数据自动同步。_", ""]

        return "\n".join(header + sections + footer)

    def _render_type_section(self, item_type: str, items: list[Item]) -> str:
        sorted_items = sorted(items, key=lambda item: self._get_sort_datetime(item) or datetime.min)
        blocks = [
            f"## {self._TYPE_LABELS[item_type]}",
            "",
            f"> 共 {len(sorted_items)} 条，导出名为 `{self._TYPE_EXPORT_NAMES[item_type]}`。",
            "",
        ]
        collections: dict[str, dict[str, Any] | None] = {}
        for index, item in enumerate(sorted_items, start=1):
            collection_id = item.event_collection_id if isinstance(item, EventItem) else None
            if collection_id and collection_id not in collections:
                try:
                    collections[collection_id] = self.db.get_event_collection(
                        collection_id, item.owner_id
                    )
                except Exception as exc:
                    log.warning(LogEvent("export.collection_read_failed", error=exc))
                    collections[collection_id] = None
            blocks.append(
                self._render_item_block(item, index, collections.get(collection_id or ""))
            )
        return "\n".join(blocks)

    def _render_item_block(self, item: Item, index: int, collection: dict[str, Any] | None) -> str:
        title = re.sub(r"[\r\n]+", " ", self._display_title(item, collection)).strip()
        lines = [
            f"### {index:02d}. {title}",
            "",
            f"> `{self._TYPE_EXPORT_NAMES[item.type.value]}` · `id:{item.id}`",
            "",
            "| 字段 | 内容 |",
            "| --- | --- |",
        ]
        for label, value in [
            *self._build_common_meta_rows(item, collection),
            *self._build_type_specific_rows(item, collection),
        ]:
            lines.append(f"| {label} | {self._escape_table(value)} |")

        body_sections = self._build_body_sections(item, collection)
        if body_sections:
            lines.extend([""] + body_sections)

        lines.extend(["", "---", ""])
        return "\n".join(lines)

    def _build_common_meta_rows(
        self, item: Item, collection: dict[str, Any] | None
    ) -> list[tuple[str, str]]:
        category = item.ledger_category if isinstance(item, LedgerItem) else item.category
        if collection and category == "未分类":
            category = collection["category"]
        return [
            ("分类", self._value_or_dash(category)),
            ("标签", " ".join(f"`#{tag}`" for tag in item.tags) or "无"),
            ("创建时间", self._format_time_value(item.created_at)),
            ("更新时间", self._format_time_value(item.updated_at)),
        ]

    def _build_type_specific_rows(
        self, item: Item, collection: dict[str, Any] | None
    ) -> list[tuple[str, str]]:
        if isinstance(item, EventItem):
            location = item.location or (collection or {}).get("location")
            return [
                ("开始时间", self._format_time_value(item.start_time)),
                ("结束时间", self._format_time_value(item.end_time)),
                ("地点", self._value_or_dash(location)),
                ("提醒", self._format_reminders(item.remind_times)),
            ]
        if isinstance(item, TaskItem):
            statuses = {"open": "待处理", "done": "已完成", "cancelled": "已取消"}
            return [
                ("计划日期", self._format_time_value(item.plan_date)),
                ("截止时间", self._format_time_value(item.deadline_at)),
                ("优先级", f"P{item.priority} / {PRIORITY_NAMES[item.priority]}"),
                ("状态", statuses[item.status.value]),
                ("完成时间", self._format_time_value(item.completed_at)),
                ("取消时间", self._format_time_value(item.cancelled_at)),
                ("提醒", self._format_reminders(item.remind_times)),
            ]
        if isinstance(item, LedgerItem):
            kinds = {"income": "收入", "expense": "支出", "transfer": "转账"}
            kind  = kinds[item.transaction_type]
            return [
                ("记账日期", self._format_time_value(item.ledger_date)),
                ("交易类型", kind),
                ("金额", f"{kind} {currency_label(item.currency)}{item.amount_cents / 100:.2f}"),
                ("币种", item.currency),
                ("账户", self._value_or_dash(item.account_name)),
                ("转入账户", self._value_or_dash(item.counter_account_name)),
                ("商户", self._value_or_dash(item.merchant)),
                ("备注", self._value_or_dash(item.remark)),
            ]
        if isinstance(item, DiaryItem):
            return [
                ("日记日期", self._format_time_value(item.diary_date)),
                ("记录时间", self._format_time_value(item.entry_time)),
                ("天气", self._value_or_dash(item.weather)),
                ("地点", self._value_or_dash(item.location)),
                ("心情", self._value_or_dash(item.mood)),
                ("心情分数", self._value_or_dash(item.mood_score)),
                ("收藏", "是" if item.is_favorite else "否"),
                ("模板", self._value_or_dash(item.template_id)),
            ]
        return []

    def _display_title(self, item: Item, collection: dict[str, Any] | None) -> str:
        title = item.title.strip() or "无标题"
        return collection_node_title(collection["title"], title) if collection else title

    def _build_body_sections(self, item: Item, collection: dict[str, Any] | None) -> list[str]:
        sections: list[str] = []
        content             = item.content.strip()
        self._append_body_section(sections, "**正文**", [content] if content else [])
        if isinstance(item, NoteItem):
            references = [
                f"- {self._TYPE_LABELS.get(ref.get('type', ''), '条目')}: "
                f"{self._value_or_dash(ref.get('title'))} (`{public_id(ref['id'])}`)"
                for ref in item.references
            ]
            self._append_body_section(sections, "**关联条目**", references)
        if isinstance(item, EventItem):
            self._append_event_body_sections(sections, item, collection)
        if isinstance(item, DiaryItem):
            answers = [
                f"- {self._value_or_dash(row['prompt'])}: {self._value_or_dash(row['answer'])}"
                for row in item.template_answers
            ]
            self._append_body_section(sections, "**模板回答**", answers)
        return sections

    @staticmethod
    def _append_body_section(sections: list[str], heading: str, lines: list[str]) -> None:
        """追加一个非空 Markdown 段落，并统一处理段间空行。"""
        if not lines:
            return
        if sections:
            sections.append("")
        sections.extend([heading, "", *lines])

    def _append_event_body_sections(
        self, sections: list[str], item: EventItem, collection: dict[str, Any] | None
    ) -> None:
        """追加日程集合上下文和节点备注。"""
        if collection:
            collection_lines = [
                f"- 集合标题: {self._value_or_dash(collection.get('title'))}",
                f"- 集合类型: {self._value_or_dash(collection.get('kind'))}",
            ]
            collection_notes = str(collection.get("notes") or "").strip()
            if collection_notes:
                collection_lines.append(f"- 集合备注: {collection_notes}")
            self._append_body_section(sections, "**所属日程集合**", collection_lines)

        notes = item.notes.strip()
        self._append_body_section(sections, "**补充备注**", [notes] if notes else [])

    def _format_time_value(self, value: Any) -> str:
        if value in (None, ""):
            return "未设置"
        text = str(value).strip()
        if not text:
            return "未设置"

        parsed = self._parse_datetime(text)
        if parsed is None:
            return text

        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            return parsed.strftime("%Y-%m-%d")
        return parsed.replace(tzinfo=_EXPORT_TIMEZONE.get()).isoformat(sep=" ", timespec="minutes")

    def _format_reminders(self, times: list[str]) -> str:
        return "、".join(self._format_time_value(time) for time in times) or "未设置"

    def _value_or_dash(self, value: Any) -> str:
        text = str(value).strip() if value not in (None, "") else ""
        return text or "无"

    def _escape_table(self, text: str) -> str:
        return text.replace("|", "\\|").replace("\n", "<br>")

    def _log_export(
        self,
        user_id: str,
        params: dict[str, Any],
        file_path: Path,
        items: list[Item],
        counts: dict[str, int],
    ) -> None:
        try:
            self.db.log_transfer(
                owner_id=user_id,
                action="export",
                filename=file_path.name,
                types=[self._TYPE_EXPORT_NAMES[item_type] for item_type in params["types"]],
                record_count=len(items),
                result_summary={
                    "range"     : params["range_label"],
                    "type_label": params["type_label"],
                    "counts"    : counts,
                    "path"      : str(file_path.resolve()),
                },
            )
        except Exception as exc:
            # 审计日志失败不应影响导出主流程
            log.warning(LogEvent("export.audit_failed", error=exc))
