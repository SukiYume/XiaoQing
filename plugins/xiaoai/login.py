"""私聊扫码会话、音箱选择与登录任务生命周期。"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from core.sdk.address import PeerId
from core.sdk.delivery import CommandOutcome
from core.sdk.plugin_base import qr_image, segments, send_sensitive_private
from core.shared.atomic_store import protect_directory
from core.shared.log import LogEvent
from core.shared.text import bounded_external_text

from .auth import QRFlow, TokenManager
from .client import (
    BridgeError,
    account_key,
    directive_spec,
    fetch_spec,
    read_json,
    save_binding,
    services,
    speaker_candidates,
    speaker_profile,
)

REGIONS = {"cn", "de", "i2", "ru", "sg", "us"}
log     = logging.getLogger(__name__)


def label(value: Any) -> str:
    return bounded_external_text(value, max_chars=80)


def previous_settings(context: Any) -> dict[str, Any]:
    try:
        return read_json(context.data_dir / "speaker.json")
    except (OSError, ValueError, BridgeError):
        return {}


@dataclass
class PendingLogin:
    owner     : PeerId
    region    : str
    flow      : QRFlow
    expires_at: float
    task      : asyncio.Task[Any] | None = None
    token     : dict[str, Any] | None    = None
    candidates: list[tuple[dict[str, Any], dict[str, Any]]] = field(default_factory=list)
    done      : asyncio.Event = field(default_factory=asyncio.Event)
    silent    : bool = True

    def choices(self) -> str:
        lines = ["扫码授权已完成，请在 5 分钟内选择音箱："]
        lines += [
            f"{index}. {label(device.get('name'))}（{label(device.get('model'))}）"
            for index, (_, device) in enumerate(self.candidates, 1)
        ]
        lines.append("发送 /小爱 选择 1 完成绑定。")
        return "\n".join(lines)


class LoginRuntime:
    def __init__(self, directory: Any) -> None:
        self.manager                       = TokenManager(directory)
        self.pending: PendingLogin | None  = None
        self.tasks: set[asyncio.Task[Any]] = set()

    async def close(self) -> None:
        await self.cancel()
        remaining = list(self.tasks)
        for task in remaining:
            task.cancel()
        await asyncio.gather(*remaining, return_exceptions=True)
        self.tasks.clear()

    async def cancel(self) -> None:
        pending, self.pending = self.pending, None
        if pending is not None:
            pending.done.set()
            if pending.task is not None:
                pending.task.cancel()
                await asyncio.gather(pending.task, return_exceptions=True)
            await pending.flow.close()
            pending.token = None
            pending.candidates.clear()

    async def start(self, context: Any, owner: PeerId, region: str) -> CommandOutcome:
        if self.pending is not None and self.pending.owner != owner:
            return CommandOutcome("error", result_text="另一位管理员正在登录，请等待该流程完成。")
        await self.cancel()
        old_silent = previous_settings(context).get("silent", True)
        silent     = old_silent if type(old_silent) is bool else True
        flow       = QRFlow()
        try:
            async with asyncio.timeout(35):
                await flow.start()
                try:
                    picture = qr_image(flow.login_url)
                except ImportError as exc:
                    raise BridgeError(
                        '扫码登录需要依赖，请运行 python -m pip install -e ".[xiaoai]"'
                    ) from exc
                result = await send_sensitive_private(
                    context,
                    context.current_user_id,
                    [
                        *segments(
                            "请用米家 App 扫描二维码并确认登录。二维码最多有效 5 分钟。\n"
                            "扫码后小青会私聊提示选择音箱；可发送 /小爱 取消登录 结束本次流程。"
                        ),
                        picture,
                    ],
                )
            if result is False:
                raise BridgeError("二维码发送失败，请稍后重新发送 /小爱 登录。")
        except BaseException:
            await flow.close()
            raise
        pending = PendingLogin(owner, region, flow, flow.expires_at, silent=silent)
        self.pending = pending
        pending.task = asyncio.create_task(self._watch(context, pending), name="xiaoai-qr-login")
        self.tasks.add(pending.task)
        pending.task.add_done_callback(self.tasks.discard)
        return CommandOutcome(
            "incomplete",
            result_text=(
                "二维码已发到你的私聊，请扫码确认。"
                if result is True
                else "二维码投递待确认，请查看私聊；本次登录流程已启动。"
            ),
        )

    async def _watch(self, context: Any, pending: PendingLogin) -> None:
        try:
            token = await pending.flow.wait()
            async with asyncio.timeout(40):
                miio, mina = services(context.http_session, token, pending.region)
                speakers = await mina.device_list()
                devices  = await miio.device_list("full")
            candidates = speaker_candidates(speakers or [], devices)
            if not candidates:
                raise BridgeError(
                    "扫码成功，当前地区暂未找到可关联音箱。可用 /小爱 登录 cn 指定账号地区。"
                )
            if len(candidates) > 30:
                raise BridgeError("音箱数量超过当前选择列表限制，请使用终端初始化。")
            pending.token      = token
            pending.candidates = candidates
            pending.expires_at = time.monotonic() + 300
            await pending.flow.close()
            await send_sensitive_private(
                context, context.current_user_id, segments(pending.choices())
            )
            try:
                await asyncio.wait_for(pending.done.wait(), timeout=300)
            except TimeoutError:
                await send_sensitive_private(
                    context,
                    context.current_user_id,
                    segments("音箱选择已过期，请重新发送 /小爱 登录。"),
                )
        except BridgeError as exc:
            log.warning(LogEvent("login.wait.failed", error=exc))
            await send_sensitive_private(context, context.current_user_id, segments(str(exc)))
        except Exception as exc:
            log.warning(LogEvent("login.wait.failed", error=exc))
            await send_sensitive_private(
                context,
                context.current_user_id,
                segments("本次扫码登录未完成，请稍后重新发送 /小爱 登录。"),
            )
        finally:
            await pending.flow.close()
            if self.pending is pending:
                self.pending = None
            pending.token = None
            pending.candidates.clear()

    async def select(self, context: Any, owner: PeerId, selection: str) -> CommandOutcome:
        pending = self.pending
        if pending is None or pending.expires_at <= time.monotonic():
            return CommandOutcome("error", result_text="当前登录流程已结束，请发送 /小爱 登录。")
        if pending.owner != owner:
            return CommandOutcome(
                "error", result_text="该登录流程属于另一位管理员，请由发起人选择音箱。"
            )
        if not pending.token:
            return CommandOutcome(
                "incomplete", result_text="正在等待扫码确认，请先在米家 App 完成授权。"
            )
        if (
            not selection.isascii()
            or not selection.isdecimal()
            or not 1 <= int(selection) <= len(pending.candidates)
        ):
            return CommandOutcome("incomplete", result_text=pending.choices())
        speaker, device = pending.candidates[int(selection) - 1]
        # 复制令牌后再 await，超时清理会话时仍能完成过期判定。
        token     = dict(pending.token)
        directive = directive_spec(await fetch_spec(context.http_session, device["model"]))
        async with self.manager.lock:
            await asyncio.to_thread(protect_directory, context.data_dir)
            if self.pending is not pending or pending.expires_at <= time.monotonic():
                return CommandOutcome(
                    "error", result_text="本次登录流程已过期，请重新发送 /小爱 登录。"
                )
            profile = speaker_profile(
                speaker, device, directive, pending.region, pending.silent
            ) | {"notify_user_id": owner}
            save_binding(context.data_dir, token, profile)
            pending.done.set()
            self.pending = None
        return CommandOutcome(
            "completed",
            result_text=(
                f"已绑定 {label(device['name'])}，自动续期和登录失效私聊提醒已启用。可发送 /小爱 检查。"
            ),
        )


def runtime(context: Any) -> LoginRuntime:
    instance = context.state.get("xiaoai_runtime")
    if not isinstance(instance, LoginRuntime):
        instance                        = LoginRuntime(context.data_dir)
        context.state["xiaoai_runtime"] = instance
    return instance


async def command(context: Any, text: str) -> CommandOutcome | None:
    verb, _, argument = text.partition(" ")
    if verb not in {"登录", "选择", "取消登录", "续期"}:
        return None
    if context.current_user_id is None:
        raise BridgeError("请通过管理员私聊使用小爱登录功能。")
    owner    = account_key(context)
    instance = runtime(context)
    if verb == "登录":
        region = argument.strip()
        if not region:
            region = previous_settings(context).get("region", "cn")
        if region not in REGIONS:
            return CommandOutcome(
                "error", result_text="账号地区可选 cn、de、i2、ru、sg、us；例如 /小爱 登录 cn。"
            )
        return await instance.start(context, owner, region)
    if verb == "选择":
        return await instance.select(context, owner, argument.strip())
    if verb == "取消登录":
        if instance.pending and instance.pending.owner != owner:
            return CommandOutcome(
                "error", result_text="该登录流程属于另一位管理员，请由发起人取消。"
            )
        await instance.cancel()
        return CommandOutcome(
            "completed", result_text="当前扫码登录流程已取消，已保存的音箱绑定继续保留。"
        )
    for sid in ("xiaomiio", "micoapi"):
        await instance.manager.refresh(sid, instance.manager.load())
    return CommandOutcome("completed", result_text="米家与小爱服务令牌续期完成。")


def pending_status(context: Any) -> str:
    pending = runtime(context).pending
    if pending is None:
        return ""
    if pending.owner != account_key(context):
        return "另一位管理员正在进行扫码登录。"
    if pending.token:
        return pending.choices()
    return f"正在等待扫码确认，剩余约 {max(0, int(pending.expires_at - time.monotonic()))} 秒。"
