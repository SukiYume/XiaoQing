"""GitHub Trending 插件的命令、HTML、网络和历史边界测试。"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch
from urllib.parse import urlsplit

import aiohttp
import pytest

from core.bounded_http import BoundedHttpResponse
from core.constants import MAX_MESSAGE_TEXT_LENGTH
from core.interfaces import DeliveryTarget, PluginCapabilities, PluginPrincipal
from core.message import PluginRequest
from core.public_errors import PUBLIC_ERROR_PREFIX
from plugins.github import main as github
from tests.helpers import app_test_support
from tests.helpers.assertions import text_segments_text
from tests.helpers.companion_test_support import CompanionHarness
from tests.helpers.http import AiohttpResponse, QueuedAiohttpSession
from tests.helpers.settings_snapshot import with_settings_reader

temp_app_root = app_test_support.temp_app_root


SAMPLE_TRENDING_HTML = """
<!doctype html>
<html><body>
  <article class="Box-row">
    <h2><a href="/octocat/Hello-World">octocat / Hello-World</a></h2>
    <p>A sample repository for testing</p>
    <span itemprop="programmingLanguage">Python</span>
    <a href="/octocat/Hello-World/stargazers">1,234</a>
    <a href="/octocat/Hello-World/forks">56</a>
    <span class="d-inline-block float-sm-right">78 stars today</span>
  </article>
  <article class="Box-row">
    <h2><a href="/torvalds/linux">torvalds / linux</a></h2>
    <p>Linux kernel source tree</p>
    <span itemprop="programmingLanguage">C</span>
    <a href="/torvalds/linux/stargazers">150k</a>
    <a href="/torvalds/linux/forks">10,000</a>
    <span>123 stars this week</span>
  </article>
</body></html>
"""


@pytest.fixture
def context(tmp_path: Path) -> SimpleNamespace:
    return with_settings_reader(
        SimpleNamespace(
            data_dir     = tmp_path,
            secrets      = {"plugins": {"github": {"proxy": ""}}},
            http_session = None,
            request_id   = "github-test",
        )
    )


@pytest.fixture
def event() -> dict[str, Any]:
    return {"user_id": 12345}


def _safe_html(html: str, *, charset: str | None = "utf-8") -> BoundedHttpResponse:
    return BoundedHttpResponse(
        url     = "https://github.com/trending?since=daily",
        status  = 200,
        body    = html.encode("utf-8"),
        charset = charset,
        headers = {"Content-Type": "text/html; charset=utf-8"},
    )


def _repository(index: int = 1, *, description: str = "description") -> dict[str, str]:
    return {
        "owner"       : "owner",
        "name"        : f"repo-{index}",
        "full_name"   : f"owner/repo-{index}",
        "url"         : f"https://github.com/owner/repo-{index}",
        "description" : description,
        "language"    : "Python",
        "stars"       : "100",
        "forks"       : "10",
        "stars_gained": "5 stars today",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("args", "expected_range"),
    [("", "daily"), ("daily", "daily"), ("weekly", "weekly"), ("monthly", "monthly")],
)
async def test_handle_routes_complete_range_argument(
    context: SimpleNamespace,
    event: dict[str, Any],
    args: str,
    expected_range: str,
) -> None:
    fetch = AsyncMock(return_value=_safe_html(SAMPLE_TRENDING_HTML))
    with patch.object(github, "fetch_public_html", new=fetch):
        result = await github.handle(
            PluginRequest(command="github", args=args, event=event), context
        )
    assert "octocat/Hello-World" in str(result)
    fetch.assert_awaited_once()
    assert fetch.await_args.args[0] == f"https://github.com/trending?since={expected_range}"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "args,expected",
    [
        ("yearly", "未知时间范围"),
        ("daily extra", "用法"),
        ('"unfinished', "引号"),
        ("daily\n", "控制字符"),
        ("x" * 65, "不能超过"),
    ],
)
async def test_handle_rejects_invalid_arguments_without_fetching(
    context: SimpleNamespace,
    event: dict[str, Any],
    args: str,
    expected: str,
) -> None:
    fetch = AsyncMock(return_value=_safe_html(SAMPLE_TRENDING_HTML))
    with patch.object(github, "fetch_public_html", new=fetch):
        result = await github.handle(
            PluginRequest(command="github", args=args, event=event), context
        )
    assert expected in text_segments_text(result)
    fetch.assert_not_awaited()


@pytest.mark.asyncio
async def test_direct_fetch_is_pinned_bounded_and_saved(context: SimpleNamespace) -> None:
    fetch = AsyncMock(return_value=_safe_html(SAMPLE_TRENDING_HTML))
    with patch.object(github, "fetch_public_html", new=fetch):
        result = await github.handle(
            PluginRequest(command="github", args="daily", event={}), context
        )

    rendered = str(result)
    assert "octocat/Hello-World" in rendered
    assert "78 stars today" in rendered
    assert (context.data_dir / "trending_daily_latest.json").is_file()
    kwargs = fetch.await_args.kwargs
    assert kwargs["timeout_seconds"] == 15
    assert kwargs["allowed_hosts"] == {urlsplit(fetch.await_args.args[0]).hostname}
    assert "Authorization" not in kwargs["headers"]


@pytest.mark.asyncio
async def test_invalid_proxy_returns_actionable_configuration_error(
    context: SimpleNamespace,
) -> None:
    context.secrets["plugins"]["github"]["proxy"] = "ftp://proxy.example"
    result = await github.handle(PluginRequest(command="github", args="", event={}), context)
    assert "代理" in str(result)
    assert PUBLIC_ERROR_PREFIX not in str(result)


@pytest.mark.asyncio
async def test_fetch_errors_are_bounded_for_manual_and_scheduled_paths(
    context: SimpleNamespace,
) -> None:
    # 代理路径：HTTP 会话返回 502，真实的有界请求抛出状态错误。
    context.secrets["plugins"]["github"]["proxy"] = "http://proxy.example:8080"
    context.http_session                          = QueuedAiohttpSession(
        AiohttpResponse(b"", media_type="text/html", status=502)
    )
    assert "HTTP 502" in str(
        await github.handle(PluginRequest(command="github", args="daily", event={}), context)
    )
    context.secrets["plugins"]["github"]["proxy"] = ""
    with patch.object(
        github,
        "fetch_public_html",
        new=AsyncMock(side_effect=aiohttp.ClientError("network detail")),
    ):
        with pytest.raises(aiohttp.ClientError, match="network detail"):
            await github.scheduled(context)


def test_parse_current_shape_and_period_stats() -> None:
    repositories = github._parse_trending_html(SAMPLE_TRENDING_HTML)
    assert len(repositories) == 2
    assert repositories[0] == {
        "owner"       : "octocat",
        "name"        : "Hello-World",
        "full_name"   : "octocat/Hello-World",
        "url"         : "https://github.com/octocat/Hello-World",
        "description" : "A sample repository for testing",
        "language"    : "Python",
        "stars"       : "1234",
        "forks"       : "56",
        "stars_gained": "78 stars today",
    }
    assert repositories[1]["stars"] == "150k"
    assert repositories[1]["forks"] == "10000"
    assert repositories[1]["stars_gained"] == "123 stars this week"


def test_parse_uses_defaults_and_skips_bad_or_duplicate_paths() -> None:
    html = """
    <article class="Box-row"><h2><a href="/Owner/Repo">spoofed text</a></h2></article>
    <article class="Box-row"><h2><a href="/owner/repo">duplicate</a></h2></article>
    <article class="Box-row"><h2><a href="/single">bad</a></h2></article>
    <article class="Box-row"><h2><a href="https://evil.example/a/b">bad</a></h2></article>
    <article class="Box-row"><h2><a href="/owner/.">bad</a></h2></article>
    <article class="Box-row"><h2>missing link</h2></article>
    """
    repositories = github._parse_trending_html(html)
    assert len(repositories) == 1
    assert repositories[0]["full_name"] == "Owner/Repo"
    assert repositories[0]["description"] == "无描述"
    assert repositories[0]["language"] == "未知"
    assert repositories[0]["stars"] == "0"


def test_parse_removes_hidden_content_controls_and_bounds_fields() -> None:
    description = "visible\x00" + "x" * 400
    language    = "Py\x7fthon"
    html        = f"""
    <script>page secret</script>
    <article class="Box-row">
      <h2><a href="/owner/repo">owner/repo</a></h2>
      <p><script>field secret</script>{description}</p>
      <span itemprop="programmingLanguage">{language}</span>
    </article>
    """
    repository = github._parse_trending_html(html)[0]
    assert "secret" not in str(repository)
    assert "\x00" not in repository["description"]
    assert "\x7f" not in repository["language"]
    assert len(repository["description"]) == github.MAX_DESCRIPTION_CHARS


def test_parse_has_html_and_article_budgets() -> None:
    with pytest.raises(ValueError, match="character"):
        github._parse_trending_html("x" * (github.MAX_HTML_CHARS + 1))
    with pytest.raises(TypeError):
        github._parse_trending_html(b"html")  # type: ignore[arg-type]

    articles = "".join(
        f'<article class="Box-row"><h2><a href="/o/r{index}">o/r{index}</a></h2></article>'
        for index in range(github.MAX_REPOSITORIES + 5)
    )
    assert len(github._parse_trending_html(articles)) == github.MAX_REPOSITORIES


def test_format_never_exceeds_onebot_text_budget() -> None:
    repositories = [
        _repository(index, description="x" * github.MAX_DESCRIPTION_CHARS) for index in range(1, 30)
    ]
    rendered = github._format_trending(
        repositories,
        "monthly",
        now=datetime(2030, 1, 1, tzinfo=UTC),
    )
    assert len(rendered) <= MAX_MESSAGE_TEXT_LENGTH
    assert "GitHub 每月趋势" in rendered
    assert rendered.count("https://github.com/") <= github.MAX_OUTPUT_REPOSITORIES


def test_save_history_writes_latest_snapshot_and_prunes_per_range(
    context: SimpleNamespace,
) -> None:
    history_dir = context.data_dir / "history"
    history_dir.mkdir()
    start = date(2020, 1, 1)
    for offset in range(github.MAX_HISTORY_FILES_PER_RANGE + 5):
        snapshot_date = start + timedelta(days=offset)
        (history_dir / f"trending_daily_{snapshot_date.isoformat()}.json").write_text("{}")
    unrelated = history_dir / "keep.txt"
    unrelated.write_text("keep", encoding="utf-8")

    github._save_history([_repository()], "daily", context)

    latest = json.loads(
        (context.data_dir / "trending_daily_latest.json").read_text(encoding="utf-8")
    )
    assert latest["time_range"] == "daily"
    assert latest["count"] == 1
    assert len(list(history_dir.glob("trending_daily_*.json"))) == 90
    assert unrelated.read_text(encoding="utf-8") == "keep"


def test_github_history_remains_valid_under_concurrent_writers(tmp_path: Path) -> None:
    context = SimpleNamespace(data_dir=tmp_path)

    def save(index: int) -> None:
        github._save_history(
            [{"full_name": f"owner/repo-{index}", "url": "https://github.com/o/r"}],
            "daily",
            context,
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(save, range(24)))

    latest = json.loads((tmp_path / "trending_daily_latest.json").read_text(encoding="utf-8"))
    assert latest["count"] == 1
    assert latest["repositories"][0]["full_name"].startswith("owner/repo-")


def test_save_history_refuses_symlinked_history_directory(
    context: SimpleNamespace,
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    history = context.data_dir / "history"
    try:
        history.symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"directory symlinks are unavailable: {exc}")
    with pytest.raises(ValueError, match="real directory"):
        github._save_history([_repository()], "daily", context)
    assert not list(outside.iterdir())


# ──────────────────── 主动素材 ────────────────────

OWNER = 10001  # 部署配置 offer_scopes 里写的人
# 每日榜单：第 1、3、4 个项目命中默认关键词，第 2 个的描述里只有 aims，不算 ai
OFFER_TRENDING_HTML = """
<html><body>
  <article class="Box-row">
    <h2><a href="/acme/agent-kit">acme / agent-kit</a></h2>
    <p>An AI agent framework</p>
    <span itemprop="programmingLanguage">Python</span>
    <a href="/acme/agent-kit/stargazers">9,876</a>
    <span>543 stars today</span>
  </article>
  <article class="Box-row">
    <h2><a href="/torvalds/linux">torvalds / linux</a></h2>
    <p>Linux kernel source tree that aims to stay small</p>
    <span itemprop="programmingLanguage">C</span>
  </article>
  <article class="Box-row">
    <h2><a href="/fast/serve">fast / serve</a></h2>
    <p>Serving LLMs at scale</p>
    <span itemprop="programmingLanguage">Rust</span>
  </article>
  <article class="Box-row">
    <h2><a href="/late/agents">late / agents</a></h2>
    <p>More agents</p>
    <span itemprop="programmingLanguage">Python</span>
  </article>
</body></html>
"""


def _offer_context(
    context: SimpleNamespace, companion: Any, *, options: dict[str, Any] | None = None
) -> SimpleNamespace:
    """定时任务的身份：声明了账本服务，部署配置让 ``OWNER`` 的账本收热门项目。"""

    context.config = {"plugins": {"github": options or {"offer_scopes": (f"u{OWNER}",)}}}
    context.capabilities = PluginCapabilities(is_system=True, companion=companion)
    context.list_plugins = lambda: ["github", "xiaoqing_companion"]
    return context


@pytest.mark.asyncio
async def test_scheduled_offers_send_the_hottest_matching_repositories_once(
    context: SimpleNamespace, tmp_path: Path
) -> None:
    harness = CompanionHarness(tmp_path / "companion", f"u{OWNER}")
    _offer_context(context, harness.service("github"))
    fetch = AsyncMock(return_value=_safe_html(OFFER_TRENDING_HTML))

    with patch.object(github, "fetch_public_html", new=fetch):
        assert await github.scheduled_offers(context) == [], "不发群消息"
        # 再跑一次（项目第二天还在榜上）：账本认得出来，不会多出一条
        await github.scheduled_offers(context)

    offers = harness.inbox(f"u{OWNER}")
    assert [(offer["dedupe_key"], offer["tags"]) for offer in offers] == [
        ("trending:acme/agent-kit", ["github", "ai", "agent", "python"]),
        ("trending:fast/serve", ["github", "llm"]),
    ], "按榜单顺序取命中关键词的前两个"
    first = offers[0]
    assert (first["source"], first["kind"]) == ("github", "trending")
    assert first["title"] == "GitHub 热门项目 acme/agent-kit"
    assert first["source_ref"] == "https://github.com/acme/agent-kit"
    assert "An AI agent framework" in first["detail"] and "543 stars today" in first["detail"]
    fresh = first["expires_at"] - first["offered_at"]
    assert fresh == pytest.approx(github.OFFER_FRESH_SECONDS, abs=5)
    assert not (context.data_dir / "history").exists(), "递素材的抓取不写历史快照"


@pytest.mark.asyncio
async def test_configured_keywords_choose_the_repositories_and_their_tags(
    context: SimpleNamespace, tmp_path: Path
) -> None:
    harness = CompanionHarness(tmp_path / "companion", f"u{OWNER}")
    options = {"offer_scopes": (f"u{OWNER}",), "offer_keywords": ("RUST", "kernel", "x" * 25)}
    _offer_context(context, harness.service("github"), options=options)
    fetch = AsyncMock(return_value=_safe_html(OFFER_TRENDING_HTML))

    with patch.object(github, "fetch_public_html", new=fetch):
        await github.scheduled_offers(context)

    # 关键词转成小写；超过 24 字的不用
    assert [(offer["dedupe_key"], offer["tags"]) for offer in harness.inbox(f"u{OWNER}")] == [
        ("trending:torvalds/linux", ["github", "kernel"]),
        ("trending:fast/serve", ["github", "rust"]),
    ]


def _context(tmp_path: Path, session: QueuedAiohttpSession, *, proxy: str = "") -> SimpleNamespace:
    return with_settings_reader(
        SimpleNamespace(
            http_session = session,
            data_dir     = tmp_path,
            state        = {},
            secrets      = {"plugins": {"github": {"proxy": proxy}}},
        )
    )


@pytest.mark.asyncio
async def test_github_proxy_path_is_exact_origin_and_bounded(tmp_path: Path) -> None:
    html = b"""
    <article class="Box-row">
      <h2><a href="/owner/repo">owner/repo</a></h2>
      <p>bounded</p>
    </article>
    """
    response = AiohttpResponse(
        html,
        media_type = "text/html; charset=utf-8",
        url        = "https://github.com/trending?since=daily",
    )
    session = QueuedAiohttpSession(response)
    context = _context(tmp_path, session, proxy="http://trusted-proxy.test:8080")

    group             = DeliveryTarget("group", 101)
    context.principal = PluginPrincipal(
        kind="scheduled_system", schedule_delivery="broadcast", delivery_targets=(group,)
    )
    (delivery,) = await github.scheduled(context)

    assert delivery.target == group
    assert "owner/repo" in str(delivery.message)
    method, url, kwargs = session.requests[0]
    assert method == "GET"
    assert urlsplit(url).path == "/trending"
    assert urlsplit(url).query == "since=daily"
    assert kwargs["proxy"] == "http://trusted-proxy.test:8080"
    assert kwargs["timeout"] == 15
    assert kwargs["allow_redirects"] is False
    assert kwargs["auto_decompress"] is False
