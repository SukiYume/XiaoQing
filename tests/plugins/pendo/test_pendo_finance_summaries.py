"""账本周报、月报和收支汇总。"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest

from core.sdk.address import owner_scope
from plugins.pendo.services.exporter import ExporterService
from plugins.pendo.web.api.items import aggregate_items, list_items
from tests.helpers.pendo_test_support import (
    freeze_pendo_reminder_clock,
    insert_item,
    pendo_service_context,
    read_scheduled_delivery,
    settle_pendo_deliveries,
)


class TestPendoFinanceSummaries:
    @pytest.mark.parametrize(
        ("sender_name", "now_utc", "task_name", "marker_name", "dates", "period_args"),
        [
            pytest.param(
                "scheduled_weekly_finance_summary",
                (2030, 1, 6, 13, 0),
                "weekly_finance_summary",
                "last_weekly_finance_summary_date",
                ("2029-12-31", "2030-01-06", "2029-12-30", "2030-01-07"),
                ("2030-W01", "2030-01-06", "12/31 - 01/06", "📆 本周财务总结"),
                id="weekly-sunday-evening",
            ),
            pytest.param(
                "scheduled_month_end_finance_summary",
                (2030, 3, 31, 13, 0),
                "month_end_finance_summary",
                "last_month_end_finance_summary_date",
                ("2030-03-01", "2030-03-31", "2030-02-28", "2030-04-01"),
                ("2030-03", "2030-03-31", "2030/03/01 - 2030/03/31", "🧾 月底财务总结"),
                id="month-end-evening",
            ),
        ],
    )
    def test_finance_summary_sends_at_period_end_evening(
        self,
        db,
        tmp_path,
        monkeypatch,
        sender_name,
        now_utc,
        task_name,
        marker_name,
        dates,
        period_args,
    ):
        from plugins.pendo import main as pendo_main

        period_key, period_end, period_label, period_title = period_args
        titles = ("区间首日支出", "区间末日支出", "区间前一天支出", "区间后一天支出")
        for index, (title, ledger_date) in enumerate(zip(titles, dates, strict=True)):
            insert_item(
                db,
                "qq:1001",
                "ledger",
                title,
                id               = f"summary-item-{index}",
                amount_cents     = 1234 + index,
                transaction_type = "expense",
                ledger_category  = "餐饮",
                ledger_date      = ledger_date,
            )
        db.update_user_settings("qq:1001", {"timezone": "Asia/Shanghai"})

        freeze_pendo_reminder_clock(monkeypatch, datetime(*now_utc, tzinfo=UTC))
        with pendo_service_context(db, tmp_path) as context:
            deliveries = asyncio.run(getattr(pendo_main, sender_name)(context))
            asyncio.run(settle_pendo_deliveries(deliveries, context))
        (delivery,) = deliveries
        assert delivery.target.user_id == "1001"
        text = delivery.message[0]["data"]["text"]
        assert period_title in text
        assert period_label in text
        # 区间首日、末日两笔计入（12.34 + 12.35），区间前后一天的两笔不计入。
        assert "共 2 笔流水" in text
        assert "支出: ¥24.69" in text
        assert db.get_user_settings("qq:1001")["settings_json"][marker_name] == period_end
        outbox = read_scheduled_delivery(db, task_name, "qq:1001", period_key)
        assert outbox is not None
        assert outbox["state"] == "sent"

    def test_finance_summary_uses_amount_cents_and_ledger_date_range(
        self, db, tmp_path, monkeypatch
    ):
        from plugins.pendo import main as pendo_main

        owner_id = "qq:1002"

        insert_item(
            db,
            owner_id,
            "ledger",
            "午饭",
            id               = "sum_expense",
            amount_cents     = 12345,
            transaction_type = "expense",
            ledger_category  = "餐饮",
            ledger_date      = "2026-05-02",
        )
        insert_item(
            db,
            owner_id,
            "ledger",
            "工资",
            id               = "sum_income",
            amount_cents     = 500000,
            transaction_type = "income",
            ledger_category  = "工资",
            ledger_date      = "2026-05-03",
        )
        insert_item(
            db,
            owner_id,
            "ledger",
            "范围外支出",
            id               = "sum_outside",
            amount_cents     = 999999,
            transaction_type = "expense",
            ledger_category  = "测试",
            ledger_date      = "2026-06-01",
        )

        db.update_user_settings(owner_id, {"timezone": "Asia/Shanghai"})
        freeze_pendo_reminder_clock(monkeypatch, datetime(2026, 5, 31, 13, 0, tzinfo=UTC))
        with pendo_service_context(db, tmp_path) as context:
            (delivery,) = asyncio.run(pendo_main.scheduled_month_end_finance_summary(context))
        summary = delivery.message[0]["data"]["text"]

        assert "🧾 共 2 笔流水" in summary
        assert "💰 收入: ¥5000.00" in summary
        assert "💸 支出: ¥123.45" in summary
        assert "📊 结余: +¥4876.55" in summary
        assert "📂 最大支出分类: 餐饮 ¥123.45" in summary
        assert "📥 主要收入来源: 工资 ¥5000.00" in summary
        assert "🔥 最大单笔支出: 午饭 ¥123.45 (2026-05-02)" in summary
        assert "支出前 3 分类:" in summary
        assert "1. 餐饮 ¥123.45" in summary
        assert "范围外支出" not in summary


def test_ledger_aggregates_cents_and_counts_both_directions(db):
    empty = {"income": 0, "expense": 0, "balance": 0, "count": 0}
    assert db.aggregate_ledger("review", {}) == empty
    for kind, cents in [("expense", 10001), ("income", 23000), ("expense", 9)]:
        insert_item(
            db,
            "review",
            "ledger",
            kind,
            amount_cents     = cents,
            transaction_type = kind,
            ledger_date      = "2030-01-01",
        )
    assert aggregate_items(owner_id="review", db=db)["data"] == {
        "income" : 230,
        "expense": 100.1,
        "balance": 129.9,
        "count"  : 3,
    }
    page = list_items(type="ledger", transaction_type="income", owner_id="review", db=db)["data"]
    assert page["total"] == 1 and page["items"][0]["amount"] == 230
    assert db.aggregate_ledger_amounts_by_day("review") == {"2030-01-01": (10010, 23000)}


async def test_monthly_report_list_summary_and_export_agree(db, tmp_path, monkeypatch):
    from plugins.pendo import main as pendo_main
    from plugins.pendo.handlers.ledger import LedgerHandler

    for title in ["午餐", "晚餐"]:
        insert_item(
            db,
            "http:u",
            "ledger",
            title,
            amount_cents     = 10000,
            transaction_type = "expense",
            ledger_date      = "2030-01-01",
            ledger_category  = "餐饮",
        )
    db.update_user_settings("http:u", {"timezone": "Asia/Shanghai"})
    freeze_pendo_reminder_clock(monkeypatch, datetime(2030, 1, 31, 13, 0, tzinfo=UTC))
    with pendo_service_context(db, tmp_path) as context:
        (delivery,) = await pendo_main.scheduled_month_end_finance_summary(context)
    report = delivery.message[0]["data"]["text"]
    assert "支出: ¥200.00" in report and "餐饮 ¥200.00" in report
    handler = LedgerHandler(db)
    for result in [
        await handler.summary("http:u", "2030-01"),
        await handler.list_ledger("http:u", "2030-01 all"),
    ]:
        assert result["status"] == "success"
        assert "¥200.00" in result["message"]
    ExporterService(db, tmp_path).export_markdown("http:u", "ledger 2030-01 ledger")
    archive = tmp_path / owner_scope("http:u") / "ledger.md"
    assert archive.read_text(encoding="utf-8").count("支出 ¥100.00") == 2
