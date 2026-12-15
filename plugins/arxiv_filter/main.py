"""arXiv 论文筛选插件：统一调度 Transformer、k-NN 与多兴趣模型。

每天定时推送列表之后（没有广播群时不推送、照样筛选），把当天筛出的论文递进相关的主动素材账本：
每本账（一个人或一个群）按自己的论文反馈重排，递排在最前的几篇。反馈由 ``/arxiv feedback`` 记下，
按人按群分开存；``arxiv.feedback`` 把调用方所在范围的反馈条数交给 ``/companion status``，忘掉一个
范围时删掉它的反馈文件。
"""

from __future__ import annotations

import asyncio
import datetime
import importlib
import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from core.sdk.delivery import (
    DeliveryReceipt,
    DeliverySegments,
    ScheduledBroadcastError,
    ScheduledDelivery,
    command_result,
    scheduled_broadcast,
)
from core.sdk.interfaces import OwnerMigration, PluginContextProtocol
from core.sdk.message import PluginRequest
from core.sdk.plugin_base import (
    Segments,
    atomic_write_text,
    has_companion,
    offer_material,
    run_sync,
    segments,
)
from core.sdk.public_errors import log_public_error
from core.sdk.router import resolve_context_subcommand
from core.shared.constants import now_in_configured_timezone
from core.shared.lifecycle import BackgroundTasks, await_owned, to_thread_owned
from core.shared.log import LogEvent
from core.shared.text import bounded_external_text

from . import feedback
from .utils import ARXIV_ABS_URL_PREFIX, format_papers, load_plugin_config

log = logging.getLogger(__name__)

# 每本账每天递几篇论文给主动开口
PAPERS_PER_SCOPE = 2
# 递出去的论文过了这么久（秒）还没说就不再说：周五的列表能留到周一
PAPER_FRESH_SECONDS = 3 * 24 * 3600
# 账本里标题的字数上限，完整标题在 detail 里
OFFER_TITLE_CHARS = 200
# 递出论文的主题标签：领域 astro-ph 在前，后面是标题里出现的关键词（整词、不分大小写，词尾多一个
# s 也算）。部署配置 ``plugins.arxiv_filter.offer_keywords`` 换掉这份默认；账本收至多 5 个标签、
# 每个至多 24 字，更长的关键词不用
OFFER_FIELD_TAG        = "astro-ph"
DEFAULT_OFFER_KEYWORDS = (
    "fast radio burst",
    "frb",
    "pulsar",
    "magnetar",
    "neutron star",
    "white dwarf",
    "black hole",
    "gravitational wave",
    "gamma-ray burst",
    "supernova",
    "kilonova",
    "transient",
    "exoplanet",
    "galaxy",
    "quasar",
    "agn",
    "cosmology",
    "dark matter",
    "star formation",
    "machine learning",
)
MAX_OFFER_TAGS      = 5
MAX_OFFER_TAG_CHARS = 24
# /arxiv feedback 认的判断写法
VERDICTS = {
    "相关"        : "relevant",
    "relevant"  : "relevant",
    "不相关"       : "irrelevant",
    "irrelevant": "irrelevant",
}


# ============================================================
# 进程内状态
# ============================================================

# 定时检查占用一个业务日的最长时间（秒）
_CLAIM_SECONDS = 3600

_daily_result: tuple[tuple[object, ...], list[dict[str, Any]]] | None = None
_INFERENCE_LOCK                                                       = asyncio.Lock()
_STATUS_LOCK                                                          = threading.Lock()


def _list_description(context: PluginContextProtocol, source_date: str | None) -> str:
    """说明今天的日期以及 arXiv 列表实际对应的日期。"""

    today = now_in_configured_timezone(context).date()
    if source_date is None:
        return "arXiv 当前最新列表（日期未能确认）"
    if source_date == today.isoformat():
        return f"今天是 {today}"
    return f"今天是 {today}，arXiv 当前最新列表日期为 {source_date}"


def _check_arxiv_update_date() -> str | None:
    """在工作线程中连同可选抓取依赖一起导入；测试或禁用路径无需提前导入。"""

    from .arxiv_today import check_arxiv_update_date

    return check_arxiv_update_date()


async def init(context: PluginContextProtocol) -> None:
    """新一代插件加载时清空进程内缓存。"""

    del context
    global _daily_result
    _daily_result = None
    log.info(LogEvent("plugin.initialized"))


# ============================================================
# 主处理函数
# ============================================================


async def handle(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    """命令处理入口"""
    raw_args = request.args.strip()
    subcommand, rest = resolve_context_subcommand(context, "arxiv_filter.arxiv", raw_args)
    if subcommand == "feedback":
        return await _record_feedback(context, rest)

    # 只接受空参数或单独的 help；--date 这类未声明选项不能被当成空参数执行筛选。
    if raw_args:
        if subcommand == "help":
            return segments(_HELP_TEXT)
        unknown = bounded_external_text(raw_args, max_chars=32, suffix="…")
        return command_result(f"未知命令: {unknown}\n输入 /arxiv help 查看帮助", "error")

    # 读不到列表的真实发布日期时不能用本地日期冒充
    try:
        source_date = await run_sync(_check_arxiv_update_date)
    except Exception as exc:
        log_public_error(context, exc, component="arxiv_filter.source_date")
        source_date = None
    message, papers = await _run_filter(context, source_date, allow_codex_sidecar=True)
    return command_result(message, "completed" if papers is not None else "error")


async def _record_feedback(context: PluginContextProtocol, args: str) -> Segments:
    """``/arxiv feedback <序号|arXiv 编号> <相关|不相关>``：给筛出的一篇论文记一条这里的反馈。

    私聊里记在这个人的反馈里，群里记在这个群的；原话是发起人这次说的话（agent 代办时 Core 交来的
    ``request_texts``），自己发命令时是命令参数。之后每天递给这里的论文按这些反馈重排。
    """

    parts   = args.split()
    verdict = VERDICTS.get(parts[1].casefold()) if len(parts) == 2 else None
    if verdict is None:
        return command_result("用法: /arxiv feedback <序号或 arXiv 编号> <相关|不相关>", "error")
    data_dir = Path(context.data_dir)
    paper    = await run_sync(feedback.find_candidate, data_dir, parts[0])
    if paper is None:
        return command_result(
            f"没找到 {parts[0][:32]}：序号按最近一天的推荐列表数，编号只认筛出过的论文。", "error"
        )

    scope = context.principal.scope
    said  = context.request_texts
    entry = {
        "arxiv_id": paper["arxiv_id"],
        "title"   : paper["title"],
        "verdict" : verdict,
        "at"      : time.time(),
        "words"   : said[-1] if said else args,
    }
    await run_sync(feedback.record_feedback, data_dir, scope, entry)
    log.info(LogEvent("feedback.recorded", scope=scope, verdict=verdict))
    judged = "相关" if verdict == "relevant" else "不相关"
    return command_result(f"记下了：《{paper['title']}》{judged}。之后递给这里的论文会按反馈重排。")


async def feedback_summary(
    payload: dict[str, Any], context: PluginContextProtocol
) -> dict[str, Any]:
    """``arxiv.feedback``：调用方的用户主体所在范围记了几篇相关、几篇不相关。"""

    del payload
    return await run_sync(feedback.verdict_counts, Path(context.data_dir), context.principal.scope)


def migrate_owner(migration: OwnerMigration, *, context: PluginContextProtocol) -> int:
    return feedback.migrate_owner(context.data_dir, migration)


async def forget(scope: str, context: PluginContextProtocol) -> None:
    """Core 的忘掉一个范围（``plugin.json`` 的 ``forget``）：删掉这本账的论文反馈。"""

    await run_sync(feedback.forget, Path(context.data_dir), scope)
    log.info(LogEvent("feedback.forgotten", scope=scope))


async def shutdown(context: PluginContextProtocol) -> None:
    global _daily_result
    tasks: BackgroundTasks | None = context.state.pop("arxiv_background_tasks", None)
    if tasks is not None:
        await tasks.close()
    async with _INFERENCE_LOCK:
        _daily_result = None


async def scheduled_check(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    """定时检查 arXiv 是否更新"""
    return await scheduled_broadcast(
        context, await _check_arxiv_update(context, is_final_check=False)
    )


async def scheduled_final_check(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    """当日最后一次检查，如果仍未更新则发送停更通知"""
    return await scheduled_broadcast(
        context, await _check_arxiv_update(context, is_final_check=True)
    )


async def _run_filter(
    context: PluginContextProtocol, source_date: str | None, *, allow_codex_sidecar: bool
) -> tuple[Segments, list[dict[str, Any]] | None]:
    """返回消息和候选论文。模型不可用时保留部署提示，定时任务稍后重试。"""

    try:
        from .inference.runner import todays_positive_papers
    except ImportError as exc:
        # 缺少可选的推理依赖：功能不可用，用户回复里会提示安装。
        log.warning(LogEvent("inference.load_failed", missing_dependencies=True, error=exc))
        return segments(_LOAD_FAILED_TEXT), None
    except Exception as exc:
        log_public_error(context, exc, component="arxiv_filter.load_inference")
        return segments(_LOAD_FAILED_TEXT), None

    key = (source_date, os.environ.get("ARXIV_MODEL_PATH"), load_plugin_config())

    async def infer() -> list[dict[str, Any]] | None:
        """每次只保留一份已确认日期的成功结果；调用方取消后算完的结果同样留给下一次。"""

        global _daily_result
        found = await run_sync(todays_positive_papers)
        if source_date and found is not None:
            _daily_result = (key, found)
        return found

    async with _INFERENCE_LOCK:
        if source_date and _daily_result is not None and _daily_result[0] == key:
            papers: list[dict[str, Any]] | None = _daily_result[1]
        else:
            papers = await await_owned(infer())
    if papers is None:
        raise RuntimeError("arXiv listing has no papers")
    if not papers:
        log.info(LogEvent("filter.no_positives"))
        return segments(
            f"📚 {_list_description(context, source_date)}，暂时没有发现感兴趣的论文。"
        ), []

    if source_date is not None:
        # 当天的候选和分数落盘：/arxiv feedback 按序号或编号从这里找论文。
        await run_sync(feedback.save_candidates, Path(context.data_dir), source_date, papers)
        if allow_codex_sidecar:
            links = [f"{ARXIV_ABS_URL_PREFIX}{paper['arxiv_id']}" for paper in papers]
            schedule_codex_summary(context, date=source_date, links=links)
    header = f"📚 {_list_description(context, source_date)}，以下是你可能感兴趣的论文：\n"
    return segments(header + format_papers(papers)), papers


_LOAD_FAILED_TEXT = (
    '⚠️ 无法加载 AI 模型或依赖，请检查模型配置；缺少依赖时请运行 pip install "xiaoqing[arxiv-ml]"。'
)
_HELP_TEXT = """
📚 **arXiv 论文筛选**

基于 AI 模型自动筛选今日感兴趣的 arXiv 论文

**使用方法:**
• /arxiv - 获取今日筛选的论文
• /arxiv help - 显示帮助信息
• /arxiv feedback <序号或 arXiv 编号> <相关|不相关> - 给筛出的一篇论文记反馈，之后递给这里的论文按反馈重排

**功能特点:**
- 自动识别 Transformer、k-NN 或多兴趣模型
- 自动获取最新论文
- 根据研究兴趣推荐

输入 /arxiv 查看今日推荐论文
""".strip()


# ============================================================
# 状态管理
# ============================================================


def _load_update_status(data_dir: Path) -> dict[str, Any]:
    """读调度投递状态；读不懂时抛出，调用方停止本次检查，避免把已送达的列表再次广播。"""

    try:
        status: dict[str, Any] = json.loads((data_dir / "update_status.json").read_text("utf-8"))
    except FileNotFoundError:
        return {}
    return status


def _mark_sent_today(
    data_dir: Path, business_date: str, offers_answered: bool, papers: list[dict[str, Any]]
) -> None:
    """保存业务日和待补递的候选，调用方在保存完成后释放当日占用。"""

    status = (
        {
            "last_sent_date": business_date,
            "last_sent_time": datetime.datetime.now(datetime.UTC).isoformat(),
        }
        if offers_answered
        else {"offers_pending_date": business_date, "papers": papers}
    )
    with _STATUS_LOCK:
        # 跨午夜的旧回执不能覆盖新业务日或已完成的当日记录；ISO 日期的字符串序就是日期序。
        previous = _load_update_status(data_dir)
        sent     = previous.get("last_sent_date") or ""
        pending  = previous.get("offers_pending_date") or ""
        if max(sent, pending) > business_date or sent == business_date:
            return
        atomic_write_text(
            data_dir / "update_status.json", json.dumps(status, ensure_ascii=False, indent=2)
        )


def _track_delivery(
    message: Segments,
    papers: list[dict[str, Any]],
    data_dir: Path,
    business_date: str,
    offers_answered: bool,
    claimed_days: dict[str, float],
) -> DeliverySegments:
    """送达和结果未知都记入当日状态，明确失败留待下一次检查；回执结算后释放当日占用。"""

    # 回执到达时插件执行作用域可能已经结束，状态落盘由独立线程完成。
    async def commit() -> None:
        try:
            await to_thread_owned(
                _mark_sent_today, data_dir, business_date, offers_answered, papers
            )
        finally:
            claimed_days.pop(business_date, None)

    def rollback() -> None:
        claimed_days.pop(business_date, None)

    receipt = DeliveryReceipt(commit=commit, unknown=commit, rollback=rollback)
    return DeliverySegments(message, receipt)


# ============================================================
# 主动素材
# ============================================================


async def _offer_scopes(context: PluginContextProtocol) -> list[str]:
    """论文递进哪些账本：这次推送的会话、部署配置 ``plugins.arxiv_filter.offer_scopes`` 写的范围、
    给过论文反馈的范围，去重后按这个顺序。"""

    options = context.get_settings_snapshot().plugin_config("arxiv_filter")
    listed  = options.get("offer_scopes", ())
    entries = listed if isinstance(listed, (list, tuple)) else ()  # 配置快照里的列表是元组
    scopes  = [target.scope for target in context.principal.delivery_targets]
    scopes += [entry for entry in entries if isinstance(entry, str) and feedback.valid_scope(entry)]
    scopes += await run_sync(feedback.feedback_scopes, Path(context.data_dir))
    return list(dict.fromkeys(scopes))


def _pick_papers(
    data_dir: Path, papers: list[dict[str, Any]], scopes: list[str], knn_path: str
) -> dict[str, list[dict[str, Any]]]:
    """每本账递哪几篇：按原分数从高到低，有反馈的再按这本账的反馈重排，各取前几篇。

    重排要可选的推理依赖和 k-NN 模型目录；缺了时这本账按原分数，记一条警告。
    """

    by_score = sorted(papers, key=lambda paper: -paper["score"])
    picks: dict[str, list[dict[str, Any]]] = {}
    for scope in scopes:
        notes  = feedback.read_feedback(data_dir, scope)
        ranked = by_score
        if notes:
            try:
                rerank = importlib.import_module(f"{__package__}.inference.rerank").rerank
                ranked = rerank(by_score, notes, knn_path)
            except Exception as exc:
                log.warning(LogEvent("offer.rerank_failed", scope=scope, error=exc))
        picks[scope] = ranked[:PAPERS_PER_SCOPE]
    return picks


def _offer_keywords(context: PluginContextProtocol) -> list[str]:
    options = context.get_settings_snapshot().plugin_config("arxiv_filter")
    entries = options.get("offer_keywords", DEFAULT_OFFER_KEYWORDS)
    if not isinstance(entries, (list, tuple)):
        return []
    words = (entry.strip().lower() for entry in entries if isinstance(entry, str))
    return [word for word in words if 0 < len(word) <= MAX_OFFER_TAG_CHARS]


def _paper_offer(
    scope: str, paper: dict[str, Any], source_date: str, now: float, keywords: list[str]
) -> dict[str, Any]:
    """一篇论文递进账本的载荷：去重键是 arXiv 编号，原文只有日期、标题和链接；``tags`` 是领域加上
    ``keywords`` 里在标题中出现的那些，至多 ``MAX_OFFER_TAGS`` 个。"""

    link = f"{ARXIV_ABS_URL_PREFIX}{paper['arxiv_id']}"
    hits = [
        word
        for word in keywords
        if re.search(rf"\b{re.escape(word)}s?\b", paper["title"], re.IGNORECASE)
    ]
    return {
        "scope"     : scope,
        "kind"      : "paper",
        "title"     : paper["title"][:OFFER_TITLE_CHARS],
        "dedupe_key": paper["arxiv_id"],
        "source_ref": link,
        "detail"    : f"{source_date} 的 arXiv astro-ph 新论文\n标题：{paper['title']}\n链接：{link}",
        "tags"      : [OFFER_FIELD_TAG, *hits][:MAX_OFFER_TAGS],
        "expires_at": now + PAPER_FRESH_SECONDS,
    }


async def _offer_papers(
    context: PluginContextProtocol, source_date: str, papers: list[dict[str, Any]]
) -> bool:
    """把当天筛出的论文递进 ``_offer_scopes`` 列出的账本，每本按自己的反馈重排后递前
    ``PAPERS_PER_SCOPE`` 篇；返回每一条是不是都得到了账本的答复。

    收下、带 ``reason`` 的拒收（关着、重复、过期、到了上限）和载荷写错的 ``error`` 都是答复：同样的载荷
    再递一次也是同样的结果。补递期间账本暂退时返回 False。账本在、
    这次超时或出错时 ``offer_material`` 返回 None，这一条没答复；重递时收下过的账本回 ``duplicate``，
    不会多出一条。出错只记日志、算没答复，推送照常。
    """

    if not has_companion(context):
        return False
    try:
        scopes   = await _offer_scopes(context)
        knn_path = load_plugin_config().get("model", {}).get("knn_path", "best_model_knn")
        picks    = await run_sync(_pick_papers, Path(context.data_dir), papers, scopes, knn_path)
        keywords = _offer_keywords(context)
        now      = time.time()
        answers  = [
            await offer_material(context, _paper_offer(scope, paper, source_date, now, keywords))
            for scope, chosen in picks.items()
            for paper in chosen
        ]
    except Exception as exc:
        log_public_error(context, exc, component="arxiv_filter.offer_papers")
        return False
    return None not in answers


# ============================================================
# arXiv 更新检查
# ============================================================


async def _check_arxiv_update(
    context: PluginContextProtocol, is_final_check: bool = False
) -> Segments:
    """按配置时区检查。列表交由回执确认，待补递的素材只读取当日快照。"""
    principal   = context.principal
    offers_only = principal.kind == "scheduled_system" and not principal.delivery_targets
    if offers_only and not await _offer_scopes(context):
        return []
    data_dir = Path(context.data_dir)
    today    = now_in_configured_timezone(context).date().isoformat()
    # 占用的业务日（占用时刻）：正在检查，或列表已交出去还在等送达回执，超过 1 小时的占用视为遗留。
    # 同一天只让一个检查者进入发送路径；先占用再读状态，占用和检查之间没有 await。
    claimed_days: dict[str, float] = context.state.setdefault("arxiv_claimed_days", {})
    if time.monotonic() - claimed_days.get(today, -_CLAIM_SECONDS) < _CLAIM_SECONDS:
        return []
    claimed_days[today] = time.monotonic()
    claimed             = True
    try:
        try:
            status = await run_sync(_load_update_status, data_dir)
        except Exception as exc:
            log_public_error(context, exc, component="arxiv_filter.claim_delivery")
            return []
        if status.get("last_sent_date") == today:
            return []
        if status.get("offers_pending_date") == today:
            if not has_companion(context):
                return []
            papers   = status["papers"]
            answered = await _offer_papers(context, today, papers)
            if answered:
                await run_sync(_mark_sent_today, data_dir, today, True, papers)
            return []

        try:
            source_date = await run_sync(_check_arxiv_update_date)
        except Exception as exc:
            log_public_error(context, exc, component="arxiv_filter.check_date")
            return []
        if source_date != today:
            if offers_only or not is_final_check:
                return []
            message = segments(f"📚 arXiv 今日（{today}）暂未更新，可能稍后更新或今日停更。")
            papers, answered = [], True
        else:
            try:
                message, papers = await _run_filter(
                    context, today, allow_codex_sidecar=not offers_only
                )
            except Exception as exc:
                raise ScheduledBroadcastError from exc
            if papers is None:
                return message
            answered = not has_companion(context) or await _offer_papers(context, today, papers)
            if offers_only:
                await run_sync(_mark_sent_today, data_dir, today, answered, papers)
                return []

        tracked = _track_delivery(message, papers, data_dir, today, answered, claimed_days)
        claimed = False  # 此后占用随发送回执一起释放。
        return tracked
    finally:
        if claimed:
            claimed_days.pop(today, None)


def schedule_codex_summary(context: PluginContextProtocol, *, date: str, links: list[str]) -> None:
    """在后台把当天的论文交给 Codex 写摘要；Core 没有发出这项能力时不交。"""

    service = context.capabilities.services.get("codex.enqueue_arxiv_summary")
    if service is None:
        log.info(LogEvent("codex_summary.skip", reason_code="capability_unavailable"))
        return

    async def _runner() -> None:
        try:
            log.info(
                LogEvent(
                    "codex_summary.enqueue",
                    date    = date,
                    links   = len(links),
                    targets = len(context.principal.delivery_targets),
                )
            )
            # 返回值是给用户看的中文结果；新任务的任务号由 codex 插件的 summary.queued 记录。
            await service({"date": date, "links": links})
            log.info(LogEvent("codex_summary.enqueued"))
        except Exception as exc:
            log_public_error(context, exc, component="arxiv_filter.codex_enqueue")

    tasks: BackgroundTasks = context.state.setdefault("arxiv_background_tasks", BackgroundTasks())
    tasks.spawn(_runner())
