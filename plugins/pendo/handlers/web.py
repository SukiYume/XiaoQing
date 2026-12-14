"""处理 ``/pendo web`` 命令：登录码、Widget 令牌和网页地址。凭据只发私聊。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from core.sdk.address import channel_name, format_owner_id, parse_owner_id, peer_text
from core.sdk.interfaces import PluginContextProtocol
from core.sdk.plugin_base import run_sync, segments, send_sensitive_private

from ..config import PendoConfig
from ..core.types import CommandMessage
from ..web.auth import generate_widget_token

if TYPE_CHECKING:
    from ..services.db import Database


WEB_DISABLED : Final = "网页服务没有开启。请在 config.json 中把 web.enabled 设为 true，然后重启。"
_HELP_MESSAGE: Final = (
    "🌐 Pendo Web\n"
    "查看网页地址，生成和吊销登录凭据。\n\n"
    "可用命令:\n"
    "• /pendo web token  - 生成一次性登录 Code\n"
    "• /pendo web widget-token - 生成 Scriptable 小组件令牌\n"
    "• /pendo web widget-revoke - 吊销自己的全部小组件令牌\n"
    "• /pendo web status - 查看网页地址和状态"
)


class WebHandler:
    """确保凭据只通过私聊发送。"""

    def __init__(self, db: Database):
        self.db = db

    async def handle(
        self,
        user_id: str,
        args: str,
        context: PluginContextProtocol,
        group_id: int | str | None = None,
    ) -> CommandMessage:
        """按精确子命令处理 Web 请求；``group_id`` 仅用于统一 Handler 接口。"""

        access = context.capabilities.web
        if access is None:
            return {"status": "error", "message": f"❌ {WEB_DISABLED}"}
        # 令牌记录登录来源，每次访问按实时绑定解析数据归属，解绑后同步收回授权。
        account = (
            format_owner_id(channel_name(context.current_channel_id), context.current_user_id)
            if context.current_user_id is not None
            else user_id
        )
        command = " ".join(args.casefold().split())
        if command == "token":
            return await self._generate_token(account, context, await access.issue_login_code())
        if command in {"widget-token", "widget_token"}:
            return await self._generate_widget_token(account, context)
        if command in {"widget-revoke", "widget_revoke"}:
            return await self._revoke_widget_tokens(account)
        if command == "status":
            state = "🟢 运行中" if access.running else "🔴 没能启动，原因见日志"
            return {
                "status": "success",
                "message": (
                    "🌐 Pendo Web\n"
                    f"📡 服务状态: {state}\n\n"
                    f"🌍 地址: {access.url}\n"
                    "🔑 登录 Code: /pendo web token\n"
                    "🧩 Widget Token: /pendo web widget-token"
                ),
            }
        return {
            "status" : "error",
            "message": f"❌ 未知 Web 子命令: {args.strip()}\n\n{_HELP_MESSAGE}",
        }

    async def _generate_token(
        self, account: str, context: PluginContextProtocol, code: str
    ) -> CommandMessage:
        """一次性登录码单独成一条消息，命令回复里不带它。"""

        return self._build_token_result(
            token_sent        = await self._send_private_text(context, account, code),
            header            = "🌐 Pendo Web",
            success_line      = "✅ 已生成一次性登录 Code",
            expiry_text       = "Code 7 天内可兑换一次；登录后浏览器会话保持 7 天",
            private_hint      = "🔒 登录 Code 已单独私聊发送",
            private_copy_hint = "💡 复制私聊中的 Code，在 Pendo Web 登录页粘贴使用。",
        )

    async def _generate_widget_token(
        self, user_id: str, context: PluginContextProtocol
    ) -> CommandMessage:
        """生成只读小组件令牌，并确保命令回复不包含令牌正文。"""
        token = await run_sync(
            generate_widget_token,
            user_id,
            expires_seconds = PendoConfig.WEB_WIDGET_TOKEN_EXPIRE_SECONDS,
            db              = self.db,
        )
        expiry_days = PendoConfig.WEB_WIDGET_TOKEN_EXPIRE_SECONDS // (24 * 60 * 60)
        token_sent  = await self._send_private_text(
            context,
            user_id,
            "\n".join(
                [
                    "🧩 Pendo Web Widget Token",
                    token,
                    "",
                    "用于 Scriptable 等只读小组件访问。",
                    "📍 接口路径: /api/widget/summary",
                    f"⏳ 有效期: {expiry_days} 天",
                    "💡 把令牌填到 Scriptable 脚本顶部的 TOKEN，再在 App 内运行脚本",
                    "💡 Scriptable 可传 section=tasks / ledger / notes / auto",
                ]
            ),
        )
        return self._build_token_result(
            token_sent        = token_sent,
            header            = "🧩 Pendo Web Widget Token",
            success_line      = "✅ 已生成只读小组件令牌",
            expiry_text       = f"{expiry_days} 天",
            private_hint      = "🔒 Widget Token 已单独私聊发送",
            private_copy_hint = "💡 请从私聊复制 token，填到 Scriptable 脚本顶部的 TOKEN",
            extra_lines       = [
                "用于 Scriptable 等只读小组件访问。",
                "📍 接口路径: /api/widget/summary",
                "💡 在 Scriptable 中把 BASE_URL 改成你的 Pendo Web 地址",
                "💡 Scriptable 可传 section=tasks / ledger / notes / auto",
            ],
        )

    async def _revoke_widget_tokens(self, user_id: str) -> CommandMessage:
        """Revoke all unexpired Widget credentials owned by the caller."""

        revoked = await run_sync(self.db.revoke_widget_tokens, user_id)
        if revoked:
            message = f"✅ 已吊销 {revoked} 个 Widget Token；请重新生成，并更新脚本顶部的 TOKEN"
        else:
            message = "ℹ️ 当前没有可吊销的 Widget Token"
        return {"status": "success", "message": message}

    @staticmethod
    async def _send_private_text(
        context: PluginContextProtocol, user_id: str, message: str
    ) -> bool | None:
        """安全发送私聊，并保留已确认、已拒绝与结果未知三种状态。"""
        try:
            _, target = parse_owner_id(user_id)
            recipient_id = context.current_user_id or peer_text(target)
        except (TypeError, ValueError):
            return False
        return await send_sensitive_private(context, recipient_id, segments(message))

    @staticmethod
    def _build_token_result(
        *,
        token_sent: bool | None,
        header: str,
        success_line: str,
        expiry_text: str,
        private_hint: str,
        private_copy_hint: str,
        extra_lines: list[str] | None = None,
    ) -> CommandMessage:
        """统一构造不含凭据正文的公开命令结果。"""
        lines = [header, success_line, "", *(extra_lines or []), f"⏳ 有效期: {expiry_text}", ""]
        if token_sent is True:
            lines.extend([private_hint, private_copy_hint])
        elif token_sent is None:
            lines.extend(
                [
                    "⚠️ 已尝试通过私聊发送凭据，但未收到最终投递回执。",
                    "若私聊中没有收到，请检查私聊设置后再重新生成；凭据不会显示在这里。",
                ]
            )
        else:
            lines.extend(
                [
                    "❌ 无法通过私聊安全发送凭据。",
                    "请先允许 Bot 向你发送私聊消息，然后重新执行此命令。",
                ]
            )
        return {
            "status" : "success" if token_sent is not False else "error",
            "message": "\n".join(lines),
        }
