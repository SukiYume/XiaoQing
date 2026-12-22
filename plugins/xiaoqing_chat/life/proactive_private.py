"""私聊主动联系使用本人账本、当前会话的材料、安静窗口和每日配额。

别的插件今天已经发给对方的提醒和通知（比如 Pendo 的日程提醒）列进材料：对方看到过的事不再报一遍。
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import datetime, time
from typing import Any

from core.sdk.address import channel_name, format_scope
from core.sdk.delivery import ScheduledDelivery
from core.sdk.persona import DAY_START_HOUR, day_key, life_day

from ..chat_runtime import configured_bot_name
from ..llm.prompt_builder import build_dialogue_prompt
from ..memory import client as memory_client
from ..memory.memory import StoredMessage
from ..store_base import get_profile_generation
from .online import fetch_share_candidates
from .open_loops import OpenLoop, open_loop_block
from .proactive import (
    DIALOGUE_ITEMS,
    MAX_OFFERS_PER_MESSAGE,
    MEME_MOOD_RULE,
    draft_contact,
    ledger_context,
    ledger_offers,
    log_skip,
    near_due,
    offer_block,
    own_life_blocks,
    share_block,
    tried_recently,
    within_active_hours,
)
from .push_log import Push
from .schedule import describe_now, local_datetime
from .self_timeline import self_timeline_block

_PRIVATE_DRAFT_INSTRUCTION = f"""这是你自己想起对方、想给他发条消息，不是对方在跟你说话。你们是私聊。
下面是你手里现成的东西：这两天上网看到的和查明白的事，别的插件递来、可以跟他说的事，他今天的安排和忙不忙，他之前提过或者你答应过他、时间已经到了的事；也可能只是你们好几天没聊了。
像朋友想到对方时随手发的一两句，没人回也成立；几件事可以并在一条里说。
- 刷到的东西直接甩给他：是什么，里面哪个数、哪句话或哪个结果让你停了一下；记下的原话、数字和细节照说，值得点开的带上链接。说完事情本身就停。
- 别的插件递来的事，对着你记得的他的情况挑着说；他今天排得满或者快有安排时说得短，不急的先放着。
- 别的插件今天已经发给他的提醒和通知他都看到过了，设了提醒的日程到点也会有通知：这些事的时间不用你再报一遍。想就那件事说句别的（比如结束后问一句怎么样）照常说。
- 时间到了的事，顺口问一句或提一句。
事实按材料说；你自己的近况可以是模糊的小事，但要和“你最近说过的关于自己的事”对得上。
没有自然的由头，或者和最近的聊天重复，就选择 skip；拿不准也 skip。
{MEME_MOOD_RULE}
只输出一个 JSON 对象：{{"decision":"send","text":"要发的话","life_ref":材料里分享的那件事的编号（不是分享就省略）,"offer_refs":[说到的插件递来的事的编号]（没说到就省略）,"due_ref":true（说到了材料里时间已经到了的那件事才写，没说到就省略）,"meme_mood":"表情包的情绪"（不配就省略）}} 或 {{"decision":"skip","reason":"no_natural_opening"}}"""


_MIN_TOPIC_CHARS   = 2
_MAX_PRIVATE_SHARE = 3
# 列进材料的今天已经发给对方的推送：最多几条、每条留多少字
_MAX_TOLD   = 6
_TOLD_CHARS = 100


def matches_interests(candidate: dict[str, Any], facts: str) -> bool:
    """候选的某个话题词出现在朋友资料里才算对得上兴趣。"""

    return any(
        len(topic) >= _MIN_TOPIC_CHARS and topic in facts for topic in candidate.get("topics", ())
    )


def days_since_last_chat(history: list[StoredMessage], *, now: float) -> float:
    """两人上一次说话到现在过了几天；还没和对方聊过时是 0（不因想念去找陌生人）。"""

    if not any(m.role == "user" for m in history):
        return 0.0
    last = max(m.ts for m in history)
    return max(0.0, now - last) / 86400.0


def miss_block(days: float) -> str:
    return (
        f"你们已经 {int(days)} 天没聊了。想起对方时可以随口发一句：说说你自己此刻的小事，"
        "带一点想念或小委屈也行；不追问对方为什么没找你，不要求回复，不发“在吗”这种签到。"
    )


def told_block(pushes: Sequence[Push]) -> str:
    """别的插件今天已经发给对方的提醒和通知：时间、来源和开头的一段。"""

    lines = [
        f"- {local_datetime(push.ts):%H:%M}（{push.source}）{' '.join(push.text.split())[:_TOLD_CHARS]}"
        for push in pushes[-_MAX_TOLD:]
    ]
    if not lines:
        return ""
    return "别的插件今天已经用你的账号发给对方的提醒和通知（对方都看到过了）：\n" + "\n".join(lines)


def friend_spoke_recently(history: list[Any], *, now: float, quiet_minutes: float) -> bool:
    return any(m.role == "user" and 0 <= now - m.ts < quiet_minutes * 60.0 for m in history)


def unanswered(history: list[Any], last_ts: float) -> bool:
    """她上一条主动私聊之后对方还没说过话。"""

    return last_ts > 0 and not any(m.role == "user" and m.ts > last_ts for m in history)


async def consider_private(
    context: Any, runtime: Any, state: Any, user_id: int | str, *, now: float, life_text: str
) -> ScheduledDelivery | None:
    """账本开着的一个人这一次能不能主动找他、说什么。"""

    cfg     = runtime.cfg.proactive
    chat_id = format_scope(channel_name(), "private", user_id)
    moment  = local_datetime(now)
    if not within_active_hours(cfg, chat_id, moment):
        log_skip(chat_id, "outside_active_hours")
        return None
    record   = state.proactive_state.get(chat_id)
    interval = cfg.private_min_interval_minutes * 60.0
    if record.count_on(day_key(moment)) >= cfg.private_daily_budget:
        log_skip(chat_id, "private_daily_cap")
        return None
    generation = get_profile_generation(context.data_dir, chat_id)
    history = list(await state.memory_store.get_recent_async(chat_id, max_items=40))
    if friend_spoke_recently(history, now=now, quiet_minutes=cfg.private_quiet_minutes):
        log_skip(chat_id, "private_friend_active")
        return None

    # 刚试过、对方此刻忙、间隔没到、上一条还没回：只有到期时间就在间隔之内的素材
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
    else:
        held = ""
    if held and not urgent:
        log_skip(chat_id, held, minutes_since=(now - record.last_ts) / 60)
        return None
    chosen = (urgent if held else offers)[:MAX_OFFERS_PER_MESSAGE]

    life     = runtime.cfg.life
    recalled = await memory_client.recall(
        context,
        purpose        = "proactive",
        chat_id        = chat_id,
        speaker_id     = user_id,
        history        = history,
        followup_hours = life.open_loop_followup_hours,
        self_limit     = life.self_timeline_max_injected,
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
        candidates = candidates[:_MAX_PRIVATE_SHARE]
        if life.enable_open_loops and recalled.due is not None and recalled.due[1] == "ask":
            loop = recalled.due[0]
        missing = cfg.private_miss_after_days > 0 and quiet_days >= cfg.private_miss_after_days
    if not chosen and not candidates and loop is None and not missing:
        log_skip(chat_id, "private_no_material")
        return None

    bot_name = configured_bot_name(context)
    blocks   = [life_text] if life_text else []
    blocks.extend(own_life_blocks(runtime, state, now))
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
    # “今天”和每天的次数一样按她的一天算：过了午夜还没睡时，睡前发出去的提醒仍然算今天的
    woke = datetime.combine(life_day(moment), time(DAY_START_HOUR), moment.tzinfo).timestamp()
    if told := told_block(await asyncio.to_thread(state.push_log.since, chat_id, woke)):
        blocks.append(told)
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

    return await draft_contact(
        context,
        runtime,
        state,
        chat_id,
        generation,
        now,
        history,
        candidates,
        chosen,
        _PRIVATE_DRAFT_INSTRUCTION,
        material,
        recalled_notes = recalled.note_ids,
        due_loop       = loop.loop_id if loop else "",
    )
