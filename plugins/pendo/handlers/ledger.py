"""处理交互式记账、账目查询、编辑与汇总。"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final, Literal, Self, cast

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from core.sdk.delivery import CommandOutcome
from core.sdk.interfaces import PluginContextProtocol
from core.sdk.plugin_base import run_sync
from core.sdk.session import Session

from ..config import LEDGER_EXPENSE_CATEGORIES, LEDGER_INCOME_CATEGORIES, PendoConfig
from ..core.router import help_section
from ..core.types import CommandMessage
from ..models.item import ItemType, LedgerItem
from ..utils.db_ops import DbOpsMixin
from ..utils.error_handlers import validation_details
from ..utils.formatters import (
    TRANSACTION_SIGNS,
    TRANSACTION_TYPE_LABELS,
    ItemFormatter,
    ListPage,
    summarize_ledger,
)
from ..utils.time_utils import (
    CALENDAR_KEYWORDS,
    TimezoneHelper,
    calendar_keyword,
    parse_time_range,
)
from ..utils.validators import (
    MAX_TITLE_CHARS,
    ledger_amount_to_cents,
    parse_ledger_transaction_type,
    parse_page,
)

_CATEGORIES      = {item["name"] for item in LEDGER_EXPENSE_CATEGORIES + LEDGER_INCOME_CATEGORIES}
_CATEGORY_PHRASE = re.compile(r"(.+?)(?:类(?:收入|支出|消费)?|收入|支出|消费)")


class LedgerRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    amount_cents: int = Field(gt=0, description="金额以分为单位。例如 99.47 元填 9947。")
    title       : str = Field(
        min_length  = 1,
        max_length  = MAX_TITLE_CHARS,
        description = "账目摘要，保留交易对象或用途的原词。",
    )
    transaction_type: Literal["expense", "income"] = "expense"
    category        : str                          = Field(
        default="", description="用户指定的分类名称；收支类型单独用transaction_type填写。"
    )
    category_from: str = Field(
        default="", description="用户要求沿用某笔账目的分类时填写它的ID，category留空。"
    )
    category_guess: str = Field(
        default     = "",
        description = "按摘要推测的分类；没有指定分类、本人也没有同方向同摘要的账目时采用，都没有则采用其他。",
    )
    date: str = Field(default="", description="YYYY-MM-DD，留空采用用户当地今天。")

    @model_validator(mode="after")
    def check_fields(self) -> Self:
        if self.category_from and self.category:
            raise ValueError("category 和 category_from 只能填写一个。")
        # “餐饮类支出”“工资收入”这类写法归到已有分类，不另建一个分类。
        for name in ("category", "category_guess"):
            phrase = _CATEGORY_PHRASE.fullmatch(getattr(self, name))
            if phrase and phrase[1] in _CATEGORIES:
                setattr(self, name, phrase[1])
        return self


if TYPE_CHECKING:
    from ..services.db import Database


_CATEGORY_ICONS: Final = {
    str(category["name"]): str(category["icon"])
    for category in LEDGER_EXPENSE_CATEGORIES + LEDGER_INCOME_CATEGORIES
}
_TRANSACTION_TYPE_ICONS: Final = {"income": "💰", "expense": "💸"}
# 交互记账里表示“用默认值/跳过这一步”的输入。
_SKIP_WORDS: Final = frozenset({"0", "跳过", "默认"})
_FIELD_RE: Final = re.compile(r'(?<!\S)(?P<key>[A-Za-z_]{2,}):(?!//)(?P<value>"[^"]*"|“[^”]*”|\S*)')
# 记账和改账的字段名 → 账目字段；一个账目字段的几个写法里，靠前的写法优先
_LEDGER_FIELD_ALIASES: Final = {
    "cat"     : "ledger_category",
    "category": "ledger_category",
    "date"    : "ledger_date",
}
_QUICK_LEDGER_FIELDS  : Final = frozenset(_LEDGER_FIELD_ALIASES) | {"type", "guess"}
_LIST_LEDGER_FIELDS   : Final = frozenset({"page", "type", "cat", "amount"})
_EDIT_LEDGER_FIELD_MAP: Final = {"amount": "amount", "title": "title", **_LEDGER_FIELD_ALIASES}
_EDIT_LEDGER_FIELDS   : Final = frozenset(_EDIT_LEDGER_FIELD_MAP) | {"type"}
_NONEMPTY_EDIT_FIELDS : Final = frozenset({"amount", "cat", "category", "date", "type"})
_EDIT_LEDGER_LABELS   : Final = {
    "title"          : "摘要",
    "ledger_category": "分类",
    "ledger_date"    : "日期",
}


@dataclass(frozen=True, slots=True)
class LedgerListFilters:
    """命令行账目列表筛选条件。金额统一保存为分。"""

    range_text      : str        = ""
    show_all        : bool       = False
    show_extra      : bool       = False
    page            : int        = 1
    transaction_type: str | None = None
    category        : str | None = None
    amount_min_cents: int | None = None
    amount_max_cents: int | None = None


def _get_category_icon(name: str) -> str:
    return _CATEGORY_ICONS.get(name, "📌")


def _collect_fields(
    text: str, skip: Callable[[int], bool] | None = None
) -> tuple[dict[str, str], list[tuple[int, int]]]:
    """找出文本里的 ``key:value`` 字段参数和它们的位置；同一个字段出现两次是错误。

    ``skip`` 判断某个起始位置要不要跳过（引号里的文字不算字段）。
    """

    fields: dict[str, str]        = {}
    spans : list[tuple[int, int]] = []
    for match in _FIELD_RE.finditer(text):
        if skip is not None and skip(match.start()):
            continue
        key   = match.group("key").lower()
        value = match.group("value").strip()
        if key in fields:
            raise ValueError(f"字段不能重复: {key}")
        if len(value) >= 2 and (value[0], value[-1]) in {('"', '"'), ("“", "”")}:
            value = value[1:-1]
        fields[key] = value.strip()
        spans.append(match.span())
    return fields, spans


def _extract_field_args(text: str) -> tuple[str, dict[str, str]]:
    fields, spans = _collect_fields(text)
    if not spans:
        return text.strip(), fields

    parts: list[str] = []
    last             = 0
    for start, end in spans:
        parts.append(text[last:start])
        last = end
    parts.append(text[last:])
    return " ".join("".join(parts).split()), fields


_QUOTED_RE      : Final = re.compile(r'"[^"]*"|“[^”]*”')
_FIELD_PREFIX_RE: Final = re.compile(r"(?<!\S)[A-Za-z_]{2,}:$")


def _quoted_description_spans(text: str) -> list[tuple[int, int]]:
    """引号括起的描述片段；紧跟在 ``key:`` 后面的引号是字段值，不算描述。"""

    return [
        match.span()
        for match in _QUOTED_RE.finditer(text)
        if _FIELD_PREFIX_RE.search(text[: match.start()]) is None
    ]


def _tokenize_outside_quotes(text: str) -> tuple[list[tuple[str, bool]], dict[str, str]]:
    """按引号边界切分快速记账输入，返回 (词, 是否来自引号) 序列与引号外的字段参数。

    字段参数和交易类型词只在引号外识别：``30 "Dinner in Paris"`` 的描述原样保留，
    引号里的 ``cat:餐饮``、``--`` 这类文本也不会被当成参数。
    """

    quoted = _quoted_description_spans(text)

    def inside_quote(position: int) -> bool:
        return any(start <= position < end for start, end in quoted)

    fields, removed = _collect_fields(text, skip=inside_quote)

    tokens: list[tuple[str, bool]] = []
    cuts                           = sorted(
        [(start, end, False) for start, end in removed] + [(s, e, True) for s, e in quoted]
    )
    cursor = 0
    for start, end, is_quote in cuts:
        tokens.extend((word, False) for word in text[cursor:start].split())
        if is_quote:
            tokens.append((text[start + 1 : end - 1].strip(), True))
        cursor = end
    tokens.extend((word, False) for word in text[cursor:].split())
    return [token for token in tokens if token[0]], fields


def _format_cents(cents: int) -> str:
    return f"{cents / 100:.2f}"


def _format_filter_cents(cents: int) -> str:
    return _format_cents(cents).rstrip("0").rstrip(".")


class LedgerHandler(DbOpsMixin):
    """记账处理器

    支持交互式记账和快速记账：
    - add: 无参数时进入多轮交互；有参数时按快速记账解析
    - quick: 单条命令快速记账
    - list: 查看账目列表
    - view: 查看账目详情
    - edit: 编辑账目
    - delete: 删除账目
    - summary: 收支汇总统计
    """

    def __init__(self, db: Database):
        self.db = db

    async def handle(
        self,
        user_id: str,
        args: str,
        context: PluginContextProtocol,
    ) -> CommandMessage:
        """处理记账相关命令"""
        parts = args.split(maxsplit=1)
        command = parts[0].lower()
        rest    = parts[1] if len(parts) > 1 else ""

        if command == "add":
            if rest.strip():
                return await self.quick_add(user_id, rest)
            return await self.start_add_session(context)
        if command == "quick":
            return await self.quick_add(user_id, rest)
        if command == "record":
            try:
                payload = json.loads(rest)
            except ValueError:
                payload = None
            if not isinstance(payload, dict):
                return {"status": "error", "message": "❌ 记账字段需要一个 JSON 对象"}
            return await self._record(user_id, payload)
        handlers = {
            "list"   : self.list_ledger,
            "view"   : self.view_ledger,
            "edit"   : self.edit_ledger,
            "delete" : self.delete_ledger,
            "summary": self.summary,
        }
        if handler := handlers.get(command):
            return await handler(user_id, rest)
        return {"status": "error", "message": f"❌ 未知命令: {command}\n\n{help_section('ledger')}"}

    async def _record(self, user_id: str, payload: dict[str, Any]) -> CommandMessage:
        """校验并保存一笔结构化账目。"""

        try:
            record = LedgerRecord.model_validate(payload)
        except ValidationError as exc:
            return {"status": "error", "message": "❌ 记账字段校验失败：" + validation_details(exc)}
        if record.category_from:
            source = await self._typed_item(record.category_from, user_id, LedgerItem)
            if isinstance(source, dict):
                return source
            record.category = source.ledger_category
        return await self._save_ledger_item(
            user_id,
            {
                "amount_cents"    : record.amount_cents,
                "title"           : record.title,
                "transaction_type": record.transaction_type,
                "ledger_category" : record.category or None,
                "category_guess"  : record.category_guess,
                "ledger_date"     : record.date,
            },
        )

    # 交互式记账

    async def start_add_session(self, context: PluginContextProtocol) -> CommandMessage:
        """开始交互式记账会话"""
        await context.create_session(
            initial_data={
                "type": PendoConfig.SESSION_TYPE_LEDGER_ADD,
                "step": "amount",
                "data": {},
            },
            timeout=PendoConfig.SESSION_TIMEOUT_SECONDS,
        )

        return {
            "status": "success",
            "message": (
                "📝 开始记账，请先输入金额：\n\n"
                "例如：28.5 / ¥88 / 1,200\n"
                "后面只需要输入描述，类型和分类可直接选数字。\n\n"
                "💡 如果想一条命令完成，也可以用：/pendo ledger add 28.5 午饭 cat:餐饮\n"
                '💡 输入"退出"可取消'
            ),
        }

    async def handle_session_step(
        self, user_id: str, text: str, session: Session, context: PluginContextProtocol
    ) -> CommandMessage:
        """处理记账会话的每一步"""
        step = session.get("step")
        # 复制一份：保存失败时会话里的草稿保持原样。
        data = dict(session.get("data"))
        text = text.strip()
        if step == "category":
            return await self._step_category(user_id, text, data, context)
        steps = {
            "amount"          : self._step_amount,
            "description"     : self._step_description,
            "transaction_type": self._step_transaction_type,
        }
        return steps[step](text, data, session)

    def _step_amount(self, text: str, data: dict[str, Any], session: Session) -> CommandMessage:
        """步骤1: 输入金额"""
        try:
            data["amount_cents"] = ledger_amount_to_cents(text)
        except (ArithmeticError, ValueError):
            return {"status": "info", "message": "❌ 请输入大于0的有效金额："}

        session.set("data", data)
        session.set("step", "description")
        return {"status": "success", "message": '📝 请输入描述（简要说明，如"午饭"）：'}

    def _step_description(
        self, text: str, data: dict[str, Any], session: Session
    ) -> CommandMessage:
        """步骤2: 输入描述"""
        if not text:
            return {"status": "info", "message": "❌ 描述不能为空，请输入："}
        # 在这一步就校验长度：留到最后保存才失败，用户改不了已经填过的描述。
        if len(text) > MAX_TITLE_CHARS:
            return {
                "status" : "info",
                "message": f"❌ 描述不能超过 {MAX_TITLE_CHARS} 个字符，请重新输入：",
            }

        data["title"] = text
        session.set("data", data)
        session.set("step", "transaction_type")
        return {
            "status" : "success",
            "message": "📌 请选择收支类型\n\n1️⃣ 支出\n2️⃣ 收入\n\n输入编号或收支类型。",
        }

    def _step_transaction_type(
        self, text: str, data: dict[str, Any], session: Session
    ) -> CommandMessage:
        """步骤 3，选择收支方向。"""
        kind = {"1": "expense", "2": "income"}.get(text) or parse_ledger_transaction_type(text)
        if kind is None:
            return {"status": "info", "message": "请输入 1（支出）或 2（收入）"}

        data["transaction_type"] = kind
        session.set("data", data)
        session.set("step", "category")
        return {
            "status" : "success",
            "message": self._build_category_prompt(data["transaction_type"]),
        }

    async def _step_category(
        self, user_id: str, text: str, data: dict[str, Any], context: PluginContextProtocol
    ) -> CommandMessage:
        """步骤 4，选定分类后保存，保存失败时保留草稿。"""
        tx_type    = data["transaction_type"]
        categories = LEDGER_EXPENSE_CATEGORIES if tx_type == "expense" else LEDGER_INCOME_CATEGORIES

        value                     = text.strip()
        category_name: str | None = None
        if value.isdecimal() and 1 <= int(value) <= len(categories):
            category_name = categories[int(value) - 1]["name"]
        elif value not in _SKIP_WORDS:
            category_name = next(
                (
                    category["name"]
                    for category in categories
                    if category["name"] == value or category["id"] == value.lower()
                ),
                None,
            )
            if not category_name:
                return {"status": "info", "message": "❌ 无效的分类，请输入编号或分类名："}

        # 所有者始终取当前会话身份，草稿只提供账目字段；跳过时不带分类，保存时取默认值。
        data.pop("owner_id", None)
        data["ledger_category"] = category_name
        result                  = await self._save_ledger_item(user_id, data)
        if result.get("status") == "success":
            await context.end_session()
        else:
            # 入口把 error 当作会话失败并结束会话；草稿要留着重填，所以这里用 info。
            result = {
                **result,
                "status": "info",
                "message": (
                    f"{result.get('message', '')}\n\n"
                    '草稿已保留，可以重新输入分类。输入"退出"放弃本次记账。'
                ),
            }
        return result

    @staticmethod
    def _build_category_prompt(transaction_type: str) -> str:
        """根据交易类型构建分类选择提示。"""
        categories = (
            LEDGER_EXPENSE_CATEGORIES if transaction_type == "expense" else LEDGER_INCOME_CATEGORIES
        )

        lines = ["📂 请选择分类：\n"]
        lines.append("0. 默认（同摘要的账目记过就沿用最常用的分类，没记过是📌其他）")
        for i, cat in enumerate(categories, 1):
            lines.append(f"{i}.{cat['icon']}{cat['name']}")
            if i % 4 == 0:
                lines.append("")
        lines.append("\n(输入编号或分类名)")
        return "\n".join(lines)

    async def _save_ledger_item(self, user_id: str, data: dict[str, Any]) -> CommandMessage:
        """保存记账条目"""
        try:
            item = cast(LedgerItem, await self._create_item(user_id, ItemType.LEDGER, data))
        except ValueError as exc:
            return {"status": "error", "message": f"❌ {exc}"}

        message = (
            f"✅ 记账成功！\n\n"
            f"{_TRANSACTION_TYPE_ICONS[item.transaction_type]} {TRANSACTION_TYPE_LABELS[item.transaction_type]} ¥{_format_cents(item.amount_cents)}\n"
            f"{_get_category_icon(item.ledger_category)} 分类：{item.ledger_category}\n"
            f"📝 摘要：{item.title}\n"
            f"📅 日期：{item.ledger_date}\n"
            f"🔖 ID：{item.display_id}"
        )

        return {"status": "success", "message": message, "item_id": item.id}

    # 快速记账

    async def quick_add(self, user_id: str, text: str) -> CommandMessage:
        """快速记账

        格式: /pendo ledger quick <金额> <描述> [cat:分类] [guess:推测分类] [in|out] [date:YYYY-MM-DD]
        默认记支出。用 in 或 out 标记方向，也可以写 type:income 或 type:expense。
        cat 是指定的分类；guess 是按摘要推测的分类，只在没写 cat 时参与取默认值。
        """
        data, error = self._parse_quick_ledger_data(text)
        if error:
            return {"status": "error", "message": error}

        return await self._save_ledger_item(user_id, data)

    @staticmethod
    def _parse_quick_ledger_data(text: str) -> tuple[dict[str, Any], str | None]:
        if not text:
            return {}, (
                "❌ 用法: /pendo ledger quick <金额> <描述> [cat:分类] [guess:推测分类] [in|out] "
                "[date:YYYY-MM-DD]"
            )

        try:
            tokens, fields = _tokenize_outside_quotes(text)
        except ValueError as exc:
            return {}, f"❌ {exc}"
        unknown_fields = sorted(fields.keys() - _QUICK_LEDGER_FIELDS)
        if unknown_fields:
            return {}, f"❌ 不支持的字段: {', '.join(unknown_fields)}"

        raw_type         = fields.get("type")
        transaction_type = (
            parse_ledger_transaction_type(raw_type) if raw_type is not None else "expense"
        )
        if transaction_type is None:
            return {}, f"❌ 无效交易类型: {raw_type or '(空)'}"
        remaining_tokens: list[str] = []
        bare_types      : set[str]  = set()
        for token, quoted in tokens:
            # 类型词只在引号外识别；引号内的 in/out/收入 属于描述。
            parsed_type = (
                parse_ledger_transaction_type(token) if raw_type is None and not quoted else None
            )
            if parsed_type is not None:
                bare_types.add(parsed_type)
            else:
                remaining_tokens.append(token)
        if len(bare_types) > 1:
            return {}, "❌ 交易类型冲突，请只写一个类型（或使用 type:xxx）"
        if bare_types:
            transaction_type = bare_types.pop()

        # 解析金额和描述
        if not remaining_tokens:
            return {}, "❌ 请提供金额"

        try:
            amount_cents = ledger_amount_to_cents(remaining_tokens[0])
        except (ArithmeticError, ValueError):
            return {}, f"❌ 无法识别金额: {remaining_tokens[0]}"

        title = " ".join(remaining_tokens[1:]).strip()
        if not title:
            return {}, "❌ 请提供账目描述"

        data: dict[str, Any] = {
            "amount_cents"    : amount_cents,
            "transaction_type": transaction_type,
            "title"           : title,
        }
        # 同一个账目字段写了两个别名时，取第一个有值的
        for source, target in _LEDGER_FIELD_ALIASES.items():
            data[target] = data.get(target) or fields.get(source)
        data["category_guess"] = fields.get("guess")
        return data, None

    @staticmethod
    def _parse_amount_filter(value: str | None) -> tuple[int | None, int | None]:
        """解析列表金额下限或闭区间，返回整数分。"""
        if value is None:
            return None, None
        if not value:
            raise ValueError("金额筛选值不能为空")
        if ".." not in value:
            try:
                return ledger_amount_to_cents(value), None
            except (ArithmeticError, ValueError) as exc:
                raise ValueError(f"无效金额: {value}") from exc

        lower_text, upper_text = value.split("..", 1)
        if not lower_text or not upper_text:
            raise ValueError(f"无效金额范围: {value}")
        try:
            lower = ledger_amount_to_cents(lower_text)
            upper = ledger_amount_to_cents(upper_text)
        except (ArithmeticError, ValueError) as exc:
            raise ValueError(f"无效金额范围: {value}") from exc
        if lower > upper:
            raise ValueError(f"金额范围下限不能大于上限: {value}")
        return lower, upper

    @classmethod
    def _parse_list_filters(cls, filter_str: str) -> LedgerListFilters:
        """解析列表参数；字段值支持中英文引号包裹空格。"""
        residual, fields = _extract_field_args(filter_str.strip())
        unknown_fields = sorted(fields.keys() - _LIST_LEDGER_FIELDS)
        if unknown_fields:
            raise ValueError(f"不支持的筛选字段: {', '.join(unknown_fields)}")
        if "cat" in fields and not fields["cat"]:
            raise ValueError("筛选字段不能为空: cat")

        tokens     = residual.split()
        flags      = {token.lower() for token in tokens}
        range_text = " ".join(token for token in tokens if token.lower() not in {"all", "ex"})

        raw_type         = fields.get("type")
        transaction_type = parse_ledger_transaction_type(raw_type) if raw_type is not None else None
        if raw_type is not None and transaction_type is None:
            raise ValueError(f"无效交易类型: {raw_type}")

        amount_min, amount_max = cls._parse_amount_filter(fields.get("amount"))

        return LedgerListFilters(
            range_text       = range_text,
            show_all         = "all" in flags,
            show_extra       = "ex" in flags,
            page             = parse_page(fields.get("page", "1")),
            transaction_type = transaction_type,
            category         = fields.get("cat"),
            amount_min_cents = amount_min,
            amount_max_cents = amount_max,
        )

    async def _load_ledger_items(
        self, user_id: str, start_date: str, end_date: str
    ) -> list[LedgerItem]:
        items = await run_sync(
            self.db.get_all_items,
            user_id,
            {
                "type"      : ItemType.LEDGER.value,
                "date_field": "ledger_date",
                "start_date": start_date,
                "end_date"  : end_date,
                "sort_field": "ledger_date",
                "sort_order": "DESC",
            },
        )
        return cast(list[LedgerItem], items)

    @staticmethod
    def _apply_list_filters(
        items: list[LedgerItem], filters: LedgerListFilters
    ) -> list[LedgerItem]:
        if filters.transaction_type:
            items = [item for item in items if item.transaction_type == filters.transaction_type]
        if filters.category:
            items = [item for item in items if item.ledger_category == filters.category]
        if filters.amount_min_cents is not None:
            items = [item for item in items if item.amount_cents >= filters.amount_min_cents]
        if filters.amount_max_cents is not None:
            items = [item for item in items if item.amount_cents <= filters.amount_max_cents]
        return items

    @staticmethod
    def _build_filter_suffix(filters: LedgerListFilters) -> str:
        labels: list[str] = []
        if filters.transaction_type:
            labels.append(TRANSACTION_TYPE_LABELS[filters.transaction_type])
        if filters.category:
            labels.append(f"分类:{filters.category}")
        if filters.amount_min_cents is not None and filters.amount_max_cents is not None:
            labels.append(
                f"金额 {_format_filter_cents(filters.amount_min_cents)}"
                f"~{_format_filter_cents(filters.amount_max_cents)}"
            )
        elif filters.amount_min_cents is not None:
            labels.append(f"金额 ≥{_format_filter_cents(filters.amount_min_cents)}")
        return f" [{', '.join(labels)}]" if labels else ""

    @staticmethod
    def _format_list_item(item: LedgerItem) -> str:
        transaction_type = item.transaction_type
        title_text       = f" {item.title}" if item.title else ""
        return (
            f"• {_TRANSACTION_TYPE_ICONS[transaction_type]} "
            f"{TRANSACTION_SIGNS[transaction_type]}¥{_format_cents(item.amount_cents)}  "
            f"{_get_category_icon(item.ledger_category)}{item.ledger_category}{title_text}\n"
            f"  📅 {item.ledger_date or ''} | "
            f"ID {item.display_id}"
        )

    @staticmethod
    def _format_category_maxima(items: list[LedgerItem]) -> str:
        maxima: dict[str, LedgerItem] = {}
        for item in items:
            category = item.ledger_category
            current  = maxima.get(category)
            if current is None or item.amount_cents > current.amount_cents:
                maxima[category] = item
        if not maxima:
            return ""

        lines = ["📊 各分类最大单笔"]
        for category, item in sorted(
            maxima.items(), key=lambda pair: (-pair[1].amount_cents, pair[0])
        ):
            transaction_type = item.transaction_type
            title_text       = f" {item.title}" if item.title else ""
            lines.append(
                f"  • {_get_category_icon(category)}{category}: "
                f"{_TRANSACTION_TYPE_ICONS[transaction_type]}"
                f"{TRANSACTION_SIGNS[transaction_type]}¥{_format_cents(item.amount_cents)}"
                f"{title_text} ({item.ledger_date or ''})"
            )
        return "\n".join(lines)

    # 账目列表

    async def list_ledger(self, user_id: str, filter_str: str) -> CommandMessage:
        """查看账目列表

        格式:
        - /pendo ledger list                    -> 本月
        - /pendo ledger list today              -> 今天
        - /pendo ledger list week               -> 本周
        - /pendo ledger list year               -> 今年
        - /pendo ledger list 2026-03            -> 指定月份
        - /pendo ledger list 2026-03-01..2026-03-15 -> 范围

        过滤参数 (可组合使用):
        - type:expense/income                   -> 按交易类型筛选
        - cat:分类名                             -> 按分类筛选
        - amount:N                              -> 金额 >= N
        - amount:N..M                           -> 金额在 N 到 M 之间

        其他:
        - ex       -> 额外显示每个分类的最大单笔
        - all      -> 显示全部（不分页）
        - page:N   -> 显示第N页
        """
        try:
            filters = self._parse_list_filters(filter_str)
            user_now = TimezoneHelper.now(await self._user_zone(user_id)).replace(tzinfo=None)
            start_date, end_date, range_label = self._parse_date_range(filters.range_text, user_now)
        except ValueError as exc:
            return {"status": "error", "message": f"❌ {exc}"}

        items         = await self._load_ledger_items(user_id, start_date, end_date)
        items         = self._apply_list_filters(items, filters)
        filter_suffix = self._build_filter_suffix(filters)

        if not items:
            return {
                "status" : "success",
                "message": f"💰 {range_label}账目{filter_suffix}\n\n暂无记录",
                "outcome": CommandOutcome("completed", has_more=False, page=1),
            }

        items.sort(
            key=lambda item: (
                item.ledger_date or "",
                item.created_at or "",
                item.updated_at or "",
                str(item.id),
            ),
            reverse=True,
        )
        page          = ListPage(filters.page, filters.show_all)
        display_items = items[page.offset :][: page.limit]
        has_more      = page.has_more(len(items))
        if not display_items and filters.page > 1:
            return {"status": "error", "message": f"❌ 第 {filters.page} 页没有账目"}

        totals      = summarize_ledger(items)
        totals_text = (
            f"💸 支出 ¥{_format_cents(totals.expense_cents)} | "
            f"💰 收入 ¥{_format_cents(totals.income_cents)}"
        )
        formatted_items = "\n\n".join(self._format_list_item(item) for item in display_items)
        message         = (
            f"💰 {range_label}账目{filter_suffix}\n"
            f"共 {len(items)} 笔{page.label}\n"
            f"{totals_text}\n"
            "━━━━━━━━━━━━━━━━━━\n"
            f"{formatted_items}\n"
        )

        next_command = ""
        if has_more:
            # 保留原字段及其引号，替换页码，并固定本次解析出的日期范围。
            field_args = " ".join(
                match.group(0)
                for match in _FIELD_RE.finditer(filter_str)
                if match.group("key").lower() != "page"
            )
            next_command = (
                f"/pendo ledger list {start_date}..{end_date} {field_args} "
                f"{'ex ' if filters.show_extra else ''}page:{filters.page + 1}"
            )
            message += f"下一页：{next_command}\n"
        if filters.show_extra:
            message += f"\n{self._format_category_maxima(items)}\n"

        return {
            "status" : "success",
            "message": message,
            "outcome": CommandOutcome(
                "completed",
                next_command = next_command,
                has_more     = has_more,
                page         = 1 if filters.show_all else filters.page,
            ),
        }

    # 查看详情

    async def view_ledger(self, user_id: str, item_id: str) -> CommandMessage:
        """查看单个账目详情"""
        if not item_id:
            return {"status": "error", "message": "❓ 请提供id"}

        item_id = item_id.strip()
        item    = await self._typed_item(
            item_id,
            user_id,
            LedgerItem,
            one_id_message="❌ 账目详情只接受一个ID\n例如: /pendo ledger view abc12345",
        )
        if isinstance(item, dict):
            return item
        zone = await self._user_zone(user_id)

        tx_type  = item.transaction_type
        icon     = _TRANSACTION_TYPE_ICONS[tx_type]
        cat_icon = _get_category_icon(item.ledger_category)

        message = (
            f"💰 账目详情\n\n"
            f"{icon} {TRANSACTION_TYPE_LABELS[tx_type]} "
            f"¥{_format_cents(item.amount_cents)}\n"
            f"{cat_icon} 分类：{item.ledger_category}\n"
            f"📝 描述：{item.title or '无'}\n"
            f"📅 日期：{item.ledger_date or '未知'}\n"
            f"🔖 ID：{item.display_id}\n"
            f"⏰ 创建：{ItemFormatter.format_datetime(item.created_at, tz=zone)}"
        )

        return {"status": "success", "message": message}

    @staticmethod
    def _parse_edit_updates(edit_text: str) -> dict[str, Any]:
        """解析显式编辑字段，拒绝静默忽略的正文或未知字段。"""
        residual, fields = _extract_field_args(edit_text)
        if residual:
            raise ValueError("编辑只接受 field:value 字段；含空格的值请加引号")
        if not fields:
            raise ValueError("未识别到有效字段")

        unknown_fields = sorted(fields.keys() - _EDIT_LEDGER_FIELDS)
        if unknown_fields:
            raise ValueError(f"不支持的编辑字段: {', '.join(unknown_fields)}")
        empty_fields = sorted(
            key for key in _NONEMPTY_EDIT_FIELDS if key in fields and not fields[key]
        )
        if empty_fields:
            raise ValueError(f"编辑字段不能为空: {', '.join(empty_fields)}")

        updates: dict[str, Any] = {}
        for source, value in fields.items():
            if source == "type":
                continue
            target = _EDIT_LEDGER_FIELD_MAP[source]
            if target in updates:
                raise ValueError(f"同一字段不能使用多个别名: {source}")
            updates[target] = value

        if "type" in fields:
            raw_type         = fields["type"]
            transaction_type = parse_ledger_transaction_type(raw_type)
            if transaction_type is None:
                raise ValueError(f"无效交易类型: {raw_type or '(空)'}")
            updates["transaction_type"] = transaction_type
        return updates

    @staticmethod
    def _format_edit_labels(before: LedgerItem, after: LedgerItem) -> list[str]:
        labels: list[str] = []
        if after.transaction_type != before.transaction_type:
            labels.append(f"类型 → {TRANSACTION_TYPE_LABELS[after.transaction_type]}")
        if after.amount_cents != before.amount_cents:
            labels.append(f"金额 → ¥{_format_cents(after.amount_cents)}")
        for name, label in _EDIT_LEDGER_LABELS.items():
            if getattr(after, name) != getattr(before, name):
                labels.append(f"{label} → {getattr(after, name)}")
        return labels

    # 编辑

    async def edit_ledger(self, user_id: str, args: str) -> CommandMessage:
        """编辑账目

        格式: /pendo ledger edit <id> [amount:金额] [title:描述] [cat:分类] [type:expense/income] [date:日期]
        所有字段均通过 key:value 显式指定
        """
        parts = args.split(maxsplit=1)
        if len(parts) < 2:
            return {
                "status": "error",
                "message": (
                    "❌ 用法: /pendo ledger edit <id> <字段:值> ...\n\n"
                    "可修改字段：\n"
                    "• amount:金额 - 修改金额\n"
                    "• title:描述 - 修改描述\n"
                    "• cat:分类 - 修改分类\n"
                    "• type:expense/income - 修改交易类型\n"
                    "• date:YYYY-MM-DD - 修改日期\n"
                    "示例: /pendo ledger edit abc123 amount:50 cat:交通"
                ),
            }

        item_id  = parts[0].strip()
        edit_str = parts[1]

        item = await self._typed_item(item_id, user_id, LedgerItem)
        if isinstance(item, dict):
            return item

        try:
            updated = await self._update_item(item, self._parse_edit_updates(edit_str))
        except ValueError as exc:
            return {"status": "error", "message": f"❌ {exc}"}
        if updated is None:
            return {"status": "warning", "message": "⚠️ 账目内容没有变化"}

        changes = "\n".join(f"  • {label}" for label in self._format_edit_labels(item, updated))
        return {
            "status": "success",
            "message": (
                f"✅ 已更新账目 {item.display_id}\n\n{changes}\n\n💡 /pendo undo 可撤销编辑"
            ),
        }

    # 删除

    async def delete_ledger(self, user_id: str, item_id: str) -> CommandMessage:
        """删除账目"""
        if not item_id:
            return {"status": "error", "message": "❓ 请提供id"}

        item_id = item_id.strip()
        item    = await self._typed_item(
            item_id,
            user_id,
            LedgerItem,
            one_id_message="❌ 删除账目只接受一个ID\n例如: /pendo ledger delete abc12345",
        )
        if isinstance(item, dict):
            return item

        await self._delete_item(item)

        return {
            "status": "success",
            "message": (
                f"🗑️ 已删除: {TRANSACTION_TYPE_LABELS[item.transaction_type]} "
                f"¥{_format_cents(item.amount_cents)} {item.title or ''}\n\n"
                f"{PendoConfig.UNDO_HINT}"
            ),
        }

    @staticmethod
    def _format_category_breakdown(title: str, amounts: dict[str, int], total_cents: int) -> str:
        if not amounts:
            return ""
        lines = [title]
        for index, (category, amount_cents) in enumerate(
            sorted(amounts.items(), key=lambda pair: (-pair[1], pair[0])), 1
        ):
            percentage = amount_cents / total_cents * 100 if total_cents else 0.0
            lines.append(
                f"  {index}. {_get_category_icon(category)} {category}  "
                f"¥{_format_cents(amount_cents)} ({percentage:.1f}%)"
            )
        return "\n".join(lines)

    # 收支汇总

    async def summary(self, user_id: str, range_str: str) -> CommandMessage:
        """收支汇总统计"""
        try:
            user_now = TimezoneHelper.now(await self._user_zone(user_id)).replace(tzinfo=None)
            start_date, end_date, range_label = self._parse_date_range(range_str, user_now)
        except ValueError as exc:
            return {"status": "error", "message": f"❌ {exc}"}

        items = await self._load_ledger_items(user_id, start_date, end_date)

        if not items:
            return {"status": "success", "message": f"📊 {range_label}收支汇总\n\n暂无记录"}

        totals        = summarize_ledger(items)
        balance_cents = totals.income_cents - totals.expense_cents
        balance_sign  = "+" if balance_cents >= 0 else ""
        message       = (
            f"📊 {range_label}收支汇总\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"💸 总支出: ¥{_format_cents(totals.expense_cents)}\n"
            f"💰 总收入: ¥{_format_cents(totals.income_cents)}\n"
            f"📊 结余: {balance_sign}¥{_format_cents(balance_cents)}\n"
        )

        if totals.expense_by_category:
            top_category, top_cents = sorted(
                totals.expense_by_category.items(), key=lambda pair: (-pair[1], pair[0])
            )[0]
            message += f"📂 最大支出分类: {top_category} ¥{_format_cents(top_cents)}\n"
        if totals.income_by_category:
            top_category, top_cents = sorted(
                totals.income_by_category.items(), key=lambda pair: (-pair[1], pair[0])
            )[0]
            message += f"📥 主要收入来源: {top_category} ¥{_format_cents(top_cents)}\n"

        message += "━━━━━━━━━━━━━━━━━━\n"
        expense_breakdown = self._format_category_breakdown(
            "📂 支出分类", totals.expense_by_category, totals.expense_cents
        )
        income_breakdown = self._format_category_breakdown(
            "📂 收入分类", totals.income_by_category, totals.income_cents
        )
        message += "\n\n".join(
            breakdown for breakdown in (expense_breakdown, income_breakdown) if breakdown
        )

        return {"status": "success", "message": message}

    # 工具方法

    @staticmethod
    def _parse_date_range(range_str: str, now: datetime) -> tuple[str, str, str]:
        """解析日期范围，返回 (start_date, end_date, label)。

        日期由 ``parse_time_range`` 计算，这里只生成账目列表的标签；账本不收 MM-DD。
        """
        rs      = range_str.strip()
        rl      = rs.lower()
        keyword = calendar_keyword(rs)

        # 生成标签
        if not rs or keyword == "month":
            label = f"{now.year}年{now.month}月"
        elif keyword == "year":
            label = f"{now.year}年全年"
        elif keyword:
            label = CALENDAR_KEYWORDS[keyword][1]
        elif m := re.match(r"last(\d+)d", rl):
            label = f"最近{m.group(1)}天"
        elif re.fullmatch(r"\d{4}", rs):
            label = f"{rs}年"
        elif m2 := re.fullmatch(r"(\d{4})-(\d{2})", rs):
            label = f"{m2.group(1)}年{int(m2.group(2))}月"
        elif ".." in rs:
            s, e = rs.split("..", 1)
            label = f"{s} ~ {e}"
        elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", rs):
            label = rs
        else:
            raise ValueError(f"无法解析时间范围: {range_str}")

        start_dt, end_dt = parse_time_range(rs or "本月", now)
        return start_dt.strftime("%Y-%m-%d"), end_dt.strftime("%Y-%m-%d"), label
