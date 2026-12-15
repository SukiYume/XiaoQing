"""集合编辑的事务、版本校验、共享分类和撤销快照。"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from ..core.exceptions import ItemNotFoundException, ItemVersionConflictException
from ..models.item import EventItem
from ..utils.time_utils import utc_now_iso

if TYPE_CHECKING:
    from .db import Database


def collection_node(node: EventItem, collection: dict[str, Any], index: int) -> dict[str, Any]:
    """集合里第 ``index`` 个节点的存储字段：所有者、所属集合和角色跟着集合。

    多节点日程的节点标识是 ``m`` 加两位序号，重复日程沿用节点自带的日期标识。
    """
    multi_node = collection["kind"] == "multi_node"
    return {
        **node.to_dict(),
        "owner_id"             : collection["owner_id"],
        "event_collection_id"  : collection["id"],
        "event_collection_kind": collection["kind"],
        "event_role"           : "multi_node_child" if multi_node else "recurring_occurrence",
        "event_index"          : index,
        "event_node_key"       : f"m{index:02d}" if multi_node else node.event_node_key,
    }


def _update_collection_row(
    db: Database, cursor: sqlite3.Cursor, changes: dict[str, Any], collection_id: str, owner_id: str
) -> None:
    """把 ``changes`` 写进集合头（限定所有者），并把版本号加一。"""
    data        = db._prepare_event_collection_data(changes)
    assignments = ", ".join(f"{db._quote_col(key)} = ?" for key in data)
    cursor.execute(
        f"UPDATE event_collections SET {assignments}, version = version + 1 "
        "WHERE id = ? AND owner_id = ?",
        [*data.values(), collection_id, owner_id],
    )


def _collection_version(cursor: sqlite3.Cursor, collection_id: str) -> int:
    """读取集合当前的版本号。"""
    return int(
        cursor.execute(
            "SELECT version FROM event_collections WHERE id = ?", (collection_id,)
        ).fetchone()[0]
    )


def update_collection(
    db: Database,
    collection_id: str,
    owner_id: str,
    updates: dict[str, Any],
    *,
    child_updates: dict[str, tuple[list[str], list[dict[str, int]]]] | None = None,
    expected_version: int | None                                            = None,
    expected_child_versions: dict[str, int] | None                          = None,
    new_nodes: Sequence[EventItem]                                          = (),
) -> None:
    """在持有写锁时校验整个集合，并原子提交元信息和叶子更新。"""
    clean = {
        key: value for key, value in updates.items() if key in db._EVENT_COLLECTION_UPDATE_FIELDS
    }
    pending_children = child_updates or {}
    if not clean and not pending_children and not new_nodes:
        return
    changed_children: dict[str, dict[str, Any]] = {}
    now                                         = utc_now_iso()
    with db.transaction(immediate=True) as conn:
        cursor  = conn.cursor()
        current = db._row_to_event_collection(
            cursor.execute(
                "SELECT * FROM event_collections WHERE id = ? AND owner_id = ? AND deleted = 0",
                (collection_id, owner_id),
            ).fetchone()
        )
        if current is None:
            raise ItemNotFoundException(collection_id)
        before_version = int(current["version"])
        if expected_version is not None and before_version != expected_version:
            raise ItemVersionConflictException(collection_id)
        if new_nodes and current["kind"] != "multi_node":
            raise ValueError("追加节点需要多节点集合")
        child_rows = cursor.execute(
            "SELECT * FROM items WHERE event_collection_id = ? AND owner_id = ? AND deleted = 0",
            (collection_id, owner_id),
        ).fetchall()
        children = {str(row["id"]): db._row_to_item(row) for row in child_rows}
        if expected_child_versions is not None:
            if children.keys() != expected_child_versions.keys() or any(
                child.version != expected_child_versions[child_id]
                for child_id, child in children.items()
            ):
                raise ItemVersionConflictException(collection_id)
        missing = pending_children.keys() - children.keys()
        if missing:
            raise ItemNotFoundException(min(missing))
        # 节点创建时从集合抄来的字段跟着集合改：仍等于集合旧值的节点更新，单独改过的保持原样。
        # 多节点的标题是节点名、备注是节点自己的，只有重复日程的实例与集合共用这两项。
        inherited: tuple[str, ...] = ("location", "tags", "content")
        if current["kind"] == "recurring":
            inherited += ("title", "notes")
        for child_id, child in children.items():
            child_changes: dict[str, Any] = (
                {"category": clean["category"]} if "category" in clean else {}
            )
            child_values = child.to_dict()
            for key in inherited:
                empty: Any = [] if key == "tags" else ""
                if (
                    key in clean
                    and (child_values.get(key) or empty) == (current.get(key) or empty)
                    and (clean[key] or empty) != (child_values.get(key) or empty)
                ):
                    child_changes[key] = clean[key] or empty
            if child_id in pending_children:
                times, rules = pending_children[child_id]
                child_changes.update(remind_times=times, reminder_rules=rules)
            if not child_changes:
                continue
            changed_children[child_id] = {
                "old_values"    : {key: child_values.get(key) for key in child_changes},
                "before_version": child.version,
                "after_version" : child.version + 1,
            }
            db._write_item_changes(conn, child_id, owner_id, {**child_changes, "updated_at": now})
        if new_nodes:
            # 计入已删除节点的序号，追加时保留已有节点标识。
            next_index = int(
                cursor.execute(
                    "SELECT COALESCE(MAX(event_index), 0) FROM items WHERE event_collection_id = ?",
                    (collection_id,),
                ).fetchone()[0]
            )
            for index, node in enumerate(new_nodes, next_index + 1):
                db._insert_item(
                    conn,
                    {
                        **collection_node(node, current, index),
                        "category"  : clean.get("category", current["category"]),
                        "created_at": now,
                        "updated_at": now,
                    },
                )
                changed_children[node.id] = {"created": True, "after_version": node.version}
            bounds = cursor.execute(
                "SELECT MIN(start_time), MAX(COALESCE(end_time, start_time)) FROM items "
                "WHERE event_collection_id = ? AND owner_id = ? AND deleted = 0",
                (collection_id, owner_id),
            ).fetchone()
            clean.update(start_time=bounds[0], end_time=bounds[1])
        _update_collection_row(db, cursor, {**clean, "updated_at": now}, collection_id, owner_id)
        after_version = _collection_version(cursor, collection_id)
        db._log_operation_with_cursor(
            cursor,
            user_id   = owner_id,
            action    = "edit_event_collection",
            item_type = "event",
            item_id   = collection_id,
            details   = {
                "target_kind"   : "event_collection",
                "updates"       : clean,
                "old_values"    : {key: current.get(key) for key in clean},
                "before_version": before_version,
                "after_version" : after_version,
                "children"      : changed_children,
            },
        )


def restore_collection_edit(
    db: Database,
    owner_id: str,
    collection_id: str,
    details: dict[str, Any],
    log_id: int,
    source_action: str,
) -> dict[str, Any]:
    """校验集合及受影响叶子的版本后恢复同一事务中的编辑快照。"""
    snapshots = details.get("children") or {}
    now       = utc_now_iso()
    with db.transaction(immediate=True) as conn:
        cursor = conn.cursor()
        row    = cursor.execute(
            "SELECT version FROM event_collections WHERE id = ? AND owner_id = ? AND deleted = 0",
            (collection_id, owner_id),
        ).fetchone()
        if row is None:
            return {"status": "error", "message": "该集合已不存在"}
        if int(row["version"]) != details.get("after_version"):
            return {"status": "error", "message": "集合已有后续修改，请先处理最新操作"}
        for child_id, snapshot in snapshots.items():
            child = cursor.execute(
                "SELECT version FROM items WHERE id = ? AND owner_id = ? AND deleted = 0",
                (child_id, owner_id),
            ).fetchone()
            if child is None or int(child["version"]) != snapshot["after_version"]:
                return {"status": "error", "message": "集合节点已有后续修改，请先处理最新操作"}
        for child_id, snapshot in snapshots.items():
            if snapshot.get("created"):
                db._soft_delete_items(cursor, [child_id], now)
                continue
            db._write_item_changes(
                conn, child_id, owner_id, {**snapshot["old_values"], "updated_at": now}
            )
        _update_collection_row(
            db,
            cursor,
            {**details.get("old_values", {}), "updated_at": now},
            collection_id,
            owner_id,
        )
        # 节点写入经触发器也会推高集合版本，恢复后的版本要重新读取。
        db._rebase_previous_edit(
            cursor,
            owner_id,
            collection_id,
            log_id,
            details,
            _collection_version(cursor, collection_id),
        )
        db._mark_operation_logs_undone(
            cursor,
            owner_id          = owner_id,
            log_ids           = [log_id],
            source_action     = source_action,
            item_type         = "event",
            item_id           = collection_id,
            restored_item_ids = list(snapshots),
        )
    return {
        "status"        : "success",
        "item_id"       : collection_id,
        "action"        : source_action,
        "affected"      : 1 + len(snapshots),
        "instance_count": len(snapshots),
    }
