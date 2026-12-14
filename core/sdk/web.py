"""插件网页用到的接口：登录的人是谁、怎样以他的身份办事，以及各网页共用的字体和样式。"""

from __future__ import annotations

import hashlib
import hmac
import mimetypes
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.routing import Mount
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

CSRF_HEADER   = "X-CSRF-Token"
_READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

# Python 3.13 之前的标准库类型表不认识 WebP 和 WOFF2；登记后静态文件带着正确的类型送出。
for _media_type, _suffix in (("image/webp", ".webp"), ("font/woff2", ".woff2")):
    mimetypes.add_type(_media_type, _suffix)

# 每个站点的 shared/ 下都有的字体和样式。
SHARED_ASSETS = Mount("/shared", StaticFiles(directory=Path(__file__).with_name("web_assets")))
# 浏览器每次先核对再用缓存，更新后不会把新旧脚本混在一起。
SITE_HEADERS = {"Cache-Control": "no-cache"}


@dataclass(frozen=True)
class WebVisitor:
    """登录了网页的人。身份只来自登录会话，网页参数里写什么都不影响。"""

    account   : str  # 登录时用的账号
    owner     : str  # 数据归属的主账号，每次请求按现在的绑定换算
    csrf_token: str
    _run      : Callable[[Callable[[Any], Awaitable[Any]]], Awaitable[Any]]

    async def run(self, work: Callable[[Any], Awaitable[Any]]) -> Any:
        """执行 ``work(context)``。``context`` 和他此刻私聊这个插件时拿到的一样；网页断开后也会做完。"""

        return await self._run(work)


@dataclass(frozen=True)
class WebAccess:
    """有登录站点的插件拿到的能力（``capabilities.web``），网页服务关着时没有。"""

    url             : str
    running         : bool
    cookie          : Mapping[str, Any]  # 站点自己的 Cookie 也用这些属性
    resolve_owner   : Callable[[str], str]  # 账号现在绑定到的主账号
    issue_login_code: Callable[[], Awaitable[str]]  # 给当前用户签发一次性登录码


def web_visitor(request: Request) -> WebVisitor | None:
    """登录的人，没有登录时为 ``None``。"""

    visitor: WebVisitor | None = request.scope["state"]["visitor"]
    return visitor


def csrf_token(session_id: str) -> str:
    """由会话编号算出的防跨站令牌，网页脚本在写请求里带上它。"""

    return hashlib.sha256(b"xiaoqing-web-csrf\0" + session_id.encode()).hexdigest()


def csrf_accepted(request: Request, expected: str) -> bool:
    """读请求直接放行，写请求要带正确的令牌。"""

    return request.method in _READ_METHODS or hmac.compare_digest(
        request.headers.get(CSRF_HEADER, "").encode(), expected.encode()
    )


class ResponseHeaders:
    """补上站点自己没有写的响应头。"""

    def __init__(self, site: ASGIApp, headers: Mapping[str, str]) -> None:
        self.site, self.headers = site, headers

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                present = MutableHeaders(scope=message)
                for name, value in self.headers.items():
                    present.setdefault(name, value)
            await send(message)

        await self.site(scope, receive, send_with_headers)


def public_site(site: ASGIApp) -> ASGIApp:
    """独立端口上的公开站点。插件单独预览自己的页面时也用它。"""

    return ResponseHeaders(Starlette(routes=[SHARED_ASSETS, Mount("/", site)]), SITE_HEADERS)
