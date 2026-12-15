"""聊天侧取用：从内存快照里挑出和当前话题相关的一两点，写成文本块。无网络、无模型、不碰磁盘。

聊天侧只拿相关的少量内容，不报清单、不念内部字段；打算和完成分开；她最近说过的不再推给她。
交出去的经历、查明白的事和日记另外返回它们的键（``shown_keys``，和发布到统一记忆时用的键一样），
聊天据此不再放她自我页里只引用这几条的行，同一件事不说两遍。
"""

from __future__ import annotations

import random
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from . import chat_topics as chat_topics_mod
from . import knowledge, resonance, stats, threads, watch_requests
from . import works as works_mod
from .config import LifeConfig
from .lifecycle import expression_status, heard_in_chat, is_experience
from .safety import is_blocked, is_profane, mentions_topic, normalize_for_match, overlap
from .stats import DAY, day_key, episode_day, life_date
from .stores import LifeStore, queue_for_lookup

MAX_TEXT_CHARS       = 500
MAX_USER_RECENT      = 8
MAX_BOT_RECENT       = 6
MAX_UNKNOWN_TERMS    = 3
MAX_UNKNOWN_CHARS    = 12
MAX_EXCLUDE_IDS      = 20
SHARE_WINDOW_HOURS   = 48
MAX_SHARE            = 6
SHARE_LEARNING_DAYS  = 3
ASK_EPISODES         = 3
ASK_DAYS             = 2
PAST_DAYS            = 7
TOPIC_DAYS           = 3
USE_FRESH_DAYS       = 21
MAX_UNDERSTOOD       = 3
_MIN_OVERLAP         = 2
MAX_LINKS            = 1
MAX_WATCH_IDS        = 3
MAX_VERIFIED_MEANING = 120
MAX_THREAD_NOTES     = 2  # 在查的小课题交给聊天时最多带几条最近的发现
# reply：每轮回复前；proactive：主动开口要可以说的事；probe：在不在；followups：取看完视频的回话；
# told：回话发出后的回执。
_MODES = ("proactive", "probe", "followups", "told")

# 问法的提示词：每一类只认指向那件事的说法（问她最近在刷什么、要视频链接、问她查的那件事……），
# “有意思的”“地址”“收获”“这周”这类在别的话里也常出现的词单独出现不算。拿不准时给少不给多：
# 给出的素材她会当真去接，没给的她照样能按人设聊。
_ASK_RE = re.compile(
    r"最近[都在有还]*(?:干|忙|看|玩|刷|做)(?:了|到|着)?[点些]?(?:啥|什么|嘛)"
    r"|今天[都还]*(?:干|做|忙|玩|看|刷)(?:了)?[点些]?(?:啥|什么|嘛)"
    r"|刷(?:到|了)[点些]?(?:啥|什么)|看了[点些]?(?:什么|啥)|在(?:看|干|忙|玩|刷)(?:嘛|什么|啥)|干啥呢"
    r"|最近有(?:什么|啥)|有(?:什么|啥)(?:好玩|好看|有趣|有意思)的|有(?:什么|啥)推荐"
)
_PAST_RE = re.compile(r"昨天|前天|前几天|上周|之前|以前|上次|那天|这几天|前阵子")
_LINK_RE = re.compile(
    r"链接|BV号|av号|原视频|出处|哪个视频|什么视频|哪个up|(?:up|UP)主是谁"
    r"|(?:视频|那条|那集|你说的那个|你刚说的).{0,4}(?:叫啥|叫什么|谁做的|谁发的)"
    r"|(?:发|给)我.{0,3}(?:链接|视频|地址)",
    re.IGNORECASE,
)
_PLAN_RE = re.compile(
    r"(?:等会|待会|一会|今晚|晚上|明天|下午|晚点|接下来|周末).{0,6}(?:干嘛|干什么|干啥|做什么|做啥|有什么安排|有啥安排|打算|去哪|忙什么)"
    r"|有什么打算|有啥打算|有什么安排|有啥安排|打算(?:干|做)"
)
_LEARN_RE = re.compile(
    r"学到(?:了)?(?:啥|什么)|有(?:什么|啥)收获|你.{0,4}有(?:什么|啥)(?:变化|长进)"
)
# 问她在研究、在查什么，或者问她查的那件事查到哪了。
_RESEARCH_RE = re.compile(
    r"(?:在|最近)[^，。！？?\s]{0,6}(?:研究|琢磨|钻研|查)(?:些|点)?(?:什么|啥)"
    r"|小课题|查(?:到|得|出)(?:哪|怎么样|啥|什么|来)"
)
_SHOW_RE = re.compile(
    r"(?:片单|清单|笔记|作品|你写的|你整理的).{0,6}(?:发我|给我看|看看)"
    r"|(?:发我|给我看看|让我看看).{0,6}(?:片单|清单|笔记|作品|你写的|你整理的)"
    r"|你(?:的|写的|整理的)(?:片单|清单|笔记|作品|东西).{0,4}呢"
)
LIFE_BUDGET = 780  # xiaoqing_chat 把 life_lines 截在 800 字，留一点余量

_VERBS = {
    "bili_popular": "刷B站热门，点开了",
    "bili_ranking": "翻B站排行榜，点开了",
    "bili_search" : "在B站搜东西，点开了",
    "zhihu_hot"   : "看知乎热榜，点开了",
    "weibo_hot"   : "刷微博热搜，看了",
    "baidu_hot"   : "看百度热搜，看了",
}

_LIFE_HEADER = (
    "你最近上网看到的（你自己的经历，也只是你生活里上网的这一部分）。"
    "聊到相关的或被问起时可以从这里取，说哪件、说多少随当时的话头。"
    "事实照记录：谁做的、你看到了多少（多半是扫了简介、弹幕和评论区）；"
    "感想可以用自己的话重新说，记录外的细节就是记不清："
)
_SLANG_HEADER = "你在网上学到的说法（帮你听懂对方；对得上时也可以自己用）："
_GUIDE        = "这些是依据，不是要讲的清单。打算和做完分开说；兴趣变了要前后都有记录才算。"


def clean_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """校验并截断聊天发来的请求；类型不对的字段按空处理。"""

    def texts(key: str, limit: int, chars: int, *, newest: bool = True) -> list[str]:
        value = payload.get(key)
        if not isinstance(value, list):
            return []
        found = [v.strip()[:chars] for v in value if isinstance(v, str) and v.strip()]
        return found[-limit:] if newest else list(dict.fromkeys(found))[:limit]

    text   = payload.get("text")
    text   = text.strip()[:MAX_TEXT_CHARS] if isinstance(text, str) else ""
    mode   = payload.get("mode", "reply")
    recent = texts("recent", MAX_USER_RECENT, 200)
    if mode not in _MODES:
        mode = "reply"
    return {
        "mode"      : mode,
        "exclude"   : texts("exclude_ids", MAX_EXCLUDE_IDS, 40, newest=False),
        "text"      : text,
        "recent"    : recent,
        "context"   : " ".join([text, *recent[-2:]]),  # 挑经历、小课题、作品、词条时拿来对话题
        "bot_recent": texts("bot_recent", MAX_BOT_RECENT, 200),
        "unknown"   : texts("unknown_terms", MAX_UNKNOWN_TERMS, MAX_UNKNOWN_CHARS, newest=False)
        if payload.get("is_private") is False
        else [],
        # 朋友请她看的视频：这条消息里发来的链接、这个会话之前的请求编号、聊天侧会不会在看完后去回话，
        # 以及聊天侧回执说过了的请求（``told`` 模式）。
        "links"    : texts("video_links", MAX_LINKS, watch_requests.LINK_CHARS, newest=False),
        "watch_ids": texts("watch_ids", MAX_WATCH_IDS, 16, newest=False),
        "followup" : payload.get("followup") is True,
        "told"     : texts("told_ids", MAX_WATCH_IDS * 2, 16, newest=False),
        # 本群黑话块这一轮已经解释了的说法：这里不再解释、也不再推荐顺手用。
        "explained": texts("explained_terms", 6, MAX_UNKNOWN_CHARS, newest=False),
        # 群里最近的话题词（聊天侧只从群聊、只取能自然提起的给）；私聊一律不收。回复时是这两三天
        # 的几个，主动开口时是这个群还记着的全部，用来认出哪些经历是这个群聊到才去搜的。
        "topics": (
            []
            if payload.get("is_private") is not False
            else chat_topics_mod.clean_topics(
                payload.get("topics"),
                chat_topics_mod.MAX_TOPICS_KNOWN
                if mode == "proactive"
                else chat_topics_mod.MAX_TOPICS_PER_TURN,
            )
        ),
    }


def _day_label(at: datetime, moment: datetime) -> str:
    gap = (life_date(moment) - life_date(at)).days
    return {0: "今天", 1: "昨天", 2: "前天"}.get(gap, f"{at.month}月{at.day}日")


def echoed(title: str, bot_recent: list[str]) -> bool:
    """略过最近已提过的标题：标题里有连续六个字在她最近的回复里出现过。"""

    folded = normalize_for_match(title)
    spoken = normalize_for_match(" ".join(bot_recent))
    if not folded or not spoken:
        return False
    width = min(6, len(folded))
    return any(folded[i : i + width] in spoken for i in range(len(folded) - width + 1))


def _relevance(context_text: str, body: str, words: Iterable[str]) -> int:
    """标题和话题按字面重合，短提示词要求完整匹配。"""

    folded = normalize_for_match(context_text)
    score  = overlap(context_text, body)
    return score + _MIN_OVERLAP if any(mentions_topic(folded, w) for w in words) else score


def _episode_relevance(episode: dict[str, Any], context_text: str) -> int:
    """经历对话题：标题和话题算字面重合，话题词和 ``cues`` 原样出现就算对上。"""

    topics = episode["topics"]
    body   = " ".join([episode["title"], *topics])
    return _relevance(context_text, body, [*topics, *episode.get("cues", [])])


def recent_episodes(store: LifeStore, now: float, age: float) -> list[dict[str, Any]]:
    rows = (row for row in store.episodes if is_experience(row) and 0 <= now - row["at"] <= age)
    return sorted(rows, key=lambda row: row["at"], reverse=True)


def select_episodes(
    store: LifeStore, req: dict[str, Any], moment: datetime
) -> list[dict[str, Any]]:
    """先按时间与来源选可见经历，普通聊天只取切题的一条。"""
    now    = moment.timestamp()
    text   = req["text"]
    asking = bool(_ASK_RE.search(text))
    named  = {
        day_key(moment - timedelta(days=n))
        for n, word in ((1, "昨天"), (2, "前天"))
        if word in text
    }
    linking = bool(_LINK_RE.search(text))
    days    = ASK_DAYS if asking else TOPIC_DAYS
    if linking or _PAST_RE.search(text):
        days = PAST_DAYS
    context = req["context"]
    follow  = bool(re.search(r"刚说|那个|那条|那段|你提到", text))
    recent  = recent_episodes(store, now, DAY * days)
    if named:
        recent = [row for row in recent if episode_day(row, moment.tzinfo) in named]
    if follow or linking:
        # 追问时从上一条回复还原所指；只有一个候选的视频链接也能明确归属。
        prior = " ".join(req["bot_recent"][-2:])
        for row in recent:
            if (
                _episode_relevance(row, context) >= _MIN_OVERLAP
                or _episode_relevance(row, prior) >= _MIN_OVERLAP
            ):
                return [row]
        if linking and len(recent) == 1:
            return recent
    return [
        row
        for row in recent
        if not echoed(row["title"], req["bot_recent"])
        and (asking or _episode_relevance(row, context) >= _MIN_OVERLAP)
    ][: ASK_EPISODES if asking else 1]


_HIGHLIGHT_WHERE = {
    "comment"   : "评论区有一句",
    "danmaku"   : "弹幕里有一句",
    "passage"   : "里面有一句",
    "transcript": "视频里有人说",
    "item"      : "标题简介里写着",
}
_FEELING_WORDS = {"like": "你挺喜欢", "meh": "你觉得一般", "dislike": "你不太喜欢"}


def heard_here(episode: dict[str, Any], req: dict[str, Any]) -> bool:
    """只在原话题与当前会话相符时提起群聊来源。"""

    topic = episode.get("chat_topic") or ""
    return bool(topic) and chat_topics_mod.match(req["topics"], topic) is not None


def episode_line(
    episode: dict[str, Any],
    moment: datetime,
    cfg: LifeConfig,
    *,
    link: bool   = False,
    here: bool   = False,
    retell: bool = False,
) -> str:
    """按实际阅读深度和本地时间转述材料，只有询问链接或主动分享时附上来源地址。"""
    at    = datetime.fromtimestamp(episode["at"], moment.tzinfo)
    title = episode["title"]
    who   = f"（UP主 {episode['uploader']}）" if episode["uploader"] else ""
    tail  = f"（链接 {episode['url']}）" if link and episode["url"] else ""
    label = _day_label(at, moment)
    if (moment - at).days >= cfg.episode_detail_days:
        return f"- {label}刷到过「{title}」{who}（细节记不清了）{tail}"
    parts = [f"- {label} {at:%H:%M} {_opening(episode, title, who)}"]
    if here:
        parts.append(f"听群里在聊「{episode['chat_topic']}」才去搜的")
    # B站简介经常只有一个“-”，只转述有实际内容的简介。
    gist = episode["gist"]
    if len(normalize_for_match(gist)) >= 2:
        parts.append(f"讲的是：{gist[:180]}")
    if episode["highlight"]:
        where = _HIGHLIGHT_WHERE.get(episode["highlight_from"], "里面有一句")
        parts.append(f"{where}：「{episode['highlight']}」")
    if retell and episode["highlight"]:
        feeling = _FEELING_WORDS.get(episode["feeling"], "")
        if feeling:
            parts.append(feeling)
    elif episode["reaction"]:
        parts.append(f"你当时觉得：{episode['reaction']}")
    return "，".join(parts) + tail


def _opening(episode: dict[str, Any], title: str, who: str) -> str:
    """按读到多少（``depth``）说清动作：看了字幕、认真读了、查百科 / 翻维基读了，否则扫了一眼。"""

    source = episode["source"]
    depth  = episode["depth"]
    if source == "baike_read":
        return f"查百科读了「{title}」{who}"
    if source == "wiki_read":
        return f"翻维基读了「{title}」{who}"
    if source.startswith("bili_") and episode.get("video"):
        return f"点开看了「{title}」{who}，{episode['video']['seen']}"
    if source.startswith("bili_") and depth == "watched":
        rough = "个大概" if episode["subtitle_partial"] else ""
        return f"点开看了「{title}」{who}，跟着字幕看了{rough}"
    if source.startswith("bili_") and depth == "read":
        return f"点开了「{title}」{who}，认真读了简介和UP主的说明"
    return f"{_VERBS.get(source, '上网看到了')}「{title}」{who}"


def current_line(store: LifeStore, now: float) -> str:
    """正在名义浏览时段内：她知道自己在刷什么，但不含任何还没刷到的标题。"""

    current = store.state["current"]
    if not current or not current["start"] <= now < current["end"]:
        return ""
    choice = current["choice"]
    query  = current["query"]
    if choice == "hot_scroll":
        doing = _VERBS.get(current["source"], "刷热榜").split("，", 1)[0]
    elif choice == "interest_dive":
        doing = f"B站搜〔{query}〕" if query else "B站搜东西"
    elif choice == "thread_continue":
        doing = "接着查一个小问题"
    elif choice == "work_on":
        doing = "整理自己的小作品"
    elif choice == "requested_watch":
        doing = "看朋友发来的视频"
    else:
        doing = "查百科里的一个说法"
    return f"你这会儿正在{doing}。"


def wants_plans(text: str) -> bool:
    return bool(_PLAN_RE.search(text))


def diary_key(entry: dict[str, Any]) -> str:
    """一篇日记在统一记忆里的键（``memory_bridge.diary_op`` 用的也是它）。"""

    return f"diary:{entry['day']}"


def _learned(row: dict[str, Any]) -> str:
    return knowledge.hedge(row["text"], row["confidence"])


def _recent_learnings(store: LifeStore, now: float) -> list[dict[str, Any]]:
    # 研究结论的引用由收束阶段核对，保留原始来源编号与单来源的不确定性。
    found = [row for row in store.learnings if row["created_at"] <= now]
    return sorted(found, key=lambda row: row["created_at"], reverse=True)


def matching_learning(store: LifeStore, req: dict[str, Any], now: float) -> dict[str, Any] | None:
    """被问起学到了什么、或话题对得上的最近一条自己查明白的事。"""

    asked = bool(_LEARN_RE.search(req["text"]))
    return next(
        (
            row
            for row in _recent_learnings(store, now)
            if asked
            or _relevance(
                req["context"],
                row["text"],
                [row["topic"], *row.get("cues", [])],
            )
            >= _MIN_OVERLAP
        ),
        None,
    )


def matching_thread(store: LifeStore, req: dict[str, Any]) -> dict[str, Any] | None:
    """她手上还没查完的小课题：被问起在研究什么时给最近动过的一个，否则只给和话题对得上的。"""

    asked  = bool(_RESEARCH_RE.search(req["text"]))
    active = sorted(
        threads.active_threads(store.threads), key=lambda row: row["updated_at"], reverse=True
    )
    return next(
        (
            row
            for row in active
            if asked
            or _relevance(req["context"], row["title"], [row["topic"], *row.get("cues", [])])
            >= _MIN_OVERLAP
        ),
        None,
    )


def thread_line(thread: dict[str, Any]) -> str:
    """在查的事照实说到哪一步：起因、最近的发现，以及还没查完。"""

    state = "查得差不多了，还没整理成结论" if thread["status"] == "reviewing" else "还在查，没查完"
    found = [note["note"] for note in threads.live_notes(thread)][-MAX_THREAD_NOTES:]
    parts = [f"- 你在查一个小问题「{thread['title']}」（{state}）"]
    if thread["why"]:
        parts.append(f"起因：{thread['why']}")
    if found:
        parts.append("目前查到：" + "；".join(found))
    return "，".join(parts)


# 她这会儿能不能马上看（``planner.watch_readiness``）的说法；忙的时候另带作息活动。
_READY = {
    "now"               : "你这会儿正好有空，已经点开开始看了",
    "session_running"   : "你这会儿在刷别的，刷完就看",
    "asleep"            : "你在睡觉，醒了再看",
    "before_sleep"      : "你快睡了，明天再看",
    "winding_down"      : "你快睡了，明天再看",
    "requests_exhausted": "今天答应看的视频已经有好几个了，这个明天看",
    "llm_exhausted"     : "今天看视频的精力用光了，明天再看",
}
# 没看成的原因（``watching`` 记的原因码）的说法；没列出的统称出了点状况。
_FAIL_WHY = {
    "media_unavailable": "视频打不开",
    "bad_link"         : "链接打不开",
    "short_link_failed": "链接打不开",
    "part_not_found"   : "链接打不开",
    "blocked_topic"    : "这个视频你不想看",
    "llm_exhausted"    : "那天没精力看了",
}
_WATCH_ASK_RE = re.compile(r"看了(?:吗|没|么)|看完|看没看|好看吗|怎么样|咋样|感觉如何|觉得如何")
MAX_FOLLOWUPS = 3


def _ready_text(ready: str, activity: str) -> str:
    if ready in ("busy", "activity_busy"):
        return f"你这会儿在{activity or '忙'}，空了再看"
    return _READY.get(ready, "等你有空再看")


def _watched_link(store: LifeStore, key: str, now: float) -> dict[str, Any] | None:
    """这个 BV 号、这一 P 这几天专门看过（朋友请她看的、/life watch 的）的经历；短链接和 av 号认不出来
    （经历里记的是 BV 号链接）。"""

    return next(
        (
            e
            for e in reversed(store.episodes)
            if e["activity"] in ("requested_watch", "video_watch")
            and e["at"] <= now
            and now - e["at"] <= PAST_DAYS * DAY
            and watch_requests.video_key(e["url"]) == key
        ),
        None,
    )


def followup_lines(
    store: LifeStore, row: dict[str, Any], moment: datetime, cfg: LifeConfig
) -> list[str]:
    """一个看完或没看成的请求的回话材料：看完的给那条经历（看了多少、讲了什么、她的感受和触动她的那一刻）。"""

    if row["status"] == watch_requests.FAILED:
        return [f"你答应看的那个视频没看成：{_FAIL_WHY.get(row['reason'], '出了点状况没看成')}"]
    episode = next((e for e in store.episodes if e["id"] == row["episode_id"]), None)
    if episode is None:
        return ["你答应看的那个视频看过了，可细节已经记不清了"]
    return ["你答应看的那个视频看完了：", episode_line(episode, moment, cfg)]


@dataclass(slots=True)
class WatchTurn:
    """朋友请她看视频这件事在这一轮的结果。"""

    lines      : list[str] = field(default_factory=list)
    reply      : dict[str, Any] | None = None  # 交回聊天侧的登记结果 {id, status}
    told       : list[str] = field(default_factory=list)  # 对方正问起、这一轮当场说的请求 ID
    episode_ids: list[str] = field(default_factory=list)  # 材料里给了细节的经历
    dirty      : bool = False


def watch_lines(
    store: LifeStore,
    req: dict[str, Any],
    moment: datetime,
    cfg: LifeConfig,
    ready: str,
    activity: str,
) -> WatchTurn:
    """登记新链接，根据本会话的请求编号提供进度和回话材料。"""

    now  = moment.timestamp()
    turn = WatchTurn()
    for link in req["links"]:
        key = watch_requests.video_key(link)
        if not key:
            continue
        earlier = _watched_link(store, key, now)
        if earlier is not None:
            turn.lines += ["对方发来的这个视频你之前专门看过：", episode_line(earlier, moment, cfg)]
            turn.episode_ids.append(earlier["id"])
            turn.reply = {"id": "", "status": "watched"}
            continue
        row, new = watch_requests.register(store.state, link, now)
        if row is None:
            turn.lines.append(
                "对方发来一个视频想让你看，可你答应要看的已经排了好几个，这个先看不了，照实说"
            )
            turn.reply = {"id": "", "status": "full"}
            continue
        turn.dirty = turn.dirty or new
        if new:
            then = "看完你会自己回来跟对方说说" if req["followup"] else "对方之后问起你就能说"
            turn.lines.append(
                f"对方发来一个B站视频想让你看（你还没点开，不知道里面是什么）。{_ready_text(ready, activity)}；"
                f"{then}。没看之前别说得像看过"
            )
        else:
            doing = "正在看" if row["status"] == watch_requests.WATCHING else "还排着队"
            turn.lines.append(f"对方发来的这个视频你已经答应看了，{doing}，还没看完")
        turn.reply = {"id": row["id"], "status": ready if new else "pending"}
    asked = bool(_WATCH_ASK_RE.search(req["text"]))
    for request_id in req["watch_ids"]:
        row = watch_requests.get(store.state, request_id)
        if row is None or (turn.reply is not None and turn.reply["id"] == request_id):
            continue
        if row["status"] == watch_requests.QUEUED:
            turn.lines.append("- 对方之前发给你的视频你还没看（排着队，有空就看）")
        elif row["status"] == watch_requests.WATCHING:
            turn.lines.append("- 对方之前发给你的视频你正在看，还没看完")
        elif row["status"] in (watch_requests.DONE, watch_requests.FAILED):
            turn.lines += followup_lines(store, row, moment, cfg)
            turn.episode_ids += [row["episode_id"]] if row["episode_id"] else []
            if asked:
                turn.told.append(request_id)
            else:
                turn.lines.append("（对方没问起的话不用急着说，你会单独找对方说）")
    return turn


def followups(store: LifeStore, moment: datetime, cfg: LifeConfig) -> list[dict[str, Any]]:
    """聊天侧取回话：看完或没看成、还没说给对方的请求（至多 3 个），每个一段材料；交出去的记下时间等回执。"""

    rows  = watch_requests.followups(store.state, moment.timestamp())[:MAX_FOLLOWUPS]
    found = []
    for row in rows:
        line = "\n".join(followup_lines(store, row, moment, cfg))
        found.append({"id": row["id"], "status": row["status"], "line": line})
    watch_requests.hand(rows, moment.timestamp())
    return found


def build_life_lines(
    store: LifeStore,
    req: dict[str, Any],
    moment: datetime,
    cfg: LifeConfig,
    watch: WatchTurn,
    routine_slots: list[str] | None,
) -> tuple[str, list[str], list[str]]:
    """材料按来源顺序拼接为一段；只有实际交出的正文才带上相应的键。"""
    now                                          = moment.timestamp()
    rows: list[tuple[str, list[str], list[str]]] = []
    if watch.lines:
        rows.append(("\n".join(watch.lines), watch.episode_ids, watch.episode_ids))
    doing = current_line(store, now)
    if doing:
        rows.append((doing, [], []))
    if wants_plans(req["text"]) and routine_slots:
        rows.append(("接下来的安排：" + "；".join(routine_slots[:3]), [], []))
    show = bool(_SHOW_RE.search(req["text"]))
    work = works_mod.pick_work(store.works, req["context"], now, any_work=show)
    if work:
        rows.append((works_mod.excerpt_block(work) if show else works_mod.work_line(work), [], []))
    if learning := matching_learning(store, req, now):
        rows.append((f"- {_learned(learning)}", [], [f"learning:{learning['id']}"]))
    if thread := matching_thread(store, req):
        rows.append((thread_line(thread), [], []))
    for episode in select_episodes(store, req, moment):
        key = episode["id"]
        if key not in watch.episode_ids:
            line = episode_line(
                episode,
                moment,
                cfg,
                link = bool(_LINK_RE.search(req["text"])),
                here = heard_here(episode, req),
            )
            rows.append((line, [key], [key]))
    diary = store.state["diary"]
    if _ASK_RE.search(req["text"]) and diary.get("day") == day_key(moment) and diary.get("text"):
        rows.append((f"今天的生活记录：{diary['text']}", [], [diary_key(diary)]))
    lines: list[str] = []
    ids  : list[str] = []
    shown: list[str] = []
    left             = LIFE_BUDGET - len(_LIFE_HEADER) - len(_GUIDE) - 1
    for line, episode_ids, shown_keys in rows:
        if len(line) + 1 <= left:
            lines.append(line)
            left -= len(line) + 1
            ids.extend(episode_ids)
            shown.extend(shown_keys)
        elif watch.lines and line == rows[0][0]:
            watch.told.clear()
    body = "\n".join([_LIFE_HEADER, *lines, _GUIDE]) if lines else ""
    return body, ids, list(dict.fromkeys(shown))


def share_candidates(
    store: LifeStore, req: dict[str, Any], moment: datetime, cfg: LifeConfig
) -> list[dict[str, Any]]:
    now        = moment.timestamp()
    candidates = []
    work       = works_mod.share_candidate(store.works, moment)
    if work and work["episode_id"] not in req["exclude"]:
        candidates.append({**work, "heard_here": False})
    for row in _recent_learnings(store, now):
        key = f"learning:{row['id']}"
        if key not in req["exclude"] and now - row["created_at"] <= SHARE_LEARNING_DAYS * DAY:
            topics = [row["topic"]]
            candidates.append(
                {"episode_id": key, "line": _learned(row), "topics": topics, "heard_here": False}
            )
            break
    for episode in recent_episodes(store, now, SHARE_WINDOW_HOURS * 3600):
        key   = episode["id"]
        here  = heard_here(episode, req)
        liked = episode["feeling"] in ("like", "mixed") and episode["reaction"]
        if key in req["exclude"] or not (here or liked or episode["share"] or episode["highlight"]):
            continue
        line = episode_line(episode, moment, cfg, link=True, here=here, retell=True)
        candidates.append(
            {
                "episode_id": key,
                "topics"    : episode["topics"],
                "heard_here": here,
                "line"      : line.removeprefix("- "),
            }
        )
        if len(candidates) >= MAX_SHARE:
            break
    return candidates


def understood_terms(store: LifeStore, req: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    haystack = normalize_for_match(" ".join([req["text"], *req["recent"][-3:]]))
    found    = [
        (key, entry)
        for key, entry in store.terms.items()
        if entry["status"] in ("candidate", "known", "fading") and len(key) >= 2 and key in haystack
    ]
    found.sort(key=lambda pair: len(pair[0]), reverse=True)
    return found[:MAX_UNDERSTOOD]


def _term_line(entry: dict[str, Any]) -> str:
    usage   = entry["usage"]
    meaning = f"{entry['meaning']}，{usage}" if usage else entry["meaning"]
    return f"「{entry['term']}」：{meaning}"


def _cooled(entry: dict[str, Any], now: float, cfg: LifeConfig) -> bool:
    return bool(now - entry["last_suggested"] >= cfg.suggest_cooldown_hours * 3600)


def pick_usable_term(
    store: LifeStore, req: dict[str, Any], now: float, cfg: LifeConfig, rng: random.Random
) -> tuple[str, dict[str, Any]] | None:
    """known 且最近 21 天看到过、和当前话题有重合、她刚没说过、过了冷却的词条挑 1 个。"""

    if rng.random() >= cfg.active_use_probability:
        return None
    context = req["context"]
    spoken  = normalize_for_match(" ".join(req["bot_recent"]))
    for key, entry in store.terms.items():
        if entry["status"] != "known" or now - entry["last_seen"] > USE_FRESH_DAYS * DAY:
            continue
        if key in spoken or not _cooled(entry, now, cfg):
            continue
        score = overlap(context, f"{entry['meaning']} {entry['usage']}")
        if score >= _MIN_OVERLAP:
            return key, entry
    return None


def build_slang_notes(
    store: LifeStore, req: dict[str, Any], now: float, cfg: LifeConfig, rng: random.Random
) -> tuple[str, list[str], bool]:
    heard = understood_terms(store, req)
    for _, entry in heard:
        heard_in_chat(entry, now)
    explained = {normalize_for_match(word) for word in req["explained"]}
    heard     = [(key, entry) for key, entry in heard if key not in explained]
    lines     = [f"- {_term_line(entry)}" for _, entry in heard]
    keys      = [key for key, _ in heard]
    usable    = pick_usable_term(store, req, now, cfg, rng)
    used      = False
    if usable and usable[0] not in explained:
        key, entry = usable
        entry["last_suggested"] = now
        lines.append(f"可以顺手用的：{_term_line(entry)}")
        used = True
        keys.append(key)
    return ("\n".join([_SLANG_HEADER, *lines]) if lines else ""), keys, used


def build_expression_hint(
    store: LifeStore, req: dict[str, Any], now: float, cfg: LifeConfig, rng: random.Random
) -> str:
    if rng.random() < cfg.active_use_probability:
        spoken  = normalize_for_match(" ".join(req["bot_recent"]))
        context = req["context"]
        for entry in store.expressions:
            if (
                expression_status(entry, now, cfg) == "fading"
                or not _cooled(entry, now, cfg)
                or normalize_for_match(entry["pattern"]) in spoken
                or overlap(context, entry["situation"]) < _MIN_OVERLAP
            ):
                continue
            entry["last_suggested"] = now
            hint                    = f"当{entry['situation'].removeprefix('当')}：{entry['pattern']}"
            example                 = entry.get("example")
            return f"{hint}（原话供参考：“{example}”）" if example else hint
    return ""


def verified_unknown(store: LifeStore, words: list[str]) -> list[dict[str, str]]:
    """聊天交来的没确认的说法里，她已经去百科查实了的：把意思交回去，聊天的黑话库据此标成已确认。"""

    rows = []
    for word in words:
        entry = store.terms.get(normalize_for_match(word))
        if entry is not None and entry["verified"] and entry["meaning"]:
            rows.append({"term": word, "meaning": entry["meaning"][:MAX_VERIFIED_MEANING]})
    return rows[:MAX_UNKNOWN_TERMS]


def enqueue_unknown(store: LifeStore, words: list[str], cfg: LifeConfig, moment: datetime) -> bool:
    """群里没确认意思的说法：记下出现在哪几天（只记词本身，不记来自哪个会话），两天以上都出现过、百科查词
    开着才进待查队列。已知、脏话、屏蔽词、30 天内查过没查到的不排。返回是否改了状态。"""

    now, day = moment.timestamp(), day_key(moment)
    changed = False
    for word in words:
        if (
            not word
            or normalize_for_match(word) in store.terms
            or is_profane(word)
            or is_blocked(word, cfg.blocked_keywords)
        ):
            continue
        days, fresh = chat_topics_mod.heard_word(store.state, word, day, now)
        changed = changed or fresh
        if days >= chat_topics_mod.WORD_LOOKUP_DAYS and cfg.source_on("baike_lookup"):
            changed = queue_for_lookup(store.state, word, now) or changed
    return changed


def turn_context(
    store: LifeStore,
    cfg: LifeConfig,
    payload: dict[str, Any],
    moment: datetime,
    rng: random.Random,
    routine_slots: list[str] | None = None,
    *,
    ready: str    = "",
    activity: str = "",
) -> tuple[dict[str, Any] | None, bool]:
    """从内存取本轮材料，并通知调用方是否需要保存状态。"""

    req = clean_payload(payload)
    if req["mode"] == "probe":
        return {"online_life": True}, False
    if req["mode"] == "followups":
        found = followups(store, moment, cfg)
        return ({"followups": found} if found else None), bool(found)
    if req["mode"] == "told":
        changed = watch_requests.mark_told(store.state, req["told"])
        return {"told": req["told"]}, changed
    # 主动开口带来的话题词只用来认出“这个会话聊到才去搜的”经历；回复那几轮已经记过，不重复计数。
    dirty = bool(
        req["topics"]
        and req["mode"] != "proactive"
        and chat_topics_mod.record_heard(
            store.state, req["topics"], moment.timestamp(), cfg.blocked_keywords
        )
    )
    if req["unknown"]:
        dirty = enqueue_unknown(store, req["unknown"], cfg, moment) or dirty
    result: dict[str, Any] = {
        "life_lines"      : "",
        "slang_notes"     : "",
        "expression_hint" : "",
        "episode_ids"     : [],
        "shown_keys"      : [],
        "term_keys"       : [],
        "share_candidates": [],
    }
    if req["mode"] == "proactive":
        candidates = share_candidates(store, req, moment, cfg)
        result.update(
            share_candidates=candidates, episode_ids=[row["episode_id"] for row in candidates]
        )
        return (result if candidates else None), dirty
    now   = moment.timestamp()
    watch = watch_lines(store, req, moment, cfg, ready, activity)
    life_lines, episode_ids, shown_keys = build_life_lines(
        store, req, moment, cfg, watch, routine_slots
    )
    dirty = dirty or watch.dirty
    slang, term_keys, used = build_slang_notes(store, req, now, cfg, rng)
    hint     = build_expression_hint(store, req, now, cfg, rng)
    verified = verified_unknown(store, req["unknown"])
    hearts   = "\n".join(
        f"- {row['text']}"
        for row in resonance.kept_growth(store.growth, now)
        if resonance.took_root(row)
    )
    dirty = dirty or used or bool(hint)
    # 只计数，不单为它落盘：随下一次写入一起保存（重启前没写的这几轮会丢，可以接受）。
    stats.bump(
        store.state,
        day_key(moment),
        {
            "chat.turns"         : 1,
            "chat.life"          : bool(life_lines),
            "chat.heart"         : bool(hearts),
            "chat.slang"         : bool(slang),
            "chat.hint"          : bool(hint),
            "chat.topics_heard"  : len(req["topics"]),
            "chat.verified_terms": len(verified),
            "chat.watch_asked"   : bool(watch.reply),
        },
    )
    if not (life_lines or hearts or slang or hint or verified or watch.reply or watch.told):
        return None, dirty
    result.update(
        life_lines      = life_lines,
        heart_notes     = hearts,
        slang_notes     = slang,
        expression_hint = hint,
        episode_ids     = episode_ids,
        shown_keys      = shown_keys,
        term_keys       = term_keys,
        verified_terms  = verified,
        watch           = watch.reply,
        watch_told      = watch.told,
    )
    return result, dirty
