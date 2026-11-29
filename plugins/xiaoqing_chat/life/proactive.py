"""冷群时以群友身份主动开口，以及群聊和私聊共用的起草、自检、发前确认、结算和账本素材。默认关闭，
``proactive.enabled`` 打开后由定时任务驱动。

每次定时检查先向 xiaoqing_companion 要开着的账本（插件不在时没有）：私聊只找这些人，这些会话才记
节律、才有递来的素材。然后每个会话（允许的群、账本开着的人）各走一条流水，各会话之间并发：先结算前几次
说出的素材的结局，再判断这次开不开口。群里要在活跃时段内、角色不在睡觉、群里安静了一阵但不是死群、
最后一句不是她自己说的、今天开口次数和间隔都没超、上次问过模型没发出去之后过了一阵。满足时把她手里
现成的东西交给聊天模型，让她挑一件对着这个群说；起草后过一遍本地复读检查和发送前自检，自检拦下时带着
理由重写一次，还不通过就不发，并在一段时间内不再尝试。

她手里的东西都来自已有记录：

- 这两天上网看到的、查明白的事（xiaoqing_life 给的候选，带内容本身：讲了什么、里面那句原话、
  链接；这个群聊到她才去搜的会标出来）；
- 今天身上发生的小事和各自的细节；
- 群里其他插件刚推送的内容：全文，有配图时连同图里看得到的东西；
- 账本开着时，别的插件递进这个群的账本、排好序的素材（至多三件；到期时间不近的等到群里通常有人
  说话的时候；附带的本地图片还在时，材料里写着图片说明，说到它时这张图随消息一起发）；
- 这个群和群友的情况（统一记忆里的群页）、更长的一段最近群聊；
- 她前几次在这个群主动说过的话，以及之后有没有人接。

素材是工具来源的文字，只作为这一次起草和自检的材料，不写进记忆：材料里有素材的那条发出后也不交给
生活记录抽取，她转述的事不会被记成她自己的近况。草稿用 ``offer_refs`` 说用了哪几件，自检核对正文真的
说到了它们；投递确认后报给 xiaoqing_companion 记为说过，三小时过完，这期间别人说的话由 checker 路由
逐件判断一次是接了、推开还是无关，接了的报有人接、推开的报推开。群友到期的事不在这里点名追问，等对方
自己开口时由回复顺口关心。

一条主动消息至多带一张图（``Outgoing.image_path``）：草稿说到的账本素材里第一张还在的附图；没有时按草稿
JSON 的 ``meme_mood``（她想配的情绪）从这个会话可用的表情库里挑一张对得上的；都没有时只发文字。

账本收下一条高优或快到期的素材时，xiaoqing_companion 经 ``chat.urgent_offer`` 唤醒那个会话（只记在内存里，
见 ``proactive_state``）；每分钟一次的高优检查（``run_woken``）取走被唤醒的会话，按定时检查同样的流程只看
它们。唤醒丢了也没关系，下一次定时检查照样会看。同一个会话不在两次检查里同时看。

交出的消息（``Outgoing``）是普通数据，经 ``ScheduledDelivery`` 的 ``confirm`` / ``settle`` 由 Core 按名字
交还给插件此刻加载着的这一代：交给传输之前确认（``confirm_delivery``：先向账本认领，再核对这种消息的开关
还开着、会话没被重置、私聊对方在起草之后没说话、看视频的请求还在等、私聊预算还有余量），传输结果出来后
结算（``settle_delivery``：投递确认或结果未知时写聊天记录和节奏记录，结果未知时素材不算说过；没送达的
按确认交回的票据放开认领）。热重载后的结算写的是新一代的状态。
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Any, Literal, TypeVar

from core.delivery import ScheduledDelivery
from core.interfaces import DeliveryTarget
from core.lifecycle import to_thread_owned
from core.log import LogEvent
from core.plugin_base import image, segments
from core.public_errors import log_public_error

from ..chat_runtime import (
    ai_route_context,
    chat_lock,
    configured_bot_name,
    llm_call_config,
    load_runtime,
    optional_capability,
)
from ..llm.gateway import LLMError, chat_completions
from ..llm.local_checks import heuristic_check
from ..llm.prompt_builder import build_dialogue_prompt
from ..media.marker_resolver import (
    OUTBOUND_HINT_MAX_CHARS,
    ParsedMarker,
    marker_media_part,
    resolve_marker,
)
from ..memory import client as memory_client
from ..memory.local_ids import allocate_local_id
from ..memory.person_profile import get_profile_generation, session_is_current
from ..message_parts import build_text_message_parts, render_stored_message
from ..persona import SCOPE_CHAT
from ..planning.action_history import ActionRecord
from ..post_reply_tasks import spawn_life_extraction
from ..store_binding import bound_state
from ..task_scheduler import schedule_action_history_flush, schedule_memory_persist
from ..utils.json_parsing import parse_first_json_object
from ..utils.wall_clock import describe_now, local_datetime
from .daily_life import day_key, today_block
from .online import fetch_share_candidates
from .proactive_state import RHYTHM_DAYS, RHYTHM_HOURS, ProactiveRecord, record_key
from .push_log import look_at_images
from .schedule import parse_clock, routine_slot_now, state_text
from .self_timeline import self_timeline_block

log = logging.getLogger(__name__)

T = TypeVar("T")

_NOTICE_WINDOW_SECONDS = 6 * 3600.0
_NOTICE_CHARS          = 1200
_MAX_NOTICES           = 3
_HISTORY_ITEMS         = 60
DIALOGUE_ITEMS         = 12
_GROUP_DIALOGUE_ITEMS  = 40
_GROUP_DIALOGUE_CHARS  = 3000
_MAX_TEXT_CHARS        = 300
_DRAFT_ATTEMPTS        = 2
_FEEDBACK_SECONDS      = 3 * 86400.0
_FEEDBACK_LINES        = 3
_REPLY_WINDOW_SECONDS  = 3 * 3600.0  # 她主动说的话之后多久内别人说的算对这句的回应（秒）
_REPLY_QUOTE_CHARS     = 40
_OWN_SOURCES           = frozenset({"", "xiaoqing_chat"})
_MARKER_RE             = re.compile(r"\[[^\]]{0,40}\]")
# xiaoqing_companion 的一次服务调用最多等多久（秒），超时按没有素材、没报成处理
_COMPANION_TIMEOUT = 2.0
# 一条主动消息里至多并进几件账本素材（起草时只给排在最前的这几件）；原文的长度由账本限制
MAX_OFFERS_PER_MESSAGE = 3
# 节律表的格数（星期 × 小时）。别人在这个会话里发的消息记满这么多条（平均每格一条）才按节律判断
# “通常有人在”，不满时按活跃时段
_RHYTHM_CELLS = RHYTHM_DAYS * RHYTHM_HOURS
# 一次定时检查最多用掉 Core 给这次回调剩下的时间的多少：默认时限 60 秒时是 50 秒。余下的留给取消没做完
# 的会话、收拢结果和返回；超过 Core 的时限，这次交出的消息全部丢掉
_RUN_SHARE = 5 / 6
# Core 对聊天插件不限时（执行时限设为 0）时，一次检查最多用多久（秒）：一个会话起草、自检、重写一次用不了
# 这么久，再长就是卡住了；也短于 20 分钟一次的检查间隔
_UNLIMITED_RUN_SECONDS = 240.0
# 说出后别人说的话对说到的一件素材的态度：接了、推开、无关
_REACTIONS = frozenset({"engaged", "declined", "unrelated"})
# 一次判断的对话字符预算。保留窗口里的每句话，从最近的明确反馈向前判断。
_REACTION_CHARS = 6000
# 窗口关上后判断不了（模型不可用、回答读不懂）时还再问多久（秒），过了按无关结算：结局至多在说出后 6 小时
# 报出，在账本“说出后一天内报来的结局都算”（xiaoqing_companion 的 VERDICT_WAIT_SECONDS）之内
_REACTION_RETRY_SECONDS = 3 * 3600.0
# Core 按名字到入口模块（main.py）里找的发前确认和结算（见 ``ScheduledDelivery``）
_CONFIRM_ENTRY = "confirm_delivery"
_SETTLE_ENTRY  = "settle_delivery"

_DRAFT_INSTRUCTION = """这不是有人在跟你说话，是你自己想在群里说点什么。群里这会儿没人说话。
下面是你手里现成的东西：这两天上网看到的和查明白的事，今天身上发生的小事，群里刚推送的内容；还有这个群最近聊了什么、群友各自在意什么。挑一件你现在最想跟这个群说的，说出来。
群友平时冷不丁冒出一句、别人愿意接，是因为那句话里带着东西：
- 说的是事情本身：是什么，哪一点好玩、离谱或者没想到。记下的原话、数字和细节直接说出来，只说自己看了什么、觉得有意思，别人没法接。值得点开的带上链接。
- 这个群聊过的事有了后续、你后来自己去查了，就接着那个话头说，可以直接叫当时聊这件事的人。
- 想知道大家怎么看、有没有人也遇到过，就问出来。
- 说自己的事时，讲那个让人想吐槽或者有同感的细节。
- 推送的内容里你看出了点什么、有自己的看法或者疑问，就说那一点。
事实只按材料说，材料里没有的经过、数字和原话不补。跟你最近在群里说过的、前几次主动说过的别重样。
材料里一件想说的都挑不出来时才 skip。
只输出一个 JSON 对象：{"decision":"send","text":"要发的话","life_ref":说的是上网看到的事里的第几件（不是就省略）} 或 {"decision":"skip","reason":"一句话原因"}"""

_JUDGE_INSTRUCTION = """现在不是让你写消息，而是替这个角色做一次发送前自检。上面是她的人设。
下面这句话是她准备在群里没人说话时主动发的。判断能不能发：
- 里面的事实（发生过什么、数字、原话、谁聊过什么）都能在材料里找到出处；
- 像她本人在群里随手发的，不像播报、总结或客服；
- 和她最近在群里说过的、前几次主动说过的不是同一件事翻来覆去，和她说过的关于自己的事不矛盾；
- 最后一段她自报的、这句话说到了材料里的哪几件事，和这句话对得上。
你只能放行或拦下，不能改写。只输出 JSON：{"decision":"send","reason":"一句短理由"} 或 {"decision":"drop","reason":"一句短理由"}"""

_REACTION_INSTRUCTION = """下面是一个角色主动说的一句话、这句话说到的几件事，和之后几个小时里别人说的话（按时间先后）。分别判断别人对每件事是什么态度：
- engaged：接了这件事，比如追问、评论、道谢、表示有兴趣，或者拿这件事开玩笑、吐槽；
- declined：推开这件事，比如说不感兴趣、不想再收到这类内容、嫌烦、叫她以后别说或少说；
- unrelated：和这件事无关，比如都在聊别的，或者只说了另外那件事。
别人说的话里可能有很多和她无关，只看对这几件事的回应。对同一件事前后态度不一样时，以最后表明的为准：比如先说“好的”，后来又说“以后别发了”，是 declined。
如果对方明确说出了关于某类话题、提醒方式或打扰时机的长期偏好（例如“最近太忙不想看论文推送”“以后早上别发简报”“对某某方向很感兴趣”），可在 JSON 里顺带加一个 "note" 字段（一句话，不超过 40 字）；没有明确偏好就省略 "note"。
只输出 JSON，键是事的编号，每件都要写，如：{"1":"engaged","2":"declined","note":"最近不想收到每日简报推送"}"""

_TODAY_HEADER  = "今天你身上发生的小事（你自己的生活；括号里是这件事的细节）："
_NOTICE_HEADER = (
    "群里刚推送的内容（别的插件用你的账号发的，群友都看得到，还没人聊过；"
    "“配图里看到的”是那张图上的东西）："
)
_FEEDBACK_HEADER = "你前几次在这个群主动说的话，和之后有没有人接："
_OFFER_HEADER    = (
    "别的插件递来、可以跟{who}说的事（插件记下的内容，不是你自己经历或查到的；值不值得说、怎么说，"
    "对着你记得的{who}的情况判断；说的时候按原文，原文里没有的不补；写着时间的，那是这件事发生或截止的"
    "时候，快到了的这次不说就来不及了；标着附带图片的，说到它时那张图随这条消息一起发出）。"
    "说到其中哪几件，在 JSON 里加上 offer_refs 填它们的编号，如 [1, 2]："
)
_CLAIMS_CHECK = (
    "自报的每件都要在这句话里真的说到；这句话说到的材料里上网看到的事、递来的事、时间已经到了的事，"
    "也都要在自报里。对不上就拦下，理由写清是哪一件。"
)


def within_active_hours(start: str, end: str, minute_of_day: int) -> bool:
    low, high = parse_clock(start), parse_clock(end)
    if low == high:
        return True
    if low < high:
        return low <= minute_of_day < high
    return minute_of_day >= low or minute_of_day < high


def _own(message: Any) -> bool:
    return message.role == "assistant" and message.source_plugin in _OWN_SOURCES


async def push_notices(
    runtime: Any,
    state: Any,
    chat_id: str,
    history: Sequence[Any],
    *,
    now: float,
    secrets: dict[str, Any],
) -> list[str]:
    """她还没接过话的推送（最近几小时、最后几条）：全文，有配图时连同图里看得到的东西。"""

    spoke_at = max((float(m.ts or 0.0) for m in history if _own(m)), default=0.0)
    pushes = await asyncio.to_thread(
        state.push_log.since, chat_id, max(spoke_at, now - _NOTICE_WINDOW_SECONDS)
    )
    notices: list[str] = []
    for push in pushes[-_MAX_NOTICES:]:
        note = push.image_note
        if push.images and not note:
            note = await look_at_images(push, secrets=secrets, llm=runtime.cfg.llm_config("vision"))
            if note:
                await asyncio.to_thread(state.push_log.set_image_note, chat_id, push, note)
        line = f"（{push.source} 推送）{push.text[:_NOTICE_CHARS]}"
        notices.append(f"{line}\n配图里看到的：{note}" if note else line)
    return notices


def clean_text(text: str) -> str:
    cleaned = _MARKER_RE.sub("", str(text or "")).strip().strip("“”\"'")
    return cleaned[:_MAX_TEXT_CHARS].strip()


def parse_draft(raw: str) -> str:
    data = parse_first_json_object(raw) or {}
    if str(data.get("decision") or "").lower() != "send":
        return ""
    return clean_text(str(data.get("text") or ""))


def parse_verdict(raw: str) -> tuple[bool, str]:
    """自检的结论和一句理由。"""

    data = parse_first_json_object(raw) or {}
    return str(data.get("decision") or "").lower() == "send", str(data.get("reason") or "")[:120]


_SHARE_HEADER = (
    "你这两天上网看到的、查明白的事（都是真实记录，引号里是原话）。"
    "说的是其中某件时，在 JSON 里加上 life_ref 填它的编号："
)
_SHARE_HEADER_GROUP = (
    "你这两天上网看到的、查明白的事（都是真实记录，引号里是原话；"
    "写着“听群里在聊…才去搜的”是这个群聊到、你后来去看的）。"
    "说的是其中某件时，在 JSON 里加上 life_ref 填它的编号："
)


def share_block(lines: Sequence[str], *, group: bool = False) -> str:
    header = _SHARE_HEADER_GROUP if group else _SHARE_HEADER
    return "\n".join([header, *(f"{n}. {line}" for n, line in enumerate(lines, start=1))])


def parse_life_ref(raw: str, candidates: Sequence[dict[str, Any]]) -> list[str]:
    """草稿 JSON 里的 life_ref（1 起的编号）对应的经历 ID；没写或越界就是空。"""

    ref = (parse_first_json_object(raw) or {}).get("life_ref")
    if isinstance(ref, bool) or not isinstance(ref, int) or not 1 <= ref <= len(candidates):
        return []
    return [str(candidates[ref - 1]["episode_id"])]


def _day_label(ts: float, now: float) -> str:
    at, today = local_datetime(ts), local_datetime(now)
    gap = (today.date() - at.date()).days
    day = {0: "今天", 1: "昨天", 2: "前天"}.get(gap, f"{at.month}月{at.day}日")
    return f"{day} {at:%H:%M}"


async def _companion_call(
    context: Any, method: str, payload: dict[str, Any]
) -> dict[str, Any] | None:
    """调用 xiaoqing_companion 的一项服务；插件不在、超时、出错或回了 ``error`` 时是 None（记一条日志）。"""

    capability = optional_capability(context, "companion")
    if capability is None:
        return None
    try:
        result = await asyncio.wait_for(
            getattr(capability, method)(payload), timeout=_COMPANION_TIMEOUT
        )
    except Exception as exc:
        log.info(LogEvent("proactive.companion_unavailable", method=method, error=exc))
        return None
    if not isinstance(result, dict) or "error" in result:
        log.info(LogEvent("proactive.companion_refused", method=method))
        return None
    return result


async def ledger_offers(
    context: Any, chat_id: str, record: ProactiveRecord
) -> list[dict[str, Any]]:
    """这个会话的账本里排好序的素材（字段见 xiaoqing_companion 的 ``companion.material``）。

    已经说出、还在等结局的（``record.spoken_offers``）不算：说出时报给账本的那次没报成的话，发前认领的
    租约过了它会回到账本的收件箱，不能再说一遍。正在发的（认领着的）账本自己不给。账本关着、插件不在
    或出错时为空。
    """

    result = await _companion_call(context, "material", {"scope": chat_id})
    offers = result.get("offers") if result else None
    said = {offer_id for _ts, _text, spoken in record.spoken_offers for offer_id, _title in spoken}
    return [
        offer
        for offer in (offers if isinstance(offers, list) else ())
        if isinstance(offer, dict) and offer.get("id") not in said
    ]


async def ledger_context(context: Any, chat_id: str) -> tuple[bool, str]:
    """这个会话此刻的跨插件状态快照（来自 xiaoqing_companion 的 ``companion.context``）：(对方此刻忙不忙
    （``busy_now``：正在日程里或日程快开始了）, 交给起草的一段，例如今日日程负荷与近 30 天主动话题反馈)。
    账本关着、插件不在、超时或出错时是 (False, "")：按不忙处理。"""

    result  = await _companion_call(context, "context", {"scope": chat_id}) or {}
    summary = str(result.get("summary") or "").strip()
    block   = f"你从其他插件了解到的对方此刻状态：\n{summary}" if summary else ""
    return result.get("busy_now") is True, block


async def _report_outcome(
    context: Any,
    chat_id: str,
    *,
    spoken: Sequence[str]   = (),
    engaged: Sequence[str]  = (),
    declined: Sequence[str] = (),
    released: Sequence[str] = (),
    token: str              = "",
) -> bool:
    """告诉 xiaoqing_companion 这个会话说出了哪些素材、说出后别人接了哪些、推开了哪些，以及哪些认领了
    却没说成、放开（账本开着没有都照记）；返回报成没有。``token`` 是认领时账本给的标识，放开时带上：
    账本只放开仍归这次认领的。"""

    payload: dict[str, Any] = {
        "scope"   : chat_id,
        "spoken"  : list(spoken),
        "engaged" : list(engaged),
        "declined": list(declined),
        "released": list(released),
        "token"   : token,
    }
    return await _companion_call(context, "report_outcome", payload) is not None


def near_due(offer: dict[str, Any], now: float, within: float) -> bool:
    """素材的到期时间在 ``within`` 秒之内（含已经过了的）：不等节律，私聊里开口间隔、上一条没回和对方此刻
    忙也不拦它，上次尝试后的冷却只在它那时还不临近时不拦（``consider_private``）。"""

    return offer.get("due_at") is not None and float(offer["due_at"]) <= now + within


_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"})


def offer_image(offer: Mapping[str, Any]) -> str:
    """账本素材附带的本地图片（``media.path``）合法且还在时是它的路径；没有附图、不是常见图片后缀或
    文件已经不在时为空。"""

    media = offer.get("media")
    path  = str(media.get("path") or "") if isinstance(media, Mapping) else ""
    if not path:
        return ""
    candidate = Path(path)
    return path if candidate.suffix.lower() in _IMAGE_SUFFIXES and candidate.is_file() else ""


def offer_block(offers: Sequence[dict[str, Any]], *, who: str, now: float) -> str:
    """起草和自检看到的账本素材：编号、标题、来源插件、时间和还在的附图说明，下一行是原文（工具来源的文字）。"""

    lines = [_OFFER_HEADER.format(who=who)]
    for n, offer in enumerate(offers, start=1):
        about = f"来自 {offer['source']}"
        if offer.get("due_at"):
            about += f"，时间：{_day_label(offer['due_at'], now)}"
        if offer_image(offer):
            caption = str(offer["media"].get("caption") or "").strip()
            about += f"，附带图片：{caption}" if caption else "，附带图片"
        lines.append(f"{n}. {offer['title']}（{about}）")
        if detail := str(offer.get("detail") or "").strip():
            lines.append(f"   {detail}")
    return "\n".join(lines)


def parse_offer_refs(raw: str, offers: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """草稿 JSON 里的 offer_refs（1 起的编号列表）指到的素材，按先后去重；没写、写错或越界的不算。"""

    refs = (parse_first_json_object(raw) or {}).get("offer_refs")
    if not isinstance(refs, list):
        return []
    used = {
        str(offers[ref - 1]["id"]): offers[ref - 1]
        for ref in refs
        if not isinstance(ref, bool) and isinstance(ref, int) and 1 <= ref <= len(offers)
    }
    return list(used.values())


async def draft_image(
    context: Any, runtime: Any, chat_id: str, raw: str, used: Sequence[dict[str, Any]]
) -> str:
    """随这条主动消息发的图：草稿说到的素材（``used``）里第一张还在的附图；没有时按草稿 JSON 的
    ``meme_mood``（她想配的情绪）从这个会话可用的表情库里挑一张对得上的，和回复里发表情包同一套匹配；
    都没有、或表情库这次读不了时为空，只发文字。"""

    attached = next((path for path in map(offer_image, used) if path), "")
    mood     = (parse_first_json_object(raw) or {}).get("meme_mood")
    if attached or not isinstance(mood, str) or not mood.strip():
        return attached
    wanted = ParsedMarker(
        kind="emoji", hint=mood.strip()[:OUTBOUND_HINT_MAX_CHARS], raw_span=(0, 0)
    )
    try:
        resolved = await resolve_marker(wanted, context=context, runtime=runtime, chat_id=chat_id)
    except Exception as exc:
        log.info(LogEvent("proactive.meme_unavailable", chat_id=chat_id, error=exc))
        return ""
    part = marker_media_part(context, resolved) if resolved is not None else None
    return str(part.get("file_path") or "") if part else ""


def claimed_refs(
    raw: str,
    *,
    candidates: Sequence[dict[str, Any]],
    offers: Sequence[dict[str, Any]],
    loop: Any = None,
) -> str:
    """她在草稿 JSON 里自报说到了材料里的哪几件事（``life_ref``、``offer_refs``、``due_ref``），连同核对的
    要求写成一段，接在交给发送前自检的那句话后面。

    这几个字段是模型自己填的，正文可能根本没提：自检对着正文核对，对不上的拦下，送达后才不会把没说的事
    记成说过、把没问的事记成问过。``loop`` 是私聊材料里时间已经到了的那件事，没有时为 None。
    """

    shared = set(parse_life_ref(raw, candidates))
    named  = [
        f"上网看到的事第{n}件"
        for n, candidate in enumerate(candidates, start=1)
        if str(candidate["episode_id"]) in shared
    ]
    named += [f"递来的事「{offer['title']}」" for offer in parse_offer_refs(raw, offers)]
    if loop is not None and (parse_first_json_object(raw) or {}).get("due_ref") is True:
        named.append(f"时间已经到了的事「{loop.title}」")
    if not (candidates or offers or loop):
        return ""
    said = (
        "说到了：" + "；".join(named) if named else "没说到上网看到的事、递来的事和时间已经到了的事"
    )
    return f"她自报这句话{said}。{_CLAIMS_CHECK}"


def usually_active(rhythm: Sequence[Sequence[int]], moment: datetime) -> bool:
    """此刻是不是这个会话里通常有人说话的时候：这个星期几的这个小时的消息数不少于每格的平均数。

    节律记下的消息还不到 ``_RHYTHM_CELLS`` 条时按活跃时段，调用方已经按它判断过。
    """

    total = sum(sum(row) for row in rhythm)
    if total < _RHYTHM_CELLS:
        return True
    return rhythm[moment.weekday()][moment.hour] * _RHYTHM_CELLS >= total


def usual_hours(rhythm: Sequence[Sequence[int]]) -> list[int]:
    """一天里通常有人说话的几个小时（不分星期几，和 ``usually_active`` 同一个门槛）；记下的还不够时为空。"""

    total = sum(sum(row) for row in rhythm)
    if total < _RHYTHM_CELLS:
        return []
    return [
        hour
        for hour in range(RHYTHM_HOURS)
        if sum(row[hour] for row in rhythm) * RHYTHM_HOURS >= total
    ]


def _replies_after(history: Sequence[Any], ts: float) -> list[Any]:
    """她在 ``ts`` 主动说的话之后 ``_REPLY_WINDOW_SECONDS`` 内别人说的话，按时间先后。

    “有没有人接”都从它出发：起草时给她看的前几次结局只看其中第一句（``feedback_block``），报给
    xiaoqing_companion 的每件素材的结局看紧跟其后的若干句（``_reactions``）。
    """

    return [
        m
        for m in history
        if m.role == "user" and ts < float(m.ts or 0.0) <= ts + _REPLY_WINDOW_SECONDS
    ]


async def _complete(route: str, secrets: dict[str, Any], llm: Any, system: str, user: str) -> str:
    return await chat_completions(
        route    = route,
        secrets  = secrets,
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}],
        **llm.as_kwargs(),
    )


async def _reactions(
    runtime: Any,
    secrets: dict[str, Any],
    said: str,
    offers: Sequence[tuple[str, str]],
    replies: Sequence[Any],
) -> tuple[dict[str, str], str] | None:
    """逐段读取窗口内的回复，每件素材以最近一次明确表态为准；同时可选提取一句明确偏好线索。"""

    things = "\n".join(f"{n}. {title}" for n, (_offer_id, title) in enumerate(offers, start=1))
    heard = "\n".join(f"{m.name or '有人'}：{render_stored_message(m).strip()}" for m in replies)
    verdicts: dict[str, str] = {}
    pref_note = ""
    while heard and len(verdicts) < len(offers):
        start = max(0, len(heard) - _REACTION_CHARS)
        if start and (boundary := heard.find("\n", start, len(heard) - 1)) >= 0:
            start = boundary + 1
        chunk, heard = heard[start:], heard[:start].rstrip()
        try:
            raw = await _complete(
                "checker",
                secrets,
                runtime.cfg.llm_config("checker"),
                _REACTION_INSTRUCTION,
                f"她说：{said}\n说到的事：\n{things}\n之后别人说的：\n{chunk}",
            )
        except LLMError:
            return None
        data = parse_first_json_object(raw) or {}
        if not pref_note and isinstance(data.get("note"), str):
            pref_note = data["note"].strip()[:80]
        for n, (offer_id, _title) in enumerate(offers, start=1):
            verdict = data.get(str(n))
            if not isinstance(verdict, str) or verdict not in _REACTIONS:
                return None
            if verdict != "unrelated":
                verdicts.setdefault(offer_id, verdict)
    return verdicts, pref_note


async def _settle_spoken_offers(
    context: Any, runtime: Any, state: Any, chat_id: str, *, now: float
) -> bool:
    """前几次主动说出的素材的结局：说出后 ``_REPLY_WINDOW_SECONDS`` 的窗口关上以后，把窗口里别人说的话
    交给 checker 逐件判断一次态度（``_reactions``），接了的报给 xiaoqing_companion 记一次有人接，推开的报
    推开，无关的不报；若对方表达了明确偏好，顺带写入统一记忆的 ``person.pref``。"""

    key    = record_key(chat_id)
    record = state.proactive_state.get(key)
    if not record.spoken_offers:
        return True
    # 留着的全部聊天记录：窗口关上时，紧跟她那句的话在热闹的群里可能已经不在最近几十条里
    history = await state.memory_store.get_async(chat_id)
    secrets = ai_route_context(context, chat_id=chat_id)
    deadline      = _run_deadline(context)
    within_budget = True
    for ts, said, offers in record.spoken_offers:
        closed    = now - ts > _REPLY_WINDOW_SECONDS
        replies   = _replies_after(history, ts) if closed else []
        pref_note = ""
        try:
            remaining = max(0.0, deadline - asyncio.get_running_loop().time())
            async with asyncio.timeout(remaining * 0.75):
                judged = (
                    await _reactions(runtime, secrets, said, offers, replies)
                    if replies
                    else ({}, "")
                )
            verdicts  = None if judged is None else judged[0]
            pref_note = "" if judged is None else judged[1]
        except TimeoutError:
            within_budget = False
            verdicts      = None
            state.proactive_state.defer_feedback(key, offers[0][0])
        except asyncio.CancelledError:
            state.proactive_state.defer_feedback(key, offers[0][0])
            raise
        except Exception as exc:
            log_public_error(context, exc, component=f"xiaoqing_chat.proactive.settle.{key}")
            state.proactive_state.defer_feedback(key, offers[0][0])
            continue
        settled = closed and (
            verdicts is not None or now - ts > _REPLY_WINDOW_SECONDS + _REACTION_RETRY_SECONDS
        )
        verdicts = verdicts or {}
        if (
            await _report_outcome(
                context,
                chat_id,
                spoken   = [offer_id for offer_id, _title in offers],
                engaged  = [k for k, value in verdicts.items() if value == "engaged"],
                declined = [k for k, value in verdicts.items() if value == "declined"],
            )
            and settled
        ):
            if pref_note and chat_id.startswith("u") and chat_id[1:].isdigit():
                await memory_client.push_lasting(
                    context,
                    state,
                    chat_id,
                    bot_name = configured_bot_name(context),
                    ops      = [
                        {
                            "op"  : "add",
                            "kind": "person.pref",
                            "text": pref_note,
                            "data": {"user_id": int(chat_id[1:]), "source": "companion"},
                        }
                    ],
                )
            await asyncio.to_thread(state.proactive_state.settle_offers, key, {offers[0][0]})
    return within_budget


def feedback_block(record: ProactiveRecord, history: Sequence[Any], *, now: float) -> str:
    """她前几次主动说的话，各自之后有没有人接；聊天记录已经翻不到的那几次只列原话。"""

    rows = [(ts, text) for ts, text in record.recent if 0 <= now - ts <= _FEEDBACK_SECONDS]
    if not rows:
        return ""
    oldest = min((float(m.ts or 0.0) for m in history), default=now)
    lines = []
    for ts, text in rows[-_FEEDBACK_LINES:]:
        outcome = ""
        if ts >= oldest:
            reply   = next(iter(_replies_after(history, ts)), None)
            outcome = (
                f"（{reply.name or '有人'}接了：{render_stored_message(reply).strip()[:_REPLY_QUOTE_CHARS]}）"
                if reply is not None
                else "（没人接）"
            )
        lines.append(f"- {_day_label(ts, now)}：{text}{outcome}")
    return "\n".join([_FEEDBACK_HEADER, *lines])


def _materials(*, now: float, idle_minutes: int, sections: Sequence[str], dialogue: str) -> str:
    """起草和自检看到的全部材料：此刻、她手里的各段东西（空的略过）、最近的群聊。"""

    head = f"现在：{describe_now(now)}，群里已经安静了约{idle_minutes}分钟。"
    tail = "最近的群聊：\n" + (dialogue or "（无）")
    return "\n\n".join([head, *(section for section in sections if section), tail])


# ───────────────────────────── 交出去的消息 ─────────────────────────────


@dataclass(frozen=True)
class Outgoing:
    """交给 Core 的一条主动消息（群里主动开口、私聊主动联系、看完视频的回话）：发之前确认什么、送达后
    记什么。

    整份是普通数据，经 ``ScheduledDelivery.payload`` 交给 Core，再原样交回 ``confirm_delivery`` 和
    ``settle_delivery``；这两步都由插件此刻加载着的这一代来做。
    """

    chat_id        : str  # 会话 ID：g<群号> / u<QQ号>
    generation     : str  # 起草前记下的会话代际（get_profile_generation）
    drafted_at     : float  # 这次检查开始的时刻（秒）
    text           : str
    reasoning      : str  # 动作历史里记的来由：group_idle / private_contact / watch_followup
    shared_life_ids: tuple[str, ...] = ()
    # 草稿说到的账本素材（编号, 标题）；标题留着，之后判断别人接话时对这件事的态度
    offers: tuple[tuple[str, str], ...] = ()
    # 起草材料里有账本素材：这条不交给生活记录抽取，她转述的事不会被记成她自己的近况
    offered: bool = False
    # 发之前账本得开着（私聊主动联系；起草材料里有账本素材的群）
    ledger: bool = False
    # 发之前对方在 drafted_at 之后没说过话（私聊主动联系的草稿是按“对方安静”写的）
    quiet: bool = False
    # 占私聊每天的预算（private_daily_budget）：私聊主动联系和私聊里看完视频的回话
    budget    : bool = False
    asked_loop: str  = ""  # 送达后记为已问的到期的事（统一记忆的笔记编号）
    # 看完视频的回话回的请求编号：发之前这个会话还得在等它，送达后回执；不为空时开关看
    # life.enable_watch_requests，为空时看 proactive.enabled
    watch_request: str = ""
    # 随文字一起发的本地图片（draft_image）；为空时只发文字
    image_path: str = ""
    # 这条消息自己的编号：占预算的确认时按它记下正要发，结算时按它放开
    key: str = field(default_factory=lambda: uuid.uuid4().hex)


def outgoing_delivery(out: Outgoing, message: Sequence[dict[str, Any]]) -> ScheduledDelivery:
    """把 ``out`` 交给 Core，发往它的会话：``message`` 后面接上 ``out.image_path`` 这张图（有的话），交给传输
    之前由 ``confirm_delivery`` 确认，结果出来后由 ``settle_delivery`` 结算。"""

    kind: Literal["group", "private"] = "group" if out.chat_id.startswith("g") else "private"
    picture                           = (image(out.image_path),) if out.image_path else ()
    return ScheduledDelivery(
        DeliveryTarget(kind, int(out.chat_id[1:])),
        (*message, *picture),
        confirm = _CONFIRM_ENTRY,
        settle  = _SETTLE_ENTRY,
        payload = asdict(out),
    )


async def _release(context: Any, chat_id: str, claimed: Sequence[str], token: str) -> bool:
    """放开这条消息认领了却没说成的素材，回到账本的收件箱（没有时不调用）；``token`` 是认领时账本给的。"""

    return not claimed or await _report_outcome(context, chat_id, released=claimed, token=token)


async def confirm_delivery(payload: Mapping[str, Any], context: Any) -> dict[str, Any] | bool:
    """Core 交给传输之前的确认：这条消息此刻还能不能发。能发时返回票据 ``{"claimed": 认领下的素材编号,
    "token": 账本给的认领标识}``，Core 结算时原样交回 ``settle_delivery``；不能发时返回 False，Core 不发、
    按未投递结算。

    起草要几十秒，交出后还要排在前面的消息后面等发送和回执，这期间情况可能变了。要等的几步先做：要看账本的
    （``Outgoing.ledger``）向账本认领草稿说到的素材（``companion.claim``），看完视频的回话读一遍请她看视频的
    名单。之后的核对一步也不再让出事件循环，看到的就是交给传输那一刻的状态：这种消息的开关还开着（看完
    视频的回话看 ``life.enable_watch_requests``，其余看 ``proactive.enabled``，都要 ``enable_smalltalk``）；
    会话没被 ``/xc 重置``；私聊主动联系的对方在起草之后没说过话；认领时账本开着；草稿说到的素材都获准了
    （别处正在说、过期了的没获准）；这个会话还在等这个视频的回话（没被重置删掉、没当场答过）；占私聊预算的
    今天还有余量，已经确认、还没结算的也算上，有余量时占下一次（``reserve``）。有一条不过就不发，放开已经
    认领的；素材没全获准时还记下这次尝试，别的都不记。认领后的素材不再出现在 ``companion.material`` 里，
    别的会话、Pendo 的模板都不会同时用它。
    """

    # watch_requests 起草时要用本模块，只能在这里导入
    from .watch_requests import waiting_for

    out             = Outgoing(**payload)
    state           = bound_state(context)
    key             = record_key(out.chat_id)
    ids             = [offer_id for offer_id, _title in out.offers]
    switch_revision = state.proactive_state.switch_revision(key)
    if out.quiet:
        await state.memory_store.get_async(out.chat_id)  # 读进缓存，核对时不用再等磁盘
    claim = (
        await _companion_call(
            context, "claim", {"scope": out.chat_id, "ids": ids, "token": out.key}
        )
        if out.ledger
        else None
    )
    waiting = (
        await waiting_for(context, out.watch_request, out.chat_id) if out.watch_request else True
    )
    claimed = list(claim.get("claimed") or ()) if claim else []
    token   = str(claim.get("token") or "") if claim else ""
    cfg     = load_runtime(context).cfg
    now     = time.time()
    if not (
        cfg.enable_smalltalk
        and (cfg.life.enable_watch_requests if out.watch_request else cfg.proactive.enabled)
    ):
        reason = "switched_off"
    elif out.reasoning == "group_idle" and int(out.chat_id[1:]) not in _target_groups(
        context, cfg.proactive.group_ids
    ):
        reason = "group_removed"
    elif not session_is_current(context.data_dir, out.chat_id, out.generation):
        reason = "session_reset"
    elif out.quiet and any(
        m.role == "user" and float(m.ts or 0.0) > out.drafted_at
        for m in state.memory_store.get(out.chat_id)
    ):
        reason = "private_friend_active"
    elif out.ledger and (
        not (claim and claim.get("enabled"))
        or switch_revision != state.proactive_state.switch_revision(key)
    ):
        reason = "ledger_off"
    elif set(ids) - set(claimed):
        reason = "offer_taken"
    elif not waiting:
        reason = "watch_answered"
    elif out.budget and not state.proactive_state.reserve(
        key,
        out.key,
        now   = now,
        day   = day_key(local_datetime(now)),
        limit = cfg.proactive.private_daily_budget,
    ):
        reason = "private_daily_cap"
    else:
        return {"claimed": claimed, "token": token}
    log_skip(key, reason)
    await _release(context, out.chat_id, claimed, token)
    if reason == "offer_taken":
        await note_attempt(context, state, out.chat_id, out.generation, now=out.drafted_at)
    return False


async def _remember_said(
    context: Any, state: Any, out: Outgoing, message_ids: Sequence[Any], *, delivered: bool
) -> bool:
    """写下她说了这句话：聊天记录（带 ``message_ids``）、节奏记录（``delivered`` 时连同说出的素材）和动作
    历史；返回写了没有。核对代际和写入在会话锁里，和 ``main.forget`` 的清理不交错：起草之后会话被
    ``/xc 重置`` 的什么也不写，旧消息不进新会话。"""

    now = time.time()
    async with chat_lock(out.chat_id):
        if not session_is_current(context.data_dir, out.chat_id, out.generation):
            log.info(LogEvent("proactive.delivered_after_reset", chat_id=out.chat_id))
            return False
        history = state.memory_store.get(out.chat_id)
        if not any(m.delivery_key == out.key for m in history):
            parts = list(build_text_message_parts(out.text))
            if out.image_path:
                parts.append({"kind": "image", "file_path": out.image_path})
            state.memory_store.append(
                out.chat_id,
                role          = "assistant",
                name          = configured_bot_name(context),
                local_id      = allocate_local_id(out.chat_id),
                parts         = parts,
                source_plugin = "xiaoqing_chat",
                message_ids   = message_ids,
                delivery_key  = out.key,
                ts            = now,
            )
        await to_thread_owned(state.memory_store.persist, out.chat_id)
        state.set_last_reply_ts(out.chat_id, now)
        await to_thread_owned(
            state.proactive_state.record,
            record_key(out.chat_id),
            ts              = now,
            day             = day_key(local_datetime(now)),
            shared_life_ids = out.shared_life_ids,
            text            = out.text,
            delivery_key    = out.key,
            offers          = out.offers if delivered else (),
        )
        recent = await state.action_history.get_recent_async(out.chat_id, max_items=200)
        if not any(item.detail.get("delivery_key") == out.key for item in recent):
            state.action_history.append(
                out.chat_id,
                ActionRecord(
                    ts           = now,
                    local_target = "",
                    action       = "proactive_message",
                    reasoning    = out.reasoning,
                    detail       = {"text": out.text[:200], "delivery_key": out.key},
                    executed     = True,
                ),
            )
        await to_thread_owned(state.action_history.flush, out.chat_id)
    return True


async def settle_delivery(
    payload: Mapping[str, Any],
    delivered: bool | None,
    message_ids: Sequence[Any],
    ticket: Mapping[str, Any] | None,
    context: Any,
) -> None:
    """Core 拿到传输结果后的结算：``delivered`` 为 True（送达）、False（没发出去，包括没通过发前确认）或
    None（结果未知）；``ticket`` 是 ``confirm_delivery`` 交回的票据，这条没交给传输时为 None。

    送达或结果未知时她可能已经说了：会话没被重置的话写下这句（``_remember_said``）；送达时还把说出的素材
    报给 companion、等它们的结局，到期的事记为已问（``push_lasting``，记忆这次不可用也会补上），看视频的
    请求回执。这条占着的预算不再算正要发的（``release``）。没发出去和结果未知时，票据里认领下的素材带着
    认领标识放开（``released``），回到账本的收件箱：结果未知时素材不报成说过、不等结局，一般素材可重新递交。委托投递的素材以结果未知结束，来源据此结束本期。确认和结算不是同一代插件时（中间热重载
    了），占的预算记在节奏记录里、认领在票据里，新的一代照样放开。``Outgoing.offered`` 的这条不交给生活
    记录抽取。
    """

    out     = Outgoing(**payload)
    state   = bound_state(context)
    runtime = load_runtime(context)
    said    = delivered is not False and await _remember_said(
        context, state, out, message_ids, delivered=bool(delivered)
    )
    state.proactive_state.release(record_key(out.chat_id), out.key)
    if not delivered:
        released = ticket["claimed"] if ticket else [offer_id for offer_id, _ in out.offers]
        await _release(context, out.chat_id, released, ticket["token"] if ticket else out.key)
    if delivered is False:
        log.info(LogEvent("proactive.delivery_failed", chat_id=out.chat_id))
    if not said:
        return
    schedule_memory_persist(context, runtime, chat_id=out.chat_id)
    schedule_action_history_flush(context, runtime, chat_id=out.chat_id)
    bot_name = configured_bot_name(context)
    if delivered and out.watch_request:
        # watch_requests 起草时要用本模块，只能在这里导入
        from .watch_requests import report_watched

        await report_watched(context, runtime, out.watch_request, out.chat_id)
    if delivered and out.offers:
        await _report_outcome(
            context, out.chat_id, spoken=[offer_id for offer_id, _title in out.offers]
        )
    if delivered and out.asked_loop:
        asked = {"loop": "asked", "asked_at": time.time()}
        await memory_client.push_lasting(
            context,
            state,
            out.chat_id,
            bot_name = bot_name,
            ops      = [{"op": "update", "id": out.asked_loop, "data": asked}],
        )
    if out.offered:
        return
    history = list(await state.memory_store.get_recent_async(out.chat_id, max_items=DIALOGUE_ITEMS))
    spawn_life_extraction(
        context,
        runtime,
        state,
        chat_id  = out.chat_id,
        bot_name = bot_name,
        secrets=ai_route_context(context, chat_id=out.chat_id),
        history = history,
        source  = "proactive",
    )


# ───────────────────────────── 起草 ─────────────────────────────


async def draft_through_judge(
    runtime: Any,
    *,
    chat_id: str,
    secrets: dict[str, Any],
    system: str,
    material: str,
    history: Sequence[Any],
    judge_system: str,
    claims: Callable[[str], str] | None = None,
) -> tuple[str, str] | None:
    """起草 → 本地复读检查 → 发送前自检；返回 (草稿, 模型原始输出)，不通过返回 None。

    ``claims`` 把模型原始输出写成她自报说到了哪几件事的一段（``claimed_refs``），接在交给自检的那句话
    后面；为 None 时草稿没有要核对的引用。自检拦下时把理由交回去重写一次（多数是一个说过头的细节或一个
    不准的时间词）；第二稿还不过，或者她自己选择不说、和最近说过的话重复，这一次就不开口。
    """

    check = runtime.cfg.reply_check
    retry = ""
    for _ in range(_DRAFT_ATTEMPTS):
        try:
            raw = await _complete(
                "chat",
                secrets,
                llm_call_config(runtime.cfg, foreground=True),
                system,
                material + retry,
            )
            draft = parse_draft(raw)
        except LLMError:
            log_skip(chat_id, "draft_failed")
            return None
        if not draft:
            log_skip(chat_id, "model_skip")
            return None
        if heuristic_check(
            reply                = draft,
            history              = history,
            max_repeat_compare   = check.max_repeat_compare,
            similarity_threshold = check.similarity_threshold,
            max_assistant_in_row = check.max_assistant_in_row,
        ):
            log_skip(chat_id, "local_check")
            return None
        references = claims(raw) if claims else ""
        if not runtime.cfg.proactive.enable_persona_judge and not references:
            return draft, raw
        judged = f"{material}\n\n她准备发：{draft}"
        try:
            allowed, reason = parse_verdict(
                await _complete(
                    "checker",
                    secrets,
                    runtime.cfg.llm_config("checker"),
                    judge_system
                    if runtime.cfg.proactive.enable_persona_judge
                    else _CLAIMS_CHECK + "。输出 JSON，decision 为 send 或 drop，reason 写明理由。",
                    f"{judged}\n\n{references}" if references else judged,
                )
            )
        except LLMError:
            allowed, reason = False, ""
        if allowed:
            return draft, raw
        if not reason:
            break
        retry = f"\n\n你刚才想发：{draft}\n发之前自己看了一遍，觉得不行：{reason}\n改掉这一点重说，或者换一件事说。"
    log_skip(chat_id, "judge")
    return None


def log_skip(chat_id: str | None, code: str, **numbers: float) -> None:
    """记一次没开口及原因，排查“她怎么一直不说话”时能直接看到卡在哪一步。"""

    log.info(
        LogEvent(
            "proactive.skip",
            chat_id     = chat_id,
            reason_code = code,
            **{key: round(value, 1) for key, value in numbers.items()},
        )
    )


def tried_recently(record: ProactiveRecord, now: float, minutes: float) -> bool:
    """``minutes`` 分钟内问过一次模型、没有能发的草稿，之后也没发出过主动消息。

    “刚问过模型没发出去，情况没变时再问也是同样的结论”；之后成功发出过一条的，只受开口间隔约束。
    """

    return record.last_attempt_ts > record.last_ts and now - record.last_attempt_ts < minutes * 60.0


async def note_attempt(
    context: Any, state: Any, chat_id: str, generation: str, *, now: float
) -> None:
    """问过模型、没有能发的草稿（她选择不说、本地检查或自检拦下）：记下这次尝试，
    ``retry_after_skip_minutes`` 的冷却从这里算。

    起草要几十秒，这期间会话被重置（``generation`` 变了）时什么也不记；核对和写入在会话锁里，和
    ``main.forget`` 的清理不交错。起草没做完就被取消（这次检查的时间用完）的走不到这里，不进冷却；
    交出了草稿的也不记，发出去以后只受开口间隔约束。
    """

    key = record_key(chat_id)
    async with chat_lock(chat_id):
        if not session_is_current(context.data_dir, chat_id, generation):
            log_skip(key, "session_reset")
            return
        await asyncio.to_thread(state.proactive_state.record_attempt, key, ts=now)


def _target_groups(context: Any, configured: Sequence[int]) -> list[int]:
    groups = [int(group) for group in context.default_groups()]
    if configured:
        allowed = set(configured)
        groups  = [group for group in groups if group in allowed]
    return groups


async def _consider_group(
    context: Any,
    runtime: Any,
    state: Any,
    group_id: int,
    *,
    now: float,
    life_text: str,
    ledger_on: bool,
) -> ScheduledDelivery | None:
    """一个群这一次能不能开口、说什么；``ledger_on`` 是这个群的账本开没开（开着才有递来的素材）。"""

    cfg     = runtime.cfg.proactive
    chat_id = f"g{group_id}"
    record  = state.proactive_state.get(chat_id)
    today   = day_key(local_datetime(now))
    if record.count_on(today) >= cfg.max_per_group_per_day:
        log_skip(chat_id, "daily_cap")
        return None
    if now - record.last_ts < cfg.min_interval_hours * 3600.0:
        log_skip(chat_id, "interval", minutes_since=(now - record.last_ts) / 60)
        return None
    if tried_recently(record, now, cfg.retry_after_skip_minutes):
        # 刚试过一次没发出去：群里情况没变时再问一遍模型也只是同样的结论。
        log_skip(chat_id, "recent_attempt")
        return None
    generation = get_profile_generation(context.data_dir, chat_id)
    history = list(await state.memory_store.get_recent_async(chat_id, max_items=_HISTORY_ITEMS))
    if not history:
        log_skip(chat_id, "no_history")
        return None
    last = history[-1]
    idle = now - float(last.ts or 0.0)
    if idle < cfg.min_group_idle_minutes * 60.0:
        log_skip(chat_id, "not_idle", idle_minutes=idle / 60)
        return None
    if idle > cfg.max_group_dormant_hours * 3600.0:
        log_skip(chat_id, "dormant", idle_minutes=idle / 60)
        return None
    # Agent 交付也算自己的末句；通用聊天轮次和推送材料分类保持各自语义。
    if last.role == "assistant" and last.source_plugin in _OWN_SOURCES | {"xiaoqing_agent"}:
        # 最后一句是她自己说的，没人接；再开口就成了自言自语。
        log_skip(chat_id, "own_last_word")
        return None
    secrets = ai_route_context(context, chat_id=chat_id)
    if secrets.get("_ai") is None:
        log_skip(chat_id, "ai_unavailable")
        return None

    bot_name = configured_bot_name(context)
    life     = runtime.cfg.life
    moment   = local_datetime(now)
    recalled = await memory_client.recall(
        context,
        purpose    = "proactive",
        chat_id    = chat_id,
        history    = history,
        self_limit = int(life.self_timeline_max_injected),
    )
    # 这个群还记着的话题词交过去：对方据此标出哪些事是这个群聊到她才去搜的。
    candidates = await fetch_share_candidates(
        context, runtime, exclude_ids=record.shared_life_ids, topics=recalled.topics
    )
    notices = await push_notices(runtime, state, chat_id, history, now=now, secrets=secrets)
    # 账本里的素材：到期时间不近的等到群里通常有人说话的时候
    offers = await ledger_offers(context, chat_id, record) if ledger_on else []
    if not usually_active(record.rhythm, moment):
        offers = [
            offer for offer in offers if near_due(offer, now, cfg.min_interval_hours * 3600.0)
        ]
    offers   = offers[:MAX_OFFERS_PER_MESSAGE]
    sections = [
        # 可以说的事
        share_block([c["line"] for c in candidates], group=True) if candidates else "",
        offer_block(offers, who="这个群", now=now) if offers else "",
        today_block(state.daily_life.get(day_key(moment)), moment, header=_TODAY_HEADER)
        if life.enable_daily_life
        else "",
        _NOTICE_HEADER + "\n" + "\n".join(notices) if notices else "",
        # 说的时候要对得上的：此刻的作息、她自己说过的事、这个群的情况、前几次说过什么
        life_text,
        # 分享候选里已经有这几条经历的细节：自我页里只引用它们的行不再放。
        recalled.self_page(c["episode_id"] for c in candidates)
        if life.enable_self_timeline
        else "",
        self_timeline_block(recalled.self_entries, now=now) if life.enable_self_timeline else "",
        recalled.block("group"),
        feedback_block(record, history, now=now),
    ]
    card    = runtime.cfg.personality.card
    persona = "\n\n".join(
        part for part in (card.facts(bot_name), card.scoped(SCOPE_CHAT, bot_name)) if part
    )
    dialogue = build_dialogue_prompt(
        history[-_GROUP_DIALOGUE_ITEMS:],
        bot_name  = bot_name,
        truncate  = True,
        max_chars = _GROUP_DIALOGUE_CHARS,
        max_items = _GROUP_DIALOGUE_ITEMS,
    )
    material = _materials(
        now=now, idle_minutes=int(idle // 60), sections=sections, dialogue=dialogue
    )
    done = await draft_through_judge(
        runtime,
        chat_id      = chat_id,
        secrets      = secrets,
        system       = f"{persona}\n\n{_DRAFT_INSTRUCTION}",
        material     = material,
        history      = history,
        judge_system = f"{card.facts(bot_name)}\n\n{_JUDGE_INSTRUCTION}",
        claims=partial(claimed_refs, candidates=candidates, offers=offers),
    )
    if done is None:
        await note_attempt(context, state, chat_id, generation, now=now)
        return None
    draft, raw_draft = done
    used = parse_offer_refs(raw_draft, offers)
    log.info(LogEvent("proactive.send", chat_id=chat_id, text=draft, offers=len(used)))
    out = Outgoing(
        chat_id         = chat_id,
        generation      = generation,
        drafted_at      = now,
        text            = draft,
        reasoning       = "group_idle",
        shared_life_ids = tuple(parse_life_ref(raw_draft, candidates)),
        offers          = tuple((str(offer["id"]), str(offer["title"])) for offer in used),
        offered         = bool(offers),
        # 群里开口本身不看账本；带着账本素材起草的，发之前账本还得开着
        ledger     = bool(offers),
        image_path = await draft_image(context, runtime, chat_id, raw_draft, used),
    )
    return outgoing_delivery(out, segments(draft))


# ───────────────────────────── 一次检查 ─────────────────────────────


async def _until(context: Any, deadline: float, key: str, job: Awaitable[T]) -> T | None:
    """一个会话的流水，结果是 None 的两种情况：到 ``deadline``（事件循环时钟）还没做完就取消，记一条
    ``out_of_time``；抛出普通异常时记一条带会话键的 ``public_error``。取消照常传播。"""

    try:
        async with asyncio.timeout_at(deadline):
            return await job
    except TimeoutError:
        log_skip(key, "out_of_time")
        return None
    except Exception as exc:
        log_public_error(context, exc, component=f"xiaoqing_chat.proactive.{key}")
        return None


async def _session(
    context: Any,
    runtime: Any,
    state: Any,
    chat_id: str,
    *,
    now: float,
    consider: Callable[[], Awaitable[ScheduledDelivery | None]] | None,
) -> ScheduledDelivery | None:
    """一个会话这次检查的流水：先结算前几次说出的素材的结局，再看这次开不开口（``consider`` 为 None 时
    只结算）。结算抛出普通异常时记一条带会话键的 ``public_error``，这个会话照样往下看开不开口。这个会话
    正在另一次检查里（定时检查和高优检查同时到）时这次不看。"""

    key = record_key(chat_id)
    if not state.proactive_state.begin_check(key):
        log_skip(key, "checking_elsewhere")
        return None
    try:
        try:
            if not await _settle_spoken_offers(context, runtime, state, chat_id, now=now):
                return None
        except Exception as exc:
            log_public_error(context, exc, component=f"xiaoqing_chat.proactive.settle.{key}")
        return None if consider is None else await consider()
    finally:
        state.proactive_state.end_check(key)


def _run_deadline(context: Any) -> float:
    """这次检查要在什么时刻（事件循环时钟）之前做完：Core 给这次回调剩下的时间的 ``_RUN_SHARE``
    （``context.callback_deadline``），Core 不限时时 ``_UNLIMITED_RUN_SECONDS`` 秒。"""

    now   = asyncio.get_running_loop().time()
    limit = context.callback_deadline()
    return now + (_UNLIMITED_RUN_SECONDS if limit is None else (limit - now) * _RUN_SHARE)


async def run_proactive(
    context: Any, only: frozenset[str] | None = None
) -> list[ScheduledDelivery]:
    """一次定时检查；返回要发的群消息和私聊消息（通常为空）。``only`` 不为 None 时只看其中的会话键
    （高优检查，``run_woken``），其余一样。

    每个会话（群、私聊里的一个人）一条流水：先结算前几次说出的素材（不受时段和作息限制），再判断、起草、
    自检，交出这个会话的消息。各会话的流水并发，整次检查在 ``_run_deadline`` 之前返回：到时还没做完的
    会话取消，出错的会话只丢它自己；一个会话结算或起草得慢，耽误的只是它自己。
    """

    deadline = _run_deadline(context)
    runtime  = load_runtime(context)
    cfg      = runtime.cfg.proactive
    if not cfg.enabled or not runtime.cfg.enable_smalltalk:
        return []
    now   = time.time()
    state = bound_state(context)

    # 账本开着的范围（xiaoqing_companion 不在时没有）：私聊只找这些人，这些会话才记节律、才有素材
    listed = await _companion_call(context, "enabled_scopes", {})
    on     = frozenset(listed.get("scopes") or ()) if listed else frozenset()
    groups = _target_groups(context, cfg.group_ids)
    people = sorted(int(scope[1:]) for scope in on if scope.startswith("u"))
    state.proactive_state.count_rhythm(record_key(scope) for scope in on)

    # 这次开不开口：活跃时段、作息（忙的时候普通检查一半机会，私聊只在作息空闲时；高优唤醒不受作息忙拦截）
    urgent_run = only is not None
    moment     = local_datetime(now)
    try:
        slot = routine_slot_now(runtime.cfg.personality.card, moment)
    except ValueError:
        slot = None
    speaking = False
    if not within_active_hours(
        cfg.active_hours_start, cfg.active_hours_end, moment.hour * 60 + moment.minute
    ):
        log_skip(None, "outside_active_hours")
    elif slot is not None and slot.availability == "asleep":
        log_skip(None, "asleep")
    elif (
        not urgent_run
        and slot is not None
        and slot.availability == "busy"
        and random.random() < 0.5
    ):
        log_skip(None, "busy")
    else:
        speaking = True
    if speaking and not groups and not urgent_run:
        log_skip(None, "no_target_group")
    private   = speaking and (urgent_run or slot is None or slot.availability == "free")
    life_text = state_text(slot) if runtime.cfg.life.enable_schedule_state else ""
    if only is not None:
        groups = [group_id for group_id in groups if record_key(f"g{group_id}") in only]
        people = [user_id for user_id in people if record_key(f"u{user_id}") in only]

    from .proactive_private import consider_private

    sessions: dict[str, Awaitable[ScheduledDelivery | None]] = {}
    for group_id in groups:
        chat_id = f"g{group_id}"
        group   = partial(
            _consider_group,
            context,
            runtime,
            state,
            group_id,
            now       = now,
            life_text = life_text,
            ledger_on = chat_id in on,
        )
        sessions[chat_id] = _session(
            context, runtime, state, chat_id, now=now, consider=group if speaking else None
        )
    for user_id in people:
        chat_id = f"u{user_id}"
        person  = partial(
            consider_private, context, runtime, state, user_id, now=now, life_text=life_text
        )
        sessions[chat_id] = _session(
            context, runtime, state, chat_id, now=now, consider=person if private else None
        )
    deliveries = await asyncio.gather(
        *(_until(context, deadline, record_key(chat_id), job) for chat_id, job in sessions.items())
    )
    return [delivery for delivery in deliveries if delivery is not None]


async def run_woken(context: Any) -> list[ScheduledDelivery]:
    """一次高优检查（每分钟一次）：取走被高优素材唤醒、还没检查的会话，按 ``run_proactive`` 同样的流程
    只看它们；没有时什么也不做。"""

    woken = bound_state(context).proactive_state.take_woken()
    return await run_proactive(context, only=woken) if woken else []
