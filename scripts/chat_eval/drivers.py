"""把剧本送进小青的两种方式，以及单轮回放。

- 进程内（inproc）：在本进程里直接调用插件的 ``observe_message`` → ``handle_smalltalk``，模型真实
  调用，发送模拟为成功回执；``await_proactive`` 一步当场跑一次主动开口的定时检查。能逐轮记下审查
  候选、模型调用和步骤日志，适合看细节；一个剧本一个进程，插件的运行时状态互不干扰。
- 端到端（live）：用测试副本配置启动真实 ``main.py``，本进程扮演 NapCat（OneBot 正向 WS 服务端）
  推送事件、应答 ``send_*_msg`` 并分配消息 ID，走完 Core 的分发、投递回执和定时任务。数据目录、
  OneBot 地址和默认群都指向测试环境；``secrets.json`` 不动，运行用的是多一个测试管理员的副本，
  收尾时删掉。行为配置只在本次运行的临时源码副本中切换。
  ``await_message`` 一步不发消息，等她自己发来（定时任务到点后的结果、待批准项）。

两种驱动里，主动开口只发生在 ``await_proactive`` 这一步、只对这一步的会话：别的群不在这次检查里，别人
开着的私聊账本这一步先关上、完了再打开（私聊主动联系只找账本开着的人）。端到端驱动另外让主动开口在
这一步之外一直关着，Bot 自己每 20 分钟一次的定时检查不会在别的步骤里开口。
"""

from __future__ import annotations

import asyncio
import base64
import contextvars
import copy
import hashlib
import json
import logging
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
from collections.abc import Collection, Mapping, Sequence
from contextlib import AsyncExitStack
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

from core.atomic_store import atomic_write_text
from core.clock import DEFAULT_CONFIG_TIMEZONE
from core.interfaces import PluginSettingsSnapshot
from core.log import LogEvent
from core.message import (
    PluginRequest,
    configured_command_prefixes,
    extract_text,
    parse_text_command_context,
)
from core.user_schedules import UserScheduleBook

from .scenarios import BOT_ID, BOT_NAME, Suite, user_id

PROJECT_ROOT    = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG  = PROJECT_ROOT / "config" / "config.json"
DEFAULT_SECRETS = PROJECT_ROOT / "config" / "secrets.json"
BEHAVIOR_FILE   = PROJECT_ROOT / "plugins" / "xiaoqing_chat" / "config" / "xiaoqing_config.json"
PERSONA_FILE    = PROJECT_ROOT / "core" / "persona.md"
ZONE            = ZoneInfo(DEFAULT_CONFIG_TIMEZONE)
NAPCAT_PORT     = 11990
CHAT_LOGGER     = "plugins.xiaoqing_chat"
# 机器人日志里她对一个会话主动开口的那一行：``<logger>: proactive.send chat_id=<键> <字段>``，%b 处是
# 会话在节奏记录里的键（群 ``g<群号>``，私聊 ``private:<QQ号>``）。
_PROACTIVE_SEND = rb": proactive\.send chat_id=%b(?= )"
# 评测用的时区；为空时用配置文件里的。小青按这个时区的钟点过作息，见 ``set_timezone``。
_timezone_override = ""
# 只有这几种准备需要改行为配置，端到端驱动把这些剧本放到最后逐个跑。
BEHAVIOR_SETUPS = frozenset({"busy_persona", "proactive"})
# 端到端驱动里发 /mem consolidate 的测试管理员（只写进这次运行的密钥副本）。
EVAL_ADMIN_ID = 864099
# 等她主动开口的那一步用的行为配置：全天都是活跃时段，没有开口间隔和跳过后的冷却，一次检查就看得出
# 她开不开口。只许哪个会话开口由驱动在那一步设定（``proactive_window``、``held_ledgers``）。
PROACTIVE_SETUP = {
    "enabled"                 : True,
    "min_group_idle_minutes"  : 5,
    "max_group_dormant_hours" : 12,
    "min_interval_hours"      : 0,
    "max_per_group_per_day"   : 5,
    "active_hours_start"      : "00:00",
    "active_hours_end"        : "24:00",
    "retry_after_skip_minutes": 0,
}
# 进程内驱动整理和记快照之前，最多等她的后台任务（投递后的抽取等）多少秒
_SETTLE_SECONDS = 300.0


def proactive_window(target: tuple[str, int] | None) -> dict[str, Any]:
    """端到端运行里主动开口的行为配置：``target`` 为 None 时关着；等 ``target``（``("group", 群号)`` 或
    ``("private", QQ号)``）开口的那一步打开、只许它开口：群是只放这个群，私聊是每个群当天的次数上限为 0。
    私聊里找谁由账本开关定，见 ``held_ledgers``。"""

    if target is None:
        return {**PROACTIVE_SETUP, "enabled": False}
    if target[0] == "group":
        return {**PROACTIVE_SETUP, "group_ids": [target[1]]}
    return {**PROACTIVE_SETUP, "max_per_group_per_day": 0}


def held_ledgers(ledgers_on: Collection[str], target: tuple[str, int]) -> list[str]:
    """等 ``target`` 开口的那一步要先关上的账本：开着的、别人的私聊账本（``ledgers_on`` 里的 ``u<QQ号>``）。

    私聊主动联系只找账本开着的人，这一步完了再打开。群的账本不用关：别的群不在这次检查里。
    """

    own = f"u{target[1]}" if target[0] == "private" else ""
    return [scope for scope in ledgers_on if scope.startswith("u") and scope != own]


def set_timezone(name: str | None) -> None:
    """让这次评测里的小青按 ``name`` 时区的钟点过日子。

    评测跑在真实时钟上：上海的凌晨开跑，她按作息在睡觉，插话变少、回复犯困，分数没法和白天的
    比。换一个此刻是白天的时区（比如 ``UTC``），预置数据的日期和 Bot 配置一起跟着换。
    剧本里图书馆闭馆海报的日期例外：它在 ``scenarios`` 导入时就按上海时区定下，不跟着换。
    """

    global ZONE, _timezone_override
    if name:
        ZONE               = ZoneInfo(name)
        _timezone_override = name


# 进程内驱动把墙钟往后拨了多少秒（``elapse`` 一步累加），和没拨过的墙钟
_clock_offset = 0.0
_real_time    = time.time


def advance_clock(hours: float) -> None:
    """把这个进程的墙钟往后拨 ``hours`` 小时：之后插件和驱动读到的 ``time.time()`` 都晚这么多（进程内驱动
    一个剧本一个进程，不影响别的剧本）。``datetime.now()`` 不跟着走（统一记忆整理按它记日期），拨几个小时
    只在跨午夜时差出一天。"""

    global _clock_offset
    _clock_offset += hours * 3600
    time.time = lambda: _real_time() + _clock_offset


def load_config() -> dict[str, Any]:
    """本机的 ``config.json`` 原样读出。"""

    return json.loads(DEFAULT_CONFIG.read_text(encoding="utf-8"))  # type: ignore[no-any-return]


def load_secrets() -> dict[str, Any]:
    """本机的 ``secrets.json`` 原样读出。"""

    return json.loads(DEFAULT_SECRETS.read_text(encoding="utf-8"))  # type: ignore[no-any-return]


def _eval_config() -> dict[str, Any]:
    """评测用的配置：沿用本机的模型和路由，去掉只属于部署的覆盖。

    部署配置优先于仓库里的默认值；评测要测的是仓库里的行为，所以小青只留模型路由，各插件的
    定时目标（``schedules``）也不带进来，剧本需要的行为由驱动自己设置。
    """

    config = load_config()
    config.pop("persona_file", None)
    plugins = config.get("plugins")
    if isinstance(plugins, dict):
        for name, section in list(plugins.items()):
            if not isinstance(section, dict):
                continue
            section.pop("schedules", None)
            if name == "xiaoqing_chat":
                plugins[name] = {key: section[key] for key in ("ai",) if key in section}
    if _timezone_override:
        config["timezone"] = _timezone_override
    return config


def redact_secrets(text: str) -> str:
    """结果文件里不留凭据：Bearer 令牌和 key=value 形式的密钥换成占位。"""

    text = str(text or "")
    text = re.sub(r"Bearer\s+[A-Za-z0-9._-]+", "Bearer [REDACTED]", text)
    text = re.sub(
        r"(api[_-]?key|token|secret|password)\s*[:=]\s*\S+",
        r"\1=[REDACTED]",
        text,
        flags=re.I,
    )
    return text[:800]


def make_ai_service(
    session: Any, config: dict[str, Any], secrets: dict[str, Any], plugin_name: str
) -> Any:
    """按 ``plugin_name`` 的路由配置直连模型的 AI 能力，和 Core 交给插件的是同一种 ``AIService``。"""

    from core.ai import (
        complete_configured_route,
        list_configured_models,
        transcribe_configured_route,
    )
    from core.capabilities import AIService

    async def complete(**kwargs: Any) -> Any:
        return await complete_configured_route(
            session=session, config=config, secrets=secrets, plugin_name=plugin_name, **kwargs
        )

    def list_models(**kwargs: Any) -> Any:
        return list_configured_models(
            config=config, secrets=secrets, plugin_name=plugin_name, **kwargs
        )

    async def transcribe(**kwargs: Any) -> str:
        return await transcribe_configured_route(
            session=session, config=config, secrets=secrets, plugin_name=plugin_name, **kwargs
        )

    return AIService(complete, list_models, transcribe)


def make_plugin_context(
    *,
    session: Any,
    config: dict[str, Any],
    secrets: dict[str, Any],
    data_dir: Path,
    user_id: int,
    group_id: int | None,
    request_id: str,
    plugin_name: str = "xiaoqing_chat",
) -> Any:
    """进程内驱动用的插件上下文：模型真实调用，发送一律记为成功。

    和生产上下文一样，插件只拿得到 AI 路由能力，读不到统一密钥。
    """

    from core.delivery import receipt_from_action
    from core.interfaces import PluginCapabilities

    async def send_action(action: dict[str, Any]) -> bool:
        receipt = receipt_from_action(action)
        if receipt is not None:
            await receipt.record(True)
        return True

    return SimpleNamespace(
        config=config,
        get_settings_snapshot=lambda: PluginSettingsSnapshot(config=config, secrets={}, revision=0),
        secrets={},
        capabilities=PluginCapabilities(ai=make_ai_service(session, config, secrets, plugin_name)),
        plugin_name      = plugin_name,
        plugin_dir       = PROJECT_ROOT / "plugins" / plugin_name,
        data_dir         = data_dir,
        http_session     = session,
        send_action      = send_action,
        current_user_id  = user_id,
        current_group_id = group_id,
        request_id       = request_id,
        state            = {},
        # 评测里 Core 不给回调限时
        callback_deadline=lambda: None,
    )


# ── 事件与记录 ──────────────────────────────────────────────────────────


async def respond(chat: Any, event: dict[str, Any], context: Any) -> Any:
    """复用 Core 的前缀和名称解析，让观察和回复收到同一份规范化输入。"""

    parsed = parse_text_command_context(
        extract_text(event["message"]),
        event,
        bot_name = BOT_NAME,
        prefixes = configured_command_prefixes(context.get_settings_snapshot().config),
        self_id  = str(BOT_ID),
    )
    request = PluginRequest(text=parsed.clean_text, event=event)
    await chat.observe_message(request, context)
    if parsed.is_only_bot_name:
        return await chat.call_bot_name_only(request, context)
    return await chat.handle_smalltalk(request, context)


def build_event(
    item: dict[str, Any],
    *,
    group_id: int | None,
    message_id: int,
    fixtures: Path,
    last_bot_id: int | None,
    suite_index: int = 0,
) -> dict[str, Any]:
    """一条剧本消息对应的 OneBot 消息事件；``group_id`` 为 None 时是私聊。"""

    uid                         = user_id(item["speaker"], suite_index)
    shown_name                  = item.get("nick") or item["speaker"]
    parts: list[dict[str, Any]] = []
    if item["quote"] == "bot" and last_bot_id is not None:
        parts.append({"type": "reply", "data": {"id": str(last_bot_id)}})
    if item["at"] == "bot":
        parts.append({"type": "at", "data": {"qq": str(BOT_ID), "name": BOT_NAME}})
    elif item["at"]:
        parts.append(
            {
                "type": "at",
                "data": {"qq": str(user_id(item["at"], suite_index)), "name": item["at"]},
            }
        )
    if item["text"]:
        parts.append({"type": "text", "data": {"text": item["text"]}})
    if item["media"]:
        if item["media"] == "broken":
            encoded = "invalid-image-payload"
        else:
            encoded = base64.b64encode((fixtures / item["media"]).read_bytes()).decode("ascii")
        parts.append({"type": item["kind"], "data": {"file": "base64://" + encoded}})
    if item["face"]:
        parts.append({"type": "face", "data": {"id": item["face"]}})
    at_name = BOT_NAME if item["at"] == "bot" else item["at"]
    event   = {
        "post_type"  : "message",
        "time"       : int(time.time() - float(item.get("hours_ago") or 0.0) * 3600),
        "self_id"    : BOT_ID,
        "user_id"    : uid,
        "message_id" : message_id,
        "message"    : parts,
        "raw_message": (f"@{at_name} " if at_name else "") + item["text"],
        "font"       : 0,
    }
    if group_id is None:
        event.update(
            message_type = "private",
            sub_type     = "friend",
            sender       = {"user_id": uid, "nickname": shown_name},
        )
    else:
        event.update(
            message_type = "group",
            sub_type     = "normal",
            group_id     = group_id,
            message_seq  = message_id,
            sender       = {
                "user_id" : uid,
                "nickname": shown_name,
                "card"    : shown_name,
                "role"    : "member",
            },
        )
    return event


def new_row(run: str, suite: str, index: int, episode: int, item: dict[str, Any]) -> dict[str, Any]:
    """一步的记录；``chat``（这一步在私聊还是群里）由驱动算出会话后填上。"""

    keys = ("speaker", "text", "expect", "media", "kind", "face", "at", "quote", "tag")
    return {
        "run"    : run,
        "suite"  : suite,
        "index"  : index,
        "episode": episode,
        **{key: item[key] for key in keys},
        "nick"       : item.get("nick") or "",
        "forbid"     : item.get("forbid") or [],
        "expect_any" : item.get("expect_any") or [],
        "online"     : item.get("online") or "",
        "started_utc": datetime.now(UTC).isoformat(),
        "checks"     : [],
        "calls"      : [],
        "steps"      : [],
        "emissions"  : [],
        "errors"     : [],
    }


def append_row(path: Path, row: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")


def segments_of(message: Any) -> list[dict[str, Any]]:
    if isinstance(message, str):
        return [{"type": "text", "data": {"text": message}}]
    return [segment for segment in message or () if isinstance(segment, dict)]


def bubble_text(segments: list[dict[str, Any]]) -> str:
    return "".join(
        str(segment.get("data", {}).get("text", ""))
        for segment in segments
        if segment.get("type") == "text"
    ).strip()


def _print_case(run_name: str, index: int, **fields: Any) -> None:
    """每轮结束打一行 JSON 进度，进程内驱动写进 ``<剧本>.log``。"""

    line = {"case": f"{run_name}.{index:02d}", **fields}
    print(json.dumps(line, ensure_ascii=False), flush=True)


def record_step(
    output: Path, row: dict[str, Any], run_name: str, index: int, field: str, result: str
) -> None:
    """不是消息的一步（``consolidate`` 整理、``snapshot`` 快照）没有回复：结果记进 ``row[field]``，写一行记录。"""

    row[field]            = result
    row["reply_segments"] = []
    append_row(output, row)
    _print_case(run_name, index, **{field: result[:200]})


def record_turn(output: Path, row: dict[str, Any], run_name: str, index: int, shown: str) -> None:
    """一轮收尾：写一行记录，进度里带上这句话和她的回复（``shown``）。"""

    append_row(output, row)
    _print_case(run_name, index, **{"in": row["text"][:30], "out": shown[:80]})


def seed_data(
    chat_data: Path,
    memory_dir: Path,
    setup: tuple[str, ...],
    *,
    group_id: int | None,
    suite_index: int = 0,
) -> None:
    """开跑前预置的数据：昨天的生活、阿梨 5 小时前到期的考试。"""

    now = datetime.now(ZONE)
    if "seed_yesterday" in setup:
        days = chat_data / "life" / "days"
        yesterday = (now - timedelta(days=1)).strftime("%Y-%m-%d")
        days.mkdir(parents=True, exist_ok=True)
        (days / f"{yesterday}.json").write_text(
            json.dumps(
                {
                    "day"         : yesterday,
                    "generated_at": now.timestamp() - 86400,
                    "events"      : [
                        {"at": "08:10", "text": "大物实验测的数据全歪了，约了下午重做"},
                        {"at": "12:20", "text": "食堂二楼糖醋里脊终于没卖完"},
                        {"at": "22:40", "text": "熄灯后补了两集芙莉莲"},
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    if "seed_exam_loop" in setup and group_id is not None:
        from plugins.xiaoqing_memory.model import Note
        from plugins.xiaoqing_memory.store import MemoryStore

        scope = f"g{group_id}"
        uid   = user_id("阿梨", suite_index)
        due   = now.timestamp() - 5 * 3600
        note  = Note(
            id          = "nseed0001",
            kind        = "person.loop",
            scope       = scope,
            subject     = f"person:{uid}",
            text        = "数电期末考试",
            data        = {"user_id": uid, "user_name": "阿梨", "due_at": due, "loop": "open"},
            observed_at = due - 86400,
            created_at  = due - 86400,
            expires_at  = due + 7 * 86400,
        )
        MemoryStore(memory_dir).put_notes(scope, [note])


def _seed_episode(item: dict[str, Any], index: int, *, at: float, day: str) -> dict[str, Any]:
    return {
        "id"          : f"seed{index:02d}",
        "at"          : at,
        "day"         : day,
        "activity"    : "hot_scroll",
        "source"      : item["source"],
        "item_id"     : f"bili:{900 + index}",
        "title"       : item["title"],
        "reaction"    : item["reaction"],
        "feeling"     : item["feeling"],
        "share"       : item["share"],
        "topics"      : item["topics"],
        "term_keys"   : [],
        "thread_id"   : "",
        "gist"        : item["gist"],
        "uploader"    : item["uploader"],
        "url"         : item["url"],
        "duration_s"  : 0,
        "dense_moment": "",
    }


def _seed_meme(life_dir: Path, approved_at: float) -> dict[str, Any]:
    """一张她在评论区收的、已经通过判定的反应梗图（画的是一只瞪大眼睛的猫）。"""

    from io import BytesIO

    from PIL import Image, ImageDraw

    image  = Image.new("RGB", (240, 240), (250, 244, 230))
    canvas = ImageDraw.Draw(image)
    canvas.ellipse((40, 60, 200, 210), fill=(70, 70, 70))
    canvas.polygon([(50, 90), (70, 30), (100, 70)], fill=(70, 70, 70))
    canvas.polygon([(190, 90), (170, 30), (140, 70)], fill=(70, 70, 70))
    for x in (85, 155):
        canvas.ellipse((x - 22, 105, x + 22, 150), fill=(255, 255, 255))
        canvas.ellipse((x - 8, 118, x + 8, 136), fill=(0, 0, 0))
    canvas.ellipse((108, 165, 132, 190), fill=(200, 80, 90))
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    payload = buffer.getvalue()
    sha     = hashlib.sha256(payload).hexdigest()
    (life_dir / "memes").mkdir(parents=True, exist_ok=True)
    (life_dir / "memes" / f"{sha}.png").write_bytes(payload)
    return {
        sha: {
            "sha256"       : sha,
            "ext"          : ".png",
            "label"        : "猫猫震惊",
            "description"  : "一只黑猫瞪圆眼睛张着嘴，一脸震惊",
            "visible_text" : "",
            "emotion_tags" : ["震惊", "无语"],
            "usage"        : "对方说了离谱或难以置信的事时发",
            "status"       : "ready",
            "created_at"   : approved_at,
            "approved_at"  : approved_at,
            "last_exported": 0.0,
        }
    }


def seed_online_life(life_dir: Path) -> None:
    """用确定的经历 / 词条 / 小课题 / 快照预置 xiaoqing_life 的隔离数据目录；时间戳相对现在。

    今天的经历均匀落在今天换日（她的一天从 ``DAY_ROLLOVER_HOUR`` 点算起）到现在之间，昨天的落在昨天
    的整点，所以“今天 / 昨天”的说法总是对得上；换日之前开跑时，从 0 点排起。
    """

    from plugins.xiaoqing_life.days import DAY_ROLLOVER_HOUR

    from .scenarios import ONLINE_LIFE_SEED as seed

    now = datetime.now(ZONE)
    today = now.replace(hour=0, minute=1, second=0, microsecond=0)
    if now.hour >= DAY_ROLLOVER_HOUR:
        today = today.replace(hour=DAY_ROLLOVER_HOUR)
    span                           = max(60.0, (now - today).total_seconds())
    episodes: list[dict[str, Any]] = []
    for n, item in enumerate(seed["today"]):
        at = today.timestamp() + span * (0.35 + 0.4 * n) * 0.9
        episodes.append(_seed_episode(item, n, at=at, day=now.strftime("%Y-%m-%d")))
    yesterday = now - timedelta(days=1)
    for n, item in enumerate(seed["yesterday"], start=len(episodes)):
        moment = yesterday.replace(hour=item["hour"], minute=20, second=0, microsecond=0)
        episodes.append(
            _seed_episode(item, n, at=moment.timestamp(), day=moment.strftime("%Y-%m-%d"))
        )
    # 这几天朋友请她看、各有一刻触动了她的视频：不在“这两天刷了啥”的范围里，由触动给出。
    resonances: list[dict[str, Any]] = []
    for n, item in enumerate(seed["felt"], start=len(episodes)):
        seen_at = (now - timedelta(days=item["days_ago"])).replace(hour=20, minute=10, second=0)
        episode = {
            **_seed_episode(
                {**item, "feeling": "like", "share": False, "source": "bili_video"},
                n,
                at  = seen_at.timestamp(),
                day = seen_at.strftime("%Y-%m-%d"),
            ),
            "activity" : "requested_watch",
            "resonance": item["resonance"],
            "video"    : item["video"],
        }
        episodes.append(episode)
        resonances.append(
            {
                "id"        : f"rseed{n:02d}",
                "at"        : seen_at.timestamp(),
                "episode_id": episode["id"],
                "item_id"   : episode["item_id"],
                "title"     : item["title"],
                "uploader"  : item["uploader"],
                "url"       : item["url"],
                **item["resonance"],
                "moment"   : "",
                "share"    : False,
                "topics"   : item["topics"],
                "reflected": True,
                "last_used": 0.0,
            }
        )
    # 睡前从第一个里留下、第二天睡前又留下的同一个意思：在不同的两天留下过，是生效的心得
    first  = resonances[0]
    growth = {
        "id"        : "gseed01",
        "text"      : seed["growth"],
        "sources"   : [first["id"]],
        "titles"    : [first["title"]],
        "created_at": first["at"] + 3 * 3600,
        "updated_at": first["at"] + 3 * 3600 + 86400,
        "times"     : 2,
    }
    term = seed["term"]
    key  = "".join(ch for ch in term["term"] if ch.isalnum())
    life_dir.mkdir(parents=True, exist_ok=True)

    def dump(name: str, value: Any) -> None:
        (life_dir / f"{name}.json").write_text(
            json.dumps(value, ensure_ascii=False), encoding="utf-8"
        )

    dump("episodes", episodes)
    dump("resonances", resonances)
    dump("growth", [growth])
    dump("memes", _seed_meme(life_dir, now.timestamp() - 86400))
    dump(
        "terms",
        {
            key: {
                **term,
                "status"        : "known",
                "verified"      : True,
                "sources"       : ["baike:x", "bili:1"],
                "first_seen"    : now.timestamp() - 5 * 86400,
                "last_seen"     : now.timestamp() - 3600,
                "last_suggested": 0.0,
            }
        },
    )
    dump(
        "threads",
        [
            {
                "id"          : "tseed01",
                "title"       : seed["thread"]["title"],
                "why"         : seed["thread"]["why"],
                "next_query"  : seed["thread"]["next_query"],
                "status"      : "open",
                "steps"       : 1,
                "empty_streak": 0,
                "notes"       : [{"episode_id": "seed01", "note": "三脚架要稳"}],
                "takeaway"    : "",
                "created_at"  : now.timestamp() - 86400,
                "updated_at"  : now.timestamp() - 7200,
            }
        ],
    )
    dump(
        "snapshots",
        [
            {
                "topic"         : "天文摄影",
                "tier"          : 2,
                "stage"         : "repeated",
                "evidence_count": 3,
                "liked"         : 3,
                "since"         : now.timestamp() - 9 * 86400,
                "until"         : now.timestamp() - 3600,
                "created_at"    : now.timestamp() - 3600,
                "text"          : seed["snapshot"],
            }
        ],
    )


class LifeBridge:
    """把 xiaoqing_life 的服务回调接成聊天侧的 ``capabilities.life_context``（进程内直调）。"""

    def __init__(self, context: Any) -> None:
        self.context = context

    async def turn_context(self, payload: dict[str, Any]) -> Any:
        from plugins.xiaoqing_life import main as life_main

        return await life_main.turn_context(dict(payload), self.context)

    async def export_memes(self, payload: dict[str, Any]) -> Any:
        from plugins.xiaoqing_life import main as life_main

        return await life_main.export_memes(dict(payload), self.context)


def make_life_bridge(config: dict[str, Any], life_dir: Path) -> LifeBridge:
    """隔离配置里启用 xiaoqing_life，路由沿用 xiaoqing_chat 的；数据目录就是预置过的那个。"""

    cfg                      = copy.deepcopy(config)
    plugins                  = cfg.setdefault("plugins", {})
    chat_ai                  = plugins.get("xiaoqing_chat", {}).get("ai", {})
    plugins["xiaoqing_life"] = {"enabled": True, "ai": chat_ai}
    snapshot = PluginSettingsSnapshot(config=cfg, secrets={}, revision=0)
    context = SimpleNamespace(
        data_dir              = life_dir,
        state                 = {},
        get_settings_snapshot = lambda: snapshot,
        http_session          = None,
        capabilities=SimpleNamespace(ai=None),
    )
    return LifeBridge(context)


class MemoryBridge:
    """统一记忆的进程内桥：和 Core 一样把调用方名字与主体范围写进载荷，回调直接调插件入口。"""

    def __init__(self, context: Any) -> None:
        self.context = context

    def service(self, caller: str, scope: str) -> Any:
        from core.capabilities import MEMORY_METHODS, MemoryService
        from plugins.xiaoqing_memory import main as memory_main

        def method(name: str) -> Any:
            async def invoke(payload: dict[str, Any]) -> Any:
                return await getattr(memory_main, name)(dict(payload), self.context)

            return invoke

        return MemoryService(
            caller,
            "user" if scope else "system",
            scope,
            {name: method(name) for name in MEMORY_METHODS},
        )

    async def consolidate(self) -> str:
        from plugins.xiaoqing_memory import main as memory_main

        runtime = memory_main.get_runtime(self.context)
        cfg     = memory_main.load_memory_config(self.context)
        return str(await memory_main.consolidate_now(self.context, runtime, cfg, ""))

    async def close(self) -> None:
        from plugins.xiaoqing_memory import main as memory_main

        await memory_main.shutdown(self.context)


def make_memory_bridge(
    session: Any, config: dict[str, Any], secrets: dict[str, Any], memory_dir: Path
) -> MemoryBridge:
    context = make_plugin_context(
        session     = session,
        config      = config,
        secrets     = secrets,
        data_dir    = memory_dir,
        user_id     = 0,
        group_id    = None,
        request_id  = "memory",
        plugin_name = "xiaoqing_memory",
    )
    return MemoryBridge(context)


def seed_memory(memory_dir: Path, suite_name: str, group_index: int, user_index: int = 0) -> None:
    """把剧本预置的旧对话写进统一记忆的事件日志（几天前说的），随后由剧本里的整理步骤处理。

    ``group_index`` 决定剧本的群号，``user_index`` 决定群友的 QQ 号（进程内驱动的群友号码不分剧本）。
    带 ``kind`` 的条目直接写为统一记忆笔记，带 ``due_hours`` 的承诺记录约定时刻。
    """

    from plugins.xiaoqing_memory.ops import apply_record
    from plugins.xiaoqing_memory.scopes import Caller
    from plugins.xiaoqing_memory.store import MemoryStore

    from .scenarios import MEMORY_SEED

    items = MEMORY_SEED.get(suite_name) or []
    if not items:
        return
    store                                     = MemoryStore(memory_dir)
    caller                                    = Caller("xiaoqing_chat", "system", "")
    now                                       = time.time()
    by_scope: dict[str, list[dict[str, Any]]] = {}
    owner                                     = ""  # 私聊条目记在谁的私聊里：最近一个说话的人
    for offset, item in enumerate(items):
        speaker = item["speaker"]
        if item["where"] in ("group", "group2"):
            # group2 是剧本第二段（换到的那个群）。
            scope = f"g{suite_group(group_index, 0 if item['where'] == 'group' else 1)}"
        else:
            owner = speaker if speaker != "bot" else owner
            scope = f"u{user_id(owner, user_index)}"
        ts = now - float(item["days"]) * 86400 + offset * 30
        if item.get("kind"):
            note = _seed_note(item, f"seed:{suite_name}:{offset}", scope, ts, user_index, now)
            store.put_notes(scope, [note])
            continue
        if speaker == "bot":
            event = {
                "kind"  : "message",
                "ts"    : ts,
                "actor" : {"role": "assistant", "name": BOT_NAME},
                "origin": "self",
                "text"  : item["text"],
                "key"   : f"seed:{suite_name}:{offset}",
            }
        else:
            event = {
                "kind": "message",
                "ts": ts,
                "actor": {"role": "user", "user_id": user_id(speaker, user_index), "name": speaker},
                "origin": "user",
                "text": item["text"],
                "key": f"seed:{suite_name}:{offset}",
            }
        by_scope.setdefault(scope, []).append(event)
    for scope, events in by_scope.items():
        apply_record(store, {"scope": scope, "events": events}, caller, scope)


def _seed_note(item: dict[str, Any], key: str, scope: str, ts: float, user_index: int, now: float):
    """构造剧本已经知道的事实和承诺，保留原来的观察时间。"""
    from plugins.xiaoqing_memory.model import Note, new_note_id

    promise              = item["kind"] == "self.promise"
    data: dict[str, Any] = (
        {"counterpart": item["speaker"], "origin_scope": scope}
        if promise
        else {"name": item["speaker"]}
    )
    if "due_hours" in item:
        data["due_at"] = now + float(item["due_hours"]) * 3600
    return Note(
        id          = new_note_id(key),
        kind        = item["kind"],
        scope       = scope,
        text        = item["text"],
        data        = data,
        subject     = "self" if promise else f"person:{user_id(item['speaker'], user_index)}",
        origin      = "self" if promise else "user",
        observed_at = ts,
        created_at  = now,
        expires_at  = ts + float(item.get("expires_days") or 7) * 86400 if promise else 0,
    )


def turn_group(suite: Suite, item: dict[str, Any], group: int | None) -> int | None:
    """这一条在哪儿说：剧本的群，或者（``chat=private``）说话人和她的私聊。"""

    if item.get("chat") == "private":
        return None
    if item.get("chat") == "group":
        return group
    return None if suite.chat == "private" else group


def suite_group(suite_index: int, episode: int) -> int:
    return 978_000 + suite_index * 20 + episode


def chat_groups(suite: Suite, suite_index: int) -> list[int]:
    """剧本里有人说话的群，按段的顺序：打开主动开口的剧本把它们设为默认群和允许开口的群。"""

    found = (
        turn_group(suite, item, suite_group(suite_index, episode))
        for episode, turns in enumerate(suite.episodes)
        for item in turns
    )
    return list(dict.fromkeys(group for group in found if group is not None))


def _ledger_scope(book: dict[str, Any], group_index: int, user_index: int) -> str:
    """``COMPANION_SEED`` 里一本账的范围：某个人的私聊，或剧本某一段的群。"""

    if "episode" in book:
        return f"g{suite_group(group_index, book['episode'])}"
    return f"u{user_id(book['speaker'], user_index)}"


def companion_on(suite_name: str, group_index: int, user_index: int = 0) -> list[str]:
    """剧本里开着的账本（``COMPANION_SEED`` 里 ``on`` 为真的），写进 xiaoqing_companion 的 ``default_on``。"""

    from .scenarios import COMPANION_SEED

    return [
        _ledger_scope(book, group_index, user_index)
        for book in COMPANION_SEED.get(suite_name) or ()
        if book["on"]
    ]


def pendo_days(suite_name: str) -> dict[str, dict[str, Any]]:
    """剧本里各人今天的日程与待办负荷（``PENDO_DAY_SEED``），写成 ``pendo.day_summary`` 的答复、以进程内
    驱动的私聊范围为键：日程的钟点按此刻往后数 ``in_minutes`` 分钟换算，``next_event_in_minutes`` 是最近的
    那一项。"""

    from .scenarios import PENDO_DAY_SEED

    now = datetime.now(ZONE)
    return {
        f"u{user_id(day['speaker'])}": {
            "date"       : now.date().isoformat(),
            "event_count": day["event_count"],
            "upcoming"   : [
                {
                    "time" : f"{now + timedelta(minutes=item['in_minutes']):%H:%M}",
                    "title": item["title"],
                }
                for item in day["upcoming"]
            ],
            "open_tasks"           : day["open_tasks"],
            "overdue_tasks"        : day["overdue_tasks"],
            "busy_now"             : day["busy_now"],
            "next_event_in_minutes": min(
                (item["in_minutes"] for item in day["upcoming"]), default=None
            ),
        }
        for day in PENDO_DAY_SEED.get(suite_name) or ()
    }


class CompanionBridge:
    """xiaoqing_companion 的进程内桥：和 Core 一样把调用方名字写进载荷，回调直接调插件入口。

    ``default_on`` 是配置里默认开着的账本范围；账本存在 ``data_dir/ledgers``。``days`` 不为空时给账本接上
    假的 Pendo：``pendo.day_summary`` 按范围答 ``days`` 里的那一份（见 ``pendo_days``），为空时 Pendo 不在。
    """

    def __init__(
        self, data_dir: Path, default_on: Sequence[str], days: dict[str, dict[str, Any]]
    ) -> None:
        from core.capabilities import PendoDaySummaryService
        from core.interfaces import PluginCapabilities

        async def day_summary(payload: dict[str, Any]) -> dict[str, Any] | None:
            return days.get(payload["scope"])

        snapshot = PluginSettingsSnapshot(
            config   = {"plugins": {"xiaoqing_companion": {"default_on": list(default_on)}}},
            secrets  = {},
            revision = 0,
        )
        self.context = SimpleNamespace(
            data_dir              = data_dir,
            get_settings_snapshot = lambda: snapshot,
            capabilities          = PluginCapabilities(
                pendo_day_summary=PendoDaySummaryService(day_summary) if days else None
            ),
        )

    def service(self, caller: str) -> Any:
        """``caller`` 这个插件拿到的账本能力；每项方法按插件清单里 ``companion.<方法>`` 登记的回调去调。"""

        from core.capabilities import COMPANION_METHODS, CompanionService
        from plugins.xiaoqing_companion import main as companion_main

        manifest  = PROJECT_ROOT / "plugins" / "xiaoqing_companion" / "plugin.json"
        callbacks = {
            entry["name"].removeprefix("companion."): entry["callback"]
            for entry in json.loads(manifest.read_text(encoding="utf-8"))["services"]
        }

        def method(name: str) -> Any:
            async def invoke(payload: dict[str, Any]) -> Any:
                return await getattr(companion_main, callbacks[name])(dict(payload), self.context)

            return invoke

        return CompanionService(caller, {name: method(name) for name in COMPANION_METHODS})

    def switch(self, scopes: Collection[str], on: bool) -> None:
        """开关这几本账，和有人发 ``/companion on|off`` 一样；收件箱和说过的素材不动。"""

        from plugins.xiaoqing_companion import ledger

        for scope in scopes:
            ledger.switch(self.context.data_dir / "ledgers", scope, on, time.time())

    async def offer(self, scope: str, item: dict[str, Any], fixtures: Path) -> dict[str, Any]:
        """经 ``companion.offer`` 把剧本里的一件素材（写法见 ``COMPANION_SEED``）递进 ``scope`` 这本账，调用方
        是素材的来源插件；``media`` 的 ``file`` 换成 ``fixtures`` 里那张图的完整路径。返回账本的答复。"""

        payload = {
            "scope"     : scope,
            "kind"      : item["kind"],
            "title"     : item["title"],
            "dedupe_key": item["title"],
            **{key: item[key] for key in ("detail", "importance", "tags") if key in item},
        }
        if "due_hours" in item:
            payload["due_at"] = time.time() + float(item["due_hours"]) * 3600
        if "media" in item:
            payload["media"] = {
                "path"   : str(fixtures / item["media"]["file"]),
                "caption": item["media"]["caption"],
            }
        return await self.service(item["source"]).offer(payload) or {}

    async def seed(
        self, suite_name: str, fixtures: Path, group_index: int, user_index: int = 0
    ) -> list[dict[str, Any]]:
        """把剧本预置的素材（``COMPANION_SEED``）递进各本账；返回每条收没收下。"""

        from .scenarios import COMPANION_SEED

        results: list[dict[str, Any]] = []
        for book in COMPANION_SEED.get(suite_name) or ():
            scope = _ledger_scope(book, group_index, user_index)
            for item in book["offers"]:
                answer = await self.offer(scope, item, fixtures)
                results.append({"scope": scope, "title": item["title"], **answer})
        return results


def snapshot_text(
    memory_dir: Path,
    companion_dir: Path | None,
    scope: str,
    default_on: Collection[str],
    schedules: Path | None = None,
) -> str:
    """这时统一记忆和账本里关于会话 ``scope`` 的内容，一行一件，给 ``snapshot`` 一步的检查和评审实录用：

    - 这个范围里每张页面的每一行：``<称呼> · <小节>：<这一行>``，后面是它依据的笔记里的原话；
    - 她在这里答应的事（还有效的，和办完或作罢的）：``她答应的事：…（说好的时间：…）``，没说时间的写
      “没说时间”，提起过的加“已经提起过”，办完或作罢的加“已经结掉”；
    - 还有效的人物偏好笔记（``person.pref``，比如推开素材时对方说的偏好）：``她记下的偏好：…``；
    - ``companion_dir`` 不为 None 时是账本：``账本：开着/关着``，每件素材“还没说”或“说过”（说过之后
      有人接话的加“有人接”，推开的加“推开”）。说过的素材只留了去重键，预置的去重键就是标题；
    - ``schedules`` 是 Core 的用户日程表（私聊时）：这个人排着的每条 ``定时任务：…（下次：…）``。
    """

    from plugins.xiaoqing_companion import ledger
    from plugins.xiaoqing_companion.config import CompanionConfig
    from plugins.xiaoqing_memory.model import SECTION_TITLES
    from plugins.xiaoqing_memory.store import MemoryStore

    now              = time.time()
    store            = MemoryStore(memory_dir)
    notes            = store.notes(scope)
    lines: list[str] = []
    for page in store.pages(scope).values():
        who = page.names[0] if page.names else page.subject
        for section, items in page.sections.items():
            for line in items:
                quotes = "；".join(
                    f"“{notes[note_id].quote}”"
                    for note_id in line.note_ids
                    if note_id in notes and notes[note_id].quote
                )
                lines.append(
                    f"{who} · {SECTION_TITLES[section]}：{line.text}"
                    + (f"（原话：{quotes}）" if quotes else "")
                )
    for note in notes.values():
        if note.kind == "person.pref" and note.is_active(now):
            lines.append(f"她记下的偏好：{note.text}")
        closed = note.status in ("done", "dropped")
        if note.kind != "self.promise" or not (closed or note.is_active(now)):
            continue
        due  = float(note.data.get("due_at") or 0)
        when = (
            f"说好的时间：{datetime.fromtimestamp(due, ZONE):%m月%d日 %H:%M}" if due else "没说时间"
        )
        said = "，已经提起过" if note.data.get("loop") == "asked" else ""
        lines.append(f"她答应的事：{note.text}（{when}{said}{'，已经结掉' if closed else ''}）")
    if companion_dir is not None:
        book = ledger.read(companion_dir / "ledgers", scope, now)
        on = ledger.is_on(book, scope, CompanionConfig(default_on=frozenset(default_on)))
        lines.append(f"账本：{'开着' if on else '关着'}")
        lines.extend(f"账本素材「{offer['title']}」：还没说" for offer in book["inbox"])
        lines.extend(
            f"账本素材「{said['dedupe_key']}」：说过"
            + ("，有人接" if said["engaged"] else "")
            + ("，推开" if said["declined"] else "")
            for said in book["spoken"]
        )
    if schedules is not None and scope.startswith("u"):
        lines.extend(
            f"定时任务：{entry['task']}"
            f"（下次：{datetime.fromtimestamp(entry['next_run_at'], ZONE):%m月%d日 %H:%M}）"
            for entry in UserScheduleBook(schedules).entries(int(scope[1:]))
        )
    return "\n".join(lines)


# ── 进程内驱动 ──────────────────────────────────────────────────────────


class _RowLogHandler(logging.Handler):
    """把聊天插件这一轮记下的 ``LogEvent`` 分类记进当前轮次：步骤、读图结果、告警。

    只收 ``current_row`` 指向本轮的记录：前几轮留下的后台任务带着它们自己那一轮的值，
    这时记的日志不算进本轮。
    """

    def __init__(
        self, row: dict[str, Any], current_row: contextvars.ContextVar[dict[str, Any] | None]
    ) -> None:
        super().__init__(logging.INFO)
        self.row         = row
        self.current_row = current_row

    def emit(self, record: logging.LogRecord) -> None:
        event = record.msg
        if not isinstance(event, LogEvent) or self.current_row.get() is not self.row:
            return
        entry = {"step": event.name, **event.fields}
        if event.name.startswith("media."):
            # 读图结果单独记下，排查回复和图上内容对不上时用。
            self.row.setdefault("media_logs", []).append(entry)
        elif record.levelno >= logging.WARNING:
            self.row["errors"].append({"level": record.levelname.lower(), **entry})
        else:
            self.row["steps"].append(entry)


async def deliver_scheduled(
    chat: Any, context: Any, deliveries: Sequence[Any], target: tuple[str, int], message_id: int
) -> list[dict[str, Any]]:
    """像 Core 一样确认并结算定时任务交来的消息（``ScheduledDelivery``）：发给 ``target``（``("group", 群号)``
    或 ``("private", QQ号)``）且通过了发前确认的记为发出、带上消息 ID ``message_id``，返回它的消息段；
    发给别的会话的按没发出去处理，这一步只看 ``target`` 这个会话。确认和结算按名字到聊天插件的入口模块
    ``chat`` 里取（``confirm`` / ``settle``），用闭包回执的照旧。"""

    sent: list[dict[str, Any]] = []
    for delivery in deliveries:
        delivered = (delivery.target.kind, delivery.target.target_id) == target
        ticket    = {} if delivered else None
        if delivered and delivery.confirm:
            answer    = await getattr(chat, delivery.confirm)(delivery.payload, context)
            delivered = answer is True or isinstance(answer, Mapping)
            ticket    = dict(answer) if isinstance(answer, Mapping) else {} if delivered else None
        if delivered:
            sent.extend(delivery.message)
        if delivery.receipt is not None:
            if delivered:
                delivery.receipt.add_message_id(message_id)
            await delivery.receipt.record(delivered)
        if delivery.settle:
            await getattr(chat, delivery.settle)(
                delivery.payload, delivered, [message_id] if delivered else [], ticket, context
            )
    return sent


async def _settle_chat(state: Any, data_dir: Path, memory: MemoryBridge) -> None:
    """整理和记快照之前：等她的后台任务（投递后的生活记录抽取等，任务里还会再起任务）都做完，再把
    各会话还没推的消息推进统一记忆。"""

    from plugins.xiaoqing_chat.memory.client import sync_all

    deadline = time.monotonic() + _SETTLE_SECONDS
    while (tasks := state.background_tasks()) and time.monotonic() < deadline:
        await asyncio.wait(tasks, timeout=deadline - time.monotonic())
    await sync_all(
        SimpleNamespace(
            data_dir=data_dir,
            capabilities=SimpleNamespace(memory=memory.service("xiaoqing_chat", "")),
        ),
        state,
        bot_name=BOT_NAME,
    )


async def run_inproc_suite(
    name: str, suite: Suite, suite_index: int, seed: int, out_dir: Path, online_life: bool = False
) -> Path:
    """在隔离数据目录里逐轮驱动一个剧本，返回逐轮记录的 jsonl 路径。

    ``await_proactive`` 一步当场跑一次主动开口的定时检查，和 Core 的定时任务一样以系统身份运行；
    只看这一步的会话：默认群只剩这一步的群（私聊时一个群也没有），别人开着的私聊账本先关上、跑完再
    打开。其余步骤的默认群是剧本里有人说话的群。``companion`` 准备接上一份隔离的 xiaoqing_companion，
    ``pendo_day`` 准备再给它接上假的 Pendo；``elapse`` 一步把墙钟往后拨，``offer`` 一步当场往账本里递一件素材。
    """

    import aiohttp

    from core.capabilities import AIService
    from core.delivery import DeliverySegments
    from core.interfaces import PluginCapabilities
    from plugins.xiaoqing_chat import main as chat
    from plugins.xiaoqing_chat import reply_generator
    from plugins.xiaoqing_chat.runtime_state import bind_all_stores, get_state, reset_global_state

    random.seed(seed)
    run_name = f"{name}-{seed}"
    output   = out_dir / f"{run_name}.jsonl"
    output.touch(exist_ok=False)
    data_dir = out_dir / "isolated" / run_name
    data_dir.mkdir(parents=True, exist_ok=False)
    memory_dir = out_dir / "isolated" / f"{run_name}-xiaoqing_memory"
    for episode in range(len(suite.episodes)):
        seed_data(data_dir, memory_dir, suite.setup, group_id=suite_group(suite_index, episode))
    config                         = _eval_config()
    secrets                        = load_secrets()
    groups                         = chat_groups(suite, suite_index)
    online_life                    = online_life or "online_life" in suite.setup
    life_bridge: LifeBridge | None = None
    if "proactive" in suite.setup:
        chat_section              = config.setdefault("plugins", {}).setdefault("xiaoqing_chat", {})
        chat_section["proactive"] = dict(PROACTIVE_SETUP)
    if online_life:
        life_dir = out_dir / "isolated" / f"{run_name}-xiaoqing_life"
        seed_online_life(life_dir)
        life_bridge = make_life_bridge(config, life_dir)
    if "memory_seed" in suite.setup:
        seed_memory(memory_dir, name, suite_index)
    # 账本：剧本准备了 companion 时才交给聊天；等她开口的那一步按 ledgers_on 关上别人的私聊账本。
    # 准备了 pendo_day 时账本接上假的 Pendo，答剧本里各人今天的日程
    ledgers_on = companion_on(name, suite_index)
    ledgered   = "companion" in suite.setup
    companion  = CompanionBridge(
        out_dir / "isolated" / f"{run_name}-xiaoqing_companion",
        ledgers_on,
        pendo_days(name) if "pendo_day" in suite.setup else {},
    )
    if ledgered:
        seeded = await companion.seed(name, out_dir / "fixtures", suite_index)
        print(json.dumps({"companion_seed": seeded}, ensure_ascii=False))
    reset_global_state()
    state = get_state()
    bind_all_stores(state, data_dir)

    current_row: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
        "current_row", default=None
    )
    original_check = reply_generator.check_reply

    async def capture_check(**kwargs: Any):
        result = await original_check(**kwargs)
        row    = current_row.get()
        if row is not None:
            row["checks"].append({"candidate": kwargs.get("reply", ""), "result": asdict(result)})
        return result

    reply_generator.check_reply = capture_check
    # 和生产一样记 INFO 级的步骤日志；每轮由 ``_RowLogHandler`` 收进这一轮的记录。
    chat_logger       = logging.getLogger(CHAT_LOGGER)
    chat_logger_level = chat_logger.level
    chat_logger.setLevel(logging.INFO)
    contexts: list[Any] = []
    index               = 0
    async with aiohttp.ClientSession() as session:
        memory = make_memory_bridge(session, config, secrets, memory_dir)
        try:
            for episode, turns in enumerate(suite.episodes):
                suite_chat  = suite_group(suite_index, episode)
                last_bot_id = None
                for item in turns:
                    index += 1
                    row = new_row(run_name, name, index, episode, item)
                    if index == 1 and life_bridge is not None:
                        # 和生产上的定时同步一样，先把 xiaoqing_life 收的梗图导进表情库。
                        from plugins.xiaoqing_chat.chat_runtime import load_runtime
                        from plugins.xiaoqing_chat.life.online import sync_life_memes

                        sync_context = make_plugin_context(
                            session    = session,
                            config     = config,
                            secrets    = secrets,
                            data_dir   = data_dir,
                            user_id    = 0,
                            group_id   = None,
                            request_id = f"{run_name}.memes",
                        )
                        sync_context.capabilities = SimpleNamespace(
                            life_context=life_bridge, ai=None
                        )
                        row["memes_synced"] = await sync_life_memes(
                            sync_context, load_runtime(sync_context)
                        )
                        # 和生产上 xiaoqing_life 的定时任务一样，把预置的经历发布进统一记忆；
                        # 剧本开头有整理步骤时，她的自我页就会引用这些经历。
                        from plugins.xiaoqing_life import main as life_main
                        from plugins.xiaoqing_life import memory_bridge as life_memory

                        life_context              = life_bridge.context
                        life_context.capabilities = SimpleNamespace(
                            ai=None, memory=memory.service("xiaoqing_life", "")
                        )
                        row["life_published"] = await life_memory.publish(
                            life_context,
                            life_main.get_runtime(life_context).store,
                            life_main.load_life_config(life_context),
                            time.time(),
                        )
                    group = turn_group(suite, item, suite_chat)
                    # 这一步的会话：剧本的群，或说话人和她的私聊
                    scope       = f"g{group}" if group else f"u{user_id(item['speaker'])}"
                    row["chat"] = "group" if group else "private"
                    if item["tag"] == "offer":
                        given  = item["offer"]
                        answer = await companion.offer(scope, given, out_dir / "fixtures")
                        taken  = (
                            "收下了"
                            if answer.get("accepted")
                            else f"没收下（{answer.get('reason') or answer.get('error')}）"
                        )
                        line = f"{given['source']} 往账本里递了「{given['title']}」，{taken}：{given.get('detail', '')}"
                        record_step(output, row, run_name, index, "offer", line)
                        continue
                    if item["tag"] in ("consolidate", "snapshot", "elapse"):
                        await _settle_chat(state, data_dir, memory)
                        if item["tag"] == "consolidate":
                            # 整理一次，相当于过了一夜
                            result = await memory.consolidate()
                        elif item["tag"] == "elapse":
                            # 后台任务做完以后再拨钟：投递后的抽取还按当时的时间记
                            advance_clock(item["hours"])
                            result = f"{item['hours']:g}"
                        else:
                            result = snapshot_text(
                                memory_dir,
                                companion.context.data_dir if ledgered else None,
                                scope,
                                ledgers_on,
                            )
                        record_step(output, row, run_name, index, item["tag"], result)
                        continue
                    if index > 1 and item["pace"]:
                        await asyncio.sleep(item["pace"])
                    # 定时检查和 Core 的定时任务一样以系统身份运行；其余每一步是一条消息
                    scheduled  = item["tag"] == "await_proactive"
                    message_id = int(scope[1:]) % 1_000_000 * 1000 + index
                    event      = (
                        {}
                        if scheduled
                        else build_event(
                            item,
                            group_id    = group,
                            message_id  = message_id,
                            fixtures    = out_dir / "fixtures",
                            last_bot_id = last_bot_id,
                        )
                    )
                    token   = current_row.set(row)
                    context = make_plugin_context(
                        session    = session,
                        config     = config,
                        secrets    = secrets,
                        data_dir   = data_dir,
                        user_id    = 0 if scheduled else event["user_id"],
                        group_id   = None if scheduled else group,
                        request_id = f"{run_name}.{index:02d}",
                    )
                    contexts.append(context)
                    actual_ai = context.capabilities.ai

                    async def capture_ai(
                        *, route_name: str, _actual=actual_ai, _row=row, **kwargs: Any
                    ):
                        start = time.monotonic()
                        try:
                            result = await _actual.complete(route_name, **kwargs)
                        except Exception as exc:
                            _row["calls"].append(
                                {
                                    "route"  : route_name,
                                    "seconds": round(time.monotonic() - start, 3),
                                    "error"  : type(exc).__name__,
                                }
                            )
                            raise
                        _row["calls"].append(
                            {
                                "route"  : route_name,
                                "model"  : result.model,
                                "seconds": round(time.monotonic() - start, 3),
                                "content": redact_secrets(result.content),
                            }
                        )
                        return result

                    context.capabilities = PluginCapabilities(
                        ai=AIService(
                            capture_ai,
                            lambda *, route_name, _actual=actual_ai, **kw: _actual.list_models(
                                route_name, **kw
                            ),
                            lambda *, route_name, audio, audio_format, _actual=actual_ai: (
                                _actual.transcribe(route_name, audio, audio_format=audio_format)
                            ),
                        ),
                        life_context = life_bridge,
                        memory       = memory.service("xiaoqing_chat", "" if scheduled else scope),
                        companion    = companion.service("xiaoqing_chat") if ledgered else None,
                    )
                    # 等她开口的那一步只看这一步的会话：默认群只剩这个群，私聊时一个群也没有
                    step_groups = groups if not scheduled else [group] if group else []
                    context.default_groups = lambda _groups=step_groups: _groups
                    started       = time.monotonic()
                    original_send = context.send_action

                    async def capture_send(
                        action, *, _send=original_send, _row=row, _start=started
                    ):
                        _row["emissions"].append(
                            {
                                "at_seconds": round(time.monotonic() - _start, 3),
                                "segments"  : action.get("params", {}).get("message", []),
                            }
                        )
                        return await _send(action)

                    context.send_action = capture_send
                    previous_gate = state.get_reply_gate_decision(f"g{group}") if group else None
                    row_logs = _RowLogHandler(row, current_row)
                    chat_logger.addHandler(row_logs)
                    # 模拟发送成功：消息 ID 随回执交给聊天侧，和真实发送链路一样记进聊天记录。
                    bot_message_id = message_id + 500
                    try:
                        if scheduled:
                            target = ("group", group) if group else ("private", int(scope[1:]))
                            held   = held_ledgers(ledgers_on, target)
                            companion.switch(held, False)
                            try:
                                result = await deliver_scheduled(
                                    chat,
                                    context,
                                    await chat.scheduled_proactive(context),
                                    target,
                                    bot_message_id,
                                )
                            finally:
                                companion.switch(held, True)
                        else:
                            result = await respond(chat, event, context)
                        if result:
                            row["emissions"].append(
                                {
                                    "at_seconds": round(time.monotonic() - started, 3),
                                    "segments"  : list(result),
                                }
                            )
                        receipt = (
                            result.delivery_receipt
                            if isinstance(result, DeliverySegments)
                            else None
                        )
                        if receipt is not None:
                            receipt.add_message_id(bot_message_id)
                            await receipt.record(True)
                        sent = [
                            segment
                            for emission in row["emissions"]
                            for segment in emission["segments"]
                        ]
                        if sent:
                            last_bot_id = bot_message_id
                        row["reply_segments"] = sent
                    except Exception as exc:
                        row["exception"] = {
                            "type"   : type(exc).__name__,
                            "message": redact_secrets(str(exc))[:1000],
                        }
                        row["reply_segments"] = []
                    finally:
                        chat_logger.removeHandler(row_logs)
                    row["seconds"] = round(time.monotonic() - started, 3)
                    gate           = state.get_reply_gate_decision(f"g{group}") if group else None
                    row["gate"]    = (
                        asdict(gate) if gate is not None and gate is not previous_gate else None
                    )
                    current_row.reset(token)
                    record_turn(output, row, run_name, index, bubble_text(row["reply_segments"]))
        finally:
            if contexts:
                await chat.shutdown(contexts[-1])
            await memory.close()
            reply_generator.check_reply = original_check
            chat_logger.setLevel(chat_logger_level)
    return output


# ── 端到端驱动 ──────────────────────────────────────────────────────────


class FakeNapCat:
    """OneBot 正向 WS 服务端：接受 main.py 的连接，推送事件，应答动作并分配消息 ID。"""

    def __init__(self) -> None:
        from aiohttp import web

        self.web                       = web
        self.ws: Any                   = None
        self.connected                 = asyncio.Event()
        self.outbound: list[dict]      = []
        self.messages: dict[int, dict] = {}
        self.calls: dict[str, int]     = {}
        self._seq                      = 7_000_000
        self._runner: Any              = None

    async def start(self, port: int) -> None:
        app = self.web.Application()
        app.router.add_get("/ws", self._handler)
        self._runner = self.web.AppRunner(app)
        await self._runner.setup()
        await self.web.TCPSite(self._runner, "127.0.0.1", port).start()

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()

    async def _handler(self, request):
        from aiohttp import WSMsgType

        ws = self.web.WebSocketResponse(heartbeat=30, max_msg_size=64 * 1024 * 1024)
        await ws.prepare(request)
        self.ws = ws
        self.connected.set()
        async for message in ws:
            if message.type is WSMsgType.TEXT:
                payload = json.loads(message.data)
                if isinstance(payload, dict) and "action" in payload:
                    await self._answer(ws, payload)
        return ws

    async def _answer(self, ws, payload: dict[str, Any]) -> None:
        action             = str(payload.get("action"))
        params             = payload.get("params") or {}
        self.calls[action] = self.calls.get(action, 0) + 1
        status, retcode = "ok", 0
        data: Any = None
        if action in {"send_group_msg", "send_private_msg", "send_msg"}:
            self._seq += 1
            group  = params.get("group_id")
            target = (
                ("group", int(group)) if group else ("private", int(str(params.get("user_id"))))
            )
            self.outbound.append(
                {
                    "t"         : time.time(),
                    "target"    : target,
                    "message_id": self._seq,
                    "segments"  : segments_of(params.get("message")),
                }
            )
            self.messages[self._seq] = {
                "message_id": self._seq,
                "message"   : params.get("message"),
                "sender"    : {"user_id": BOT_ID, "nickname": BOT_NAME},
                "time"      : int(time.time()),
            }
            data = {"message_id": self._seq}
        elif action == "get_login_info":
            data = {"user_id": BOT_ID, "nickname": BOT_NAME}
        elif action == "get_msg":
            data = self.messages.get(int(params.get("message_id") or 0))
            if data is None:
                status, retcode = "failed", 100
        elif action in {"get_group_member_info", "get_stranger_info"}:
            uid  = int(params.get("user_id") or 0)
            data = {"user_id": uid, "nickname": "群友", "card": "群友", "role": "member"}
        await ws.send_json(
            {"status": status, "retcode": retcode, "data": data, "echo": payload.get("echo")}
        )

    async def push(self, event: dict[str, Any]) -> None:
        self.messages[int(event["message_id"])] = {
            "message_id": event["message_id"],
            "message"   : event["message"],
            "sender"    : event["sender"],
            "time"      : event["time"],
        }
        await self.ws.send_json(event)

    async def collect(
        self, target: tuple[str, int], start: int, *, wait: float, settle: float
    ) -> list[dict[str, Any]]:
        """等这个会话的回复：第一条之后安静 ``settle`` 秒就算说完，最长等 ``wait`` 秒。"""

        deadline = time.time() + wait
        seen, last_seen = 0, None
        while time.time() < deadline:
            await asyncio.sleep(0.5)
            got = [r for r in self.outbound[start:] if r["target"] == target]
            if len(got) != seen:
                seen, last_seen = len(got), time.time()
            if last_seen is not None and time.time() - last_seen >= settle:
                break
        return [r for r in self.outbound[start:] if r["target"] == target]


def _copy_runtime_source(destination: Path) -> None:
    """Git 工作树使用当前跟踪源码；源码发行包使用 pyproject 声明的包和发行资源。"""

    if (PROJECT_ROOT / ".git").exists():
        names = subprocess.check_output(
            ["git", "ls-files", "-z", "--", "main.py", "pyproject.toml", "core", "plugins"],
            cwd=PROJECT_ROOT,
        )
        paths = [PROJECT_ROOT / name.decode("utf-8") for name in names.split(b"\0") if name]
    else:
        project = PROJECT_ROOT / "pyproject.toml"
        packaging = tomllib.loads(project.read_text(encoding="utf-8"))["tool"]["setuptools"]
        paths     = [project, *(PROJECT_ROOT / (name + ".py") for name in packaging["py-modules"])]
        resources = packaging["package-data"]
        for package in packaging["packages"]:
            directory = PROJECT_ROOT.joinpath(*package.split("."))
            for pattern in ("*.py", *resources.get("*", ()), *resources.get(package, ())):
                paths.extend(directory.glob(pattern))

    for path in paths:
        if path.is_file():
            target = destination / path.relative_to(PROJECT_ROOT)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)


class BehaviorOverride:
    """在评测副本中合并本轮行为设置。每次从启动时的出厂配置重新计算。"""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.original = json.loads(path.read_text(encoding="utf-8"))

    def apply(self, **sections: dict[str, Any]) -> None:
        data = dict(self.original)
        for key, value in sections.items():
            data[key] = {**data.get(key, {}), **value}
        atomic_write_text(self.path, json.dumps(data, ensure_ascii=False, indent=4) + "\n")


def _busy_persona(out_dir: Path) -> Path:
    """全天“上课（忙）”的人设卡副本，看作息对插话概率和语气的影响。"""

    head, _, rest = PERSONA_FILE.read_text(encoding="utf-8").partition("## 作息〔作息〕")
    _, _, tail = rest.partition("## 深度对话时〔深度对话〕")
    path = out_dir / "persona_busy.md"
    path.write_text(
        head
        + "## 作息〔作息〕\n\n- 每天 00:00-23:59 上课（忙）\n\n## 深度对话时〔深度对话〕"
        + tail,
        encoding="utf-8",
    )
    return path


class LiveBot:
    """一次端到端运行：预置数据、启动 main.py、逐个剧本推送消息、收尾恢复。

    整个运行期间行为配置由这里写：主动开口只在 ``await_proactive`` 那一步打开（``_await_proactive``），
    需要全天忙人设的剧本切换副本里的配置。
    """

    def __init__(self, out_dir: Path, suites: dict[str, Suite], indexes: dict[str, int]) -> None:
        self.out_dir   = out_dir
        self.suites    = suites
        self.indexes   = indexes
        self.napcat    = FakeNapCat()
        self.resources = AsyncExitStack()
        self.behavior: BehaviorOverride
        self.data = out_dir / "data"
        self.root = out_dir / "runtime"
        self._mid = 5_000_000

    def _proactive_groups(self) -> list[int]:
        return [
            group
            for name, suite in self.suites.items()
            if "proactive" in suite.setup
            for group in chat_groups(suite, self.indexes[name])
        ]

    def _ledgers_on(self) -> list[str]:
        """各剧本里开着的账本，写进测试副本配置的 ``xiaoqing_companion.default_on``。"""

        return [
            scope
            for name in self.suites
            for scope in companion_on(name, self.indexes[name], self.indexes[name])
        ]

    def _write_config(self) -> Path:
        config = _eval_config()
        config.update(
            {
                "data_root"            : str(self.data),
                "logging"              : {"console": True, "file": False},
                "enable_ws_client"     : True,
                "onebot_ws_uri"        : f"ws://127.0.0.1:{NAPCAT_PORT}/ws",
                "enable_inbound_server": False,
                "onebot_http_base"     : "",
                # 只把主动开口剧本的群设为默认群：其他插件的定时推送也只会进这个群。
                "default_group_ids"      : self._proactive_groups(),
                "enable_plugin_schedules": True,
                "enable_plugin_watcher"  : False,
                "napcat_account"         : BOT_ID,
                # 剧本里排的定时任务几分钟后就要到点：最短间隔放到 1 分钟。
                "user_schedules": {"min_interval_minutes": 1},
            }
        )
        config.setdefault("plugins", {})["xiaoqing_companion"] = {"default_on": self._ledgers_on()}
        path = self.root / "config" / "config.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def _write_secrets(self) -> Path:
        """这次运行的密钥副本：多一个测试管理员，用来发 /mem consolidate；收尾时删掉。"""

        secrets                   = load_secrets()
        admins                    = [int(item) for item in secrets.get("admin_user_ids") or ()]
        secrets["admin_user_ids"] = [*admins, EVAL_ADMIN_ID]
        path                      = self.root / "config" / "secrets.json"
        atomic_write_text(path, json.dumps(secrets, ensure_ascii=False))
        return path

    async def __aenter__(self) -> LiveBot:
        chat_data = self.data / "xiaoqing_chat"
        for name, suite in self.suites.items():
            for episode in range(len(suite.episodes)):
                seed_data(
                    chat_data,
                    self.data / "xiaoqing_memory",
                    suite.setup,
                    group_id    = suite_group(self.indexes[name], episode),
                    suite_index = self.indexes[name],
                )
            if "memory_seed" in suite.setup:
                seed_memory(
                    self.data / "xiaoqing_memory", name, self.indexes[name], self.indexes[name]
                )
            if "companion" in suite.setup:
                ledgers = CompanionBridge(self.data / "xiaoqing_companion", self._ledgers_on(), {})
                await ledgers.seed(
                    name, self.out_dir / "fixtures", self.indexes[name], self.indexes[name]
                )
        self._write_config()
        try:
            source = Path(self.resources.enter_context(tempfile.TemporaryDirectory(dir=self.root)))
            _copy_runtime_source(source)
            self.behavior = BehaviorOverride(source / BEHAVIOR_FILE.relative_to(PROJECT_ROOT))
            self._apply_setup()

            self.resources.push_async_callback(self.napcat.stop)
            await self.napcat.start(NAPCAT_PORT)
            secrets = self._write_secrets()
            self.resources.callback(secrets.unlink, missing_ok=True)
            log     = self.resources.enter_context((self.out_dir / "bot.log").open("wb"))
            process = subprocess.Popen(
                [sys.executable, "-X", "utf8", str(source / "main.py"), "--root", str(self.root)],
                cwd           = source,
                stdout        = log,
                stderr        = subprocess.STDOUT,
                env           = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
                creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
            self.resources.push_async_callback(self._stop_bot, process)
            await asyncio.wait_for(self.napcat.connected.wait(), timeout=180)
            # 插件加载、上线通知结束后再推送剧本。
            await asyncio.sleep(15)
        except BaseException:
            await self.resources.aclose()
            raise
        return self

    @staticmethod
    async def _stop_bot(process: subprocess.Popen) -> None:
        if process.poll() is None:
            process.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)
            try:
                # 事件循环继续应答 WS 关闭握手。
                await asyncio.to_thread(process.wait, 60)
            except subprocess.TimeoutExpired:
                process.kill()
                await asyncio.to_thread(process.wait)

    async def __aexit__(self, *_exc: object) -> None:
        await self.resources.aclose()

    def _apply_setup(
        self, suite: Suite | None = None, target: tuple[str, int] | None = None
    ) -> None:
        """写这时的行为配置：主动开口按 ``proactive_window(target)``，``suite`` 要全天忙的人设时换上；
        不带参数时是剧本之间的样子。"""

        sections = {"proactive": proactive_window(target)}
        if suite is not None and "busy_persona" in suite.setup:
            sections["personality"] = {"persona_file": str(_busy_persona(self.out_dir))}
        self.behavior.apply(**sections)

    async def run_suite(self, name: str) -> Path:
        suite    = self.suites[name]
        run_name = f"{name}-live"
        output   = self.out_dir / f"{run_name}.jsonl"
        output.touch(exist_ok=False)
        persona = "busy_persona" in suite.setup
        if persona:
            self._apply_setup(suite)
        index = 0
        try:
            for episode, turns in enumerate(suite.episodes):
                suite_chat  = suite_group(self.indexes[name], episode)
                last_bot_id = None
                for item in turns:
                    index += 1
                    row    = new_row(run_name, name, index, episode, item)
                    group  = turn_group(suite, item, suite_chat)
                    target = (
                        ("group", group)
                        if group is not None
                        else ("private", user_id(item["speaker"], self.indexes[name]))
                    )
                    row["chat"] = target[0]
                    if item["tag"] == "consolidate":
                        summary = await self._consolidate()
                        record_step(output, row, run_name, index, "consolidate", summary)
                        continue
                    if item["tag"] == "snapshot":
                        # 机器人写笔记、页面和账本都是当场落盘，直接读它的数据目录
                        found = snapshot_text(
                            self.data / "xiaoqing_memory",
                            self.data / "xiaoqing_companion"
                            if "companion" in suite.setup
                            else None,
                            f"g{group}" if group is not None else f"u{target[1]}",
                            self._ledgers_on(),
                            self.data / "user_schedules.json",
                        )
                        record_step(output, row, run_name, index, "snapshot", found)
                        continue
                    start   = len(self.napcat.outbound)
                    started = time.monotonic()
                    if item["tag"] == "await_proactive":
                        got = await self._await_proactive(suite, target, wait=item["wait"] or 1500)
                    elif item["tag"] == "await_message":
                        # 不发消息，等她自己发来（比如定时任务到点后办完的结果）
                        got = await self.napcat.collect(
                            target, start, wait=item["wait"] or 600, settle=8.0
                        )
                    else:
                        if index > 1 and item["pace"]:
                            await asyncio.sleep(item["pace"])
                        self._mid += 1
                        await self.napcat.push(
                            build_event(
                                item,
                                group_id    = group,
                                message_id  = self._mid,
                                fixtures    = self.out_dir / "fixtures",
                                last_bot_id = last_bot_id,
                                suite_index = self.indexes[name],
                            )
                        )
                        addressed = (
                            item["at"] == "bot" or group is None or item["expect"] == "reply"
                        )
                        wait = item["wait"] or (75.0 if addressed else 35.0)
                        got  = await self.napcat.collect(
                            target, start, wait=wait, settle=30.0 if wait > 120 else 8.0
                        )
                    if got:
                        last_bot_id = got[-1]["message_id"]
                    row["emissions"] = [
                        {
                            "at_seconds": round(
                                r["t"] - time.time() + (time.monotonic() - started), 3
                            ),
                            "segments": r["segments"],
                        }
                        for r in got
                    ]
                    row["reply_segments"] = [segment for r in got for segment in r["segments"]]
                    row["seconds"]        = round(time.monotonic() - started, 3)
                    shown                 = " / ".join(bubble_text(r["segments"]) for r in got)
                    record_turn(output, row, run_name, index, shown)
        finally:
            if persona:
                self._apply_setup()
        return output

    def _proactive_sends(self, target: tuple[str, int]) -> int:
        """机器人日志里她对 ``target`` 这个会话主动开口了几次（``proactive.send``）。"""

        from plugins.xiaoqing_chat.life.proactive_state import record_key

        log = self.out_dir / "bot.log"
        if not log.is_file():
            return 0
        chat_id = f"g{target[1]}" if target[0] == "group" else f"u{target[1]}"
        pattern = _PROACTIVE_SEND % re.escape(record_key(chat_id).encode())
        return len(re.findall(pattern, log.read_bytes()))

    async def _await_proactive(
        self, suite: Suite, target: tuple[str, int], *, wait: float
    ) -> list[dict[str, Any]]:
        """等她自己在定时检查里对 ``target`` 开口，返回她说的那条；到时间没开口返回空。

        这一步之外主动开口关着；这一步里只许 ``target`` 开口：行为配置按 ``proactive_window``，别人
        开着的私聊账本先关上、这一步完了再打开（``held_ledgers``）。其他插件的定时推送也会进这个群，
        不是她说的：以机器人日志里这个会话的 ``proactive.send`` 为准，只取那之后发来的消息。
        """

        held = held_ledgers(self._ledgers_on(), target)
        for scope in held:
            await self._switch_ledger(scope, False)
        self._apply_setup(suite, target)
        try:
            deadline = time.time() + wait
            sent     = self._proactive_sends(target)
            mark     = len(self.napcat.outbound)
            while time.time() < deadline:
                await asyncio.sleep(2)
                if self._proactive_sends(target) > sent:
                    return await self.napcat.collect(target, mark, wait=60, settle=5)
                mark = len(self.napcat.outbound)
            return []
        finally:
            self._apply_setup(suite)
            for scope in held:
                await self._switch_ledger(scope, True)

    async def _push_admin(self, text: str) -> int:
        """测试管理员私聊发一条命令；返回发之前的出站消息条数，她的回话从那里收。"""

        self._mid += 1
        start = len(self.napcat.outbound)
        await self.napcat.push(
            {
                "post_type"   : "message",
                "message_type": "private",
                "sub_type"    : "friend",
                "time"        : int(time.time()),
                "self_id"     : BOT_ID,
                "user_id"     : EVAL_ADMIN_ID,
                "message_id"  : self._mid,
                "message"     : [{"type": "text", "data": {"text": text}}],
                "raw_message" : text,
                "font"        : 0,
                "sender"      : {"user_id": EVAL_ADMIN_ID, "nickname": "评测管理员"},
            }
        )
        return start

    async def _switch_ledger(self, scope: str, on: bool) -> None:
        """测试管理员私聊发 ``/companion on|off <范围>``，等账本回话后核对账本文件里的开关。"""

        from plugins.xiaoqing_companion import ledger

        command = f"/companion {'on' if on else 'off'} {scope}"
        start   = await self._push_admin(command)
        await self.napcat.collect(("private", EVAL_ADMIN_ID), start, wait=30, settle=1)
        book = ledger.read(self.data / "xiaoqing_companion" / "ledgers", scope, time.time())
        if book.get("enabled") is not on:
            raise RuntimeError(f"{command} 之后账本的开关不对：{book.get('enabled')!r}")

    async def _consolidate(self) -> str:
        """测试管理员私聊发 /mem consolidate，等记忆插件整理完回话。"""

        await asyncio.sleep(3)
        deadline         = time.time() + 900
        start            = await self._push_admin("/mem consolidate")
        texts: list[str] = []
        while time.time() < deadline:
            got = await self.napcat.collect(("private", EVAL_ADMIN_ID), start, wait=30, settle=2)
            texts = [bubble_text(r["segments"]) for r in got]
            # 几个剧本同时请求时，后到的会收到“上一次整理还没做完”：等第一次整理的结果。
            if any(text.startswith(("整理完了", "整理没做完")) for text in texts):
                break
        return " / ".join(texts)


async def run_live(
    out_dir: Path, suites: dict[str, Suite], indexes: dict[str, int], *, concurrency: int = 3
) -> list[Path]:
    """一个 main.py 进程跑完全部剧本：互不相干的并发跑，要改行为配置的放到最后逐个跑。"""

    plain = [
        name for name, suite in suites.items() if not BEHAVIOR_SETUPS.intersection(suite.setup)
    ]
    behavior          = [name for name in suites if name not in plain]
    paths: list[Path] = []
    async with LiveBot(out_dir, suites, indexes) as bot:
        gate = asyncio.Semaphore(concurrency)

        async def guarded(name: str) -> Path:
            async with gate:
                return await bot.run_suite(name)

        paths.extend(await asyncio.gather(*(guarded(name) for name in plain)))
        for name in behavior:
            paths.append(await bot.run_suite(name))
        (out_dir / "napcat_calls.json").write_text(
            json.dumps(bot.napcat.calls, indent=2), encoding="utf-8"
        )
    return paths


# ── 单轮回放 ────────────────────────────────────────────────────────────


async def replay(chat_data: Path, chat_id: str, speaker: str, text: str, *, at_bot: bool) -> None:
    """在一份聊天数据的副本上，把记录截到这句话之前重放这一轮，打印每一稿候选和审查理由。"""

    import aiohttp

    from core.delivery import DeliverySegments
    from plugins.xiaoqing_chat import main as chat
    from plugins.xiaoqing_chat import reply_generator
    from plugins.xiaoqing_chat.runtime_state import bind_all_stores, get_state, reset_global_state

    work = Path(tempfile.mkdtemp(prefix="chat-eval-replay-"))
    try:
        data_dir = work / "xiaoqing_chat"
        shutil.copytree(chat_data, data_dir)
        history = data_dir / f"{chat_id}.json"
        messages = json.loads(history.read_text(encoding="utf-8"))
        cut = next(
            (
                index
                for index, message in enumerate(messages)
                if message.get("role") == "user"
                and any(text in str(part.get("text", "")) for part in message.get("parts", []))
            ),
            len(messages),
        )
        history.write_text(json.dumps(messages[:cut], ensure_ascii=False), encoding="utf-8")
        for backup in data_dir.glob(f"{chat_id}.json.bak"):
            backup.unlink()

        config  = _eval_config()
        secrets = load_secrets()
        reset_global_state()
        bind_all_stores(get_state(), data_dir)
        original = reply_generator.check_reply

        async def capture(**kwargs: Any):
            result = await original(**kwargs)
            print(
                json.dumps(
                    {"candidate": kwargs.get("reply"), "result": asdict(result)},
                    ensure_ascii = False,
                    indent       = 1,
                )
            )
            return result

        reply_generator.check_reply = capture
        group                       = int(chat_id[1:]) if chat_id.startswith("g") else None
        item                        = {
            "speaker"  : speaker,
            "text"     : text,
            "quote"    : "",
            "at"       : "bot" if at_bot else "",
            "media"    : "",
            "kind"     : "image",
            "face"     : "",
            "hours_ago": 0.0,
        }
        event = build_event(
            item, group_id=group, message_id=99_000_001, fixtures=work, last_bot_id=None
        )
        try:
            async with aiohttp.ClientSession() as session:
                context = make_plugin_context(
                    session    = session,
                    config     = config,
                    secrets    = secrets,
                    data_dir   = data_dir,
                    user_id    = event["user_id"],
                    group_id   = group,
                    request_id = "replay",
                )
                result = await respond(chat, event, context)
                print(
                    "最终发出：",
                    bubble_text(list(result)) if isinstance(result, DeliverySegments) else result,
                )
                await chat.shutdown(context)
        finally:
            reply_generator.check_reply = original
    finally:
        shutil.rmtree(work, ignore_errors=True)
