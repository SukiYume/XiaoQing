"""xiaoqing_life 测试共用的假 HTTP、假模型、假上下文、假视频媒体、人设卡文件与固定样例。"""

from __future__ import annotations

import random
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest

from core.sdk.interfaces import PluginCapabilities
from plugins.xiaoqing_life.activity import SessionDeps
from plugins.xiaoqing_life.config import LifeConfig, parse_life_config
from plugins.xiaoqing_life.sources import subtitle
from plugins.xiaoqing_life.sources import video as media
from plugins.xiaoqing_life.sources.base import SourceError, SourceItem
from plugins.xiaoqing_life.stores import WATCH_CALLS, LifeStore
from plugins.xiaoqing_life.threads import open_thread
from plugins.xiaoqing_life.video import VideoReader
from tests.helpers.plugin_manager_test_support import shipped_commands
from tests.helpers.settings_snapshot import FakeAI, plugin_test_context

# 和生产一样从 plugin.json 发布的 /life 命令目录；/life 按 Core 由它解析到的子命令分发。
_LIFE_ROOT = shipped_commands("xiaoqing_life", None)[0].catalog


def at(hour: int, minute: int = 0, day: int = 5) -> datetime:
    return datetime(2026, 11, day, hour, minute, tzinfo=ZoneInfo("Asia/Shanghai"))


def new_store(tmp_path: Path) -> LifeStore:
    """空的网上生活存储（落在 ``tmp_path/life``）。"""

    store = LifeStore(tmp_path / "life")
    store.load()
    return store


def episode_row(**fields: Any) -> dict[str, Any]:
    """一条字段齐全的经历（和生产里每条经历都有的字段一致）；用关键字覆盖。"""

    return {
        "id"              : "e1",
        "at"              : 0.0,
        "activity"        : "hot_scroll",
        "auto"            : False,
        "chat_topic"      : "",
        "cues"            : [],
        "depth"           : "skim",
        "feeling"         : "meh",
        "gist"            : "",
        "highlight"       : "",
        "highlight_from"  : "",
        "item_id"         : "bili:1",
        "reaction"        : "",
        "share"           : False,
        "source"          : "bili_popular",
        "subtitle_partial": False,
        "tags"            : [],
        "term_keys"       : [],
        "thread_id"       : "",
        "title"           : "视频",
        "topics"          : [],
        "uploader"        : "",
        "url"             : "",
        "video"           : {},
        **fields,
    }


def thread_row(**fields: Any) -> dict[str, Any]:
    """一个字段齐全的小课题（由开题的函数生成）；用关键字覆盖。"""

    thread = open_thread(
        [], LifeConfig(max_open_threads=1), title="小课题", why="", next_query="", now=0.0
    )
    assert thread is not None
    return {**thread, **fields}


class FakeFetcher:
    """按 URL 片段匹配的假取材；值可以是载荷、异常或接收参数的函数。"""

    def __init__(self, routes: Mapping[str, Any]) -> None:
        self.routes                                  = dict(routes)
        self.calls: list[tuple[str, dict[str, str]]] = []
        self.public_calls: list[str]                 = []

    async def get_json(
        self, url: str, *, params: Mapping[str, str] | None = None, referer: str = ""
    ) -> Any:
        self.calls.append((url, dict(params or {})))
        for key, value in self.routes.items():
            if key in url:
                if isinstance(value, Exception):
                    raise value
                return value(params) if callable(value) else value
        raise SourceError("fake", "no_route")

    async def get_public_json(self, url: str) -> Any:
        """字幕文件（hdslb）：与 ``get_json`` 同样按片段路由，另记在 ``public_calls``。"""

        self.public_calls.append(url)
        return await self.get_json(url)

    async def get_xml(
        self, url: str, *, params: Mapping[str, str] | None = None, referer: str = ""
    ) -> bytes:
        value = await self.get_json(url, params=params, referer=referer)
        return value if isinstance(value, bytes) else str(value).encode("utf-8")


async def skip_video(item: SourceItem) -> SourceItem:
    """点开的视频不看（不读字幕、不截图、不转写）。"""

    return item


def session_deps(
    store: LifeStore, fetch: Any, complete: Any, now: Callable[[], datetime], **fields: Any
) -> SessionDeps:
    """一次上网的依赖（生产里由 ``main`` 按配置拼好）；``fields`` 覆盖其中任意一项。

    默认点开的视频不看、梗图不收；朋友请她看视频的阅读器不连模型，这里的用例不走那条路。
    """

    values: dict[str, Any] = {
        "fetch"        : fetch,
        "complete"     : complete,
        "rng"          : random.Random(1),
        "now"          : now,
        "persona"      : "",
        "reasoning_ok" : True,
        "activity_text": "",
        "download"     : None,
        "vision"       : None,
        "video_read"   : skip_video,
        "watch_reader" : VideoReader(None, store, LifeConfig(), fetch, now, counter=WATCH_CALLS),
        **fields,
    }
    return SessionDeps(**values)


def bili_video(aid: int, title: str, **extra: Any) -> dict[str, Any]:
    return {
        "aid"  : aid,
        "bvid" : f"BV{aid}",
        "title": title,
        "desc" : "简介",
        "owner": {"name": "up"},
        "tname": "科技",
        "stat" : {"view": 1000 + aid, "like": 10},
        **extra,
    }


def popular_payload(*videos: dict[str, Any]) -> dict[str, Any]:
    return {"code": 0, "data": {"list": list(videos)}}


def comments_payload(*replies: dict[str, Any]) -> dict[str, Any]:
    return {"code": 0, "data": {"replies": list(replies)}}


def bili_reply(text: str, like: int = 5, sub: tuple[str, ...] = ()) -> dict[str, Any]:
    return {
        "content": {"message": text, "pictures": []},
        "like"   : like,
        "replies": [{"content": {"message": s}} for s in sub],
    }


def make_cfg(**options: Any) -> LifeConfig:
    return parse_life_config({"enabled": True, **options})


def make_context(tmp_path: Path, *, ai=None, session=None, plain_card=False, **life):
    options = {
        "enabled": True,
        "ai"     : {"routes": {"reasoning": ["m"], "vision": ["m"], "transcription": ["a"]}},
        **life,
    }
    config = {
        "timezone": "Asia/Shanghai",
        "bot_name": "小青",
        "plugins" : {"xiaoqing_life": options},
    }
    if plain_card:
        tmp_path.mkdir(parents=True, exist_ok=True)
        card = tmp_path / "persona.md"
        card.write_text("## 基本情况\n是个学生。\n", encoding="utf-8")
        config["persona_file"] = str(card)
    return plugin_test_context(
        tmp_path,
        "xiaoqing_life",
        config       = config,
        data_dir     = tmp_path / "data",
        http_session = session,
        capabilities=PluginCapabilities(ai=ai or FakeAI()),
        get_command_catalog = lambda: (_LIFE_ROOT,),
        request_id          = "req-1",
    )


def install_fake_media(monkeypatch: pytest.MonkeyPatch, *, length: float = 600.0) -> None:
    """视频媒体的边界换成可控的：播放地址、本机入口、截图、时长和音频切段；默认没有字幕。

    ``length`` 是音频流的时长（秒）；切出来的每段音频按 120 秒算，截图落在要的时刻上。
    """

    monkeypatch.setattr(subtitle, "read_body", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        media, "streams", AsyncMock(return_value=({"kind": "video"}, {"kind": "audio"}))
    )
    monkeypatch.setattr(media, "open_stream", lambda stream, budget: nullcontext("local-media"))
    monkeypatch.setattr(
        media, "frame", AsyncMock(side_effect=lambda _source, _output, at: (at, b"jpeg"))
    )
    monkeypatch.setattr(
        media,
        "duration",
        AsyncMock(side_effect=lambda source: length if source == "local-media" else 120),
    )
    monkeypatch.setattr(media, "audio_chunk", AsyncMock(return_value=b"mp3"))


def fixed_clock(moment: datetime) -> Callable[[Any], datetime]:
    return lambda _context: moment


@pytest.fixture(name="store")
def life_store(tmp_path):
    return new_store(tmp_path)
