"""主动联系：按会话和最近聊天选择素材，起草一次；Core 发送前确认条件，随后按实际回执结算。"""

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
from typing import Any

from core.sdk.address import (
    channel_context,
    current_scope,
    format_owner_id,
    format_scope,
    is_group_scope,
    is_private_scope,
    parse_scope,
    peer_text,
)
from core.sdk.ai import AIError
from core.sdk.delivery import ScheduledDelivery
from core.sdk.interfaces import DeliveryTarget
from core.sdk.persona import DAY_MINUTES, SCOPE_CHAT, day_key, parse_clock
from core.sdk.plugin_base import segments
from core.sdk.public_errors import log_public_error
from core.shared.lifecycle import to_thread_owned
from core.shared.log import LogEvent

from ..chat_runtime import (
    ai_route_context,
    chat_lock,
    companion_call,
    configured_bot_name,
    load_runtime,
)
from ..llm.gateway import chat_completions, parse_first_json_object
from ..llm.prompt_builder import MEDIA_FIT_RULE, build_dialogue_prompt
from ..media.marker_resolver import (
    OfferedMedia,
    media_candidates_block,
    offered_media,
    resolve_marker,
    strip_markers,
)
from ..media.models import SUPPORTED_IMAGE_SUFFIXES
from ..memory import client as memory_client
from ..memory.memory import is_conversation_reply, is_own_reply
from ..message_parts import build_text_message_parts
from ..post_reply_tasks import spawn_life_extraction
from ..reply_media import mark_reply_media_used, sync_message_parts_to_registry
from ..reply_payload import media_segment
from ..runtime_state import allocate_local_id, bound_state
from ..store_base import get_profile_generation, session_is_current
from .daily_life import pursuits_block, today_block
from .online import fetch_share_candidates
from .proactive_state import RHYTHM_DAYS, RHYTHM_HOURS, ProactiveRecord
from .push_log import look_at_images
from .schedule import describe_now, local_datetime, state_text
from .self_timeline import self_timeline_block

log = logging.getLogger(__name__)

_NOTICE_WINDOW_SECONDS = 6 * 3600.0
_NOTICE_CHARS          = 1200
_MAX_NOTICES           = 3
_HISTORY_ITEMS         = 60
DIALOGUE_ITEMS         = 12
_GROUP_DIALOGUE_ITEMS  = 40
_GROUP_DIALOGUE_CHARS  = 3000
_MAX_TEXT_CHARS        = 300
_MARKER_RE             = re.compile(r"\[[^\]]{0,40}\]")
# xiaoqing_companion 的一次服务调用最多等多久（秒），超时按没有素材、没报成处理
_COMPANION_TIMEOUT = 2.0
# 一条主动消息里至多并进几件账本素材（起草时只给排在最前的这几件）；原文的长度由账本限制
MAX_OFFERS_PER_MESSAGE = 3
# 节律表的格数（星期 × 小时）。别人在这个会话里发的消息记满这么多条（平均每格一条），才给得出
# 通常有人说话的钟点
_RHYTHM_CELLS = RHYTHM_DAYS * RHYTHM_HOURS
# 一次定时检查最多用掉 Core 给这次回调剩下的时间的多少：默认时限 60 秒时是 50 秒。余下的留给取消没做完
# 的会话、收拢结果和返回；超过 Core 的时限，这次交出的消息全部丢掉
_RUN_SHARE = 5 / 6
# Core 对聊天插件不限时（执行时限设为 0）时，一次检查最多用多久（秒）：一个会话起草通常用不了
# 这么久，再长就是卡住了；也短于 5 分钟一次的检查间隔
_UNLIMITED_RUN_SECONDS = 240.0
# 群里要安静多久才开口：每天每个群每一次在 ``min_group_idle_minutes`` 的这个倍数范围里抽一个
_IDLE_DRIFT = (0.7, 1.5)
# 活跃时段的起点每天每个会话比 ``active_hours_start`` 晚几分钟，在这些数里抽一个（5 分钟一次的检查间隔的整数倍）
_START_DRIFT = range(0, 31, 5)
# Core 按名字到入口模块（main.py）里找的发前确认和结算（见 ``ScheduledDelivery``）
_CONFIRM_ENTRY = "confirm_delivery"
_SETTLE_ENTRY  = "settle_delivery"

# 这一次摆了可发素材时接在起草说明后面，群聊和私聊共用；后面跟素材清单。
_MEME_RULE = (
    "手边有几份可发的素材，列在下面。"
    + MEDIA_FIT_RULE
    + '要配就在上面的 JSON 里加一项 "meme":"名字"，名字照抄候选；'
    "说到附带图片的事时那张图会一起发出，不用再配。"
)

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
只输出一个 JSON 对象：{"decision":"send","text":"要发的话","life_ref":说的是上网看到的事里的第几件（不是就省略）,"offer_refs":[说到的插件递来的事的编号]（没说到就省略）} 或 {"decision":"skip","reason":"一句话原因"}"""

_TODAY_HEADER    = "今天你身上发生的小事（你自己的生活；括号里是这件事的细节）："
_PURSUITS_HEADER = "你手头挂着的事（断断续续在做、在拖的，各自现在的进展）："
_NOTICE_HEADER   = (
    "群里刚推送的内容（别的插件用你的账号发的，群友都看得到，还没人聊过；"
    "“配图里看到的”是那张图上的东西）："
)
_OFFER_HEADER = (
    "别的插件递来、可以跟{who}说的事（插件记下的内容，不是你自己经历或查到的；值不值得说、怎么说，"
    "对着你记得的{who}的情况判断；写着时间的，那是这件事发生或截止的时候，快到了的这次不说就来不及了；"
    "标着附带图片的，说到它时那张图随这条消息一起发出）："
)


def start_drift(day: str, chat_id: str) -> int:
    """这个会话这一天的活跃起点比 ``active_hours_start`` 晚几分钟：同一天同一个会话是同一个数，换一天、换个
    会话就不一样，每天的第一条不会都卡在同一个钟点。"""

    return random.Random(f"{day} {chat_id} start").choice(_START_DRIFT)


def within_active_hours(cfg: Any, chat_id: str, moment: datetime) -> bool:
    """此刻在不在这个会话今天的活跃时段里（起点带着当天的浮动）；起止相同是全天。"""

    low, high = parse_clock(cfg.active_hours_start), parse_clock(cfg.active_hours_end)
    if low == high:
        return True
    low += start_drift(day_key(moment), chat_id)
    minute = moment.hour * 60 + moment.minute
    return (minute - low) % DAY_MINUTES < (high - low) % DAY_MINUTES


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

    spoke_at = max((m.ts for m in history if is_own_reply(m)), default=0.0)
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
    cleaned = _MARKER_RE.sub("", strip_markers(text)).strip().strip("“”\"'")
    return cleaned[:_MAX_TEXT_CHARS].strip()


def parse_draft(data: dict[str, Any]) -> str:
    if str(data.get("decision") or "").lower() != "send":
        return ""
    value = data.get("text")
    return clean_text(value) if isinstance(value, str) else ""


_SHARE_HEADER       = "你这两天上网看到的、查明白的事（都是真实记录，引号里是原话）："
_SHARE_HEADER_GROUP = (
    "你这两天上网看到的、查明白的事（都是真实记录，引号里是原话；"
    "写着“听群里在聊…才去搜的”是这个群聊到、你后来去看的）："
)


def share_block(lines: Sequence[str], *, group: bool = False) -> str:
    header = _SHARE_HEADER_GROUP if group else _SHARE_HEADER
    return "\n".join([header, *(f"{n}. {line}" for n, line in enumerate(lines, start=1))])


def parse_life_ref(data: dict[str, Any], candidates: Sequence[dict[str, Any]]) -> list[str]:
    """草稿 JSON 里的 life_ref（1 起的编号）对应的经历 ID；没写或越界就是空。"""

    ref = data.get("life_ref")
    if isinstance(ref, bool) or not isinstance(ref, int) or not 1 <= ref <= len(candidates):
        return []
    return [str(candidates[ref - 1]["episode_id"])]


def _day_label(ts: float, now: float) -> str:
    at, today = local_datetime(ts), local_datetime(now)
    gap = (today.date() - at.date()).days
    day = {0: "今天", 1: "昨天", 2: "前天"}.get(gap, f"{at.month}月{at.day}日")
    return f"{day} {at:%H:%M}"


async def ledger_offers(
    context: Any, chat_id: str, record: ProactiveRecord
) -> list[dict[str, Any]]:
    """取当前会话的账本素材；已送达、等待补报的编号不能再次用于起草。"""

    result = await companion_call(
        context, "material", {"scope": chat_id}, timeout=_COMPANION_TIMEOUT
    )
    offers = result.get("offers") if result else None
    said   = set(record.pending_spoken)
    return [
        offer
        for offer in (offers if isinstance(offers, list) else ())
        if isinstance(offer, dict) and offer.get("id") not in said
    ]


async def ledger_context(context: Any, chat_id: str) -> tuple[bool, str]:
    """这个会话此刻的跨插件状态快照（来自 xiaoqing_companion 的 ``companion.context``）：(对方此刻忙不忙
    （``busy_now``：正在日程里或日程快开始了）, 交给起草的一段，例如今日日程负荷与近 30 天主动话题反馈)。
    账本关着、插件不在、超时或出错时是 (False, "")：按不忙处理。"""

    result = (
        await companion_call(context, "context", {"scope": chat_id}, timeout=_COMPANION_TIMEOUT)
        or {}
    )
    summary = str(result.get("summary") or "").strip()
    block   = (
        f"你从其他插件了解到的对方此刻状态（列出的日程设了提醒的，到点插件会自己通知他）：\n{summary}"
        if summary
        else ""
    )
    return result.get("busy_now") is True, block


async def _report_outcome(
    context: Any,
    chat_id: str,
    *,
    spoken: Sequence[str]   = (),
    released: Sequence[str] = (),
    engaged: Sequence[str]  = (),
    declined: Sequence[str] = (),
    token: str              = "",
) -> bool:
    """报告实际送达或释放带标识的认领，失败时保留待补报状态。"""

    payload: dict[str, Any] = {
        "scope"   : chat_id,
        "spoken"  : list(spoken),
        "released": list(released),
        "engaged" : list(engaged),
        "declined": list(declined),
        "token"   : token,
    }
    outcome = await companion_call(context, "report_outcome", payload, timeout=_COMPANION_TIMEOUT)
    return outcome is not None


async def report_reactions(context: Any, state: Any, chat_id: str) -> None:
    recent   = state.proactive_state.get(chat_id).recent_offers
    engaged  = [row[0] for row in recent if row[3] == "engaged"]
    declined = [row[0] for row in recent if row[3] == "declined"]
    ids      = [*engaged, *declined]
    if ids and await _report_outcome(
        context, chat_id, spoken=ids, engaged=engaged, declined=declined
    ):
        await to_thread_owned(state.proactive_state.acknowledge_reactions, chat_id, ids)


def near_due(offer: dict[str, Any], now: float, within: float) -> bool:
    """素材的到期时间在 ``within`` 秒之内（含已经过了的）：不等节律，私聊里开口间隔、上一条没回和对方此刻
    忙也不拦它，上次尝试后的冷却只在它那时还不临近时不拦（``consider_private``）。"""

    return offer.get("due_at") is not None and float(offer["due_at"]) <= now + within


def offer_image(offer: Mapping[str, Any]) -> str:
    """账本素材附带的本地图片（``media.path``）合法且还在时是它的路径；没有附图、不是常见图片后缀或
    文件已经不在时为空。"""

    media = offer.get("media")
    path  = str(media.get("path") or "") if isinstance(media, Mapping) else ""
    if not path:
        return ""
    candidate = Path(path)
    return (
        path if candidate.suffix.lower() in SUPPORTED_IMAGE_SUFFIXES and candidate.is_file() else ""
    )


def offer_block(offers: Sequence[dict[str, Any]], *, who: str, now: float) -> str:
    """单次起草使用的账本素材：编号、标题、来源插件、时间和还在的附图说明，下一行是原文（工具来源的文字）。"""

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


def parse_offer_refs(
    data: dict[str, Any], offers: Sequence[dict[str, Any]]
) -> list[dict[str, Any]]:
    """草稿 JSON 里的 offer_refs（1 起的编号列表）指到的素材，按先后去重；没写、写错或越界的不算。"""

    refs = data.get("offer_refs")
    if not isinstance(refs, list):
        return []
    used = {
        str(offers[ref - 1]["id"]): offers[ref - 1]
        for ref in refs
        if not isinstance(ref, bool) and isinstance(ref, int) and 1 <= ref <= len(offers)
    }
    return list(used.values())


def message_media(
    context: Any, data: dict[str, Any], used: Sequence[dict[str, Any]], media: OfferedMedia
) -> dict[str, Any]:
    """随这条主动消息发的一份媒体（消息 part）：草稿说到的素材（``used``）里第一张还在的附图；没有时是草稿在
    ``meme`` 里点名的那份可发素材（``media``）；都没有、或名字对不上时为空，只发文字。"""

    for offer in used:
        if path := offer_image(offer):
            caption = str(offer["media"].get("caption") or "").strip()
            return {"kind": "image", "file_path": path, "description": caption}
    name = data.get("meme")
    part = resolve_marker(context, "emoji", name, media) if isinstance(name, str) else None
    return part or {}


def usual_hours(rhythm: Sequence[Sequence[int]]) -> list[int]:
    """一天里通常有人说话的几个小时（不分星期几）；记下的还不够时为空。"""

    total = sum(sum(row) for row in rhythm)
    if total < _RHYTHM_CELLS:
        return []
    return [
        hour
        for hour in range(RHYTHM_HOURS)
        if sum(row[hour] for row in rhythm) * RHYTHM_HOURS >= total
    ]


def own_life_blocks(runtime: Any, state: Any, now: float) -> list[str]:
    """她自己今天已经发生的小事和手头的事（没有的不列），群聊和私聊起草共用。"""

    moment = local_datetime(now)
    blocks = [
        today_block(state.daily_life.get(day_key(moment)), moment, header=_TODAY_HEADER)
        if runtime.cfg.life.enable_daily_life
        else "",
        pursuits_block(
            state.daily_life.pursuits(runtime.cfg.personality.card.pursuits, moment),
            header=_PURSUITS_HEADER,
        ),
    ]
    return [block for block in blocks if block]


def idle_needed(base_minutes: float, day: str, chat_id: str, spoken: int) -> float:
    """这个群今天第 ``spoken + 1`` 次开口前要安静多少分钟：在配置的基准上下浮动，同一天同一个群同一次
    算出来是同一个数。"""

    return base_minutes * random.Random(f"{day} {chat_id} {spoken}").uniform(*_IDLE_DRIFT)


def _materials(*, now: float, idle_minutes: int, sections: Sequence[str], dialogue: str) -> str:
    """单次起草使用的全部材料：此刻、她手里的各段东西（空的略过）、最近的群聊。"""

    head = f"现在：{describe_now(now)}，群里已经安静了约{idle_minutes}分钟。"
    tail = "最近的群聊：\n" + (dialogue or "（无）")
    return "\n\n".join([head, *(section for section in sections if section), tail])


# ───────────────────────────── 交出去的消息 ─────────────────────────────


@dataclass(frozen=True)
class Outgoing:
    """传给 Core 的确认与结算数据；重试结算时仍能识别来源会话。"""

    chat_id        : str  # 会话 ID：群聊范围 / 私聊范围
    generation     : str  # 起草前记下的会话代际（get_profile_generation）
    drafted_at     : float  # 这次检查开始的时刻（秒）
    text           : str
    shared_life_ids: tuple[str, ...] = ()
    # 草稿引用的账本素材（编号、标题）。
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
    # 随文字一起发的媒体（message_media），带着画面描述和情绪；为空时只发文字
    media: dict[str, Any] = field(default_factory=dict)
    # 起草时从统一记忆取用的笔记：送达后记一次使用
    recalled_notes: tuple[str, ...] = ()
    # 这条消息自己的编号：占预算的确认时按它记下正要发，结算时按它放开
    key      : str = field(default_factory=lambda: uuid.uuid4().hex)
    recipient: str = ""


def route_is_current(chat_id: str, route: str) -> bool:
    if not route or route == chat_id:
        return True
    return parse_scope(route).kind == "private" and current_scope(route) == chat_id


def outgoing_delivery(out: Outgoing, message: Sequence[dict[str, Any]]) -> ScheduledDelivery:
    """把 ``out`` 交给 Core，发往它的会话：``message`` 后面接上 ``out.media`` 这份媒体（有的话），交给传输
    之前由 ``confirm_delivery`` 确认，结果出来后由 ``settle_delivery`` 结算。"""

    address = parse_scope(out.recipient or out.chat_id)
    owner   = parse_scope(out.chat_id)
    picture = media_segment(out.media) if out.media else None
    return ScheduledDelivery(
        DeliveryTarget(address.kind, address.target_id, address.channel_id),
        (*message, *([picture] if picture else [])),
        confirm     = _CONFIRM_ENTRY,
        settle      = _SETTLE_ENTRY,
        payload     = asdict(out),
        reply_owner = format_owner_id(owner.channel_id, owner.target_id)
        if out.recipient and owner.kind == "private"
        else "",
    )


async def _release(context: Any, chat_id: str, claimed: Sequence[str], token: str) -> bool:
    """放开这条消息认领了却没说成的素材，回到账本的收件箱（没有时不调用）；``token`` 是认领时账本给的。"""

    return not claimed or await _report_outcome(context, chat_id, released=claimed, token=token)


async def confirm_delivery(
    payload: Mapping[str, Any], context: Any, *, waiting_for: Callable[..., Awaitable[bool]]
) -> dict[str, Any] | bool:
    """向所属账本认领素材，核对当前开关、会话代际、安静窗口和可用配额。"""
    out             = Outgoing(**payload)
    state           = bound_state(context)
    ids             = [offer_id for offer_id, _title in out.offers]
    switch_revision = state.proactive_state.switch_revision(out.chat_id)
    group_contact   = is_group_scope(out.chat_id) and not out.watch_request
    if out.quiet or group_contact:
        await state.memory_store.get_async(out.chat_id)  # 读进缓存，核对时不用再等磁盘
    claim = (
        await companion_call(
            context,
            "claim",
            {"scope": out.chat_id, "ids": ids, "token": out.key},
            timeout=_COMPANION_TIMEOUT,
        )
        if out.ledger
        else None
    )
    waiting = (
        await waiting_for(context, out.watch_request, out.chat_id, out.recipient)
        if out.watch_request
        else True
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
    elif not out.watch_request and not within_active_hours(
        cfg.proactive, out.chat_id, local_datetime(now)
    ):
        reason = "outside_active_hours"
    elif group_contact and out.chat_id not in _target_groups(context, cfg.proactive.group_ids):
        reason = "group_removed"
    elif not route_is_current(out.chat_id, out.recipient):
        reason = "recipient_unlinked"
    elif not session_is_current(context.data_dir, out.chat_id, out.generation):
        reason = "session_reset"
    elif (out.quiet or group_contact) and any(
        m.role == "user" and m.ts > out.drafted_at for m in state.memory_store.get(out.chat_id)
    ):
        reason = "chat_active"
    elif out.ledger and (
        not (claim and claim.get("enabled"))
        or switch_revision != state.proactive_state.switch_revision(out.chat_id)
    ):
        reason = "ledger_off"
    elif set(ids) - set(claimed):
        reason = "offer_taken"
    elif not waiting:
        reason = "watch_answered"
    elif (out.budget or group_contact) and not state.proactive_state.reserve(
        out.chat_id,
        out.key,
        now   = now,
        day   = day_key(local_datetime(now)),
        limit = cfg.proactive.max_per_group_per_day
        if group_contact
        else cfg.proactive.private_daily_budget,
        cooldown=cfg.proactive.min_interval_hours * 3600 if group_contact else None,
    ):
        reason = "quota"
    else:
        return {"claimed": claimed, "token": token}
    log_skip(out.chat_id, reason)
    await _release(context, out.chat_id, claimed, token)
    if reason == "offer_taken":
        await note_attempt(context, state, out.chat_id, out.generation, now=out.drafted_at)
    return False


async def _remember_said(
    context: Any,
    runtime: Any,
    state: Any,
    out: Outgoing,
    message_ids: Sequence[Any],
    *,
    delivered: bool,
) -> bool:
    """会话锁内校验代际并幂等记录已发消息、随它发出的媒体和这份媒体的使用次数、配额和素材编号。"""

    now = time.time()
    async with chat_lock(out.chat_id):
        if not session_is_current(context.data_dir, out.chat_id, out.generation):
            log.info(LogEvent("proactive.delivered_after_reset", chat_id=out.chat_id))
            return False
        history = state.memory_store.get(out.chat_id)
        if not any(m.delivery_key == out.key for m in history):
            parts = build_text_message_parts(out.text)
            if out.media:
                parts = sync_message_parts_to_registry(
                    state, (*parts, out.media), context=context, runtime=runtime
                )
                await to_thread_owned(mark_reply_media_used, context, parts)
            state.memory_store.append(
                out.chat_id,
                route         = out.recipient,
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
            out.chat_id,
            ts              = now,
            day             = day_key(local_datetime(now)),
            shared_life_ids = out.shared_life_ids,
            delivery_key    = out.key,
            offers          = out.offers if delivered else (),
            spoken_text     = out.text,
        )
    return True


async def settle_delivery(
    payload: Mapping[str, Any],
    delivered: bool | None,
    message_ids: Sequence[Any],
    ticket: Mapping[str, Any] | None,
    context: Any,
    *,
    report_watched: Callable[..., Awaitable[None]],
) -> None:
    """按传输结果写入历史、确认素材或释放认领；会话重置后保留新会话的边界。"""

    out     = Outgoing(**payload)
    state   = bound_state(context)
    runtime = load_runtime(context)
    if (
        delivered is False
        and out.watch_request
        and not route_is_current(out.chat_id, out.recipient)
    ):
        await report_watched(context, runtime, out.watch_request, out.chat_id, out.recipient)
    said = delivered is not False and await _remember_said(
        context, runtime, state, out, message_ids, delivered=bool(delivered)
    )
    state.proactive_state.release(out.chat_id, out.key)
    if not delivered:
        released = ticket["claimed"] if ticket else [offer_id for offer_id, _ in out.offers]
        if not await _release(
            context, out.chat_id, released, ticket["token"] if ticket else out.key
        ):
            raise RuntimeError("companion release pending")
    if delivered is False:
        log.info(LogEvent("proactive.delivery_failed", chat_id=out.chat_id))
    if not said:
        return
    bot_name = configured_bot_name(context)
    if delivered and out.watch_request:
        await report_watched(context, runtime, out.watch_request, out.chat_id, out.recipient)
    if delivered and out.offers:
        ids = [key for key, _ in out.offers]
        if await _report_outcome(context, out.chat_id, spoken=ids):
            await to_thread_owned(state.proactive_state.acknowledge_offers, out.chat_id, ids)
    if delivered and out.asked_loop:
        asked = {"loop": "asked", "asked_at": time.time()}
        await memory_client.push_lasting(
            context,
            state,
            out.chat_id,
            bot_name = bot_name,
            ops      = [{"op": "update", "id": out.asked_loop, "data": asked}],
        )
    if out.recalled_notes:
        await memory_client.push_pending(
            context,
            state,
            out.chat_id,
            bot_name = bot_name,
            ops      = [memory_client.use_op(out.recalled_notes)],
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


async def draft_message(
    runtime: Any,
    *,
    bot_name: str,
    chat_id: str,
    secrets: dict[str, Any],
    system: str,
    material: str,
    history: Sequence[Any],
) -> tuple[str, dict[str, Any]] | None:
    """只为本次会话起草一次，跳过空稿和最近说过的同一句话。"""
    card   = runtime.cfg.personality.card
    system = "\n\n".join(
        filter(None, (card.facts(bot_name), card.scoped(SCOPE_CHAT, bot_name), system))
    )
    try:
        raw = await chat_completions(
            route="chat",
            secrets=secrets,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": material}],
            **runtime.cfg.llm_config("chat").as_kwargs(),
        )
    except AIError:
        log_skip(chat_id, "draft_failed")
        return None
    data = parse_first_json_object(raw) or {}
    text = parse_draft(data)
    if not text or any(
        is_conversation_reply(m)
        and clean_text("".join(p["text"] for p in m.parts if p["kind"] == "text")) == text
        for m in history[-DIALOGUE_ITEMS:]
    ):
        log_skip(chat_id, "model_skip")
        return None
    return text, data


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
    """记录本次未发送，重置过的会话忽略旧草稿。"""

    async with chat_lock(chat_id):
        if not session_is_current(context.data_dir, chat_id, generation):
            log_skip(chat_id, "session_reset")
            return
        await asyncio.to_thread(state.proactive_state.record_attempt, chat_id, ts=now)


def _target_groups(context: Any, configured: Sequence[str]) -> list[str]:
    """这次可以主动开口的群的会话范围：Core 给的目标群，配置里列了群时再按它收窄。"""

    principal = getattr(context, "principal", None)
    if getattr(principal, "kind", None) == "scheduled_system":
        found = [
            (t.channel_id, t.target_id)
            for t in getattr(principal, "delivery_targets", ())
            if t.kind == "group"
        ]
    else:
        found = [(context.current_channel_id, group) for group in context.default_groups()]
    allowed = set(configured)
    return [
        format_scope(channel, "group", target)
        for channel, target in found
        if not allowed or format_owner_id(channel, target) in allowed
    ]


async def _consider_group(
    context: Any,
    runtime: Any,
    state: Any,
    chat_id: str,
    *,
    now: float,
    life_text: str,
    ledger_on: bool,
) -> ScheduledDelivery | None:
    """一个群这一次能不能开口、说什么；``ledger_on`` 是这个群的账本开没开（开着才有递来的素材）。"""

    cfg    = runtime.cfg.proactive
    moment = local_datetime(now)
    if not within_active_hours(cfg, chat_id, moment):
        log_skip(chat_id, "outside_active_hours")
        return None
    record = state.proactive_state.get(chat_id)
    today  = day_key(moment)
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
    history    = list(await state.memory_store.get_async(chat_id))
    if not history:
        log_skip(chat_id, "no_history")
        return None
    last = history[-1]
    idle = now - last.ts
    if idle < idle_needed(cfg.min_group_idle_minutes, today, chat_id, record.count_on(today)) * 60:
        log_skip(chat_id, "not_idle", idle_minutes=idle / 60)
        return None
    last_human = next((message.ts for message in reversed(history) if message.role == "user"), 0.0)
    # 活跃起点晚了几分钟，沉寂的期限也放宽几分钟：原本赶得上的早晨不会因为起点浮动变成来不及
    dormant = cfg.max_group_dormant_hours * 3600.0 + start_drift(today, chat_id) * 60.0
    if not last_human or now - last_human > dormant:
        log_skip(chat_id, "dormant")
        return None
    history = history[-_HISTORY_ITEMS:]
    if is_own_reply(last):
        # 最后一句是她自己说的，没人接；再开口就成了自言自语。
        log_skip(chat_id, "own_last_word")
        return None
    secrets = ai_route_context(context, chat_id=chat_id)
    if secrets.get("_ai") is None:
        log_skip(chat_id, "ai_unavailable")
        return None

    bot_name = configured_bot_name(context)
    life     = runtime.cfg.life
    recalled = await memory_client.recall(
        context,
        purpose    = "proactive",
        chat_id    = chat_id,
        history    = history,
        self_limit = life.self_timeline_max_injected,
    )
    # 这个群还记着的话题词交过去：对方据此标出哪些事是这个群聊到她才去搜的。
    candidates = await fetch_share_candidates(
        context, runtime, exclude_ids=record.shared_life_ids, topics=recalled.topics
    )
    notices = await push_notices(runtime, state, chat_id, history, now=now, secrets=secrets)
    offers   = await ledger_offers(context, chat_id, record) if ledger_on else []
    offers   = offers[:MAX_OFFERS_PER_MESSAGE]
    sections = [
        # 可以说的事
        share_block([c["line"] for c in candidates], group=True) if candidates else "",
        offer_block(offers, who="这个群", now=now) if offers else "",
        *own_life_blocks(runtime, state, now),
        _NOTICE_HEADER + "\n" + "\n".join(notices) if notices else "",
        # 说的时候要对得上的：此刻的作息、她自己说过的事、这个群的情况、前几次说过什么
        life_text,
        # 分享候选里已经有这几条经历的细节：自我页里只引用它们的行不再放。
        recalled.self_page(c["episode_id"] for c in candidates)
        if life.enable_self_timeline
        else "",
        self_timeline_block(recalled.self_entries, now=now) if life.enable_self_timeline else "",
        recalled.block("group"),
    ]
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
    return await draft_contact(
        context,
        runtime,
        state,
        chat_id,
        generation,
        now,
        history,
        candidates,
        offers,
        _DRAFT_INSTRUCTION,
        material,
        recalled_notes=recalled.note_ids,
    )


async def draft_contact(
    context: Any,
    runtime: Any,
    state: Any,
    chat_id: str,
    generation: str,
    now: float,
    history: Sequence[Any],
    candidates: Sequence[dict[str, Any]],
    offers: Sequence[dict[str, Any]],
    instruction: str,
    material: str,
    *,
    recalled_notes: Sequence[str],
    due_loop: str = "",
) -> ScheduledDelivery | None:
    secrets = ai_route_context(context, chat_id=chat_id)
    if secrets.get("_ai") is None:
        log_skip(chat_id, "ai_unavailable")
        return None
    media = await offered_media(context, runtime, state, chat_id=chat_id)
    if media:
        instruction = f"{instruction}\n\n{_MEME_RULE}\n\n{media_candidates_block(media)}"
    done = await draft_message(
        runtime,
        bot_name = configured_bot_name(context),
        chat_id  = chat_id,
        secrets  = secrets,
        system   = instruction,
        material = material,
        history  = history,
    )
    if done is None:
        await note_attempt(context, state, chat_id, generation, now=now)
        return None
    draft, draft_data = done
    used = parse_offer_refs(draft_data, offers)
    log.info(LogEvent("proactive.send", chat_id=chat_id, text=draft, offers=len(used)))
    private = is_private_scope(chat_id)
    out     = Outgoing(
        chat_id         = chat_id,
        generation      = generation,
        drafted_at      = now,
        text            = draft,
        shared_life_ids = tuple(parse_life_ref(draft_data, candidates)),
        offers          = tuple((str(offer["id"]), str(offer["title"])) for offer in used),
        offered         = bool(offers),
        # 群里开口本身不看账本；带着账本素材起草的，发之前账本还得开着
        ledger         = private or bool(offers),
        budget         = private,
        quiet          = private,
        asked_loop     = due_loop if draft_data.get("due_ref") is True else "",
        media          = message_media(context, draft_data, used, media),
        recalled_notes = tuple(recalled_notes),
    )
    return outgoing_delivery(out, segments(draft))


# ───────────────────────────── 一次检查 ─────────────────────────────


async def _session(
    context: Any,
    state: Any,
    chat_id: str,
    deadline: float,
    consider: Callable[[], Awaitable[ScheduledDelivery | None]] | None,
) -> ScheduledDelivery | None:
    if not state.proactive_state.begin_check(chat_id):
        log_skip(chat_id, "checking_elsewhere")
        return None
    try:
        async with asyncio.timeout_at(deadline):
            await report_reactions(context, state, chat_id)
            pending = state.proactive_state.get(chat_id).pending_spoken
            if pending and await _report_outcome(context, chat_id, spoken=pending):
                await to_thread_owned(state.proactive_state.acknowledge_offers, chat_id, pending)
            with channel_context(parse_scope(chat_id).channel_id):
                return None if consider is None else await consider()
    except TimeoutError:
        log_skip(chat_id, "out_of_time")
    except Exception as exc:
        log_public_error(context, exc, component=f"xiaoqing_chat.proactive.{chat_id}")
    finally:
        state.proactive_state.end_check(chat_id)
    return None


def _run_deadline(context: Any) -> float:
    """这次检查要在什么时刻（事件循环时钟）之前做完：Core 给这次回调剩下的时间的 ``_RUN_SHARE``
    （``context.callback_deadline``），Core 不限时时 ``_UNLIMITED_RUN_SECONDS`` 秒。"""

    now   = asyncio.get_running_loop().time()
    limit = context.callback_deadline()
    return now + (_UNLIMITED_RUN_SECONDS if limit is None else (limit - now) * _RUN_SHARE)


async def run_proactive(
    context: Any,
    consider_private: Callable[..., Awaitable[ScheduledDelivery | None]],
    *,
    only: frozenset[str] | None = None,
) -> list[ScheduledDelivery]:
    """并发检查允许联系的会话，按独立回调时限收集结果。"""

    deadline = _run_deadline(context)
    runtime  = load_runtime(context)
    cfg      = runtime.cfg.proactive
    if not cfg.enabled or not runtime.cfg.enable_smalltalk:
        return []
    now   = time.time()
    state = bound_state(context)

    # 账本开着的范围（xiaoqing_companion 不在时没有）：私聊只找这些人，这些会话才记节律、才有素材
    listed = await companion_call(context, "enabled_scopes", {}, timeout=_COMPANION_TIMEOUT)
    on     = frozenset(listed.get("scopes") or ()) if listed else frozenset()
    groups = _target_groups(context, cfg.group_ids)
    people = sorted(scope for scope in on if is_private_scope(scope))
    state.proactive_state.count_rhythm(on)

    # 她睡着时都不开口，各会话再各看自己的活跃时段；私聊普通检查另看作息，高优唤醒可在忙时发。
    urgent_run = only is not None
    slot       = runtime.cfg.personality.card.slot_at(local_datetime(now))
    speaking   = slot is None or slot.availability != "asleep"
    if not speaking:
        log_skip(None, "asleep")
    elif not groups and not urgent_run:
        log_skip(None, "no_target_group")
    private   = speaking and (urgent_run or slot is None or slot.availability == "free")
    life_text = state_text(slot) if runtime.cfg.life.enable_schedule_state else ""
    if only is not None:
        groups = [chat for chat in groups if chat in only]
        people = [scope for scope in people if scope in only]

    jobs = []
    for chat in groups:
        draft = partial(
            _consider_group,
            context,
            runtime,
            state,
            chat,
            now       = now,
            life_text = life_text,
            ledger_on = chat in on,
        )
        jobs.append(_session(context, state, chat, deadline, draft if speaking else None))
    for scope in people:
        address = parse_scope(scope)
        person  = partial(
            consider_private,
            context,
            runtime,
            state,
            peer_text(address.target_id),
            now       = now,
            life_text = life_text,
        )
        jobs.append(_session(context, state, scope, deadline, person if private else None))
    deliveries = await asyncio.gather(*jobs)
    return [delivery for delivery in deliveries if delivery is not None]


async def run_woken(
    context: Any, consider_private: Callable[..., Awaitable[ScheduledDelivery | None]]
) -> list[ScheduledDelivery]:
    """一次高优检查（每分钟一次）：取走被高优素材唤醒、还没检查的会话，按 ``run_proactive`` 同样的流程
    只看它们；没有时什么也不做。"""

    woken = bound_state(context).proactive_state.take_woken()
    return await run_proactive(context, consider_private, only=woken) if woken else []
