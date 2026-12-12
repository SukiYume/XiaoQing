"""
arXiv 当日列表获取模块。

运行时只读取 astro-ph/new 网页；训练数据使用独立的数据准备脚本，避免两套抓取入口并存。
"""

import logging
import os
import re
from datetime import datetime

import pandas as pd
import requests
from bs4 import BeautifulSoup

from core.shared.bounded_http import (
    HTML_MIME_POLICY,
    BodyLimits,
    BoundedHttpError,
    RedirectPolicy,
    requests_request_bounded,
)
from core.shared.log import LogEvent

from .utils import load_plugin_config

log = logging.getLogger(__name__)

# 空结果的列定义（避免魔法字面量重复）
_EMPTY_COLUMNS  = ["arXiv ID", "Title", "Abstract"]
_ABS_HREF_RE    = re.compile(r"/abs/(\d{4}\.\d{4,5})")
_ENGLISH_MONTHS = {
    "january"  : 1,
    "february" : 2,
    "march"    : 3,
    "april"    : 4,
    "may"      : 5,
    "june"     : 6,
    "july"     : 7,
    "august"   : 8,
    "september": 9,
    "october"  : 10,
    "november" : 11,
    "december" : 12,
}
_HTML_BODY_LIMITS = BodyLimits(
    max_wire_bytes=4 * 1024 * 1024, max_decoded_bytes=8 * 1024 * 1024, max_decompression_ratio=20
)
_ARXIV_REDIRECT_POLICY = RedirectPolicy(
    max_hops                      = 3,
    allowed_schemes               = frozenset({"http", "https"}),
    same_origin_only              = True,
    allow_https_upgrade_same_host = True,
)


def _fetch_arxiv_page() -> BeautifulSoup | None:
    """读取配置中的列表页，按代理和超时设置抓取有界 HTML。"""

    config  = load_plugin_config().get("arxiv", {})
    url     = config.get("url", "https://arxiv.org/list/astro-ph/new")
    timeout = config.get("timeout", 30)
    proxy   = os.getenv("ARXIV_PROXY") or config.get("proxy")
    proxies = {"http": proxy, "https": proxy} if proxy else None
    # 只有走代理时才允许关掉证书校验。
    verify = proxies is None or config.get("use_ssl_verify", True) is not False
    if not verify:
        log.warning(LogEvent("page.tls_verify_disabled", proxy_configured=True))

    try:
        response = requests_request_bounded(
            "GET",
            url,
            limits          = _HTML_BODY_LIMITS,
            mime_policy     = HTML_MIME_POLICY,
            redirect_policy = _ARXIV_REDIRECT_POLICY,
            headers         = {"User-Agent": "Mozilla/5.0"},
            request_kwargs  = {"timeout": timeout, "proxies": proxies, "verify": verify},
        )
    except (requests.RequestException, BoundedHttpError) as err:
        log.warning(LogEvent("page.fetch_failed", error=err))
        return None

    return BeautifulSoup(response.body, "html.parser")


def get_today_arxiv() -> pd.DataFrame:
    """
    从 arXiv 网页获取今日论文列表（含标题和摘要）

    从页面的 <p class="mathjax"> 中提取摘要，若某篇论文没有摘要则为空字符串。

    Returns:
        包含 'arXiv ID', 'Title', 'Abstract' 列的 DataFrame
    """
    soup = _fetch_arxiv_page()
    if soup is None:
        return pd.DataFrame(columns=_EMPTY_COLUMNS)

    dl_element = soup.find("dl")
    if not dl_element:
        log.warning(LogEvent("page.no_listing"))
        return pd.DataFrame(columns=_EMPTY_COLUMNS)

    records = []
    for dt in dl_element.find_all("dt"):
        link = dt.find("a", href=_ABS_HREF_RE)
        if not link:
            continue

        match = _ABS_HREF_RE.search(link["href"])
        if not match:
            continue
        arxiv_id = match.group(1)

        dd = dt.find_next_sibling("dd")
        if not dd:
            continue

        title_div = dd.find("div", class_="list-title")
        if not title_div:
            continue

        title = title_div.get_text(strip=True)
        title = re.sub(r"^Title:\s*", "", title)
        title = re.sub(r"\s+", " ", title).strip()

        # 提取摘要（在 <p class="mathjax"> 中）
        abstract_p = dd.find("p", class_="mathjax")
        abstract = ""
        if abstract_p:
            abstract = abstract_p.get_text(strip=True)
            abstract = re.sub(r"\s+", " ", abstract).strip()

        records.append({"arXiv ID": arxiv_id, "Title": title, "Abstract": abstract})

    if not records:
        log.warning(LogEvent("articles.none"))
        return pd.DataFrame(columns=_EMPTY_COLUMNS)

    data = pd.DataFrame.from_records(records, columns=_EMPTY_COLUMNS)
    log.info(LogEvent("articles.found", count=len(data)))

    return data


def check_arxiv_update_date() -> str | None:
    """从新论文列表的日期标题中读取 ISO 日期。"""

    soup = _fetch_arxiv_page()
    if soup is None:
        return None

    # arXiv 的标题使用英文月份，独立于机器的区域设置。
    for heading in soup.find_all("h3"):
        match = re.search(
            r"Showing new listings for\s+\w+,\s+(\d+)\s+(\w+)\s+(\d{4})",
            heading.get_text(strip=True),
        )
        if match is None:
            continue
        day, month_name, year = match.groups()
        month = _ENGLISH_MONTHS.get(month_name.casefold())
        if month is None:
            continue
        try:
            date_str = datetime(int(year), month, int(day)).date().isoformat()
        except ValueError:
            continue
        log.info(LogEvent("update_date.found", date=date_str))
        return date_str
    log.warning(LogEvent("update_date.missing"))
    return None
