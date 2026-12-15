"""个人论文笔记、写作灵感、研究主题、截稿日期与作者身份命令。"""

import asyncio
from datetime import datetime

from core.sdk.address import owner_scope
from core.sdk.delivery import command_result
from core.sdk.plugin_base import PluginContextProtocol, Segments, retract_material, segments
from core.sdk.router import CommandCatalogNode

from .constants import DATE_FORMAT
from .daily_offers import identity_query, parse_identity
from .storage import PaperStorage


def _subcommand(catalog: CommandCatalogNode | None, word: str) -> str:
    """``word`` 在 ``catalog``（``/paper`` 下这一项的命令目录）里对应的子命令规范名；不是子命令时返回空串。"""

    node = catalog.resolve_child(word) if catalog is not None else None
    return node.name if node is not None else ""


### 解析 "del <键> <序号>"，序号从 1 开始；返回 (键, 0 基序号) 或错误消息
def _parse_delete(raw_args: str, usage: str) -> tuple[str, int] | Segments:

    delete_parts = raw_args.split()
    if len(delete_parts) != 3:
        return command_result(usage, "error")
    try:
        return delete_parts[1], int(delete_parts[2]) - 1
    except ValueError:
        return command_result("❌ 序号必须是数字", "error")


### 编号列出文本记录，有时间的另起一行显示
def _record_lines(heading: str, records: list[dict]) -> Segments:

    lines = [heading]
    for i, record in enumerate(records, 1):
        lines.append(f"  {i}. {record.get('content', '')}")
        if record.get("time"):
            lines.append(f"     📅 {record['time']}")
    return command_result("\n".join(lines))


async def cmd_note(
    storage: PaperStorage, args: str, user_id: int | str, catalog: CommandCatalogNode | None
) -> Segments:
    """添加、查看或删除当前用户的论文笔记。"""

    raw_args = args.strip()
    parts = raw_args.split(maxsplit=1)

    if not parts:
        return command_result(
            "❌ 用法:\n  /paper note <ID> <内容> - 添加笔记\n  /paper note <ID> - 查看笔记\n  /paper note del <ID> <序号> - 删除笔记",
            "error",
        )

    if _subcommand(catalog, parts[0]) == "del":
        parsed = _parse_delete(raw_args, "❌ 用法: /paper note del <ID> <序号>")
        if not isinstance(parsed, tuple):
            return parsed
        paper_id, index = parsed
        if await asyncio.to_thread(storage.delete_paper_note, paper_id, index, user_id):
            return command_result(f"✅ 已删除论文 {paper_id} 的笔记")
        return command_result("❌ 删除失败，请检查 ID 和序号", "error")

    paper_id = parts[0]
    if len(parts) == 1:
        notes = await asyncio.to_thread(storage.get_paper_notes, paper_id, user_id)
        if not notes:
            return command_result(f"📝 论文 {paper_id} 暂无笔记")
        return _record_lines(f"📝 论文 {paper_id} 的笔记 ({len(notes)} 条):\n", notes)

    content = parts[1]

    await asyncio.to_thread(storage.add_paper_note, paper_id, content, user_id)
    notes = await asyncio.to_thread(storage.get_paper_notes, paper_id, user_id)
    return command_result(f"✅ 已添加笔记到论文 {paper_id} (#{len(notes)})")


async def cmd_writing(
    storage: PaperStorage, args: str, user_id: int | str, catalog: CommandCatalogNode | None
) -> Segments:
    """添加、查看或删除按章节归档的写作灵感。"""

    raw_args = args.strip()
    parts = raw_args.split(maxsplit=1)

    if not parts:
        counts = await asyncio.to_thread(storage.writing_section_counts, user_id)
        if not counts:
            return command_result(
                "💡 写作灵感箱暂无内容\n\n提示: 使用 '/paper writing <章节> <想法>' 添加灵感",
                "error",
            )

        lines = [
            "💡 写作灵感箱:\n",
            *(f"  • {section} ({count} 条)" for section, count in counts.items()),
        ]
        return command_result("\n".join(lines))

    if _subcommand(catalog, parts[0]) == "del":
        parsed = _parse_delete(raw_args, "❌ 用法: /paper writing del <章节> <序号>")
        if not isinstance(parsed, tuple):
            return parsed
        section, index = parsed
        if await asyncio.to_thread(storage.delete_writing_idea, section, index, user_id):
            return command_result(f"✅ 已删除「{section}」中的灵感")
        return command_result("❌ 删除失败，请检查章节和序号", "error")

    section = parts[0]
    if len(parts) == 1:
        ideas = await asyncio.to_thread(storage.get_writing_ideas, section, user_id)
        if not ideas:
            return command_result(f"💡 「{section}」暂无灵感")
        return _record_lines(f"💡 「{section}」灵感箱 ({len(ideas)} 条):\n", ideas)

    content = parts[1]

    await asyncio.to_thread(storage.add_writing_idea, section, content, user_id)
    ideas = await asyncio.to_thread(storage.get_writing_ideas, section, user_id)
    return command_result(f"💡 已添加到「{section}」灵感箱 (#{len(ideas)})")


async def cmd_topics(
    storage: PaperStorage, args: str, user_id: int | str, catalog: CommandCatalogNode | None
) -> Segments:
    """维护每日论文推荐使用的个人研究主题。"""

    parts = args.strip().split(maxsplit=1)

    if not parts:
        topics = await asyncio.to_thread(storage.get_topics, user_id)
        if not topics:
            return segments("🏷️ 暂无研究兴趣关键词\n\n提示: 使用 '/paper topics add <关键词>' 添加")

        lines = ["🏷️ 研究兴趣关键词:\n", *(f"  {i}. {topic}" for i, topic in enumerate(topics, 1))]
        return segments("\n".join(lines))

    first = _subcommand(catalog, parts[0])

    if first == "add":
        if len(parts) < 2:
            return command_result("❌ 用法: /paper topics add <关键词>", "error")
        keyword = parts[1]
        if await asyncio.to_thread(storage.add_topic, keyword, user_id):
            return command_result(f"✅ 已添加关键词: {keyword}")
        return command_result(f"⚠️ 关键词 '{keyword}' 已存在", "error")

    if first == "remove":
        if len(parts) < 2:
            return command_result("❌ 用法: /paper topics remove <关键词>", "error")
        keyword = parts[1]
        if await asyncio.to_thread(storage.remove_topic, keyword, user_id):
            return command_result(f"✅ 已删除关键词: {keyword}")
        return command_result(f"❌ 关键词 '{keyword}' 不存在", "error")

    if first == "clear":
        if len(parts) != 1:
            return command_result("❌ 用法: /paper topics clear", "error")
        await asyncio.to_thread(storage.clear_topics, user_id)
        return command_result("✅ 已清空所有关键词")

    return command_result("❌ 未知命令\n用法: /paper topics [add/remove/clear] [关键词]", "error")


async def cmd_deadline(
    storage: PaperStorage,
    args: str,
    user_id: int | str,
    catalog: CommandCatalogNode | None,
    context: PluginContextProtocol,
) -> Segments:
    """添加、查看或删除个人截稿日期；改期就是删掉旧的、再添加新的。

    删掉一条时经 ``context`` 撤回账本里还没说的那条提醒（``companion.retract``），账本不在时只是删掉。
    """

    parts = args.strip().split(maxsplit=1)

    if not parts:
        deadlines = await asyncio.to_thread(storage.get_deadlines, user_id)
        if not deadlines:
            return segments(
                "📅 暂无截稿日期\n\n提示: 使用 '/paper deadline add <名称> <日期>' 添加"
            )

        lines = ["📅 截稿日期提醒:\n"]
        lines.extend(
            f"  {i}. {deadline['name']} - {deadline['date']}"
            for i, deadline in enumerate(deadlines, 1)
        )
        return segments("\n".join(lines))

    first = _subcommand(catalog, parts[0])

    if first == "add":
        if len(parts) != 2:
            return command_result(
                "❌ 用法: /paper deadline add <名称> <日期 (YYYY-MM-DD)>", "error"
            )
        try:
            name, date = parts[1].rsplit(maxsplit=1)
        except ValueError:
            return command_result(
                "❌ 用法: /paper deadline add <名称> <日期 (YYYY-MM-DD)>", "error"
            )

        # 存储层只负责原子读写，命令层先拒绝不稳定的自由格式日期。
        try:
            # strptime 接受 2026-2-1 这类不补零写法；统一保存为标准 ISO 日期。
            date = datetime.strptime(date, DATE_FORMAT).strftime(DATE_FORMAT)
        except ValueError:
            return command_result(
                "❌ 日期格式错误，请使用 YYYY-MM-DD 格式（如：2026-03-15）", "error"
            )

        await asyncio.to_thread(storage.add_deadline, name, date, user_id)
        return command_result(f"✅ 已添加截稿日期: {name} - {date}")

    if first == "del":
        if len(parts) != 2 or len(parts[1].split()) != 1:
            return command_result("❌ 用法: /paper deadline del <序号>", "error")
        try:
            index = int(parts[1]) - 1
        except ValueError:
            return command_result("❌ 序号必须是数字", "error")

        deleted = await asyncio.to_thread(storage.delete_deadline, index, user_id)
        if deleted is None:
            return command_result("❌ 删除失败，请检查序号", "error")
        key    = deleted["offer_key"]
        result = await retract_material(context, {"scope": owner_scope(user_id), "dedupe_key": key})
        if result is not None and "retracted" in result:
            await asyncio.to_thread(storage.confirm_withdrawal, key, user_id)
        return command_result("✅ 已删除截稿日期")

    return command_result("❌ 未知命令\n用法: /paper deadline [add/del] [参数]", "error")


async def cmd_me(storage: PaperStorage, args: str, user_id: int | str) -> Segments:
    """查看、设置或清除自己在 SciX 上的作者身份；每天据它查引用了你论文的新文章。"""

    text  = args.strip()
    usage = '用法: /paper me <ORCID 或 "姓, 名">'
    if not text:
        identity = await asyncio.to_thread(storage.get_identity, user_id)
        if identity is None:
            return command_result(f"🪪 还没有记下你的作者身份\n{usage}")
        return command_result(f"🪪 你的作者身份: {identity_query(identity)}")

    if text.casefold() in {"clear", "清除"}:
        if await asyncio.to_thread(storage.clear_identity, user_id):
            return command_result("✅ 已清除作者身份")
        return command_result("🪪 还没有记下你的作者身份")

    identity = parse_identity(text)
    if not identity["value"]:
        return command_result(f"❌ {usage}", "error")
    await asyncio.to_thread(storage.set_identity, user_id, identity["field"], identity["value"])
    query = identity_query(identity)
    return command_result(
        f"✅ 已记下作者身份: {query}\n"
        f"之后每天查引用了你论文的新文章；用 /paper search {query} 核对是不是你的论文"
    )
