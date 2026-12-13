"""日程命令处理器，负责创建、查看、编辑、删除和提醒管理。"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC, datetime, tzinfo
from itertools import islice
from typing import TYPE_CHECKING, Any, ClassVar, cast
from zoneinfo import ZoneInfo

from dateutil.rrule import rrulestr
from pydantic import ValidationError

from core.sdk.delivery import CommandOutcome
from core.sdk.interfaces import PluginContextProtocol
from core.sdk.plugin_base import run_sync

from ..config import PendoConfig
from ..core.router import TOP_LEVEL_REDIRECTS
from ..core.types import CommandMessage
from ..models.event_record import EventRecord
from ..models.item import EventItem
from ..services.event_graph import EventFamily, load_event_family
from ..utils.db_ops import DbOpsMixin
from ..utils.error_handlers import error_result, info_result, success_result, validation_details
from ..utils.formatters import ItemFormatter, collection_node_title, is_tag_token
from ..utils.identifiers import (
    is_canonical_internal_id,
    is_public_id_reference,
    new_internal_id,
    public_id,
)
from ..utils.settings_utils import resolve_default_category
from ..utils.time_utils import (
    CN_WEEKDAYS,
    TimezoneHelper,
    normalize_datetime_for_storage,
    now_in_timezone,
    parse_event_time_range,
    parse_remind_times,
    resolve_source_wall_time,
)
from ..utils.validators import (
    MAX_LONG_TEXT_CHARS,
    build_remind_times_from_rules,
    derive_reminder_rules,
    normalize_event_fields,
    normalize_reminder_rules,
    sanitize_text,
    validate_category,
    validate_location,
    validate_tag,
    validate_title,
    with_start_time_reminder_rule,
)
from .event_editing import EventEditingMixin
from .event_support import (
    MONTH_DAY_TIME,
    SHORT_MONTH_DAY_TIME,
    ensure_start_time_reminder,
    event_display_timezone,
    format_conflicts,
    format_event_created,
    format_event_edit_datetime,
    format_event_reminders,
    format_event_updated,
    format_milestone_event_created,
    format_recurring_event_created,
    get_remind_status,
    get_remind_status_label,
)
from .event_views import format_collection_detail, format_leaf_detail

if TYPE_CHECKING:
    from ..services.ai_parser import AIParser
    from ..services.db import Database
    from ..services.reminder import ReminderService

TIME_RANGE_KEYWORDS = frozenset({"today", "tomorrow", "week", "month", "year"})
TIME_RANGE_RE       = re.compile(r"^(last\d+d|\d{4}|\d{4}-\d{2}|\d{4}-\d{2}-\d{2}|\d{2}-\d{2})$")
FORCE_FLAG_RE       = re.compile(r"(?:^|\s)--force(?=\s|$)")


_UNTITLED_EVENT = "无标题日程"
_QUOTED_TEXT_RE = re.compile(r"\"[^\"]*\"|“[^”]*”|'[^']*'")


# 缺信息和有冲突时各开一种会话，等用户补充或确认。
_SESSION_TYPES = {
    "need_info"   : PendoConfig.SESSION_TYPE_EVENT_INFO,
    "need_confirm": PendoConfig.SESSION_TYPE_EVENT_CONFLICT,
}


def _confirmation_outcome(record: EventRecord) -> CommandOutcome:
    """时间冲突待确认：给出允许重叠后原样创建的结构化命令，确认时不再解析。"""

    confirmed = record.model_copy(update={"force": True}).model_dump_json(exclude_unset=True)
    return CommandOutcome("incomplete", confirmation_command="/pendo event record " + confirmed)


def _split_force_flag(text: str) -> tuple[str, bool]:
    """拆出引号外独立的 ``--force`` 标记；它只在调用方已经知道冲突时跳过确认。

    引号里的 ``--force``（例如 ``"git push --force 用法"``）属于正文，原样交给解析器。
    """

    quoted = [match.span() for match in _QUOTED_TEXT_RE.finditer(text)]
    flags  = [
        match
        for match in FORCE_FLAG_RE.finditer(text)
        if not any(start <= match.start() < end for start, end in quoted)
    ]
    if not flags:
        return text, False
    # 只去掉标记本身：正文里的换行、连续空格和 JSON 字符串内容原样保留。
    parts: list[str] = []
    cursor           = 0
    for match in flags:
        parts.append(text[cursor : match.start()])
        cursor = match.end()
    parts.append(text[cursor:])
    return "".join(parts).strip(), True


def _clean_text_fields(fields: dict[str, Any]) -> str | None:
    """原地清洗标题、正文、分类、地点和标签；不合规时给出具体原因。

    存储层不再重复校验，日程字段在进入存储前只在这里清洗一次。
    """

    try:
        if "title" in fields:
            fields["title"] = validate_title(str(fields["title"]))
        if "content" in fields:
            fields["content"] = sanitize_text(str(fields["content"]), MAX_LONG_TEXT_CHARS)
        if fields.get("category"):
            fields["category"] = validate_category(str(fields["category"]))
        if fields.get("location"):
            fields["location"] = validate_location(str(fields["location"]))
        if fields.get("tags"):
            fields["tags"] = [validate_tag(str(tag)) for tag in fields["tags"]]
    except ValueError as exc:
        return f"❌ {exc}"
    return None


_REMINDER_PARSE_ERROR = '❌ 未能从描述中解析出提醒时间，请尝试: "提前1天" "提前2小时30分钟" 等'


def _event_fields(user_id: str, parsed_data: dict[str, Any]) -> dict[str, Any]:
    """单次日程、集合及其节点共用同一份展示字段和提醒规则。"""
    return {
        "owner_id"      : user_id,
        "title"         : parsed_data.get("title", _UNTITLED_EVENT),
        "content"       : parsed_data.get("content", ""),
        "category"      : parsed_data.get("category", PendoConfig.DEFAULT_CATEGORY),
        "location"      : parsed_data.get("location", ""),
        "tags"          : parsed_data.get("tags", []),
        "notes"         : parsed_data.get("notes", ""),
        "context"       : parsed_data.get("context", {}),
        "reminder_rules": parsed_data["reminder_rules"],
        "timezone"      : parsed_data["timezone"],
    }


class EventHandler(EventEditingMixin, DbOpsMixin):
    """日程处理器"""

    db              : Database
    ai_parser       : AIParser
    reminder_service: ReminderService

    def __init__(
        self, db: Database, ai_parser: AIParser, reminder_service: ReminderService
    ) -> None:
        self.db               = db
        self.ai_parser        = ai_parser
        self.reminder_service = reminder_service

    async def handle(
        self,
        user_id: str,
        args: str,
        context: PluginContextProtocol,
        group_id: int | str | None = None,
    ) -> CommandMessage:
        """处理日程相关命令"""
        parts = args.split(maxsplit=1)
        if not parts:
            return await self.list_events(user_id, "today")

        command = parts[0].lower()
        rest    = parts[1] if len(parts) > 1 else ""

        if command == "add":
            return await self.add_event(user_id, rest, context, group_id)
        if command == "record":
            return await self.record_event(user_id, rest, context, group_id)
        if command == "view":
            return await self.view_event(user_id, rest)
        if command == "edit":
            return await self.edit_event(user_id, rest)
        if command == "delete":
            return await self.delete_event(user_id, rest)
        if command == "list":
            return await self.list_events(user_id, rest or "today")
        if command == "reminders":
            return await self.handle_reminders(user_id, rest)

        # 常见拼写错误
        if command == "reminder":
            return error_result("❌ 没有这个命令\n\n正确用法是: /pendo event reminders <id>")

        # 顶层命令误放到 event 下（如 /pendo event confirm xxx）
        if command in TOP_LEVEL_REDIRECTS:
            return error_result(f"❌ 正确用法:\n\n{TOP_LEVEL_REDIRECTS[command]}")

        # 未知命令：仅当第一个词看起来是时间范围时才 fallback 到 list_events
        # 否则直接报错，避免把 "confirm xxx" 之类的误操作渲染成列表
        if command in TIME_RANGE_KEYWORDS or TIME_RANGE_RE.match(command) or ".." in args:
            return await self.list_events(user_id, args)

        return error_result(
            f"❌ 未知子命令: event {command}\n\n可用命令: add, record, list, view, edit, delete, reminders"
        )

    # ==================== 添加日程 ====================

    async def add_event(
        self,
        user_id: str,
        text: str,
        context: PluginContextProtocol,
        group_id: int | str | None = None,
    ) -> CommandMessage:
        """从文本添加日程；``--force`` 表示已经知道时间冲突，直接创建不再确认。"""
        text, force = _split_force_flag(text)
        if not text:
            return error_result("❌ 请提供日程内容\n例如: /pendo event add 明天9点开会")

        # 用 AI 解析自然语言：单次、重复还是多节点由解析器判断，调用方只给原话。
        parsed = await self.ai_parser.parse_event_with_ai(text, user_id)
        result = await self._create_with_sessions(user_id, parsed, context, group_id, force)
        if result.get("status") == "need_confirm":
            # 确认时按这次已解析、已展示给用户的结果原样创建，不再重新解析。
            record = EventRecord.from_parsed(parsed)
            if record is not None:
                result["outcome"] = _confirmation_outcome(record)
        return result

    async def record_event(
        self,
        user_id: str,
        text: str,
        context: PluginContextProtocol,
        group_id: int | str | None = None,
    ) -> CommandMessage:
        """按结构化 JSON 写入日程，不经自然语言解析；``--force`` 同 ``add``。"""
        text, force = _split_force_flag(text)
        try:
            record = EventRecord.model_validate_json(text)
        except ValidationError as exc:
            return error_result("❌ 日程字段校验失败：" + validation_details(exc))
        parsed = self.ai_parser.build_event_result(
            record.parsed_fields(), record.content or record.title, user_id, partial=False
        )
        result = await self._create_with_sessions(
            user_id, parsed, context, group_id, force or record.force
        )
        if result.get("status") == "need_confirm":
            result["outcome"] = _confirmation_outcome(record)
        return result

    async def _create_with_sessions(
        self,
        user_id: str,
        parsed: dict[str, Any],
        context: PluginContextProtocol,
        group_id: int | str | None,
        allow_conflict: bool,
    ) -> CommandMessage:
        """创建解析好的日程；缺信息或有冲突时开会话等用户补充或确认。"""
        if group_id:
            parsed["context"] = {"group_id": group_id}

        result = await self.create_event(user_id, parsed, allow_conflict=allow_conflict)

        session_type = _SESSION_TYPES.get(result.get("status", ""))
        if session_type:
            await context.create_session(
                initial_data = {"type": session_type, "data": result.get("data", parsed)},
                timeout      = PendoConfig.SESSION_TIMEOUT_SECONDS,
            )
        return result

    async def create_event(
        self, user_id: str, parsed_data: dict[str, Any], allow_conflict: bool = False
    ) -> CommandMessage:
        """创建日程"""
        # 设置仓储读取走同步执行边界，数据库加锁等待不占住 Bot 事件循环。
        parsed_data["timezone"] = (
            str(parsed_data.get("timezone") or "").strip()
            or (await run_sync(TimezoneHelper.get_user_timezone, user_id, self.db)).key
        )
        if error := _clean_text_fields(parsed_data):
            return error_result(error)
        milestones, milestone_error = self._normalize_milestones(parsed_data.get("milestones"))
        if milestone_error:
            return error_result(milestone_error)
        if milestones:
            parsed_data["milestones"] = milestones

        # 有里程碑时可从第一项推断开始时间，无需再次向用户追问。
        if not parsed_data.get("start_time"):
            if milestones:
                parsed_data["start_time"] = milestones[0].get("time")
            if not parsed_data.get("start_time"):
                return {
                    "status"        : "need_info",
                    "message"       : "❌ 请问日程的开始时间是？(例如: 明天9点)",
                    "pending_action": "create_event",
                    "missing_fields": ["start_time"],
                    "data"          : parsed_data,
                }

        if not str(parsed_data.get("category") or "").strip():
            parsed_data["category"] = await run_sync(resolve_default_category, self.db, user_id)

        # 提醒规则在这里定下来（含默认的准点提醒），三种创建路径都按它展开各自的提醒时间。
        rules = normalize_reminder_rules(parsed_data.get("reminder_rules"))
        if not rules:
            remind_times = parse_remind_times(parsed_data.get("remind_times"))
            rules        = derive_reminder_rules(parsed_data["start_time"], remind_times)
        parsed_data["reminder_rules"] = with_start_time_reminder_rule(rules)

        # 重复规则优先于多节点，避免 AI 同时生成两者时走错路径。
        if parsed_data.get("rrule"):
            return await self._create_recurring_event(user_id, parsed_data, allow_conflict)
        if len(milestones) >= 2:
            return await self._create_milestone_event(user_id, parsed_data, allow_conflict)
        return await self._create_single_event(user_id, parsed_data, allow_conflict)

    @staticmethod
    def _normalize_milestones(raw_milestones: Any) -> tuple[list[dict[str, Any]], str | None]:
        """校验并按时间排列 AI 返回的多节点日程。"""
        if raw_milestones in (None, []):
            return [], None
        if not isinstance(raw_milestones, list):
            return [], "❌ 多时间节点格式无效，请重新描述各节点时间"

        milestones: list[dict[str, Any]] = []
        awareness : set[bool]            = set()
        for index, raw_milestone in enumerate(raw_milestones, 1):
            milestone, error = EventHandler._normalize_milestone(raw_milestone, index)
            if error or milestone is None:
                return [], error or f"❌ 第 {index} 个时间节点格式无效"
            awareness.add(datetime.fromisoformat(milestone["time"]).tzinfo is not None)
            milestones.append(milestone)

        if len(awareness) > 1:
            return [], "❌ 多时间节点不能混用带时区和不带时区的时间"
        milestones.sort(key=lambda milestone: datetime.fromisoformat(milestone["time"]))
        return milestones, None

    @staticmethod
    def _normalize_milestone(
        raw_milestone: Any, index: int
    ) -> tuple[dict[str, Any] | None, str | None]:
        """规范一个多节点日程，并保留节点名称和备注等业务字段。"""
        if not isinstance(raw_milestone, dict):
            return None, f"❌ 第 {index} 个时间节点格式无效"
        node_time = raw_milestone.get("time")
        if not isinstance(node_time, str) or not node_time.strip():
            return None, f"❌ 第 {index} 个时间节点缺少有效时间"

        fields: dict[str, Any] = {"start_time": node_time}
        if raw_milestone.get("end_time") not in (None, ""):
            fields["end_time"] = raw_milestone["end_time"]
        try:
            normalized_fields = normalize_event_fields(fields, partial=True)
        except (TypeError, ValueError):
            return None, f"❌ 第 {index} 个时间节点的时间格式无效"
        milestone = {**raw_milestone, "time": normalized_fields["start_time"]}
        if normalized_fields["end_time"] is not None:
            milestone["end_time"] = normalized_fields["end_time"]
        return milestone, None

    async def _check_conflicts(
        self,
        user_id: str,
        parsed_data: dict[str, Any],
        windows: Sequence[tuple[str, str | None]],
        allow_conflict: bool,
    ) -> dict[str, Any] | None:
        """一次检查全部时间段，有冲突时返回 need_confirm dict，否则返回 None"""
        if allow_conflict:
            return None
        conflicts = await run_sync(self.reminder_service.detect_conflicts, user_id, windows)
        if conflicts:
            return {
                "status"        : "need_confirm",
                "message"       : format_conflicts(conflicts, parsed_data),
                "pending_action": "create_event_with_conflict",
                "data"          : parsed_data,
            }
        return None

    async def _create_collection(
        self,
        user_id: str,
        parsed_data: dict[str, Any],
        header: dict[str, Any],
        nodes: list[dict[str, Any]],
        action: str,
    ) -> tuple[str, list[EventItem]]:
        """写入集合头和全部节点，返回集合 ID 与节点；``nodes`` 里的字段覆盖共用的展示字段。

        节点的角色、所属集合和集合类型由数据库按集合头补齐。
        """
        shared   = _event_fields(user_id, parsed_data)
        children = [
            EventItem(
                **{**shared, **node},
                remind_times=build_remind_times_from_rules(
                    node["start_time"], parsed_data["reminder_rules"]
                ),
                event_index=index,
            )
            for index, node in enumerate(nodes, 1)
        ]
        collection_id = new_internal_id()
        await run_sync(
            self.db.create_event_collection,
            {**shared, "id": collection_id, **header},
            [(child.id, child) for child in children],
            operation_action=action,
        )
        return collection_id, children

    async def _create_single_event(
        self, user_id: str, parsed_data: dict[str, Any], allow_conflict: bool
    ) -> CommandMessage:
        """创建单次日程"""
        conflict = await self._check_conflicts(
            user_id,
            parsed_data,
            [(parsed_data["start_time"], parsed_data.get("end_time"))],
            allow_conflict,
        )
        if conflict:
            return conflict

        start      = parsed_data["start_time"]
        event_item = EventItem(
            **_event_fields(user_id, parsed_data),
            start_time   = start,
            end_time     = parsed_data.get("end_time"),
            remind_times = build_remind_times_from_rules(start, parsed_data["reminder_rules"]),
        )
        item_id = await self._db_create_with_log(event_item, owner_id=user_id, action="create")
        return success_result(format_event_created(event_item.to_dict()), item_id=item_id)

    async def _create_recurring_event(
        self, user_id: str, parsed_data: dict[str, Any], allow_conflict: bool = False
    ) -> CommandMessage:
        """创建重复日程"""
        try:
            event_timezone = ZoneInfo(parsed_data["timezone"])
            start_dt       = self._recurrence_local_time(parsed_data["start_time"], event_timezone)
            end_dt         = (
                self._recurrence_local_time(parsed_data["end_time"], event_timezone)
                if parsed_data.get("end_time")
                else None
            )
            duration  = end_dt - start_dt if end_dt else None
            user_now  = await run_sync(now_in_timezone, user_id, self.db)
            instances = self._expand_recurring_instances(parsed_data["rrule"], start_dt, user_now)
        except ValueError as exc:
            return error_result(f"❌ 重复日程时间无效：{exc}")

        if not instances:
            return error_result("❌ 所有重复实例均已过期，没有未来可创建的日程")

        spans = [
            (dt.isoformat(), (dt + duration).isoformat() if duration else None) for dt in instances
        ]
        conflict = await self._check_conflicts(user_id, parsed_data, spans, allow_conflict)
        if conflict:
            return conflict

        # 一天多次的重复规则按日期取键会重复，这时键里带上钟点。
        one_per_day = len({dt.date() for dt in instances}) == len(instances)
        key_format  = "%Y%m%d" if one_per_day else "%Y%m%dT%H%M"
        header      = {
            "kind"      : "recurring",
            "rrule"     : parsed_data["rrule"],
            "start_time": spans[0][0],
            "end_time"  : spans[-1][1] or spans[-1][0],
        }
        nodes = [
            {"start_time": start, "end_time": end, "event_node_key": dt.strftime(key_format)}
            for (start, end), dt in zip(spans, instances, strict=True)
        ]
        collection_id, children = await self._create_collection(
            user_id, parsed_data, header, nodes, "create_recurring"
        )

        message = format_recurring_event_created(
            parsed_data.get("title", "无标题"),
            len(children),
            len(parsed_data["reminder_rules"]),
            collection_id,
        )
        if len(instances) == PendoConfig.EVENT_MAX_RRULE_COUNT:
            message += (
                f"\n📅 已生成范围：{instances[0]:%Y-%m-%d} 至 {instances[-1]:%Y-%m-%d}"
                f"\n单次最多生成 {PendoConfig.EVENT_MAX_RRULE_COUNT} 条，后续日期请另行添加重复日程。"
            )
        return success_result(message, item_id=collection_id)

    @staticmethod
    def _recurrence_local_time(value: str, event_timezone: ZoneInfo) -> datetime:
        """把有偏移的瞬时和本地墙钟时间统一到日程 IANA 时区。"""
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is None:
            return resolve_source_wall_time(parsed, "recurrence", event_timezone)
        return parsed.astimezone(event_timezone)

    @staticmethod
    def _expand_recurring_instances(
        rule: str, start_dt: datetime, user_now: datetime
    ) -> list[datetime]:
        """按日程时区展开有界重复规则，并校验夏令时墙钟时间。"""
        zone      = cast(ZoneInfo, start_dt.tzinfo)
        now_local = user_now.astimezone(zone)
        # 本地 UNTIL 按日程时区解释，UTC UNTIL 保留其绝对边界。
        until_match = re.search(r"(?<=UNTIL=)(\d{8}(?:T\d{6})?)(?=;|$)", rule)
        if until_match:
            until_text = until_match.group(1)
            until_dt   = datetime.strptime(
                until_text, "%Y%m%dT%H%M%S" if "T" in until_text else "%Y%m%d"
            ).replace(tzinfo=zone)
            rule = (
                rule[: until_match.start()]
                + until_dt.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
                + rule[until_match.end() :]
            )
        # DTSTART 与 COUNT 始终属于原规则，历史实例只在迭代结果中跳过。
        rrule_obj = rrulestr(rule, dtstart=start_dt)
        future = rrule_obj.xafter(now_local, inc=False) if start_dt <= now_local else rrule_obj
        instances = list(islice(future, PendoConfig.EVENT_MAX_RRULE_COUNT))
        for instance in instances:
            try:
                resolve_source_wall_time(instance.replace(tzinfo=None), "recurrence", zone)
            except ValueError as exc:
                raise ValueError(
                    f"{instance:%Y-%m-%d %H:%M} 在 {zone.key} 的夏令时切换中存在歧义或缺失，请调整时间"
                ) from exc
        return instances

    async def _create_milestone_event(
        self, user_id: str, parsed_data: dict[str, Any], allow_conflict: bool = False
    ) -> CommandMessage:
        """创建多时间节点事件集合和可独立操作的节点 leaf。"""
        milestones = parsed_data["milestones"]
        start_time = parsed_data.get("start_time") or milestones[0]["time"]
        end_time   = parsed_data.get("end_time") or milestones[-1]["time"]

        # 按各节点自己的时间段查冲突；首尾节点之间的空档不占用时间。
        conflict = await self._check_conflicts(
            user_id,
            parsed_data,
            [(milestone["time"], milestone.get("end_time")) for milestone in milestones],
            allow_conflict,
        )
        if conflict:
            return conflict

        header = {"kind": "multi_node", "start_time": start_time, "end_time": end_time}
        nodes  = [
            {
                "title"         : validate_title(milestone.get("name", "无标题节点")),
                "notes"         : milestone.get("notes", ""),
                "start_time"    : milestone["time"],
                "end_time"      : milestone.get("end_time"),
                "event_node_key": f"m{index:02d}",
            }
            for index, milestone in enumerate(milestones, 1)
        ]
        collection_id, children = await self._create_collection(
            user_id, parsed_data, header, nodes, "create_multi_node"
        )

        event_payload = {
            **parsed_data,
            "id"          : collection_id,
            "start_time"  : start_time,
            "end_time"    : end_time,
            "remind_times": sorted({time for child in children for time in child.remind_times}),
            # 回报里带上节点 ID：之后改名或改某个节点不必先查看集合。
            "node_ids": [child.id for child in children],
        }
        return success_result(format_milestone_event_created(event_payload), item_id=collection_id)

    # ==================== 查看日程 ====================

    async def view_event(self, user_id: str, event_id: str) -> CommandMessage:
        """查看单个事件详情"""
        event_id = event_id.strip()
        if not event_id:
            return error_result("❌ 请指定事件ID\n例如: /pendo event view abc12345")
        if error := self._single_token_error(
            event_id, "❌ 日程详情只接受一个ID\n例如: /pendo event view abc12345"
        ):
            return error

        family = await self._load_event_family(user_id, event_id)
        if family.leaf is not None:
            return format_leaf_detail(family.leaf, family.collection, family.children)
        if family.collection:
            return format_collection_detail(family.collection, family.children)
        return await self._missing_event_message(user_id, event_id)

    async def _load_event_family(self, user_id: str, event_or_collection_id: str) -> EventFamily:
        return cast(
            EventFamily, await run_sync(load_event_family, self.db, user_id, event_or_collection_id)
        )

    _RANGE_LABELS: ClassVar[dict[str, str]] = {
        "today"   : "今日",
        "今天"      : "今日",
        "tomorrow": "明日",
        "明天"      : "明日",
        "week"    : "本周",
        "本周"      : "本周",
        "month"   : "本月",
        "本月"      : "本月",
        "year"    : "本年",
        "今年"      : "本年",
    }

    @classmethod
    def _format_list_title(cls, time_range: str, start_dt: datetime, end_dt: datetime) -> str:
        """生成人可读的列表标题，附带实际日期范围"""
        label      = cls._RANGE_LABELS.get(time_range.strip().lower(), time_range)
        date_range = f"{start_dt.strftime('%m月%d日')}–{end_dt.strftime('%m月%d日')}"
        return f"{label} · {date_range}"

    @staticmethod
    def _format_day_delta(target_dt: datetime, current_dt: datetime) -> str:
        delta_days = (target_dt.date() - current_dt.date()).days
        if delta_days == 0:
            return "今天"
        if delta_days > 0:
            return f"{delta_days}天后"
        return f"{abs(delta_days)}天前"

    @classmethod
    def _format_day_header(cls, target_dt: datetime, current_dt: datetime) -> str:
        weekday = CN_WEEKDAYS[target_dt.weekday()]
        return f"{target_dt.strftime('%m月%d日')} {weekday} - {cls._format_day_delta(target_dt, current_dt)}"

    @staticmethod
    def _format_list_item(event: EventItem, current_dt: datetime, label: str) -> tuple[str, str]:
        """列表项：时间段、标题、地点（截断到 15 字）与短 ID；返回 (日期, 文本)。"""

        start    = event.start_time or ""
        date_str = TimezoneHelper.parse(start, current_dt.tzinfo).strftime("%Y-%m-%d")
        time_str = ItemFormatter.format_time_range(
            event.start_time, event.end_time, tz=current_dt.tzinfo or TimezoneHelper.DEFAULT_TZ
        )
        text = f"• {time_str} {label}"
        if event.location:
            text += f" @ {ItemFormatter.truncate_content(event.location, 15)}"
        return date_str, f"{text} {event.display_id}\n"

    @staticmethod
    def _format_graph_list_item(
        event: EventItem, current_dt: datetime, collection: dict[str, Any]
    ) -> tuple[str, str]:
        """集合节点的列表项：集合标题 · 节点标题，并标出多节点（📌）或重复（🔄）。

        行尾在节点 ID 后附上集合 ID：整体修改或删除可以直接使用，不必逐个节点查看所属集合。
        """

        marker = "📌" if collection["kind"] == "multi_node" else "🔄"
        label  = f"{collection_node_title(collection['title'], event.title)} {marker}"
        date_str, text = EventHandler._format_list_item(event, current_dt, label)
        return date_str, text.rstrip("\n") + f"（集合 {public_id(collection['id'])}）\n"

    @staticmethod
    def _parse_event_list_filters(
        raw_query: str,
    ) -> tuple[str, str | None, str | None, CommandMessage | None]:
        """拆分时间范围、分类和标签过滤条件。"""
        category   : str | None = None
        tag        : str | None = None
        range_parts: list[str]  = []
        for part in raw_query.split():
            if part.startswith("cat:"):
                category = part[4:]
                if not category:
                    return "", None, None, error_result("❌ cat: 后面需要分类名")
            elif is_tag_token(part):
                tag = part[1:]
            else:
                range_parts.append(part)
        return " ".join(range_parts) or "today", category, tag, None

    @staticmethod
    def _event_matches_list_filters(
        event: EventItem, collection: dict[str, Any] | None, category: str | None, tag: str | None
    ) -> bool:
        """同时考虑节点和集合元信息的列表过滤。"""
        header = collection or {"category": "", "tags": []}
        if category and category not in {event.category, header["category"]}:
            return False
        return not tag or tag in event.tags or tag in header["tags"]

    async def _parse_user_time_range(
        self, user_id: str, text: str
    ) -> tuple[datetime, str, str] | None:
        """按用户时区解析时间范围，返回 (用户当前时间, 起, 止)；无法解析时返回 ``None``。"""
        current_dt = await run_sync(now_in_timezone, user_id, self.db)
        try:
            start_date, end_date = parse_event_time_range(text, now=current_dt.replace(tzinfo=None))
        except ValueError:
            return None
        return current_dt, start_date, end_date

    async def list_events(self, user_id: str, time_range: str) -> CommandMessage:
        """列出日程

        支持额外过滤参数 (可与时间范围组合使用):
        - cat:xxx  -> 按分类筛选
        - #tag     -> 按标签筛选
        """
        # 单个事件 ID 直接转到详情视图。
        if self._looks_like_id(time_range.strip()):
            return await self.view_event(user_id, time_range.strip())

        time_range, cat_filter, tag_filter, filter_error = self._parse_event_list_filters(
            time_range
        )
        if filter_error:
            return filter_error

        parsed_range = await self._parse_user_time_range(user_id, time_range)
        if parsed_range is None:
            return error_result(
                "❌ 无法解析时间范围，请使用 today/week/month/year、last7d 或 YYYY-MM-DD..YYYY-MM-DD"
            )
        current_dt, start_date, end_date = parsed_range

        events = await run_sync(self.db.get_events_for_range, user_id, start_date, end_date)

        collection_map = await run_sync(
            self.db.get_event_collections_by_ids,
            user_id,
            [event.event_collection_id for event in events if event.event_collection_id],
        )
        events = [
            event
            for event in events
            if self._event_matches_list_filters(
                event,
                collection_map.get(event.event_collection_id or ""),
                cat_filter,
                tag_filter,
            )
        ]
        return self._format_event_list_result(
            events,
            collection_map,
            time_range,
            datetime.fromisoformat(start_date),
            datetime.fromisoformat(end_date),
            current_dt,
            cat_filter,
            tag_filter,
        )

    def _format_event_list_result(
        self,
        events: list[EventItem],
        collection_map: dict[str, dict[str, Any]],
        time_range: str,
        start_dt: datetime,
        end_dt: datetime,
        current_dt: datetime,
        category: str | None,
        tag: str | None,
    ) -> CommandMessage:
        """按日期分组渲染日程列表。"""
        filter_labels = [
            label
            for label in (f"分类:{category}" if category else "", f"#{tag}" if tag else "")
            if label
        ]
        filter_suffix = f" [{', '.join(filter_labels)}]" if filter_labels else ""
        title         = self._format_list_title(time_range, start_dt, end_dt)

        if not events:
            return success_result(
                f"🗓️ {title}{filter_suffix} 没有日程安排\n\n💡 用 /pendo event add <内容> 添加日程"
            )

        message      = f"🗓️ {title}{filter_suffix} (共{len(events)}项)\n"
        current_date = ""

        for event in events:
            if collection := collection_map.get(event.event_collection_id or ""):
                date_str, text = self._format_graph_list_item(event, current_dt, collection)
            else:
                date_str, text = self._format_list_item(event, current_dt, event.title or "无标题")
            if date_str != current_date:
                current_date = date_str
                day_header   = self._format_day_header(datetime.fromisoformat(date_str), current_dt)
                message += f"\n{day_header}\n"
            message += text

        message += "\n💡 /pendo event reminders <id> 查看提醒 · event edit <id> <内容> 编辑"
        return success_result(message)

    # ==================== 编辑日程 ====================

    async def edit_event(self, user_id: str, args: str) -> CommandMessage:
        """编辑日程"""
        parts = args.split(maxsplit=1)
        if len(parts) < 2:
            return error_result("❌ 用法: /pendo event edit <id> <修改内容>")

        event_id, changes = parts[0], parts[1]
        family = await self._load_event_family(user_id, event_id)
        if family.leaf is not None:
            return await self._edit_single_instance(user_id, family.leaf, changes)
        if family.collection:
            return await self._edit_collection(user_id, family.collection, changes)
        return await self._missing_event_message(user_id, event_id)

    async def _edit_collection(
        self, user_id: str, collection: dict[str, Any], changes: str
    ) -> CommandMessage:
        pseudo = EventItem(
            id                    = collection["id"],
            owner_id              = user_id,
            title                 = collection["title"],
            content               = collection["content"] or "",
            category              = collection["category"],
            location              = collection["location"] or "",
            tags                  = collection["tags"],
            notes                 = collection["notes"] or "",
            start_time            = collection["start_time"],
            end_time              = collection["end_time"],
            timezone              = collection["timezone"],
            event_collection_kind = collection["kind"],
        )
        updates            = await self._parse_updates(changes, pseudo)
        allowed            = {"title", "content", "category", "location", "tags", "notes"}
        collection_updates = {k: v for k, v in updates.items() if k in allowed}
        if error := _clean_text_fields(collection_updates):
            return error_result(error)

        new_nodes: list[EventItem] = []
        if updates.get("add_nodes"):
            if collection["kind"] != "multi_node":
                return {"status": "warning", "message": "⚠️ 追加节点需要使用多节点集合 ID"}
            milestones, error = self._normalize_milestones(updates["add_nodes"])
            if error:
                return error_result(error)
            rules = with_start_time_reminder_rule(
                updates.get("node_reminder_rules") or collection["reminder_rules"]
            )
            zone = ZoneInfo(str(collection["timezone"]))
            for milestone in milestones:
                name = milestone.get("name")
                if not isinstance(name, str) or not name.strip():
                    return error_result("❌ 请提供新增节点的名称")
                # AI 时间采用用户墙钟语义；持久化时按集合时区统一转换为 UTC。
                wall_start = datetime.fromisoformat(milestone["time"]).replace(tzinfo=None)
                start = normalize_datetime_for_storage(wall_start, "start_time", zone)
                end   = None
                if milestone.get("end_time"):
                    wall_end = datetime.fromisoformat(milestone["end_time"]).replace(tzinfo=None)
                    end = normalize_datetime_for_storage(wall_end, "end_time", zone)
                new_nodes.append(
                    EventItem(
                        title=validate_title(name),
                        timezone=str(collection["timezone"]),
                        start_time=start,
                        end_time=end,
                        location=collection_updates.get("location", collection["location"] or ""),
                        tags=collection_updates.get("tags", collection["tags"]),
                        notes=milestone.get("notes") or "",
                        reminder_rules=rules,
                        remind_times=build_remind_times_from_rules(start, rules),
                    )
                )
        if not collection_updates and not new_nodes:
            return {"status": "warning", "message": "⚠️ 未识别到有效的集合元信息修改"}

        success = await run_sync(
            self.db.update_event_collection,
            collection["id"],
            collection_updates,
            user_id,
            expected_version = int(collection["version"]),
            new_nodes        = new_nodes,
            operation_log    = {
                "user_id"  : user_id,
                "action"   : "edit_event_collection",
                "item_type": "event",
                "item_id"  : collection["id"],
                "details"  : {"updates": collection_updates},
            },
        )
        if not success:
            return error_result(f"❌ 更新失败: {collection['id']}")
        if new_nodes:
            lines = [f"✅ 已追加 {len(new_nodes)} 个节点（集合 {public_id(collection['id'])}）"]
            lines.extend(
                f"• {node.title}：{format_event_edit_datetime(node.start_time, event_display_timezone(node))}（{node.display_id}）"
                for node in new_nodes
            )
            return success_result("\n".join(lines), item_id=str(collection["id"]))
        return success_result(
            f"✅ 已更新日程集合: {collection_updates.get('title', collection['title'])}"
        )

    async def _edit_single_instance(
        self, user_id: str, event: EventItem, changes: str
    ) -> CommandMessage:
        """编辑单个日程实例：同步提醒并持久化。"""
        updates = await self._parse_updates(changes, event)
        if updates.get("add_nodes"):
            collection_hint = (
                f" {public_id(event.event_collection_id)}" if event.event_collection_id else ""
            )
            return {
                "status" : "warning",
                "message": f"⚠️ 请使用多节点集合 ID{collection_hint} 追加节点",
            }
        if not updates:
            return {"status": "warning", "message": "⚠️ 未识别到有效的修改内容"}
        if error := _clean_text_fields(updates):
            return error_result(error)

        if "reminder_rules" in updates:
            # 新的提前量按改后的开始时间重新展开，规则与提醒时间保持一致。
            updates["remind_times"] = build_remind_times_from_rules(
                updates.get("start_time") or event.start_time, updates["reminder_rules"]
            )
        elif "start_time" in updates and "remind_times" not in updates:
            updates["remind_times"] = build_remind_times_from_rules(
                updates["start_time"], event.reminder_rules
            )
        elif "remind_times" in updates:
            updates["remind_times"] = ensure_start_time_reminder(
                updates["remind_times"], updates.get("start_time") or event.start_time
            )

        changed_fields = set(updates)
        await self._db_update_with_log(
            event.id, updates, user_id, action="edit_event", expected_version=event.version
        )
        updated_event = cast(EventItem, await self._db_get_and_check(event.id, user_id))
        return success_result(format_event_updated(event, updated_event, changed_fields))

    # ==================== 删除日程 ====================

    async def delete_event(self, user_id: str, event_id: str) -> CommandMessage:
        """删除日程"""
        event_id = event_id.strip()
        if not event_id:
            return error_result("❌ 请指定要删除的日程ID")

        family = await self._load_event_family(user_id, event_id)
        if family.leaf is not None:
            deleted = await run_sync(self.db.delete_event_instance, family.leaf.id, user_id)
            if not deleted:
                return error_result(f"❌ 找不到日程 {family.leaf.id}")
            event_title, _collection_deleted = deleted
            return success_result(
                f"🗑️ 已删除日程: {event_title or '无标题'}\n{PendoConfig.UNDO_HINT}"
            )
        if family.collection:
            collection = family.collection
            if not await run_sync(self.db.delete_event_collection, collection["id"], user_id):
                return error_result(f"❌ 删除失败: {collection['id']}")
            return success_result(
                f"🗑️ 已删除日程集合: {collection['title']}\n📊 共删除 {len(family.children)} 个节点"
            )
        return await self._missing_event_message(user_id, event_id)

    # ==================== 查看/修改提醒 ====================

    async def handle_reminders(self, user_id: str, args: str) -> CommandMessage:
        """分发提醒子命令。

        set <id> <描述>、confirm、delete/remove/rm 各有处理函数；list [范围] 和其余参数
        （日期范围或日程 ID）走提醒列表；snooze 属于顶层命令，只返回正确用法。
        """
        parts = args.split(maxsplit=1)
        command = parts[0].lower() if parts else ""
        rest    = parts[1] if len(parts) == 2 else ""
        if command == "set":
            return await self.set_reminders(user_id, rest)
        if command == "confirm":
            return await self.confirm_event_reminders(user_id, rest)
        if command in {"delete", "remove", "rm"}:
            return await self.delete_event_reminders(user_id, rest)
        if command == "list":
            args = rest or "today"
        if command == "snooze":
            display_id = public_id(rest.split()[0] if rest else "<id>")
            return error_result(f"❌ 正确用法:\n\n/pendo snooze {display_id} <时间>")
        return await self.list_reminders(user_id, args)

    async def delete_event_reminders(self, user_id: str, args: str) -> CommandMessage:
        """删除指定事件/系列的一个或多个提醒。"""
        parts = args.split(maxsplit=1)
        if len(parts) < 2:
            return error_result(
                "❌ 用法: /pendo event reminders delete <id> <all|today|future|提醒时间>\n"
                "例如: /pendo event reminders delete abc12345 2030-06-01 09:00"
            )

        selector = parts[1].strip()
        events, collection_id, error = await self._resolve_events_for_reminder_command(
            user_id, parts[0].strip()
        )
        if error:
            return error

        now = await run_sync(now_in_timezone, user_id, self.db)
        matched, error = self._match_reminders(events, selector, now, "删除")
        if error:
            return error

        # 只处理有提醒被选中的日程：留下的提醒时间，以及据此推出的提醒规则。
        removed: dict[str, set[str]] = {}
        for event, remind_time in matched:
            removed.setdefault(event.id, set()).add(remind_time)
        pending_updates: dict[str, tuple[list[str], list[dict[str, int]]]] = {}
        for event in events:
            if event.id in removed:
                next_times = [time for time in event.remind_times if time not in removed[event.id]]
                rules = derive_reminder_rules(event.start_time, next_times)
                pending_updates[event.id] = (next_times, rules)
        deleted_count = sum(len(times) for times in removed.values())

        if collection_id is not None:
            event_rules = [
                pending_updates[event.id][1]
                if event.id in pending_updates
                else event.reminder_rules
                for event in events
            ]
            same_rules = all(rules == event_rules[0] for rules in event_rules)
            await run_sync(
                self.db.update_event_collection_reminders,
                collection_id,
                user_id,
                pending_updates,
                event_rules[0] if same_rules else None,
                expected_child_versions={event.id: event.version for event in events},
            )
        else:
            event = events[0]
            remind_times, reminder_rules = pending_updates[event.id]
            await self._db_update_item(
                event.id,
                {"remind_times": remind_times, "reminder_rules": reminder_rules},
                owner_id         = user_id,
                expected_version = event.version,
            )

        display_target_id = public_id(collection_id) if collection_id else events[0].display_id
        return success_result(
            f"🗑️ 已删除 {deleted_count} 个提醒\n"
            f"💡 用 /pendo event reminders {display_target_id} 查看当前提醒"
        )

    async def confirm_event_reminders(self, user_id: str, args: str) -> CommandMessage:
        """提前确认指定事件/系列的提醒。"""
        parts = args.split(maxsplit=1)
        if not parts:
            return error_result(
                "❌ 用法: /pendo event reminders confirm <id> [today|future|all|提醒时间]\n"
                "例如: /pendo event reminders confirm abc12345 today"
            )

        selector = parts[1].strip() if len(parts) > 1 else "future"
        events, collection_id, error = await self._resolve_events_for_reminder_command(
            user_id, parts[0].strip()
        )
        if error:
            return error

        now = await run_sync(now_in_timezone, user_id, self.db)
        matched, error = self._match_reminders(events, selector, now, "确认")
        if error:
            return error

        confirmed_count = 0
        for event, remind_time in matched:
            is_future   = datetime.fromisoformat(remind_time) > now
            user_action = "preconfirmed" if is_future else "confirmed"
            result      = await run_sync(
                self.db.confirm_reminder,
                event.id,
                user_action,
                owner_id     = user_id,
                remind_time  = remind_time,
                allow_future = True,
            )
            # 只累计数据库本次实际确认的数量，重复确认不算新增。
            confirmed_count += result["confirmed"]
        if confirmed_count == 0:
            return info_result("ℹ️ 匹配到的提醒都已经确认过了")

        subject           = events[0].title or "无标题"
        scope             = "系列" if len(events) > 1 else "日程"
        display_target_id = public_id(collection_id) if collection_id else events[0].display_id
        return success_result(
            f"✅ 已确认 {confirmed_count} 个提醒\n"
            f"🗓️ {scope}: {subject}\n"
            f"💡 用 /pendo event reminders {display_target_id} 查看当前状态"
        )

    async def _resolve_events_for_reminder_command(
        self, user_id: str, query_id: str
    ) -> tuple[list[EventItem], str | None, CommandMessage | None]:
        """解析提醒命令目标，并标记是否明确指向整个集合；没有可操作的日程时带回错误消息。"""
        family = await self._load_event_family(user_id, query_id)
        if family.leaf is not None:
            return [family.leaf], None, None
        if family.collection is None:
            return [], None, await self._missing_event_message(user_id, query_id)
        if not family.children:
            return [], None, error_result(f"❌ 找不到日程 {query_id}")
        return family.children, family.collection["id"], None

    def _match_reminders(
        self, events: list[EventItem], selector: str, now: datetime, action: str
    ) -> tuple[list[tuple[EventItem, str]], CommandMessage | None]:
        """选出 ``selector`` 匹配的 (日程, 提醒时间)；一个也没有或不能一次处理时带回提示消息。"""
        matched = [
            (event, remind_time)
            for event in events
            for remind_time in self._select_reminders_for_confirmation(event, selector, now)
        ]
        if not matched:
            return matched, {"status": "warning", "message": f"⚠️ 没有找到匹配 {selector} 的提醒"}
        return matched, self._ambiguous_selection(selector, matched, now, action)

    @staticmethod
    def _select_reminders_for_confirmation(
        event: EventItem, selector: str, now: datetime
    ) -> list[str]:
        local_times = [
            (time, TimezoneHelper.parse(time, now.tzinfo)) for time in event.remind_times
        ]
        lowered = selector.lower()
        if lowered == "all":
            return event.remind_times
        if lowered == "today":
            return [time for time, local in local_times if local.date() == now.date()]
        if lowered == "future":
            return [time for time, local in local_times if local > now]
        return [
            time
            for time, local in local_times
            if EventHandler._matches_reminder_selector(local, selector)
        ]

    @classmethod
    def _ambiguous_selection(
        cls, selector: str, matches: list[tuple[EventItem, str]], now: datetime, action: str
    ) -> CommandMessage | None:
        """单点时间选中多条提醒时先列出候选，不能一次删除或确认多个时刻。"""

        if selector.lower() in {"all", "future", "today"} or len(matches) <= 1:
            return None
        lines = [f"⚠️ {selector} 匹配到 {len(matches)} 个提醒，请写出完整的日期时间再{action}："]
        for event, remind_time in matches[:10]:
            local = TimezoneHelper.parse(remind_time, now.tzinfo)
            lines.append(f"• {event.title or '无标题'}：{local:%Y-%m-%d %H:%M:%S %z}")
        return {"status": "need_info", "message": "\n".join(lines)}

    @staticmethod
    def _matches_reminder_selector(local_time: datetime, selector: str) -> bool:
        """用户写的时间点是否就是这条提醒（用户时区的 ``local_time``）。"""
        requested = TimezoneHelper.try_parse(selector, local_time.tzinfo)
        if requested is not None:
            # 在 UTC 时间轴上比较：夏令时回拨时两个 fold 的墙钟相同，真实时刻相差一小时。
            # 输入写了秒就精确到秒，否则精确到分钟。
            unit = 1 if re.search(r"\d{1,2}:\d{2}:\d{2}", selector) else 60
            return requested.timestamp() // unit == local_time.timestamp() // unit

        formats = (SHORT_MONTH_DAY_TIME, MONTH_DAY_TIME, "%H:%M")
        for fmt in formats:
            try:
                parsed = datetime.strptime(selector, fmt)
            except ValueError:
                continue

            parsed = parsed.replace(year=local_time.year)
            if fmt == "%H:%M":
                parsed = parsed.replace(month=local_time.month, day=local_time.day)
            return parsed == local_time.replace(tzinfo=None, second=0)
        return False

    async def set_reminders(self, user_id: str, args: str) -> CommandMessage:
        """修改现有事件的提醒时间

        用法: /pendo event reminders set <id> <提醒描述>
        例如: /pendo event reminders set abc12345 提前1天和2小时提醒
        """
        parts = args.split(maxsplit=1)
        if len(parts) < 2:
            return error_result(
                "❌ 用法: /pendo event reminders set <id> <提醒描述>\n"
                "例如: /pendo event reminders set abc12345 提前1天和2小时提醒"
            )

        event_id, reminder_desc = parts[0].strip(), parts[1].strip()

        family = await self._load_event_family(user_id, event_id)
        if family.collection and family.leaf is None:
            return await self._set_collection_reminders(
                user_id, family.collection, family.children, reminder_desc
            )
        event = family.leaf or await self._typed_item(event_id, user_id, EventItem)
        if isinstance(event, dict):
            return event

        # 用 AI 解析提醒描述，事件开始时间是偏移计算基准。
        base_time = event.start_time
        if not base_time:
            return error_result("❌ 该日程没有开始时间，无法计算提醒")

        reminder_rules = await self._parse_reminder_rules(reminder_desc)
        if not reminder_rules:
            return error_result(_REMINDER_PARSE_ERROR)
        remind_times = build_remind_times_from_rules(base_time, reminder_rules)
        await self._db_update_item(
            event_id,
            {"reminder_rules": reminder_rules, "remind_times": remind_times},
            owner_id         = user_id,
            expected_version = event.version,
        )

        lines = [
            f"✅ 已更新提醒: {event.title or '无标题'}",
            f"🔔 共 {len(remind_times)} 个提醒（含默认准点提醒）",
        ]
        display_timezone = event_display_timezone(event)
        for t in remind_times:
            lines.append(
                f"  ⏰ {ItemFormatter.format_datetime(t, MONTH_DAY_TIME, tz=display_timezone)}"
            )
        lines.append(f"\n💡 用 /pendo event reminders {event.display_id} 查看详情")
        return success_result("\n".join(lines))

    async def _parse_reminder_rules(self, reminder_desc: str) -> list[dict[str, int]]:
        """把“提前1天”这类描述解析为提醒规则，并补上默认的准点提醒；解析不出时返回空列表。"""

        reminder_rules = await run_sync(
            self.ai_parser.build_reminder_rules_from_description, reminder_desc
        )
        return with_start_time_reminder_rule(reminder_rules) if reminder_rules else []

    async def _set_collection_reminders(
        self,
        user_id: str,
        collection: dict[str, Any],
        children: list[EventItem],
        reminder_desc: str,
    ) -> CommandMessage:
        if not children:
            return {"status": "warning", "message": "⚠️ 该日程集合没有可设置提醒的节点"}

        reminder_rules = await self._parse_reminder_rules(reminder_desc)
        if not reminder_rules:
            return error_result(_REMINDER_PARSE_ERROR)
        child_updates = {
            child.id: (
                build_remind_times_from_rules(child.start_time, reminder_rules),
                reminder_rules,
            )
            for child in children
        }
        await run_sync(
            self.db.update_event_collection_reminders,
            collection["id"],
            user_id,
            child_updates,
            reminder_rules,
            expected_version=int(collection["version"]),
        )
        return success_result(
            f"✅ 已更新日程集合提醒: {collection['title']}\n📊 共更新 {len(children)} 个节点"
        )

    @staticmethod
    def _events_with_reminders_in_range(
        events: list[EventItem], start_dt: datetime, end_dt: datetime, zone: tzinfo | None
    ) -> list[tuple[EventItem, list[str]]]:
        """保留至少有一个提醒落在查询范围内的日程。"""
        matched: list[tuple[EventItem, list[str]]] = []
        for event in events:
            in_range = [
                time
                for time in event.remind_times
                if start_dt <= TimezoneHelper.parse(time, zone).replace(tzinfo=None) <= end_dt
            ]
            if in_range:
                matched.append((event, in_range))
        return matched

    async def list_reminders(self, user_id: str, args: str) -> CommandMessage:
        """查看日程提醒"""
        query = (args or "today").strip()

        # ID 查询直接显示该日程或集合的提醒详情。
        if self._looks_like_id(query):
            return await self._format_reminders_by_id(user_id, query)

        # 按用户时区解析范围，显式错误不得静默回退到今天。
        parsed_range = await self._parse_user_time_range(user_id, query)
        if parsed_range is None:
            return error_result("❌ 无法解析提醒时间范围")
        current_dt, start_date, end_date = parsed_range
        start_dt, end_dt = datetime.fromisoformat(start_date), datetime.fromisoformat(end_date)

        # 直接读取该用户全部有提醒日程，避免“提前 30 天”一类
        # 人为窗口漏掉更早设置的提醒。
        reminder_items = await run_sync(self.db.get_all_events_with_reminders, user_id)
        events         = [item for item in reminder_items if isinstance(item, EventItem)]

        # 不要求日程本身在范围内，只看提醒时刻。
        event_reminders = self._events_with_reminders_in_range(
            events, start_dt, end_dt, current_dt.tzinfo
        )

        title = self._format_list_title(query, start_dt, end_dt)
        if not event_reminders:
            return success_result(f"🔔 {title} 没有提醒")

        # 按最早的范围内提醒时间排序
        event_reminders.sort(key=lambda pair: pair[1][0])
        reminder_events = [event for event, _remind_times in event_reminders]
        collection_map  = await run_sync(
            self.db.get_event_collections_by_ids,
            user_id,
            [event.event_collection_id for event in reminder_events if event.event_collection_id],
        )
        log_maps = await run_sync(
            self.db.get_reminder_logs_by_item_ids, user_id, [event.id for event in reminder_events]
        )
        message          = f"🔔 {title} (共{len(event_reminders)}项)\n"
        display_timezone = current_dt.tzinfo or TimezoneHelper.DEFAULT_TZ
        for event, remind_times in event_reminders:
            log_map  = log_maps[event.id]
            time_str = ItemFormatter.format_datetime(
                event.start_time or "", MONTH_DAY_TIME, tz=display_timezone
            )
            display_title = event.title or "无标题"
            if collection := collection_map.get(event.event_collection_id or ""):
                display_title = collection_node_title(collection["title"], event.title)
            message += f"\n🗓️ {time_str} {display_title} {event.display_id}\n"
            for t in remind_times:
                t_str = ItemFormatter.format_datetime(t, SHORT_MONTH_DAY_TIME, tz=display_timezone)
                status = get_remind_status(log_map.get(t))
                message += f"  ⏰ {t_str} {status}\n"

        return success_result(message)

    async def _format_reminders_by_id(self, user_id: str, query_id: str) -> CommandMessage:
        """按ID格式化提醒信息

        支持 collection id、leaf id 或单次事件 id。
        """
        family = await self._load_event_family(user_id, query_id)
        leaf, collection = family.leaf, family.collection
        events   = [leaf] if leaf else family.children
        log_maps = await run_sync(
            self.db.get_reminder_logs_by_item_ids, user_id, [event.id for event in events]
        )
        if leaf and collection:
            return self._format_node_reminders(leaf, collection, log_maps[leaf.id])
        if leaf:
            return format_event_reminders(leaf, log_maps[leaf.id])
        if collection:
            return self._format_collection_reminders(collection, family.children, log_maps)
        return await self._missing_event_message(user_id, query_id)

    @staticmethod
    def _format_node_reminders(
        event: EventItem, collection: dict[str, Any], log_map: dict[str, dict[str, Any]]
    ) -> CommandMessage:
        remind_times = event.remind_times
        if not remind_times:
            return info_result(
                f"🔔 日程: {collection['title']} · {event.title or '无标题'}\n\n未设置提醒"
            )

        lines: list[str] = []
        display_timezone = event_display_timezone(event)
        lines.append(f"🔔 {collection['title']}")
        lines.append(f"📌 {event.title or '无标题'}")
        lines.append(
            f"🗓️ 节点时间: {ItemFormatter.format_datetime(event.start_time or '', MONTH_DAY_TIME, tz=display_timezone)}"
        )
        lines.append("─" * 30)
        for index, remind_time in enumerate(remind_times, 1):
            time_str = ItemFormatter.format_datetime(
                remind_time, MONTH_DAY_TIME, tz=display_timezone
            )
            status = get_remind_status_label(log_map.get(remind_time))
            lines.append(f"⏰ 提醒 {index}: {time_str}  {status}")
        return success_result("\n".join(lines))

    @staticmethod
    def _format_collection_reminders(
        collection: dict[str, Any],
        children: list[EventItem],
        log_maps: dict[str, dict[str, dict[str, Any]]],
    ) -> CommandMessage:
        lines: list[str] = []
        lines.append(f"🔔 {collection['title']} 的提醒列表")
        lines.append(f"📊 共 {len(children)} 个节点")
        lines.append("─" * 30)
        for index, child in enumerate(children, 1):
            remind_times = child.remind_times
            lines.append("")
            display_timezone = event_display_timezone(child)
            child_time       = ItemFormatter.format_datetime(
                child.start_time or "", MONTH_DAY_TIME, tz=display_timezone
            )
            lines.append(f"{index}. 📌 {child_time} {child.title or '无标题'}")
            if not remind_times:
                lines.append("     ⏰ 无提醒")
            else:
                log_map = log_maps[child.id]
                for remind_time in remind_times:
                    formatted_time = ItemFormatter.format_datetime(
                        remind_time, SHORT_MONTH_DAY_TIME, tz=display_timezone
                    )
                    status = get_remind_status(log_map.get(remind_time))
                    lines.append(f"     ⏰ {formatted_time} {status}")
            lines.append(f"     🆔 {child.display_id}")
        return success_result("\n".join(lines))

    # ==================== 辅助方法 ====================

    def _looks_like_id(self, text: str) -> bool:
        """判断是否像完整 UUID 或 8 位用户标识。"""
        return is_public_id_reference(text) or is_canonical_internal_id(text)

    async def _missing_event_message(self, user_id: str, event_id: str) -> CommandMessage:
        """ID 不对应任何日程时的回复：属于其他类型的条目给出指路提示，否则报找不到。"""
        event_id = event_id.strip()
        item = await self._db_get_item(event_id, owner_id=user_id)
        if item is not None and not isinstance(item, EventItem):
            return self._build_wrong_type_message(event_id, "日程", item)
        return error_result(f"❌ 找不到日程 {event_id}")
