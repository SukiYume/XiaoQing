"""B站指定分 P 的解析、字幕区间和有界媒体处理；下载与本地解码分别设限。"""

from __future__ import annotations

import math
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import aiohttp

from core.shared.bounded_http import SafeHttpError, UnsafeUrlError, fetch_public_redirect
from core.shared.process_tree import run_process

from ..safety import clean_text, is_blocked
from .base import Fetcher, SourceError, SourceItem, as_dict, as_list, require_ok, to_int
from .bilibili import API, REFERER
from .media_http import MEDIA_HOST_SUFFIXES, ByteBudget, media_input

MAX_WINDOW        = 300
MAX_DOWNLOAD      = 160 * 1024 * 1024
MAX_FRAMES        = 12
MAX_CAPTION_CHARS = 18000
AUDIO_BITRATE     = 32000  # 交给转写的单声道 MP3 码率，bit/s；120 秒一段约 480 KB
AUDIO_SLACK_BYTES = 8192  # 音频文件上限在时长 × 码率之外多留的字节：文件头和帧对齐
_ID               = re.compile(r"(?:BV[0-9A-Za-z]{10}|av[1-9][0-9]{0,15})\Z")
_WEB_HOSTS        = frozenset({"b23.tv", "www.bilibili.com", "m.bilibili.com", "bilibili.com"})


@dataclass(frozen=True, slots=True)
class VideoRequest:
    link  : str
    start : float        = 0
    end   : float | None = MAX_WINDOW  # None 表示从 start 读到当前分 P 结束。
    resume: bool         = False  # all 没给开始秒：同一个视频上次没读完时从停下的地方接着读


def parse_request(args: str) -> VideoRequest:
    """命令使用绝对秒数；all 读取剩余全片（没给开始秒时接着上次没读完的地方），数值区间最多五分钟。"""
    parts = args.split()
    if len(parts) not in (1, 2, 3) or len(parts) == 2 and parts[1].lower() != "all":
        raise ValueError("用法：/life watch <B站链接或BV号> [all | 开始秒 结束秒 | 开始秒 all]")
    link = parts[0].strip("<>")
    locate(link)
    try:
        start = float(parts[1]) if len(parts) == 3 else 0
        end   = (
            None
            if len(parts) >= 2 and parts[-1].lower() == "all"
            else (float(parts[2]) if len(parts) == 3 else MAX_WINDOW)
        )
    except ValueError as exc:
        raise ValueError("开始和结束时间请填写秒数。") from exc
    if (
        not math.isfinite(start)
        or start < 0
        or end is not None
        and (not math.isfinite(end) or end <= start or end - start > MAX_WINDOW)
    ):
        raise ValueError(
            "开始秒需为非负有限数；数值区间需满足开始秒 < 结束秒且最多 300 秒，all 读取剩余全片。"
        )
    return VideoRequest(link, start, end, resume=len(parts) == 2)


def locate(link: str) -> tuple[str, int]:
    """链接或 BV／av 号 -> (BV／av 号, 分 P)；b23.tv 短链接的号要跟一次跳转才知道，返回 ("", 1)。不认识时抛 ``ValueError``。"""

    if _ID.fullmatch(link):
        return link, 1
    try:
        parsed = urlsplit(link)
        if (
            parsed.scheme not in ("https", "http")
            or parsed.hostname not in _WEB_HOSTS
            or parsed.username
            or parsed.password
            or parsed.port not in (None, 80, 443)
        ):
            raise ValueError
        if parsed.hostname == "b23.tv" and re.fullmatch(r"/[A-Za-z0-9]+/?", parsed.path):
            return "", 1
        match = re.fullmatch(r"/video/(BV[0-9A-Za-z]{10}|av[1-9][0-9]{0,15})/?", parsed.path)
        page  = int(parse_qs(parsed.query).get("p", ["1"])[0])
        if match and 1 <= page <= 10000:
            return match[1], page
    except ValueError:
        pass
    raise ValueError("请提供有效的 B站视频链接、b23.tv 短链接或 BV／av 号。")


async def resolve(fetch: Fetcher, request: VideoRequest, blocked: tuple[str, ...]) -> SourceItem:
    identity, page = locate(request.link)
    if not identity:
        link = "https://" + request.link.split("://", 1)[1]
        try:
            # 得到标准视频地址后直接走详情 API，短链解析只消费重定向头。
            for _ in range(3):
                redirect = await fetch_public_redirect(
                    link, allowed_hosts=_WEB_HOSTS, timeout_seconds=10
                )
                if redirect is None:
                    break
                link = redirect
                identity, page = locate(link)
                if identity:
                    break
        except (SafeHttpError, UnsafeUrlError, aiohttp.ClientError, TimeoutError) as exc:
            raise SourceError("bili_video", "short_link_failed") from exc
        if not identity:
            raise SourceError("bili_video", "short_link_failed")
    params  = {"bvid": identity} if identity.startswith("BV") else {"aid": identity[2:]}
    payload = require_ok(
        "bili_video",
        await fetch.get_json(f"{API}/x/web-interface/view", params=params, referer=REFERER),
    )
    data  = as_dict(payload.get("data"))
    pages = as_list(data.get("pages"))
    if not 1 <= page <= len(pages):
        raise SourceError("bili_video", "part_not_found")
    part = as_dict(pages[page - 1])
    cid, duration = to_int(part.get("cid")), to_int(part.get("duration"))
    bvid, aid = str(data.get("bvid", "")), to_int(data.get("aid"))
    if not _ID.fullmatch(bvid) or not cid or not duration or not aid:
        raise SourceError("bili_video", "invalid_metadata")
    if (identity.startswith("BV") and bvid != identity) or (
        identity.startswith("av") and aid != int(identity[2:])
    ):
        raise SourceError("bili_video", "identity_mismatch")
    if request.start >= duration:
        raise ValueError(f"开始时间超出了 P{page} 的时长（{duration} 秒）。")
    title = clean_text(data.get("title"), 100)
    if len(pages) > 1:
        title += f" · P{page} {clean_text(part.get('part'), 60)}"
    description = clean_text(data.get("desc"), 4000)
    if is_blocked(title + description, blocked):
        raise SourceError("bili_video", "blocked_topic")
    return SourceItem(
        item_id    = f"bili:{aid}:{cid}",
        source     = "bili_video",
        title      = title,
        text       = description[:300],
        url        = f"{REFERER}video/{bvid}/?p={page}",
        heat       = 0,
        tags       = (),
        uploader   = clean_text(as_dict(data.get("owner")).get("name"), 80),
        duration_s = duration,
        desc_raw   = description,
        cid        = cid,
    )


def captions_in(
    rows: list[Any], windows: list[tuple[float, float]], blocked: tuple[str, ...]
) -> tuple[list[dict[str, Any]], bool]:
    """字幕文档的原始时间行（``subtitle.read_body``）里落在这几段区间内的逐句字幕。

    返回（[{start, end, text}]，是否截断）；合计达到 ``MAX_CAPTION_CHARS`` 字或单句超长时记截断。
    """
    result: list[dict[str, Any]] = []
    chars                        = 0
    partial                      = False
    for raw in rows:
        row = as_dict(raw)
        try:
            begin, finish = float(row["from"]), float(row["to"])
        except (KeyError, TypeError, ValueError):
            continue
        if not math.isfinite(begin + finish) or finish <= begin:
            continue
        if not any(finish > start and begin < end for start, end in windows):
            continue
        text = clean_text(row.get("content"), 1000)
        if not text or is_blocked(text, blocked):
            continue
        if chars + len(text) > MAX_CAPTION_CHARS:
            return result, True
        partial = partial or len(str(row.get("content", ""))) > 1000
        result.append({"start": begin, "end": finish, "text": text})
        chars += len(text)
    return result, partial


def _stream(rows: Any, *, video: bool) -> dict[str, Any]:
    choices = [r for r in as_list(rows) if isinstance(r, dict)]
    if video:
        avc     = [r for r in choices if str(r.get("codecs", "")).startswith("avc")]
        choices = avc or choices
    return min(choices, key=lambda r: to_int(r.get("bandwidth")) or 2**32, default={})


async def streams(fetch: Fetcher, bvid: str, cid: int) -> tuple[dict[str, Any], dict[str, Any]]:
    payload = require_ok(
        "bili_playurl",
        await fetch.get_json(
            f"{API}/x/player/playurl",
            referer = REFERER,
            params  = {"bvid": bvid, "cid": str(cid), "qn": "16", "fnval": "16", "fourk": "0"},
        ),
    )
    dash = as_dict(as_dict(payload.get("data")).get("dash"))
    video, audio = _stream(dash.get("video"), video=True), _stream(dash.get("audio"), video=False)
    if not video and not audio:
        raise SourceError("bili_video", "media_unavailable")
    return video, audio


def media_urls(stream: dict[str, Any]) -> list[str]:
    urls = [stream.get("baseUrl") or stream.get("base_url")]
    urls += as_list(stream.get("backupUrl") or stream.get("backup_url"))
    safe = []
    for value in urls[:4]:
        if not isinstance(value, str):
            continue
        try:
            parsed = urlsplit(value)
            host   = parsed.hostname or ""
            if (
                parsed.scheme == "https"
                and parsed.port in (None, 443)
                and not parsed.username
                and not parsed.password
                and any(host == s or host.endswith("." + s) for s in MEDIA_HOST_SUFFIXES)
            ):
                safe.append(value)
        except ValueError:
            continue
    return safe


def open_stream(stream: dict[str, Any], budget: ByteBudget):
    """远端媒体通过有界 Range 代理按需读取。"""
    return media_input(media_urls(stream), budget)


async def _ffmpeg(args: list[str]) -> str:
    executable = shutil.which("ffmpeg")
    if not executable:
        raise SourceError("bili_video", "ffmpeg_missing")
    result = await run_process(
        [
            executable,
            "-nostdin",
            "-hide_banner",
            "-y",
            "-threads",
            "1",
            "-filter_threads",
            "1",
            *args,
        ],
        timeout           = 35,
        max_capture_bytes = 128 * 1024,
    )
    if result.exit_code != 0 or result.timed_out or result.output_limited:
        raise SourceError("bili_video", "decode_failed")
    return result.stderr


def frame_times(start: float, end: float, count: int) -> list[float]:
    """区间内均匀取 ``count`` 个截图时刻（秒，至多每 5 秒一张、不超过 ``MAX_FRAMES``），末张离终点留 0.5 秒。"""

    count = min(count, MAX_FRAMES, max(1, math.ceil((end - start) / 5)))
    return [start + max(0, end - start - 0.5) * n / max(1, count - 1) for n in range(count)]


async def frame(source: Path | str, output: Path, at: float) -> tuple[float, bytes]:
    log = await _ffmpeg(
        [
            "-ss",
            str(at),
            "-protocol_whitelist",
            "file,pipe,http,tcp",
            "-i",
            str(source),
            "-frames:v",
            "1",
            "-an",
            "-vf",
            "showinfo,scale=640:640:force_original_aspect_ratio=decrease",
            "-q:v",
            "5",
            "-fs",
            "200000",
            str(output),
        ]
    )
    if not output.exists() or not 0 < output.stat().st_size <= 200000:
        raise SourceError("bili_video", "frame_missing")
    match = re.search(r"pts_time:([0-9.e+-]+)", log)
    if match is None:
        raise SourceError("bili_video", "frame_time_missing")
    return round(at + float(match[1]), 3), output.read_bytes()


async def audio_chunk(source: Path | str, output: Path, start: float, end: float) -> bytes:
    """截 ``start``–``end`` 秒的音频，转成 16 kHz 单声道 MP3；文件大小按时长和码率封顶。"""

    limit = int((end - start) * AUDIO_BITRATE / 8) + AUDIO_SLACK_BYTES
    await _ffmpeg(
        [
            "-ss",
            str(start),
            "-protocol_whitelist",
            "file,pipe,http,tcp",
            "-i",
            str(source),
            "-t",
            str(end - start),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-b:a",
            str(AUDIO_BITRATE),
            "-fs",
            str(limit),
            str(output),
        ]
    )
    if not output.exists() or not 0 < output.stat().st_size < limit:
        raise SourceError("bili_video", "audio_missing")
    return output.read_bytes()


async def duration(path: Path | str) -> float:
    executable = shutil.which("ffprobe")
    if not executable:
        raise SourceError("bili_video", "ffprobe_missing")
    result = await run_process(
        [
            executable,
            "-v",
            "error",
            "-protocol_whitelist",
            "file,pipe,http,tcp",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        timeout           = 10,
        max_capture_bytes = 8192,
    )
    try:
        value = float(result.stdout.strip())
    except ValueError as exc:
        raise SourceError("bili_video", "duration_missing") from exc
    if result.exit_code != 0 or not math.isfinite(value) or value <= 0:
        raise SourceError("bili_video", "duration_missing")
    return value
