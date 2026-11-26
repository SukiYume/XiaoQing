"""聊天侧取用：从内存快照里挑出和当前话题相关的一两点，写成文本块。无网络、无模型、不碰磁盘。

聊天侧只拿相关的少量内容，不报清单、不念内部字段；打算和完成分开；她最近说过的不再推给她。
交出去的经历、查明白的事和日记另外返回它们的键（``shown_keys``，和发布到统一记忆时用的键一样），
聊天据此不再放她自我页里只引用这几条的行，同一件事不说两遍。
"""

from __future__ import annotations

import random
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from . import chat_topics as chat_topics_mod
from . import dossier as dossier_mod
from . import knowledge, reinforce, resonance, stats, watch_requests
from . import methods as methods_mod
from . import works as works_mod
from .config import LifeConfig
from .days import DAY, day_key, episode_day, life_date
from .lifecycle import expression_status, heard_in_chat, is_experience, term_key
from .safety import is_blocked, is_profane, mentions_topic, normalize_for_match, overlap
from .stores import LifeStore, queue_for_lookup
from .threads import DEFAULT_PARK_WHY

RESPONSE_VERSION    = 1
MAX_TEXT_CHARS      = 500
MAX_USER_RECENT     = 8
MAX_BOT_RECENT      = 6
MAX_UNKNOWN_TERMS   = 3
MAX_UNKNOWN_CHARS   = 12
MAX_EXCLUDE_IDS     = 20
SHARE_WINDOW_HOURS  = 48
MAX_SHARE           = 6
SHARE_LEARNING_DAYS = 3
GIST_BRIEF_CHARS    = 60
MAX_PLAN_SLOTS      = 3
HABIT_PREFER        = 100
MAX_ASKED_LEARNINGS = 2
ASK_EPISODES        = 3
ASK_DAYS            = 2
PAST_DAYS           = 7
TOPIC_DAYS          = 3
USE_FRESH_DAYS      = 21
MAX_UNDERSTOOD      = 3
_MIN_OVERLAP        = 2
RECAP_WEEKLY_DAYS   = 7
RECAP_DIARY_DAYS    = 4
RECAP_SNAPSHOT_DAYS = 30
TONE_DAYS           = 14
GROWTH_DAYS         = 30
MAX_LINKS           = 1
MAX_WATCH_IDS       = 3
# reply：每轮回复前；proactive：主动开口要可以说的事；probe：在不在；followups：取看完视频的回话；
# told：回话发出后的回执。
_MODES = frozenset({"proactive", "probe", "followups", "told"})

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
_FOLLOW_RE = re.compile(
    r"(?:那个|这个|那条|这条|刚才|刚说|刚刚|你说的).{0,8}(?:视频|帖子|内容|东西|讲啥|讲什么|是啥|咋回事|怎么回事)"
    r"|讲啥的|讲什么的"
)
_LEARN_RE = re.compile(
    r"学到(?:了)?(?:啥|什么)|有(?:什么|啥)收获|你.{0,4}有(?:什么|啥)(?:变化|长进)"
)
_WEEK_RE = re.compile(
    r"(?:这|本|这一)周(?:过得|怎么样|咋样|都(?:干|在)|在(?:干|忙))|最近过得|这几天过得"
)
_LIKE_RE = re.compile(r"你.{0,4}(?:喜欢|爱)看?(?:什么|啥)|迷上|最近.{0,3}迷|(?:什么|啥)兴趣")
# 追问“后来怎么样了”：话题对得上才召回档案；明说是她查的那件事时，对不上也取最近活跃的那份。
_RECALL_RE = re.compile(r"后来怎么样|后来呢|后来查|弄得怎么样")
_MINE_RE   = re.compile(
    r"你查的那个|你之前(?:研究|查)|还在(?:弄|查)那个|你还在(?:弄|查)"
    r"|你(?:那个|研究的|查的).{0,6}(?:进展|怎么样了)"
)
_SHOW_RE = re.compile(
    r"(?:片单|清单|笔记|作品|你写的|你整理的).{0,6}(?:发我|给我看|看看)"
    r"|(?:发我|给我看看|让我看看).{0,6}(?:片单|清单|笔记|作品|你写的|你整理的)"
    r"|你(?:的|写的|整理的)(?:片单|清单|笔记|作品|东西).{0,4}呢"
)
LIFE_BUDGET = 780  # xiaoqing_chat 把 life_lines 截在 800 字，留一点余量
_METHOD_RE  = re.compile(r"怎么查的|怎么查到|怎么知道的|你是怎么(?:查|找)|去哪(?:查|找)的")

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
_PART_NOTE    = "对方问的是一整天（或这阵子）：上网只是其中一部分，其他的事看人物事实里的生活记录。"
_PLAN_HEADER  = "接下来的安排（只是打算，还没发生）："
_LEARN_HEADER = "你之前自己查明白的（可以用自己的话讲，记录外的细节说大概）："


def clean_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """校验并截断聊天发来的请求；类型不对的字段按空处理。"""

    def texts(key: str, limit: int, chars: int, *, newest: bool = True) -> list[str]:
        value = payload.get(key)
        if not isinstance(value, list):
            return []
        found = [v.strip()[:chars] for v in value if isinstance(v, str) and v.strip()]
        return found[-limit:] if newest else list(dict.fromkeys(found))[:limit]

    text = payload.get("text")
    mode = payload.get("mode") if payload.get("mode") in _MODES else "reply"
    return {
        "mode"      : mode,
        "exclude"   : texts("exclude_ids", MAX_EXCLUDE_IDS, 40, newest=False),
        "text"      : text.strip()[:MAX_TEXT_CHARS] if isinstance(text, str) else "",
        "recent"    : texts("recent", MAX_USER_RECENT, 200),
        "bot_recent": texts("bot_recent", MAX_BOT_RECENT, 200),
        "unknown"   : texts("unknown_terms", MAX_UNKNOWN_TERMS, MAX_UNKNOWN_CHARS, newest=False),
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


def _context(req: dict[str, Any]) -> str:
    """这句话和前两句：挑经历、小课题、作品、词条时拿来对话题的文字。"""

    return " ".join([req["text"], *req["recent"][-2:]])


def _day_label(at: datetime, moment: datetime) -> str:
    gap = (life_date(moment) - life_date(at)).days
    return {0: "今天", 1: "昨天", 2: "前天"}.get(gap, f"{at.month}月{at.day}日")


def echoed(title: str, bot_recent: list[str], width: int = 6) -> bool:
    """标题里连着 ``width`` 个字已经出现在她最近的回复里：她刚说过。回声检查据此不再给（6 个字），
    效果计数据此算她说起了（``MENTION_WIDTH``，说起时常只带标题里的几个字）。"""

    folded = normalize_for_match(title)
    spoken = normalize_for_match(" ".join(bot_recent))
    if not folded or not spoken:
        return False
    width = min(width, len(folded))
    return any(folded[i : i + width] in spoken for i in range(len(folded) - width + 1))


def _relevance(context_text: str, body: str, words: Iterable[str]) -> int:
    """一条素材和眼下的话（``_context``）有多相关：``body`` 和它的字面二元组重合数；``words`` 里有一个词
    （归一化后 ≥2 字）原样出现在话里时再加 ``_MIN_OVERLAP``，单凭它就算对上。经历、小课题、查明白的事、触动
    和兴趣走向都用它，≥ ``_MIN_OVERLAP`` 算对上。

    ``words`` 是话题词和 ``cues``（朋友聊到哪些词时她会想起这条）；``cues`` 不放进 ``body``：都是短词，
    原样出现才算，拆成二元组会和别的话凑出重合。她自己的感想（“太真实了”“挺有意思”）放在哪段话旁边都能
    凑出重合，也不放进 ``body``。
    """

    folded = normalize_for_match(context_text)
    score  = overlap(context_text, body)
    return score + _MIN_OVERLAP if any(mentions_topic(folded, w) for w in words) else score


def _episode_relevance(episode: dict[str, Any], context_text: str) -> int:
    """经历对话题：标题和话题算字面重合，话题词和 ``cues`` 原样出现就算对上。"""

    topics = episode.get("topics", [])
    body   = " ".join([episode.get("title", ""), *topics])
    return _relevance(context_text, body, [*topics, *episode.get("cues", [])])


def _named_days(text: str, moment: datetime) -> set[str]:
    """消息里明说“昨天 / 前天”时，只看那一天。"""

    days: set[str] = set()
    if "昨天" in text:
        days.add(day_key(moment - timedelta(days=1)))
    if "前天" in text:
        days.add(day_key(moment - timedelta(days=2)))
    return days


# 她说起一条经历时可能用到的字段：对方追问时靠它们认出是哪一条。
_SPOKEN_FIELDS = ("title", "reaction", "gist", "highlight")


def followed_up(store: LifeStore, req: dict[str, Any], now: float) -> list[dict[str, Any]]:
    """对方追问“那个视频讲啥的”：取她刚说过的那条（回声抑制在这里不适用，正是要接着说它）。"""

    spoken = " ".join(req["bot_recent"])
    ranked = [
        (overlap(spoken, " ".join(str(e.get(k) or "") for k in _SPOKEN_FIELDS)), e)
        for e in store.episodes
        if float(e["at"]) <= now and now - float(e["at"]) <= PAST_DAYS * DAY
    ]
    ranked = [(score, e) for score, e in ranked if score >= _MIN_OVERLAP]
    ranked.sort(key=lambda pair: (pair[0], float(pair[1]["at"])), reverse=True)
    return [e for _, e in ranked[:1]]


def select_episodes(
    store: LifeStore, req: dict[str, Any], moment: datetime
) -> tuple[list[dict[str, Any]], bool]:
    """返回 (经历, 是否在问近况)。只给她自己刷到的（研究时读到的条目由小课题那一行代表），且已经
    “刷到”（at ≤ 现在）。

    问近况给最近 2 天至多 3 条；问近况又提到过去放宽到 7 天（明说昨天 / 前天就只看那天）；
    问链接 / 哪个视频时按话题挑最相关的 1～2 条；否则话题重合 1 条（提到过去时在 7 天里找）。
    """

    now     = moment.timestamp()
    text    = req["text"]
    asking  = bool(_ASK_RE.search(text))
    past    = bool(_PAST_RE.search(text))
    link    = bool(_LINK_RE.search(text))
    context = _context(req)
    pool    = [
        e
        for e in store.episodes
        if is_experience(e)
        and float(e["at"]) <= now
        and not echoed(str(e.get("title", "")), req["bot_recent"])
    ]
    if _FOLLOW_RE.search(text):
        talked = followed_up(store, req, now)
        if talked:
            return talked, asking
    named = _named_days(text, moment) if asking else set()
    if named:
        day_pool = [e for e in pool if episode_day(e, moment.tzinfo) in named]
        day_pool.sort(key=lambda e: (bool(e.get("share")), float(e["at"])), reverse=True)
        return day_pool[:ASK_EPISODES], asking
    if link:
        recent = [e for e in pool if now - float(e["at"]) <= PAST_DAYS * DAY]
        recent.sort(key=lambda e: (_episode_relevance(e, context), float(e["at"])), reverse=True)
        return recent[:2], asking
    if asking:
        days  = PAST_DAYS if past else ASK_DAYS
        fresh = [e for e in pool if now - float(e["at"]) <= days * DAY]
        fresh.sort(key=lambda e: (bool(e.get("share")), float(e["at"])), reverse=True)
        return fresh[:ASK_EPISODES], asking
    window = PAST_DAYS if past else TOPIC_DAYS
    ranked = [
        (score, e)
        for e in pool
        if now - float(e["at"]) <= window * DAY
        if (score := _episode_relevance(e, context)) >= _MIN_OVERLAP
    ]
    ranked.sort(key=lambda pair: (pair[0], float(pair[1]["at"])), reverse=True)
    return [e for _, e in ranked[:1]], False


_HIGHLIGHT_WHERE = {
    "comment"   : "评论区有一句",
    "danmaku"   : "弹幕里有一句",
    "passage"   : "里面有一句",
    "transcript": "视频里有人说",
    "item"      : "标题简介里写着",
}
_FEELING_WORDS = {"like": "你挺喜欢", "meh": "你觉得一般", "dislike": "你不太喜欢"}


def heard_here(episode: dict[str, Any], req: dict[str, Any]) -> bool:
    """这条经历是不是因为这个会话聊到才去搜的（话题词对得上这个会话最近的话题）。

    话题词不带会话信息；别的群聊出来的话题，在这里只是她自己上网看到的一条内容。
    """

    topic = str(episode.get("chat_topic") or "")
    return bool(topic) and chat_topics_mod.match(req.get("topics") or [], topic) is not None


def _gist_part(episode: dict[str, Any], limit: int) -> str:
    # B站很多视频的简介只有一个“-”：没有内容就不说“讲的是”。
    gist = str(episode.get("gist") or "")
    if len(normalize_for_match(gist)) < 2:
        return ""
    if limit and len(gist) > limit:
        gist = gist[:limit].rstrip("…") + "…"
    return f"，讲的是：{gist}"


def _stance(episode: dict[str, Any]) -> str:
    """她对这条内容的态度（不带当时的原话）。"""

    aspects = episode.get("aspects") or {}
    if episode.get("feeling") == "mixed" and aspects.get("like") and aspects.get("dislike"):
        return f"，你喜欢{aspects['like']}，不太喜欢{aspects['dislike']}"
    word = _FEELING_WORDS.get(str(episode.get("feeling") or ""), "")
    return f"，{word}" if word else ""


SAID_MEANING_CHARS = 30


def _said_part(episode: dict[str, Any], terms: dict[str, dict[str, Any]]) -> str:
    """这条内容底下大家在用、她从这里学到的说法：说起这条时顺口就能用上。"""

    for key in episode.get("term_keys", []):
        entry = terms.get(key)
        if entry is not None and entry.get("meaning"):
            meaning = _clause(str(entry["meaning"]))[:SAID_MEANING_CHARS]
            return f"，这条底下大家在说「{entry['term']}」（{meaning}）"
    return ""


def episode_line(
    episode: dict[str, Any],
    moment: datetime,
    cfg: LifeConfig,
    *,
    link: bool                              = False,
    detail: bool                            = False,
    here: bool                              = False,
    retell: bool                            = False,
    terms: dict[str, dict[str, Any]] | None = None,
) -> str:
    """说清是什么、谁做的、讲了什么，再说她怎么觉得；链接只在对方要的时候给。

    - ``detail``：给完整简介、她记下的那句原文和从这条学到的说法（``terms`` 里查）（只说一条经历时用）。
    - ``here``：这条是这个会话聊到才去搜的。
    - ``retell``：她要拿这件事去跟人说。记下了原文时只带她的态度（喜欢、一般……），话怎么说留到
      开口时对着听的人再想；没记下原文的经历里，当时那句感想是唯一留下的内容，照旧带上。
    """

    at    = datetime.fromtimestamp(float(episode["at"]), moment.tzinfo)
    label = _day_label(at, moment)
    title = str(episode.get("title", ""))
    who   = f"（UP主 {episode['uploader']}）" if episode.get("uploader") else ""
    tail  = f"（链接 {episode['url']}）" if link and episode.get("url") else ""
    if (moment - at).days >= cfg.episode_detail_days:
        return f"- {label}刷到过「{title}」{who}（细节记不清了）{tail}"
    why   = f"（听群里在聊「{episode['chat_topic']}」才去搜的）" if here else ""
    gist  = _gist_part(episode, 0 if detail else GIST_BRIEF_CHARS)
    dense = f"（{episode['dense_moment']}）" if episode.get("dense_moment") else ""
    quote = ""
    if detail and episode.get("highlight"):
        where = _HIGHLIGHT_WHERE.get(str(episode.get("highlight_from") or ""), "里面有一句")
        quote = f"，{where}：「{episode['highlight']}」"
    said = _said_part(episode, terms) if detail and terms else ""
    if retell and quote:
        feel = _stance(episode)
    else:
        feel = f"，你当时觉得：{_clause(episode['reaction'])}" if episode.get("reaction") else ""
    felt = _resonance_part(episode) if detail else ""
    return (
        f"- {label} {at:%H:%M} {_opening(episode, title, who)}{why}{gist}{dense}{quote}{said}"
        f"{feel}{felt}{tail}"
    )


def _clause(text: str) -> str:
    """去掉句末的标点：几段拼成一行时不出现“。；”。"""

    return text.rstrip("。.！!；;，, ")


def _resonance_text(felt: dict[str, Any]) -> str:
    """触动她的那一刻：什么感觉、为什么，和那一刻的原文（已核对）。"""

    where = _HIGHLIGHT_WHERE.get(str(felt["quote_from"]), "里面有一句")
    return f"有一刻让你{felt['emotion']}：{_clause(felt['why'])}（{where}「{felt['quote']}」）"


def _resonance_part(episode: dict[str, Any]) -> str:
    """这条内容里触动她的那一刻；想学的、想带走的一并给。"""

    felt = episode.get("resonance")
    if not felt:
        return ""
    part = f"；{_resonance_text(felt)}"
    if felt["trait"]:
        part += f"；你想学的：{_clause(felt['trait'])}"
    if felt["carry"]:
        part += f"；看完想带走的：{_clause(felt['carry'])}"
    return part


def _opening(episode: dict[str, Any], title: str, who: str) -> str:
    """按读到多少（``depth``）说清动作：看了字幕、认真读了、查百科 / 翻维基读了，否则扫了一眼。"""

    source = str(episode.get("source"))
    depth  = str(episode.get("depth") or "skim")
    if source == "baike_read":
        return f"查百科读了「{title}」{who}"
    if source == "wiki_read":
        return f"翻维基读了「{title}」{who}"
    if source.startswith("bili_") and episode.get("video"):
        return f"点开看了「{title}」{who}，{episode['video']['seen']}"
    if source.startswith("bili_") and depth == "watched":
        rough = "个大概" if episode.get("subtitle_partial") else ""
        return f"点开看了「{title}」{who}，跟着字幕看了{rough}"
    if source.startswith("bili_") and depth == "read":
        return f"点开了「{title}」{who}，认真读了简介和UP主的说明"
    return f"{_VERBS.get(source, '上网看到了')}「{title}」{who}"


def select_thread(
    store: LifeStore, req: dict[str, Any], asking: bool
) -> tuple[str, dict[str, Any] | None]:
    """话题对得上（标题和起因的字面重合，或 ``cues`` 原样出现）或问近况时给 1 个小课题；在查的写“在查”，
    查完的写收获。返回（行, 小课题）。"""

    context                                 = _context(req)
    best: tuple[int, dict[str, Any]] | None = None
    for thread in store.threads:
        if thread.get("status") == "dropped":
            continue
        body  = f"{thread.get('title', '')} {thread.get('why', '')}"
        score = _relevance(context, body, thread.get("cues", []))
        if asking and thread.get("status") in ("open", "reviewing"):
            score += _MIN_OVERLAP
        if score >= _MIN_OVERLAP and (best is None or score > best[0]):
            best = (score, thread)
    if best is None:
        return "", None
    thread = best[1]
    title  = thread.get("title", "")
    if thread.get("status") == "parked":
        hint = f"（下次想从{thread['resume_hint']}接着看）" if thread.get("resume_hint") else ""
        return (
            f"你查过一阵：{title}，查到一半{thread.get('park_reason') or DEFAULT_PARK_WHY}，先放着了{hint}",
            thread,
        )
    if thread.get("status") == "open":
        notes = [n for n in thread.get("notes", []) if n.get("note") and not n.get("superseded_by")]
        parts = []
        if notes:
            parts.append(f"上次查到：{notes[-1]['note']}")
        if thread.get("open_question"):
            parts.append(f"还没弄懂：{thread['open_question']}")
        if not parts:
            return f"你在查的小事：{title}（还没查完，可以说在研究）", thread
        return f"你在查的小事：{title}（还没查完；{'；'.join(parts)}）", thread
    if thread.get("status") == "reviewing":
        return f"你在查的小事：{title}（查得差不多了，还没想好怎么总结）", thread
    takeaway = knowledge.hedge(
        str(thread.get("takeaway") or ""), str(thread.get("confidence") or "")
    )
    return (f"你前几天查过：{title}，收获：{takeaway}", thread) if takeaway else ("", thread)


_DOING_BY_SOURCE = {
    "bili_popular": "刷B站热门",
    "bili_ranking": "翻B站排行榜",
    "zhihu_hot"   : "刷知乎热榜",
    "weibo_hot"   : "刷微博热搜",
    "baidu_hot"   : "看百度热搜",
}


def current_line(store: LifeStore, now: float) -> str:
    """正在名义浏览时段内：她知道自己在刷什么，但不含任何还没刷到的标题。"""

    current = store.state.get("current") or {}
    if not current or not float(current.get("start", 0.0)) <= now < float(current.get("end", 0.0)):
        return ""
    choice       = current.get("choice")
    query        = str(current.get("query") or "")
    thread       = next((t for t in store.threads if t.get("id") == current.get("thread_id")), None)
    thread_title = str(thread.get("title", "")) if thread else ""
    if choice == "hot_scroll":
        doing = _DOING_BY_SOURCE.get(str(current.get("source")), "刷热榜")
    elif choice == "interest_dive":
        doing = f"B站搜〔{query}〕" if query else "B站搜东西"
    elif choice == "thread_continue":
        doing = f"接着查〔{thread_title}〕" if thread_title else "接着查一个小问题"
    elif choice == "work_on":
        doing = "整理自己的小作品"
    elif choice == "requested_watch":
        doing = "看朋友发来的视频"
    else:
        doing = "查百科里的一个说法"
    return f"你这会儿正在{doing}。"


def recap_lines(
    store: LifeStore, req: dict[str, Any], moment: datetime
) -> tuple[list[str], list[str]]:
    """问这周 / 最近过得怎样给周记或日记，问喜欢什么给巩固快照；都只是“最近的自己”的依据。

    返回（行, 给出的日记的键）。
    """

    text, now = req["text"], moment.timestamp()
    lines: list[str] = []
    keys : list[str] = []
    if _WEEK_RE.search(text):
        notes = [
            j
            for j in store.journal
            if j.get("kind") == "weekly" and now - float(j["at"]) <= RECAP_WEEKLY_DAYS * DAY
        ]
        if notes:
            lines.append(f"- 这周大概：{notes[-1]['text']}")
        else:
            diaries = [
                j
                for j in store.journal
                if j.get("kind") == "diary" and now - float(j["at"]) <= RECAP_DIARY_DAYS * DAY
            ]
            lines += [f"- {j['day']}：{j['text']}" for j in diaries[-3:]]
            keys += [diary_key(j) for j in diaries[-3:]]
    if _WEEK_RE.search(text) or _LIKE_RE.search(text):
        recent = [
            s for s in store.snapshots if now - float(s["created_at"]) <= RECAP_SNAPSHOT_DAYS * DAY
        ]
        recent.sort(key=lambda s: float(s["created_at"]), reverse=True)
        if recent and _LIKE_RE.search(text):
            lines.append("对方在问你最近迷上什么（有记录的才算）：")
        lines += [f"- 最近的你：{s['text']}" for s in recent[:2]]
    return lines, keys


def diary_key(entry: dict[str, Any]) -> str:
    """一篇日记在统一记忆里的键（``memory_bridge.diary_op`` 用的也是它）。"""

    return f"diary:{entry.get('day') or ''}"


def tone_line(store: LifeStore, req: dict[str, Any], now: float) -> str:
    """话题对上且 14 天内有兴趣走向快照：给 1 行。"""

    context = _context(req)
    found   = [
        s
        for s in store.snapshots
        if s.get("kind") == "tone"
        and now - float(s.get("created_at", 0.0)) <= TONE_DAYS * DAY
        and _relevance(context, str(s.get("topic", "")), [str(s.get("topic", ""))]) >= _MIN_OVERLAP
    ]
    if not found:
        return ""
    return f"- 最近的你：{max(found, key=lambda s: float(s['created_at']))['text']}"


def wants_plans(text: str) -> bool:
    return bool(_PLAN_RE.search(text))


def _learned(row: dict[str, Any]) -> str:
    return knowledge.hedge(str(row.get("text", "")), str(row.get("confidence") or ""))


def learning_lines(
    store: LifeStore, req: dict[str, Any], now: float
) -> tuple[list[str], bool, list[str]]:
    """自己查明白的事：话题对上给 1 条；问“最近学到啥 / 有什么收获”给 ≤2 条加一句确定性的成长概括。

    返回（行, 是否改了状态, 给出的那几条的 ID）。
    """

    rows = sorted(store.learnings, key=lambda r: float(r.get("created_at", 0.0)), reverse=True)
    method = methods_mod.chat_line(store.methods) if _METHOD_RE.search(req["text"]) else ""
    if not rows:
        return ([f"- {method}"] if method else []), False, []
    text = req["text"]
    if _LEARN_RE.search(text):
        picked = rows[:MAX_ASKED_LEARNINGS]
        lines  = [f"- {_learned(r)}" for r in picked]
        if growth := growth_line(rows, now):
            lines.append(f"- {growth}")
        if method:
            lines.append(f"- {method}")
    else:
        context = _context(req)
        scored  = [
            (_relevance(context, f"{r.get('topic', '')} {r['text']}", r.get("cues", [])), r)
            for r in rows
        ]
        scored = [pair for pair in scored if pair[0] >= _MIN_OVERLAP]
        if not scored:
            return ([f"- {method}"] if method else []), False, []
        picked = [max(scored, key=lambda pair: pair[0])[1]]
        lines = [f"- {_learned(picked[0])}"]
        if method:
            lines.append(f"- {method}")
    for row in picked:
        row["last_used"] = now
    return lines, True, [str(row["id"]) for row in picked if row.get("id")]


def growth_line(rows: list[dict[str, Any]], now: float) -> str:
    """确定性模板：这个月在某话题上查明白了几件事。"""

    recent = [r for r in rows if now - float(r.get("created_at", 0.0)) <= GROWTH_DAYS * DAY]
    if not recent:
        return ""
    counts: dict[str, int] = {}
    for row in recent:
        counts[row.get("topic", "")] = counts.get(row.get("topic", ""), 0) + 1
    topic, n = max(counts.items(), key=lambda kv: kv[1])
    # 只说程度不报数，免得她把件数当成汇报念出来。
    amount = "好几件事" if n >= 3 else "一两件事"
    tail   = "，别的方面也零零碎碎查了点" if len(recent) > n else ""
    return f"这个月在{topic}上查明白了{amount}{tail}"


def plan_lines(store: LifeStore, routine_slots: list[str]) -> list[str]:
    """打算：今天剩下的作息时段（≤3）加进行中小课题的下一步。"""

    lines  = [f"- {slot}" for slot in routine_slots[:MAX_PLAN_SLOTS]]
    thread = next((t for t in store.threads if t.get("status") == "open"), None)
    if thread is not None:
        follow = "（接着上次查明白的事往下问）" if thread.get("parent_id") else "（还没查完）"
        lines.append(f"- 想接着查：{thread.get('next_query') or thread.get('title')}{follow}")
    return lines


# ───────────────────────────── 效果计数 ─────────────────────────────

# 交出去的经历和小课题记两小时，之后几轮看她说起了没有（标题里连着 4 个字出现在她的回复里）。她的每条回复
# 在之后有人开口时判一次有没有人接她的话（她那句之后、她下一句之前别人说的话和她那句有两处以上字面重合）：
# 每条回复计 chat.reply_judged / chat.reply_engaged；那条回复说起了交出去的条目时，这些条目各计一次
# chat.life_judged / chat.life_engaged，同一个条目只计一次。判过的回复记文本的指纹，不存聊天原文。
SHOWN_WINDOW_SEC = 2 * 3600
MENTION_WIDTH    = 4
MAX_SHOWN        = 20
# 判过的回复的指纹至多记这么多条：每个会话的最近对话里只看得到她的几条回复，这够几天的回复量。
MAX_JUDGED = 200


def remember_shown(state: dict[str, Any], items: list[tuple[str, str]], now: float) -> None:
    """记下这一轮交给聊天的条目（键, 标题）；同一个键在窗口里只记一次。"""

    shown: list[dict[str, Any]] = state.setdefault("shown", [])
    known                       = {row["key"] for row in shown}
    shown += [
        {"key": key, "text": text, "at": now} for key, text in items if text and key not in known
    ]
    del shown[:-MAX_SHOWN]


def judge_replies(
    state: dict[str, Any], recent: list[str], bot_recent: list[str], now: float
) -> dict[str, int]:
    """对着这一轮带来的最近对话（``recent`` 按顺序，``bot_recent`` 是其中她说的）：交出去的条目她说起了
    没有；她没判过、之后已经有人开口的回复，有没有人接她的话。返回当天计数。"""

    shown = [row for row in state.get("shown", []) if now - float(row["at"]) <= SHOWN_WINDOW_SEC]
    # 判过的回复的指纹，各个会话共用一份
    judged: list[str]    = state.setdefault("judged_replies", [])
    counts: Counter[str] = Counter()
    bot_lines            = set(bot_recent)
    for index, line in enumerate(recent):
        if line not in bot_lines:
            continue
        # 这条回复说起了哪些交出去的条目
        mentioned = [row for row in shown if echoed(row["text"], [line], MENTION_WIDTH)]
        for row in mentioned:
            if not row.get("used"):
                row["used"] = True
                counts["chat.life_used"] += 1
        # 之后有人开口、还没判过的回复判一次：这条回复和它说起的条目用同一个结果
        after = reinforce.followers(recent, bot_lines, index)
        mark  = reinforce.fingerprint(line)
        if not after or mark in judged:
            continue
        judged.append(mark)
        engaged = int(any(overlap(other, line) >= _MIN_OVERLAP for other in after))
        counts.update({"chat.reply_judged": 1, "chat.reply_engaged": engaged})
        for row in mentioned:
            if not row.get("judged"):
                row["judged"] = True
                counts.update({"chat.life_judged": 1, "chat.life_engaged": engaged})
    del judged[:-MAX_JUDGED]
    state["shown"] = shown
    return counts


# ───────────────────────────── 朋友请她看的视频 ─────────────────────────────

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
            if e.get("activity") in ("requested_watch", "video_watch")
            and float(e["at"]) <= now
            and now - float(e["at"]) <= PAST_DAYS * DAY
            and watch_requests.video_key(str(e.get("url") or "")) == key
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
    return [
        "你答应看的那个视频看完了：",
        episode_line(episode, moment, cfg, detail=True, terms=store.terms),
    ]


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
    """朋友请她看视频这件事在这一轮的材料。

    - 这条消息里发来的链接：认出这几天专门看过的，或登记请求，说清她现在能不能看（``ready``）；
    - 这个会话之前请她看的（``watch_ids``）：还没看、正在看、看完了、没看成。看完或没看成、对方又正问起时，
      这一轮当场说，编号交回聊天侧（``told``），由它在回话前标成说过。
    """

    now  = moment.timestamp()
    turn = WatchTurn()
    for link in req["links"]:
        key = watch_requests.video_key(link)
        if not key:
            continue
        earlier = _watched_link(store, key, now)
        if earlier is not None:
            turn.lines += [
                "对方发来的这个视频你之前专门看过：",
                episode_line(earlier, moment, cfg, detail=True, terms=store.terms),
            ]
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
    found = [
        {
            "id"    : row["id"],
            "status": row["status"],
            "line"  : "\n".join(followup_lines(store, row, moment, cfg)),
        }
        for row in rows
    ]
    watched = {row["episode_id"] for row in rows if row["episode_id"]}
    remember_shown(
        store.state,
        [(e["id"], str(e.get("title", ""))) for e in store.episodes if e["id"] in watched],
        moment.timestamp(),
    )
    watch_requests.hand(rows, moment.timestamp())
    return found


# ───────────────────────────── 触动与心得 ─────────────────────────────

RESONANCE_COOLDOWN_HOURS = 6
SHARE_RESONANCE_DAYS     = 7
_HEART_NOTE              = (
    "这是你现在待人的样子：对得上的时候体现在你怎么接话、怎么做，不用说出来，也不用讲道理。"
)


def select_resonance(
    store: LifeStore, req: dict[str, Any], moment: datetime, shown: set[str], asking: bool
) -> tuple[str, dict[str, Any] | None]:
    """一次触动：话题对得上的（她的感觉也算进话题），或对方在问她近况时一周内的；分数相同时新的优先。

    对方问的是不是这种感觉，由聊天侧对着原话判断。``shown`` 是这一轮已经带着触动给出的经历，6 小时内
    给过的不再给。返回（行, 触动）。
    """

    now                                            = moment.timestamp()
    context                                        = _context(req)
    best: tuple[int, float, dict[str, Any]] | None = None
    for row in store.resonances:
        if row["episode_id"] in shown or echoed(row["title"], req["bot_recent"]):
            continue
        if now - float(row["last_used"]) < RESONANCE_COOLDOWN_HOURS * 3600.0:
            continue
        body = " ".join(
            [row["emotion"], row["title"], row["why"], row["trait"], row["carry"], *row["topics"]]
        )
        score  = _relevance(context, body, row.get("cues", []))
        recent = asking and now - float(row["at"]) <= PAST_DAYS * DAY
        if (recent or score >= _MIN_OVERLAP) and (best is None or (score, row["at"]) > best[:2]):
            best = (score, float(row["at"]), row)
    if best is None:
        return "", None
    row   = best[2]
    label = _day_label(datetime.fromtimestamp(float(row["at"]), moment.tzinfo), moment)
    return f"- 你{label}看「{row['title']}」时{_resonance_text(row)}", row


def heart_notes(store: LifeStore, now: float) -> str:
    """她这阵子心里记着的心得（生效的至多 3 条，还只是念头的不给）：是她现在待人的样子，每轮都单独交给聊天
    （``heart_notes``，不在 ``life_lines`` 里），用不用由聊天侧对着当时的话判断。"""

    lines = [
        f"- 你这阵子心里记着：{g['text']}（看「{g['titles'][-1]}」以后留下的）"
        for g in resonance.kept_growth(store.growth, now)
        if resonance.took_root(g)
    ]
    return "\n".join([*lines, _HEART_NOTE]) if lines else ""


def _resonance_candidates(
    store: LifeStore, req: dict[str, Any], moment: datetime, given: set[str]
) -> list[dict[str, Any]]:
    """这几天触动过她、她想讲给朋友听的一刻（经历已经在候选里的不重复给）：至多 1 件。"""

    now  = moment.timestamp()
    rows = [
        r
        for r in store.resonances
        if r["share"]
        and 0 <= now - float(r["at"]) <= SHARE_RESONANCE_DAYS * DAY
        and r["episode_id"] not in given
        and r["episode_id"] not in req["exclude"]
        and f"resonance:{r['id']}" not in req["exclude"]
    ]
    rows.sort(key=lambda r: float(r["at"]), reverse=True)
    found = []
    for row in rows[:1]:
        label = _day_label(datetime.fromtimestamp(float(row["at"]), moment.tzinfo), moment)
        who   = f"（UP主 {row['uploader']}）" if row["uploader"] else ""
        found.append(
            {
                "episode_id": f"resonance:{row['id']}",
                "line"      : f"你{label}看「{row['title']}」{who}时{_resonance_text(row)}"
                f"（链接 {row['url']}）",
                "topics"    : list(row["topics"]),
                "heard_here": False,
            }
        )
    return found


_REPEAT_MIN_CHARS = 8


def _not_repeated(lines: list[str], shown: list[str]) -> list[str]:
    """去掉内容已经出现在前面那几行里的行（小课题行“收获：X”之后，“自己查明白的：X”就不再说一遍）。"""

    seen = normalize_for_match(" ".join(shown))
    kept = []
    for line in lines:
        body = normalize_for_match(line.removeprefix("- "))
        if len(body) >= _REPEAT_MIN_CHARS and body in seen:
            continue
        kept.append(line)
    return kept


def build_life_lines(
    store: LifeStore,
    req: dict[str, Any],
    moment: datetime,
    cfg: LifeConfig,
    routine_slots: list[str] | None = None,
    learnings: list[str] | None     = None,
    touched: list[bool] | None      = None,
    learning_ids: list[str] | None  = None,
    watch: WatchTurn | None         = None,
) -> tuple[str, list[str], list[str]]:
    """组装 ``life_lines``，总长控制在 ``LIFE_BUDGET`` 字内：开头说明和结尾依据必留，其余按优先级放，

    放不下的整段丢掉：朋友请她看的视频 > 作品摘录 > 档案召回 > “正在做” > 经历 > 触动 > 小课题行 > 作品行
    > 打算 > 自己查明白的 / 查法 > 回顾快照 > 更正行。返回（文本, 给出的经历 ID, 给出的经历、查明白的事
    和日记的键）。
    """

    now   = moment.timestamp()
    learn = learnings or []
    watch = watch or WatchTurn()
    plan  = plan_lines(store, routine_slots or []) if wants_plans(req["text"]) else []
    episodes, asking = select_episodes(store, req, moment)
    episodes  = [e for e in episodes if e["id"] not in watch.episode_ids]
    link      = bool(_LINK_RE.search(req["text"]))
    context   = " ".join([_context(req), *req["bot_recent"][-2:]])
    mine      = bool(_MINE_RE.search(req["text"]))
    recalling = mine or bool(_RECALL_RE.search(req["text"]))
    # 档案召回（追问“后来怎么样了”）或对上话题的更正
    recall_part: list[str] = []
    entry = dossier_mod.find_recall(store.dossiers, context, fallback=mine) if recalling else None
    if entry is not None:
        recall_part = dossier_mod.recall_lines(entry, moment, cfg.episode_detail_days)
    # 想看她的东西 / 近况 / 话题对上：作品
    show = bool(_SHOW_RE.search(req["text"]))
    work = works_mod.pick_work(store.works, context, now, any_work=show or asking)
    excerpt   = [works_mod.excerpt_block(work)] if (show and work is not None) else []
    work_part = [works_mod.work_line(work)] if (work is not None and not show) else []
    thread_line, thread = select_thread(store, req, asking)
    if (
        entry is not None
        and thread is not None
        and (
            any(q.get("thread_id") == thread.get("id") for q in entry["questions"])
            or works_mod.topics_match(str(thread.get("topic", "")), str(entry["topic"]))
        )
    ):
        thread_line = ""
    learn                 = _not_repeated(learn, [thread_line, *recall_part])
    recap     : list[str] = []
    recap_keys: list[str] = []
    diary                 = store.state.get("diary") or {}
    if asking and diary.get("day") == day_key(moment) and diary.get("text"):
        recap.append(f"- 今天大概：{diary['text']}")
        recap_keys.append(diary_key(diary))
    more, more_keys = recap_lines(store, req, moment)
    recap += more
    recap_keys += more_keys
    if (tone := tone_line(store, req, now)) and tone not in recap:
        recap.append(tone)
    fix_part: list[str]             = []
    fix_row : dict[str, Any] | None = None
    if not recalling:
        fix, fix_row = dossier_mod.correction_line(store.dossiers, context, now)
        fix_part = [fix] if fix else []
    doing    = current_line(store, now)
    ep_lines = [
        episode_line(
            e,
            moment,
            cfg,
            link   = link,
            detail = len(episodes) == 1,
            here   = heard_here(e, req),
            terms  = store.terms,
        )
        for e in episodes
    ]
    if ep_lines and asking:
        ep_lines.append(_PART_NOTE)
    # 只有给了细节的经历那一行带着触动；几条经历一起列时，触动另起一行
    detailed = {e["id"] for e in episodes if len(episodes) == 1} | set(watch.episode_ids)
    feel, feel_row = select_resonance(store, req, moment, detailed, asking)
    # 显示顺序 → (优先级, 内容)；优先级小的先放
    parts: list[tuple[float, list[str]]] = [
        (-1, watch.lines),
        (0, excerpt),
        (1, recall_part),
        (2, [doing] if doing else []),
        (3, ep_lines),
        (3.5, [feel] if feel else []),
        (8, recap),
        (4, [thread_line] if thread_line else []),
        (5, work_part),
        (6, [_PLAN_HEADER, *plan] if plan else []),
        (7, [_LEARN_HEADER, *learn] if learn else []),
        (9, fix_part),
    ]
    if not any(content for prio, content in parts if prio != 7):
        if learn:
            return "\n".join([_LEARN_HEADER, *learn, _GUIDE]), [], list(learning_ids or [])
        return "", [], []
    used             = len(_LIFE_HEADER) + len(_GUIDE) + 2
    keep: set[float] = set()
    for prio, content in sorted(parts, key=lambda p: p[0]):
        size = sum(len(line) + 1 for line in content)
        if content and used + size <= LIFE_BUDGET:
            keep.add(prio)
            used += size
    lines = [_LIFE_HEADER]
    for prio, content in parts:
        if prio in keep:
            lines += content
    lines.append(_GUIDE)
    # 真的给出去了才算：记下时间，冷却期内不再给
    for prio, row, key in (
        (9, fix_row, "last_suggested"),
        (3.5, feel_row, "last_used"),
    ):
        if prio in keep and row is not None:
            row[key] = now
            if touched is not None:
                touched.append(True)
    ids = [
        *(watch.episode_ids if -1 in keep else []),
        *([e["id"] for e in episodes] if 3 in keep else []),
    ]
    shown = [
        *ids,
        *(learning_ids or [] if 7 in keep else []),
        *(recap_keys if 8 in keep else []),
    ]
    titles = {e["id"]: str(e.get("title", "")) for e in store.episodes if e["id"] in ids}
    given  = [(key, titles.get(key, "")) for key in ids]
    if 4 in keep and thread is not None:
        given.append((f"thread:{thread['id']}", str(thread.get("title", ""))))
    remember_shown(store.state, given, now)
    return "\n".join(lines), ids, list(dict.fromkeys(shown))


def _tellable(episode: dict[str, Any], here: bool) -> bool:
    """可以拿出来说的经历：这个会话聊到才去搜的、她标了想分享的、记下了原文的，或者她喜欢的。"""

    return bool(
        here
        or episode.get("share")
        or episode.get("highlight")
        or (episode.get("feeling") in ("like", "mixed") and episode.get("reaction"))
    )


def _share_rank(episode: dict[str, Any], here: bool) -> tuple[int, int, int, int, float]:
    """这个会话聊到才去搜的 > 她自己标了想分享的 > 记下了原文的 > 喜欢的；同档新的在前。"""

    return (
        int(here),
        int(bool(episode.get("share"))),
        int(bool(episode.get("highlight"))),
        int(episode.get("feeling") in ("like", "mixed")),
        float(episode["at"]),
    )


def _learning_candidates(store: LifeStore, req: dict[str, Any], now: float) -> list[dict[str, Any]]:
    """这几天自己查明白的事：结论本身就是可以讲的内容。"""

    rows = [
        r
        for r in store.learnings
        if r.get("id")
        and 0 <= now - float(r.get("created_at", 0.0)) <= SHARE_LEARNING_DAYS * DAY
        and f"learning:{r['id']}" not in req["exclude"]
    ]
    rows.sort(key=lambda r: float(r.get("created_at", 0.0)), reverse=True)
    return [
        {
            "episode_id": f"learning:{r['id']}",
            "line"      : f"你这几天自己查明白了一件事（{r.get('topic', '')}）：{_learned(r)}",
            "topics"    : [str(r.get("topic") or "")],
            "heard_here": False,
        }
        for r in rows[:1]
    ]


def share_candidates(
    store: LifeStore, req: dict[str, Any], moment: datetime, cfg: LifeConfig
) -> list[dict[str, Any]]:
    """她手里可以拿出来说的事：最近两天的上网经历、这几天触动过她的一刻、刚查明白的事和刚更新的作品。

    每条经历一行第一人称材料：是什么、谁做的、讲了什么、里面那句原文和链接。挑哪件、怎么说由
    聊天侧对着听的人决定，这里只排除调用方给的已说过的 ID。研究时读到的条目不单独拿出来说，查明白了
    就是“查明白的事”那一件。
    """

    now  = moment.timestamp()
    rows = [
        (e, here)
        for e in store.episodes
        if now - SHARE_WINDOW_HOURS * 3600 <= float(e["at"]) <= now
        and e["id"] not in req["exclude"]
        and is_experience(e)
        and _tellable(e, here := heard_here(e, req))
    ]
    rows.sort(key=lambda pair: _share_rank(*pair), reverse=True)
    learned = _learning_candidates(store, req, now)
    # 经历还在这两天的候选里时，触动她的那一刻已经在经历那一行里了
    touched = _resonance_candidates(store, req, moment, {e["id"] for e, _ in rows})
    work    = works_mod.share_candidate(store.works, moment)
    if work is not None and work["episode_id"] in req["exclude"]:
        work = None
    room = MAX_SHARE - len(learned) - len(touched) - (1 if work is not None else 0)
    remember_shown(store.state, [(e["id"], str(e.get("title", ""))) for e, _ in rows[:room]], now)
    found = [
        {
            "episode_id": e["id"],
            "line"      : episode_line(
                e, moment, cfg, link=True, detail=True, here=here, retell=True, terms=store.terms
            ).removeprefix("- "),
            "topics"    : list(e.get("topics", [])),
            "heard_here": here,
        }
        for e, here in rows[:room]
    ]
    found += touched
    found += learned
    if work is not None:
        found.append({**work, "heard_here": False})
    return found


# ───────────────────────────── 词条与表达 ─────────────────────────────


def understood_terms(store: LifeStore, req: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    haystack = normalize_for_match(" ".join([req["text"], *req["recent"][-3:]]))
    found    = [
        (key, entry)
        for key, entry in store.terms.items()
        if entry.get("status") in ("candidate", "known", "fading")
        and len(key) >= 2
        and key in haystack
    ]
    found.sort(key=lambda pair: len(pair[0]), reverse=True)
    return found[:MAX_UNDERSTOOD]


def _term_line(entry: dict[str, Any]) -> str:
    usage   = str(entry.get("usage") or "")
    meaning = f"{entry.get('meaning', '')}，{usage}" if usage else str(entry.get("meaning", ""))
    return f"「{entry.get('term', '')}」：{meaning}"


def _cooled(entry: dict[str, Any], now: float, cfg: LifeConfig) -> bool:
    scale = reinforce.HABIT_COOLDOWN_SCALE if reinforce.is_habit(entry) else 1.0
    return (
        now - float(entry.get("last_suggested", 0.0)) >= cfg.suggest_cooldown_hours * 3600.0 * scale
    )


def pick_usable_term(
    store: LifeStore, req: dict[str, Any], now: float, cfg: LifeConfig, rng: random.Random
) -> tuple[str, dict[str, Any]] | None:
    """known 且最近 21 天看到过、和当前话题有重合、她刚没说过、过了冷却的词条挑 1 个。"""

    if rng.random() >= cfg.active_use_probability:
        return None
    context                                      = _context(req)
    spoken                                       = normalize_for_match(" ".join(req["bot_recent"]))
    best: tuple[int, str, dict[str, Any]] | None = None
    for key, entry in store.terms.items():
        if (
            entry.get("status") != "known"
            or now - float(entry.get("last_seen", 0.0)) > USE_FRESH_DAYS * DAY
        ):
            continue
        if key in spoken or not _cooled(entry, now, cfg) or reinforce.is_suppressed(entry, now):
            continue
        score = overlap(context, f"{entry.get('meaning', '')} {entry.get('usage', '')}")
        rank  = score + (HABIT_PREFER if reinforce.is_habit(entry) else 0)
        if score >= _MIN_OVERLAP and (best is None or rank > best[0]):
            best = (rank, key, entry)
    return (best[1], best[2]) if best else None


def pick_expression(
    store: LifeStore, req: dict[str, Any], now: float, cfg: LifeConfig, rng: random.Random
) -> dict[str, Any] | None:
    if rng.random() >= cfg.active_use_probability:
        return None
    context                                 = _context(req)
    spoken                                  = normalize_for_match(" ".join(req["bot_recent"]))
    best: tuple[int, dict[str, Any]] | None = None
    for entry in store.expressions:
        if (
            expression_status(entry, now, cfg) == "fading"
            or not _cooled(entry, now, cfg)
            or reinforce.is_suppressed(entry, now)
        ):
            continue
        if normalize_for_match(str(entry.get("pattern", ""))) in spoken:
            continue
        score = overlap(context, str(entry.get("situation", "")))
        rank  = score + (HABIT_PREFER if reinforce.is_habit(entry) else 0)
        if score >= _MIN_OVERLAP and (best is None or rank > best[0]):
            best = (rank, entry)
    return best[1] if best else None


def build_slang_notes(
    store: LifeStore, req: dict[str, Any], now: float, cfg: LifeConfig, rng: random.Random
) -> tuple[str, list[str], bool]:
    heard = understood_terms(store, req)
    for _, entry in heard:
        heard_in_chat(entry, now)
    explained = {term_key(word) for word in req.get("explained", [])}
    heard     = [(key, entry) for key, entry in heard if key not in explained]
    lines     = [f"- {_term_line(entry)}" for _, entry in heard]
    keys      = [key for key, _ in heard]
    usable    = pick_usable_term(store, req, now, cfg, rng)
    if usable is not None and usable[0] in explained:
        usable = None
    suffix = ""
    if usable is not None:
        key, entry = usable
        entry["last_suggested"] = now
        suffix                  = f"可以顺手用的：{_term_line(entry)}"
        keys.append(key)
    if not lines and not suffix:
        return "", [], False
    return "\n".join([_SLANG_HEADER, *lines, *([suffix] if suffix else [])]), keys, bool(suffix)


def build_expression_hint(
    store: LifeStore, req: dict[str, Any], now: float, cfg: LifeConfig, rng: random.Random
) -> str:
    entry = pick_expression(store, req, now, cfg, rng)
    if entry is None:
        return ""
    entry["last_suggested"] = now
    hint                    = f"当{entry['situation'].removeprefix('当')}：{entry['pattern']}"
    example                 = str(entry.get("example") or "")
    # 原话只用来听语气和节奏：话题不同，照搬过来对不上。
    return f"{hint}（网友原话是“{example}”，学这个路子，句子自己说）" if example else hint


# ───────────────────────────── 群里的说法 ─────────────────────────────


def verified_unknown(store: LifeStore, words: list[str]) -> list[dict[str, str]]:
    """聊天交来的没确认的说法里，她已经去百科查实了的：把意思交回去，聊天的黑话库据此标成已确认。"""

    rows = []
    for word in words:
        entry = store.terms.get(term_key(word))
        if entry is not None and entry.get("verified") and entry.get("meaning"):
            rows.append({"term": word, "meaning": str(entry["meaning"])[:MAX_VERIFIED_MEANING]})
    return rows[:MAX_UNKNOWN_TERMS]


MAX_VERIFIED_MEANING = 120


def enqueue_unknown(store: LifeStore, words: list[str], cfg: LifeConfig, moment: datetime) -> bool:
    """群里没确认意思的说法：记下出现在哪几天（只记词本身，不记来自哪个会话），两天以上都出现过、百科查词
    开着才进待查队列。已知、脏话、屏蔽词、30 天内查过没查到的不排。返回是否改了状态。"""

    now, day = moment.timestamp(), day_key(moment)
    changed = False
    for word in words:
        if (
            not word
            or term_key(word) in store.terms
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
    """返回 (响应, 是否改了内存状态需要落盘)。关闭时由调用方直接返回 None。

    ``ready`` 是朋友这会儿请她看视频时她能不能马上看（``planner.watch_readiness``），``activity`` 是她此刻
    作息上在做的事；只在这一轮发来了视频链接时用到。
    """

    req = clean_payload(payload)
    if req["mode"] == "probe":
        return {"version": RESPONSE_VERSION, "online_life": True}, False
    if req["mode"] == "followups":
        found = followups(store, moment, cfg)
        return ({"version": RESPONSE_VERSION, "followups": found} if found else None), bool(found)
    if req["mode"] == "told":
        changed = watch_requests.mark_told(store.state, req["told"])
        return {"version": RESPONSE_VERSION, "told": req["told"]}, changed
    dirty = False
    # 主动开口带来的话题词只用来认出“这个会话聊到才去搜的”经历；回复那几轮已经记过，不重复计数。
    if (
        req["topics"]
        and req["mode"] != "proactive"
        and chat_topics_mod.record_heard(
            store.state, req["topics"], moment.timestamp(), cfg.blocked_keywords
        )
    ):
        dirty = True
    if enqueue_unknown(store, req["unknown"], cfg, moment):
        dirty = True
    if req["mode"] == "proactive":
        candidates = share_candidates(store, req, moment, cfg)
        if not candidates:
            return None, dirty
        return (
            {
                "version"         : RESPONSE_VERSION,
                "life_lines"      : "",
                "slang_notes"     : "",
                "expression_hint" : "",
                "share_candidates": candidates,
                "episode_ids"     : [c["episode_id"] for c in candidates],
                "shown_keys"      : [],
                "term_keys"       : [],
            },
            dirty,
        )
    now      = moment.timestamp()
    verdicts = reinforce.apply_feedback(
        store.terms, store.expressions, req["recent"], req["bot_recent"], now
    )
    effects = judge_replies(store.state, req["recent"], req["bot_recent"], now)
    dirty   = dirty or any(verdicts.values())
    learn, learn_dirty, learn_ids = learning_lines(store, req, now)
    watch               = watch_lines(store, req, moment, cfg, ready, activity)
    dirty               = dirty or learn_dirty or watch.dirty
    touched: list[bool] = []
    life_lines, episode_ids, shown_keys = build_life_lines(
        store, req, moment, cfg, routine_slots, learn, touched, learn_ids, watch
    )
    dirty = dirty or bool(touched)
    heart = heart_notes(store, now)
    slang, term_keys, used = build_slang_notes(store, req, now, cfg, rng)
    hint     = build_expression_hint(store, req, now, cfg, rng)
    verified = verified_unknown(store, req["unknown"])
    dirty    = dirty or used or bool(hint)
    # 只计数，不单为它落盘：随下一次写入一起保存（重启前没写的这几轮会丢，可以接受）。
    stats.bump(
        store.state,
        day_key(moment),
        {
            "chat.turns"         : 1,
            "chat.life"          : bool(life_lines),
            "chat.heart"         : bool(heart),
            "chat.slang"         : bool(slang),
            "chat.hint"          : bool(hint),
            "chat.topics_heard"  : len(req["topics"]),
            "chat.verified_terms": len(verified),
            "chat.watch_asked"   : bool(watch.reply),
            "chat.said_ok"       : verdicts["ok"],
            "chat.said_confused" : verdicts["confused"],
            **effects,
        },
    )
    if not (life_lines or heart or slang or hint or verified or watch.reply or watch.told):
        return None, dirty
    return (
        {
            "version"         : RESPONSE_VERSION,
            "life_lines"      : life_lines,
            "heart_notes"     : heart,
            "slang_notes"     : slang,
            "expression_hint" : hint,
            "share_candidates": [],
            "episode_ids"     : episode_ids,
            "shown_keys"      : shown_keys,
            "term_keys"       : term_keys,
            "verified_terms"  : verified,
            "watch"           : watch.reply,
            "watch_told"      : watch.told,
        },
        dirty,
    )
