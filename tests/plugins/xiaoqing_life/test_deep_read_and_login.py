"""深读（简介 / 置顶 / UP 主回复 / 字幕 / 百科 / 维基）与 B站 扫码登录。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import random
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from multidict import CIMultiDict

from core.delivery import SENSITIVE_ACTION_KEY
from core.message import PluginRequest
from plugins.xiaoqing_life import bili_auth
from plugins.xiaoqing_life import main as life_main
from plugins.xiaoqing_life.activity import SessionDeps
from plugins.xiaoqing_life.planner import HOT_SCROLL, Decision
from plugins.xiaoqing_life.session import run_session
from plugins.xiaoqing_life.sources import subtitle
from plugins.xiaoqing_life.sources.base import (
    BoundedFetcher,
    SourceError,
)
from plugins.xiaoqing_life.stores import LifeStore
from tests.helpers.http import QueuedAiohttpSession, aiohttp_json_response
from tests.helpers.xiaoqing_life_test_support import (
    FakeAI,
    FakeFetcher,
    at,
    bili_reply,
    bili_video,
    comments_payload,
    fixed_clock,
    make_cfg,
    make_context,
    new_store,
    popular_payload,
)

pytestmark = pytest.mark.asyncio

MOMENT = at(14, 0)

IMG_URL = "https://i0.hdslb.com/bfs/wbi/7cd084941338484aae1ad9425b84077c.png"
SUB_URL = "https://i0.hdslb.com/bfs/wbi/4932caff0ff746eab6f01bf08b70ac45.png"
WBI_KEY = "ea1db124af3c7062474693fa704f4ff8"  # 官方示例里这两个文件名对应的 mixin key

SECRET_SESS = "sess-secret-9f3a"
SECRET_JCT  = "jct-secret-77c1"
SECRET_REF  = "refresh-secret-5e2d"
QR_KEY      = "QRKEYSECRET1234"
QR_URL      = f"https://account.bilibili.com/h5/account-h5/auth?qrcode_key={QR_KEY}"
OWNER       = 4242


@pytest.fixture(autouse=True)
def _fresh_wbi_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subtitle, "_wbi_cache", None)


def _page(**extra: Any) -> dict[str, Any]:
    reply = {
        "content": {"message": "UP主置顶：本期的完整说明，欢迎讨论。"},
        "member" : {"mid": "99"},
    }
    return {
        "upper"      : {"mid": 99},
        "top_replies": [reply],
        "replies"    : [
            {
                "content": {"message": "路人评论"},
                "like"   : 3,
                "replies": [
                    {"content": {"message": "UP主回复一"}, "member": {"mid": "99"}},
                    {"content": {"message": "路人楼中楼"}, "member": {"mid": "7"}},
                    {"content": {"message": "UP主回复二"}, "member": {"mid": 99}},
                ],
            }
        ],
        **extra,
    }


async def test_wbi_mixin_key_and_signature_known_values() -> None:
    assert subtitle.mixin_key(IMG_URL, SUB_URL) == WBI_KEY
    assert subtitle.mixin_key("https://x/short.png", SUB_URL) == ""
    signed   = subtitle.sign({"bvid": "BV1xx411c7mD", "cid": "123456"}, WBI_KEY, 1700000000)
    expected = hashlib.md5(
        f"bvid=BV1xx411c7mD&cid=123456&wts=1700000000{WBI_KEY}".encode()
    ).hexdigest()
    assert signed["w_rid"] == expected == "7efd24a7599a55b8a36489705227eae5"
    assert signed["wts"] == "1700000000"
    again = subtitle.sign({"cid": "123456", "bvid": "BV1xx411c7mD"}, WBI_KEY, 1700000000)
    assert again == signed  # 与参数顺序无关、结果稳定


def _body(count: int, width: int = 0) -> list[dict[str, Any]]:
    return [
        {
            "from"   : n * 10.0,
            "to"     : n * 10.0 + 5,
            "content": f"第{n:03d}句" + "星月日火水木金土" * (width // 8 + 1),
        }
        for n in range(count)
    ]


def _subtitle_routes(
    url: str = "//aisubtitle.hdslb.com/bfs/x.json", body: Any = None
) -> dict[str, Any]:
    return {
        "/web-interface/nav": {
            "code": 0,
            "data": {"wbi_img": {"img_url": IMG_URL, "sub_url": SUB_URL}},
        },
        "/player/wbi/v2": {
            "code": 0,
            "data": {"subtitle": {"subtitles": [{"lan": "ai-zh", "subtitle_url": url}]}},
        },
        "aisubtitle.hdslb.com": {"body": body if body is not None else _body(30)},
        "evil.example.com"    : {"body": _body(3)},
    }


class StubCredential:
    def __init__(self, cookie: str = "SESSDATA=stub") -> None:
        self.cookie  = cookie
        self.invalid = False

    def cookie_header(self) -> str:
        return "" if self.invalid else self.cookie

    def mark_invalid(self) -> None:
        self.invalid = True


def _headers(session: QueuedAiohttpSession, index: int = 0) -> dict[str, str]:
    return {k.lower(): v for k, v in session.requests[index][2]["headers"].items()}


async def test_cookie_is_sent_only_to_api_bilibili_com() -> None:
    credential = StubCredential()
    for url, expect in (
        ("https://api.bilibili.com/x/web-interface/nav", True),
        ("https://api.zhihu.com/x", False),
        ("https://weibo.com/ajax", False),
        ("https://baike.baidu.com/api", False),
        ("https://zh.wikipedia.org/w/api.php", False),
        ("https://top.baidu.com/x", False),
    ):
        session = QueuedAiohttpSession(aiohttp_json_response({"code": 0}))
        await BoundedFetcher(session, credential).get_json(url)
        assert ("cookie" in _headers(session)) is expect, url
        if expect:
            assert _headers(session)["cookie"] == "SESSDATA=stub"


async def test_subtitle_file_fetch_has_no_cookie_and_only_hdslb_https() -> None:
    session = QueuedAiohttpSession(aiohttp_json_response({"body": []}))
    out     = await BoundedFetcher(session, StubCredential()).get_public_json(
        "https://aisubtitle.hdslb.com/bfs/x.json"
    )
    assert out == {"body": []}
    headers = _headers(session)
    assert "cookie" not in headers and "referer" not in headers
    for bad in (
        "https://evil.example.com/x.json",
        "http://aisubtitle.hdslb.com/x.json",
        "https://hdslb.com.evil.com/x.json",
        "https://api.bilibili.com/x.json",
        "https://aisubtitle.hdslb.com:8443/x.json",
    ):
        guarded = QueuedAiohttpSession()
        with pytest.raises(SourceError, match="host_not_allowed"):
            await BoundedFetcher(guarded, StubCredential()).get_public_json(bad)
        assert guarded.requests == []


async def test_minus_101_with_cookie_marks_credential_invalid_and_stops_cookies() -> None:
    credential = StubCredential()
    session    = QueuedAiohttpSession(
        aiohttp_json_response({"code": -101}), aiohttp_json_response({"code": 0})
    )
    fetcher = BoundedFetcher(session, credential)
    await fetcher.get_json("https://api.bilibili.com/x/web-interface/nav")
    assert credential.invalid and "cookie" in _headers(session, 0)
    await fetcher.get_json("https://api.bilibili.com/x/web-interface/nav")
    assert "cookie" not in _headers(session, 1)
    # 没带 Cookie 时的 -101（游客）不会把凭证标成失效
    guest = StubCredential(cookie="")
    plain = QueuedAiohttpSession(aiohttp_json_response({"code": -101}))
    await BoundedFetcher(plain, guest).get_json("https://api.bilibili.com/x/web-interface/nav")
    assert not guest.invalid


DESC = "猫为什么爱纸箱。\n本期整理了几个常见的说法。\n欢迎在评论区讨论。"


def _session_fetch(
    *, subtitle_body: Any = None, titles: tuple[str, str] = ("猫猫的一天", "新显卡评测")
) -> FakeFetcher:
    def view(params: Any) -> dict[str, Any]:
        first = params["bvid"] == "BV1"
        return {
            "code": 0,
            "data": {
                "desc"    : DESC if first else "显卡的简介内容",
                "owner"   : {"name": "up"},
                "cid"     : 701 if first else 702,
                "duration": 300,
            },
        }

    def replies(params: Any) -> dict[str, Any]:
        base = comments_payload(bili_reply("哈基米这也太可爱了吧"))
        if params["oid"] == "1":
            base["data"].update(_page())
            base["data"]["replies"] = [
                bili_reply("哈基米这也太可爱了吧"),
                *_page()["replies"],
            ]
        return base

    return FakeFetcher(
        {
            "/popular": popular_payload(bili_video(1, titles[0]), bili_video(2, titles[1])),
            "/web-interface/view": view,
            "/reply/main": replies,
            **_subtitle_routes(body=subtitle_body),
        }
    )


def _deps(fetch: FakeFetcher, ai: FakeAI, **kw: Any) -> SessionDeps:
    return SessionDeps(
        fetch=fetch, complete=ai.complete_text, rng=random.Random(1), now=lambda: MOMENT, **kw
    )


def _cfg(**kw: Any) -> Any:
    return make_cfg(seed_interests=["猫猫"], **kw)


def _hot() -> Decision:
    return Decision(HOT_SCROLL, "best_score", {"source": "bili_popular"})


DIGEST = {
    "looked_at": [
        {"item": "i1", "reaction": "想知道原因", "feeling": "like", "topics": ["猫"]},
        {"item": "i2", "reaction": "有点贵", "feeling": "meh", "topics": ["装机"]},
    ],
    "terms": [
        {
            "term"   : "纸箱",
            "meaning": "猫喜欢待的地方",
            "quote"  : "猫为什么爱纸箱",
            "refs"   : ["p1.1"],
        }
    ],
}


def _calls(fetch: FakeFetcher, fragment: str) -> list[tuple[str, dict[str, str]]]:
    return [c for c in fetch.calls if fragment in c[0]]


async def test_logged_in_session_reads_subtitles_and_marks_the_episode_watched(
    tmp_path: Path,
) -> None:
    store, ai, fetch = new_store(tmp_path), FakeAI(DIGEST), _session_fetch()
    await run_session(store, _cfg(), _hot(), _deps(fetch, ai, subtitles_ok=lambda: True))
    first, second = store.episodes
    assert (first["depth"], first["subtitle_partial"]) == ("watched", False)
    assert (second["depth"], second["subtitle_partial"]) == ("skim", False)
    assert len(_calls(fetch, "player/wbi/v2")) == 1  # 只深读命中兴趣的那一条
    material = json.loads(ai.calls[0][1][1]["content"])["untrusted_material"]["items"]
    kinds    = [p["kind"] for p in material[0]["passages"]]
    assert {"desc", "pinned", "up_reply", "subtitle"} <= set(kinds)
    assert material[1]["passages"] == []
    assert material[0]["passages"][0]["id"] == "p1.1"
    # p 编号上的摘录能核对通过：词条来源是 i1 对应的条目
    assert list(store.terms) == ["纸箱"] and store.terms["纸箱"]["sources"] == ["bili:1"]
    assert "passages" in ai.calls[0][1][0]["content"]  # 消化提示里说明了 passages


def _cookie_doc(sess: str = "old-sess", **extra: Any) -> dict[str, Any]:
    return {
        "cookies": {
            "SESSDATA"  : sess,
            "bili_jct"  : "old-jct",
            "DedeUserID": "1",
            **extra,
        },
        "refresh_token": "old-refresh",
        "uid"          : 1,
        "uname"        : "旧账号",
        "owner"        : OWNER,
        "saved_at"     : 1700000000.0,
    }


def _write(path: Path, doc: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")


def _generate(url: str = QR_URL, key: str = QR_KEY) -> Any:
    return aiohttp_json_response({"code": 0, "data": {"url": url, "qrcode_key": key}})


def _poll(code: int, **extra: Any) -> Any:
    return aiohttp_json_response(
        {"code": 0, "data": {"url": "", "refresh_token": "", "code": code, **extra}}
    )


def _confirmed(*, headers: dict[str, str] | None = None) -> Any:
    url = (
        "https://passport.biligame.com/x/passport-login/web/crossDomain?"
        f"DedeUserID=4321&DedeUserID__ckMd5=ckmd5&SESSDATA={SECRET_SESS}&bili_jct={SECRET_JCT}"
    )
    return aiohttp_json_response(
        {"code": 0, "data": {"url": url, "refresh_token": SECRET_REF, "code": 0}},
        headers=headers,
    )


NAV_OK = {"code": 0, "data": {"isLogin": True, "uname": "测试账号", "mid": 4321}}


def _spi() -> Any:
    return aiohttp_json_response({"code": 0, "data": {"b_3": "BUVID3-ABC", "b_4": "BUVID4-DEF"}})


class Env:
    """一个带假会话、假私聊发送和固定时钟的登录环境。"""

    def __init__(self, tmp_path: Path, *responses: Any, user: int | None = OWNER) -> None:
        self.session                    = QueuedAiohttpSession(*responses)
        self.sent: list[dict[str, Any]] = []
        self.store                      = LifeStore(tmp_path / "data")
        self.store.load()
        self.runtime = life_main.LifeRuntime(self.store)
        self.ticks   = [0.0]

        async def fast_sleep(seconds: float) -> None:
            self.ticks[0] += seconds
            await asyncio.sleep(0)

        self.runtime.login.sleep     = fast_sleep
        self.runtime.login.monotonic = lambda: self.ticks[0]
        self.runtime.login.clock     = lambda: 1_700_000_100.0
        self.send_result: Any        = True

        async def send_action(action: dict[str, Any]) -> Any:
            self.sent.append(action)
            return self.send_result

        self.context = SimpleNamespace(
            http_session    = self.session,
            send_action     = send_action,
            current_user_id = user,
            data_dir        = tmp_path / "data",
        )

    @property
    def login(self) -> bili_auth.BiliLogin:
        return self.runtime.login

    @property
    def credential(self) -> bili_auth.BiliCredential:
        return self.runtime.credential

    def texts(self) -> list[str]:
        out = []
        for action in self.sent:
            for seg in action["params"]["message"]:
                if seg["type"] == "text":
                    out.append(seg["data"]["text"])
        return out

    async def finish(self) -> None:
        task = self.login.pending.task if self.login.pending else None
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)

    def methods(self) -> set[str]:
        return {m for m, _u, _k in self.session.requests}


@pytest.fixture
def protect_calls(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    calls: list[Path] = []
    monkeypatch.setattr(bili_auth, "protect_directory", lambda directory: calls.append(directory))
    return calls


async def test_login_success_saves_credentials_and_only_api_gets_the_cookie(
    tmp_path: Path, protect_calls: list[Path], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    env = Env(
        tmp_path,
        _generate(),
        _poll(86101),
        _poll(86090),
        _confirmed(headers={"Set-Cookie": "DedeUserID__ckMd5=ckmd5; Path=/"}),
        _spi(),
        aiohttp_json_response(NAV_OK),
    )
    reply = await env.login.start(env.context, OWNER)
    assert reply == bili_auth.MSG_STARTED and env.login.pending is not None
    await env.finish()
    assert env.login.pending is None
    # 目录权限收紧函数被调用，指向 secrets 目录
    assert protect_calls == [env.credential.path.parent]
    saved = json.loads(env.credential.path.read_text(encoding="utf-8"))
    assert saved["cookies"] == {
        "DedeUserID"       : "4321",
        "DedeUserID__ckMd5": "ckmd5",
        "SESSDATA"         : SECRET_SESS,
        "bili_jct"         : SECRET_JCT,
        "buvid3"           : "BUVID3-ABC",
        "buvid4"           : "BUVID4-DEF",
    }
    assert (saved["uname"], saved["owner"], saved["uid"], saved["refresh_token"]) == (
        "测试账号",
        OWNER,
        4321,
        SECRET_REF,
    )
    assert env.credential.path == tmp_path / "data" / "secrets" / "bilibili.json"
    assert not env.credential.path.with_suffix(".tmp").exists()
    assert env.store.state["bili_login"] == {"valid": True, "since": 1_700_000_100.0}
    assert "secrets" not in {p.name for p in (tmp_path / "data").glob("*.json")}
    # Cookie 只出现在发往 api.bilibili.com 的 nav 校验上；passport 与 spi 都不带
    by_host = {}
    for index, (_m, url, _k) in enumerate(env.session.requests):
        host = url.split("/")[2]
        by_host.setdefault(host, []).append("cookie" in _headers(env.session, index))
    assert by_host["passport.bilibili.com"] == [False] * 4
    assert by_host["api.bilibili.com"] == [False, True]  # spi 无 Cookie，nav 有
    assert env.methods() == {"GET"}
    # 二维码只发私聊，带敏感动作标记；完成后另发一条成功提示
    qr = env.sent[0]
    assert qr["action"] == "send_private_msg" and qr["params"]["user_id"] == OWNER
    assert qr[SENSITIVE_ACTION_KEY] is True
    assert any(
        seg["type"] == "image" and seg["data"]["file"].startswith("base64://")
        for seg in qr["params"]["message"]
    )
    assert "测试账号" in env.texts()[-1] and env.sent[-1][SENSITIVE_ACTION_KEY] is True
    # 任何地方都没有凭证值或二维码链接
    blob = caplog.text + "".join(env.texts()) + json.dumps(env.store.state) + reply
    for secret in (SECRET_SESS, SECRET_JCT, SECRET_REF, QR_KEY, QR_URL, "BUVID3-ABC"):
        assert secret not in blob


@pytest.mark.parametrize(
    "callback_url",
    ["", "https://passport.biligame.com/crossDomain", "http://passport.biligame.com/crossDomain"],
)
async def test_login_succeeds_with_credentials_only_in_repeated_headers(
    tmp_path: Path,
    protect_calls: list[Path],
    caplog: pytest.LogCaptureFixture,
    callback_url: str,
) -> None:
    caplog.set_level(logging.DEBUG)
    confirmed = _poll(0, url=callback_url, refresh_token=SECRET_REF)
    confirmed.headers = CIMultiDict(confirmed.headers)
    for cookie in (
        f"SESSDATA={SECRET_SESS}; Path=/; Secure; HttpOnly",
        f"bili_jct={SECRET_JCT}; Expires=Wed, 09 Jun 2027 10:18:14 GMT; Path=/",
        "DedeUserID=4321; Path=/; Secure",
    ):
        confirmed.headers.add("Set-Cookie", cookie)
    env = Env(tmp_path, _generate(), confirmed, _spi(), aiohttp_json_response(NAV_OK))
    assert await env.login.start(env.context, OWNER) == bili_auth.MSG_STARTED
    await env.finish()

    assert env.credential.usable()
    saved = json.loads(env.credential.path.read_text(encoding="utf-8"))
    assert all(saved["cookies"][key] for key in bili_auth.REQUIRED_KEYS)
    assert saved["cookies"]["SESSDATA"] == SECRET_SESS
    assert saved["cookies"]["bili_jct"] == SECRET_JCT
    assert saved["cookies"]["DedeUserID"] == "4321"
    assert protect_calls == [env.credential.path.parent]
    assert env.store.state["bili_login"]["valid"] is True
    assert env.texts()[-1] == bili_auth.MSG_DONE.format(uname="测试账号")
    assert env.sent[-1][SENSITIVE_ACTION_KEY] is True
    assert len(env.session.requests) == 4
    assert env.session.requests[-1][1] == f"{bili_auth.API}/x/web-interface/nav"
    assert f"SESSDATA={SECRET_SESS}" in _headers(env.session, 3)["cookie"]
    assert all("cookie" not in _headers(env.session, i) for i in range(3))
    assert all(
        secret not in caplog.text + "".join(env.texts())
        for secret in (SECRET_SESS, SECRET_JCT, SECRET_REF)
    )


async def test_nav_failure_keeps_the_old_credential_file(
    tmp_path: Path, protect_calls: list[Path]
) -> None:
    env = Env(
        tmp_path,
        _generate(),
        _confirmed(),
        _spi(),
        aiohttp_json_response({"code": 0, "data": {"isLogin": False}}),
    )
    _write(env.credential.path, _cookie_doc())
    before = env.credential.path.read_bytes()
    await env.login.start(env.context, OWNER)
    await env.finish()
    assert env.credential.path.read_bytes() == before
    assert env.texts()[-1] == bili_auth.MSG_RETRY and protect_calls == []
    assert "bili_login" not in env.store.state or env.store.state["bili_login"] != {"valid": True}


def _command_context(tmp_path: Path, session: Any, user: int | None = OWNER) -> SimpleNamespace:
    context = make_context(tmp_path, session=session)
    context.current_user_id = user
    runtime                 = life_main.get_runtime(context)
    runtime.clock           = fixed_clock(MOMENT)
    return context


async def _life(context: Any, args: str, user: int = OWNER) -> str:
    context.current_user_id = user
    result                  = await life_main.handle(
        PluginRequest(command="life", args=args, event={"user_id": user}), context
    )
    return "".join(seg["data"]["text"] for seg in result)


async def test_life_login_commands_never_echo_secrets(
    tmp_path: Path, protect_calls: list[Path], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    session = QueuedAiohttpSession(_generate(), _poll(86101), *[_poll(86101) for _ in range(3)])
    context = _command_context(tmp_path, session)
    runtime = life_main.get_runtime(context)
    outputs = [await _life(context, "login status")]
    assert outputs[0] == bili_auth.LINE_NONE
    outputs.append(await _life(context, "login"))
    assert outputs[-1] == bili_auth.MSG_STARTED
    outputs.append(await _life(context, "login", user=999))
    assert outputs[-1] == bili_auth.MSG_BUSY
    outputs.append(await _life(context, "login cancel", user=999))
    assert outputs[-1] == bili_auth.MSG_BUSY
    outputs.append(await _life(context, "login nonsense"))
    outputs.append(await _life(context, "login cancel"))
    assert outputs[-1] == "已取消扫码登录。"
    _write(runtime.credential.path, _cookie_doc(SECRET_SESS))
    outputs.append(await _life(context, "status"))
    assert "B站：已登录（旧账号）" in outputs[-1]
    runtime.credential.invalid = True
    outputs.append(await _life(context, "login status"))
    assert outputs[-1] == bili_auth.LINE_INVALID
    outputs.append(await _life(context, "status"))
    assert bili_auth.LINE_INVALID in outputs[-1]
    outputs.append(await _life(context, "logout"))
    outputs.append(await _life(context, "status"))
    assert bili_auth.LINE_NONE in outputs[-1]
    blob = "\n".join(outputs) + caplog.text + json.dumps(runtime.store.state, ensure_ascii=False)
    for secret in (SECRET_SESS, "old-jct", "old-refresh", QR_KEY, QR_URL):
        assert secret not in blob
    assert {m for m, _u, _k in session.requests} == {"GET"}
    await runtime.shutdown()


async def test_deep_prompt_and_state_never_carry_credentials(tmp_path: Path) -> None:
    """有凭证的完整一次上网：提示词与存储里没有凭证值。"""

    store, ai, fetch = new_store(tmp_path), FakeAI(DIGEST), _session_fetch()
    credential = bili_auth.BiliCredential(tmp_path / "life")
    _write(credential.path, _cookie_doc(SECRET_SESS))
    await run_session(store, _cfg(), _hot(), _deps(fetch, ai, subtitles_ok=credential.usable))
    blob = json.dumps(ai.calls, ensure_ascii=False) + json.dumps(store.episodes, ensure_ascii=False)
    blob += json.dumps(store.state, ensure_ascii=False)
    assert SECRET_SESS not in blob and "old-jct" not in blob
    assert [p.name for p in (tmp_path / "life").glob("*.json") if "bilibili" in p.name] == []


ENCODED_SESS = "ab12%2C1762345678%2Ccd34%2Ab1"


def _confirmed_with(sess: str, host: str = "passport.biligame.com") -> Any:
    url = (
        f"https://{host}/x/passport-login/web/crossDomain?"
        f"DedeUserID=4321&DedeUserID__ckMd5=ckmd5&SESSDATA={sess}&bili_jct={SECRET_JCT}"
    )
    return aiohttp_json_response({"code": 0, "data": {"url": url, "refresh_token": "", "code": 0}})


async def test_decoded_cookie_is_tried_only_when_the_raw_one_fails_nav(
    tmp_path: Path, protect_calls: list[Path]
) -> None:
    env = Env(
        tmp_path,
        _generate(),
        _confirmed_with(ENCODED_SESS),
        _spi(),
        aiohttp_json_response({"code": -101, "data": {"isLogin": False}}),
        aiohttp_json_response(NAV_OK),
    )
    await env.login.start(env.context, OWNER)
    await env.finish()
    saved = json.loads(env.credential.path.read_text(encoding="utf-8"))
    assert saved["cookies"]["SESSDATA"] == "ab12,1762345678,cd34*b1"
    navs = [i for i, (_m, url, _k) in enumerate(env.session.requests) if url.endswith("/nav")]
    assert len(navs) == 2
    assert bili_auth.decoded_variant({"SESSDATA": "plain", "bili_jct": "x"}) is None


async def test_cookie_url_host_must_be_bilibili_or_the_biligame_passport() -> None:
    for host, ok in (
        ("passport.biligame.com", True),
        ("passport.bilibili.com", True),
        ("evil.biligame.com", False),
        ("biligame.com.evil.com", False),
        ("bilibili.com.evil.com", False),
    ):
        url = f"https://{host}/x?DedeUserID=1&SESSDATA=s&bili_jct=j"
        if ok:
            assert bili_auth.extract_cookies({"url": url}, {})["SESSDATA"] == "s"
        else:
            with pytest.raises(bili_auth.LoginError):
                bili_auth.extract_cookies({"url": url}, {})
