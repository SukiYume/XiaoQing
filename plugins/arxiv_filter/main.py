"""arXiv 论文筛选插件：统一调度 Transformer、k-NN 与多兴趣模型。

每天定时推送列表之后（没有广播群时不推送、照样筛选），把当天筛出的论文递进相关的主动素材账本：
每本账（一个人或一个群）按自己的论文反馈重排，递排在最前的几篇。反馈由 ``/arxiv feedback`` 记下，
按人按群分开存；``arxiv.feedback`` 把调用方所在范围的反馈条数交给 ``/companion status``，忘掉一个
范围时删掉它的反馈文件。
"""

import asyncio
import datetime
import hashlib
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

from core.clock import now_in_configured_timezone
from core.delivery import DeliveryReceipt, DeliverySegments
from core.lifecycle import DeferredCancellation, await_owned_task
from core.log import LogEvent
from core.plugin_base import (
    PluginContextProtocol,
    Segments,
    atomic_write_text,
    bounded_external_text,
    has_companion,
    offer_material,
    run_sync,
    segments,
)
from core.public_errors import log_public_error, public_error_response

from . import feedback
from .codex_summary import schedule_codex_summary_from_filter_result
from .utils import (
    ARXIV_ABS_URL_PREFIX,
    ARXIV_ID_RE,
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

_inference_func : InferenceFunction | None                           = None
_FILTER_CACHE   : dict[tuple[str, str, str, InferenceFunction], str] = {}
_FILTER_INFLIGHT: dict[
    tuple[str, str, str, InferenceFunction],
    asyncio.Task[str],
] = {}
_FILTER_LOCK                                           = asyncio.Lock()
_STATUS_LOCK                                           = threading.Lock()
_MODEL_FINGERPRINT_REFRESH_SECONDS                     = 60.0
_MODEL_FINGERPRINT_CACHE: dict[str, tuple[float, str]] = {}
_MODEL_FINGERPRINT_LOCK                                = asyncio.Lock()


class FilterResult(list[dict[str, Any]]):
    """携带显式筛选结果的消息段，供定时投递决定提交还是重试。

    ``papers`` 是筛出的论文 ``{"arxiv_id", "title", "score"}``，只在 ``outcome`` 为 ``papers`` 时非空。
    """

    def __init__(
        self,
        values: Segments,
        *,
        succeeded: bool,
        outcome: str,
    ) -> None:
        if type(succeeded) is not bool:
            raise TypeError("succeeded must be a boolean")
        if not isinstance(outcome, str) or not outcome:
            raise ValueError("outcome must be a non-empty string")
        super().__init__(values)
        self.succeeded                    = succeeded
        self.outcome                      = outcome
        self.papers: list[dict[str, Any]] = []


def _filter_result(payload: Any, *, succeeded: bool, outcome: str) -> FilterResult:
    return FilterResult(list(segments(payload)), succeeded=succeeded, outcome=outcome)


def _failure(
    context: PluginContextProtocol, exc: BaseException, component: str, outcome: str
) -> FilterResult:
    """失败结果：记录日志并只向用户展示公开错误文本。"""

    return _filter_result(
        public_error_response(context, exc, component=component),
        succeeded = False,
        outcome   = outcome,
    )


def _list_description(context: PluginContextProtocol, source_date: str | None) -> str:
    """说明今天的日期以及 arXiv 列表实际对应的日期。"""

    today = _business_now(context).date()
    if source_date is None:
        return "arXiv 当前最新列表（日期未能确认）"
    if source_date == today.isoformat():
        return f"今天是 {today}"
    return f"今天是 {today}，arXiv 当前最新列表日期为 {source_date}"


def _configuration_fingerprint(config: Mapping[str, Any]) -> str:
    serialized = json.dumps(config, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _business_now(context: PluginContextProtocol | None = None) -> datetime.datetime:
    """按全局时区配置的当前时间；没有上下文时使用默认时区。"""

    return now_in_configured_timezone(context)


async def _cached_model_artifact_fingerprint(model_path: str) -> str:
    """返回按绝对模型路径受控刷新的目录指纹。

    模型目录通常在一次插件生命周期内保持不变。热路径在 60 秒窗口内完全复用
    已计算指纹，不重复递归 rglob/stat/hash；窗口到期后重新计算一次，因此在线替换
    模型仍能最终使当日结果缓存和后端对象缓存失效。插件初始化或强制重载会立即清空。
    """

    from .inference.shared import resolve_model_path, runtime_artifact_fingerprint

    resolved_path = str(Path(resolve_model_path(str(model_path))).resolve())
    now           = time.monotonic()
    cached        = _MODEL_FINGERPRINT_CACHE.get(resolved_path)
    if cached is not None and cached[0] > now:
        return cached[1]

    async with _MODEL_FINGERPRINT_LOCK:
        now    = time.monotonic()
        cached = _MODEL_FINGERPRINT_CACHE.get(resolved_path)
        if cached is not None and cached[0] > now:
            return cached[1]
        fingerprint = await run_sync(runtime_artifact_fingerprint, resolved_path)
        if not isinstance(fingerprint, str):
            raise TypeError("model artifact fingerprint must be text")
        expires_at = time.monotonic() + _MODEL_FINGERPRINT_REFRESH_SECONDS
        _MODEL_FINGERPRINT_CACHE[resolved_path] = (expires_at, fingerprint)
        for stale_path, (stale_expiry, _fingerprint) in list(_MODEL_FINGERPRINT_CACHE.items()):
            if stale_path != resolved_path and stale_expiry <= now:
                _MODEL_FINGERPRINT_CACHE.pop(stale_path, None)
        return fingerprint


async def _cached_inference(
    inference: InferenceFunction,
    model_path: str,
    config_fingerprint: str,
    source_date: str | None,
) -> str:
    """同一源列表日期、模型和配置只推理一次；并发请求共享同一个推理任务。"""

    artifact_fingerprint = await _cached_model_artifact_fingerprint(model_path)

    def run_inference() -> str:
        return inference(model_path=model_path, artifact_fingerprint=artifact_fingerprint)

    if source_date is None:
        result = await run_sync(run_inference)
        if not isinstance(result, str):
            raise TypeError("arXiv inference must return text")
        return result

    key = (source_date, artifact_fingerprint, config_fingerprint, inference)
    # arXiv 源列表日期是缓存语义的一部分。这样当天更新前读到的昨日列表不会污染
    # 更新后的同一业务日结果，同时也避免常驻进程无限保留旧列表。
    for stale_key in [candidate for candidate in _FILTER_CACHE if candidate[0] != source_date]:
        _FILTER_CACHE.pop(stale_key, None)
    cached = _FILTER_CACHE.get(key)
    if cached is not None:
        return cached
    async with _FILTER_LOCK:
        task = _FILTER_INFLIGHT.get(key)
        if task is None:
            task                  = asyncio.create_task(run_sync(run_inference))
            _FILTER_INFLIGHT[key] = task
    try:
        result = await asyncio.shield(task)
        if not isinstance(result, str):
            raise TypeError("arXiv inference must return text")
        # 只缓存明确成功的结果；抓取失败的文本进了当日缓存会挡住网络恢复后的重试。
        if _is_successful_inference(result):
            _FILTER_CACHE[key] = result
        return result
    finally:
        if task.done():
            async with _FILTER_LOCK:
                if _FILTER_INFLIGHT.get(key) is task:
                    _FILTER_INFLIGHT.pop(key, None)


def _classify_inference_text(text: str) -> str:
    """按推理入口的文本约定归类：papers / no_positive_predictions / no_papers / unknown。"""

    if POSITIVE_HEADER_PREFIX in text:
        return "papers"
    if NO_POSITIVES_MARKER in text:
        return "no_positive_predictions"
    if NO_PAPERS_MARKER in text:
        return "no_papers"
    return "unknown"


def _is_successful_inference(text: str) -> bool:
    """推理结果的成功契约：给出了正例列表，或明确确认没有正例。"""

    return _classify_inference_text(text) in {"papers", "no_positive_predictions"}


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
        log_public_error(
            context,
            exc,
            component="arxiv_filter.source_date",
        )
        return None
    source_date = _normalize_source_date(raw_date)
    if raw_date is not None and source_date is None:
        log.warning(LogEvent("source_date.invalid"))
    return source_date


def _load_inference(
    context: PluginContextProtocol | None = None,
) -> InferenceFunction | None:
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


def init(context: PluginContextProtocol | None = None) -> None:
    """新一代插件加载时清空进程内缓存，下次调用重新加载推理模块。"""

    del context
    global _inference_func
    _inference_func = None
    _FILTER_CACHE.clear()
    _MODEL_FINGERPRINT_CACHE.clear()
    log.info(LogEvent("plugin.initialized"))


# ============================================================
# 主处理函数
# ============================================================


async def handle(
    command: str,
    args: str,
    event: dict[str, Any],
    context: PluginContextProtocol,
) -> Segments:
    """命令处理入口"""
    del command
    try:
        raw_args = args.strip()
        parts = raw_args.split(maxsplit=1)
        if parts and parts[0].casefold() in {"feedback", "反馈"}:
            return await _record_feedback(context, parts[1] if len(parts) == 2 else "")

        # 只接受空参数或单独的 help；--date 这类未声明选项不能被当成空参数执行筛选。
        if raw_args:
            if raw_args.lower() in {"help", "帮助"}:
                return segments(_HELP_TEXT)
            unknown = bounded_external_text(
                raw_args,
                max_chars = 32,
                suffix    = "…",
            )
            return segments(f"未知命令: {unknown}\n输入 /arxiv help 查看帮助")

        source_date = await _latest_arxiv_source_date(context)
        return await _run_filter(
            context,
            allow_codex_sidecar = _codex_summary_granted(context),
            source_date         = source_date,
        )

    except Exception as exc:
        return public_error_response(context, exc, component="arxiv_filter.handle")


def _find_paper(days: list[list[dict[str, Any]]], ref: str) -> dict[str, Any] | None:
    """``ref`` 是序号时取最近一天列表里的第几篇；是 arXiv 编号或链接时在记下的每一天里找，新的在前。"""

    if ref.isdigit():
        latest = days[0] if days else []
        return latest[int(ref) - 1] if 1 <= int(ref) <= len(latest) else None
    wanted = ARXIV_ID_RE.search(ref)
    return next(
        (
            paper
            for day in days
            for paper in day
            if wanted is not None and paper["arxiv_id"] == wanted.group()
        ),
        None,
    )


async def _record_feedback(context: PluginContextProtocol, args: str) -> Segments:
    """``/arxiv feedback <序号|arXiv 编号> <相关|不相关>``：给筛出的一篇论文记一条这里的反馈。

    私聊里记在这个人的反馈里，群里记在这个群的；原话是发起人这次说的话（agent 代办时 Core 交来的
    ``request_texts``），自己发命令时是命令参数。之后每天递给这里的论文按这些反馈重排。
    """

    parts   = args.split()
    verdict = VERDICTS.get(parts[1].casefold()) if len(parts) == 2 else None
    if verdict is None:
        return segments("用法: /arxiv feedback <序号或 arXiv 编号> <相关|不相关>")
    data_dir = Path(context.data_dir)
    paper    = _find_paper(await run_sync(feedback.candidate_days, data_dir), parts[0])
    if paper is None:
        return segments(
            f"没找到 {parts[0][:32]}：序号按最近一天的推荐列表数，编号只认筛出过的论文。"
        )

    scope = context.principal.scope
    said  = getattr(context, "request_texts", ())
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
    return segments(f"记下了：《{paper['title']}》{judged}。之后递给这里的论文会按反馈重排。")


async def feedback_summary(
    payload: dict[str, Any], context: PluginContextProtocol
) -> dict[str, Any]:
    """``arxiv.feedback``：调用方的用户主体所在范围记了几篇相关、几篇不相关。"""

    del payload
    return await run_sync(feedback.verdict_counts, Path(context.data_dir), context.principal.scope)


async def forget(scope: str, context: PluginContextProtocol) -> None:
    """Core 的忘掉一个范围（``plugin.json`` 的 ``forget``）：删掉这本账的论文反馈。"""

    await run_sync(feedback.forget, Path(context.data_dir), scope)
    log.info(LogEvent("feedback.forgotten", scope=scope))


async def shutdown(context: PluginContextProtocol) -> None:
    tasks = list(_FILTER_INFLIGHT.values())
    state = getattr(context, "state", None)
    if isinstance(state, dict):
        background_tasks = state.get("arxiv_background_tasks", set())
        tasks.extend(background_tasks)
        background_tasks.clear()
    for task in set(tasks):
        task.cancel()
    if tasks:
        await asyncio.gather(*set(tasks), return_exceptions=True)
    _MODEL_FINGERPRINT_CACHE.clear()


def _codex_summary_granted(context: PluginContextProtocol) -> bool:
    """Core 只在此人此刻能用 ``/codex``（plugin.json 声明）时发出 Codex 摘要能力。"""

    capabilities = getattr(context, "capabilities", None)
    return getattr(capabilities, "codex_arxiv_summary", None) is not None


def _scheduled_without_delivery_targets(context: PluginContextProtocol) -> bool:
    principal = getattr(context, "principal", None)
    return bool(
        principal is not None
        and getattr(principal, "kind", None) == "scheduled_system"
        and not tuple(getattr(principal, "delivery_targets", ()))
    )


async def scheduled_check(context: PluginContextProtocol) -> Segments:
    """定时检查 arXiv 是否更新"""
    return await _check_arxiv_update(context, is_final_check=False)


async def scheduled_final_check(context: PluginContextProtocol) -> Segments:
    """当日最后一次检查，如果仍未更新则发送停更通知"""
    return await _check_arxiv_update(context, is_final_check=True)


async def _run_filter(
    context: PluginContextProtocol,
    *,
    allow_codex_sidecar: bool = False,
    source_date: str | None   = None,
) -> FilterResult:
    """执行论文筛选；结果的 succeeded/outcome 供定时投递决定提交还是重试。"""
    if source_date is not None:
        normalized_source_date = _normalize_source_date(source_date)
        if normalized_source_date is None:
            raise ValueError("source_date must be an ISO calendar date")
        source_date = normalized_source_date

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
        return _filter_result(
            '⚠️ 无法加载 AI 模型或依赖，请检查模型配置；缺少依赖时请运行 pip install "xiaoqing[arxiv-ml]"。',
            succeeded = False,
            outcome   = "model_unavailable",
        )

    try:
        log.info(LogEvent("filter.start"))
        start_time = time.perf_counter()
        arxiv_text = await _cached_inference(
            inference,
            configured_model_path,
            _configuration_fingerprint(config),
            source_date,
        )
        elapsed = time.perf_counter() - start_time
        log.info(LogEvent("filter.done", elapsed_s=round(elapsed, 2), length=len(arxiv_text)))

        result_kind = _classify_inference_text(arxiv_text)
        if result_kind == "no_positive_predictions":
            log.info(LogEvent("filter.no_positives"))
            return _filter_result(
                f"📚 {_list_description(context, source_date)}，暂时没有发现感兴趣的论文。",
                succeeded = True,
                outcome   = "no_positive_predictions",
            )

        if result_kind == "no_papers":
            return _failure(
                context,
                RuntimeError("arXiv inference did not produce a usable paper list"),
                "arxiv_filter.inference_result",
                "inference_error",
            )

        if result_kind == "unknown":
            return _failure(
                context,
                RuntimeError("arXiv inference returned an unknown result format"),
                "arxiv_filter.inference_result",
                "unknown_result",
            )

    except FileNotFoundError as exc:
        return _failure(context, exc, "arxiv_filter.model_file", "model_file_error")
    except ImportError as exc:
        return _failure(context, exc, "arxiv_filter.dependencies", "dependency_error")
    except Exception as exc:
        return _failure(context, exc, "arxiv_filter.run", "runtime_error")

    # 格式化输出
    header = f"📚 {_list_description(context, source_date)}，以下是你可能感兴趣的论文：\n"
    if allow_codex_sidecar:
        if source_date is None:
            log.warning(LogEvent("codex_summary.skip", reason_code="source_date_unconfirmed"))
        else:
            try:
                schedule_codex_summary_from_filter_result(
                    context,
                    date        = source_date,
                    filter_text = arxiv_text,
                )
            except Exception as exc:
                log_public_error(
                    context,
                    exc,
                    component="arxiv_filter.codex_sidecar",
                )

    # 当天的候选和分数落盘：/arxiv feedback 按序号或编号从这里找论文
    result = _filter_result(header + arxiv_text, succeeded=True, outcome="papers")
    result.papers = parse_positives(arxiv_text)
    if source_date is not None:
        await run_sync(feedback.save_candidates, Path(context.data_dir), source_date, result.papers)
    return result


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
    """Return the status path inside the core-assigned persistent data directory."""
    path = Path(data_dir)
    path.mkdir(parents=True, exist_ok=True)
    return path / "update_status.json"


class _StatusFileError(RuntimeError):
    """持久投递状态不可可信读取，调用方必须停止自动广播。"""


def _validate_update_status(payload: object) -> dict[str, object]:
    """投递状态的两个日期：``last_sent_date`` 是处理完的那天，``offers_pending_date`` 是列表处理完、
    还有账本没答复的那天（见 ``_mark_sent_today``）；读不懂任何一项都抛出 ``_StatusFileError``。"""

    if not isinstance(payload, dict):
        raise _StatusFileError("arXiv 状态文件根节点必须是 JSON 对象")

    for field in ("last_sent_date", "offers_pending_date"):
        day = payload.get(field)
        if day is None:
            continue
        if not isinstance(day, str):
            raise _StatusFileError(f"arXiv 状态中的 {field} 必须是字符串")
        try:
            datetime.date.fromisoformat(day)
        except ValueError as exc:
            raise _StatusFileError(f"arXiv 状态中的 {field} 不是 ISO 日期") from exc

    last_sent_time = payload.get("last_sent_time")
    if last_sent_time is not None:
        if not isinstance(last_sent_time, str):
            raise _StatusFileError("arXiv 状态中的 last_sent_time 必须是字符串")
        try:
            datetime.datetime.fromisoformat(last_sent_time)
        except ValueError as exc:
            raise _StatusFileError("arXiv 状态中的 last_sent_time 不是 ISO 时间") from exc
    return payload


def _load_update_status(data_dir: str | Path) -> dict[str, object]:
    """加载并校验投递状态；损坏状态不能被误判成“尚未发送”。"""

    status_file = _get_status_file_path(data_dir)
    if not status_file.exists():
        return {}
    try:
        with status_file.open(encoding="utf-8") as stream:
            payload = json.load(stream)
        return _validate_update_status(payload)
    except _StatusFileError:
        raise
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _StatusFileError(f"无法读取 arXiv 投递状态: {type(exc).__name__}") from exc


def _save_update_status(data_dir: str | Path, status: Mapping[str, object]) -> None:
    """保存今日更新状态"""
    try:
        atomic_write_text(
            _get_status_file_path(data_dir), json.dumps(status, ensure_ascii=False, indent=2)
        )
    except Exception as exc:
        log.error(LogEvent("status_file.save_failed", error=exc))
        raise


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
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(path) <= 3600:
                    return False
                os.unlink(path)
                descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except (FileNotFoundError, FileExistsError, OSError):
                return False
        os.close(descriptor)
        return True


def _release_claim(data_dir: str | Path, business_date: str) -> None:
    try:
        _claim_path(data_dir, business_date).unlink()
    except FileNotFoundError:
        pass


def _mark_sent_today(
    data_dir: str | Path,
    business_date: str,
    offers_answered: bool,
    papers: list[dict[str, Any]] | None = None,
) -> None:
    """记下配置时区的这一业务日的列表处理完了（送达，或没有群时筛完），放开当天的占用。

    ``offers_answered`` 为真（要递的账本都答复了）时这一天处理完，记 ``last_sent_date``，之后的定时检查
    跳过；否则只记 ``offers_pending_date``，之后的定时检查用当天落盘的候选补递，不再抓取、筛选和推送。
    """

    status = (
        {
            "last_sent_date": business_date,
            "last_sent_time": datetime.datetime.now(datetime.UTC).isoformat(),
        }
        if offers_answered
        else {"offers_pending_date": business_date, "papers": papers}
    )
    _save_update_status(data_dir, status)
    _release_claim(data_dir, business_date)


def _track_delivery(
    result: FilterResult,
    data_dir: str | Path,
    business_date: str,
    offers_answered: bool,
) -> DeliverySegments:
    """列表交给传输，送达（或结果未知）时按 ``offers_answered`` 记下这一天（``_mark_sent_today``），
    没送达时放开占用、之后的定时检查整个重跑。"""

    # 传输回执会在插件 handler 返回后到达，此时插件执行作用域已经关闭。
    # 状态落盘只依赖线程安全的文件操作，因此使用独立线程，不借用插件 bulkhead。
    async def commit() -> None:
        try:
            await asyncio.to_thread(
                _mark_sent_today, data_dir, business_date, offers_answered, result.papers
            )
        except Exception:
            await asyncio.to_thread(_release_claim, data_dir, business_date)
            raise

    async def rollback() -> None:
        await asyncio.to_thread(_release_claim, data_dir, business_date)

    receipt = DeliveryReceipt(
        expected_actions = 1,
        commit           = commit,
        rollback         = rollback,
        # 传输已提交但回执未知时采用 at-most-once：避免同一日报重复广播。
        unknown=commit,
    )
    return DeliverySegments(result, receipt)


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
    scopes += [entry for entry in entries if isinstance(entry, str)]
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
    """标题里出现就写进论文 tags 的关键词：部署配置 ``plugins.arxiv_filter.offer_keywords``，没写时用
    ``DEFAULT_OFFER_KEYWORDS``；转成小写，空的和超过 ``MAX_OFFER_TAG_CHARS`` 字的丢掉。"""

    options = context.get_settings_snapshot().plugin_config("arxiv_filter")
    listed  = options.get("offer_keywords", DEFAULT_OFFER_KEYWORDS)
    entries = listed if isinstance(listed, (list, tuple)) else ()  # 配置快照里的列表是元组
    words   = [entry.strip().lower() for entry in entries if isinstance(entry, str)]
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
    context: PluginContextProtocol,
    is_final_check: bool = False,
) -> Segments:
    """定时检查 arXiv 是否已更新到今天；is_final_check 为最后一次（20 点）检查，仍未更新时发停更通知。

    筛出论文后先递进账本，再把列表交给传输；列表送达后，要递的账本都答复了才算这一天处理完
    （``_mark_sent_today``）。有账本没答复时，之后的定时检查（到当天最后一次为止）只用当天落盘的候选
    补递，不再抓取、筛选和推送。补递时账本插件不在（热重载中、临时停用），这一轮什么也不做，当天仍然
    待补；待补递的论文和当天的投递状态一起保存。

    没有广播群的定时任务（纯私聊部署）只递素材：``_offer_scopes`` 不空时照常筛选，递完素材就按答复记下
    这一天，不提交 Codex 摘要；停更通知和失败提示没有收件群、不会发出，当天的占用照样放开。要递的账本
    也没有时不检查。
    """
    offers_only = _scheduled_without_delivery_targets(context)
    if offers_only and not await _offer_scopes(context):
        log.info(LogEvent("update_check.skip", reason_code="no_delivery_targets"))
        return []

    data_dir = Path(context.data_dir)

    today = _business_now(context).date().isoformat()

    # 通过原子 claim 保证同一业务日期只有一个检查者进入发送路径。
    try:
        cancellation = DeferredCancellation()
        claim_task   = asyncio.create_task(run_sync(_claim_send_today, data_dir, today))
        claimed      = await await_owned_task(claim_task, cancellation)
        if cancellation.error is not None:
            if claimed:
                release_task = asyncio.create_task(run_sync(_release_claim, data_dir, today))
                await await_owned_task(release_task, cancellation)
            cancellation.raise_if_requested()
    except Exception as exc:
        # 状态不可信时采用 fail-closed：宁可漏掉一次自动播报，也不能重复群发。
        log_public_error(
            context,
            exc,
            component="arxiv_filter.claim_delivery",
        )
        return []
    if not claimed:
        log.info(LogEvent("update_check.skip", reason_code="already_sent"))
        return []

    transferred = False
    try:
        # 今天的列表已经处理完、还有账本没答复：只用落盘的候选补递
        status = await run_sync(_load_update_status, data_dir)
        if status.get("offers_pending_date") == today:
            if not has_companion(context):
                # 账本插件此刻不在（热重载中、临时停用）：这一轮不递也不记，等它回来再补
                log.info(LogEvent("update_check.skip", reason_code="companion_absent"))
                return []
            papers = status["papers"]
            if not isinstance(papers, list):
                raise _StatusFileError("待补递的论文快照无效")
            answered = await _offer_papers(context, today, papers)
            await run_sync(_mark_sent_today, data_dir, today, answered, papers)
            transferred = True
            return []

        try:
            # 连同可选抓取依赖一起放到工作线程；测试或禁用路径无需提前导入。
            arxiv_date = await run_sync(_check_arxiv_update_date)
        except Exception as exc:
            log_public_error(
                context,
                exc,
                component="arxiv_filter.check_date",
            )
            return []

        # 如果 arXiv 已更新到今天
        if arxiv_date == today:
            log.info(LogEvent("update_check.updated", date=today))
            try:
                result = await _run_filter(
                    context,
                    allow_codex_sidecar = not offers_only,
                    source_date         = arxiv_date,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                return _failure(context, exc, "arxiv_filter.scheduled_filter", "runtime_error")
            if isinstance(result, FilterResult) and result.succeeded:
                answered = not has_companion(context) or await _offer_papers(
                    context, arxiv_date, result.papers
                )
                if offers_only:
                    # 没有回执可等：递完就按答复记下这一天
                    await run_sync(_mark_sent_today, data_dir, today, answered, result.papers)
                    transferred = True
                    return []
                transferred = True
                return _track_delivery(result, data_dir, today, answered)
            log.warning(LogEvent("update_check.filter_failed", retry_later=True))
            return result

        # 如果是最后一次检查且仍未更新
        if is_final_check:
            log.info(LogEvent("update_check.no_update_final", arxiv_date=arxiv_date))
            result = _filter_result(
                f"📚 arXiv 今日（{today}）暂未更新，可能稍后更新或今日停更。",
                succeeded = True,
                outcome   = "no_update",
            )
            transferred = True
            return _track_delivery(result, data_dir, today, True)

        # 还不是最后检查，继续等待
        log.info(LogEvent("update_check.waiting", arxiv_date=arxiv_date, expected=today))
        return []
    finally:
        if not transferred:
            cleanup      = asyncio.create_task(run_sync(_release_claim, data_dir, today))
            cancellation = DeferredCancellation()
            await await_owned_task(cleanup, cancellation)
            cancellation.raise_if_requested()
