"""读取 ``config.plugins.xiaoqing_life``；数值越界时钳制到边界，类型错误时回退到默认值。"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from core.ai import declare_route_defaults
from core.plugin_base import config_bool, config_float, config_int

PLUGIN_NAME         = "xiaoqing_life"
REASONING_ROUTE     = "reasoning"
VISION_ROUTE        = "vision"
TRANSCRIPTION_ROUTE = "transcription"

# 各条 route 的调用参数；主配置里给每条 route 指定模型。
declare_route_defaults(
    PLUGIN_NAME,
    {
        # 消化、研究、睡前整理：后台任务，不赶时间。
        REASONING_ROUTE: {
            "temperature"           : 0.6,
            "top_p"                 : 0.9,
            "max_tokens"            : 2048,
            "timeout_seconds"       : 30,
            "total_timeout_seconds" : 120,
            "max_retry"             : 1,
            "retry_interval_seconds": 1,
        },
        # 评论区梗图与视频采样画面。
        VISION_ROUTE: {
            "temperature"          : 0.2,
            "top_p"                : 0.9,
            "max_tokens"           : 800,
            "timeout_seconds"      : 20,
            "total_timeout_seconds": 60,
            "max_retry"            : 1,
        },
        TRANSCRIPTION_ROUTE: {
            "timeout_seconds"       : 45,
            "total_timeout_seconds" : 100,
            "max_retry"             : 1,
            "retry_interval_seconds": 1,
        },
    },
)

# 核心兴趣（``seed_interests`` 的默认值）：按兴趣上网时一半按它们去搜。代码不读人设卡，这里要和
# xiaoqing_chat 人设卡“喜好与口味”里的爱好保持一致，改人设卡的爱好时同步改这一项。
DEFAULT_SEED_INTERESTS = (
    # 天文
    "天文观测",
    "猎户座大星云",
    "土星环",
    # 动画、漫画、轻小说
    "新番",
    "比宇宙更远的地方",
    "葬送的芙莉莲",
    "孤独摇滚",
    "命运石之门",
    "漫画",
    "轻小说",
    # 游戏
    "独立游戏",
    "塞尔达",
    "空洞骑士",
    "星露谷",
    # 音乐
    "鱼韵",
    "米津玄师",
    "久石让",
    "lo-fi",
    # 历史、折腾电脑、猫
    "历史冷知识",
    "装机",
    "猫",
)

SOURCE_DEFAULTS: dict[str, bool] = {
    "bili_popular"  : True,
    "bili_ranking"  : True,
    "bili_search"   : True,
    "bili_comments" : True,
    "zhihu_hot"     : True,
    "weibo_hot"     : True,
    "baidu_hot"     : False,
    "baike_lookup"  : True,
    "wiki_read"     : True,
    "bili_subtitles": True,
}

# 每种活动名义上的浏览时长（分钟，闭区间，会话开始时随机取一个）。
SESSION_MINUTES: dict[str, tuple[int, int]] = {
    "hot_scroll"     : (8, 20),
    "interest_dive"  : (15, 35),
    "thread_continue": (20, 40),
    "work_on"        : (15, 30),
    "term_lookup"    : (5, 10),
    "requested_watch": (10, 25),
}

# 作息活动文字里的关键词表（``Presence.activity``）：anime 偏向动画话题，meal 偏向随手刷热榜且条目减半，
# no_browse 即使标为空闲也不上网。
ACTIVITY_AFFINITY: dict[str, tuple[str, ...]] = {
    "anime"    : ("刷番", "番"),
    "meal"     : ("吃饭", "午饭", "晚饭", "早饭"),
    "no_browse": ("社", "活动", "课", "实验", "考试"),
}

_QUIET_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*$")


def _default_sources() -> dict[str, bool]:
    return dict(SOURCE_DEFAULTS)


@dataclass(frozen=True, slots=True)
class LifeConfig:
    enabled                : bool = False
    travel_enabled         : bool = True
    sources                : Mapping[str, bool] = field(default_factory=_default_sources)
    seed_interests         : tuple[str, ...] = DEFAULT_SEED_INTERESTS
    max_sessions_per_day   : int             = 5
    max_llm_calls_per_day  : int             = 60
    min_session_gap_minutes: float           = 75.0
    session_probability    : float           = 0.5
    # 滚动窗口内累计上网时长达到上限就休息。
    activity_window_minutes: float = 180.0
    activity_limit_minutes : float = 45.0
    failure_backoff_minutes: float = 60.0
    browse_when_busy       : bool  = False
    # 读不到人设卡〔作息〕时的睡眠时段。
    quiet_hours               : str                           = "00:30-08:00"
    wind_down_minutes         : float                         = 60.0
    max_items_per_session     : int                           = 6
    max_comments_per_item     : int                           = 12
    max_watch_per_session     : int                           = 2
    max_deep_reads_per_session: int                           = 1
    research_max_rounds       : int                           = 3
    park_days                 : int                           = 3
    max_active_works          : int                           = 1
    work_start_gap_days       : int                           = 7
    dossier_keep_days         : int                           = 365
    activity_affinity         : Mapping[str, tuple[str, ...]] = field(
        default_factory=lambda: dict(ACTIVITY_AFFINITY)
    )
    learning_keep_days: int                           = 180
    choice_temperature: float                         = 8.0
    session_minutes   : Mapping[str, tuple[int, int]] = field(
        default_factory=lambda: dict(SESSION_MINUTES)
    )
    max_vision_per_session: int = 2
    # 朋友请她看的视频：每天最多开看几个；这些视频（含看完的整理）自己的每日模型调用预算，和她自己的
    # max_llm_calls_per_day 分开算，默认 65 = 每天 5 个 × 一个约 13 次（6 段各 1 次截图描述、没字幕时各
    # 1 次转写，加看完整理 1 次）；长视频挑几段看、每段多少秒。
    max_watch_requests_per_day : int             = 5
    max_watch_llm_calls_per_day: int             = 65
    watch_windows              : int             = 6
    watch_window_seconds       : int             = 120
    max_open_threads           : int             = 1
    thread_max_steps           : int             = 3
    episode_detail_days        : int             = 7
    episode_keep_days          : int             = 45
    term_candidate_days        : int             = 14
    term_fading_days           : int             = 30
    term_forget_days           : int             = 90
    active_use_probability     : float           = 0.3
    suggest_cooldown_hours     : float           = 6.0
    memes_enabled              : bool            = True
    meme_auto_approve          : bool            = True
    max_memes                  : int             = 200
    max_meme_bytes             : int             = 1048576
    blocked_keywords           : tuple[str, ...] = ()

    def source_on(self, name: str) -> bool:
        return bool(self.sources.get(name, False))

    def quiet_window(self) -> tuple[int, int]:
        """``quiet_hours`` 的起止分钟数；写错时用默认值。"""

        match = _QUIET_RE.match(self.quiet_hours) or _QUIET_RE.match("00:30-08:00")
        assert match is not None
        a, b, c, d = (int(part) for part in match.groups())
        return min(a, 24) * 60 + min(b, 59), min(c, 24) * 60 + min(d, 59)


def _words(value: Any, default: tuple[str, ...], *, limit: int) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):  # 配置快照里的列表是元组
        return default
    words = [item.strip()[:24] for item in value if isinstance(item, str) and item.strip()]
    return tuple(dict.fromkeys(words))[:limit]


def _sources(value: Any) -> dict[str, bool]:
    merged = _default_sources()
    if isinstance(value, Mapping):
        for name in merged:
            merged[name] = config_bool(value.get(name), merged[name])
    return merged


def _quiet(value: Any, default: str) -> str:
    return value.strip() if isinstance(value, str) and _QUIET_RE.match(value) else default


def _limits(o: Mapping[str, Any], d: LifeConfig) -> dict[str, Any]:
    """所有数值字段按「默认值、下界、上界」表统一钳制。"""

    int_spec: dict[str, tuple[int, int]] = {
        "max_sessions_per_day"       : (0, 48),
        "max_llm_calls_per_day"      : (0, 500),
        "max_items_per_session"      : (1, 12),
        "max_comments_per_item"      : (0, 20),
        "max_watch_per_session"      : (0, 3),
        "max_deep_reads_per_session" : (0, 2),
        "research_max_rounds"        : (1, 5),
        "park_days"                  : (1, 30),
        "max_active_works"           : (0, 3),
        "work_start_gap_days"        : (1, 60),
        "dossier_keep_days"          : (30, 1095),
        "max_vision_per_session"     : (0, 6),
        "max_watch_requests_per_day" : (0, 20),
        "max_watch_llm_calls_per_day": (0, 500),
        "watch_windows"              : (1, 12),
        "watch_window_seconds"       : (30, 300),
        "max_open_threads"           : (0, 5),
        "thread_max_steps"           : (1, 10),
        "episode_detail_days"        : (1, 60),
        "episode_keep_days"          : (1, 365),
        "term_candidate_days"        : (1, 365),
        "term_fading_days"           : (1, 365),
        "term_forget_days"           : (1, 730),
        "max_memes"                  : (0, 2000),
        "learning_keep_days"         : (1, 730),
        "max_meme_bytes"             : (1024, 8 * 1024 * 1024),
    }
    float_spec: dict[str, tuple[float, float]] = {
        "min_session_gap_minutes": (0.0, 1440.0),
        "session_probability"    : (0.0, 1.0),
        "choice_temperature"     : (0.5, 100.0),
        "activity_window_minutes": (15.0, 1440.0),
        "activity_limit_minutes" : (1.0, 1440.0),
        "failure_backoff_minutes": (0.0, 1440.0),
        "wind_down_minutes"      : (0.0, 360.0),
        "active_use_probability" : (0.0, 1.0),
        "suggest_cooldown_hours" : (0.0, 720.0),
    }
    values: dict[str, Any] = {}
    for name, (low, high) in int_spec.items():
        values[name] = config_int(o.get(name), getattr(d, name), minimum=low, maximum=high)
    for name, (flow, fhigh) in float_spec.items():
        values[name] = config_float(o.get(name), getattr(d, name), minimum=flow, maximum=fhigh)
    return values


def _session_minutes(value: Any) -> dict[str, tuple[int, int]]:
    merged = dict(SESSION_MINUTES)
    if isinstance(value, Mapping):
        for name, default in SESSION_MINUTES.items():
            pair = value.get(name)
            if (
                isinstance(pair, (list, tuple))
                and len(pair) == 2
                and all(isinstance(n, int) and not isinstance(n, bool) for n in pair)
            ):
                low, high = max(1, min(pair)), min(240, max(pair))
                merged[name] = (low, max(low, high))
            else:
                merged[name] = default
    return merged


def _affinity(value: Any) -> dict[str, tuple[str, ...]]:
    merged = dict(ACTIVITY_AFFINITY)
    if isinstance(value, Mapping):
        for name in ACTIVITY_AFFINITY:
            words = value.get(name)
            if isinstance(words, (list, tuple)):
                merged[name] = tuple(w.strip() for w in words if isinstance(w, str) and w.strip())[
                    :20
                ]
    return merged


def parse_life_config(raw: Any) -> LifeConfig:
    o = raw if isinstance(raw, Mapping) else {}
    d = LifeConfig()
    return LifeConfig(
        enabled        = config_bool(o.get("enabled"), d.enabled),
        travel_enabled = config_bool(o.get("travel_enabled"), d.travel_enabled),
        sources        = _sources(o.get("sources")),
        seed_interests=_words(o.get("seed_interests"), d.seed_interests, limit=60),
        activity_affinity = _affinity(o.get("activity_affinity")),
        session_minutes   = _session_minutes(o.get("session_minutes")),
        browse_when_busy  = config_bool(o.get("browse_when_busy"), d.browse_when_busy),
        quiet_hours       = _quiet(o.get("quiet_hours"), d.quiet_hours),
        memes_enabled     = config_bool(o.get("memes_enabled"), d.memes_enabled),
        meme_auto_approve = config_bool(o.get("meme_auto_approve"), d.meme_auto_approve),
        blocked_keywords=_words(o.get("blocked_keywords"), (), limit=200),
        **_limits(o, d),
    )


def _plugin_options(context: Any) -> Mapping[str, Any]:
    settings = context.get_settings_snapshot()
    plugins  = settings.config.get("plugins", {})
    raw      = plugins.get(PLUGIN_NAME, {}) if isinstance(plugins, Mapping) else {}
    return raw if isinstance(raw, Mapping) else {}


def load_life_config(context: Any) -> LifeConfig:
    """每次调用都读当前配置快照，改 ``enabled`` 后下一次检查即生效。"""

    return parse_life_config(_plugin_options(context))


def route_configured(context: Any, route: str) -> bool:
    """``ai.routes.<route>`` 是否配了模型；缺失时上网只记“模型未配置”。"""

    ai     = _plugin_options(context).get("ai")
    routes = ai.get("routes") if isinstance(ai, Mapping) else None
    return isinstance(routes, Mapping) and bool(routes.get(route))
