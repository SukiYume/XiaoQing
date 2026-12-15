"""深读（简介 / 置顶 / UP 主回复 / 字幕 / 百科 / 维基）与 B站 扫码登录。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from multidict import CIMultiDict

from core.sdk.message import PluginRequest
from plugins.xiaoqing_life import bili_auth
from plugins.xiaoqing_life import main as life_main
from plugins.xiaoqing_life.planner import HOT_SCROLL, Decision
from plugins.xiaoqing_life.session import run_session
from plugins.xiaoqing_life.sources import subtitle
from plugins.xiaoqing_life.sources.base import BoundedFetcher, SourceError
from plugins.xiaoqing_life.stores import LifeStore
from plugins.xiaoqing_life.video import AUTO_KEEP, VideoReader
from tests.helpers.assertions import message_parts
from tests.helpers.http import QueuedAiohttpSession, aiohttp_json_response, json_session
from tests.helpers.settings_snapshot import FakeAI, plugin_test_context
from tests.helpers.xiaoqing_life_test_support import (
    FakeFetcher,
    at,
    bili_reply,
    bili_video,
    comments_payload,
    fixed_clock,
    install_fake_media,
    make_cfg,
    make_context,
    new_store,
    popular_payload,
    session_deps,
)

MOMENT         = at(14, 0)
REAL_READ_BODY = subtitle.read_body  # 字幕要走真实的轨道和字幕文件读取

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
    # 签名密钥缓存在进程级的模块变量里：每个测试从没有缓存开始。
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


async def test_wbi_mixin_key_and_signature_known_values():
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


def _subtitle_routes() -> dict[str, Any]:
    """WBI 密钥、字幕轨道和字幕文件：每 10 秒一句，共 30 句。"""

    body = [
        {"from": n * 10.0, "to": n * 10.0 + 5, "content": f"第{n:03d}句星月日火水木金土"}
        for n in range(30)
    ]
    return {
        "/web-interface/nav": {
            "code": 0,
            "data": {"wbi_img": {"img_url": IMG_URL, "sub_url": SUB_URL}},
        },
        "/player/wbi/v2": {
            "code": 0,
            "data": {
                "subtitle": {
                    "subtitles": [
                        {"lan": "ai-zh", "subtitle_url": "//aisubtitle.hdslb.com/bfs/x.json"}
                    ]
                }
            },
        },
        "aisubtitle.hdslb.com": {"body": body},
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


async def test_cookie_is_sent_only_to_api_bilibili_com():
    credential = StubCredential()
    for url, expect in (
        ("https://api.bilibili.com/x/web-interface/nav", True),
        ("https://api.zhihu.com/x", False),
        ("https://weibo.com/ajax", False),
        ("https://baike.baidu.com/api", False),
        ("https://zh.wikipedia.org/w/api.php", False),
        ("https://top.baidu.com/x", False),
    ):
        session = json_session({"code": 0})
        await BoundedFetcher(session, credential).get_json(url)
        assert ("cookie" in _headers(session)) is expect, url
        if expect:
            assert _headers(session)["cookie"] == "SESSDATA=stub"


async def test_subtitle_file_fetch_has_no_cookie_and_only_hdslb_https():
    session = json_session({"body": []})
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


async def test_minus_101_with_cookie_marks_credential_invalid_and_stops_cookies():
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
    plain = json_session({"code": -101})
    await BoundedFetcher(plain, guest).get_json("https://api.bilibili.com/x/web-interface/nav")
    assert not guest.invalid


DESC = "猫为什么爱纸箱。\n本期整理了几个常见的说法。\n欢迎在评论区讨论。"


def _session_fetch() -> FakeFetcher:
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
            base["data"]["replies"] = [bili_reply("哈基米这也太可爱了吧"), *_page()["replies"]]
        return base

    return FakeFetcher(
        {
            "/popular"           : popular_payload(bili_video(1, "猫猫的一天"), bili_video(2, "新显卡评测")),
            "/web-interface/view": view,
            "/reply/main"        : replies,
            **_subtitle_routes(),
        }
    )


def _cfg() -> Any:
    return make_cfg(seed_interests=["猫猫"])


def _hot() -> Decision:
    return Decision(HOT_SCROLL, "best_score", {"source": "bili_popular", "zone": "0"})


DIGEST = {
    "looked_at": [
        {"item": "i1", "reaction": "想知道原因", "feeling": "like", "topics": ["猫"]},
        {"item": "i2", "reaction": "有点贵", "feeling": "meh", "topics": ["装机"]},
    ],
    "terms": [
        {"term": "纸箱", "meaning": "猫喜欢待的地方", "quote": "猫为什么爱纸箱", "refs": ["p1.1"]}
    ],
}


def _calls(fetch: FakeFetcher, fragment: str) -> list[tuple[str, dict[str, str]]]:
    return [c for c in fetch.calls if fragment in c[0]]


def _cookie_doc(sess: str = "old-sess", **extra: Any) -> dict[str, Any]:
    return {
        "cookies" : {"SESSDATA": sess, "bili_jct": "old-jct", "DedeUserID": "1", **extra},
        "uname"   : "旧账号",
        "owner"   : OWNER,
        "saved_at": 1700000000.0,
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
        {"code": 0, "data": {"url": url, "refresh_token": SECRET_REF, "code": 0}}, headers=headers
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

        self.context = plugin_test_context(
            tmp_path,
            "xiaoqing_life",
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
            for seg in message_parts(action):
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
    tmp_path, protect_calls: list[Path], caplog
):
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
    assert reply.state == "accepted" and env.login.pending is not None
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
    assert (saved["uname"], saved["owner"]) == ("测试账号", f"qq:{OWNER}")
    assert env.credential.path == tmp_path / "data" / "secrets" / "bilibili.json"
    assert env.store.state["bili_login"] == {}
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
    assert (qr.kind, qr.target.kind) == ("send_message", "private") and qr.target.user_id == str(
        OWNER
    )
    assert qr.sensitive is True
    assert any(
        seg["type"] == "image" and seg["data"]["file"].startswith("base64://")
        for seg in message_parts(qr)
    )
    assert "测试账号" in env.texts()[-1] and env.sent[-1].sensitive is True
    # 任何地方都没有凭证值或二维码链接
    blob = caplog.text + "".join(env.texts()) + json.dumps(env.store.state) + reply.result_text
    for secret in (SECRET_SESS, SECRET_JCT, SECRET_REF, QR_KEY, QR_URL, "BUVID3-ABC"):
        assert secret not in blob


@pytest.mark.parametrize(
    "callback_url",
    ["", "https://passport.biligame.com/crossDomain", "http://passport.biligame.com/crossDomain"],
)
async def test_login_succeeds_with_credentials_only_in_repeated_headers(
    tmp_path, protect_calls: list[Path], caplog, callback_url: str
):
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
    assert (await env.login.start(env.context, OWNER)).state == "accepted"
    await env.finish()

    assert env.credential.cookie_header()
    saved = json.loads(env.credential.path.read_text(encoding="utf-8"))
    assert all(saved["cookies"][key] for key in bili_auth.REQUIRED_KEYS)
    assert saved["cookies"]["SESSDATA"] == SECRET_SESS
    assert saved["cookies"]["bili_jct"] == SECRET_JCT
    assert saved["cookies"]["DedeUserID"] == "4321"
    assert protect_calls == [env.credential.path.parent]
    assert env.texts()[-1] == bili_auth.MSG_DONE.format(uname="测试账号")
    assert env.sent[-1].sensitive is True
    assert len(env.session.requests) == 4
    assert env.session.requests[-1][1] == f"{bili_auth.API}/x/web-interface/nav"
    assert f"SESSDATA={SECRET_SESS}" in _headers(env.session, 3)["cookie"]
    assert all("cookie" not in _headers(env.session, i) for i in range(3))
    assert all(
        secret not in caplog.text + "".join(env.texts())
        for secret in (SECRET_SESS, SECRET_JCT, SECRET_REF)
    )


async def test_nav_failure_keeps_the_old_credential_file(tmp_path, protect_calls: list[Path]):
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
    assert "bili_login" not in env.store.state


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


async def test_life_login_commands_never_echo_secrets(tmp_path, protect_calls: list[Path], caplog):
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
    assert runtime.login.pending is None
    _write(runtime.credential.path, _cookie_doc(SECRET_SESS))
    outputs.append(await _life(context, "status"))
    assert "旧账号" in outputs[-1]
    runtime.credential.invalid = True
    outputs.append(await _life(context, "login status"))
    assert outputs[-1] == bili_auth.LINE_INVALID
    outputs.append(await _life(context, "status"))
    assert bili_auth.LINE_INVALID in outputs[-1]
    outputs.append(await _life(context, "logout"))
    outputs.append(await _life(context, "status"))
    assert bili_auth.LINE_NONE in outputs[-1]
    blob = "\n".join(outputs) + caplog.text + json.dumps(runtime.store.state, ensure_ascii=False)
    for secret in (SECRET_SESS, "old-jct", QR_KEY, QR_URL):
        assert secret not in blob
    assert {m for m, _u, _k in session.requests} == {"GET"}
    await runtime.shutdown()


async def test_session_watches_the_deep_read_and_numbers_its_subtitles_with_the_text(
    tmp_path, monkeypatch
):
    """命中兴趣的那条深读后由视频阅读器看一小段：字幕和简介、置顶、UP 主回复一起编号进 passages，经历记成看了。"""

    install_fake_media(monkeypatch, length=300)
    monkeypatch.setattr(subtitle, "read_body", REAL_READ_BODY)
    store, fetch = new_store(tmp_path), _session_fetch()
    ai     = FakeAI("画面里有一只猫。", DIGEST)
    glance = VideoReader(
        make_context(tmp_path / "ctx", ai=ai), store, _cfg(), fetch, lambda: MOMENT, keep=AUTO_KEEP
    )
    deps = session_deps(store, fetch, ai.complete_text, lambda: MOMENT, video_read=glance.auto_read)
    await run_session(store, _cfg(), _hot(), deps)

    first, second = store.episodes
    assert (first["depth"], second["depth"]) == ("watched", "skim")
    assert first["video"]["windows"] == [{"start": 0.0, "end": 120.0}]
    assert len(_calls(fetch, "player/wbi/v2")) == 1  # 只深读命中兴趣的那一条
    material = json.loads(ai.calls[-1][1][1]["content"])["untrusted_material"]["items"]
    passages = material[0]["passages"]
    assert {"desc", "pinned", "up_reply", "subtitle"} <= {p["kind"] for p in passages}
    assert [p["id"] for p in passages] == [f"p1.{n}" for n in range(1, len(passages) + 1)]
    assert material[1]["passages"] == []
    # p 编号上的摘录能核对通过：词条来源是 i1 对应的条目
    assert list(store.terms) == ["纸箱"] and store.terms["纸箱"]["sources"] == ["bili:1"]


ENCODED_SESS = "ab12%2C1762345678%2Ccd34%2Ab1"


def _confirmed_with(sess: str, host: str = "passport.biligame.com") -> Any:
    url = (
        f"https://{host}/x/passport-login/web/crossDomain?"
        f"DedeUserID=4321&DedeUserID__ckMd5=ckmd5&SESSDATA={sess}&bili_jct={SECRET_JCT}"
    )
    return aiohttp_json_response({"code": 0, "data": {"url": url, "refresh_token": "", "code": 0}})


async def test_decoded_cookie_is_tried_only_when_the_raw_one_fails_nav(
    tmp_path, protect_calls: list[Path]
):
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


async def test_cookie_url_host_must_be_bilibili_or_the_biligame_passport():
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
