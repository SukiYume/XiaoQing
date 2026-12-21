"""Pendo 通用条目路由的过滤、规范化、并发和日程图。"""

from __future__ import annotations

import json
from typing import Any, cast

import pytest

from plugins.pendo.models.item import EventItem
from plugins.pendo.services.db import Database
from plugins.pendo.utils.time_utils import TimezoneHelper, normalize_item_datetimes_for_storage
from plugins.pendo.utils.validators import normalize_item_fields
from plugins.pendo.web.api import items as items_api
from tests.helpers.app_test_support import log_in
from tests.helpers.assertions import assert_http_error as _assert_http_error
from tests.helpers.pendo_test_support import insert_collection, insert_record


def _normalized_item(
    db: Database, owner_id: str, item_type: str, **overrides: Any
) -> dict[str, Any]:
    """构造经过生产规范化器校验的最小条目；不带偏移的时间按用户时区读。"""

    payload: dict[str, Any] = {
        "owner_id"  : owner_id,
        "type"      : item_type,
        "title"     : f"{item_type} 条目",
        "created_at": "2030-01-01T08:00:00",
        "updated_at": "2030-01-01T08:00:00",
    }
    payload.update(
        {
            "event" : {"start_time": "2030-01-01T09:00:00"},
            "task"  : {"plan_date": "2030-01-01"},
            "note"  : {},
            "diary" : {"content": "日记正文", "diary_date": "2030-01-01"},
            "ledger": {"amount": 1, "ledger_date": "2030-01-01"},
        }[item_type]
    )
    payload.update(overrides)
    zone = TimezoneHelper.get_user_timezone(owner_id, db)
    return normalize_item_fields(normalize_item_datetimes_for_storage(payload, item_type, zone))


def _insert_item(
    db: Database, owner_id: str, item_id: str, item_type: str, **overrides: Any
) -> str:
    """按固定 ID 写入一个有效条目。"""

    return insert_record(
        db, {**_normalized_item(db, owner_id, item_type, **overrides), "id": item_id}
    )


def test_categories_list_each_value_once(db):
    """分类按类型取对应的列去重。"""

    owner_id = "owner-facets"
    _insert_item(db, owner_id, "note-a", "note", category="工作")
    _insert_item(db, owner_id, "note-b", "note", category="工作")
    _insert_item(db, owner_id, "ledger-a", "ledger", ledger_category="餐饮")
    _insert_item(
        db, owner_id, "ledger-b", "ledger", transaction_type="income", ledger_category="工资"
    )
    _insert_item(db, owner_id, "ledger-c", "ledger", ledger_category="餐饮")

    def values(**query):
        return items_api.list_categories(**query, owner_id=owner_id, db=db)["data"]["categories"]

    assert values(type="note") == ["工作"]
    assert set(values(type="ledger")) == {"餐饮", "工资"}
    assert set(values()) == {"工作", "未分类"}


@pytest.mark.parametrize(
    ("keyword", "expected_id"), (("%", "percent"), ("_", "underscore"), ("\\", "backslash"))
)
def test_literal_keyword_filter_and_total_share_exact_semantics(db, keyword: str, expected_id: str):
    """LIKE 特殊字符按字面量搜索，分页数据与总数必须一致。"""

    owner_id = f"owner-keyword-{expected_id}"
    _insert_item(db, owner_id, "percent", "note", title="包含百分号 %")
    _insert_item(db, owner_id, "underscore", "note", title="包含下划线 _")
    _insert_item(db, owner_id, "backslash", "note", title="包含反斜杠 \\")
    _insert_item(db, owner_id, "plain", "note", title="普通文本")

    response = items_api.list_items(
        type="note", keyword=keyword, page=1, page_size=1, owner_id=owner_id, db=db
    )
    data = response["data"]
    rows = data["items"]

    assert data["total"] == 1
    assert [row["id"] for row in rows] == [expected_id]


def test_tag_filter_escapes_wildcards_in_rows_and_total(db):
    """标签筛选也必须对 JSON 元素中的通配符做字面量匹配。"""

    owner_id = "owner-tag-wildcard"
    literal_id = _insert_item(db, owner_id, "literal-tag", "note", tags=["literal"])
    _insert_item(db, owner_id, "similar-tag", "note", tags=["axb"])
    with db.get_connection():
        db.get_connection().execute(
            "UPDATE items SET tags = ? WHERE id = ?", ('["a%b"]', literal_id)
        )

    response = items_api.list_items(type="note", tags="a%b", page_size=1, owner_id=owner_id, db=db)
    data = response["data"]
    rows = data["items"]

    assert data["total"] == 1
    assert [row["id"] for row in rows] == ["literal-tag"]


def test_amount_filters_use_integer_cents_for_list_total_and_aggregate(db):
    """半分边界统一为整数分，列表、总数和汇总不得漂移。"""

    owner_id = "owner-cent-filters"
    _insert_item(db, owner_id, "one-cent", "ledger", amount=0.01, transaction_type="expense")
    _insert_item(db, owner_id, "one-twenty-three", "ledger", amount=1.23, transaction_type="income")
    _insert_item(db, owner_id, "two-fifty", "ledger", amount=2.5, transaction_type="expense")

    listed = items_api.list_items(
        amount_min=0.005, amount_max=1.234, page_size=1, owner_id=owner_id, db=db
    )
    listed_data = listed["data"]
    summary     = items_api.aggregate_items(
        amount_min=0.005, amount_max=1.234, owner_id=owner_id, db=db
    )

    assert listed_data["total"] == 2
    assert summary["data"] == {"income": 1.23, "expense": 0.01, "count": 2, "balance": 1.22}


def test_aggregate_applies_category_and_counts_every_transaction_type(db):
    """分类筛选与完整收支汇总都包含笔数。"""

    owner_id = "owner-aggregate"
    for item_id, fields in {
        "food" : {"amount": 10, "ledger_category": "餐饮"},
        "other": {"amount": 30, "ledger_category": "其他"},
        "pay"  : {"amount": 5, "transaction_type": "income", "ledger_category": "工资"},
    }.items():
        _insert_item(db, owner_id, item_id, "ledger", **fields)

    food = items_api.aggregate_items(category=" 餐饮 ", owner_id=owner_id, db=db)
    assert food["data"] == {"income": 0, "expense": 10, "count": 1, "balance": -10}
    assert items_api.aggregate_items(owner_id=owner_id, db=db)["data"] == {
        "income" : 5,
        "expense": 40.0,
        "count"  : 3,
        "balance": -35.0,
    }


@pytest.mark.parametrize(
    "kwargs",
    (
        {"amount_min": float("nan")},
        {"amount_max": float("inf")},
        {"amount_min": 2, "amount_max": 1},
    ),
)
def test_invalid_amount_ranges_return_422(db, kwargs: dict[str, float]):
    """非有限数值和反向区间不能下沉到 SQLite。"""

    _assert_http_error(
        422, lambda: items_api.list_items(owner_id="owner-invalid-amount", db=db, **kwargs)
    )


def test_date_only_event_range_expands_to_the_whole_day(db):
    """日期形式的 datetime 边界应覆盖当天末秒，日期列本身保持原值。"""

    owner_id = "owner-date-boundary"
    _insert_item(db, owner_id, "last-second", "event", start_time="2030-05-01T23:59:59")
    _insert_item(db, owner_id, "next-day", "event", start_time="2030-05-02T00:00:00")

    response = items_api.list_items(
        type="event", start_date="2030-05-01", end_date="2030-05-01", owner_id=owner_id, db=db
    )
    data = response["data"]
    rows = data["items"]

    assert data["total"] == 1
    assert [row["id"] for row in rows] == ["last-second"]


def test_web_times_are_read_and_written_in_the_user_timezone(db):
    """网页发来的墙钟按用户时区读，返回的时间带用户时区的偏移；筛选和排序按真实时刻和用户的日界。"""

    owner_id = "owner-mixed-timestamp-list"
    db.update_user_settings(owner_id, {"timezone": "Asia/Shanghai"})
    _insert_item(db, owner_id, "later-instant", "event", start_time="2030-05-01T23:00:00+00:00")
    created = items_api.create_item(
        items_api.ItemCreate(type="event", title="早上", start_time="2030-05-02T01:00"),
        owner_id = owner_id,
        db       = db,
    )
    earlier = str(created["data"]["id"])

    def day(date: str) -> list[tuple[str, str]]:
        response = items_api.list_items(
            type       = "event",
            start_date = date,
            end_date   = date,
            sort       = "start_time",
            order      = "asc",
            owner_id   = owner_id,
            db         = db,
        )
        rows = cast(list[dict[str, Any]], response["data"]["items"])
        return [(row["id"], row["start_time"]) for row in rows]

    assert db.get_item(earlier, owner_id).start_time == "2030-05-01T17:00:00+00:00"
    assert day("2030-05-02") == [
        (earlier, "2030-05-02T01:00:00+08:00"),
        ("later-instant", "2030-05-02T07:00:00+08:00"),
    ]

    # 换到洛杉矶：同样的时刻落在洛杉矶的 5 月 1 日，并带洛杉矶的偏移返回
    db.update_user_settings(owner_id, {"timezone": "America/Los_Angeles"})
    assert day("2030-05-02") == []
    assert day("2030-05-01") == [
        (earlier, "2030-05-01T10:00:00-07:00"),
        ("later-instant", "2030-05-01T16:00:00-07:00"),
    ]

    # 一端带偏移、一端只写日期：带偏移的是那个真实时刻，日期取用户时区这一天的末秒
    mixed = items_api.list_items(
        type       = "event",
        start_date = "2030-05-02T04:00:00+08:00",
        end_date   = "2030-05-01",
        owner_id   = owner_id,
        db         = db,
    )
    assert [row["id"] for row in mixed["data"]["items"]] == ["later-instant"]


@pytest.mark.parametrize(
    "payload",
    (
        {"type": "note", "title": "笔记", "amount": 12},
        {"type": "ledger", "title": "账目", "amount": 12, "start_time": "2030-01-01T09:00:00"},
        {"type": "task", "title": "待办", "ledger_category": "餐饮"},
    ),
)
def test_create_rejects_cross_type_fields_without_writing(db, payload: dict[str, Any]):
    """统一创建模型虽接收五类字段，规范化器必须拒绝跨类型混入。"""

    owner_id = "owner-cross-type-create"
    error    = _assert_http_error(
        422,
        lambda: items_api.create_item(items_api.ItemCreate(**payload), owner_id=owner_id, db=db),
    )

    assert "Unsupported" in str(error.detail)
    assert db.count_items(owner_id) == 0
    assert db.get_connection().execute("SELECT COUNT(*) FROM operation_logs").fetchone()[0] == 0


def test_ledger_http_rejects_unknown_fields_and_filters(client, web, db):
    owner   = "ledger-http"
    headers = log_in(client, web, owner)
    payload = {"type": "ledger", "title": "午饭", "amount_cents": 1234}
    created = client.post("/api/items", json=payload, headers=headers)
    assert created.status_code == 201
    item_id = created.json()["data"]["id"]
    path    = f"/api/items/{item_id}"
    item    = client.get(path).json()["data"]
    assert item == {
        **payload,
        "id"              : item_id,
        "transaction_type": "expense",
        "ledger_category" : "其他",
        "amount"          : 12.34,
        "ledger_date"     : item["ledger_date"],
        "created_at"      : item["created_at"],
        "updated_at"      : item["updated_at"],
        "version"         : 0,
    }
    for invalid in [
        {"currency": "CNY"},
        {"merchant": "店铺"},
        {"remark": ""},
        {"content": "附注"},
        {"transaction_type": "transfer"},
        {"transaction_type": None},
    ]:
        assert (
            client.post("/api/items", json={**payload, **invalid}, headers=headers).status_code
            == 422
        )
        assert client.put(path, json={"amount": 22, **invalid}, headers=headers).status_code == 422
    assert client.get(path).json()["data"] == item and db.count_items(owner) == 1
    for route, params in [
        ("items", {"type": "ledger", "currency": "CNY"}),
        ("items/aggregate", {"merchant": "店铺"}),
        ("items/date-bounds", {"type": "ledger", "currency": "CNY"}),
        ("search", {"q": "午饭", "merchant": "店铺"}),
        ("stats/overview", {"range": "all", "currency": "CNY"}),
        ("stats/ledger/insights", {"currency": "CNY"}),
        ("stats/ledger/insights", {"transaction_type": "transfer"}),
        ("widget/summary", {"section": "ledger", "currency": "CNY"}),
    ]:
        assert client.get(f"/api/{route}", params=params).status_code == 422, route
    dashboard = client.get("/api/dashboard").json()["data"]
    assert dashboard["recent_ledger"] == [
        {
            "title"           : "午饭",
            "transaction_type": "expense",
            "amount_cents"    : 1234,
            "amount"          : 12.34,
            "ledger_category" : "其他",
            "ledger_date"     : item["ledger_date"],
        }
    ]
    assert dashboard["ledger_summary"] == {
        "count"  : 1,
        "expense": 12.34,
        "income" : 0,
        "balance": -12.34,
    }


def test_browser_edits_all_five_item_types_and_rejects_stale_or_foreign_edits(client, web, db):
    owner   = "browser-editor"
    headers = log_in(client, web, owner)
    changes = [
        ("event", {"start_time": "2030-06-01T09:00:00"}, {"title": "会议改期"}),
        ("task", {"plan_date": "2030-06-01"}, {"priority": 4}),
        ("note", {}, {"content": "新版笔记"}),
        ("diary", {"content": "晨记", "diary_date": "2030-06-01"}, {"content": "晚记"}),
        ("ledger", {"amount": 18.5}, {"amount": 25.6}),
    ]
    ids = []
    for kind, fields, edit in changes:
        created = client.post(
            "/api/items", json={"type": kind, "title": "初稿", **fields}, headers=headers
        )
        assert created.status_code == 201, created.text
        item_id = created.json()["data"]["id"]
        ids.append(item_id)
        url      = f"/api/items/{item_id}"
        original = client.get(url).json()["data"]
        body     = {"version": original["version"], **edit}
        assert client.put(url, json=body).status_code == 403
        updated = client.put(url, json=body, headers=headers)
        assert updated.status_code == 200, updated.text
        saved = client.get(url).json()["data"]
        assert saved["version"] == original["version"] + 1
        assert all(saved[key] == value for key, value in edit.items())
        assert client.put(url, json=body, headers=headers).status_code == 409

    other_headers = log_in(client, web, "other-editor")
    for item_id in ids:
        url = f"/api/items/{item_id}"
        assert client.get(url).status_code == 404
        assert client.put(url, json={"title": "越权"}, headers=other_headers).status_code == 404
        assert client.delete(url, headers=other_headers).status_code == 404
        assert db.get_item(item_id, owner_id=owner) is not None


def test_create_preserves_explicit_diary_time_and_resolves_note_references(db):
    """显式日记时间不能被覆盖，笔记引用必须在创建时生成所有者范围快照。"""

    owner_id = "owner-create-specials"
    target_id = _insert_item(db, owner_id, "reference-target", "task", title="被引用待办")

    diary_response = items_api.create_item(
        items_api.ItemCreate(
            type       = "diary",
            content    = "带明确记录时间",
            diary_date = "2030-08-01",
            entry_time = "2030-08-01T13:30:00+00:00",
        ),
        owner_id = owner_id,
        db       = db,
    )
    note_response = items_api.create_item(
        items_api.ItemCreate(type="note", title="引用笔记", related_items=[target_id]),
        owner_id = owner_id,
        db       = db,
    )

    diary_id = str(diary_response["data"]["id"])
    note_id  = str(note_response["data"]["id"])
    diary = db.get_item(diary_id, owner_id=owner_id)
    note = db.get_item(note_id, owner_id=owner_id)
    assert diary is not None and diary.entry_time == "2030-08-01T13:30:00+00:00"
    assert diary.title == "2030-08-01 21:30 日记"
    assert note is not None and note.related_items == [target_id]
    assert note.references == [
        {"kind": "item", "id": target_id, "type": "task", "title": "被引用待办"}
    ]


def test_update_rejects_empty_version_only_cross_type_and_stale_requests(db):
    """无业务字段、跨类型字段和陈旧版本都不得产生写入或审计。"""

    owner_id = "owner-update-guards"
    _insert_item(db, owner_id, "guarded-note", "note", title="原始标题")

    _assert_http_error(
        422,
        lambda: items_api.update_item(
            "guarded-note", items_api.ItemUpdate(), owner_id=owner_id, db=db
        ),
    )
    _assert_http_error(
        422,
        lambda: items_api.update_item(
            "guarded-note", items_api.ItemUpdate(version=0), owner_id=owner_id, db=db
        ),
    )
    _assert_http_error(
        422,
        lambda: items_api.update_item(
            "guarded-note", items_api.ItemUpdate(amount=12), owner_id=owner_id, db=db
        ),
    )
    _assert_http_error(
        409,
        lambda: items_api.update_item(
            "guarded-note",
            items_api.ItemUpdate(title="新标题", version=99),
            owner_id = owner_id,
            db       = db,
        ),
    )

    stored = db.get_item("guarded-note", owner_id=owner_id)
    assert stored is not None and stored.version == 0 and stored.title == "原始标题"
    assert db.get_connection().execute("SELECT COUNT(*) FROM operation_logs").fetchone()[0] == 0


def test_same_value_update_is_a_noop_without_version_or_audit_change(db):
    """规范化后无变化的请求应返回当前版本，不能伪造一次更新。"""

    owner_id = "owner-update-noop"
    _insert_item(db, owner_id, "same-note", "note", title="相同标题")

    response = items_api.update_item(
        "same-note", items_api.ItemUpdate(title="相同标题", version=0), owner_id=owner_id, db=db
    )

    assert response["message"] == "无变化"
    assert response["data"]["version"] == 0
    stored = db.get_item("same-note", owner_id=owner_id)
    assert stored is not None and stored.version == 0
    assert db.get_connection().execute("SELECT COUNT(*) FROM operation_logs").fetchone()[0] == 0


def test_ledger_update_accepts_canonical_cents_and_rejects_blank_titles(db):
    """同时提供金额镜像时以整数分为准，规范化错误统一转换为 422；只有空白的标题也算空。"""

    owner_id = "owner-update-normalization"
    _insert_item(db, owner_id, "cent-ledger", "ledger", amount=1)
    _insert_item(db, owner_id, "invalid-title-note", "note", title="有效标题")
    _insert_item(db, owner_id, "blank-title-task", "task", title="有效待办")

    response = items_api.update_item(
        "cent-ledger", items_api.ItemUpdate(amount=2, amount_cents=345), owner_id=owner_id, db=db
    )
    assert response["message"] == "更新成功"
    ledger = db.get_item("cent-ledger", owner_id=owner_id)
    assert ledger is not None
    assert ledger.amount_cents == 345
    assert ledger.amount == 3.45

    _assert_http_error(
        422,
        lambda: items_api.update_item(
            "invalid-title-note", items_api.ItemUpdate(title=""), owner_id=owner_id, db=db
        ),
    )
    _assert_http_error(
        422,
        lambda: items_api.update_item(
            "blank-title-task", items_api.ItemUpdate(title="   "), owner_id=owner_id, db=db
        ),
    )
    _assert_http_error(
        422,
        lambda: items_api.create_item(
            items_api.ItemCreate(type="task", title=" \t "), owner_id=owner_id, db=db
        ),
    )
    assert db.get_item("blank-title-task", owner_id=owner_id).title == "有效待办"


def test_minimal_event_update_writes_only_the_requested_field(db):
    """修改标题不能顺带重写备注、时间或提醒等未请求字段。"""

    owner_id = "owner-minimal-update"
    _insert_item(
        db,
        owner_id,
        "minimal-event",
        "event",
        title          = "旧标题",
        notes          = "必须保留",
        reminder_rules = [{"offset_seconds": 600}],
    )

    response = items_api.update_item(
        "minimal-event", items_api.ItemUpdate(title="新标题"), owner_id=owner_id, db=db
    )

    assert response["message"] == "更新成功"
    # 审计行里记录的就是实际写入的字段。
    audit_row = (
        db.get_connection()
        .execute(
            "SELECT details FROM operation_logs WHERE user_id = ? AND action = 'edit_event'",
            (owner_id,),
        )
        .fetchone()
    )
    assert audit_row is not None
    assert json.loads(audit_row["details"])["updates"] == {"title": "新标题"}
    stored = db.get_item("minimal-event", owner_id=owner_id)
    assert stored is not None and stored.title == "新标题" and stored.notes == "必须保留"


def test_explicit_null_clears_event_reminders(db):
    """显式 null 与未提供字段语义不同：前者必须清空两种提醒表示。"""

    owner_id = "owner-clear-reminders"
    _insert_item(db, owner_id, "clear-event", "event", reminder_rules=[{"offset_seconds": 900}])

    response = items_api.update_item(
        "clear-event", items_api.ItemUpdate(reminder_rules=None), owner_id=owner_id, db=db
    )

    assert response["message"] == "更新成功"
    stored = db.get_item("clear-event", owner_id=owner_id)
    assert stored is not None
    assert stored.reminder_rules == []
    assert stored.remind_times == []


def test_generic_event_delete_removes_empty_multi_node_collection(db):
    """通用删除入口也必须维护多节点日程图，不能留下空集合头。"""

    owner_id      = "owner-generic-event-delete"
    collection_id = insert_collection(
        db,
        owner_id,
        "multi_node",
        "两节点集合",
        [
            EventItem(id="event-leaf-a", title="第一节点", start_time="2030-07-01T01:00:00+00:00"),
            EventItem(id="event-leaf-b", title="第二节点", start_time="2030-07-02T01:00:00+00:00"),
        ],
        id="generic-collection",
    )

    first = items_api.delete_item("event-leaf-a", owner_id=owner_id, db=db)
    assert first["message"] == "已删除"
    assert db.get_event_collection(collection_id, owner_id) is not None

    second = items_api.delete_item("event-leaf-b", owner_id=owner_id, db=db)
    assert second["message"] == "已删除"
    assert db.get_event_collection(collection_id, owner_id) is None
    deleted = (
        db.get_connection()
        .execute("SELECT deleted FROM event_collections WHERE id = ?", (collection_id,))
        .fetchone()
    )
    assert deleted is not None and deleted["deleted"] == 1
