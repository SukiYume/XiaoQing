"""每天一次，把每个人自己的科研动态递进他私聊的主动素材账本；这些资料都是按人存的，不递进群里。

一个人的素材有三种，都从他自己的资料查出来：

1. 快到的截稿日期（``/paper deadline``），带截止时刻，快到时排在账本最前；只读本地资料，定时任务先给
   所有人递完它，再查 SciX。重要度高于论文：账本对每个来源 24 小时收的条数有上限，截稿日期排在这个来源
   的论文前面，前一天的论文还占着名额时让排在最后的那篇让位。删掉或改期时撤回账本里还没说的那条；
2. 新引用：引用了他论文的文章，按作者身份（``/paper me``）在 SciX 上查 ``citations(...)``；
3. 方向上的新论文：研究兴趣（``/paper topics``）命中的论文。

后两种只看最近 ``LOOKBACK_DAYS`` 天进入 SciX 的，每种至多 ``PAPERS_PER_QUERY`` 篇，同一篇论文只递一次；
要部署配置了 SciX Token，没有时只递截稿日期。一种论文的 SciX 查询失败时记日志、只少这一种。去重键是
bibcode 或截稿条目创建时分配的键，定时任务每天重查同样的内容时账本认得出来。主题标签（``tags``）是
种类（``deadline`` / ``citation`` / ``topic_paper``），研究兴趣方向的新论文还带上他的研究兴趣关键词。
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, time, timedelta
from typing import Any

from core.plugin_base import PluginContextProtocol
from core.public_errors import log_public_error

from .ai_commands import topic_query
from .constants import DATE_FORMAT
from .formatting import format_paper, paper_title
from .scix_client import PAPER_LIST_FIELDS, SciXClient, abstract_url, escape_query_term
from .storage import PaperStorage

LOOKBACK_DAYS       = 2  # 进入 SciX 几天内的算新：每天跑一次，多看一天补上错过的那次
PAPERS_PER_QUERY    = 5  # 新引用、方向上的新论文每人每天各至多几篇
DEADLINE_AHEAD_DAYS = 7  # 截稿日期在几天之内的递进去
DEADLINE_IMPORTANCE = 0.9  # 快到的截稿日期的重要度，高于论文（账本默认的 0.5）
PAPER_FRESH_SECONDS = 3 * 24 * 3600  # 递出去的论文过了这么久（秒）还没说就不再说
OFFER_TITLE_CHARS   = 200  # 账本里标题的字数上限，完整信息在 detail 里
MAX_OFFER_TAGS      = 5  # 账本收至多几个主题标签
MAX_OFFER_TAG_CHARS = 24  # 每个标签至多几个字，更长的研究兴趣关键词不写进标签

ORCID_RE = re.compile(r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]", re.IGNORECASE)


def parse_identity(text: str) -> dict[str, str]:
    """把一句 ORCID 或作者名变成作者身份：含 ORCID（也可以是 orcid.org 链接）时按 ORCID，否则按作者名。"""

    orcid = ORCID_RE.search(text)
    if orcid is not None:
        return {"field": "orcid", "value": orcid.group().upper()}
    return {"field": "author", "value": text.strip().strip("\"'“”")}


def identity_query(identity: dict[str, str]) -> str:
    """作者身份在 SciX 检索式里的写法，例如 ``orcid:"0000-0002-1825-0097"``。"""

    return f'{identity["field"]}:"{escape_query_term(identity["value"])}"'


def deadline_key(deadline: dict[str, Any]) -> str:
    """创建截稿条目时分配的键，用于递交及撤回。"""

    return str(deadline["offer_key"])


def deadline_payloads(
    scope: str, deadlines: list[dict[str, Any]], local_now: datetime
) -> list[dict[str, Any]]:
    """截稿日期在今天到 ``DEADLINE_AHEAD_DAYS`` 天后之间的，截止时刻是那天结束（配置时区）。"""

    payloads = []
    for deadline in deadlines:
        try:
            day = datetime.strptime(str(deadline.get("date", "")), DATE_FORMAT).date()
        except ValueError:
            continue
        if not 0 <= (day - local_now.date()).days <= DEADLINE_AHEAD_DAYS:
            continue
        due_at = datetime.combine(day + timedelta(days=1), time(), local_now.tzinfo).timestamp()
        name = str(deadline.get("name", ""))
        payloads.append(
            {
                "scope"     : scope,
                "kind"      : "deadline",
                "title"     : f"{name} 截稿"[:OFFER_TITLE_CHARS],
                "dedupe_key": deadline_key(deadline),
                "detail"    : f"{name} 的截稿日期是 {day.isoformat()}",
                "tags"      : ["deadline"],
                "importance": DEADLINE_IMPORTANCE,
                "due_at"    : due_at,
                "expires_at": due_at,
            }
        )
    return payloads


def _paper_payload(
    scope: str,
    kind: str,
    reason: str,
    keywords: list[str],
    paper: dict[str, Any],
    now: float,
) -> dict[str, Any]:
    """一篇论文递进账本的载荷：``reason`` 说为什么递给他，接着是这篇论文的信息块；``tags`` 是种类加上
    查到它的关键词 ``keywords``，超过 ``MAX_OFFER_TAG_CHARS`` 字的不用，至多 ``MAX_OFFER_TAGS`` 个。"""

    bibcode = str(paper["bibcode"])
    tags    = [kind, *(word for word in keywords if len(word) <= MAX_OFFER_TAG_CHARS)]
    return {
        "scope"     : scope,
        "kind"      : kind,
        "title"     : paper_title(paper)[:OFFER_TITLE_CHARS],
        "dedupe_key": bibcode,
        "source_ref": abstract_url(bibcode),
        "detail"    : f"{reason}\n{format_paper(paper)}",
        "tags"      : tags[:MAX_OFFER_TAGS],
        "expires_at": now + PAPER_FRESH_SECONDS,
    }


async def paper_payloads(
    storage: PaperStorage,
    client: SciXClient,
    user_id: int,
    local_now: datetime,
    context: PluginContextProtocol,
) -> list[dict[str, Any]]:
    """这个人今天的论文，先新引用、再方向上的新论文；没有作者身份和研究兴趣时为空。

    一次 SciX 查询失败时经 ``context`` 记一条 ``public_error``，只少这一种论文。
    """

    scope = f"u{user_id}"
    now   = local_now.timestamp()
    since = local_now.date() - timedelta(days=LOOKBACK_DAYS)
    identity = await asyncio.to_thread(storage.get_identity, user_id)
    topics   = await asyncio.to_thread(storage.get_topics, user_id)

    # 要查 SciX 的两种：种类、检索式、递给他的理由和查到它的关键词
    searches: list[tuple[str, str, str, list[str]]] = []
    if identity is not None:
        citing = f"citations({identity_query(identity)}) entdate:[{since.isoformat()} TO NOW]"
        searches.append(("citation", citing, "这篇新进入 SciX 的文章引用了你的论文：", []))
    if topics:
        reason = f"研究兴趣（{', '.join(topics)}）方向上的新论文："
        searches.append(("topic_paper", topic_query(topics, since), reason, topics))

    # 同一篇论文只递一次，先查到的那种为准
    payloads: dict[str, dict[str, Any]] = {}
    for kind, query, reason, keywords in searches:
        try:
            page = await client.search(
                query, fields=PAPER_LIST_FIELDS, rows=PAPERS_PER_QUERY, sort="entdate desc"
            )
        except Exception as exc:
            log_public_error(context, exc, component="ads_paper.daily_offers")
            continue
        for paper in page.docs:
            bibcode = str(paper.get("bibcode") or "")
            if bibcode and bibcode not in payloads:
                payloads[bibcode] = _paper_payload(scope, kind, reason, keywords, paper, now)
    return list(payloads.values())
