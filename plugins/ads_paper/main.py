"""ADS Paper 插件入口：解析命令并把职责分派到本地存储或 SciX 检索服务；每天一次把各人的科研动态
递进他私聊的主动素材账本；忘掉一个人时删掉他的作者身份和研究兴趣。"""

import asyncio
import logging
from collections.abc import Awaitable, Callable

from core.sdk.address import channel_name, is_private_scope, owner_scope, parse_scope, scoped_owner
from core.sdk.delivery import CommandOutcome, DeliverySegments, ScheduledDelivery
from core.sdk.interfaces import OwnerMigration
from core.sdk.message import PluginRequest
from core.sdk.plugin_base import (
    PluginContextProtocol,
    Segments,
    offer_material,
    retract_material,
    segments,
)
from core.sdk.public_errors import log_public_error
from core.shared.bounded_http import HttpStatusError
from core.shared.constants import now_in_configured_timezone
from core.shared.log import LogEvent

from . import ai_commands, daily_offers, note_commands, paper_commands
from .scix_client import SCIX_TOKEN_URL, SciXClient
from .storage import PaperStorage

log = logging.getLogger(__name__)

# 需要 SciX Token 的远程子命令
_REMOTE_COMMANDS = frozenset(
    {
        "search",
        "author",
        "abstract",
        "stats",
        "journal",
        "cite",
        "cite-network",
        "related",
        "summarize",
        "daily",
        "ref_add",
    }
)
_ALIASES = {"abs": "abstract", "帮助": "help"}
# SciX 用这几个状态码表达调用方能自己处理的情况，各给一句对应的说明。
_SCIX_STATUS_REPLIES = {
    400: "❌ SciX 无法解析这条检索式（HTTP 400）：括号或引号不成对、字段名后缺内容、AND/OR 缺一侧都会这样",
    401: f"❌ SciX Token 无效或已过期（HTTP 401）\n请到 {SCIX_TOKEN_URL} 重新生成，并更新 secrets.json 的 plugins.ads_paper.ads_token",
    429: "⚠️ SciX 的请求额度已用完（HTTP 429），额度按天重置",
}


def _get_scix_token(context: PluginContextProtocol) -> str:
    """从当前不可变配置快照读取插件私有的 SciX Token（配置键沿用 ads_token）。"""
    token = context.get_settings_snapshot().plugin_secrets("ads_paper").get("ads_token", "")
    if isinstance(token, str) and token:
        return token
    if token:
        log.error(LogEvent("config.invalid", setting="ads_token", reason_code="not_string"))
    else:
        log.warning(LogEvent("config.missing", setting="ads_token"))
    return ""


def _get_storage(context: PluginContextProtocol) -> PaperStorage:
    """在当前插件实例中复用存储实例及其目录级锁。"""

    storage = context.state.get("paper_storage")
    if isinstance(storage, PaperStorage):
        return storage
    storage                        = PaperStorage(context.data_dir)
    context.state["paper_storage"] = storage
    return storage


async def handle(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    """处理 ``/paper`` 命令；本地功能不依赖 SciX Token。"""
    try:
        command_parts = request.args.strip().split(maxsplit=1)
        if not command_parts:
            return segments(_HELP_TEXT)

        subcommand      = command_parts[0].casefold()
        subcommand      = _ALIASES.get(subcommand, subcommand)
        subcommand_args = command_parts[1] if len(command_parts) == 2 else ""
        if subcommand == "help":
            return segments("❌ 用法: /paper help" if subcommand_args.strip() else _HELP_TEXT)

        storage = _get_storage(context)
        user_id = request.user_id
        if user_id is None:
            raise ValueError("ADS Paper requires a user_id")

        user_id = scoped_owner(channel_name(), user_id)

        # 本地命令只访问按用户隔离的文件，不应因 SciX 未配置而失效。
        if subcommand == "refs":
            if subcommand_args.strip():
                return segments("❌ 用法: /paper refs")
            return await ai_commands.cmd_refs(storage, user_id)

        local_commands: dict[str, Callable[[], Awaitable[Segments]]] = {
            "note"    : lambda: note_commands.cmd_note(storage, subcommand_args, user_id),
            "writing" : lambda: note_commands.cmd_writing(storage, subcommand_args, user_id),
            "topics"  : lambda: note_commands.cmd_topics(storage, subcommand_args, user_id),
            "deadline": lambda: note_commands.cmd_deadline(
                storage, subcommand_args, user_id, context
            ),
            "me": lambda: note_commands.cmd_me(storage, subcommand_args, user_id),
        }
        local_handler = local_commands.get(subcommand)
        if local_handler is not None:
            return await local_handler()

        if subcommand not in _REMOTE_COMMANDS:
            return segments(f"未知命令: {subcommand}\n输入 /paper help 查看帮助")

        if subcommand == "daily" and subcommand_args.strip():
            return segments("❌ 用法: /paper daily")

        token = _get_scix_token(context)
        if not token:
            return segments(
                "❌ 未配置 SciX Token\n"
                f"在 {SCIX_TOKEN_URL} 生成后写入 secrets.json:\n"
                '  "plugins": {"ads_paper": {"ads_token": "your-token"}}'
            )

        # 只有远程子命令才创建 SciX 客户端，并复用核心提供的共享 HTTP 会话。
        client = SciXClient(token, context.http_session)
        remote_handlers: dict[str, Callable[[], Awaitable[Segments]]] = {
            "search"      : lambda: paper_commands.cmd_search(client, subcommand_args),
            "author"      : lambda: paper_commands.cmd_author(client, subcommand_args),
            "abstract"    : lambda: paper_commands.cmd_abstract(client, subcommand_args),
            "stats"       : lambda: paper_commands.cmd_stats(client, subcommand_args),
            "journal"     : lambda: paper_commands.cmd_journal(client, subcommand_args),
            "cite"        : lambda: paper_commands.cmd_cite(client, subcommand_args),
            "cite-network": lambda: paper_commands.cmd_cite_network(client, subcommand_args),
            "related"     : lambda: paper_commands.cmd_related(client, subcommand_args),
            "summarize"   : lambda: ai_commands.cmd_summarize(client, subcommand_args, context),
            "daily"       : lambda: ai_commands.cmd_daily(
                client, storage, user_id, now_in_configured_timezone(context).date()
            ),
            "ref_add": lambda: ai_commands.cmd_ref_add(client, subcommand_args, storage, user_id),
        }
        return await remote_handlers[subcommand]()

    except HttpStatusError as exc:
        # 走到这里的状态码都来自 SciX：摘要的补充来源失败时在各自模块里就地降级。
        reply = _SCIX_STATUS_REPLIES.get(exc.status)
        if reply is None:
            raise
        log.warning(LogEvent("scix.request_rejected", status=exc.status))
        return DeliverySegments(segments(reply), outcome=CommandOutcome("error"))


async def forget(scope: str, context: PluginContextProtocol) -> None:
    """Core 的忘掉一个范围（``plugin.json`` 的 ``forget``）：一个人（``私聊范围``）的作者身份和研究兴趣。

    这两样是递素材用的画像；笔记、写作灵感、截稿日期和文献库是他自己记下的资料，不在这里删。群
    （``群聊范围``）在本插件里没有数据。
    """

    if not is_private_scope(scope):
        return
    storage = _get_storage(context)
    address = parse_scope(scope)
    user_id = scoped_owner(address.channel_id, address.target_id)
    await asyncio.to_thread(storage.clear_identity, user_id)
    await asyncio.to_thread(storage.clear_topics, user_id)
    log.info(LogEvent("profile.forgotten", scope=scope))


async def scheduled_offers(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    """每天一次（``silent``）：给有作者身份、研究兴趣或截稿日期的人递快到的截稿日期、新引用和方向上的新论文。

    只递进各人私聊的账本；账本关着或 xiaoqing_companion 不在时只是查过，什么都不变。截稿日期只读本地
    资料，先给所有人递完，SciX 查询再慢、到了 Core 的回调时限被取消，也拖不住任何人的截稿日期。一次
    SciX 查询失败只少那一种论文；一个人的论文整份没取成时记日志，接着查下一个人。
    """

    storage   = _get_storage(context)
    token     = _get_scix_token(context)
    local_now = now_in_configured_timezone(context)
    owners    = await asyncio.to_thread(storage.profile_owners)

    for key, owner in await asyncio.to_thread(storage.withdrawals):
        result = await retract_material(context, {"scope": owner_scope(owner), "dedupe_key": key})
        if result is not None and "retracted" in result:
            await asyncio.to_thread(storage.confirm_withdrawal, key, owner)

    # 1. 每个人快到的截稿日期
    for user_id in owners:
        deadlines = await asyncio.to_thread(storage.get_deadlines, user_id)
        for payload in daily_offers.deadline_payloads(owner_scope(user_id), deadlines, local_now):
            await offer_material(context, payload)

    # 2. 每个人的新引用和方向上的新论文：逐人查 SciX，查完一个人就递他的
    if not token:
        return []
    client = SciXClient(token, context.http_session)
    for user_id in owners:
        try:
            papers = await daily_offers.paper_payloads(storage, client, user_id, local_now, context)
        except Exception as exc:
            log_public_error(context, exc, component="ads_paper.daily_offers")
            continue
        for payload in papers:
            await offer_material(context, payload)
    return []


_HELP_TEXT = (
    "📚 论文与文献管理助手（SciX，NASA ADS 的继任服务）\n\n"
    "🔍 检索与调研:\n"
    "  /paper search <检索式> [选项]  - 检索论文，给出命中总数\n"
    "  /paper author <作者> [选项]    - 作者的论文，新的在前\n"
    "  /paper abstract <ID>...        - 论文信息与摘要原文，一次最多 8 篇\n"
    "  /paper stats <检索式>          - 命中总数、被引、年份/类型/期刊/关键词分布\n"
    "  /paper journal <刊名>          - 查期刊缩写 bibstem\n"
    "  /paper cite-network <ID>       - 被引与参考文献概览\n"
    "  /paper related <ID>            - 内容相近的论文\n"
    "  /paper cite <ID>... [--format 格式] - 导出 BibTeX 等引用\n"
    "  /paper summarize <ID>          - AI 中文摘要\n"
    "  选项: --rows 1-25  --page N  --sort relevance|citations|date|reads\n"
    "        --abs 附摘要节选  --hl 附摘要和正文中的命中片段（带这两项时每页最多 10 篇）\n"
    "  ID: Bibcode、arXiv ID、DOI，或 SciX/ADS/arXiv/doi.org 链接\n\n"
    "🧭 检索式（SciX 语法，多个条件空格相连即同时满足）:\n"
    '  title:"…" abs:"…" full:"…"     标题 / 标题摘要关键词 / 全文\n'
    '  author:"Zhang, B" author:"^Zhang, B"  作者 / 第一作者\n'
    "  bibstem:NatAs year:2020-2024    期刊缩写 / 年份范围\n"
    "  property:refereed doctype:article collection:planetary\n"
    '  object:"M31" uat:"exoplanets"   天体 / UAT 主题词\n'
    "  citations(bibcode:X) references(bibcode:X) similar(bibcode:X)\n"
    "  reviews(…) trending(…) useful(…)  AND OR NOT 与括号\n\n"
    "📝 笔记管理:\n"
    "  /paper note <ID> <内容>     - 添加论文笔记\n"
    "  /paper note <ID>            - 查看论文笔记\n"
    "  /paper note del <ID> <序号>  - 删除笔记\n\n"
    "💡 写作灵感:\n"
    "  /paper writing <章节> <想法> - 添加写作灵感\n"
    "  /paper writing <章节>        - 查看章节灵感\n"
    "  /paper writing del <章节> <序号> - 删除灵感\n\n"
    "🏷️ 研究兴趣:\n"
    "  /paper topics                - 查看关键词\n"
    "  /paper topics add <关键词>   - 添加关键词\n"
    "  /paper topics remove <关键词> - 删除关键词\n"
    "  /paper topics clear          - 清空关键词\n"
    "  /paper daily                 - 基于关键词推荐今日论文\n\n"
    "📅 截稿提醒:\n"
    "  /paper deadline add <名称> <日期> - 添加截稿日期\n"
    "  /paper deadline del <序号>        - 删除截稿日期\n"
    "  /paper deadline                   - 查看截稿日期\n\n"
    "🪪 作者身份:\n"
    '  /paper me <ORCID 或 "姓, 名">  - 记下你在 SciX 上的作者身份，每天据它查新引用\n'
    "  /paper me                    - 查看作者身份\n"
    "  /paper me clear              - 清除作者身份\n\n"
    "📚 文献库:\n"
    "  /paper ref_add <ID>         - 添加引用到文献库\n"
    "  /paper refs                 - 查看文献库\n\n"
    "💡 示例:\n"
    '  /paper search abs:"fast radio burst" year:2023-2025 property:refereed --sort citations\n'
    "  /paper search bibstem:NatAs collection:planetary --abs --page 2\n"
    "  /paper stats bibstem:NatAs collection:planetary\n"
    "  /paper abstract 2018NatAs...2..206B 2301.04191\n"
    "  /paper cite 2401.12345 --format aastex"
)


def migrate_owner(migration: OwnerMigration, *, context: PluginContextProtocol) -> int:
    return PaperStorage(context.data_dir).migrate_owner(migration)
