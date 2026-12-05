"""通过命令和定时任务验证 APOD 页面、媒体下载与缓存。"""

import asyncio
import io
import json
import os
import socket
import time
from dataclasses import replace
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from PIL import Image
from yarl import URL

from core.interfaces import DeliveryTarget, PluginCapabilities, PluginPrincipal
from core.message import PluginRequest
from core.scheduler import ScheduledJobSpec, SchedulerManager
from plugins.apod import main as apod
from tests.helpers.companion_test_support import CompanionHarness
from tests.helpers.http import mocked_aiohttp
from tests.helpers.settings_snapshot import with_settings_reader

# NASA Science 主体结构取自 2026-10-02 首页及其 image-article 页面。
SCIENCE_APOD_HTML = """
<html><head><title>APOD - NASA Science</title></head><body>
<header><img src="https://science.nasa.gov/logo.png">
<iframe src="https://www.googletagmanager.com/ns.html"></iframe></header>
<main><h1>Astronomy Picture of the Day</h1>
<div class="hds-media-detail-hero">
<p class="media-detail-hero__subtext">Discover the cosmos!</p>
<div class="media-detail-hero__media">{media}</div>
<{heading}>The Complete <em>Sharpless</em> Catalog</{heading}>
<p class="media-detail-hero__description"><strong>Explanation:</strong>
Today’s <a href="https://example.com/">image</a> contains 313 objects.
<br><br><strong>APOD's email for image submissions has changed.</strong> Announcement
<br><strong>Tomorrow's picture:</strong> next image</p>
<table class="media-detail-hero__meta-table">
<tr><th>Date:</th><td>October 2, 2026</td></tr>
<tr><th>{credit_label}</th><td><a href="https://example.com/">Bing Xin</a></td></tr>
<tr><th>Authors &amp; editors:</th><td>Editors</td></tr>
</table></div><img src="https://science.nasa.gov/related.jpg"></main>
<footer><img src="https://science.nasa.gov/footer.png"></footer></body></html>
"""

SCIENCE_IMAGE = """
<figure><a href="/image-article/apod-test/">
<img src="https://assets.science.nasa.gov/large.png?w=4455&amp;h=5592"
srcset="https://assets.science.nasa.gov/large.png?w=4455&amp;h=5592 4455w,
https://assets.science.nasa.gov/large.png?w=1224&amp;h=1536 1224w,
https://assets.science.nasa.gov/large.png?w=1593&amp;h=2000 1593w"></a></figure>
"""


def science_html(media=SCIENCE_IMAGE, heading="h2", credit_label="Credit:"):
    return SCIENCE_APOD_HTML.format(media=media, heading=heading, credit_label=credit_label)


OLD_PAGE = """<center><b>The Galaxy Center</b></center><p><b>Explanation:</b> Galaxy stars.
<br>Tomorrow's picture: Something else</p><img src="/logo.png"><img src="image/apod260201.jpg">"""
OLD_IMAGE   = "https://science.nasa.gov/apod/image/apod260201.jpg"
SCIENCE_URL = "https://assets.science.nasa.gov/large.png?w=1593&h=2000"
OWNER       = 10001


def png():
    buffer = io.BytesIO()
    Image.new("RGB", (2, 2), "white").save(buffer, "PNG")
    return buffer.getvalue()


@pytest.fixture
def context(tmp_path):
    return with_settings_reader(
        SimpleNamespace(
            data_dir  = tmp_path,
            config    = {"plugins": {"apod": {}}},
            principal = PluginPrincipal(
                kind              = "scheduled_system",
                schedule_delivery = "broadcast",
                delivery_targets  = (DeliveryTarget("group", 101),),
            ),
            capabilities=PluginCapabilities(),
        )
    )


@pytest_asyncio.fixture
async def network(monkeypatch):
    # 固定 DNS 和 aiohttp 响应；保留生产的地址、逐跳重定向、流式字节及 MIME 校验。
    dns = AsyncMock(return_value=[(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("8.8.8.8", 443))])
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", dns)
    with mocked_aiohttp() as transport:
        yield transport


def page(network, html, url=apod.DEFAULT_APOD_URL, **kwargs):
    network.get(url, body=html.encode(), content_type="text/html", **kwargs)


async def query(context, args=""):
    return await apod.handle(PluginRequest(command="apod", args=args, event={}), context)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("heading", "credit"), [("h1", "Credit:"), ("h2", "Credit &amp; Copyright")]
)
async def test_science_image_and_metadata(context, network, heading, credit):
    page(network, science_html(heading=heading, credit_label=credit))
    network.get(SCIENCE_URL, body=png(), content_type="image/png")
    result = await query(context)
    assert [segment["type"] for segment in result] == ["image", "text"]
    message = result[1]["data"]["text"]
    assert "The Complete Sharpless Catalog" in message
    assert "Today’s image contains 313 objects." in message
    assert "日期: October 2, 2026" in message and "署名: Bing Xin" in message
    assert f"原网址: {apod.DEFAULT_APOD_URL}" in message
    assert "Announcement" not in message and "next image" not in message


@pytest.mark.asyncio
async def test_legacy_image_cache_reuse_and_corruption_recovery(context, network):
    page(network, OLD_PAGE, repeat=True)
    network.get(OLD_IMAGE, body=png(), content_type="image/png", repeat=True)
    first = await query(context)
    assert first[0]["type"] == "image" and first[0]["data"]["file"].startswith("file:")
    assert "The Galaxy Center" in str(first) and "Galaxy stars" in str(first)
    assert "Something else" not in str(first)
    (cached,) = (context.data_dir / "images").glob("*.png")
    assert cached.read_bytes() == png()
    assert await query(context) == first
    requests = network.requests[("GET", URL(OLD_IMAGE))]
    assert len(requests) == 1
    cached.write_bytes(b"truncated")
    assert await query(context) == first
    assert len(requests) == 2 and cached.read_bytes() == png()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "media",
    [
        '<iframe src="https://www.youtube.com/embed/apod"></iframe><img src="/poster.png">',
        '<video poster="/poster.png"><source src="https://example.com/apod.mp4"></video>',
        '<video src="https://example.com/apod.mp4"></video>',
    ],
)
async def test_science_video_ignores_tracking_and_posters(context, network, media):
    page(network, science_html(media=media))
    result  = await query(context)
    message = result[0]["data"]["text"]
    assert message.startswith(
        ("https://www.youtube.com/embed/apod", "https://example.com/apod.mp4")
    )
    assert "googletagmanager" not in message and "日期: October 2, 2026" in message
    assert len(network.requests) == 1


@pytest.mark.asyncio
async def test_legacy_relative_video_uses_final_page_address(context, network):
    final                                    = "https://apod.nasa.gov/redirected/day/page.html"
    context.config["plugins"]["apod"]["url"] = apod.LEGACY_APOD_URL
    network.get(apod.DEFAULT_APOD_URL, status=302, headers={"Location": final})
    page(network, '<iframe src="../media/video"></iframe>', final)
    result = await query(context)
    assert result[0]["data"]["text"].startswith("https://apod.nasa.gov/redirected/media/video")
    assert len(network.requests) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "html",
    [
        science_html(media='<img src="https://outside.example/img.jpg">'),
        '<main><img src="/logo.png"><iframe src="https://example.com/tracker"></iframe></main>',
        '<img src="/static/logo.png"><img src="/static/banner.png">',
    ],
)
async def test_unsupported_media_does_not_fetch_auxiliary_assets(context, network, html):
    page(network, html)
    result = await query(context)
    assert "不支持" in result[0]["data"]["text"]
    assert len(network.requests) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["type", "mismatch", "size", "pixels", "corrupt", "unavailable"])
async def test_failed_image_returns_page_text_without_caching(
    context, network, monkeypatch, reason
):
    page(network, OLD_PAGE)
    if reason == "size":
        monkeypatch.setattr(apod, "IMAGE_LIMITS", replace(apod.IMAGE_LIMITS, max_bytes=8))
    if reason == "pixels":
        monkeypatch.setattr(apod, "IMAGE_LIMITS", replace(apod.IMAGE_LIMITS, max_pixels=3))
    media_type = {"type": "text/plain", "mismatch": "image/jpeg"}.get(reason, "image/png")
    network.get(
        OLD_IMAGE,
        content_type = media_type,
        body         = b"truncated" if reason == "corrupt" else png(),
        status       = 503 if reason == "unavailable" else 200,
    )
    result = await query(context)
    assert [item["type"] for item in result] == ["text"]
    text = result[0]["data"]["text"]
    assert "图片暂时下载失败" in text and OLD_IMAGE in text
    assert "The Galaxy Center" in text and "Galaxy stars" in text
    assert not list((context.data_dir / "images").glob("*.*"))


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["down", "private-dns", "redirect-outside"])
async def test_page_failures_have_actionable_feedback(context, network, monkeypatch, scenario):
    url = "https://astronomy.example/today"
    context.config["plugins"]["apod"].update(url=url, allowed_hosts=["astronomy.example"])
    if scenario == "private-dns":
        dns = AsyncMock(
            return_value=[(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 443))]
        )
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", dns)
    elif scenario == "redirect-outside":
        network.get(url, status=302, headers={"Location": "https://other.example/page"})
    else:
        network.get(url, status=503)
    result   = await query(context)
    expected = "网络错误" if scenario == "down" else "请检查 DNS、代理或 allowed_hosts 配置"
    assert expected in result[0]["data"]["text"]
    assert len(network.requests) == (0 if scenario == "private-dns" else 1)


@pytest.mark.asyncio
async def test_command_arguments_are_bounded_without_fetching(context, network):
    assert "基本用法" in str(await query(context, "help"))
    result = await query(context, "unknown" * 40)
    assert "未知命令" in str(result) and len(result[0]["data"]["text"]) < 100
    assert not network.requests


@pytest.mark.asyncio
async def test_scheduled_picture_offer_reuses_cached_image_once(context, network, tmp_path):
    harness = CompanionHarness(tmp_path / "companion", f"u{OWNER}")
    context.config["plugins"]["apod"]["offer_scopes"] = [f"u{OWNER}"]
    context.capabilities = PluginCapabilities(is_system=True, companion=harness.service("apod"))
    page(network, science_html(), repeat=True)
    network.get(SCIENCE_URL, body=png(), content_type="image/png")
    manual = await query(context)
    assert harness.inbox(f"u{OWNER}") == []
    for _ in range(2):
        (delivery,) = await apod.scheduled(context)
        assert delivery.target == DeliveryTarget("group", 101)
        assert list(delivery.message) == manual
    (offer,) = harness.inbox(f"u{OWNER}")
    assert (offer["source"], offer["kind"], offer["tags"]) == (
        "apod",
        "apod",
        ["astronomy", "apod"],
    )
    assert offer["title"] == "NASA 每日天文图：The Complete Sharpless Catalog"
    assert offer["media"]["caption"] == "The Complete Sharpless Catalog"
    cached = Path(offer["media"]["path"])
    assert cached.parent == context.data_dir / "images" and cached.read_bytes() == png()


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["video", "ledger-down"])
async def test_scheduled_broadcast_continues_without_an_offer(context, network, tmp_path, reason):
    harness = CompanionHarness(tmp_path / "companion", f"u{OWNER}")
    context.config["plugins"]["apod"]["offer_scopes"] = [f"u{OWNER}"]
    context.capabilities = PluginCapabilities(is_system=True, companion=harness.service("apod"))
    harness.down = reason == "ledger-down"
    if reason == "video":
        page(network, science_html(media='<video src="https://example.com/apod.mp4"></video>'))
    else:
        page(network, science_html())
        network.get(SCIENCE_URL, body=png(), content_type="image/png")
    (delivery,) = await apod.scheduled(context)
    assert delivery.target == DeliveryTarget("group", 101)
    assert delivery.message[0]["type"] == ("image" if reason == "ledger-down" else "text")
    assert harness.inbox(f"u{OWNER}") == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "host", ["apod.nasa.gov", "science.nasa.gov", "assets.science.nasa.gov", "apod.example"]
)
async def test_configured_host_uses_its_dns_policy(context, network, monkeypatch, host):
    dns = AsyncMock(
        return_value=[(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("198.18.0.68", 443))]
    )
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", dns)
    url = f"https://{host}/day"
    context.config["plugins"]["apod"].update(url=url, allowed_hosts=["Apod.Example."])
    page(network, '<iframe src="https://video.example/today"></iframe>', url)
    message = str(await query(context))
    if host == "apod.example":
        assert "网络安全检查失败" in message and not network.requests
    else:
        assert "https://video.example/today" in message and len(network.requests) == 1


@pytest.mark.asyncio
async def test_cache_evicts_oldest_image(context, network, monkeypatch):
    monkeypatch.setattr(apod, "IMAGE_CACHE_LIMITS", replace(apod.IMAGE_CACHE_LIMITS, max_entries=1))
    directory = context.data_dir / "images"
    for day in ("260201", "260202"):
        page(network, OLD_PAGE.replace("260201", day))
        network.get(OLD_IMAGE.replace("260201", day), body=png(), content_type="image/png")
        assert (await query(context))[0]["type"] == "image"
        (cached,) = directory.glob("*.png")
        if day == "260201":
            first = cached
            old   = time.time() - 60
            os.utime(first, (old, old))
    assert not first.exists() and cached.read_bytes() == png()


@pytest.mark.asyncio
async def test_daily_schedule_uses_deployment_timezone(context):
    manifest = json.loads(Path(apod.__file__).with_name("plugin.json").read_text("utf-8"))
    (entry,) = manifest["schedule"]
    scheduler = SchedulerManager("America/Los_Angeles")
    try:
        scheduler.register_jobs(
            [
                ScheduledJobSpec(
                    entry["id"], partial(getattr(apod, entry["handler"]), context), entry["cron"]
                )
            ]
        )
        job = scheduler.scheduler.get_job(entry["id"])
        assert str(job.trigger.timezone) == "America/Los_Angeles"
        assert (job.next_run_time.hour, job.next_run_time.minute) == (13, 30)
    finally:
        await scheduler.shutdown_async()
