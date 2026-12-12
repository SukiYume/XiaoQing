"""专门看一个视频：朋友请她看的（``requested_watch`` 活动），以及看完后的整理与提交（/life watch 共用）。

朋友请她看：解析链接和分 P → 标签、弹幕、热评、简介全文和 UP 主置顶 → 按看视频那份预算今天剩下的挑几段
（开头、评论里点名和弹幕最密的时刻、结尾）→ 读字幕、看截图、听没字幕的段 → 1 次 reasoning 整理
（``watch_digest``）→ 提交：经历、词条、表达、视频里人物的说话方式、兴趣、触动她的一刻。请求标成看完，
回话等聊天侧取走；哪一步失败都把请求标成没看成，原因留给回话。这几天专门看过同一个视频就直接用那条经历。
读视频和整理都占 ``stores.WATCH_CALLS``，不动她自己上网用的那份预算。

经历的时间取真实的开始到看完的中点：看完马上就能聊。
"""

from __future__ import annotations

import logging
from typing import Any

from core.shared.log import LogEvent

from . import activity, fetching, resonance, stats, watch_digest, watch_requests
from .activity import SessionDeps, SessionOutcome, Span
from .config import REASONING_ROUTE, LifeConfig
from .digest import DigestResult, extract_json
from .lifecycle import mark_seen
from .planner import REQUESTED, Decision
from .sources import deep, watch
from .sources import video as media
from .sources.base import SourceError, SourceItem
from .stats import DAY
from .stores import WATCH_CALLS, LifeStore, call_limit, new_id, reserve_llm_call
from .video import WATCH_FRAMES, comment_times, plan_windows

log = logging.getLogger(__name__)

VIDEO_WATCH    = "video_watch"  # /life watch 写下的经历的活动名
REUSE_DAYS     = 7  # 这几天专门看过同一个视频就不再看一遍
COMMENTS_FETCH = 20


async def gather(cfg: LifeConfig, deps: SessionDeps, link: str) -> SourceItem:
    """解析链接得到指定分 P，再取标签、弹幕、热评和简介全文 / UP 主置顶；链接坏了或视频取不到时抛错。"""

    blocked = cfg.blocked_keywords
    item    = await media.resolve(deps.fetch, media.parse_request(link), blocked)
    item    = await watch.watch(deps.fetch, item, 1, blocked)
    item, page = await fetching.with_comments(cfg, deps.fetch, item, 1, size=COMMENTS_FETCH)
    return await deep.deep_read(deps.fetch, item, 1, blocked, subtitles=False, reply_page=page)


async def digest_watch(
    store: LifeStore,
    cfg: LifeConfig,
    deps: SessionDeps,
    item: SourceItem,
    day: str,
    previous: str = "",
    *,
    counter: str,
) -> tuple[watch_digest.WatchResult | None, str]:
    """返回（整理结果, 失败原因）；模型调用先占 ``counter`` 这份预算再发出，和读这个视频用的是同一份。
    ``previous`` 是 /life watch 前面各段的摘要。"""

    if not deps.reasoning_ok:
        return None, "model_not_configured"
    if not await reserve_llm_call(store, day, call_limit(cfg, counter), counter):
        return None, "llm_exhausted"
    messages = watch_digest.build_messages(
        persona     = deps.persona,
        item        = item,
        moment      = deps.now(),
        activity    = deps.activity_text,
        known_terms = [t["term"] for t in store.terms.values()],
        previous    = previous,
    )
    try:
        text = await deps.complete(REASONING_ROUTE, messages)
    except Exception as exc:
        log.warning(LogEvent("watch.digest_failed", error=exc))
        return None, "model_failed"
    raw = extract_json(text or "")
    if raw is None:
        return None, "digest_unparseable"
    if deps.on_digest is not None:
        deps.on_digest(raw, [item])
    result = watch_digest.validate(raw, item, cfg.blocked_keywords)
    return (result, "") if result is not None else (None, "digest_invalid")


async def commit(
    store: LifeStore,
    cfg: LifeConfig,
    item: SourceItem,
    result: watch_digest.WatchResult,
    decision: Decision,
    span: Span,
    day: str,
    episode_id: str,
) -> dict[str, Any]:
    """写下这次看视频：经历（同 ID 的就地更新）、词条、表达和说话方式、兴趣证据、触动她的一刻。返回经历。

    ``span`` 是真实的（开始, 看完）时间；经历记在中点。同一条经历再整理一次（/life watch all 接着读完）时
    兴趣证据和触动按内容去重，经历和看视频的统计不再计。
    """

    learned = DigestResult(
        looked_at   = [result.looked],
        terms       = result.terms,
        expressions = [*result.expressions, *result.styles],
    )
    row = activity.episode_rows(learned, [item], decision, *span)[0]
    row.update(
        id    = episode_id,
        gist  = result.summary or row["gist"],
        share = row["share"] or bool(result.resonance and result.resonance.share),
    )
    now = span[1]

    def apply(s: LifeStore) -> None:
        again         = any(e["id"] == episode_id and e["reaction"] for e in s.episodes)
        s.episodes[:] = [e for e in s.episodes if e["id"] != episode_id] + [row]
        activity.learn(s, learned, [row], now)
        if result.resonance is not None:
            resonance.add(s.resonances, result.resonance, row, now)
        mark_seen(s.seen, [item.item_id], now, cfg.episode_keep_days)
        activity.housekeeping(s, cfg, now)
        if again:
            return
        activity.count_experiences(s, [row], day)
        stats.bump(
            s.state,
            day,
            {
                "watch.watched"  : 1,
                "watch.resonance": int(result.resonance is not None),
                "watch.styles"   : len(result.styles),
            },
        )

    await store.mutate(apply)
    return row


def watched_before(store: LifeStore, item: SourceItem, now: float) -> dict[str, Any] | None:
    """这几天专门看过（朋友请她看的、/life watch 的）同一个分 P 的经历。"""

    return next(
        (
            e
            for e in reversed(store.episodes)
            if e["item_id"] == item.item_id
            and e.get("activity") in (REQUESTED, VIDEO_WATCH)
            and now - float(e["at"]) <= REUSE_DAYS * DAY
        ),
        None,
    )


async def _fail(
    store: LifeStore,
    request_id: str,
    reason: str,
    decision: Decision,
    span: Span,
    deps: SessionDeps,
) -> SessionOutcome:
    """没看成：请求记下原因留给回话；这次上网只记时段，不写经历，也不触发她自己上网的失败退避。"""

    await store.mutate(lambda s: watch_requests.fail(s.state, request_id, reason))
    return await activity.record_failure(store, reason, decision, span, deps, failed=False)


def _finish(s: LifeStore, request_id: str, episode_id: str, decision: Decision, real: Span) -> None:
    """看完了：请求记下经历；这次上网按真实看完的时间结束，“正在看”不再挂到名义时段结束。"""

    watch_requests.finish(s.state, request_id, episode_id)
    activity.remember_activity(s.state, decision, *real)
    s.state["current"]          = {}
    s.state["last_session_end"] = real[1]


async def run(
    store: LifeStore, cfg: LifeConfig, decision: Decision, deps: SessionDeps, span: Span, day: str
) -> SessionOutcome:
    """看朋友请她看的那个视频；请求在开始时标成正在看，结束时标成看完或没看成。"""

    request_id = str(decision.params["request_id"])
    request    = watch_requests.get(store.state, request_id)
    if request is None:
        return SessionOutcome("skipped", "request_gone")
    await store.mutate(lambda s: watch_requests.start(s.state, request_id, day))
    # 取材：分 P、弹幕、热评、简介
    try:
        item = await gather(cfg, deps, str(request["link"]))
    except SourceError as exc:
        log.warning(LogEvent("source.failed", source="bili_video", reason_code=exc.reason))
        return await _fail(store, request_id, exc.reason, decision, span, deps)
    except ValueError:
        return await _fail(store, request_id, "bad_link", decision, span, deps)
    if (earlier := watched_before(store, item, span[0])) is not None:
        real = (span[0], max(span[0], deps.now().timestamp()))
        await store.mutate(lambda s: _finish(s, request_id, earlier["id"], decision, real))
        return SessionOutcome("ok", "watched_before", items=1)
    # 按看视频那份预算剩下的挑几段看；一段也看不起时只凭简介、弹幕和评论区
    reader = deps.watch_reader
    width  = float(cfg.watch_window_seconds)
    count  = min(cfg.watch_windows, reader.affordable(width)) if reader is not None else 0
    if reader is not None and count >= 1:
        marks   = [*comment_times(item), *item.peaks]
        windows = plan_windows(float(item.duration_s), marks, count, width)
        item = await reader.read(item, windows, frames=WATCH_FRAMES)
    # 整理并提交
    result, reason = await digest_watch(store, cfg, deps, item, day, counter=WATCH_CALLS)
    if result is None:
        return await _fail(store, request_id, reason, decision, span, deps)
    real    = (span[0], max(span[0], deps.now().timestamp()))
    episode = await commit(store, cfg, item, result, decision, real, day, new_id("e"))
    await store.mutate(lambda s: _finish(s, request_id, episode["id"], decision, real))
    return SessionOutcome("ok", "watched", items=1, episodes=1, terms=len(result.terms))
