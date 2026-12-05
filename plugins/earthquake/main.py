"""从中国地震台网速报微博获取快讯，并可靠投递定时通知。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import shlex
import stat
import threading
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any, Literal, cast

import aiohttp
import requests
from bs4 import BeautifulSoup

from core.atomic_store import quarantine_corrupt_file
from core.bounded_file_cache import BoundedFileCache, FileCacheLimits
from core.bounded_http import (
    JSON_MIME_POLICY,
    NO_REDIRECTS,
    BodyLimits,
    BoundedHttpError,
    JsonLimits,
    MimePolicy,
    ResponseFormatError,
    ResponseLimitError,
    parse_bounded_json,
    requests_request_bounded,
)
from core.delivery import ScheduledDelivery
from core.durable_fanout import (
    confirm_pending,
    create_pending,
    default_group_targets,
    forget_target,
    prepare_deliveries,
    settle_pending,
)
from core.image_validation import (
    ImageValidationError,
    ImageValidationLimits,
    validate_image_bytes,
)
from core.interfaces import PluginContextProtocol
from core.lifecycle import to_thread_owned
from core.log import LogEvent
from core.message import PluginRequest
from core.plugin_base import (
    Segments,
    bounded_external_text,
    gather_bounded,
    has_control_characters,
    image,
    run_sync,
    segments,
    text,
    write_json,
)
from core.public_errors import log_public_error
from core.safe_http import (
    BROWSER_USER_AGENT,
    SafeHttpError,
    SafeHttpResponse,
    fetch_public_bytes,
    split_https_url_on_hosts,
)

log = logging.getLogger(__name__)

# 微博或图片源不可达、超时，或返回了不合格的内容：属于上游故障。
_UPSTREAM_ERRORS = (
    requests.RequestException,
    aiohttp.ClientError,
    TimeoutError,
    BoundedHttpError,
    SafeHttpError,
)

# 用户参数和微博字段都来自不可信输入；在进入解析器前先施加独立硬上限。
MAX_ARGUMENT_CHARS      = 64
MAX_RAW_TEXT_CHARS      = 64 * 1024
MAX_CLEAN_TEXT_CHARS    = 16 * 1024
MAX_FIGURE_URL_CHARS    = 2_048
MAX_STATE_BYTES         = 4 * 1024
MAX_IMAGE_BYTES         = 8 * 1024 * 1024
MAX_IMAGE_DIMENSION     = 16_384
MAX_IMAGE_PIXELS        = 32_000_000
MAX_DECODED_IMAGE_BYTES = 128 * 1024 * 1024

WEIBO_UID            = "1904228041"
CONTAINER_ID         = "1076031904228041"
_MAX_WEIBO_CARDS     = 200
_MAX_SINCE_ID_DIGITS = 32
_MIN_PUSH_MAGNITUDE  = 4.0
_EARTHQUAKE_MARKERS  = ("#地震快讯#", "中国地震台网正式测定")
_HELP_ALIASES        = frozenset({"help", "h", "帮助"})
_LATEST_ALIASES      = frozenset({"latest", "最新"})
_MAGNITUDE_PATTERN   = re.compile(r"发生([0-9]{1,2}(?:\.[0-9]{1,2})?)级地震")
_DECIMAL_ID_PATTERN  = re.compile(rf"[0-9]{{1,{_MAX_SINCE_ID_DIGITS}}}\Z")

_IMAGE_HOSTS = frozenset(
    {
        "wx1.sinaimg.cn",
        "wx2.sinaimg.cn",
        "wx3.sinaimg.cn",
        "wx4.sinaimg.cn",
    }
)
_IMAGE_MIME_FORMATS = {
    "image/jpeg": ("JPEG", ".jpg"),
    "image/png" : ("PNG", ".png"),
    "image/webp": ("WEBP", ".webp"),
}
_IMAGE_FORMAT_EXTENSIONS = dict(_IMAGE_MIME_FORMATS.values())
_IMAGE_FORMAT_MODES      = {
    "JPEG": frozenset({"L", "RGB", "CMYK", "YCbCr"}),
    "PNG" : frozenset({"1", "L", "LA", "P", "RGB", "RGBA"}),
    "WEBP": frozenset({"RGB", "RGBA"}),
}
_IMAGE_CACHE_LIMITS = FileCacheLimits(
    max_entries = 64,
    max_bytes   = 64 * 1024 * 1024,
    ttl_seconds = 30 * 24 * 60 * 60,
)

_VISITOR_MIME_POLICY = MimePolicy(
    exact=frozenset(
        {
            "application/javascript",
            "application/x-javascript",
            "text/javascript",
        }
    )
)
# 访客引导的两个请求（genvisitor2 与 api/config）共用同一组响应上限。
_BOOTSTRAP_BODY_LIMITS = BodyLimits(
    max_wire_bytes          = 256 * 1024,
    max_decoded_bytes       = 512 * 1024,
    max_decompression_ratio = 20,
    ratio_grace_bytes       = 16 * 1024,
    chunk_bytes             = 32 * 1024,
)
_CONFIG_JSON_LIMITS = JsonLimits(
    max_bytes        = _BOOTSTRAP_BODY_LIMITS.max_decoded_bytes,
    max_depth        = 12,
    max_nodes        = 5_000,
    max_string_chars = 128 * 1024,
    max_number_chars = 128,
)
_INDEX_BODY_LIMITS = BodyLimits(
    max_wire_bytes          = 1024 * 1024,
    max_decoded_bytes       = 2 * 1024 * 1024,
    max_decompression_ratio = 20,
    ratio_grace_bytes       = 32 * 1024,
    chunk_bytes             = 64 * 1024,
)
_INDEX_JSON_LIMITS = JsonLimits(
    max_bytes        = _INDEX_BODY_LIMITS.max_decoded_bytes,
    max_depth        = 24,
    max_nodes        = 30_000,
    max_string_chars = 512 * 1024,
    max_number_chars = 128,
)
# 这些字段来自当前微博访客端点契约，不接受用户配置覆盖。若端点变更，连续失败会在
# 达到阈值后升级日志等级，避免长期静默重试。
_WEIBO_VISITOR_VERSION        = "20250916"
_WEIBO_VISITOR_RID            = "01Cn_5z8ew6CZHvNiTdPeyK2Qf740"
_BOOTSTRAP_FAILURE_ESCALATION = 3
_WEIBO_SESSION_TTL_SECONDS    = 15 * 60
# 每个微博请求的 (连接, 读取) 超时，以及整个请求（含读取响应体）的总期限。
_WEIBO_REQUEST_TIMEOUT        = (5.0, 15.0)
_WEIBO_TOTAL_TIMEOUT_SECONDS  = 20.0
_WEIBO_SESSION_STATE_KEY      = "earthquake_weibo_session"
_BOOTSTRAP_FAILURES_STATE_KEY = "earthquake_bootstrap_failures"
_IMAGE_HEADERS                = {
    "User-Agent"     : BROWSER_USER_AGENT,
    "Referer"        : "https://m.weibo.cn/",
    "Accept"         : "image/*",
    "Accept-Encoding": "identity",
}

_DELIVERY_LOCK      = asyncio.Lock()
_WEIBO_SESSION_LOCK = threading.Lock()

HELP_TEXT = """🌏 地震快讯

从“中国地震台网速报”微博获取最近一条地震快讯。

命令
/earthquake 或 /地震  获取最近快讯
/earthquake latest  获取最近快讯
/earthquake help  显示帮助

说明
手动查询不限震级，也不会推进定时任务游标。
定时任务每 5 分钟检查一次，仅投递 4.0 级及以上快讯。
微博访客接口临时不可用时，会在下次轮询重试。"""


@dataclass(frozen=True, slots=True)
class _PreparedCard:
    """一条已经消毒、可以直接渲染的地震快讯。"""

    clean_text: str
    magnitude : float | None
    figure_url: str | None
    event_id  : str = ""


@dataclass(frozen=True, slots=True)
class _FetchBatch:
    """一次扫描结果，以及扫描完成后才允许提交的游标。"""

    cards         : tuple[_PreparedCard, ...]
    newest_seen_id: str

    @property
    def event_ids(self) -> tuple[str, ...]:
        return tuple(card.event_id for card in self.cards if card.event_id)


class EarthquakeCommandError(ValueError):
    """表示可以直接向用户说明的命令格式错误。"""


class EarthquakeStateCorruptionError(RuntimeError):
    """表示活动游标及检查点都已无法信任。"""


def _parse_action(args: str) -> Literal["help", "latest"]:
    """解析这个只有两个动作的命令，避免通用解析器产生隐式默认分支。"""

    if len(args) > MAX_ARGUMENT_CHARS:
        raise EarthquakeCommandError(f"命令参数不能超过 {MAX_ARGUMENT_CHARS} 个字符")
    if has_control_characters(args, include_c1=True):
        raise EarthquakeCommandError("命令参数不能包含控制字符")
    try:
        tokens = shlex.split(args, posix=True)
    except ValueError as exc:
        raise EarthquakeCommandError("命令中的引号没有闭合") from exc
    if not tokens:
        return "latest"
    if len(tokens) != 1:
        raise EarthquakeCommandError("用法：/earthquake [latest|help]")
    action = tokens[0].casefold()
    if action in _HELP_ALIASES:
        return "help"
    if action in _LATEST_ALIASES:
        return "latest"
    raise EarthquakeCommandError("未知子命令；请使用 latest 或 help")


# ---------------------------------------------------------------------------
# 游标状态
# ---------------------------------------------------------------------------


def _since_path(context: PluginContextProtocol) -> Path:
    return context.data_dir / "earthquake.json"


def _checkpoint_path(context: PluginContextProtocol) -> Path:
    return context.data_dir / "earthquake.checkpoint.json"


def _fanout_path(context: PluginContextProtocol) -> Path:
    return context.data_dir / "earthquake_delivery.json"


def _canonical_decimal_id(value: object) -> str | None:
    """把整数或不超过 32 位的 ASCII 十进制字符串规范成不带前导零的十进制文本；其他值返回 ``None``。"""

    if type(value) is int:
        candidate = str(value)
    elif type(value) is str:
        candidate = value
    else:
        return None
    if _DECIMAL_ID_PATTERN.fullmatch(candidate) is None:
        return None
    return str(int(candidate))


def _validate_since_payload(data: object) -> str:
    """只接受单字段 JSON 对象及非负 ASCII 十进制游标。"""

    if not isinstance(data, dict) or set(data) != {"since_id"}:
        raise ValueError("earthquake state must contain only since_id")
    since_id = _canonical_decimal_id(data["since_id"])
    if since_id is None:
        raise ValueError("earthquake since_id must be a non-negative ASCII decimal integer")
    return since_id


def _read_since_file(path: Path) -> str:
    """有界读取普通文件；拒绝链接、设备文件和读取期间发生变化的文件。"""

    file_info = path.lstat()
    if not stat.S_ISREG(file_info.st_mode) or file_info.st_size > MAX_STATE_BYTES:
        raise ValueError("earthquake state file is not a bounded regular file")
    with path.open("rb") as stream:
        payload = stream.read(MAX_STATE_BYTES + 1)
    if len(payload) != file_info.st_size:
        raise ValueError("earthquake state changed while reading")
    decoded: object = json.loads(payload.decode("utf-8"))
    return _validate_since_payload(decoded)


def _restore_from_checkpoint(
    context: PluginContextProtocol,
    active_path: Path,
    *,
    initialize_when_absent: bool,
) -> str:
    try:
        recovered = _read_since_file(_checkpoint_path(context))
    except FileNotFoundError as exc:
        if initialize_when_absent:
            _save_since(context, "0")
            return "0"
        raise EarthquakeStateCorruptionError(
            "earthquake cursor is corrupt and no checkpoint is available; "
            "restore the checkpoint or delete the recovery-required marker to rebuild"
        ) from exc
    except (ValueError, OSError, TypeError) as exc:
        raise EarthquakeStateCorruptionError("earthquake checkpoint is invalid") from exc
    write_json(active_path, {"since_id": recovered})
    return recovered


def _load_since(context: PluginContextProtocol) -> str:
    """读取活动游标；损坏时隔离原件并从检查点恢复。

    损坏后若没有可用检查点，持久留下“待恢复”标记：下一次轮询看到活动文件缺失时不会按
    全新安装写入零游标重推旧消息。检查点恢复成功，或管理员删除标记明确重建后才继续。
    """

    path   = _since_path(context)
    marker = path.with_name(f"{path.name}.recovery-required")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        return _read_since_file(path)
    except FileNotFoundError:
        recovering = marker.exists()
        recovered = _restore_from_checkpoint(context, path, initialize_when_absent=not recovering)
        marker.unlink(missing_ok=True)
        return recovered
    except (ValueError, OSError, TypeError) as exc:
        log_public_error(context, exc, component="earthquake.load_state")
        write_json(marker, {"reason": "active cursor corrupt"})
        # 原子改名移走损坏文件；不读它的内容（损坏文件可能任意大），名字用随机后缀。
        quarantine_corrupt_file(path, suffix=f".corrupt-{uuid.uuid4().hex[:16]}")
        recovered = _restore_from_checkpoint(context, path, initialize_when_absent=False)
        marker.unlink(missing_ok=True)
        return recovered


def _save_since(context: PluginContextProtocol, since_id: str | int) -> None:
    """先写活动游标，再写恢复检查点；两份文件均使用原子替换。"""

    normalized = _validate_since_payload({"since_id": since_id})
    path       = _since_path(context)
    write_json(path, {"since_id": normalized})
    write_json(_checkpoint_path(context), {"since_id": normalized})


# ---------------------------------------------------------------------------
# 微博请求与响应整形
# ---------------------------------------------------------------------------


def _close_session(session: object) -> None:
    close = getattr(session, "close", None)
    if callable(close):
        try:
            close()
        except Exception as exc:
            log.debug(LogEvent("weibo.session_close_failed", error=exc))


def _get_cached_session(context: PluginContextProtocol) -> tuple[requests.Session, bool]:
    """取得插件代内共享的微博会话，并报告是否需要重新 bootstrap。"""

    now    = time.monotonic()
    record = context.state.get(_WEIBO_SESSION_STATE_KEY)
    if isinstance(record, dict):
        session    = record.get("session")
        expires_at = record.get("expires_at")
        if session is not None and isinstance(expires_at, (int, float)) and expires_at > now:
            return cast(requests.Session, session), not bool(record.get("bootstrapped"))
        if session is not None:
            _close_session(session)

    session                                 = requests.Session()
    context.state[_WEIBO_SESSION_STATE_KEY] = {
        "session"     : session,
        "expires_at"  : now + _WEIBO_SESSION_TTL_SECONDS,
        "bootstrapped": False,
    }
    return session, True


def _record_bootstrap_result(
    context: PluginContextProtocol,
    session: requests.Session,
    *,
    succeeded: bool,
) -> None:
    record = context.state.get(_WEIBO_SESSION_STATE_KEY)
    if not isinstance(record, dict) or record.get("session") is not session:
        return
    record["bootstrapped"] = succeeded
    if succeeded:
        record["expires_at"] = time.monotonic() + _WEIBO_SESSION_TTL_SECONDS


def _close_cached_session(context: PluginContextProtocol) -> None:
    with _WEIBO_SESSION_LOCK:
        record = context.state.pop(_WEIBO_SESSION_STATE_KEY, None)
        if isinstance(record, dict) and record.get("session") is not None:
            _close_session(record["session"])


def _weibo_headers(*, referer: str = "https://m.weibo.cn/") -> dict[str, str]:
    return {"User-Agent": BROWSER_USER_AGENT, "Referer": referer}


def _validate_api_envelope(payload: object, *, require_cards: bool) -> dict[str, Any]:
    """校验微博统一响应外壳；卡片节点由后续单次遍历负责。"""

    if not isinstance(payload, dict):
        raise ResponseFormatError("Weibo API response must be an object")
    root = cast(dict[str, Any], payload)
    if type(root.get("ok")) is not int or root["ok"] != 1:
        raise ResponseFormatError("Weibo API returned an unsuccessful envelope")
    data = root.get("data")
    if not isinstance(data, dict):
        raise ResponseFormatError("Weibo API data must be an object")
    if require_cards:
        cards = data.get("cards")
        if not isinstance(cards, list):
            raise ResponseFormatError("Weibo API cards must be an array")
        if len(cards) > _MAX_WEIBO_CARDS:
            raise ResponseLimitError("Weibo API returned too many cards")
    return root


def _iter_mblogs(cards: object) -> list[dict[str, Any]]:
    """按显示顺序展开顶层及分组卡片，并对所有嵌套节点共享同一预算。"""

    if not isinstance(cards, list):
        raise ResponseFormatError("Weibo API cards must be an array")
    nodes: list[object] = list(cards)
    if len(nodes) > _MAX_WEIBO_CARDS:
        raise ResponseLimitError("Weibo API returned too many card nodes")
    mblogs: list[dict[str, Any]] = []
    index                        = 0
    while index < len(nodes):
        card = nodes[index]
        index += 1
        if not isinstance(card, dict):
            raise ResponseFormatError("Weibo API card must be an object")
        direct = card.get("mblog")
        if direct is not None:
            if not isinstance(direct, dict):
                raise ResponseFormatError("Weibo API mblog must be an object")
            mblogs.append(cast(dict[str, Any], direct))
        group = card.get("card_group")
        if group is not None:
            if not isinstance(group, list):
                raise ResponseFormatError("Weibo API card_group must be an array")
            if len(nodes) + len(group) > _MAX_WEIBO_CARDS:
                raise ResponseLimitError("Weibo API returned too many nested card nodes")
            nodes[index:index] = group
    return mblogs


def _report_failure(context: PluginContextProtocol, exc: BaseException, component: str) -> None:
    """上游故障是已处理的降级，记 WARNING；其余异常按意外错误走 public_error。"""

    if isinstance(exc, _UPSTREAM_ERRORS):
        log.warning(
            LogEvent(
                "upstream.failed",
                component = component,
                status    = getattr(exc, "status", None),
                error     = exc,
            )
        )
    else:
        log_public_error(context, exc, component=component)


def _bootstrap_session(session: requests.Session, context: PluginContextProtocol) -> bool:
    """尽力建立访客 Cookie；失败不降低后续索引响应的边界校验。"""

    visitor_url  = "https://visitor.passport.weibo.cn/visitor/genvisitor2"
    visitor_data = {
        "cb"        : "visitor_gray_callback",
        "ver"       : _WEIBO_VISITOR_VERSION,
        "request_id": uuid.uuid4().hex,
        "tid"       : "",
        "from"      : "weibo",
        "webdriver" : "false",
        "rid"       : _WEIBO_VISITOR_RID,
        "return_url": f"https://m.weibo.cn/u/{WEIBO_UID}",
    }
    headers   = _weibo_headers()
    succeeded = True
    try:
        requests_request_bounded(
            "POST",
            visitor_url,
            session               = session,
            headers               = headers,
            limits                = _BOOTSTRAP_BODY_LIMITS,
            mime_policy           = _VISITOR_MIME_POLICY,
            redirect_policy       = NO_REDIRECTS,
            request_kwargs        = {"data": visitor_data, "timeout": _WEIBO_REQUEST_TIMEOUT},
            total_timeout_seconds = _WEIBO_TOTAL_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        succeeded = False
        _report_failure(context, exc, "earthquake.bootstrap")

    try:
        response = requests_request_bounded(
            "GET",
            "https://m.weibo.cn/api/config",
            session               = session,
            headers               = headers,
            limits                = _BOOTSTRAP_BODY_LIMITS,
            mime_policy           = JSON_MIME_POLICY,
            redirect_policy       = NO_REDIRECTS,
            request_kwargs        = {"timeout": _WEIBO_REQUEST_TIMEOUT},
            total_timeout_seconds = _WEIBO_TOTAL_TIMEOUT_SECONDS,
        )
        _validate_api_envelope(
            parse_bounded_json(response, limits=_CONFIG_JSON_LIMITS),
            require_cards=False,
        )
    except Exception as exc:
        succeeded = False
        _report_failure(context, exc, "earthquake.bootstrap")
    if succeeded:
        context.state.pop(_BOOTSTRAP_FAILURES_STATE_KEY, None)
    else:
        failures = context.state.get(_BOOTSTRAP_FAILURES_STATE_KEY, 0)
        failures = failures + 1 if type(failures) is int and failures >= 0 else 1
        context.state[_BOOTSTRAP_FAILURES_STATE_KEY] = failures
        if failures >= _BOOTSTRAP_FAILURE_ESCALATION:
            log.error(
                LogEvent(
                    "weibo.bootstrap.failing",
                    failures  = failures,
                    threshold = _BOOTSTRAP_FAILURE_ESCALATION,
                )
            )
    return succeeded


def _fetch_weibo(session: requests.Session) -> list[dict[str, Any]]:
    """有界获取索引，并在一次遍历中展开所有微博卡片。"""

    headers = _weibo_headers(referer=f"https://m.weibo.cn/u/{WEIBO_UID}")
    headers["X-Requested-With"] = "XMLHttpRequest"
    response                    = requests_request_bounded(
        "GET",
        "https://m.weibo.cn/api/container/getIndex",
        session         = session,
        headers         = headers,
        limits          = _INDEX_BODY_LIMITS,
        mime_policy     = JSON_MIME_POLICY,
        redirect_policy = NO_REDIRECTS,
        request_kwargs  = {
            "params" : {"type": "uid", "value": WEIBO_UID, "containerid": CONTAINER_ID},
            "timeout": _WEIBO_REQUEST_TIMEOUT,
        },
        total_timeout_seconds=_WEIBO_TOTAL_TIMEOUT_SECONDS,
    )
    root = _validate_api_envelope(
        parse_bounded_json(response, limits=_INDEX_JSON_LIMITS),
        require_cards=True,
    )
    data = cast(dict[str, Any], root["data"])
    return _iter_mblogs(data["cards"])


# ---------------------------------------------------------------------------
# 快讯字段清理与筛选
# ---------------------------------------------------------------------------


def _extract_clean_text(raw_text: str) -> str:
    """删除不可见节点、HTML 标签和控制字符，保留可读的正文顺序。"""

    if not isinstance(raw_text, str):
        raise ResponseFormatError("earthquake text must be a string")
    if len(raw_text) > MAX_RAW_TEXT_CHARS:
        raise ResponseLimitError("earthquake raw text limit exceeded")
    parsed = BeautifulSoup(raw_text, "html.parser")
    for hidden in parsed.find_all(("script", "style", "noscript", "template")):
        hidden.decompose()
    visible = str(parsed.get_text(" ", strip=True))
    collapsed = re.sub(r"[\s\u200b]+", " ", visible).strip()
    cleaned   = bounded_external_text(
        collapsed,
        max_chars = MAX_CLEAN_TEXT_CHARS,
        suffix    = "",
        truncate  = False,
    )
    if collapsed and not cleaned:
        raise ResponseLimitError("earthquake clean text limit exceeded")
    return cleaned


def _extract_magnitude(clean_text: str) -> float | None:
    """提取有限长度的 ASCII 震级；明显越界的数值视为无效。"""

    match = _MAGNITUDE_PATTERN.search(clean_text)
    if match is None:
        return None
    magnitude = float(match.group(1))
    return magnitude if 0 <= magnitude <= 12 else None


def _normalize_event_id(value: object) -> tuple[str, int] | None:
    """事件 ID 必须是正整数；返回规范化文本与数值。"""

    normalized = _canonical_decimal_id(value)
    if normalized is None or normalized == "0":
        return None
    return normalized, int(normalized)


def _normalize_figure_url(value: object) -> str | None:
    if not isinstance(value, str) or not value or len(value) > MAX_FIGURE_URL_CHARS:
        return None
    if has_control_characters(value, include_c1=True):
        return None
    return value if split_https_url_on_hosts(value, _IMAGE_HOSTS) is not None else None


def _prepare_mblog(mblog: Mapping[str, Any]) -> _PreparedCard | None:
    """把单条外部微博转换为受信内部结构；畸形单条数据不会中断整页扫描。"""

    event    = _normalize_event_id(mblog.get("id"))
    raw_text = mblog.get("text")
    if event is None or not isinstance(raw_text, str):
        return None
    try:
        clean_text = _extract_clean_text(raw_text)
    except (ResponseFormatError, ResponseLimitError):
        log.warning(LogEvent("card.malformed"))
        return None
    if not clean_text or any(marker not in clean_text for marker in _EARTHQUAKE_MARKERS):
        return None
    return _PreparedCard(
        clean_text = clean_text,
        magnitude  = _extract_magnitude(clean_text),
        figure_url = _normalize_figure_url(mblog.get("original_pic")),
        event_id   = event[0],
    )


def _select_earthquakes(
    mblogs: Sequence[Mapping[str, Any]],
    *,
    since_id: str,
    force: bool,
) -> _FetchBatch:
    """完整扫描有界 feed；去重排序后取最近一条或返回全部新事件。"""

    since_numeric                            = int(since_id)
    prepared_by_id: dict[int, _PreparedCard] = {}
    for mblog in mblogs:
        prepared = _prepare_mblog(mblog)
        if prepared is None:
            continue
        event_numeric = int(prepared.event_id)
        prepared_by_id.setdefault(event_numeric, prepared)

    ordered = sorted(prepared_by_id.items())
    if force:
        cards = (ordered[-1][1],) if ordered else ()
        return _FetchBatch(cards, since_id)

    new_events = [
        (event_id, prepared) for event_id, prepared in ordered if event_id > since_numeric
    ]
    newest_seen = max((event_id for event_id, _prepared in new_events), default=since_numeric)
    selected: list[_PreparedCard] = []
    for _event_id, prepared in new_events:
        if prepared.magnitude is not None and prepared.magnitude >= _MIN_PUSH_MAGNITUDE:
            selected.append(prepared)
        else:
            log.info(LogEvent("card.below_threshold", magnitude=prepared.magnitude))
    return _FetchBatch(tuple(selected), str(newest_seen))


def _fetch_batch(
    context: PluginContextProtocol,
    *,
    since_id: str,
    force: bool,
) -> _FetchBatch:
    """在同一个工作线程和同一个 requests 会话中完成一次微博扫描。"""

    with _WEIBO_SESSION_LOCK:
        session, needs_bootstrap = _get_cached_session(context)
        if needs_bootstrap:
            _record_bootstrap_result(
                context,
                session,
                succeeded=_bootstrap_session(session, context),
            )
        try:
            mblogs = _fetch_weibo(session)
        except Exception:
            _record_bootstrap_result(context, session, succeeded=False)
            raise
    return _select_earthquakes(mblogs, since_id=since_id, force=force)


# ---------------------------------------------------------------------------
# 图片校验与有界缓存
# ---------------------------------------------------------------------------


def _image_media_type(headers: object) -> str:
    raw_value = headers.get("Content-Type") if isinstance(headers, Mapping) else None
    if not isinstance(raw_value, str) or not raw_value.strip() or "," in raw_value:
        raise ResponseFormatError("earthquake image has no valid Content-Type")
    media_type = raw_value.split(";", 1)[0].strip().casefold()
    if media_type not in _IMAGE_MIME_FORMATS:
        raise ResponseFormatError("earthquake image MIME type is not allowed")
    return media_type


def _validate_image_bytes(payload: bytes, *, media_type: str) -> str:
    """通过 core 完整解码单帧图片，并映射为 HTTP 响应错误类别。"""

    format_spec = _IMAGE_MIME_FORMATS.get(media_type)
    if format_spec is None:
        raise ResponseFormatError("earthquake image MIME type is not allowed")
    expected_format, extension = format_spec
    try:
        validate_image_bytes(
            payload,
            limits=ImageValidationLimits(
                max_bytes         = MAX_IMAGE_BYTES,
                max_pixels        = MAX_IMAGE_PIXELS,
                max_frames        = 1,
                max_dimension     = MAX_IMAGE_DIMENSION,
                max_decoded_bytes = MAX_DECODED_IMAGE_BYTES,
            ),
            format_extensions = _IMAGE_FORMAT_EXTENSIONS,
            expected_format   = expected_format,
            allowed_modes     = _IMAGE_FORMAT_MODES,
            allow_animation   = False,
        )
    except ImageValidationError as exc:
        if exc.reason in {
            "bytes_limit",
            "decoded_bytes_limit",
            "decompression_bomb",
            "dimension_limit",
            "frame_limit",
            "pixel_limit",
        }:
            raise ResponseLimitError(f"earthquake {exc}") from exc
        if exc.reason == "animation_not_allowed":
            raise ResponseFormatError("animated earthquake images are not allowed") from exc
        if exc.reason == "format_mismatch":
            raise ResponseFormatError("earthquake image MIME and format do not match") from exc
        if exc.reason == "mode_not_allowed":
            raise ResponseFormatError("earthquake image mode is not allowed") from exc
        if exc.reason == "invalid_container":
            raise ResponseFormatError(
                "earthquake image has trailing or invalid container data"
            ) from exc
        if exc.reason == "empty_image":
            raise ResponseFormatError("earthquake image body is empty") from exc
        raise ResponseFormatError("earthquake image is invalid") from exc
    return extension


def _validate_and_store_figure(
    context: PluginContextProtocol,
    response: SafeHttpResponse,
) -> Path:
    media_type = _image_media_type(response.headers)
    extension = _validate_image_bytes(response.body, media_type=media_type)
    digest = hashlib.sha256(response.body).hexdigest()
    cache  = BoundedFileCache(context.data_dir / "EarthquakeFigures", _IMAGE_CACHE_LIMITS)
    file_path, _created = cache.put_if_absent(f"{digest}{extension}", response.body)
    if file_path is None:
        raise OSError("earthquake image cache rejected the validated payload")
    return cast(Path, file_path)


async def _download_figure(context: PluginContextProtocol, figure_url: str) -> Path:
    response = await fetch_public_bytes(
        figure_url,
        headers                       = _IMAGE_HEADERS,
        timeout_seconds               = 20.0,
        max_bytes                     = MAX_IMAGE_BYTES,
        allowed_content_type_prefixes = (),
        allowed_content_types         = tuple(_IMAGE_MIME_FORMATS),
        allowed_hosts                 = _IMAGE_HOSTS,
        allowed_schemes               = ("https",),
    )
    if response is None:
        raise SafeHttpError("earthquake image request failed")
    return cast(Path, await run_sync(_validate_and_store_figure, context, response))


async def _render_cards(
    context: PluginContextProtocol,
    cards: Sequence[_PreparedCard],
) -> Segments:
    async def render_figure(prepared: _PreparedCard) -> Path | None:
        if not prepared.figure_url:
            return None
        try:
            return await _download_figure(context, prepared.figure_url)
        except Exception as exc:
            _report_failure(context, exc, "earthquake.download_image")
            return None

    figure_paths = await gather_bounded(
        (render_figure(prepared) for prepared in cards),
        limit=3,
    )
    output: Segments = []
    for prepared, file_path in zip(cards, figure_paths, strict=True):
        output.append(text(prepared.clean_text))
        if file_path is not None:
            output.append(image(str(file_path)))
        log.info(
            LogEvent(
                "notification.prepared",
                magnitude   = prepared.magnitude,
                text_length = len(prepared.clean_text),
            )
        )
    return output


# ---------------------------------------------------------------------------
# 命令、扫描游标与可靠群发
# ---------------------------------------------------------------------------


async def handle(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    """处理手动查询；任何手动请求都不会改动定时游标。"""

    try:
        action = _parse_action(request.args)
    except EarthquakeCommandError as exc:
        return segments(str(exc))
    if action == "help":
        return segments(HELP_TEXT)
    batch = await run_sync(_fetch_batch, context, since_id="0", force=True)
    return (
        await _render_cards(context, batch.cards)
        if batch.cards
        else segments("未获取到地震快讯数据")
    )


def _normalize_notification_event_ids(event_ids: object) -> tuple[str, ...]:
    if not isinstance(event_ids, (list, tuple)):
        return ()
    normalized: list[str] = []
    for value in event_ids:
        event = _normalize_event_id(value)
        if event is None:
            raise ValueError("earthquake notification contains an invalid event id")
        normalized.append(event[0])
    return tuple(sorted(set(normalized), key=int))


def _notification_id(since_id: str, event_ids: object) -> str:
    """根据规范化游标和事件集合生成稳定、无外部原文的幂等键。"""

    normalized_since = _validate_since_payload({"since_id": since_id})
    material         = json.dumps(
        {
            "since_id" : normalized_since,
            "event_ids": _normalize_notification_event_ids(event_ids),
        },
        sort_keys  = True,
        separators = (",", ":"),
    ).encode("utf-8")
    return f"earthquake:{hashlib.sha256(material).hexdigest()}"


def _commit_notification(context: PluginContextProtocol, commit: dict[str, Any]) -> None:
    _save_since(context, commit["since_id"])


async def forget(scope: str, context: PluginContextProtocol) -> None:
    async with _DELIVERY_LOCK:
        await to_thread_owned(
            forget_target, _fanout_path(context), scope, partial(_commit_notification, context)
        )


async def confirm_delivery(payload: Mapping[str, Any], context: PluginContextProtocol) -> bool:
    return await to_thread_owned(confirm_pending, _fanout_path(context), payload)


async def settle_delivery(
    payload: Mapping[str, Any],
    delivered: bool | None,
    _message_ids: Sequence[Any],
    _ticket: Mapping[str, Any] | None,
    context: PluginContextProtocol,
) -> None:
    await to_thread_owned(
        settle_pending,
        _fanout_path(context),
        payload,
        delivered,
        partial(_commit_notification, context),
    )


async def scheduled(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    """每次只允许一个轮询/重试事务进入持久投递区。"""

    async with _DELIVERY_LOCK:
        try:
            return await _scheduled_locked(context)
        except Exception as exc:
            _report_failure(context, exc, "earthquake.scheduled")
    return []


async def shutdown(context: PluginContextProtocol) -> None:
    """关闭当前插件代缓存的同步微博会话。"""

    await run_sync(_close_cached_session, context)


async def _scheduled_locked(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    path     = _fanout_path(context)
    commit   = partial(_commit_notification, context)
    existing = await to_thread_owned(prepare_deliveries, path, commit)
    if existing is not None:
        return existing
    since_id = await to_thread_owned(_load_since, context)
    batch = await run_sync(_fetch_batch, context, since_id=since_id, force=False)
    if not batch.cards:
        if batch.newest_seen_id != since_id:
            await to_thread_owned(_save_since, context, batch.newest_seen_id)
        return []
    targets = default_group_targets(context)
    if not targets:
        log.warning(LogEvent("notification.no_target", cursor_retained=True))
        return []
    payload = await _render_cards(context, batch.cards)
    pending = await to_thread_owned(
        create_pending,
        path,
        event_id = _notification_id(batch.newest_seen_id, batch.event_ids),
        payload  = payload,
        targets  = targets,
        commit   = {"since_id": batch.newest_seen_id},
    )
    return pending.deliveries()
