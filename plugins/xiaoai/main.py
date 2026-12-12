"""管理员私聊小爱云端桥接；持久记录提交，避免重复设备动作。"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from typing import Any, cast

from core.sdk.address import parse_owner_id
from core.sdk.delivery import CommandOutcome, DeliveryReceipt, ScheduledDelivery, command_result
from core.sdk.interfaces import PluginContextProtocol
from core.sdk.message import PluginRequest
from core.sdk.plugin_base import Segments, segments
from core.shared.log import LogEvent
from core.shared.text import has_control_characters

from . import home, login
from .auth import token_identity
from .client import (
    AuthRequired,
    BridgeError,
    account_key,
    read_json,
    reserve_request,
    services,
    write_json,
)
from .feeding import reject_unchecked_forwarding

log = logging.getLogger(__name__)

HELP = """🏠 小爱 · 家庭助手
━━━━━━━━━━━━
💬 直接说需求
  小爱 打开台灯
  小爱 家里温湿度多少
  小爱 出一份粮
  小爱 天气

📋 查看设备与功能
  小爱 设备
  小爱 能力 台灯（也可以直接发“小爱 台灯”）

⚙ 登录与偏好：小爱 设置

完整参数：/help 米家 接口 或 /help 米家 调用
结构化操作：先取“数据”，再查“接口 <设备> [页码]”，按返回规格“调用 <JSON>”。
read 使用 device/capability/op；set 加 value；action 用 args 数组，零参数动作默认 []。"""

SETTINGS_HELP = """⚙ 小爱 · 设置
━━━━━━━━━━━━
🔑 账号
  小爱 登录 · 扫码绑定
  小爱 状态 · 登录状态
  小爱 检查 · 连接检查
  小爱 续期 · 更新授权

🏠 偏好
  小爱 天气城市 北京
  小爱 份量 10 · 每份 10 克
  小爱 刷新设备

🔧 高级
  小爱 接口 <设备名>
  小爱 执行 <原话> · 音箱转发"""


def _lock(context: Any) -> asyncio.Lock:
    """同一进程内所有小爱请求和定时体检共用的互斥锁。"""

    return cast(asyncio.Lock, context.state.setdefault("xiaoai_lock", asyncio.Lock()))


def normalize(text: str) -> str:
    return re.sub(r"[\s，。！？,.!?]", "", text).casefold()


def matching_answer(
    messages: list[dict[str, Any]], text: str, since_ms: int, seen: set[str]
) -> str:
    expected_question = normalize(text)
    latest_ms         = int(time.time() * 1000) + 5000
    for message in reversed(messages):
        request_id = message.get("request_id")
        stamp      = message.get("timestamp_ms")
        if (
            not request_id
            or request_id in seen
            or type(stamp) is not int
            or stamp < since_ms
            or stamp > latest_ms
        ):
            continue
        for answer in message.get("response", {}).get("answer", []):
            question, content = answer.get("question"), answer.get("content")
            if (
                isinstance(question, str)
                and normalize(question) == expected_question
                and isinstance(content, str)
                and content.strip()
            ):
                return content.strip()[:1500]
    return ""


async def execute(
    context: Any, text: str, message_id: int | str | None, *, check: bool = False
) -> CommandOutcome:
    if not check:
        reject_unchecked_forwarding(text)
    profile = read_json(context.data_dir / "speaker.json")
    manager = login.runtime(context).manager
    token   = manager.load()
    if profile.get("account_id") and profile["account_id"] != str(token.get("userId")):
        raise BridgeError("账号与音箱绑定信息需要更新，请发送 /小爱 登录。")
    # 旧版终端配置在管理员首次使用时登记提醒接收人。
    if not profile.get("notify_user_id") and context.current_user_id is not None:
        profile["notify_user_id"] = account_key(context)
        profile["account_id"]     = str(token["userId"])
        write_json(context.data_dir / "speaker.json", profile)
    token = await manager.ensure_fresh()
    io, mina = services(context.http_session, token, profile["region"], manager.refresh)
    # 操作前只读核验绑定的设备，名称变更保持 DID 绑定。
    devices = await io.device_list("full")
    device  = next((d for d in devices if str(d.get("did")) == profile["did"]), None)
    if device is None or device.get("model") != profile["model"]:
        raise BridgeError("绑定音箱的设备身份发生变化，请重新运行初始化。")
    if device.get("isOnline") is False:
        raise BridgeError("绑定的小爱音箱当前离线。")
    if check:
        return CommandOutcome(
            "completed",
            result_text=f"云端连接正常，已找到音箱：{profile['name']}（{profile['model']}）。",
        )

    digest = hashlib.sha256(normalize(text).encode()).hexdigest()
    if not reserve_request(context, message_id, "requests.json", [digest]):
        return CommandOutcome(
            "unknown",
            result_text="本次请求已被重复保护拦截，请核对上次执行结果；相同文本间隔需满 20 秒。",
        )
    seen: set[str] = set()
    baseline_ok    = False
    try:
        previous    = await mina.get_latest_ask(profile["mina_id"])
        seen        = {m["request_id"] for m in previous if m.get("request_id")}
        baseline_ok = True
    except AuthRequired:
        raise
    except Exception as exc:
        log.warning(LogEvent("speaker.baseline.failed", error=exc))
    since_ms = int(time.time() * 1000)
    spec     = profile["directive"]
    values   = [text if kind == "text" else profile.get("silent", True) for kind in spec["inputs"]]
    try:
        code = await io.miot_action(profile["did"], (spec["siid"], spec["aiid"]), values)
    except BridgeError as exc:
        log.warning(LogEvent("speaker.submit.unconfirmed", error=exc))
        return CommandOutcome("unknown", result_text=f"本次指令提交结果待确认。{exc}")
    except Exception as exc:
        log.warning(LogEvent("speaker.submit.unconfirmed", error=exc))
        return CommandOutcome(
            "unknown",
            result_text="指令提交结果待确认。请核对设备实际状态；本次请求已保留重复保护记录。",
        )
    if code != 0:
        return CommandOutcome(
            "error",
            result_text="小米云返回动作失败。请检查音箱状态和文字执行能力；本次请求已保留记录。",
        )
    if baseline_ok:
        try:
            async with asyncio.timeout(6):
                for _ in range(4):
                    await asyncio.sleep(1)
                    messages = await mina.get_latest_ask(profile["mina_id"])
                    answer   = matching_answer(messages, text, since_ms, seen)
                    if answer:
                        return CommandOutcome(
                            "completed",
                            result_text=f"小爱回复：{answer}\n（音箱应答；设备实际状态以设备回报为准。）",
                        )
        except AuthRequired as exc:
            log.warning(LogEvent("speaker.answer.failed", error=exc))
            return CommandOutcome("unknown", result_text=f"指令已提交，小爱回答暂未取得。{exc}")
        except Exception as exc:
            log.warning(LogEvent("speaker.answer.failed", error=exc))
    return CommandOutcome(
        "unknown",
        result_text="指令已提交给小爱。本次暂未取得可匹配的文字回答，设备执行结果待确认。",
    )


async def handle(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    text = request.args.strip()
    if not text or text in {"help", "帮助"}:
        return segments(HELP)
    verb, _, argument = text.partition(" ")
    if argument and verb in {
        "设备",
        "数据",
        "刷新设备",
        "设置",
        "续期",
        "状态",
        "检查",
        "帮助",
        "help",
        "取消登录",
    }:
        return command_result(f"用法：/米家 {verb}\n完整帮助：/help 米家 {verb}", "error")
    if text in {"接口", "调用", "天气城市", "份量"}:
        return command_result(f"请补全参数，完整用法：/help 米家 {text}", "error")
    if text == "设置":
        summary = home.preference_summary(context)
        return segments(SETTINGS_HELP + ("\n\n已保存\n" + summary if summary else ""))
    limit = 6000 if text.startswith("调用 ") else 300
    if len(text) > limit or has_control_characters(text, include_c1=True):
        return command_result(f"指令需为 1–{limit} 字的可显示文本。", "error")
    if text == "状态":
        pending = login.pending_status(context)
        if pending:
            return segments(pending)
        ready = all((context.data_dir / name).exists() for name in ("token.json", "speaker.json"))
        if ready:
            manager = login.runtime(context).manager
            try:
                status = manager.status()
                if status.get("identity") == token_identity(manager.load()) and status.get(
                    "needs_login"
                ):
                    return segments(str(AuthRequired()))
            except Exception as exc:
                log.warning(LogEvent("local.status.failed", error=exc))
                return segments("本地配置读取失败，请发送 /小爱 登录 重新配置。")
        return segments(
            "本地配置已就绪，自动续期已启用；发送 /小爱 检查 核验云端。" if ready else HELP
        )
    if text == "执行":
        return segments(HELP)
    explicit = text.startswith("执行 ")
    if explicit:
        text = text[3:].strip()
    lock = _lock(context)
    if lock.locked():
        return command_result("上一条小爱请求正在处理，请稍后再试。", "error")
    started = time.monotonic()
    outcome = "returned"
    try:
        async with lock, asyncio.timeout(120):
            if not explicit:
                result = await login.command(context, text)
                if result is not None:
                    return result.segments()
            if explicit or text == "检查":
                return (
                    await execute(
                        context, text, request.message_id, check=text == "检查" and not explicit
                    )
                ).segments()
            return (await home.handle(context, text, request.message_id)).segments()
    except asyncio.CancelledError:
        outcome = "cancelled"
        raise
    except FileNotFoundError:
        outcome = "not_configured"
        return command_result("请私聊发送 /小爱 登录，用米家 App 扫码完成授权。", "error")
    except BridgeError as exc:
        outcome = "rejected"
        log.warning(LogEvent("request.rejected", error=exc))
        return command_result(str(exc), "error")
    except Exception as exc:
        outcome = "failed"
        log.warning(LogEvent("request.failed", error=exc))
        return command_result(
            "小爱请求未能完成。请核对设备状态，并运行 /小爱 检查；可发送 /小爱 登录 重新授权。",
            "unknown",
        )
    finally:
        log.info(
            LogEvent(
                "request.completed",
                reason_code = outcome,
                duration_s  = round(time.monotonic() - started, 3),
            )
        )


async def shutdown(context: PluginContextProtocol) -> None:
    instance = context.state.get("xiaoai_runtime")
    if isinstance(instance, login.LoginRuntime):
        await instance.close()


async def scheduled_auth(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    """半小时只读检查并续期；明确需要重新授权时向绑定人发送一次提醒。"""
    instance = login.runtime(context)
    manager  = instance.manager
    lock     = _lock(context)
    if lock.locked() or instance.pending:
        return []
    try:
        async with lock, asyncio.timeout(55):
            profile = read_json(context.data_dir / "speaker.json")
            token   = manager.load()
            if profile.get("account_id") and profile["account_id"] != str(token.get("userId")):
                return []
            try:
                token = await manager.ensure_fresh()
                io, mina = services(context.http_session, token, profile["region"], manager.refresh)
                await io.device_list("full")
                await mina.device_list()
            except AuthRequired as exc:
                context.state["xiaoai_health_failed"] = True
                log.warning(LogEvent("cloud.health.failed", reason_code="auth_required", error=exc))
            else:
                if context.state.pop("xiaoai_health_failed", False):
                    log.info(LogEvent("cloud.health.recovered"))
            status = manager.status()
            if (
                not status.get("needs_login")
                or status.get("notified_at")
                or status.get("identity") != token_identity(manager.load())
            ):
                return []
            recipient = profile.get("notify_user_id")
            if isinstance(recipient, bool) or not isinstance(recipient, (int, str)):
                return []
            try:
                channel, user = parse_owner_id(recipient)
            except ValueError:
                return []
            identity = status["identity"]

            def commit() -> None:
                latest = manager.status()
                if latest == status and token_identity(manager.load()) == identity:
                    latest["notified_at"] = time.time()
                    write_json(context.data_dir / "auth-state.json", latest)

            receipt = DeliveryReceipt(
                expected_actions=1, commit=commit, rollback=lambda: None, unknown=lambda: None
            )
            return [
                ScheduledDelivery.private(
                    user,
                    segments(
                        "小爱插件的登录授权已失效，自动续期需要重新授权。请私聊发送 /小爱 登录 扫码恢复。"
                    ),
                    receipt    = receipt,
                    channel_id = channel,
                )
            ]
    except FileNotFoundError:
        # 尚未绑定的部署保持安静。
        return []
    except Exception as exc:
        context.state["xiaoai_health_failed"] = True
        log.warning(LogEvent("cloud.health.failed", error=exc))
        return []
