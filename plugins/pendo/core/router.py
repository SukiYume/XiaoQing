"""Pendo 顶层子命令、别名与帮助路由。"""

import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Final

from core.log import LogEvent
from core.router import CommandCatalogNode

from .types import CommandMessage

log = logging.getLogger(__name__)

CommandHandler = Callable[[str, str, Any], Awaitable[CommandMessage]]

# 用户误把顶层操作写进业务子模块时，返回唯一正确入口。
TOP_LEVEL_REDIRECTS: Final[dict[str, str]] = {
    "confirm": "/pendo confirm <id>",
    "snooze" : "/pendo snooze <id> <时间>",
    "undo"   : "/pendo undo",
}


class CommandRouter:
    """把规范命令或别名路由到对应的异步处理函数。"""

    def __init__(
        self,
        root: CommandCatalogNode,
        handlers: Mapping[str, CommandHandler],
        help_provider: Callable[[str], str],
    ) -> None:
        if root.code != "pendo.pendo":
            raise ValueError(f"unexpected Pendo command root: {root.code}")
        self.root          = root
        self.help_provider = help_provider
        self.commands      = {**handlers, "help": self._handle_help}
        missing            = self.commands.keys() - {child.name for child in root.children}
        if missing:
            raise ValueError(
                f"Pendo handlers and command catalog disagree: missing={sorted(missing)}"
            )

    async def route(
        self,
        subcommand: str,
        user_id: str,
        args: str,
        context: Any,
    ) -> CommandMessage:
        """执行命令；未知命令只返回固定帮助提示。"""
        node = self.root.resolve_child(subcommand)
        if node is None or node.name not in self.commands:
            log.info(LogEvent("command.unknown", text=subcommand))
            return {
                "status"    : "error",
                "message"   : f"❓ 未知命令: {subcommand}\n\n请使用 /pendo help 查看所有可用命令",
                "error_code": None,
            }
        log.info(LogEvent("command.route", command_name=node.name, user_id=user_id))
        return await self.commands[node.name](user_id, args, context)

    async def _handle_help(
        self,
        _user_id: str,
        args: str,
        _context: Any,
    ) -> CommandMessage:
        """把 help 也作为普通命令返回统一消息结构。"""
        return {
            "status" : "success",
            "message": self.get_help_message(args.strip()),
            "item_id": None,
            "data"   : None,
        }

    def get_help_message(self, args: str = "") -> str:
        return self.help_provider(args.strip())
