"""条目和日程集合的新建、修改、删除。聊天命令和网页接口都调用这里，默认值和联动规则只写这一份。

调用方负责解析输入和组织回复。字段不合规时抛出 ``ValueError``，条目已被别处改过时抛出
``ItemVersionConflictException``，找不到时抛出 ``ItemNotFoundException``。
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from typing import Any, Final
from zoneinfo import ZoneInfo

from ..core.exceptions import ItemNotFoundException, ItemVersionConflictException
from ..models.item import ITEM_TYPE_CLASS_MAP, EventItem, Item, ItemType, NoteItem
from ..utils.identifiers import new_internal_id
from ..utils.settings_utils import resolve_default_category
from ..utils.time_utils import TimezoneHelper, normalize_item_datetimes_for_storage, now_in_timezone
from ..utils.validators import (
    build_remind_times_from_rules,
    default_task_plan_date,
    derive_reminder_rules,
    normalize_event_fields,
    normalize_item_fields,
)
from .ai_parser import analyze_diary_mood_rule
from .db import Database

_DIARY_CATEGORY          : Final = "日记"
_MAX_DERIVED_TITLE_SOURCE: Final = 200
_DERIVED_TITLE_CHARS     : Final = 40

# 改了左边任意一个字段，右边的字段跟着一起写入。
_LINKED_FIELDS: Final[dict[str, tuple[tuple[set[str], set[str]], ...]]] = {
    "event": (
        ({"start_time"}, {"end_time", "reminder_rules", "remind_times"}),
        ({"reminder_rules", "remind_times"}, {"reminder_rules", "remind_times"}),
    ),
    "task": (
        ({"deadline_at", "reminder_rules", "remind_times"}, {"reminder_rules", "remind_times"}),
        ({"status"}, {"completed_at", "cancelled_at"}),
    ),
    "note"  : (({"references", "related_items"}, {"references", "related_items"}),),
    "ledger": (
        ({"amount", "amount_cents"}, {"amount", "amount_cents"}),
        ({"transaction_type"}, {"ledger_category", "counter_account_name"}),
    ),
}

# 集合头和它的节点共用的字段。
_SHARED_EVENT_FIELDS: Final = (
    "title",
    "content",
    "category",
    "location",
    "tags",
    "notes",
    "timezone",
    "reminder_rules",
)


# ──────────────────── 默认值 ────────────────────


def derive_title(content: str) -> str:
    """由正文得到标题：一行且不长时就是正文，多行或很长时取首个非空行的开头。"""

    text = content.strip()
    if len(text) <= _MAX_DERIVED_TITLE_SOURCE and "\n" not in text:
        return text
    line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    return line[:_DERIVED_TITLE_CHARS] + ("…" if len(line) > _DERIVED_TITLE_CHARS else "")


def new_item_defaults(db: Database, owner_id: str) -> dict[str, str]:
    """新建表单预先填好的计划日期和分类。"""

    return {
        "plan_date": default_task_plan_date(now_in_timezone(owner_id, db)),
        "category" : resolve_default_category(db, owner_id),
    }


def _fill_event_defaults(db: Database, owner_id: str, fields: dict[str, Any]) -> None:
    if not str(fields.get("category") or "").strip():
        fields["category"] = resolve_default_category(db, owner_id)
    if not str(fields.get("timezone") or "").strip():
        fields["timezone"] = TimezoneHelper.get_user_timezone(owner_id, db).key


def _fill_defaults(
    db: Database, owner_id: str, kind: str, fields: dict[str, Any], now: datetime
) -> None:
    """补上没写的字段。只有待办的计划日期可以明确留空，写成 ``None`` 表示还没安排。"""

    if kind == "event":
        _fill_event_defaults(db, owner_id, fields)
    elif kind == "task":
        fields.setdefault("plan_date", default_task_plan_date(now))
    elif kind == "note":
        if not str(fields.get("category") or "").strip():
            fields["category"] = resolve_default_category(db, owner_id)
        if not str(fields.get("title") or "").strip():
            fields["title"] = derive_title(str(fields.get("content") or ""))
    elif kind == "ledger":
        fields["ledger_date"] = fields.get("ledger_date") or f"{now:%Y-%m-%d}"
        fields["content"]     = fields.get("remark") or ""
    elif kind == "diary":
        fields["category"]   = _DIARY_CATEGORY
        fields["diary_date"] = fields.get("diary_date") or f"{now:%Y-%m-%d}"
        fields["entry_time"] = fields.get("entry_time") or f"{fields['diary_date']}T{now:%H:%M:%S}"
        if not fields.get("mood") and not fields.get("mood_score"):
            content                              = str(fields.get("content") or "")
            fields["mood"], fields["mood_score"] = analyze_diary_mood_rule(content)


# ──────────────────── 条目 ────────────────────


def create_item(
    db: Database,
    owner_id: str,
    item_type: ItemType,
    fields: dict[str, Any],
    *,
    group_id: int | str | None = None,
) -> Item:
    """新建一个条目，没写的字段取默认值。返回写入的内容。"""

    kind = item_type.value
    now  = now_in_timezone(owner_id, db)
    data = {
        name: value for name, value in fields.items() if value is not None or name == "plan_date"
    }
    _fill_defaults(db, owner_id, kind, data, now)
    stamp = now.astimezone(UTC).isoformat(timespec="seconds")
    data.update(
        type       = kind,
        owner_id   = owner_id,
        context    = {"group_id": group_id} if group_id else {},
        created_at = stamp,
        updated_at = stamp,
    )
    data = normalize_item_fields(data)
    if kind == "note":
        data["references"]    = resolve_references(db, owner_id, _reference_ids(data))
        data["related_items"] = [reference["id"] for reference in data["references"]]
    elif kind == "diary" and not data["title"]:
        moment        = TimezoneHelper.parse(data["entry_time"], now.tzinfo)
        data["title"] = f"{data['diary_date']} {moment:%H:%M} 日记"
    item = ITEM_TYPE_CLASS_MAP[item_type](**{**data, "type": item_type})
    db.insert_item(item, operation_log={"user_id": owner_id, "action": "create", "item_type": kind})
    return item


def update_item(db: Database, item: Item, changes: dict[str, Any]) -> Item | None:
    """修改条目，受影响的字段一起更新，可以撤销。没有变化时返回 ``None``。"""

    kind    = item.type.value
    before  = item.to_dict()
    current = dict(before)
    # 没带时区的时间先按日程或用户的时区换成确定的时刻，再和库里的时间一起计算
    timed = {**changes, "type": kind, "timezone": changes.get("timezone") or before.get("timezone")}
    timed = normalize_item_datetimes_for_storage(
        timed, TimezoneHelper.get_user_timezone(item.owner_id, db)
    )
    changes = {name: timed[name] for name in changes}
    if kind == "event":
        _link_event_changes(current, changes)
    elif kind == "ledger":
        _link_ledger_changes(current, changes)
    elif kind == "note":
        if "title" in changes and not str(changes["title"] or "").strip():
            changes["title"] = derive_title(str(changes.get("content", current["content"])))
    elif "status" in changes and changes["status"] != before["status"]:
        current.update(completed_at=None, cancelled_at=None)
    if "remind_times" in changes and "reminder_rules" not in changes:
        # 明确给出提醒时间时，原来的提前量作废
        current["reminder_rules"] = []

    normalized = normalize_item_fields({**current, **changes})
    if isinstance(item, NoteItem) and changes.keys() & {"references", "related_items"}:
        normalized.update(_changed_references(db, item, changes))
    names = set(changes)
    for triggers, linked in _LINKED_FIELDS.get(kind, ()):
        if triggers & changes.keys():
            names |= linked
    updates = {name: normalized[name] for name in names if normalized[name] != before[name]}
    if not updates:
        return None
    updated = db.update_item(
        item.id,
        updates,
        item.owner_id,
        expected_version = item.version,
        item_type        = kind,
        operation_log    = {"user_id": item.owner_id, "action": f"edit_{kind}", "item_type": kind},
    )
    if not updated:
        raise ItemVersionConflictException(item.id)
    return db.get_item(item.id, item.owner_id)


def delete_item(db: Database, item: Item) -> None:
    """删除条目，可以撤销。多节点日程删掉最后一个节点时，集合一起删除。"""

    if item.type is ItemType.EVENT:
        deleted = db.delete_event_instance(item.id, item.owner_id) is not None
    else:
        log = {"user_id": item.owner_id, "action": "delete", "item_type": item.type.value}
        deleted = db.delete_item(item.id, owner_id=item.owner_id, operation_log=log)
    if not deleted:
        raise ItemNotFoundException(item.id)


def _link_event_changes(current: dict[str, Any], changes: dict[str, Any]) -> None:
    """改了开始时间时保持原来的时长和提前量；清空提醒规则时连提醒时间一起清空。"""

    if changes.get("start_time") and "end_time" not in changes and current["end_time"]:
        start, end, moved = (
            datetime.fromisoformat(value)
            for value in (current["start_time"], current["end_time"], changes["start_time"])
        )
        if end > start:
            changes["end_time"] = (moved + (end - start)).isoformat()
    if "reminder_rules" in changes:
        if not changes["reminder_rules"]:
            changes["remind_times"] = []
    elif "start_time" in changes and not current["reminder_rules"]:
        current["reminder_rules"] = derive_reminder_rules(
            current["start_time"], current["remind_times"]
        )


def _link_ledger_changes(current: dict[str, Any], changes: dict[str, Any]) -> None:
    """转账和收支互换时，换掉不再适用的分类和转入账户。备注同时写进正文，才能被搜索到。"""

    if "remark" in changes:
        changes["content"] = changes["remark"]
    if "amount" in changes and "amount_cents" not in changes:
        del current["amount_cents"]
    was_transfer = current["transaction_type"] == "transfer"
    is_transfer  = (changes.get("transaction_type") or current["transaction_type"]) == "transfer"
    if not is_transfer:
        if str(changes.get("counter_account_name") or "").strip():
            raise ValueError("只有转账账目可以设置转入账户")
        current["counter_account_name"] = ""
    if was_transfer != is_transfer:
        current["ledger_category"] = "转账" if is_transfer else "其他"


# ──────────────────── 笔记引用 ────────────────────


def resolve_references(
    db: Database, owner_id: str, ids: Iterable[str], *, source_id: str = ""
) -> list[dict[str, Any]]:
    """把条目 ID 换成带类型和标题的引用。目标不存在，或者就是 ``source_id`` 自己时抛出 ``ValueError``。"""

    references: dict[str, dict[str, Any]] = {}
    for raw_id in ids:
        target = db.get_item(raw_id, owner_id)
        if target is None:
            raise ValueError(f"关联条目不存在: {raw_id}")
        if target.id == source_id:
            raise ValueError("笔记不能关联自身")
        references[target.id] = {
            "kind" : "item",
            "id"   : target.id,
            "type" : target.type.value,
            "title": target.title or "无标题",
        }
    return list(references.values())


def _reference_ids(fields: dict[str, Any]) -> list[str]:
    ids = [reference["id"] for reference in fields.get("references") or ()]
    return list(dict.fromkeys([*ids, *(fields.get("related_items") or ())]))


def _changed_references(db: Database, note: NoteItem, changes: dict[str, Any]) -> dict[str, Any]:
    """留下的引用保持原样，只核对新加的，所以引用过已删除条目的笔记仍能编辑。"""

    wanted = _reference_ids(changes)
    known  = set(_reference_ids(note.to_dict()))
    added  = resolve_references(
        db, note.owner_id, [ref_id for ref_id in wanted if ref_id not in known], source_id=note.id
    )
    added = [reference for reference in added if reference["id"] not in known]
    return {
        "references"   : [ref for ref in note.references if ref["id"] in wanted] + added,
        "related_items": [ref_id for ref_id in note.related_items if ref_id in wanted]
        + [reference["id"] for reference in added],
    }


# ──────────────────── 日程集合 ────────────────────


def create_collection(
    db: Database,
    owner_id: str,
    kind: str,
    fields: dict[str, Any],
    nodes: Sequence[dict[str, Any]],
    *,
    rrule: str | None          = None,
    group_id: int | str | None = None,
) -> tuple[str, list[EventItem]]:
    """新建多节点或重复日程，返回集合 ID 和各节点。``nodes`` 里的字段覆盖 ``fields`` 里共用的。"""

    shared            = dict(fields)
    shared["context"] = {"group_id": group_id} if group_id else {}
    _fill_event_defaults(db, owner_id, shared)
    children = [
        EventItem(**normalize_event_fields({**shared, **node}), event_index=index)
        for index, node in enumerate(nodes, 1)
    ]
    zone = ZoneInfo(children[0].timezone)

    def instant(value: str) -> datetime:
        return TimezoneHelper.parse(value, zone)

    starts        = [str(child.start_time) for child in children]
    ends          = [child.end_time or str(child.start_time) for child in children]
    header        = normalize_event_fields({**shared, "start_time": starts[0]})
    collection_id = new_internal_id()
    db.create_event_collection(
        {
            **{name: header[name] for name in _SHARED_EVENT_FIELDS},
            "id"        : collection_id,
            "owner_id"  : owner_id,
            "context"   : shared["context"],
            "kind"      : kind,
            "rrule"     : rrule,
            "start_time": min(starts, key=instant),
            "end_time"  : max(ends, key=instant),
        },
        [(child.id, child) for child in children],
    )
    return collection_id, children


def update_collection(
    db: Database,
    collection: dict[str, Any],
    changes: dict[str, Any],
    new_nodes: Sequence[dict[str, Any]] = (),
) -> list[EventItem]:
    """修改集合共用的字段、追加节点，可以撤销。返回新增的节点；改了提醒规则时全部节点重新排提醒。"""

    owner_id = collection["owner_id"]
    updates  = dict(changes)
    for name in ("category", "timezone"):
        if name in updates and not str(updates[name] or "").strip():
            defaults: dict[str, Any] = {}
            _fill_event_defaults(db, owner_id, defaults)
            updates[name] = defaults[name]
    normalized = normalize_event_fields(
        {"start_time": collection["start_time"], **updates}, partial=True
    )
    updates = {name: normalized[name] for name in updates}
    shared  = {name: updates.get(name, collection[name]) for name in _SHARED_EVENT_FIELDS}
    added   = [
        EventItem(**normalize_event_fields({**shared, "content": "", "notes": "", **node}))
        for node in new_nodes
    ]
    rules    = updates.get("reminder_rules")
    children = [] if rules is None else db.get_collection_events(collection["id"], owner_id)
    db.update_event_collection(
        collection["id"],
        updates,
        owner_id,
        child_updates={
            child.id: (build_remind_times_from_rules(child.start_time, rules), rules or [])
            for child in children
        },
        expected_version = int(collection["version"]),
        new_nodes        = added,
    )
    return added
