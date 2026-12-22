"""小青观测站，公开、不用登录。主程序由 Core 监听端口，单独预览时用 ``python -m`` 运行这个文件。"""

from __future__ import annotations

import argparse
import html
import re
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import uvicorn
from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from core.sdk.persona import PersonaCard, clock_text, day_key, life_day
from core.sdk.web import public_site
from core.shared.constants import DEFAULT_CONFIG_TIMEZONE

from . import persona_bridge
from .config import SESSION_MINUTES, parse_life_config
from .lifecycle import is_experience
from .stores import life_data_directory, read_collection
from .travel import travel_entries

SITE       = Path(__file__).with_name("site")
DAY        = re.compile(r"\d{4}-\d{2}-\d{2}")
DIARY_DATE = re.compile(r"\d{4}-(?:\d{2}-\d{2}|W\d{2})")
PAGES      = ("", "live", "diary", "timeline", "travel", "research", "gallery", "stats", "guide")
ACTIVITIES = {
    "hot_scroll"     : "翻翻热榜",
    "interest_dive"  : "找感兴趣的视频",
    "thread_continue": "查小课题的资料",
    "work_on"        : "整理自己的小作品",
    "term_lookup"    : "翻百科查词",
}


def _clock(root: Path, moment: datetime | None) -> tuple[dict, ZoneInfo, datetime]:
    """运行目录的配置、配置的时区，和这个时区里的此刻（``moment`` 缺省为现在）。"""

    config = read_collection(root / "config/config.json", dict)
    zone   = ZoneInfo(config.get("timezone") or DEFAULT_CONFIG_TIMEZONE)
    now    = moment.astimezone(zone) if moment is not None else datetime.now(zone)
    return config, zone, now


def live_status(root: Path, moment: datetime | None = None) -> dict:
    config, zone, now = _clock(root, moment)
    cfg = parse_life_config(config.get("plugins", {}).get("xiaoqing_life", {}))
    if persona_file := (config.get("persona_file") or "").strip():
        config["persona_file"] = str(root / "config" / persona_file)
    card     = PersonaCard.configured(config)
    presence = persona_bridge.presence(card, cfg, now)
    activity = presence.activity or "自由时间"
    scene    = "desk"
    if presence.availability == "asleep":
        scene = "rest"
    elif any(word in activity for word in ("吃饭", "午饭", "晚饭", "早饭", "食堂")):
        scene = "meal"
    elif "天文社" in activity:
        scene = "club"
    elif "刷番" in activity:
        scene = "anime"
    elif "校园岔路" in activity:
        scene = "campus"
    elif "奶茶" in activity:
        scene = "tea"
    elif "掌机" in activity:
        scene = "game"
    elif "图书馆" in activity:
        scene = "library"
    elif presence.availability == "busy" or "上课" in activity:
        scene = "classroom"
    state    = read_collection(life_data_directory(root, config) / "state.json", dict)
    current  = state.get("current", {})
    recorded = cfg.enabled and current.get("start", 0) <= now.timestamp() < current.get("end", 0)
    if recorded and current.get("choice") in ACTIVITIES:
        scene, activity = "desk", ACTIVITIES[current["choice"]]
    else:
        recorded = False
    return {
        "at"      : now.isoformat(timespec="seconds"),
        "zone"    : zone.key,
        "scene"   : scene,
        "activity": activity,
        "source"  : "生活记录" if recorded else "日常作息",
        # 作息卡的各个时段；``drift`` 是起止每天各浮动多少分钟以内
        "routine": [
            {
                "days"        : slot.when,
                "start"       : clock_text(slot.start),
                "end"         : clock_text(slot.end),
                "drift"       : slot.drift,
                "activity"    : slot.activity,
                "availability": slot.availability,
            }
            for slot in card.slots
        ],
    }


def archive(root: Path, moment: datetime | None = None) -> dict:
    config, zone, now = _clock(root, moment)
    directory = life_data_directory(root, config)
    cfg       = parse_life_config(config.get("plugins", {}).get("xiaoqing_life", {}))

    def past(collection: str, key: str):
        rows = read_collection(directory / f"{collection}.json", list)
        return sorted(
            (r for r in rows if 0 < r[key] <= now.timestamp()),
            key     = lambda r: r[key],
            reverse = True,
        )

    # 日记带着它写到的当天的小事（钟点和一句话），周记没有
    journal = [
        {
            "date"  : r.get("day") or r.get("week"),
            "kind"  : r["kind"],
            "text"  : r["text"],
            "events": r["events"] if r["kind"] == "diary" else [],
        }
        for r in past("journal", "at")
        if r["kind"] in ("diary", "weekly") and r["text"] and (r.get("day") or r.get("week"))
    ]
    episodes = [
        {
            "at"      : datetime.fromtimestamp(r["at"], zone).isoformat(timespec="minutes"),
            "day"     : day_key(datetime.fromtimestamp(r["at"], zone)),
            "title"   : r["title"],
            "reaction": r["reaction"] or r["gist"],
        }
        for r in past("episodes", "at")
        if r["share"] and r["title"] and is_experience(r)
    ]
    learnings = [
        {"topic": r["topic"], "text": r["text"], "verified": r["confidence"] == "verified"}
        for r in past("learnings", "created_at")
        if r["topic"] and r["text"]
    ]
    threads = [
        {"title": r["title"], "status": r["status"]}
        for r in past("threads", "updated_at")
        if r["title"] and r["status"]
    ]
    stats = read_collection(directory / "state.json", dict).get("stats", {})
    week  = []
    for days_ago in range(6, -1, -1):
        day = (life_day(now) - timedelta(days=days_ago)).isoformat()
        row        = stats.get(day, {})
        activities = {choice: row.get(f"session.{choice}", 0) for choice in SESSION_MINUTES}
        studied    = activities["thread_continue"]
        week.append(
            {
                "day"        : day,
                "recorded"   : day in stats,
                "experiences": row.get("experience", 0),
                "sessions"   : sum(activities.values()),
                "activities" : activities,
                "rounds"     : row.get("thread_continue.rounds") if studied else 0,
                "findings"   : row.get("thread_continue.findings") if studied else 0,
                "terms"      : row.get("terms_seen", 0),
                "hits"       : row.get("term_lookup.hits", 0),
                "misses"     : row.get("term_lookup.misses", 0),
            }
        )
    return {
        "journal"  : journal,
        "episodes" : episodes,
        "threads"  : threads,
        "learnings": learnings,
        "week"     : week,
        # 经历保留的天数：记录日历只铺这么长，免得大半格子一直空着。
        "keep_days": cfg.episode_keep_days,
        "zone"     : zone.key,
    }


def _widget_url(root: Path, override: str | None) -> str:
    if override is not None:
        return override.strip()
    config = read_collection(root / "config/config.json", dict)
    raw    = config.get("plugins", {}).get("xiaoqing_life", {}).get("live2d_widget_url")
    return raw.strip() if isinstance(raw, str) else ""


def create_app(root: Path, *, widget_url: str | None = None) -> Starlette:
    def page(_request: Request) -> Response:
        document = (SITE / "index.html").read_text(encoding="utf-8")
        if url := _widget_url(root, widget_url):
            tag = f'<script src="{html.escape(url, quote=True)}" data-edition="chibi" data-theme="dark" defer></script>'
            document = document.replace("</body>", f"  {tag}\n</body>", 1)
        return HTMLResponse(document)

    def api(read: Callable[[Path], Any]) -> Callable[[Request], Response]:
        def endpoint(_request: Request) -> Response:
            try:
                return JSONResponse(read(root), headers={"Cache-Control": "no-store"})
            except (OSError, ValueError, KeyError, TypeError):
                return JSONResponse({"error": "生活记录暂时读不到。"}, 503)

        return endpoint

    def travel_photo(request: Request) -> Response:
        day, number = request.path_params["day"], request.path_params["number"]
        path = life_data_directory(root) / "travel" / day / f"{number}.webp"
        if not (DAY.fullmatch(day) and number in {"1", "2"} and path.is_file()):
            raise HTTPException(404)
        return FileResponse(path)

    def diary(request: Request) -> Response:
        if not DIARY_DATE.fullmatch(request.path_params["date"]):
            raise HTTPException(404)
        return page(request)

    return Starlette(
        routes=[
            *(Route(f"/{name}", page) for name in PAGES),
            Route("/diary/{date}", diary),
            Route("/api/live", api(live_status)),
            Route("/api/archive", api(archive)),
            Route("/api/travel", api(travel_entries)),
            Route("/travel-media/{day}/{number}.webp", travel_photo),
            Mount("/assets", StaticFiles(directory=SITE / "assets")),
        ]
    )


def main() -> None:
    from core.shared.config import default_root

    parser = argparse.ArgumentParser(description="小青观测站")
    parser.add_argument("--root", type=Path, default=default_root(), help="小青的运行目录")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=12002)
    parser.add_argument(
        "--widget-url",
        default = None,
        help    = "覆盖 plugins.xiaoqing_life.live2d_widget_url，按需注入通用 Live2D 挂件脚本",
    )
    args = parser.parse_args()
    site = create_app(args.root.resolve(), widget_url=args.widget_url)
    uvicorn.run(public_site(site), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
