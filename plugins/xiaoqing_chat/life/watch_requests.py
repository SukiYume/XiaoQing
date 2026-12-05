"""朋友发视频给她看（聊天侧）：认出 B站 视频链接交给网上生活去看，记下是谁请的，看完后她自己回来说。

- 认链接：消息文字里的 bilibili.com/video/BV…、b23.tv 短链接、单独的 BV 号，以及 QQ 分享卡片里的链接；
  只在私聊和明确对她说的话（@、喊名字、引用她）里认。
- 记对象：网上生活只拿到链接和这个会话之前的请求编号（请求里没有用户 ID、群号），交回一个请求编号；
  谁请她看的、在哪个会话，记在 ``data_dir/life/watch_requests.json``，三天后删；会话重置时删掉这个会话的。
- 回话：她醒着时每 5 分钟向网上生活取看完或没看成的请求（``turn_context(mode="followups")``），
  用她的口吻起草，检查近期重复，发回那个会话（群里 @ 对方）；私聊的回话和私聊主动联系
  共用每天的预算（``private_daily_budget``），起草前和发之前都看一次，用完了就等明天。起草前和发之前
  还按此刻的名单确认这个会话还在等这个请求（没被重置删掉、没当场答过），发之前也确认会话没被重置、
  ``life.enable_watch_requests`` 还开着；投递确认后记进聊天记录，并回执（``mode="told"``），结果未知时
  只记聊天记录、不回执。对方先问起、她当场说了的，网上生活交回 ``watch_told``，这里标成已答，不再回话，
  下一次定时检查直接回执。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from pathlib import Path
from typing import Any

from core.atomic_store import AtomicJsonStore, keyed_path_lock
from core.delivery import ScheduledDelivery
from core.lifecycle import to_thread_owned
from core.log import LogEvent
from core.message import sender_display_name
from core.plugin_base import segments

from ..chat_event import event_chat_id
from ..chat_runtime import ai_route_context, configured_bot_name, load_runtime
from ..llm.prompt_builder import build_dialogue_prompt
from ..memory.person_profile import (
    get_profile_generation,
    profile_generation_path,
    session_is_current,
)
from ..runtime_state import bound_state
from ..utils.wall_clock import describe_now, local_datetime
from .daily_life import day_key
from .online import fetch_followups, report_told
from .proactive import DIALOGUE_ITEMS, Outgoing, draft_message, log_skip, outgoing_delivery
from .proactive_state import record_key
from .schedule import routine_slot_now

log = logging.getLogger(__name__)

_FILE         = "watch_requests.json"
KEEP_SECONDS  = 3 * 86400.0  # 请她看的视频，记着谁请的记三天
_HISTORY      = 40
_PER_REQUEST  = 2  # 同一个视频至多回给几个请她看的人
_VIDEO_URL_RE = re.compile(
    r"https?://(?:www\.|m\.)?bilibili\.com/video/(BV[0-9A-Za-z]{10}|av\d{1,16})[^\s\"'<>]*"
)
_SHORT_URL_RE = re.compile(r"https?://b23\.tv/([0-9A-Za-z]{4,16})")
_BARE_BV_RE   = re.compile(r"(?<![0-9A-Za-z])(BV[0-9A-Za-z]{10})(?![0-9A-Za-z])")
_PAGE_RE      = re.compile(r"[?&]p=(\d{1,4})")
_revision     = 0
_LOCK         = asyncio.Lock()  # 这份小文件读改写一次一个

_INSTRUCTION = """这不是有人在跟你说话，是你自己回来找{who}。{who}之前发了个视频让你看，你答应了。
下面是你这次看到的：看了多少、讲了什么、你当时的感受和触动你的那一刻，还有你们最近的聊天。像朋友看完回来说话那样跟{who}说一两句：说你自己的感受，挑一个让你记住的具体细节；只看了一部分就照实说看了一部分。事实只按材料说，材料里没有的经过和台词不补。
没看成就照实说为什么，一句话就够。
只输出一个 JSON 对象：{"decision":"send","text":"要发的话"}"""


# ───────────────────────────── 认链接 ─────────────────────────────


def _links_in(text: str) -> list[str]:
    """一段文字里的 B站 视频：完整链接只留 BV／av 号和分 P，短链接只留路径，单独的 BV 号原样。"""

    found = []
    for match in _VIDEO_URL_RE.finditer(text):
        page = _PAGE_RE.search(match.group(0))
        tail = f"?p={page.group(1)}" if page and page.group(1) != "1" else ""
        found.append(f"https://www.bilibili.com/video/{match.group(1)}/{tail}")
    found += [f"https://b23.tv/{m.group(1)}" for m in _SHORT_URL_RE.finditer(text)]
    found += [
        m.group(1) for m in _BARE_BV_RE.finditer(text) if not any(m.group(1) in f for f in found)
    ]
    return found


def _card_texts(event: dict[str, Any]) -> list[str]:
    """QQ 分享卡片（``json`` 消息段）里的全部字符串：卡片结构各家不同，链接在哪一层都认。"""

    texts: list[str] = []
    message          = event.get("message")
    for segment in message if isinstance(message, list) else []:
        if not isinstance(segment, dict) or segment.get("type") != "json":
            continue
        raw = (segment.get("data") or {}).get("data")
        try:
            stack: list[Any] = [json.loads(raw) if isinstance(raw, str) else raw]
        except ValueError:
            continue
        while stack:
            value = stack.pop()
            if isinstance(value, str):
                texts.append(value)
            elif isinstance(value, dict):
                stack.extend(value.values())
            elif isinstance(value, list):
                stack.extend(value)
    return texts


def video_links(text: str, event: dict[str, Any]) -> list[str]:
    """这条消息（文字和分享卡片）里的 B站 视频链接，规范化后去重，至多 1 个。"""

    found = _links_in(text)
    if found:
        return found[:1]
    for value in _card_texts(event):
        if links := _links_in(value):
            return links[:1]
    return []


# ───────────────────────────── 谁请她看的 ─────────────────────────────


def _store(data_dir: Path) -> AtomicJsonStore:
    return AtomicJsonStore(Path(data_dir) / "life" / _FILE)


def _read(data_dir: Path) -> dict[str, list[dict[str, Any]]]:
    """请求编号 -> 请她看的人（会话、QQ 号、群号、称呼、时间）；过了三天的不算。"""

    value: dict[str, Any] = _store(data_dir).read_shared({})
    cutoff                = time.time() - KEEP_SECONDS
    return {
        request_id: fresh
        for request_id, people in value.items()
        if isinstance(people, list)
        and (
            fresh := [p for p in people if isinstance(p, dict) and float(p.get("at", 0)) >= cutoff]
        )
    }


def _write(data_dir: Path, table: dict[str, list[dict[str, Any]]]) -> None:
    global _revision
    try:
        _store(data_dir).write_with_backup(table)
    finally:
        _revision += 1


def _write_for_turn(
    data_dir: Path, chat_id: str, expected: str | None, table: dict[str, list[dict[str, Any]]]
) -> None:
    # 等待请求表的锁时，会话可能已经重置；同一把代次锁覆盖最后一次核对和写入。
    with keyed_path_lock(profile_generation_path(data_dir, chat_id)):
        if session_is_current(data_dir, chat_id, expected):
            _write(data_dir, table)


async def remember(context: Any, request_id: str, event: dict[str, Any]) -> None:
    """记下这个请求是谁在哪个会话请她看的（同一个人、同一个会话只记一次）。"""

    person = {
        "chat_id" : event_chat_id(event),
        "user_id" : int(event.get("user_id") or 0),
        "group_id": int(event.get("group_id") or 0),
        "name"    : sender_display_name(event.get("sender")),
        "at"      : time.time(),
    }
    async with _LOCK:
        table = await asyncio.to_thread(_read, context.data_dir)
        people = [p for p in table.get(request_id, []) if p["chat_id"] != person["chat_id"]]
        table[request_id] = [*people, person]
        await to_thread_owned(
            _write_for_turn,
            context.data_dir,
            str(person["chat_id"]),
            event.get("_xc_session_generation"),
            table,
        )


async def pending_ids(context: Any, chat_id: str) -> list[str]:
    """这个会话请她看、还没说完的请求编号。"""

    table = await asyncio.to_thread(_read, context.data_dir)
    return [rid for rid, people in table.items() if any(p["chat_id"] == chat_id for p in people)]


async def waiting_for(context: Any, request_id: str, chat_id: str) -> bool:
    """这个会话此刻还在等请求 ``request_id`` 的回话：请过，没被重置删掉，也没当场答过。"""

    while True:
        revision = _revision
        table    = await asyncio.to_thread(_read, context.data_dir)
        if revision == _revision:
            break
    return any(p["chat_id"] == chat_id and not p.get("answered") for p in table.get(request_id, []))


async def mark_answered(
    context: Any, request_ids: list[str], chat_id: str, *, expected: str | None = None
) -> None:
    """对方先问起、她在这个会话当场说了：这个会话不再单独回话。

    记录先留着（这一轮回复被拦下重写时还要用到同一份材料），由定时检查回执后删掉。
    """

    async with _LOCK:
        table = await asyncio.to_thread(_read, context.data_dir)
        for request_id in request_ids:
            for person in table.get(request_id, []):
                if person["chat_id"] == chat_id:
                    person["answered"] = True
        await to_thread_owned(_write_for_turn, context.data_dir, chat_id, expected, table)


async def forget(context: Any, request_ids: list[str], chat_id: str = "") -> list[str]:
    """这几个请求说过了：给了 ``chat_id`` 时只删这个会话的，否则整条删。返回没人再等的请求编号。"""

    done: list[str] = []
    async with _LOCK:
        table = await asyncio.to_thread(_read, context.data_dir)
        for request_id in request_ids:
            people = [p for p in table.get(request_id, []) if chat_id and p["chat_id"] != chat_id]
            if people:
                table[request_id] = people
            else:
                table.pop(request_id, None)
                done.append(request_id)
        await to_thread_owned(_write, context.data_dir, table)
    return done


async def forget_chat(data_dir: Path, chat_id: str) -> None:
    """重置会话：这个会话请她看的都删掉。网上生活之后交回这些请求时认不出是谁请的，按说过了回执。"""

    async with _LOCK:
        table = await asyncio.to_thread(_read, data_dir)
        kept  = {
            rid: [p for p in people if p["chat_id"] != chat_id] for rid, people in table.items()
        }
        await to_thread_owned(
            _write, data_dir, {rid: people for rid, people in kept.items() if people}
        )


async def report_watched(context: Any, runtime: Any, request_id: str, chat_id: str) -> None:
    """这个会话的回话送到了：这个会话不再等；同一个视频还有别的会话在等时先不回执，网上生活过一阵再交回
    这条，给那边的人说。"""

    if await forget(context, [request_id], chat_id):
        await report_told(context, runtime, [request_id])


# ───────────────────────────── 看完回来说 ─────────────────────────────


async def _draft(
    context: Any, runtime: Any, state: Any, row: dict[str, str], person: dict[str, Any], now: float
) -> ScheduledDelivery | None:
    """给一个请她看的人起草回话；近期重复、模型不可用或私聊今天的预算用完时这次不发，网上生活过一阵
    会再给。"""

    chat_id = str(person["chat_id"])
    private = not int(person["group_id"])
    spent   = state.proactive_state.get(record_key(chat_id)).count_on(day_key(local_datetime(now)))
    if private and spent >= runtime.cfg.proactive.private_daily_budget:
        log_skip(record_key(chat_id), "private_daily_cap")
        return None
    secrets = ai_route_context(context, chat_id=chat_id)
    if secrets.get("_ai") is None:
        return None
    generation = get_profile_generation(context.data_dir, chat_id)
    history = list(await state.memory_store.get_recent_async(chat_id, max_items=_HISTORY))
    bot_name = configured_bot_name(context)
    who      = str(person["name"] or "对方")
    dialogue = build_dialogue_prompt(history[-DIALOGUE_ITEMS:], bot_name=bot_name, truncate=True)
    material = f"现在：{describe_now(now)}。\n\n{row['line']}\n\n你们最近的聊天：\n{dialogue or '（还没聊过）'}"
    done     = await draft_message(
        runtime,
        bot_name = bot_name,
        chat_id  = chat_id,
        secrets  = secrets,
        system   = _INSTRUCTION.replace("{who}", who),
        material = material,
        history  = history,
    )
    if done is None:
        return None
    draft = done[0]
    log.info(LogEvent("life.watch.followup", chat_id=chat_id, text=draft))
    out = Outgoing(
        chat_id       = chat_id,
        generation    = generation,
        drafted_at    = now,
        text          = draft,
        budget        = private,
        watch_request = row["id"],
    )
    if private:
        return outgoing_delivery(out, segments(draft))
    message = [
        {"type": "at", "data": {"qq": str(person["user_id"])}},
        {"type": "text", "data": {"text": f" {draft}"}},
    ]
    return outgoing_delivery(out, message)


async def run_followups(context: Any) -> list[ScheduledDelivery]:
    """一次定时检查：她醒着时取回网上生活看完的视频，给请她看的人各起草一句回话（通常为空）。

    给一个人起草要几十秒，这期间排在后面的人可能被 ``/xc 重置``、或者当场问起已经答了：每个人起草前按
    此刻的名单再看一次（``waiting_for``），不再等的跳过；交出之后发之前，发前确认还会再看一次。
    """

    runtime = load_runtime(context)
    if not (runtime.cfg.enable_smalltalk and runtime.cfg.life.enable_watch_requests):
        return []
    now = time.time()
    try:
        slot = routine_slot_now(runtime.cfg.personality.card, local_datetime(now))
    except ValueError:
        slot = None
    if slot is not None and slot.availability == "asleep":
        return []  # 睡着时不取：取走的请求会记一次交付，醒了再说
    rows = await fetch_followups(context, runtime)
    if not rows:
        return []
    table      = await asyncio.to_thread(_read, context.data_dir)
    state      = bound_state(context)
    deliveries = []
    for row in rows:
        waiting = [p for p in table.get(row["id"], []) if not p.get("answered")]
        if not waiting:
            # 都当场说过了，或记不得是谁请的（聊天数据丢了、过了三天）：告诉网上生活说过了，不再给。
            await report_told(context, runtime, [row["id"]])
            await forget(context, [row["id"]])
            continue
        for person in waiting[:_PER_REQUEST]:
            if not await waiting_for(context, row["id"], person["chat_id"]):
                continue
            delivery = await _draft(context, runtime, state, row, person, now)
            if delivery is not None:
                deliveries.append(delivery)
    return deliveries
