"""冷群时以群友身份主动开口，以及群聊和私聊共用的起草、自检、回执和账本素材。默认关闭，
``proactive.enabled`` 打开后由定时任务驱动。

每次定时检查先向 xiaoqing_companion 要开着的账本（插件不在时没有）：私聊只找这些人，这些会话才记
节律、才有递来的素材；再结算前几次说出的素材有没有人接。然后对每个允许的群判断：在活跃时段内、
角色不在睡觉、群里安静了一阵但不是死群、最后一句不是她自己说的、今天开口次数和间隔都没超、最近
没有刚试过一次。满足时把她手里现成的东西交给聊天模型，让她挑一件对着这个群说；起草后过一遍本地
复读检查和发送前自检，自检拦下时带着理由重写一次，还不通过就不发，并在一段时间内不再尝试。

她手里的东西都来自已有记录：

- 这两天上网看到的、查明白的事（xiaoqing_life 给的候选，带内容本身：讲了什么、里面那句原话、
  链接；这个群聊到她才去搜的会标出来）；
- 今天身上发生的小事和各自的细节；
- 群里其他插件刚推送的内容：全文，有配图时连同图里看得到的东西；
- 账本开着时，别的插件递进这个群的账本、排好序的素材（至多三件；到期时间不近的等到群里通常有人
  说话的时候）；
- 这个群和群友的情况（统一记忆里的群页）、更长的一段最近群聊；
- 她前几次在这个群主动说过的话，以及之后有没有人接。

素材是工具来源的文字，只作为这一次起草和自检的材料，不写进记忆：材料里有素材的那条发出后也不交给
生活记录抽取，她转述的事不会被记成她自己的近况。草稿用 ``offer_refs`` 说用了哪几件；
投递确认后报给 xiaoqing_companion 记为说过，之后三小时内有人接话（和“之后有没有人接”同一个判断）、
接的人不是在推开这件事（问一次 checker 路由）时再报一次有人接。群友到期的事不在这里点名追问，等对方
自己开口时由回复顺口关心。发出去的话在投递确认或结果未知时才记进聊天记录和节奏记录，结果未知时素材
不算说过。

各会话（群、私聊里的一个人）的结算和起草并发进行，整次检查限在 ``_RUN_SECONDS`` 之内：到时还没做完
的会话取消、出错的会话记一条错误日志，这两种都不记这次尝试，其余会话的消息照常返回。起草要几十秒，做完后再核对一次：这期间会话被
``/xc 重置`` 的不发也不记；带着账本素材起草的、私聊的，账本还得开着。
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from functools import partial
from typing import Any, TypeVar

from core.delivery import DeliveryReceipt, ScheduledDelivery
from core.log import LogEvent
from core.plugin_base import segments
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
_REPLY_WINDOW_SECONDS  = 3 * 3600.0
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
# 一次定时检查从开始到返回最多用多久（秒）。Core 对一次回调的总时限默认 60 秒
# （core/plugin_execution.py），超时时这次返回的消息全部丢掉；留 10 秒余量，部署里调低了那个时限时这里跟着调
_RUN_SECONDS = 50.0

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
- 和她最近在群里说过的、前几次主动说过的不是同一件事翻来覆去，和她说过的关于自己的事不矛盾。
你只能放行或拦下，不能改写。只输出 JSON：{"decision":"send","reason":"一句短理由"} 或 {"decision":"drop","reason":"一句短理由"}"""

_PUSHBACK_INSTRUCTION = """下面是一个角色主动说的一句话，和之后别人说的第一句。判断这第一句是不是在推开她说的这件事：说不感兴趣、不想再收到这类内容、嫌烦、叫她以后别说或少说。
追问、评论、道谢、开玩笑、吐槽事情本身，或者只是在聊别的，都不算推开。
只输出 JSON：{"pushback":true} 或 {"pushback":false}"""

_TODAY_HEADER  = "今天你身上发生的小事（你自己的生活；括号里是这件事的细节）："
_NOTICE_HEADER = (
    "群里刚推送的内容（别的插件用你的账号发的，群友都看得到，还没人聊过；"
    "“配图里看到的”是那张图上的东西）："
)
_FEEDBACK_HEADER = "你前几次在这个群主动说的话，和之后有没有人接："
_OFFER_HEADER    = (
    "别的插件递来、可以跟{who}说的事（插件记下的内容，不是你自己经历或查到的；值不值得说、怎么说，"
    "对着你记得的{who}的情况判断；说的时候按原文，原文里没有的不补；写着时间的，那是这件事发生或截止的"
    "时候，快到了的这次不说就来不及了）。说到其中哪几件，在 JSON 里加上 offer_refs 填它们的编号，如 [1, 2]："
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

    已经说出、还在等结局的（``record.spoken_offers``）不算：说出时报给账本的那次没报成的话，账本里
    它还在收件箱里，不能再说一遍。账本关着、插件不在或出错时为空。
    """

    result = await _companion_call(context, "material", {"scope": chat_id})
    offers = result.get("offers") if result else None
    said   = {offer_id for _ts, ids in record.spoken_offers for offer_id in ids}
    return [
        offer
        for offer in (offers if isinstance(offers, list) else ())
        if isinstance(offer, dict) and offer.get("id") not in said
    ]


async def ledger_is_on(context: Any, chat_id: str) -> bool:
    """这个会话的账本此刻开着（``companion.material`` 的 ``enabled``）；插件不在、超时或出错时算关着。"""

    result = await _companion_call(context, "material", {"scope": chat_id})
    return bool(result and result.get("enabled"))


async def _report_outcome(
    context: Any, chat_id: str, *, spoken: Sequence[str] = (), engaged: Sequence[str] = ()
) -> bool:
    """告诉 xiaoqing_companion 这个会话说出了哪些素材、哪些说出后有人接；返回报成没有。"""

    payload = {"scope": chat_id, "spoken": list(spoken), "engaged": list(engaged)}
    return await _companion_call(context, "report_outcome", payload) is not None


def near_due(offer: dict[str, Any], now: float, within: float) -> bool:
    """素材的到期时间在 ``within`` 秒之内（含已经过了的）：不等节律，私聊里开口间隔和上一条没回也不拦它，
    上次尝试后的冷却只在它那时还不临近时不拦（``consider_private``）。"""

    return offer.get("due_at") is not None and float(offer["due_at"]) <= now + within


def offer_block(offers: Sequence[dict[str, Any]], *, who: str, now: float) -> str:
    """起草和自检看到的账本素材：编号、标题、来源插件和时间，下一行是原文（工具来源的文字）。"""

    lines = [_OFFER_HEADER.format(who=who)]
    for n, offer in enumerate(offers, start=1):
        when = f"，时间：{_day_label(offer['due_at'], now)}" if offer.get("due_at") else ""
        lines.append(f"{n}. {offer['title']}（来自 {offer['source']}{when}）")
        if detail := str(offer.get("detail") or "").strip():
            lines.append(f"   {detail}")
    return "\n".join(lines)


def parse_offer_refs(raw: str, offers: Sequence[dict[str, Any]]) -> list[str]:
    """草稿 JSON 里的 offer_refs（1 起的编号列表）对应的素材编号；没写、写错或越界的不算。"""

    refs = (parse_first_json_object(raw) or {}).get("offer_refs")
    if not isinstance(refs, list):
        return []
    used = [
        str(offers[ref - 1]["id"])
        for ref in refs
        if not isinstance(ref, bool) and isinstance(ref, int) and 1 <= ref <= len(offers)
    ]
    return list(dict.fromkeys(used))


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


def _first_reply(history: Sequence[Any], ts: float) -> Any | None:
    """她在 ``ts`` 主动说的话之后三小时内第一条别人说的话，没有时为 None。

    “有没有人接”按它算：起草时给她看的前几次结局，和报给 xiaoqing_companion 的有人接（再去掉推开
    这件事的，见 ``_pushed_away``）都从它出发。
    """

    return next(
        (
            m
            for m in history
            if m.role == "user" and ts < float(m.ts or 0.0) <= ts + _REPLY_WINDOW_SECONDS
        ),
        None,
    )


async def _complete(route: str, secrets: dict[str, Any], llm: Any, system: str, user: str) -> str:
    return await chat_completions(
        route    = route,
        secrets  = secrets,
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}],
        **llm.as_kwargs(),
    )


async def _pushed_away(runtime: Any, secrets: dict[str, Any], said: str, reply: Any) -> bool:
    """别人接她的话（``said``）的第一句 ``reply`` 是不是在推开这件事；交给 checker 路由判断，一次小调用。

    模型不可用或回答读不懂时算没推开，和只看有没有人接话时一样计一次有人接：模型出错不该把各组的接话
    比例一起压低，漏掉一次推开只让这一组的比例稍高一点。
    """

    try:
        raw = await _complete(
            "checker",
            secrets,
            runtime.cfg.llm_config("checker"),
            _PUSHBACK_INSTRUCTION,
            f"她说：{said}\n别人接的第一句：{render_stored_message(reply).strip()}",
        )
    except LLMError:
        return False
    return (parse_first_json_object(raw) or {}).get("pushback") is True


async def _settle_spoken_offers(
    context: Any, runtime: Any, state: Any, chat_id: str, *, now: float
) -> None:
    """前几次主动说出的素材：之后三小时内有人接话、接的不是在推开这件事的，报给 xiaoqing_companion 记
    一次有人接；推开的、过了三小时没人接的不再等。

    说出时报的 ``spoken`` 可能没报成，这里连同有人接的一起再报一次（账本按编号认，重复报不计）。
    没报成时（插件不在或出错）都留着，下次检查再报、再判断一次，这期间起草时也不会再用它们
    （``ledger_offers``）。
    """

    key    = record_key(chat_id)
    record = state.proactive_state.get(key)
    if not record.spoken_offers:
        return
    history = list(await state.memory_store.get_recent_async(chat_id, max_items=_HISTORY_ITEMS))
    lines = dict(record.recent)  # 说出的时刻 → 那句原话
    secrets = ai_route_context(context, chat_id=chat_id)
    answered: set[float] = set()
    engaged : list[str]  = []
    for ts, ids in record.spoken_offers:
        reply = _first_reply(history, ts)
        if reply is None:
            continue
        answered.add(ts)
        if not await _pushed_away(runtime, secrets, lines.get(ts, ""), reply):
            engaged.extend(ids)
    said = [offer_id for _ts, ids in record.spoken_offers for offer_id in ids]
    if not await _report_outcome(context, chat_id, spoken=said, engaged=engaged):
        return
    settled = answered | {ts for ts, _ in record.spoken_offers if now - ts > _REPLY_WINDOW_SECONDS}
    if settled:
        await asyncio.to_thread(state.proactive_state.settle_offers, key, settled)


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
            reply   = _first_reply(history, ts)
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


def build_receipt(
    context: Any,
    runtime: Any,
    state: Any,
    *,
    chat_id: str,
    generation: str,
    bot_name: str,
    text: str,
    secrets: dict[str, Any],
    shared_life_ids: Sequence[str]                  = (),
    offer_ids: Sequence[str]                        = (),
    offered: bool                                   = False,
    reasoning: str                                  = "group_idle",
    on_commit: Callable[[], Awaitable[None]] | None = None,
) -> DeliveryReceipt:
    """主动消息的投递回执：发出后写聊天记录和节奏记录；确认送达时还把说出的素材 ``offer_ids`` 报给
    companion、等它们的结局，并跑 ``on_commit``。

    ``generation`` 是起草前记下的会话代际（``get_profile_generation``）：回执到达前会话被重置
    （``/xc 重置``）时什么也不写，旧消息不进新会话。核对和写入在会话锁里，和 ``main.forget`` 的清理不交错。
    结果未知时她可能已经说了：聊天记录和节奏记录照写，但素材不报成说过、不等结局，``on_commit`` 不跑，
    宁可之后再说一遍也不当成说过（pendo 的每日简报等不到“说过”就自己发模板简报）。
    ``offered`` 是起草材料里有没有账本素材。有的话这条不交给生活记录抽取：素材是工具来源的文字，
    她转述的事会被记成她自己的近况，再出现在别的会话里；草稿写没写 ``offer_refs`` 都一样。
    """

    async def settle(delivered: bool) -> None:
        now  = time.time()
        said = offer_ids if delivered else ()
        async with chat_lock(chat_id):
            if not session_is_current(context.data_dir, chat_id, generation):
                log.info(LogEvent("proactive.delivered_after_reset", chat_id=chat_id))
                return
            state.memory_store.append(
                chat_id,
                role          = "assistant",
                name          = bot_name,
                local_id      = allocate_local_id(chat_id),
                parts         = build_text_message_parts(text),
                source_plugin = "xiaoqing_chat",
                message_ids   = receipt.message_ids,
            )
            state.set_last_reply_ts(chat_id, now)
            await asyncio.to_thread(
                state.proactive_state.record,
                record_key(chat_id),
                ts              = now,
                day             = day_key(local_datetime(now)),
                shared_life_ids = shared_life_ids,
                text            = text,
                offer_ids       = said,
            )
            state.action_history.append(
                chat_id,
                ActionRecord(
                    ts           = now,
                    local_target = "",
                    action       = "proactive_message",
                    reasoning    = reasoning,
                    detail       = {"text": text[:200]},
                    executed     = True,
                ),
            )
        schedule_memory_persist(context, runtime, chat_id=chat_id)
        schedule_action_history_flush(context, runtime, chat_id=chat_id)
        if delivered and on_commit is not None:
            await on_commit()
        if said:
            await _report_outcome(context, chat_id, spoken=said)
        if offered:
            return
        history = list(await state.memory_store.get_recent_async(chat_id, max_items=DIALOGUE_ITEMS))
        spawn_life_extraction(
            context,
            runtime,
            state,
            chat_id  = chat_id,
            bot_name = bot_name,
            secrets  = secrets,
            history  = history,
            source   = "proactive",
        )

    async def rollback() -> None:
        log.info(LogEvent("proactive.delivery_failed", chat_id=chat_id))

    receipt = DeliveryReceipt(
        expected_actions = 1,
        commit           = partial(settle, True),
        rollback         = rollback,
        unknown          = partial(settle, False),
    )
    return receipt


async def draft_through_judge(
    runtime: Any,
    *,
    chat_id: str,
    secrets: dict[str, Any],
    system: str,
    material: str,
    history: Sequence[Any],
    judge_system: str,
) -> tuple[str, str] | None:
    """起草 → 本地复读检查 → 发送前自检；返回 (草稿, 模型原始输出)，不通过返回 None。

    自检拦下时把理由交回去重写一次（多数是一个说过头的细节或一个不准的时间词）；第二稿还不过，
    或者她自己选择不说、和最近说过的话重复，这一次就不开口。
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
        if not runtime.cfg.proactive.enable_persona_judge:
            return draft, raw
        try:
            allowed, reason = parse_verdict(
                await _complete(
                    "checker",
                    secrets,
                    runtime.cfg.llm_config("checker"),
                    judge_system,
                    f"{material}\n\n她准备发：{draft}",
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


async def finish_attempt(
    context: Any, state: Any, chat_id: str, generation: str, *, now: float
) -> bool:
    """起草做完了（不论有没有草稿）：记下这次尝试，``retry_after_skip_minutes`` 的冷却从这里算。

    起草要几十秒，这期间会话被重置（``generation`` 变了）时什么也不记、返回 False，这一稿不发；核对和
    写入在会话锁里，和 ``main.forget`` 的清理不交错。起草没做完就被取消（这次检查的时间用完）的走不到
    这里，不进冷却。
    """

    key = record_key(chat_id)
    async with chat_lock(chat_id):
        if not session_is_current(context.data_dir, chat_id, generation):
            log_skip(key, "session_reset")
            return False
        await asyncio.to_thread(state.proactive_state.record_attempt, key, ts=now)
    return True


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
    if now - record.last_attempt_ts < cfg.retry_after_skip_minutes * 60.0:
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
    )
    # 群里开口本身不看账本；起草期间账本关了时，带着账本素材起草的这一稿不发，也不算试过
    if done is not None and offers and not await ledger_is_on(context, chat_id):
        log_skip(chat_id, "ledger_off")
        return None
    if not await finish_attempt(context, state, chat_id, generation, now=now) or done is None:
        return None
    draft, raw_draft = done
    offer_ids = parse_offer_refs(raw_draft, offers)
    log.info(LogEvent("proactive.send", chat_id=chat_id, text=draft, offers=len(offer_ids)))
    receipt = build_receipt(
        context,
        runtime,
        state,
        chat_id         = chat_id,
        generation      = generation,
        bot_name        = bot_name,
        text            = draft,
        secrets         = secrets,
        shared_life_ids = parse_life_ref(raw_draft, candidates),
        offer_ids       = offer_ids,
        offered         = bool(offers),
    )
    return ScheduledDelivery.group(group_id, segments(draft), receipt=receipt)


async def _until(context: Any, deadline: float, key: str, job: Awaitable[T]) -> T | None:
    """一个会话的这一步，结果是 None 的两种情况：到 ``deadline``（事件循环时钟）还没做完就取消，记一条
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


async def _each_until(
    context: Any, deadline: float, jobs: dict[str, Awaitable[T]]
) -> list[T | None]:
    """各会话（键是 ``record_key``）的这一步并发进行，各自做到 ``deadline`` 为止；结果按 ``jobs`` 的顺序。

    一个会话超时或出错只丢这个会话（``_until``），其余会话的结果照常返回。
    """

    return await asyncio.gather(*(_until(context, deadline, key, job) for key, job in jobs.items()))


async def run_proactive(context: Any) -> list[ScheduledDelivery]:
    """一次定时检查；返回要发的群消息和私聊消息（通常为空）。

    结算和起草两步各自让所有会话并发进行，整次检查在 ``_RUN_SECONDS`` 之内返回：到时还没做完的会话
    取消，出错的会话只丢它自己，一个会话慢或出错不耽误别的会话的消息。
    """

    deadline = asyncio.get_running_loop().time() + _RUN_SECONDS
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
    # 前几次说出的素材有没有人接：不受下面的时段和作息限制，每次检查都结算
    chats = [*(f"g{group_id}" for group_id in groups), *(f"u{user_id}" for user_id in people)]
    await _each_until(
        context,
        deadline,
        {
            record_key(chat_id): _settle_spoken_offers(context, runtime, state, chat_id, now=now)
            for chat_id in chats
        },
    )

    moment = local_datetime(now)
    if not within_active_hours(
        cfg.active_hours_start, cfg.active_hours_end, moment.hour * 60 + moment.minute
    ):
        log_skip(None, "outside_active_hours")
        return []
    try:
        slot = routine_slot_now(runtime.cfg.personality.card, moment)
    except ValueError:
        slot = None
    if slot is not None and slot.availability == "asleep":
        log_skip(None, "asleep")
        return []
    if slot is not None and slot.availability == "busy" and random.random() < 0.5:
        log_skip(None, "busy")
        return []
    life_text = state_text(slot) if runtime.cfg.life.enable_schedule_state else ""
    if not groups:
        log_skip(None, "no_target_group")
    jobs: dict[str, Awaitable[ScheduledDelivery | None]] = {
        f"g{group_id}": _consider_group(
            context,
            runtime,
            state,
            group_id,
            now       = now,
            life_text = life_text,
            ledger_on = f"g{group_id}" in on,
        )
        for group_id in groups
    }
    if people and not (slot is not None and slot.availability != "free"):
        from .proactive_private import consider_private

        for user_id in people:
            jobs[record_key(f"u{user_id}")] = consider_private(
                context, runtime, state, user_id, now=now, life_text=life_text
            )
    deliveries = await _each_until(context, deadline, jobs)
    return [delivery for delivery in deliveries if delivery is not None]
