"""私聊主动联系：只找 xiaoqing_companion 里账本开着的人，有真实的由头才开口；插件不在时没有人。

由头有四种：① 别的插件递进这个人账本的素材（排好序，一次至多三件并成一条）；② 她最近刷到过、和这位
朋友资料里的兴趣对得上的事（来自 xiaoqing_life 的分享候选）；两人一天以上没说话时，她触动过的一刻或
刚查明白的事对不上兴趣也可以作为其中一件；③ 到期的事：这位朋友提过的、时间已经过了的未完话头，或者她
在这个私聊里答应对方、说好的时间到了的事（统一记忆的取用一并给出；草稿用 ``due_ref`` 说说到了它，确认
送达后才记为已问）；④ 聊过的朋友好几天没说话了（``private_miss_after_days``），想起对方随口说一句。
都没有就不发。

联系协调（每条都单独检查）：每天的预算、对方最近刚说过话就不打扰；两次之间的间隔、她上一条主动发的
还没被回、对方此刻忙（xiaoqing_companion 状态快照的 ``busy_now``：正在日程里或日程快开始了；快照取不到时
按不忙）、此刻不是对方通常在的时候（节律），这四条只放行到期时间就在间隔之内的素材，其余由头都等；
上次问过模型没发出去之后的冷却里，只放行那时还不临近（或还没递来）的这种素材；同一件经历只分享给同一个人
一次。交出的草稿在发之前还要确认主动开口还开着、账本开着、对方在起草之后没说话、今天的预算还有
（``confirm_delivery``）。
她自己的睡觉、忙碌与活跃时段由调用方检查。起草、本地复读检查、发送前自检、配图（``draft_image``：说到的
素材的附图，或草稿 ``meme_mood`` 对得上的表情包）、发前确认和结算复用群聊主动开口的流程。
"""

from __future__ import annotations

import logging
from functools import partial
from typing import Any

from core.delivery import ScheduledDelivery
from core.log import LogEvent
from core.plugin_base import segments

from ..chat_runtime import ai_route_context, configured_bot_name
from ..llm.prompt_builder import build_dialogue_prompt
from ..memory import client as memory_client
from ..memory.person_profile import get_profile_generation
from ..persona import SCOPE_CHAT
from ..utils.json_parsing import parse_first_json_object
from ..utils.wall_clock import describe_now, local_datetime
from .daily_life import day_key
from .online import fetch_share_candidates
from .open_loops import OpenLoop, open_loop_block
from .proactive import (
    DIALOGUE_ITEMS,
    MAX_OFFERS_PER_MESSAGE,
    Outgoing,
    claimed_refs,
    draft_image,
    draft_through_judge,
    ledger_context,
    ledger_offers,
    log_skip,
    near_due,
    note_attempt,
    offer_block,
    outgoing_delivery,
    parse_life_ref,
    parse_offer_refs,
    share_block,
    tried_recently,
    usually_active,
)
from .proactive_state import record_key
from .self_timeline import self_timeline_block

log = logging.getLogger(__name__)

_PRIVATE_DRAFT_INSTRUCTION = """这是一次主动找朋友说话的机会，不是对方在跟你说话。你们是私聊。
材料里是你最近真的刷到、也许对方会感兴趣的事，别的插件递来、可以跟对方说的事，你从其他插件了解到的对方此刻状态（比如今天的日程安排与忙碌度、近期互动倾向），对方之前提过或者你答应过对方、时间已经到了的事，或者你们好几天没聊了。像想到对方时随手发的一两句就好，没人回也成立；几件事可以并在一条里说。
分享刷到的事时说事情本身：是什么、哪一点会让对方想看，记下的原话、数字和细节直接说出来，值得点开的带上链接。
别的插件递来的事，结合对方的记忆、今日日程负荷与近期偏好，看此刻值不值得打扰、怎么说对他真正有用（例如对方今天很忙或快有重要日程时，语气简短体贴，或者不急的事先不打扰）。
事实按材料说；你自己的近况可以是模糊的小事，但要和“你最近说过的关于自己的事”对得上。
没有自然的由头，或者和最近的聊天重复，就选择 skip；拿不准也 skip。
说的是轻松的事、想像朋友那样顺手配一张表情包时，用 meme_mood 写这张表情包要带的情绪（一两个词）；说到附带图片的事时那张图会一起发出，不用再配。
只输出一个 JSON 对象：{"decision":"send","text":"要发的话","life_ref":材料里分享的那件事的编号（不是分享就省略）,"offer_refs":[说到的插件递来的事的编号]（没说到就省略）,"due_ref":true（说到了材料里时间已经到了的那件事才写，没说到就省略）,"meme_mood":"表情包的情绪"（不配就省略）} 或 {"decision":"skip","reason":"no_natural_opening"}"""

_PRIVATE_JUDGE_INSTRUCTION = """现在不是让你写消息，而是替这个角色做一次发送前自检。上面是她的人设。
下面这句话是她准备主动私聊发给一位朋友的。判断能不能发：它像不像她本人随手发给朋友的话，和最近的聊天接不接得上，说的事是否都在材料里，和她最近说过的关于自己的事是否一致，最后一段她自报的、这句话说到了材料里的哪几件事和这句话对不对得上。
你只能放行或拦下，不能改写。只输出 JSON：{"decision":"send","reason":"一句短理由"} 或 {"decision":"drop","reason":"一句短理由"}"""

_MIN_TOPIC_CHARS   = 2
_MAX_PRIVATE_SHARE = 3
# 两人这么多天没说话时，对不上兴趣的轻松候选也可以拿一件出来说（天）
_LIGHT_SHARE_AFTER_DAYS = 1.0
# 轻松候选：xiaoqing_life 分享候选 episode_id 的前缀，触动过她、她想讲给朋友听的一刻，和她刚查明白的事
_LIGHT_SHARE_KINDS = ("resonance:", "learning:")


def matches_interests(candidate: dict[str, Any], facts: str) -> bool:
    """候选的某个话题词出现在朋友资料里才算对得上兴趣。"""

    if not facts:
        return False
    for topic in candidate.get("topics", []):
        if len(topic) >= _MIN_TOPIC_CHARS and topic in facts:
            return True
    return False


def days_since_last_chat(history: list[Any], *, now: float) -> float:
    """两人上一次说话到现在过了几天；还没和对方聊过时是 0（不因想念去找陌生人）。"""

    if not any(m.role == "user" for m in history):
        return 0.0
    last = max(float(m.ts or 0.0) for m in history)
    return max(0.0, now - last) / 86400.0 if last > 0 else 0.0


def miss_block(days: float) -> str:
    return (
        f"你们已经 {int(days)} 天没聊了。想起对方时可以随口发一句：说说你自己此刻的小事，"
        "带一点想念或小委屈也行；不追问对方为什么没找你，不要求回复，不发“在吗”这种签到。"
    )


def friend_spoke_recently(history: list[Any], *, now: float, quiet_minutes: float) -> bool:
    return any(
        m.role == "user" and 0 <= now - float(m.ts or 0.0) < quiet_minutes * 60.0 for m in history
    )


def unanswered(history: list[Any], last_ts: float) -> bool:
    """她上一条主动私聊之后对方还没说过话。"""

    return last_ts > 0 and not any(
        m.role == "user" and float(m.ts or 0.0) > last_ts for m in history
    )


async def consider_private(
    context: Any, runtime: Any, state: Any, user_id: int, *, now: float, life_text: str
) -> ScheduledDelivery | None:
    """账本开着的一个人这一次能不能主动找他、说什么。"""

    cfg      = runtime.cfg.proactive
    chat_id  = f"u{user_id}"
    key      = record_key(chat_id)
    record   = state.proactive_state.get(key)
    today    = day_key(local_datetime(now))
    interval = cfg.private_min_interval_minutes * 60.0
    if record.count_on(today) >= cfg.private_daily_budget:
        log_skip(key, "private_daily_cap")
        return None
    generation = get_profile_generation(context.data_dir, chat_id)
    history = list(await state.memory_store.get_recent_async(chat_id, max_items=40))
    if friend_spoke_recently(history, now=now, quiet_minutes=cfg.private_quiet_minutes):
        log_skip(key, "private_friend_active")
        return None

    # 刚试过、对方此刻忙、间隔没到、上一条还没回、此刻不是对方通常在的时候：只有到期时间就在间隔之内的素材
    # 能说。刚试过时（冷却）情况没变就不再问模型：只放行上次尝试时还没递来、或那时到期时间还不在间隔之内的
    offers = await ledger_offers(context, chat_id, record)
    busy, snapshot = await ledger_context(context, chat_id)
    urgent = [offer for offer in offers if near_due(offer, now, interval)]
    if tried_recently(record, now, cfg.retry_after_skip_minutes):
        held   = "private_recent_attempt"
        urgent = [
            offer
            for offer in urgent
            if offer["offered_at"] > record.last_attempt_ts
            or not near_due(offer, record.last_attempt_ts, interval)
        ]
    elif busy:
        held = "private_busy"
    elif now - record.last_ts < interval:
        held = "private_interval"
    elif unanswered(history, record.last_ts):
        held = "private_unanswered"
    elif not usually_active(record.rhythm, local_datetime(now)):
        held = "private_off_rhythm"
    else:
        held = ""
    if held and not urgent:
        log_skip(key, held, minutes_since=(now - record.last_ts) / 60)
        return None
    chosen = (urgent if held else offers)[:MAX_OFFERS_PER_MESSAGE]

    life     = runtime.cfg.life
    recalled = await memory_client.recall(
        context,
        purpose        = "proactive",
        chat_id        = chat_id,
        speaker_id     = user_id,
        history        = history,
        followup_hours = float(life.open_loop_followup_hours),
        self_limit     = int(life.self_timeline_max_injected),
    )
    # 这位朋友的页面（她记得的关于他的事）用来判断分享候选对不对他的兴趣。
    facts                            = recalled.block("speaker")
    candidates: list[dict[str, Any]] = []
    loop      : OpenLoop | None      = None
    quiet_days                       = 0.0
    missing                          = False
    # 其余由头只在不受拦的时候才有（对方此刻忙时也没有）
    if not held:
        offered = await fetch_share_candidates(context, runtime, exclude_ids=record.shared_life_ids)
        quiet_days = days_since_last_chat(history, now=now)
        candidates = [c for c in offered if matches_interests(c, facts)]
        if quiet_days >= _LIGHT_SHARE_AFTER_DAYS:
            # 有一阵没聊了：她触动过的一刻、刚查明白的事对不上兴趣也拿一件出来，说不说由起草判断
            light = [c for c in offered if c["episode_id"].startswith(_LIGHT_SHARE_KINDS)]
            candidates += [c for c in light if c not in candidates][:1]
        candidates = candidates[:_MAX_PRIVATE_SHARE]
        if life.enable_open_loops and recalled.due is not None and recalled.due[1] == "ask":
            loop = recalled.due[0]
        missing = cfg.private_miss_after_days > 0 and quiet_days >= cfg.private_miss_after_days
    if not chosen and not candidates and loop is None and not missing:
        log_skip(key, "private_no_material")
        return None

    bot_name = configured_bot_name(context)
    card     = runtime.cfg.personality.card
    persona  = "\n\n".join(
        part for part in (card.facts(bot_name), card.scoped(SCOPE_CHAT, bot_name)) if part
    )
    blocks = [life_text] if life_text else []
    if life.enable_self_timeline:
        # 分享候选里已经有这几条经历的细节：自我页里只引用它们的行不再放。
        if page := recalled.self_page(c["episode_id"] for c in candidates):
            blocks.append(page)
        if block := self_timeline_block(recalled.self_entries, now=now):
            blocks.append(block)
    if facts:
        blocks.append(facts)
    if snapshot:
        blocks.append(snapshot)
    parts = [f"现在：{describe_now(now)}。", *blocks]
    if candidates:
        parts.append(share_block([c["line"] for c in candidates]))
    if chosen:
        parts.append(offer_block(chosen, who="对方", now=now))
    if loop is not None:
        parts.append(open_loop_block(loop, "ask"))
    if missing:
        parts.append(miss_block(quiet_days))
    dialogue = build_dialogue_prompt(history[-DIALOGUE_ITEMS:], bot_name=bot_name, truncate=True)
    parts.append("你们最近的私聊：\n" + (dialogue or "（还没聊过）"))
    material = "\n\n".join(parts)

    secrets = ai_route_context(context, chat_id=chat_id)
    if secrets.get("_ai") is None:
        log_skip(key, "ai_unavailable")
        return None
    done = await draft_through_judge(
        runtime,
        chat_id      = key,
        secrets      = secrets,
        system       = f"{persona}\n\n{_PRIVATE_DRAFT_INSTRUCTION}",
        material     = material,
        history      = history,
        judge_system = f"{card.facts(bot_name)}\n\n{_PRIVATE_JUDGE_INSTRUCTION}",
        claims=partial(claimed_refs, candidates=candidates, offers=chosen, loop=loop),
    )
    if done is None:
        await note_attempt(context, state, chat_id, generation, now=now)
        return None
    draft, raw_draft = done
    used = parse_offer_refs(raw_draft, chosen)
    # 草稿说到了到期的那件事（JSON 里 due_ref 为 true）才在送达后记为已问
    asked = (parse_first_json_object(raw_draft) or {}).get("due_ref") is True
    log.info(LogEvent("proactive.send", chat_id=key, text=draft, offers=len(used)))
    out = Outgoing(
        chat_id         = chat_id,
        generation      = generation,
        drafted_at      = now,
        text            = draft,
        reasoning       = "private_contact",
        shared_life_ids = tuple(parse_life_ref(raw_draft, candidates)),
        offers          = tuple((str(offer["id"]), str(offer["title"])) for offer in used),
        offered         = bool(chosen),
        ledger          = True,
        quiet           = True,
        budget          = True,
        asked_loop      = loop.loop_id if loop is not None and asked else "",
        image_path      = await draft_image(context, runtime, chat_id, raw_draft, used),
    )
    return outgoing_delivery(out, segments(draft))
