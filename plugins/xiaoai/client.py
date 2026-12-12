"""有界云端请求、型号能力发现和本地凭据存储。"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import SplitResult, urlsplit

import aiohttp

from core.sdk.address import PeerId, format_owner_id, format_scope
from core.shared.atomic_store import write_private_json as write_json
from core.shared.bounded_http import (
    BodyLimits,
    HttpStatusError,
    JsonLimits,
    ResponseFormatError,
    aiohttp_request_bounded,
    parse_bounded_json,
)
from core.shared.log import LogEvent

log               = logging.getLogger(__name__)
MIHOME_USER_AGENT = "APP/com.xiaomi.mihome APPV/11.3.203"


class BridgeError(Exception):
    """可直接向用户展示的固定错误。"""


class AuthRequired(BridgeError):
    """小米明确要求重新授权。"""

    def __init__(self) -> None:
        super().__init__("小米登录已失效，请私聊发送 /小爱 登录 扫码重新授权。")


class ClientRejected(BridgeError):
    """小米拒绝了请求使用的客户端。"""

    def __init__(self) -> None:
        super().__init__("小米云拒绝了当前客户端（错误码 -127），需要更新米家接口适配。")


Refresh   = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]
SPEC_ROOT = "https://miot-spec.org/miot-spec-v2/"


def read_json(path: Path) -> dict[str, Any]:
    if path.stat().st_size > 128_000:
        raise BridgeError("本地配置超过大小限制，请重新运行初始化。")
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise BridgeError("本地配置格式异常，请重新运行初始化。")
    return value


def is_plain_https(parsed: SplitResult) -> bool:
    """https、默认端口且不带用户信息；调用方再核对主机和路径。"""

    return (
        parsed.scheme == "https"
        and parsed.port in (None, 443)
        and not parsed.username
        and not parsed.password
    )


def speaker_profile(
    speaker: dict[str, Any],
    device: dict[str, Any],
    directive: dict[str, Any],
    region: str,
    silent: bool,
) -> dict[str, Any]:
    """音箱绑定档案（尚未带账号和提醒接收人），交给 ``save_binding`` 落盘。"""

    return {
        "name"     : device["name"],
        "model"    : device["model"],
        "did"      : str(device["did"]),
        "mina_id"  : speaker["deviceID"],
        "region"   : region,
        "silent"   : silent,
        "directive": directive,
    }


def speaker_candidates(
    speakers: list[dict[str, Any]], devices: list[dict[str, Any]]
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    return [
        (speaker, device)
        for speaker in speakers
        for device in devices
        if speaker.get("miotDID") is not None and str(speaker["miotDID"]) == str(device.get("did"))
    ]


def account_key(context: Any) -> PeerId:
    """扫码会话和续期提醒使用实际登录通道的账号。"""
    return format_owner_id(context.current_channel_id, context.current_user_id)


def save_binding(directory: Path, token: dict[str, Any], profile: dict[str, Any]) -> None:
    """先保存带账号 ID 的音箱档案，再写令牌。中断后调用方可检出账号不匹配。"""
    profile  = profile | {"account_id": str(token["userId"])}
    old_path = directory / "speaker.json"
    if "notify_user_id" not in profile and old_path.exists():
        # 终端重新绑定同一个小米账号时沿用原来的提醒接收人。
        old = read_json(old_path)
        if old["account_id"] == profile["account_id"] and "notify_user_id" in old:
            profile["notify_user_id"] = old["notify_user_id"]
    write_json(old_path, profile)
    write_json(directory / "token.json", token)
    write_json(directory / "auth-state.json", {})


def reserve_request(
    context: Any, message_id: int | str | None, journal_name: str, digests: list[str]
) -> bool:
    """设备写入前记录请求键，空计划和只读请求直接返回。"""
    if not digests:
        return True
    path    = context.data_dir / journal_name
    journal = read_json(path) if path.exists() else {}
    now     = time.time()
    journal = {key: stamp for key, stamp in journal.items() if 0 <= now - stamp < 86400}
    message = message_id if message_id is not None else context.request_id
    key     = ""
    if message is not None:
        scope = format_scope(context.current_channel_id, "private", context.current_user_id)
        key   = f"message:{scope}:{message}"
    if (key and key in journal) or any(now - journal.get(d, 0) < 20 for d in digests):
        return False
    if len(journal.keys() | set(digests) | ({key} if key else set())) > 1000:
        raise BridgeError("设备动作记录已达上限，请稍后再试。")
    journal.update(dict.fromkeys(digests, now))
    if key:
        journal[key] = now
    write_json(path, journal)
    return True


async def request_json(session: Any, method: str, url: str, **kwargs: Any) -> Any:
    response = await aiohttp_request_bounded(
        session,
        method,
        url,
        limits=BodyLimits(max_wire_bytes=8_000_000, max_decoded_bytes=16_000_000),
        headers=kwargs.pop("headers", None),
        request_kwargs={"timeout": aiohttp.ClientTimeout(total=15), **kwargs},
        success_statuses={200, *range(400, 600)},
    )
    try:
        result = parse_bounded_json(
            response,
            limits=JsonLimits(
                max_bytes=16_000_000, max_nodes=2_000_000, max_string_chars=12_000_000
            ),
        )
    except ResponseFormatError:
        if response.status == 200:
            raise
        result = None
    code = result.get("code") if isinstance(result, dict) else None
    code = code if type(code) is int else None
    if code == -127 or response.status != 200:
        reason = (
            "client_rejected"
            if code == -127
            else "rate_limited"
            if response.status == 429
            else "http_error"
        )
        log.warning(
            LogEvent(
                "cloud.request.rejected",
                service_name  = urlsplit(url).hostname,
                http_status   = response.status,
                upstream_code = code,
                reason_code   = reason,
            )
        )
        if code == -127:
            raise ClientRejected()
        raise HttpStatusError(response.status)
    return result


class TokenAccount:
    """授权失败时续期；只读接口可重试一次，设备动作保持单次提交。"""

    def __init__(self, session: Any, token: dict[str, Any], refresh: Refresh | None = None):
        self.session = session
        self.token   = token
        self.refresh = refresh

    async def mi_request(
        self, sid: str, url: str, data: Any, headers: dict[str, str]
    ) -> dict[str, Any]:
        read_only = urlsplit(url).path in {
            "/app/home/device_list",
            "/admin/v2/device_list",
            "/app/miotspec/prop/get",
        }
        if urlsplit(url).path == "/remote/ubus" and isinstance(data, dict):
            read_only = data.get("method") == "nlp_result_get" and data.get("path") == "mibrain"
        try:
            return await self._request_once(sid, url, data, headers)
        except AuthRequired:
            if self.refresh is None:
                raise
            self.token = await self.refresh(sid, self.token)
            if not read_only:
                raise BridgeError(
                    "登录凭据已续期；本次设备动作保持单次提交，请先核对设备状态。"
                ) from None
            try:
                return await self._request_once(sid, url, data, headers)
            except AuthRequired:
                raise BridgeError(
                    "服务令牌已续期，云端暂时仍拒绝访问，请稍后运行 /小爱 检查。"
                ) from None

    async def _request_once(
        self, sid: str, url: str, data: Any, headers: dict[str, str]
    ) -> dict[str, Any]:
        parsed = urlsplit(url)
        host   = parsed.hostname or ""
        if not is_plain_https(parsed) or host not in {
            "api2.mina.mi.com",
            "api.io.mi.com",
            "de.api.io.mi.com",
            "i2.api.io.mi.com",
            "ru.api.io.mi.com",
            "sg.api.io.mi.com",
            "us.api.io.mi.com",
        }:
            raise BridgeError("云端地址校验失败。")
        service = self.token.get(sid)
        if not isinstance(service, (list, tuple)) or len(service) != 2:
            raise AuthRequired()
        cookies = {"userId": str(self.token["userId"]), "serviceToken": service[1]}
        content = data(self.token, cookies) if callable(data) else data
        if sid == "xiaomiio":
            headers = {**headers, "User-Agent": MIHOME_USER_AGENT}
        try:
            result = await request_json(
                self.session,
                "GET" if data is None else "POST",
                url,
                data    = content,
                cookies = cookies,
                headers = headers,
            )
        except HttpStatusError as exc:
            if exc.status == 401:
                raise AuthRequired() from None
            if exc.status == 429:
                raise BridgeError(
                    "米家云端暂时限流，请稍后再试；持续失败时请查看诊断日志。"
                ) from None
            raise
        if isinstance(result, dict):
            message = str(result.get("message", "")).lower()
            if (
                result.get("code") in {401, -3, 2, 3}
                or "auth err" in message
                or message in {"invalid signature", "servicetoken_expired", "未登录"}
            ):
                log.warning(
                    LogEvent(
                        "cloud.request.rejected",
                        service_name  = sid,
                        http_status   = 200,
                        upstream_code = result.get("code")
                        if type(result.get("code")) is int
                        else None,
                        reason_code="auth_required",
                    )
                )
                raise AuthRequired()
        if not isinstance(result, dict) or result.get("code") != 0:
            log.warning(
                LogEvent(
                    "cloud.request.rejected",
                    service_name  = sid,
                    http_status   = 200,
                    upstream_code = result.get("code")
                    if isinstance(result, dict) and type(result.get("code")) is int
                    else None,
                    reason_code="api_error",
                )
            )
            raise BridgeError("小米云请求失败，请稍后运行 /小爱 检查；可通过 /小爱 登录 重新授权。")
        return result


def services(
    session: Any, token: dict[str, Any], region: str, refresh: Refresh | None = None
) -> tuple[Any, Any]:
    try:
        from miservice import MiIOService, MiNAService
    except ImportError as exc:
        raise BridgeError('请先在小青环境安装依赖：python -m pip install -e ".[xiaoai]"') from exc
    account = TokenAccount(session, token, refresh)
    return MiIOService(account, region), MiNAService(account)


def directive_spec(spec: dict[str, Any]) -> dict[str, Any]:
    for service in spec.get("services", []):
        properties = {p["iid"]: p for p in service.get("properties", [])}
        for action in service.get("actions", []):
            if ":action:execute-text-directive:" not in action.get("type", ""):
                continue
            inputs = []
            for iid in action.get("in", []):
                prop = properties.get(iid, {})
                kind = prop.get("type", "")
                if ":property:text-content:" in kind and prop.get("format") == "string":
                    inputs.append("text")
                elif ":property:silent-execution:" in kind and prop.get("format") == "bool":
                    inputs.append("silent")
                else:
                    raise BridgeError("该音箱的文字执行参数需要适配，初始化已停止。")
            if inputs.count("text") != 1:
                raise BridgeError("该音箱的文字执行规格缺少唯一文本参数。")
            return {"siid": service["iid"], "aiid": action["iid"], "inputs": inputs}
    raise BridgeError("该型号公开规格中缺少执行文本动作。")


async def fetch_spec(
    session: Any, model: str, instances: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    """读取型号规格，复用本批设备发现取得的型号索引。"""
    if instances is None:
        index     = await request_json(session, "GET", SPEC_ROOT + "instances?status=all")
        instances = index.get("instances", [])
    matches = [item for item in instances if item.get("model") == model]
    if not matches:
        raise BridgeError("型号暂无公开规格。")
    chosen = max(matches, key=lambda item: item.get("version", 0))
    spec = await request_json(
        session, "GET", SPEC_ROOT + "instance", params={"type": chosen["type"]}
    )
    return {"type": chosen["type"], **spec}
