"""xiaoqing_life 测试共用的假 HTTP、假模型、假上下文、假视频媒体、人设卡文件与固定样例。"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest

from core.interfaces import PluginCapabilities
from core.router import build_command_catalog_node
from plugins.xiaoqing_life.config import LifeConfig, parse_life_config
from plugins.xiaoqing_life.persona_bridge import Presence
from plugins.xiaoqing_life.sources import subtitle
from plugins.xiaoqing_life.sources import video as media
from plugins.xiaoqing_life.sources.base import SourceError
from plugins.xiaoqing_life.stores import LifeStore
from tests.helpers.paths import REPOSITORY_ROOT
from tests.helpers.settings_snapshot import settings_snapshot

SHANGHAI = ZoneInfo("Asia/Shanghai")
# 和生产一样从 plugin.json 发布的 /life 命令目录；/life 按 Core 由它解析到的子命令分发。
LIFE_ROOT = build_command_catalog_node(
    "xiaoqing_life",
    json.loads(
        (REPOSITORY_ROOT / "plugins" / "xiaoqing_life" / "plugin.json").read_text(encoding="utf-8")
    )["commands"][0],
    root=True,
)


def at(hour: int, minute: int = 0, day: int = 5) -> datetime:
    return datetime(2026, 11, day, hour, minute, tzinfo=SHANGHAI)


FREE = Presence("free", "", None)


def new_store(tmp_path: Path) -> LifeStore:
    """空的网上生活存储（落在 ``tmp_path/life``）。"""

    store = LifeStore(tmp_path / "life")
    store.load()
    return store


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


def bili_video(aid: int, title: str, desc: str = "简介", **extra: Any) -> dict[str, Any]:
    return {
        "aid"  : aid,
        "bvid" : f"BV{aid}",
        "title": title,
        "desc" : desc,
        "owner": {"name": "up"},
        "tname": "科技",
        "stat" : {"view": 1000 + aid, "like": 10},
        **extra,
    }


def popular_payload(*videos: dict[str, Any]) -> dict[str, Any]:
    return {"code": 0, "data": {"list": list(videos)}}


def comments_payload(*replies: dict[str, Any]) -> dict[str, Any]:
    return {"code": 0, "data": {"replies": list(replies)}}


def bili_reply(
    text: str, like: int = 5, pictures: tuple[str, ...] = (), sub: tuple[str, ...] = ()
) -> dict[str, Any]:
    return {
        "content": {
            "message" : text,
            "pictures": [{"img_src": url} for url in pictures],
        },
        "like"   : like,
        "replies": [{"content": {"message": s}} for s in sub],
    }


class FakeAI:
    """记录调用的假 ``capabilities.ai``；回复按队列给出。"""

    def __init__(self, *replies: Any) -> None:
        self.replies                                       = list(replies)
        self.calls: list[tuple[str, list[dict[str, Any]]]] = []

    async def complete(self, route: str, messages: list[dict[str, Any]], **_: Any) -> Any:
        return SimpleNamespace(content=await self.complete_text(route, messages))

    async def complete_text(self, route: str, messages: list[dict[str, Any]]) -> str:
        self.calls.append((route, messages))
        reply = self.replies.pop(0) if self.replies else ""
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, str) else json.dumps(reply)


def make_cfg(**options: Any) -> LifeConfig:
    return parse_life_config({"enabled": True, **options})


def make_context(
    tmp_path: Path,
    *,
    life: Mapping[str, Any] | None = None,
    ai: FakeAI | None              = None,
    session: Any                   = None,
) -> SimpleNamespace:
    """带完整 ai route 配置的假插件上下文。"""

    options = {
        "enabled": True,
        "ai"     : {"routes": {"reasoning": {"models": ["m"]}, "vision": {"models": ["m"]}}},
        **(life or {}),
    }
    config = {
        "timezone": "Asia/Shanghai",
        "bot_name": "小青",
        "plugins" : {"xiaoqing_life": options},
    }
    context = SimpleNamespace(
        data_dir     = tmp_path / "data",
        plugin_dir   = tmp_path / "plugin",
        state        = {},
        http_session = session,
        request_id   = "req-1",
        capabilities=PluginCapabilities(ai=ai or FakeAI()),
        config=config,
    )
    context.get_settings_snapshot = lambda: settings_snapshot(config=context.config)
    context.get_command_catalog = lambda: (LIFE_ROOT,)
    return context


@asynccontextmanager
async def _local_media(stream: Any, budget: Any) -> AsyncIterator[str]:
    yield "local-media"


def install_fake_media(monkeypatch: pytest.MonkeyPatch, *, length: float = 600.0) -> None:
    """视频媒体的边界换成可控的：播放地址、本机入口、截图、时长和音频切段；默认没有字幕。

    ``length`` 是音频流的时长（秒）；切出来的每段音频按 120 秒算，截图落在要的时刻上。
    """

    monkeypatch.setattr(subtitle, "read_body", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        media, "streams", AsyncMock(return_value=({"kind": "video"}, {"kind": "audio"}))
    )
    monkeypatch.setattr(media, "open_stream", _local_media)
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


def write_persona_card(
    context: SimpleNamespace, tmp_path: Path, routine: tuple[str, ...] | None
) -> None:
    """给上下文配一张真实的人设卡文件，带这组〔作息〕。

    ``None`` 表示人设卡文件不存在（读不到人设卡）；空元组是只有人物事实、没有〔作息〕的卡。
    写了不合格式的作息条目时，人设卡读入时就被拒绝，和读不到人设卡一样退回 ``quiet_hours``。
    """

    tmp_path.mkdir(parents=True, exist_ok=True)
    card = tmp_path / "persona.md"
    card.unlink(missing_ok=True)
    if routine is not None:
        lines   = "\n".join(f"- {line}" for line in routine)
        section = f"\n\n## 作息〔作息〕\n{lines}" if routine else ""
        card.write_text(f"## 基本情况\n是个学生。{section}\n", encoding="utf-8")
    context.config["persona_file"] = str(card)
