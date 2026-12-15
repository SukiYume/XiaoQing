"""投递后的生活记录抽取：一次调用同时维护角色的自我陈述和群友的未完话头。

输入是角色刚刚发出的一条发言（聊天回复、agent 回复或后台结果、主动开口）和它之前的几条
对话。模型只能新增有原话依据的记录，或结束材料里已有的记录；ID、会话归属、过期时间和
发言人都由这里校验，模型给出的说话人必须出现在对话行里。

agent 回复说的是办事进度（“在帮你记账”“到点提醒你”“查完发你”）：提醒、日程和后台任务由工具
兑现，agent 自己的任务记录在跟，不是她的近况和欠着的事。这类发言不新增话头和自我记录，只结束
已有的记录；私聊里有排着的定时任务能对上时，才记下她答应的事。

记录存在统一记忆里：已有记录经 ``memory.search`` 读取，结果连同还没推送的消息一次交给
``memory.record``，每条自我记录都引用她这条发言，记忆插件再核对一遍出处。
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Any

from core.sdk.address import is_private_scope, scoped_owner
from core.sdk.ai import AIError

from ..constants import ALL_FALLBACK_TEXTS
from ..llm.gateway import LLMCallConfig, chat_completions, parse_first_json_object
from ..memory import client as memory_client
from ..message_parts import render_stored_message
from ..store_base import get_profile_generation
from .open_loops import OpenLoop, same_topic
from .schedule import describe_now, format_local, local_datetime
from .self_timeline import STORY, SelfEntry, new_op

if TYPE_CHECKING:
    from ..config.config import LifeConfig

_DIALOGUE_ITEMS = 8
# 办事回复的来源名（agent 当轮回复和后台结果）。
AGENT_SOURCE    = "agent"
_LINE_CHARS     = 200
_MAX_NEW_SELF   = 4
_MAX_NEW_LOOPS  = 3
_LOOP_HORIZON_S = 60 * 86400.0
_TIME_CUE_RE    = re.compile(
    r"明天|后天|大后天|下周|下个?月|周[一二三四五六日天末]|星期[一二三四五六日天]|今晚|今天下午|"
    r"待会|一会儿?|考试|期中|期末|面试|答辩|比赛|体检|复诊|出发|航班|高铁|ddl|DDL|截止|\d+[号日]"
)
# 打算和承诺：漏记会让她忘了自己答应过什么，每条都值得读一遍。
_COMMITMENT_CUE_RE = re.compile(
    r"答应|帮你|给你|发你|告诉你|回头|待会|等会|一会|晚点|明天|今晚|晚上|周末|下次|"
    r"周[一二三四五六日天]|打算|准备|要去|得去|约了"
)
# 近况：说自己近况时常省略“我”（“刚下课，正往食堂冲”）。闲聊里到处都是，同一会话限频读取。
_STATE_CUE_RE = re.compile(
    r"我|咱|刚|正在|正往|还在|在(?:宿舍|食堂|图书馆|教室|实验室|路上|床上|上课|吃)|下课|上课|起床|"
    r"吃饭|睡觉|作业|实验|报告|ddl|DDL|困|累|饿"
)
# 讲自己以前的事：漏记了下次就会讲出另一个版本，每条都读。
_STORY_CUE_RE = re.compile(
    r"我.{0,12}(?:有次|有一次|有一回|上次|那次|那会儿|以前|之前|小时候|当时|曾经)"
    r"|(?:有次|有一次|有一回|小时候|大一|高中|初中|去年|刚入学).{0,20}我"
)
# 没有第一人称也可能是在交差：“照片整理好了”。
_DONE_RE                             = re.compile(r"好了|好啦|弄完|搞定|做完|办完|写完|查到|查完|整理好|发你|发给你|给你了")
_chat_locks: dict[str, asyncio.Lock] = {}
# 会话 → 上次因为近况线索而调用抽取的时间。只在进程内限频，重启后从头算。
_last_state_read: dict[str, float] = {}


_SYSTEM = """你在帮一个聊天角色整理两份记录，只输出一个 JSON 对象。

一、self：角色（{bot_name}）在“本次发言”里说出口的、关于她自己的事。以后她每次说话前都会看到这些记录，靠它们说起自己时前后一致、记得欠着别人的事。
- kind=state：她此刻或刚才在做什么、身体或心情（如“在吃午饭”“刚忙完”“有点困”）。
- kind=plan：她自己接下来要做的事（如“晚上去看电影”）。
- kind=promise：她答应对方、聊完以后还要去办、办完能回头说一声“办好了”的事（如“弄完告诉你”“明天帮你查”），counterpart 写答应了谁。她说了什么时候办（“明天”“今晚”“周五前”）时，due 写说好办完的时刻：当地时间，格式 YYYY-MM-DDTHH:MM，按“现在”换算；说的是一段时间就写这段时间的最后一刻。到时候她会想起来跟对方说一声；没说时间就留空。
- kind=story：她讲出来的一件自己以前的事、小习惯、糗事，或身边日常的小细节（如“大一找教学楼绕了两圈才找到门”“宿舍十一月中还没来暖气”）。text 写清这件事本身，不超过 50 字；hours 填 4000。人设里本来就有的喜好不用记。
- 只记她当真说出的事。玩笑、反问、假设、引用或转述别人的话、角色扮演、评价别人、泛泛的观点、说自己记不清或不知道什么，都不记。
- text 是省略主语的短语，不超过 30 字。hours 是这条大约多少小时后不再成立。
- 已有记录里说过的同一件事不要重复记。

二、resolved_self：已有自我记录里，本次发言表明已经做完、取消或被新情况取代的条目，给出 id 和 status（done 或 dropped）。

三、loops：近期对话里，群友说到的、发生在他们自己身上、有明确时间点、之后值得关心结果的事（考试、面试、答辩、比赛、体检、出行、交作业）。
- user_id 必须是对话行里尖括号里的完整用户标识（原样照填，如数字或带通道前缀的标识）；转述别人的事不记，角色自己的事不记。
- due 是这件事发生或截止的当地时间，格式 YYYY-MM-DDTHH:MM，按“现在”换算“明天”“下周三”；只知道日期时用当天 18:00。
- title 不超过 20 字，如“周五的面试”。日常小事和没有时间点的事不记。
- 说的是已有未完话头里的那件事、只是时间变了（改期、更正）时，id 填那条的 id，due 写新的时间；新的事 id 留空。

四、resolved_loops：已有未完话头里，对方已经说了结果、取消了或不想再提的 id。

五、asked_loops：已有未完话头里，角色在“本次发言”中问起或关心了的 id（换了说法也算）。

没有内容的字段输出空数组。格式：
{{"self":[{{"kind":"state","text":"...","hours":2,"counterpart":"","due":""}}],"resolved_self":[{{"id":"...","status":"done"}}],"loops":[{{"id":"","user_id":123,"user_name":"...","title":"...","due":"2026-01-01T09:00"}}],"resolved_loops":["..."],"asked_loops":["..."]}}
"""


def _dialogue_lines(
    history: Sequence[Any], bot_name: str
) -> tuple[list[str], str, dict[int | str, str], set[str]]:
    """把本次发言之前的几条对话写成行，返回（对话行，本次发言，可信说话人，说话人的主账号标识）。

    对话行里写各通道的原始标识；统一记忆里的话头按人记，用主账号标识对上。
    """

    if history[-1].role != "assistant":
        return [], "", {}, set()
    current                        = render_stored_message(history[-1]).strip()[: _LINE_CHARS * 3]
    lines   : list[str]            = []
    speakers: dict[int | str, str] = {}
    people  : set[str]             = set()
    for message in history[-1 - _DIALOGUE_ITEMS : -1]:
        text = render_stored_message(message).strip()[:_LINE_CHARS]
        if not text:
            continue
        if message.role == "user" and message.user_id:
            name                      = (message.name or "用户").strip() or "用户"
            speakers[message.user_id] = name
            people.add(message.person_id or scoped_owner(message.channel_id, message.user_id))
            lines.append(f"{name}<{message.user_id}>：{text}")
        elif message.role == "assistant":
            lines.append(f"{bot_name}：{text}")
    return lines, current, speakers, people


def worth_extracting(
    *,
    reply: str,
    dialogue: Sequence[str],
    open_self: Sequence[SelfEntry],
    open_loops: Sequence[OpenLoop],
    self_enabled: bool,
    loops_enabled: bool,
    state_read_due: bool,
    new_self: bool,
) -> bool:
    """没有任何可能产生记录的线索时省掉这次调用。

    打算、承诺和交差的线索每次都读；只有近况线索时，``state_read_due`` 为假就跳过。
    ``new_self`` 为假（办事回复）时只看交差和话头的线索。
    """

    if self_enabled:
        if open_self and _DONE_RE.search(reply):
            return True
        if new_self and (_COMMITMENT_CUE_RE.search(reply) or _STORY_CUE_RE.search(reply)):
            return True
        if new_self and state_read_due and _STATE_CUE_RE.search(reply):
            return True
    # ``open_loops`` 只含这段对话里说话人的话头：对方可能正在说结果，或者角色正在问。
    if loops_enabled and (open_loops or any(_TIME_CUE_RE.search(line) for line in dialogue[-4:])):
        return True
    return False


def build_messages(
    *,
    bot_name: str,
    dialogue: Sequence[str],
    reply: str,
    open_self: Sequence[SelfEntry],
    open_loops: Sequence[OpenLoop],
    now: float,
    backing: Sequence[str],
) -> list[dict[str, str]]:
    """``backing`` 是办事回复时她替对方排着的定时任务（每条一行）：只有它撑着的承诺记下。"""

    known_self  = [{"id": e.entry_id, "kind": e.kind, "text": e.text} for e in open_self]
    known_loops = [
        {
            "id"     : loop.loop_id,
            "user_id": loop.user_id,
            "title"  : loop.title,
            "due"    : format_local("%Y-%m-%dT%H:%M", loop.due_at),
        }
        for loop in open_loops
    ]
    user = "\n".join(
        [
            f"现在：{describe_now(now)}",
            "已有自我记录：" + json.dumps(known_self, ensure_ascii=False),
            "已有未完话头：" + json.dumps(known_loops, ensure_ascii=False),
            "近期对话（不含本次发言）：",
            *(dialogue or ["（无）"]),
            f"{bot_name}（本次发言）：{reply}",
            *(
                [
                    f"这条是{bot_name}办事时的回复。她替对方排着的定时任务（工具记录）：",
                    *backing,
                    "只记有上面某条定时任务撑着的承诺，说好的时间写那条的时间；近况、打算和别的承诺都不记。",
                ]
                if backing
                else []
            ),
        ]
    )
    return [
        {"role": "system", "content": _SYSTEM.format(bot_name=bot_name)},
        {"role": "user", "content": user},
    ]


def _parse_due(value: Any, now: float) -> float | None:
    text = str(value or "").strip()
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=local_datetime(now).tzinfo)
    ts = moment.timestamp()
    if not now - 2 * 86400 <= ts <= now + _LOOP_HORIZON_S:
        return None
    return ts


def _list(data: dict[str, Any], key: str) -> list[Any]:
    value = data.get(key)
    return value if isinstance(value, list) else []


def parse_result(
    raw: str,
    *,
    chat_id: str,
    source: str,
    open_self: Sequence[SelfEntry],
    open_loops: Sequence[OpenLoop],
    speakers: dict[int | str, str],
    now: float,
) -> tuple[list[dict[str, Any]], list[tuple[str, str]], list[dict[str, Any]], set[str], set[str]]:
    """校验模型输出：（新自我记录的 ``add`` 操作，结束的自我记录，新话头和改了时间的话头，结束的话头 ID，
    问过的话头 ID）。改了时间的话头带着原来的 ``id``；问过只认时间已经过了的话头。
    """

    data = parse_first_json_object(raw) or {}
    # 群里说的近况、打算和往事各会话共用；私聊里说的只留在这个私聊，那里的话常带着对方的事
    shared                      = not is_private_scope(chat_id)
    added: list[dict[str, Any]] = []
    known                       = [(f"self.{entry.kind}", entry.text) for entry in open_self]
    for item in _list(data, "self")[:_MAX_NEW_SELF]:
        if not isinstance(item, dict):
            continue
        op = new_op(
            kind        = item.get("kind"),
            text        = item.get("text"),
            hours       = item.get("hours"),
            source      = source,
            counterpart = item.get("counterpart"),
            shared      = shared,
            due_at      = _parse_due(item.get("due"), now) or 0.0,
        )
        # 同类、意思差不多的记录已经有了（“刚摸鱼”和“现在在摸鱼”），不再重复记。
        if op is not None and not any(
            kind == op["kind"] and same_topic(text, op["text"]) for kind, text in known
        ):
            added.append(op)
            known.append((op["kind"], op["text"]))

    # 讲过的往事不会“办完”，不接受结束。
    known_self_ids                       = {e.entry_id for e in open_self if e.kind != STORY}
    resolved_self: list[tuple[str, str]] = []
    for item in _list(data, "resolved_self"):
        if isinstance(item, dict) and str(item.get("id")) in known_self_ids:
            status = str(item.get("status") or "done")
            resolved_self.append((str(item.get("id")), status if status == "dropped" else "done"))

    # 别的会话记下的话头（私聊里看到的他在群里提过的事）只给模型对照，这里不改
    known_loops = {loop.loop_id: loop for loop in open_loops if loop.scope == chat_id}
    loops: list[dict[str, Any]] = []
    for item in _list(data, "loops")[:_MAX_NEW_LOOPS]:
        if not isinstance(item, dict):
            continue
        due   = _parse_due(item.get("due"), now)
        title = " ".join(str(item.get("title") or "").split())
        if due is None or not title:
            continue
        if str(item.get("id")) in known_loops:
            loops.append({"id": str(item["id"]), "title": title, "due_at": due})
            continue
        user_id = next(
            (actor for actor in speakers if str(actor) == str(item.get("user_id"))), None
        )
        if user_id is not None:
            loops.append(
                {"user_id": user_id, "user_name": speakers[user_id], "title": title, "due_at": due}
            )

    closed = {str(item) for item in _list(data, "resolved_loops") if str(item) in known_loops}
    # 问起结果是时间过了以后的事；之前聊到它（祝考试顺利）不算问过，到时候照样顺口问
    asked = {
        str(item)
        for item in _list(data, "asked_loops")
        if str(item) in known_loops and known_loops[str(item)].due_at <= now
    } - closed
    return added, resolved_self, loops, closed, asked


def _ops(
    *,
    added: Sequence[dict[str, Any]],
    resolved: Sequence[tuple[str, str]],
    loops: Sequence[dict[str, Any]],
    closed: set[str],
    asked: set[str],
    source_key: str,
    now: float,
) -> list[dict[str, Any]]:
    """把校验过的抽取结果写成统一记忆的笔记操作。"""

    ops: list[dict[str, Any]] = [{**op, "sources": [{"key": source_key}]} for op in added]
    ops.extend({"op": "close", "id": entry_id, "status": status} for entry_id, status in resolved)
    for loop in loops:
        if "id" in loop:
            ops.append(
                {
                    "op"  : "update",
                    "id"  : loop["id"],
                    "text": loop["title"],
                    "data": {"due_at": loop["due_at"]},
                }
            )
            continue
        ops.append(
            {
                "op"  : "add",
                "kind": "person.loop",
                "text": loop["title"],
                "data": {
                    "user_id"  : loop["user_id"],
                    "user_name": loop["user_name"],
                    "due_at"   : loop["due_at"],
                },
            }
        )
    ops.extend({"op": "close", "id": loop_id, "status": "done"} for loop_id in sorted(closed))
    ops.extend(
        {"op": "update", "id": loop_id, "data": {"loop": "asked", "asked_at": now}}
        for loop_id in sorted(asked)
    )
    return ops


async def extract_life_records(
    *,
    context: Any,
    state: Any,
    life_cfg: LifeConfig,
    secrets: dict[str, Any],
    llm: LLMCallConfig,
    chat_id: str,
    bot_name: str,
    history: Sequence[Any],
    source: str,
    backing: Sequence[str] = (),
) -> bool:
    """对最新一条角色发言做一次抽取并写入统一记忆；没有调用模型时返回 False。

    同一会话的抽取串行执行，后一条发言能看到前一条写入的记录。办事回复（``source`` 为 agent）
    只结掉已有自我记录，``backing`` 是这时她替对方排着的定时任务，有它撑着的承诺照样记下。
    """

    self_enabled  = life_cfg.enable_self_timeline
    loops_enabled = life_cfg.enable_open_loops and source != AGENT_SOURCE
    new_self      = source != AGENT_SOURCE
    if not (self_enabled or loops_enabled) or secrets.get("_ai") is None:
        return False
    if memory_client.capability(context) is None:
        return False
    dialogue, reply, speakers, people = _dialogue_lines(history, bot_name)
    if not reply or reply in ALL_FALLBACK_TEXTS:
        # 兜底句不是她真想说的话，不能当成近况记下来。
        return False
    async with _chat_locks.setdefault(chat_id, asyncio.Lock()):
        now        = time.time()
        data_dir   = context.data_dir
        generation = await asyncio.to_thread(get_profile_generation, data_dir, chat_id)
        # 讲过的往事也给模型看：同一件事再讲一遍不重复记。
        known_self, known_loops = await memory_client.self_records(context, chat_id)
        open_self  = known_self if self_enabled else []
        open_loops = (
            [loop for loop in known_loops if loop.user_id in people and loop.status != "closed"]
            if loops_enabled
            else []
        )
        interval       = life_cfg.self_state_extract_interval_seconds
        state_read_due = now - _last_state_read.get(chat_id, 0.0) >= interval
        if not worth_extracting(
            reply          = reply,
            dialogue       = dialogue,
            open_self      = open_self,
            open_loops     = open_loops,
            self_enabled   = self_enabled,
            loops_enabled  = loops_enabled,
            state_read_due = state_read_due,
            new_self       = new_self or bool(backing),
        ):
            return False
        _last_state_read[chat_id] = now
        try:
            raw = await chat_completions(
                route    = "reasoning",
                secrets  = secrets,
                messages = build_messages(
                    bot_name   = bot_name,
                    dialogue   = dialogue,
                    reply      = reply,
                    open_self  = open_self,
                    open_loops = open_loops,
                    now        = now,
                    backing    = () if new_self else backing,
                ),
                **llm.as_kwargs(),
            )
        except AIError:
            return True
        added, resolved, loops, closed, asked = parse_result(
            raw,
            chat_id    = chat_id,
            source     = source,
            open_self  = open_self,
            open_loops = open_loops,
            speakers   = speakers,
            now        = now,
        )
        if not self_enabled:
            added, resolved = [], []
        if not new_self:
            added = [op for op in added if backing and op["kind"] == "self.promise"]
        if not loops_enabled:
            loops, closed, asked = [], set(), set()
        # 抽取期间会话被重置时，旧对话里的记录不能写回来。
        if await asyncio.to_thread(get_profile_generation, data_dir, chat_id) != generation:
            return True
        ops = _ops(
            added      = added,
            resolved   = resolved,
            loops      = loops,
            closed     = closed,
            asked      = asked,
            source_key = memory_client.event_key(history[-1]),
            now        = now,
        )
        if ops:
            await memory_client.push_pending(context, state, chat_id, bot_name=bot_name, ops=ops)
    return True
