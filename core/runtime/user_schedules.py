"""用户自己的定时任务：持久化的日程表、下次运行时刻、上限检查和停机错过后的补跑。

日程表是 ``<data_root>/user_schedules.json``（``AtomicJsonStore``：原子写入，主文件损坏时用备份；
忘掉一个人时备份和主文件写成同一份）。
每一项属于一个人（``owner``，规范身份），到点时在他的私聊里替他办事：

- ``trigger`` 是 ``{"at": Unix 秒}``（跑一次，跑过就删）或 ``{"cron": {...}}``（APScheduler 的
  cron 字段，按配置时区重复）。``next_run_at`` 是下一次该跑的时刻，到点、重启和补跑都以它为准。
- ``task`` 是一句话说要做什么；``data`` 是调用方（xiaoqing_agent）自己的 JSON 数据，Core 不解读。

上限来自配置 ``user_schedules``（``UserScheduleLimits``）：每人至多 ``max_per_user`` 条；一次性的
最早排在 ``min_interval_minutes`` 之后，重复的相邻两次至少隔这么久；所有人合计每天（配置时区）
至多跑 ``max_runs_per_day`` 次，超出的那次跳过。停机错过、还在 ``catch_up_hours`` 之内的一次，
恢复后 ``CATCH_UP_DELAY_SECONDS`` 秒补跑；更早错过的不补，一次性的就此删掉。

这里只有数据和规则；排进调度器、到点签发主体并交给 agent 在 ``app.scheduling``。
"""

from __future__ import annotations

import json
import logging
import secrets
import threading
from collections.abc import Mapping
from dataclasses import dataclass, fields
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from apscheduler.triggers.cron import CronTrigger

from core.sdk.address import parse_owner_id
from core.sdk.interfaces import OwnerMigration
from core.shared.atomic_store import AtomicJsonStore
from core.shared.log import LogEvent

logger = logging.getLogger(__name__)

# 调度器里用户定时任务的作业 ID 前缀，后接日程编号。
JOB_PREFIX = "user."
# 停机错过的那一次在恢复后多久补跑：等插件加载完、连接建立。
CATCH_UP_DELAY_SECONDS = 60.0
MAX_TASK_CHARS         = 500
MAX_DATA_CHARS         = 8_000
# 调用方算“现在”到这里检查之间的时差：一次性任务的最短提前量按这么多秒放宽。
_CLOCK_SLACK_SECONDS = 60.0
# 检查重复任务的相邻间隔时往后数几次。
_CRON_SAMPLES = 24
_CRON_FIELDS  = frozenset({"year", "month", "day", "week", "day_of_week", "hour", "minute"})


@dataclass(frozen=True, slots=True)
class UserScheduleLimits:
    """用户定时任务的上限；配置 ``user_schedules`` 里没写的项用这里的默认值。"""

    max_per_user        : int   = 10
    min_interval_minutes: float = 10.0
    max_runs_per_day    : int   = 100
    catch_up_hours      : float = 12.0

    @classmethod
    def from_config(cls, raw: Any) -> UserScheduleLimits:
        """配置的 ``user_schedules`` 段（类型和范围已由配置校验检查过）。"""

        values = raw if isinstance(raw, Mapping) else {}
        return cls(**{item.name: values[item.name] for item in fields(cls) if item.name in values})


def _zone_time(timestamp: float, timezone: str) -> datetime:
    return datetime.fromtimestamp(timestamp, ZoneInfo(timezone))


def next_run(trigger: Mapping[str, Any], after: float, timezone: str) -> float | None:
    """``after`` 之后下一次该跑的 Unix 秒；一次性的时刻已经过了时为 ``None``。"""

    if "at" in trigger:
        at = float(trigger["at"])
        return at if at > after else None
    cron = CronTrigger(**dict(trigger["cron"]), timezone=timezone)
    fire = cron.get_next_fire_time(None, _zone_time(after + 1, timezone))
    return fire.timestamp() if fire is not None else None


def _checked_trigger(
    trigger: Any, *, now: float, limits: UserScheduleLimits, timezone: str
) -> tuple[dict[str, Any], float]:
    """校验触发方式，返回规范写法和第一次运行的时刻；不合规定时抛出 ``ValueError``。"""

    if not isinstance(trigger, Mapping) or len(trigger) != 1 or not {"at", "cron"} & set(trigger):
        raise ValueError("触发方式只能是 at（某个时刻跑一次）或 cron（重复）")
    min_gap = limits.min_interval_minutes * 60
    if "at" in trigger:
        at = trigger["at"]
        if isinstance(at, bool) or not isinstance(at, (int, float)):
            raise ValueError("at 要写成 Unix 秒")
        if at < now + min_gap - _CLOCK_SLACK_SECONDS:
            raise ValueError(f"最早只能排在 {limits.min_interval_minutes:g} 分钟以后")
        return {"at": float(at)}, float(at)
    spec = trigger["cron"]
    if (
        not isinstance(spec, Mapping)
        or not spec
        or set(spec) - _CRON_FIELDS
        or any(
            isinstance(value, bool) or not isinstance(value, (int, str)) for value in spec.values()
        )
    ):
        raise ValueError(f"cron 只能写这些字段：{'、'.join(sorted(_CRON_FIELDS))}")
    try:
        cron = CronTrigger(**dict(spec), timezone=timezone)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"cron 写法不对：{exc}") from exc
    times   : list[float]     = []
    previous: datetime | None = None
    moment                    = _zone_time(now + 1, timezone)
    for _ in range(_CRON_SAMPLES):
        fire = cron.get_next_fire_time(previous, moment)
        if fire is None:
            break
        times.append(fire.timestamp())
        previous, moment = fire, fire + timedelta(microseconds=1)
    if not times:
        raise ValueError("这个 cron 以后不会再触发")
    if any(later - earlier < min_gap for earlier, later in zip(times, times[1:], strict=False)):
        raise ValueError(f"重复的相邻两次至少要隔 {limits.min_interval_minutes:g} 分钟")
    return {"cron": dict(spec)}, times[0]


class UserScheduleBook:
    """日程表的读改写：同一进程里的读改写由锁串行，每次都整份读、整份写回。"""

    def __init__(self, path: Path) -> None:
        self._store = AtomicJsonStore(path)
        self._lock  = threading.Lock()

    def _load(self) -> dict[str, Any]:
        data: Any = self._store.read({})
        schedules = data.get("schedules") if isinstance(data, dict) else None
        runs      = data.get("runs") if isinstance(data, dict) else None
        entries   = []
        for item in schedules or ():
            if isinstance(item, dict) and item.get("next_run_at") is not None:
                parse_owner_id(item["owner"])
                entries.append(item)
        return {
            "schedules": entries,
            "runs"     : runs if isinstance(runs, dict) else {"day": "", "count": 0},
        }

    def _save(self, book: dict[str, Any], *, scrub_backup: bool = False) -> None:
        """整份写回；``scrub_backup`` 时备份也写成这一份，删掉的条目不留在上一代的 ``.bak`` 里。"""

        payload = {"version": 1, **book}
        if scrub_backup:
            self._store.write_with_backup(payload)
        else:
            self._store.write(payload)

    def create(
        self,
        owner: str,
        trigger: Any,
        task: Any,
        data: Any,
        *,
        now: float,
        limits: UserScheduleLimits,
        timezone: str,
    ) -> dict[str, Any]:
        """给 ``owner`` 新排一条，返回这一条；不合规定时抛出 ``ValueError``。"""

        parse_owner_id(owner)
        checked, first = _checked_trigger(trigger, now=now, limits=limits, timezone=timezone)
        if not isinstance(task, str) or not task.strip() or len(task) > MAX_TASK_CHARS:
            raise ValueError(f"要做的事写一句话，至多 {MAX_TASK_CHARS} 字")
        if not isinstance(data, Mapping):
            raise ValueError("data 要是一个对象")
        try:
            encoded = json.dumps(dict(data), ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ValueError("data 要能写成 JSON") from exc
        if len(encoded) > MAX_DATA_CHARS:
            raise ValueError(f"data 至多 {MAX_DATA_CHARS} 字")
        with self._lock:
            book = self._load()
            mine = [item for item in book["schedules"] if item["owner"] == owner]
            if len(mine) >= limits.max_per_user:
                raise ValueError(f"每人至多排 {limits.max_per_user} 条，先取消不要的再排")
            taken       = {item["id"] for item in book["schedules"]}
            schedule_id = secrets.token_hex(4)
            while schedule_id in taken:
                schedule_id = secrets.token_hex(4)
            entry = {
                "id"         : schedule_id,
                "owner"      : owner,
                "trigger"    : checked,
                "task"       : task.strip(),
                "data"       : json.loads(encoded),
                "created_at" : now,
                "last_run_at": None,
                "next_run_at": first,
            }
            book["schedules"].append(entry)
            self._save(book)
        return dict(entry)

    def migrate_owner(self, migration: OwnerMigration) -> int:
        migration.locks.enter_context(self._lock)
        book = self._load()
        mine = [item for item in book["schedules"] if item["owner"] == migration.alias]
        if mine and migration.merge:
            for item in mine:
                item["owner"] = migration.primary
            migration.json(self._store.path, {"version": 1, **book}, backup=True)
        return len(mine)

    def entries(self, owner: str) -> list[dict[str, Any]]:
        """``owner`` 的全部定时任务，按下次运行的先后。"""

        with self._lock:
            schedules = self._load()["schedules"]
        mine = [dict(item) for item in schedules if item["owner"] == owner]
        return sorted(mine, key=lambda item: float(item["next_run_at"]))

    def cancel(self, owner: str, schedule_id: str) -> bool:
        """删掉 ``owner`` 的一条；没有这一条或不是他的时返回 ``False``。"""

        with self._lock:
            book = self._load()
            kept = [
                item
                for item in book["schedules"]
                if not (item["id"] == schedule_id and item["owner"] == owner)
            ]
            if len(kept) == len(book["schedules"]):
                return False
            book["schedules"] = kept
            self._save(book)
        return True

    def remove_owner(self, owner: str) -> list[str]:
        """删掉 ``owner`` 的全部定时任务（忘掉这个人时），返回删掉的编号。

        他这时没有定时任务也整份写回、备份写成同一份：他取消了或跑完删掉的那条可能还在上一代的
        ``.bak`` 里。
        """

        with self._lock:
            book              = self._load()
            removed           = [item["id"] for item in book["schedules"] if item["owner"] == owner]
            book["schedules"] = [item for item in book["schedules"] if item["owner"] != owner]
            self._save(book, scrub_backup=True)
        return removed

    def begin_run(
        self, schedule_id: str, *, now: float, limits: UserScheduleLimits, timezone: str
    ) -> dict[str, Any] | None:
        """记下到点的这一次并算好下一次，返回这一条；这一条已经没有了时为 ``None``。

        返回的 ``scheduled_at`` 是这次本该跑的时刻。``ran`` 为假表示今天所有人合计的次数用完了：
        重复的这一次跳过、下一次照常；一次性的原样留着，下次重排时按补跑规则处理。一次性的跑过就删。
        先记下再跑，跑到一半停机不会重跑。
        """

        with self._lock:
            book  = self._load()
            entry = next((item for item in book["schedules"] if item["id"] == schedule_id), None)
            if entry is None:
                return None
            scheduled_at         = float(entry["next_run_at"])
            day                  = _zone_time(now, timezone).date().isoformat()
            runs: dict[str, Any] = (
                book["runs"] if book["runs"].get("day") == day else {"day": day, "count": 0}
            )
            ran = runs["count"] < limits.max_runs_per_day
            if ran or "cron" in entry["trigger"]:
                entry["next_run_at"] = next_run(entry["trigger"], max(now, scheduled_at), timezone)
            if ran:
                runs["count"] += 1
                entry["last_run_at"] = now
            if entry["next_run_at"] is None:
                book["schedules"].remove(entry)
            book["runs"] = runs
            self._save(book)
        if not ran:
            logger.warning(LogEvent("user_schedule.skipped.daily_limit", schedule=schedule_id))
        return {**entry, "scheduled_at": scheduled_at, "ran": ran}

    def plan(
        self, *, now: float, limits: UserScheduleLimits, timezone: str
    ) -> list[tuple[str, float]]:
        """启动或换时区时每一条该在什么时候跑：``(编号, Unix 秒)``。

        ``next_run_at`` 已经过了（停机错过）且还在补跑时限之内的，恢复后补跑一次，``next_run_at``
        留着当作这次本该跑的时刻；超过时限的不补：重复的改到下一次，一次性的删掉。
        """

        planned: list[tuple[str, float]] = []
        kept   : list[dict[str, Any]]    = []
        missed                           = False
        with self._lock:
            book = self._load()
            for entry in book["schedules"]:
                due = float(entry["next_run_at"])
                if due < now <= due + limits.catch_up_hours * 3600:
                    planned.append((entry["id"], now + CATCH_UP_DELAY_SECONDS))
                    kept.append(entry)
                    continue
                if due < now:
                    logger.info(LogEvent("user_schedule.missed", schedule=entry["id"]))
                    missed    = True
                    following = next_run(entry["trigger"], now, timezone)
                    if following is None:
                        continue
                    entry["next_run_at"] = due = following
                planned.append((entry["id"], due))
                kept.append(entry)
            if missed:
                book["schedules"] = kept
                self._save(book)
        return planned
