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
from collections.abc import Callable, Mapping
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
from core.shared.constants import now_in_configured_timezone
from core.shared.lifecycle import DeferredCancellation, await_owned_task, to_thread_owned
from core.shared.log import LogEvent
from core.shared.text import bounded_external_text

from . import feedback
from .utils import (
    ARXIV_ABS_URL_PREFIX,
    NO_PAPERS_MARKER,
    NO_POSITIVES_MARKER,
    POSITIVE_HEADER_PREFIX,
    load_plugin_config,
    parse_positives,
)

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
# 模块加载
# ============================================================

InferenceFunction = Callable[..., str]

_inference_func: InferenceFunction | None              = None
_daily_result  : tuple[tuple[object, ...], str] | None = None
_INFERENCE_LOCK                                        = asyncio.Lock()
_STATUS_LOCK                                           = threading.Lock()


def _list_description(context: PluginContextProtocol, source_date: str | None) -> str:
    """说明今天的日期以及 arXiv 列表实际对应的日期。"""

    today = now_in_configured_timezone(context).date()
    if source_date is None:
        return "arXiv 当前最新列表（日期未能确认）"
    if source_date == today.isoformat():
        return f"今天是 {today}"
    return f"今天是 {today}，arXiv 当前最新列表日期为 {source_date}"


def _classify_inference_text(text: str) -> str:
    """按推理入口的文本约定归类：papers / no_positive_predictions / no_papers / unknown。"""

    if POSITIVE_HEADER_PREFIX in text:
        return "papers"
    if NO_POSITIVES_MARKER in text:
        return "no_positive_predictions"
    if NO_PAPERS_MARKER in text:
        return "no_papers"
    return "unknown"


def _check_arxiv_update_date() -> Any:
    """在工作线程中连同可选抓取依赖一起导入；测试或禁用路径无需提前导入。"""

    return importlib.import_module(f"{__package__}.arxiv_today").check_arxiv_update_date()


def _normalize_source_date(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    try:
        parsed = datetime.date.fromisoformat(cleaned)
    except ValueError:
        return None
    return cleaned if parsed.isoformat() == cleaned else None


async def _latest_arxiv_source_date(context: PluginContextProtocol) -> str | None:
    """读取 arXiv 当前列表的真实发布日期；失败时禁止用本地日期冒充。"""

    try:
        raw_date = await run_sync(_check_arxiv_update_date)
    except Exception as exc:
        log_public_error(context, exc, component="arxiv_filter.source_date")
        return None
    source_date = _normalize_source_date(raw_date)
    if raw_date is not None and source_date is None:
        log.warning(LogEvent("source_date.invalid"))
    return source_date


def _load_inference(context: PluginContextProtocol | None = None) -> InferenceFunction | None:
    """首次调用时导入推理模块并缓存推理函数；缺少依赖时返回 None。"""
    global _inference_func

    if _inference_func is not None:
        log.debug(LogEvent("inference.cached"))
        return _inference_func

    log.info(LogEvent("inference.loading"))

    try:
        from .inference.runner import get_positive_arxiv_today_as_string

        _inference_func = get_positive_arxiv_today_as_string
        log.info(LogEvent("inference.loaded"))
        return _inference_func
    except ImportError as exc:
        # 缺少可选的推理依赖：功能不可用，用户回复里会提示安装。
        log.warning(LogEvent("inference.load_failed", missing_dependencies=True, error=exc))
        return None
    except Exception as exc:
        log_public_error(context, exc, component="arxiv_filter.load_inference")
        return None


async def init(context: PluginContextProtocol) -> None:
    """新一代插件加载时清空进程内缓存，下次调用重新加载推理模块。"""

    del context
    global _inference_func, _daily_result
    _inference_func = None
    _daily_result   = None
    log.info(LogEvent("plugin.initialized"))


# ============================================================
# 主处理函数
# ============================================================


async def handle(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    """命令处理入口"""
    raw_args = request.args.strip()
    parts = raw_args.split(maxsplit=1)
    if parts and parts[0].casefold() in {"feedback", "反馈"}:
        return await _record_feedback(context, parts[1] if len(parts) == 2 else "")

    # 只接受空参数或单独的 help；--date 这类未声明选项不能被当成空参数执行筛选。
    if raw_args:
        if raw_args.lower() in {"help", "帮助"}:
            return segments(_HELP_TEXT)
        unknown = bounded_external_text(raw_args, max_chars=32, suffix="…")
        return command_result(f"未知命令: {unknown}\n输入 /arxiv help 查看帮助", "error")

    source_date = await _latest_arxiv_source_date(context)
    message, _papers = await _run_filter(
        context,
        allow_codex_sidecar=context.capabilities.services.get("codex.enqueue_arxiv_summary")
        is not None,
        source_date=source_date,
    )
    return command_result(message, "completed" if _papers is not None else "error")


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
    tasks = context.state.pop("arxiv_background_tasks", set())
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    async with _INFERENCE_LOCK:
        _daily_result = None


def _scheduled_without_delivery_targets(context: PluginContextProtocol) -> bool:
    principal = context.principal
    return principal.kind == "scheduled_system" and not principal.delivery_targets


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
    context: PluginContextProtocol,
    *,
    allow_codex_sidecar: bool = False,
    source_date: str | None   = None,
) -> tuple[Segments, list[dict[str, Any]] | None]:
    """返回消息和候选论文。模型不可用时保留部署提示，定时任务稍后重试。"""
    if source_date is not None:
        source_date = _normalize_source_date(source_date)
        if source_date is None:
            raise ValueError("source_date must be an ISO calendar date")

    # 加载配置
    config       = load_plugin_config()
    model_config = config.get("model", {})
    if not isinstance(model_config, Mapping):
        raise ValueError("arxiv_filter model config must be a JSON object")
    environment_model_path = os.environ.get("ARXIV_MODEL_PATH", "").strip()
    configured_model_path  = environment_model_path or model_config.get("path", "best_model")
    if not isinstance(configured_model_path, str) or not configured_model_path.strip():
        raise ValueError("arxiv_filter model.path must be a non-empty string")
    configured_model_path = configured_model_path.strip()

    # 加载推理函数
    inference = _load_inference(context=context)
    if inference is None:
        return segments(
            '⚠️ 无法加载 AI 模型或依赖，请检查模型配置；缺少依赖时请运行 pip install "xiaoqing[arxiv-ml]"。'
        ), None

    # 每次只保留一份已确认日期的成功结果；取消时等本次计算结束再释放锁。
    global _daily_result
    key = (source_date, configured_model_path, config, inference)
    async with _INFERENCE_LOCK:
        if source_date and _daily_result is not None and _daily_result[0] == key:
            arxiv_text = _daily_result[1]
        else:
            pending = asyncio.create_task(run_sync(inference, model_path=configured_model_path))
            cancellation = DeferredCancellation()
            try:
                arxiv_text = await await_owned_task(pending, cancellation)
                if not isinstance(arxiv_text, str):
                    raise TypeError("arXiv inference must return text")
                if source_date and _classify_inference_text(arxiv_text) in {
                    "papers",
                    "no_positive_predictions",
                }:
                    _daily_result = (key, arxiv_text)
            finally:
                cancellation.raise_if_requested()
    result_kind = _classify_inference_text(arxiv_text)
    if result_kind == "no_positive_predictions":
        log.info(LogEvent("filter.no_positives"))
        return segments(
            f"📚 {_list_description(context, source_date)}，暂时没有发现感兴趣的论文。"
        ), []
    if result_kind != "papers":
        raise RuntimeError("arXiv inference did not return a usable paper list")

    header = f"📚 {_list_description(context, source_date)}，以下是你可能感兴趣的论文：\n"
    papers = parse_positives(arxiv_text)
    if source_date is not None:
        # 当天的候选和分数落盘：/arxiv feedback 按序号或编号从这里找论文。
        await run_sync(feedback.save_candidates, Path(context.data_dir), source_date, papers)
        if allow_codex_sidecar:
            try:
                schedule_codex_summary(
                    context, date=source_date, links=extract_arxiv_links(arxiv_text)
                )
            except Exception as exc:
                log_public_error(context, exc, component="arxiv_filter.codex_sidecar")
    return segments(header + arxiv_text), papers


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


def _get_status_file_path(data_dir: str | Path) -> Path:
    """在 Core 分配的数据目录内读取和写入定时投递状态。"""
    path = Path(data_dir)
    path.mkdir(parents=True, exist_ok=True)
    return path / "update_status.json"


class _StatusFileError(RuntimeError):
    """持久投递状态不可可信读取，调用方必须停止自动广播。"""


def _validate_update_status(payload: object) -> dict[str, object]:
    """状态损坏时停止检查，避免将已送达的列表再次广播。"""
    if not isinstance(payload, dict):
        raise _StatusFileError("arXiv 状态文件根节点必须是 JSON 对象")
    for key in ("last_sent_date", "offers_pending_date", "last_sent_time"):
        value = payload.get(key)
        if value is None:
            continue
        parse = (
            datetime.datetime.fromisoformat
            if key == "last_sent_time"
            else datetime.date.fromisoformat
        )
        try:
            parse(value)
        except (ValueError, TypeError) as exc:
            raise _StatusFileError(f"arXiv 状态中的 {key} 无效") from exc
    return payload


def _load_update_status(data_dir: str | Path) -> dict[str, object]:
    try:
        return _validate_update_status(
            json.loads(_get_status_file_path(data_dir).read_text(encoding="utf-8"))
        )
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise _StatusFileError("无法读取 arXiv 投递状态") from exc


def _should_send_today(data_dir: str | Path, business_date: str) -> bool:
    """按调用方已经解析好的配置时区日期检查发送状态。"""

    return _load_update_status(data_dir).get("last_sent_date") != business_date


def _claim_path(data_dir: str | Path, business_date: str) -> Path:
    return _get_status_file_path(data_dir).with_name(f"claim-{business_date}")


def _claim_send_today(data_dir: str | Path, business_date: str) -> bool:
    """用 O_EXCL 创建当日 claim 文件，保证同一业务日只有一个检查者进入发送路径；超过 1 小时的 claim 视为遗留。"""

    with _STATUS_LOCK:
        if not _should_send_today(data_dir, business_date):
            return False
        path = _claim_path(data_dir, business_date)
        try:
            path.touch(exist_ok=False)
        except FileExistsError:
            try:
                if time.time() - path.stat().st_mtime <= 3600:
                    return False
                path.unlink()
                path.touch(exist_ok=False)
            except OSError:
                return False
        return True


def _release_claim(data_dir: str | Path, business_date: str) -> None:
    _claim_path(data_dir, business_date).unlink(missing_ok=True)


def _mark_sent_today(
    data_dir: str | Path,
    business_date: str,
    offers_answered: bool,
    papers: list[dict[str, Any]] | None = None,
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
        # 跨午夜的旧回执不能覆盖新业务日或已完成的当日记录。
        previous = _load_update_status(data_dir)
        day      = datetime.date.fromisoformat(business_date)
        for key in ("last_sent_date", "offers_pending_date"):
            recorded = previous.get(key)
            if isinstance(recorded, str):
                previous_day = datetime.date.fromisoformat(recorded)
                if previous_day > day or (key == "last_sent_date" and previous_day == day):
                    return
        atomic_write_text(
            _get_status_file_path(data_dir), json.dumps(status, ensure_ascii=False, indent=2)
        )


def _track_delivery(
    message: Segments,
    papers: list[dict[str, Any]],
    data_dir: str | Path,
    business_date: str,
    offers_answered: bool,
) -> DeliverySegments:
    """送达和结果未知都记入当日状态，明确失败留待下一次检查。"""

    # 回执到达时插件执行作用域可能已经结束，状态落盘由独立线程完成。
    def finish(delivered: bool) -> None:
        try:
            if delivered:
                _mark_sent_today(data_dir, business_date, offers_answered, papers)
        finally:
            _release_claim(data_dir, business_date)

    async def commit() -> None:
        await to_thread_owned(finish, True)

    receipt = DeliveryReceipt(
        expected_actions = 1,
        commit           = commit,
        unknown          = commit,
        rollback         = lambda: to_thread_owned(finish, False),
    )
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
    offers_only = _scheduled_without_delivery_targets(context)
    if offers_only and not await _offer_scopes(context):
        return []
    data_dir     = Path(context.data_dir)
    today        = now_in_configured_timezone(context).date().isoformat()
    cancellation = DeferredCancellation()
    claimed      = False
    try:
        try:
            claim   = asyncio.create_task(run_sync(_claim_send_today, data_dir, today))
            claimed = await await_owned_task(claim, cancellation)
        except Exception as exc:
            log_public_error(context, exc, component="arxiv_filter.claim_delivery")
            return []
        cancellation.raise_if_requested()
        if not claimed:
            return []

        status = await run_sync(_load_update_status, data_dir)
        if status.get("offers_pending_date") == today:
            if not has_companion(context):
                return []
            papers = status.get("papers")
            if not isinstance(papers, list):
                raise _StatusFileError("待补递的论文快照无效")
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
                    context, allow_codex_sidecar=not offers_only, source_date=today
                )
            except Exception as exc:
                raise ScheduledBroadcastError from exc
            if papers is None:
                return message
            answered = not has_companion(context) or await _offer_papers(context, today, papers)
            if offers_only:
                await run_sync(_mark_sent_today, data_dir, today, answered, papers)
                return []

        tracked = _track_delivery(message, papers, data_dir, today, answered)
        claimed = False  # 此后占用随发送回执一起释放。
        return tracked
    finally:
        if claimed:
            await await_owned_task(
                asyncio.create_task(run_sync(_release_claim, data_dir, today)), cancellation
            )
        cancellation.raise_if_requested()


_ARXIV_ABS_LINK_RE = re.compile(r"https://arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5})(?:v\d+)?")


def extract_arxiv_links(text: str) -> list[str]:
    links: list[str] = []
    for match in _ARXIV_ABS_LINK_RE.finditer(text):
        links.append(f"{ARXIV_ABS_URL_PREFIX}{match.group(1)}")
    return list(dict.fromkeys(links))


def schedule_codex_summary(
    context: PluginContextProtocol, *, date: str, links: list[str]
) -> asyncio.Task[None] | None:
    if not links:
        log.info(LogEvent("codex_summary.skip", reason_code="no_links", date=date))
        return None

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
            service = context.capabilities.services.get("codex.enqueue_arxiv_summary")
            if service is None:
                log.warning(LogEvent("codex_summary.skip", reason_code="capability_unavailable"))
                return
            # 返回值是给用户看的中文结果；新任务的任务号由 codex 插件的 summary.queued 记录。
            await service({"date": date, "links": links})
            log.info(LogEvent("codex_summary.enqueued"))
        except Exception as exc:
            log_public_error(context, exc, component="arxiv_filter.codex_enqueue")

    tasks = context.state.setdefault("arxiv_background_tasks", set())
    task  = asyncio.create_task(_runner())
    tasks.add(task)
    task.add_done_callback(tasks.discard)
    return task
