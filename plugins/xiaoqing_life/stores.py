"""全部持久化：内存快照 + 原子 JSON 写入（带备份），一把锁串行所有写。

读取走内存快照（``turn_context`` 不碰磁盘）；修改只能经 ``mutate``：同步函数在锁内改内存，
随后把有变化的文件原子写盘。主文件损坏时先读备份，都坏时隔离旧文件从空开始。
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from core.sdk.address import parse_scope
from core.sdk.interfaces import OwnerMigration
from core.shared.atomic_store import AtomicJsonStore, quarantine_corrupt_file
from core.shared.lifecycle import to_thread_owned

from . import stats
from .config import LifeConfig
from .stats import DAY

T = TypeVar("T")


def read_collection(path: Path, expected: type):
    """主文件与同代备份均只读。新装时返回空集合，损坏时让网页显示读取失败。"""
    broken = False
    for candidate in (path, path.with_suffix(".json.bak")):
        try:
            value = json.loads(candidate.read_bytes())
        except FileNotFoundError:
            continue
        except (UnicodeError, ValueError):
            broken = True
            continue
        if isinstance(value, expected):
            return value
        broken = True
    if broken:
        raise ValueError("invalid life collection")
    return expected()


def life_data_directory(root: Path, config: dict | None = None) -> Path:
    """独立网页和收录命令与插件宿主使用相同的数据目录。"""
    if config is None:
        config = read_collection(root / "config/config.json", dict)
    return Path(root, config.get("data_root", "data"), "xiaoqing_life")


# 文件名 -> 工厂（空值）。类型也用来校验读回的内容。
_COLLECTIONS: dict[str, Callable[[], Any]] = {
    "episodes"   : list,
    "terms"      : dict,
    "expressions": list,
    "interests"  : dict,
    "threads"    : list,
    "seen"       : dict,
    "state"      : dict,
    "snapshots"  : list,
    "journal"    : list,
    "memes"      : dict,
    "learnings"  : list,
    "methods"    : list,
    "works"      : list,
    "dossiers"   : dict,
    "resonances" : list,
    "growth"     : list,
}

MAX_TERMS        = 500
MAX_EXPRESSIONS  = 300
MAX_INTERESTS    = 200
MAX_LOOKUP_QUEUE = 20
MAX_RECENT       = 12

# 模型调用的两份每日预算在 state 里的当天计数，跨日由 ``roll_day`` 清零：
#   OWN_CALLS   : 她自己的事——上网（含自动上网时点开视频看的那一段）、睡前整理、/life watch 按秒数指定的区间
#   WATCH_CALLS : 朋友请她看的视频，含看完后的整理
# FORCED 是管理员要她从头看到尾的 /life watch <链接> all：不占任何一份预算，不计当天数，也不受上限限制。
OWN_CALLS   = "llm_calls_today"
WATCH_CALLS = "watch_llm_calls_today"
FORCED      = ""
# 每次调用另在当天统计（``/life stats``）里记一笔，按用的是哪份预算分开记。
CALL_STATS = {OWN_CALLS: "llm_calls", WATCH_CALLS: "watch.llm_calls", FORCED: "watch.forced_calls"}


def new_id(prefix: str = "") -> str:
    return f"{prefix}{uuid.uuid4().hex[:8]}"


def default_state() -> dict[str, Any]:
    return {
        "day"             : "",
        "sessions_today"  : 0,
        OWN_CALLS         : 0,
        WATCH_CALLS       : 0,
        "activity_log"    : [],
        "last_failure_at" : 0.0,
        "last_decision"   : {},
        "lookup_queue"    : [],
        "recent"          : [],
        "current"         : {},
        "source_health"   : {},
        "last_session_end": 0.0,
        "diary"           : {},
        "heard_topics"    : [],
        "chat_topics"     : [],
        # 一天只做一次的事最近一次是哪天做的：wind_down / followup / method / verify。
        "done_on": {},
        # 这里只放启动就要有的键；按需出现的键（stats、lookup_misses、last_work_on_at、
        # last_work_start 等）由写它们的函数直接写入，读的一侧都带默认值。
    }


def _quarantine(path: Path) -> None:
    """读不懂的旧文件改名留底，让插件从空开始，而不是反复覆盖或崩溃。"""

    try:
        quarantine_corrupt_file(path, suffix=".corrupt")
    except OSError:
        return


def _load_collection(path: Path, empty: Callable[[], Any]) -> Any:
    store = AtomicJsonStore(path)
    value = store.read(None)  # 主文件坏了会尝试用备份恢复
    if value is None:
        if path.exists():
            _quarantine(path)
        return empty()
    if not isinstance(value, type(empty())):
        _quarantine(path)
        return empty()
    return value


def video_job_scopes(key: str) -> tuple[str, str]:
    scope, _, actor = key.partition("/")
    if parse_scope(actor).kind != "private" or (
        parse_scope(scope).kind == "private" and scope != actor
    ):
        raise ValueError("invalid video job owner")
    return scope, actor


class LifeStore:
    """内存快照与落盘的唯一入口。字段直接是 JSON 友好的 list/dict。"""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir                             = Path(data_dir)
        self._lock                                = asyncio.Lock()
        self._written: dict[str, str]             = {}
        self.episodes: list[dict[str, Any]]       = []
        self.terms: dict[str, dict[str, Any]]     = {}
        self.expressions: list[dict[str, Any]]    = []
        self.interests: dict[str, dict[str, Any]] = {}
        self.threads: list[dict[str, Any]]        = []
        self.seen: dict[str, float]               = {}
        self.state: dict[str, Any]                = default_state()
        self.snapshots: list[dict[str, Any]]      = []
        self.journal: list[dict[str, Any]]        = []
        self.memes: dict[str, dict[str, Any]]     = {}
        self.learnings: list[dict[str, Any]]      = []
        self.methods: list[dict[str, Any]]        = []
        self.works: list[dict[str, Any]]          = []
        self.dossiers: dict[str, dict[str, Any]]  = {}
        self.resonances: list[dict[str, Any]]     = []
        self.growth: list[dict[str, Any]]         = []

    def migrate_video_jobs(self, migration: OwnerMigration) -> int:
        migration.hold_async(self._lock)
        source, target = migration.source_scope, migration.target_scope
        jobs                              = self.state.get("video_jobs", [])
        moved                             = 0
        merged: dict[str, dict[str, Any]] = {}
        for job in jobs:
            scope, actor = video_job_scopes(job["key"])
            if actor == source:
                key = f"{target if scope == source else scope}/{target}"
                job = {**job, "key": key}
                moved += 1
            # 原始列表按写入时间排序，同一会话保留最后一条可查询记录。
            merged.pop(job["key"], None)
            merged[job["key"]] = job
        if moved and migration.merge:
            state = {**self.state, "video_jobs": list(merged.values())}
            migration.json(self._path("state"), state, backup=True)
            migration.after.append(lambda: self.state.update(video_jobs=state["video_jobs"]))
        return moved

    def seen_items(self) -> set[str]:
        return set(self.seen).union(row["item_id"] for row in self.episodes if row.get("item_id"))

    def load(self) -> None:
        """同步读取全部文件；插件初始化时调用一次。"""

        self.data_dir.mkdir(parents=True, exist_ok=True)
        for name, empty in _COLLECTIONS.items():
            value = _load_collection(self._path(name), empty)
            if name == "state":
                value = {**default_state(), **value}
            setattr(self, name, value)
            self._written[name] = self._dump(value)

    def _path(self, name: str) -> Path:
        return self.data_dir / f"{name}.json"

    @staticmethod
    def _dump(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, sort_keys=True)

    def _pending_writes(self) -> list[tuple[str, str]]:
        pending = []
        for name in _COLLECTIONS:
            text = self._dump(getattr(self, name))
            if text != self._written.get(name):
                pending.append((name, text))
        return pending

    async def mutate(self, fn: Callable[[LifeStore], T], *, rewrite: str = "") -> T:
        """在锁内同步改内存，再把有变化的文件写盘。``fn`` 内不要 await。

        ``rewrite`` 指定的那份没有变化也重写主文件和备份：上次只写成主文件时，备份里还有删掉的内容。
        """

        async with self._lock:
            result = fn(self)
            self._written.pop(rewrite, None)
            await self._flush()
            return result

    async def flush(self) -> None:
        async with self._lock:
            await self._flush()

    async def _flush(self) -> None:
        # 取消时等写盘线程结束再放锁，旧内容不会盖掉后来的写入
        for name, text in self._pending_writes():
            store = AtomicJsonStore(self._path(name))
            await to_thread_owned(store.write_with_backup, json.loads(text))
            self._written[name] = text


LOOKUP_MISS_DAYS  = 30
MAX_LOOKUP_MISSES = 100


def lookup_missed(state: dict[str, Any], term: str, now: float) -> bool:
    """这个说法 30 天内去百科查过、没查到：先不再排队（聊天侧每次听到没确认的说法都会交过来）。"""

    at = state.get("lookup_misses", {}).get(term)
    return isinstance(at, (int, float)) and now - float(at) < LOOKUP_MISS_DAYS * DAY


def record_lookup_misses(state: dict[str, Any], terms: list[str], now: float) -> None:
    misses: dict[str, float] = state.setdefault("lookup_misses", {})
    for term in terms:
        misses[term] = now
    fresh = sorted(
        ((t, float(at)) for t, at in misses.items() if now - float(at) < LOOKUP_MISS_DAYS * DAY),
        key=lambda pair: pair[1],
    )
    state["lookup_misses"] = dict(fresh[-MAX_LOOKUP_MISSES:])


def queue_for_lookup(state: dict[str, Any], term: str, now: float) -> bool:
    """说法进待查队列让百科判断是不是真的流行语：有界、去重，30 天内查过没查到的不排。返回是否排进去了。"""

    queue: list[str] = state.setdefault("lookup_queue", [])
    if term in queue or len(queue) >= MAX_LOOKUP_QUEUE or lookup_missed(state, term, now):
        return False
    queue.append(term)
    return True


def done_today(state: dict[str, Any], name: str, day: str) -> bool:
    return bool(state.get("done_on", {}).get(name) == day)


def mark_done(state: dict[str, Any], name: str, day: str) -> None:
    state.setdefault("done_on", {})[name] = day


def roll_day(state: dict[str, Any], day: str) -> None:
    """跨日（她的一天，凌晨 5 点分界，见 ``days.py``）重置当天计数；活动日志不清，滚动窗口还要用。"""

    if state.get("day") != day:
        state["day"]            = day
        state["sessions_today"] = 0
        state[OWN_CALLS]        = 0
        state[WATCH_CALLS]      = 0


def calls_today(state: dict[str, Any], counter: str, day: str) -> int:
    """``counter`` 这份预算在 ``day`` 用掉的次数；状态还停在前一天时是 0。"""

    return int(state.get(counter, 0)) if state.get("day") == day else 0


def call_limit(cfg: LifeConfig, counter: str) -> int:
    """``counter`` 这份预算每天的上限；``FORCED`` 不受上限限制，用不到它。"""

    return cfg.max_watch_llm_calls_per_day if counter == WATCH_CALLS else cfg.max_llm_calls_per_day


async def reserve_llm_call(
    store: LifeStore, day: str, limit: int, counter: str = OWN_CALLS
) -> bool:
    """先把 ``counter`` 这份预算的当天计数 +1 并落盘再调用模型，已经到 ``limit`` 时返回 False；失败不退还，
    重启不清零。``FORCED`` 不计当天数、不看 ``limit``。每次都在当天统计里记一笔（``CALL_STATS``）。"""

    def reserve(s: LifeStore) -> bool:
        roll_day(s.state, day)
        if counter != FORCED:
            used = int(s.state.get(counter, 0))
            if used >= limit:
                return False
            s.state[counter] = used + 1
        stats.bump(s.state, day, {CALL_STATS[counter]: 1})
        return True

    return await store.mutate(reserve)
