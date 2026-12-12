"""处理 ``/pendo web`` 命令与敏感凭据的私聊投递。"""

from __future__ import annotations

from importlib import import_module
from types import ModuleType
from typing import TYPE_CHECKING, Final

from core.sdk.address import channel_name, format_owner_id, parse_owner_id, peer_text
from core.sdk.interfaces import PluginContextProtocol
from core.sdk.plugin_base import run_sync, segments, send_sensitive_private

from ..config import PendoConfig
from ..core.types import CommandMessage

if TYPE_CHECKING:
    from ..services.db import Database


_OPTIONAL_WEB_IMPORT_ROOTS: Final = frozenset(
    {"anyio", "fastapi", "icalendar", "jwt", "multipart", "pydantic", "starlette", "uvicorn"}
)


def _load_web_components() -> tuple[ModuleType, ModuleType] | None:
    """在 Web 命令首次使用时加载当前代的认证和服务模块。"""
    try:
        return import_module("..web.auth", __package__), import_module("..web.server", __package__)
    except ModuleNotFoundError as exc:
        if (exc.name or "").partition(".")[0] in _OPTIONAL_WEB_IMPORT_ROOTS:
            return None
        raise


class WebHandler:
    """管理 Web 服务生命周期并确保凭据只通过私聊发送。"""

    def __init__(self, db: Database):
        """保存启动 Web 服务时需要的数据库实例。"""
        self.db = db

    async def handle(
        self,
        user_id: str,
        args: str,
        context: PluginContextProtocol | None = None,
        group_id: int | str | None            = None,
    ) -> CommandMessage:
        """按精确子命令处理 Web 请求；``group_id`` 仅用于统一 Handler 接口。"""
        components = _load_web_components()
        if components is None:
            return {
                "status": "error",
                "message": (
                    "❌ 无法使用 Web UI。\n"
                    "请检查是否安装了所需依赖：\n"
                    "python -m pip install -r requirements.txt"
                ),
            }

        auth, server = components
        raw_user = getattr(context, "current_user_id", None)
        # 凭据记录登录来源，每次访问按实时绑定解析数据归属，解绑后现有会话同步收回授权。
        credential_owner = (
            format_owner_id(channel_name(getattr(context, "current_channel_id", None)), raw_user)
            if raw_user is not None
            else user_id
        )
        command = " ".join(args.casefold().split())
        if command == "token":
            return await self._generate_token(credential_owner, context, auth)
        if command in {"widget-token", "widget_token"}:
            return await self._generate_widget_token(credential_owner, context, auth)
        if command in {"widget-revoke", "widget_revoke"}:
            return await self._revoke_widget_tokens(credential_owner)
        # start、stop 在 plugin.json 里只给 Bot 管理员，Core 在调用插件前就检查过了。
        if command == "start":
            return await self._start(server)
        if command == "stop":
            return await self._stop(server)
        if command == "status":
            return await self._status(server)
        help_result = self._help()
        return {
            "status" : "error",
            "message": f"❌ 未知 Web 子命令: {args.strip()}\n\n{help_result['message']}",
        }

    async def _generate_token(
        self, user_id: str, context: PluginContextProtocol | None, auth: ModuleType
    ) -> CommandMessage:
        """生成一次性登录码，并只在私聊中发送原始 Code。"""
        # 签发要绑定认证仓储并提交登录码：放进同步执行边界，数据库变慢时不占住 Bot 事件循环。
        code = await run_sync(
            auth.issue_login_code,
            user_id,
            expires_seconds = PendoConfig.WEB_LOGIN_CODE_EXPIRE_SECONDS,
            db              = self.db,
        )
        code_days    = PendoConfig.WEB_LOGIN_CODE_EXPIRE_SECONDS // (24 * 60 * 60)
        session_days = PendoConfig.WEB_SESSION_EXPIRE_SECONDS // (24 * 60 * 60)
        token_sent   = await self._send_private_text(context, user_id, code)

        return self._build_token_result(
            token_sent   = token_sent,
            header       = "🌐 Pendo Web",
            success_line = "✅ 已生成一次性登录 Code",
            expiry_text  = (
                f"Code {code_days} 天内可兑换一次；登录后浏览器会话保持 {session_days} 天"
            ),
            private_hint      = "🔒 登录 Code 已单独私聊发送",
            private_copy_hint = "💡 复制私聊中的 Code，在 Pendo Web 登录页粘贴使用。",
        )

    async def _generate_widget_token(
        self, user_id: str, context: PluginContextProtocol | None, auth: ModuleType
    ) -> CommandMessage:
        """生成只读小组件令牌，并确保命令回复不包含令牌正文。"""
        token = await run_sync(
            auth.generate_widget_token,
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

    async def _start(self, server: ModuleType) -> CommandMessage:
        """启动插件托管的 Web 服务，并返回可执行的失败原因。"""
        runtime = PendoConfig.runtime()
        url     = server.get_url()
        if await run_sync(server.is_running):
            return {
                "status": "success",
                "message": (
                    "🌐 Pendo Web\n"
                    "⚡ 服务已在运行\n\n"
                    f"🌍 地址: {url}\n"
                    f"🔌 端口: {runtime.web_port}\n"
                    "🔑 发送 /pendo web token 获取一次性登录 Code"
                ),
            }
        started = await run_sync(server.start, self.db)
        if started:
            return {
                "status": "success",
                "message": (
                    "🌐 Pendo Web\n"
                    "✅ 服务已启动\n\n"
                    f"🌍 地址: {url}\n"
                    f"🔌 端口: {runtime.web_port}\n"
                    "🔑 下一步: 发送 /pendo web token 获取一次性登录 Code"
                ),
            }
        error_reader = getattr(server, "get_last_error", None)
        raw_detail   = error_reader() if callable(error_reader) else None
        detail       = " ".join(str(raw_detail).split()) if raw_detail else None
        lines        = [
            "🌐 Pendo Web",
            "❌ 服务启动失败",
            "",
            f"🌍 地址: {url}",
            f"🔌 端口: {runtime.web_port}",
        ]
        if detail:
            lines.extend(["", f"🧾 原因: {detail}"])
        lines.extend(
            [
                "",
                "💡 若提示是端口占用，请先停止现有进程；若提示是系统拒绝绑定，请修改 config.json 中的 plugins.pendo.web_port",
            ]
        )
        return {"status": "error", "message": "\n".join(lines)}

    async def _stop(self, server: ModuleType) -> CommandMessage:
        """只停止当前插件托管的服务，不误杀外部同端口服务。"""
        if not await run_sync(server.is_managed_running):
            if await run_sync(server.is_running):
                return {
                    "status": "success",
                    "message": (
                        "🌐 Pendo Web\nℹ️ 服务可访问，但不是由当前插件线程启动；未停止外部服务"
                    ),
                }
            return {"status": "success", "message": "🌐 Pendo Web\nℹ️ 服务当前未在运行"}
        stopped = await run_sync(server.stop)
        if stopped:
            return {"status": "success", "message": "🌐 Pendo Web\n🛑 服务已停止"}
        return {"status": "error", "message": "❌ Web UI 停止失败"}

    @staticmethod
    async def _status(server: ModuleType) -> CommandMessage:
        """返回 Web 服务的可访问状态和入口信息。"""
        running = await run_sync(server.is_running)
        status  = "🟢 运行中" if running else "🔴 未启动"
        return {
            "status": "success",
            "message": (
                "🌐 Pendo Web\n"
                f"📡 服务状态: {status}\n\n"
                f"🌍 地址: {server.get_url()}\n"
                f"🔌 端口: {PendoConfig.runtime().web_port}\n"
                "🔑 登录 Code: /pendo web token\n"
                "🧩 Widget Token: /pendo web widget-token"
            ),
        }

    @staticmethod
    def _help() -> CommandMessage:
        """返回 Web 命令帮助。"""
        return {
            "status": "success",
            "message": (
                "🌐 Pendo Web\n"
                "管理网页入口、登录令牌和服务状态。\n\n"
                "可用命令:\n"
                "• /pendo web token  - 生成一次性登录 Code\n"
                "• /pendo web widget-token - 生成 Scriptable 小组件令牌\n"
                "• /pendo web widget-revoke - 吊销自己的全部小组件令牌\n"
                "• /pendo web start  - 启动 Web 服务\n"
                "• /pendo web stop   - 停止 Web 服务\n"
                "• /pendo web status - 查看服务状态"
            ),
        }

    @staticmethod
    async def _send_private_text(
        context: PluginContextProtocol | None, user_id: str, message: str
    ) -> bool | None:
        """安全发送私聊，并保留已确认、已拒绝与结果未知三种状态。"""
        if context is None:
            return False
        try:
            _, target = parse_owner_id(user_id)
            recipient_id = getattr(context, "current_user_id", None) or peer_text(target)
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
