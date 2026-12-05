"""Pendo Web 全文搜索的筛选、分页、集合补全与数据库。"""

from datetime import timedelta
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from plugins.pendo.services.db import Database
from plugins.pendo.utils.time_utils import now_in_timezone
from plugins.pendo.web.api import search as search_api
from tests.helpers.assertions import assert_http_error as _assert_http_error


def test_search_presets_apply_dates_and_status_without_keyword_matches(db: Database) -> None:
    owner = "preset-owner"
    today = now_in_timezone(owner, db).date()
    yesterday = (today - timedelta(days=1)).isoformat()
    tomorrow = (today + timedelta(days=1)).isoformat()
    for identifier, status, plan_date in [
        ("late", "open", yesterday),
        ("done", "done", yesterday),
        ("future", "open", tomorrow),
    ]:
        db.insert_item(
            {
                "id"       : identifier,
                "owner_id" : owner,
                "type"     : "task",
                "title"    : "处理收据",
                "status"   : status,
                "plan_date": plan_date,
            }
        )
    for identifier, day in [
        ("recent", yesterday),
        ("old", (today - timedelta(days=8)).isoformat()),
        ("tomorrow", tomorrow),
    ]:
        db.insert_item(
            {
                "id"        : identifier,
                "owner_id"  : owner,
                "type"      : "diary",
                "content"   : "散步记录",
                "diary_date": day,
            }
        )
    db.insert_item(
        {"type": "task", "owner_id": "other", "plan_date": yesterday, "title": "其他用户"}
    )
    app = FastAPI()
    app.include_router(search_api.router)
    app.dependency_overrides[search_api.get_current_user] = lambda: owner
    app.dependency_overrides[search_api.get_db]           = lambda: db
    with TestClient(app) as client:
        late = client.get("/search", params={"preset": "overdue"}).json()["data"]
        assert [row["id"] for row in late["items"]] == ["late"]
        recent = client.get("/search", params={"preset": "recent_diary"}).json()["data"]
        assert [row["id"] for row in recent["items"]] == ["recent"]
        assert (
            client.get("/search", params={"preset": "overdue", "type": "note"}).status_code == 422
        )
        assert (
            client.get("/search", params={"preset": "overdue", "q": "收据"}).json()["data"]["total"]
            == 1
        )


def test_search_http_endpoint_preserves_type_alias_and_query_bounds(db: Database) -> None:
    """HTTP 层继续接收 ``type`` 参数，并让声明式分页约束在路由前生效。"""

    owner_id = "owner-search-http"
    db.insert_item(
        {
            "id"       : "search-http-task",
            "owner_id" : owner_id,
            "type"     : "task",
            "title"    : "HTTP 搜索待办",
            "plan_date": "2030-01-01",
        }
    )
    app = FastAPI()
    app.include_router(search_api.router)
    app.dependency_overrides[search_api.get_current_user] = lambda: owner_id
    app.dependency_overrides[search_api.get_db]           = lambda: db

    with TestClient(app) as client:
        response = client.get(
            "/search",
            params={"q": "HTTP 搜索", "type": "task", "page_size": 1},
        )
        invalid_page = client.get("/search", params={"q": "HTTP", "page": 0})

    assert response.status_code == 200
    assert response.json()["data"]["items"][0]["id"] == "search-http-task"
    assert invalid_page.status_code == 422


@pytest.mark.parametrize(
    "kwargs",
    (
        {"item_type": "unknown"},
        {"status": "unknown"},
        {"transaction_type": "refund"},
        {"category": "普通", "ledger_category": "账目"},
        {"item_type": "note", "ledger_category": "账目"},
        {"item_type": "event", "status": "open"},
        {"status": "open", "account_name": "现金"},
    ),
)
def test_invalid_search_filter_combinations_return_422(
    db: Database,
    kwargs: dict[str, str],
) -> None:
    """未知枚举和跨类型组合不能静默返回空搜索结果。"""

    _assert_http_error(
        422,
        lambda: search_api.search_items(q="关键词", owner_id="owner-search-error", db=db, **kwargs),
    )


def test_search_route_pages_results_and_preserves_total(db: Database) -> None:
    """当前页和完整总数应分离。"""

    owner_id = "owner-search-pages"
    for index in range(3):
        db.insert_item(
            {
                "id"      : f"search-page-{index}",
                "owner_id": owner_id,
                "type"    : "note",
                "title"   : f"共同关键词 {index}",
                "content" : "分页验证",
            }
        )

    response = search_api.search_items(
        q         = "共同关键词",
        page      = 2,
        page_size = 1,
        owner_id  = owner_id,
        db        = db,
    )
    data = cast(dict[str, Any], response["data"])

    assert data["total"] == 3
    assert data["page"] == 2
    assert data["page_size"] == 1
    assert len(cast(list[dict[str, Any]], data["items"])) == 1

    pages = [
        search_api.search_items(q="共同关键词", page=page, page_size=1, owner_id=owner_id, db=db)[
            "data"
        ]["items"]
        for page in (1, 2, 3)
    ]
    assert {page[0]["id"] for page in pages} == {f"search-page-{i}" for i in range(3)}


def test_event_collection_category_search_trims_legacy_values_and_keeps_total_aligned(
    db: Database,
) -> None:
    """旧集合分类的首尾空格不能造成搜索总数有值但当前页为空。"""

    owner_id      = "owner-search-legacy-category"
    collection_id = db.create_event_collection(
        {
            "id"      : "legacy-category-collection",
            "owner_id": owner_id,
            "kind"    : "multi_node",
            "title"   : "旧分类会议",
            "category": "学术",
        }
    )
    db.insert_item(
        {
            "id"                   : "legacy-category-event",
            "owner_id"             : owner_id,
            "type"                 : "event",
            "title"                : "子节点标题",
            "category"             : "其他",
            "start_time"           : "2030-10-01T09:00:00",
            "event_collection_id"  : collection_id,
            "event_collection_kind": "multi_node",
            "event_role"           : "multi_node_child",
        }
    )
    with db.get_connection():
        db.get_connection().execute(
            "UPDATE event_collections SET category = ' 学术 ' WHERE id = ?",
            (collection_id,),
        )

    response = search_api.search_items(
        q         = "旧分类会议",
        item_type = "event",
        category  = " 学术 ",
        owner_id  = owner_id,
        db        = db,
    )
    data = cast(dict[str, Any], response["data"])
    rows = cast(list[dict[str, Any]], data["items"])

    assert data["total"] == 1
    assert [row["id"] for row in rows] == ["legacy-category-event"]


def test_database_search_preserves_fts_rank_before_newer_like_only_rows(db: Database) -> None:
    """FTS 相关性结果应排在 LIKE 补充结果前，并保持去重。"""
    owner_id = "u-search-order"
    db.insert_item(
        {
            "id"        : "fts-first",
            "owner_id"  : owner_id,
            "type"      : "note",
            "title"     : "alpha 相关结果",
            "created_at": "2030-01-01T08:00:00",
            "updated_at": "2030-01-01T08:00:00",
        }
    )
    db.insert_item(
        {
            "id"        : "like-newer",
            "owner_id"  : owner_id,
            "type"      : "note",
            "title"     : "alphabet 新结果",
            "created_at": "2040-01-01T08:00:00",
            "updated_at": "2040-01-01T08:00:00",
        }
    )
    # “alphabet” 只能被 LIKE 补充命中，FTS 词项匹配不到。
    results, total = db.search_items_page(
        owner_id,
        "alpha",
        filters = {"type": "note"},
        limit   = 10,
    )

    assert total == 2
    assert [item.id for item in results] == ["fts-first", "like-newer"]


def test_database_search_items_supports_ledger_category_filter(db: Database) -> None:
    """账目搜索应支持专属分类，并把转账两侧账户都纳入账户筛选。"""

    owner_id = "u-search-ledger"
    db.insert_item(
        {
            "id"              : "ld1",
            "owner_id"        : owner_id,
            "type"            : "ledger",
            "title"           : "餐饮消费",
            "amount"          : 20,
            "transaction_type": "expense",
            "ledger_category" : "餐饮",
            "ledger_date"     : "2026-03-28",
        }
    )
    db.insert_item(
        {
            "id"              : "ld2",
            "owner_id"        : owner_id,
            "type"            : "ledger",
            "title"           : "交通消费",
            "amount"          : 8,
            "transaction_type": "expense",
            "ledger_category" : "交通",
            "ledger_date"     : "2026-03-28",
        }
    )
    db.insert_item(
        {
            "id"                  : "ld3",
            "owner_id"            : owner_id,
            "type"                : "ledger",
            "title"               : "信用卡还款",
            "amount_cents"        : 100000,
            "transaction_type"    : "transfer",
            "ledger_category"     : "转账",
            "ledger_date"         : "2026-03-28",
            "account_name"        : "微信",
            "counter_account_name": "招行信用卡",
        }
    )

    results, result_total = db.search_items_page(
        owner_id,
        "消费",
        filters = {"type": "ledger", "ledger_category": "餐饮"},
        limit   = 10,
    )
    transfer_results, transfer_total = db.search_items_page(
        owner_id,
        "还款",
        filters = {"type": "ledger", "account_name": "招行信用卡"},
        limit   = 10,
    )
    route_response = search_api.search_items(
        q               = "消费",
        item_type       = "ledger",
        ledger_category = " 餐饮 ",
        owner_id        = owner_id,
        db              = db,
    )
    route_data = cast(dict[str, Any], route_response["data"])

    assert result_total == 1
    assert transfer_total == 1
    assert [item.id for item in results] == ["ld1"]
    assert [item.id for item in transfer_results] == ["ld3"]
    assert [item["id"] for item in cast(list[dict[str, Any]], route_data["items"])] == ["ld1"]


def test_database_search_items_matches_event_collection_text(db: Database) -> None:
    """集合标题命中时应返回其有效日程叶子。"""

    owner_id = "u-search-event-collection"
    db.create_event_collection(
        {
            "id"        : "col-frb",
            "owner_id"  : owner_id,
            "kind"      : "multi_node",
            "title"     : "FRB2026会议",
            "category"  : "学术",
            "notes"     : "整体会议信息",
            "start_time": "2026-03-05T09:00:00",
            "end_time"  : "2026-04-01T10:00:00",
        }
    )
    db.insert_item(
        {
            "id"                   : "col-frb_m01",
            "owner_id"             : owner_id,
            "type"                 : "event",
            "title"                : "摘要截止",
            "category"             : "学术",
            "start_time"           : "2026-03-05T09:00:00",
            "event_role"           : "multi_node_child",
            "event_collection_id"  : "col-frb",
            "event_collection_kind": "multi_node",
            "event_index"          : 1,
            "event_node_key"       : "m01",
        }
    )

    results, total = db.search_items_page(
        owner_id,
        "FRB2026",
        filters = {"type": "event"},
        limit   = 10,
    )

    assert total == 1
    assert [item.id for item in results] == ["col-frb_m01"]


def test_collection_search_filters_before_pagination(db):
    db.create_event_collection(
        {"owner_id": "u", "kind": "multi_node", "title": "needle"},
        children=[
            ("child", {"title": "leaf", "start_time": "2030-01-01T10:00:00+00:00", "tags": ["x"]})
        ],
    )
    for filters in [
        {
            "type"      : "event",
            "date_field": "start_time",
            "start_date": "2031-01-01",
            "end_date"  : "2031-02-01",
        },
        {"type": "event", "tags": "absent"},
    ]:
        items, total = db.search_items_page("u", "needle", filters=filters)
        assert items == [] and total == 0
