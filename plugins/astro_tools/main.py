# ruff: noqa: I001  # Keep imports separate for the source-based plugin loader.
"""天文工具插件：时间、坐标、单位、红移、公式、天体与常数查询。"""

from collections.abc import Callable

from core.sdk.message import PluginRequest
from core.sdk.plugin_base import PluginContextProtocol, Segments, run_sync, segments
from core.sdk.router import resolve_context_command_invocation
from core.shared.text import bounded_external_text

from . import const
from . import convert
from . import coord
from . import formula
from . import obj
from . import redshift
from . import time as astro_time

# 本地计算子命令依赖 astropy 的同步计算，统一放进线程 bulkhead；obj 查询 SIMBAD，本身是异步的；
# const 还要用 plugin.json 里常数的别名，单独调用
_SYNC_HANDLERS: dict[str, Callable[[str], str]] = {
    "time"    : astro_time.handle_time,
    "coord"   : coord.handle_coord,
    "convert" : convert.handle_convert,
    "redshift": redshift.handle_redshift,
    "formula" : formula.handle_formula,
}

_SUBCOMMAND_HELP = {
    "time"    : "用法: /astro time [now|jd <值>|mjd <值>|unix <值>|时间值]",
    "coord"   : ("用法: /astro coord <RA> <Dec>\n或: /astro coord <galactic|ecliptic> <经度> <纬度>"),
    "convert" : "用法: /astro convert <数值> <源单位> <目标单位>",
    "redshift": "用法: /astro redshift <红移值>（范围 0 到 1100）",
    "formula" : "用法: /astro formula [公式名|list|calc <类型> <质量>]",
    "obj"     : "用法: /astro obj <天体名称>（也支持 sun/moon/earth 等固定对象）",
    "const"   : "用法: /astro const [常数名]",
}


async def handle(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    """按 Core 从 plugin.json 解析出的两级子命令分派；help 子命令显示总帮助或该主题的帮助。"""
    raw_parts = request.args.split(maxsplit=1)
    invocation = resolve_context_command_invocation(context, "astro_tools.astro", request.args)
    chain      = invocation.chain if invocation is not None else ()
    if not raw_parts or (len(chain) > 1 and chain[1].name == "help"):
        return segments(_show_help())
    if invocation is None or len(chain) < 2:
        safe_subcommand = bounded_external_text(raw_parts[0].lower(), max_chars=32, suffix="…")
        return segments(f"未知命令: {safe_subcommand}\n输入 /astro help 查看帮助")

    topic           = chain[1]
    subcommand      = topic.name
    subcommand_args = invocation.remainder_after(1)
    if len(chain) > 2 and chain[2].name == "help":
        return segments(_show_help(subcommand))
    if subcommand == "const":
        return segments(await run_sync(const.handle_const, subcommand_args, topic))
    if subcommand == "obj":
        # 内置天体和 help 都是目录中的精确子命令；后接参数时不能降级成 SIMBAD 自由文本查询，
        # 否则非法命令会触发无关网络请求
        words = subcommand_args.split(maxsplit=1)
        if len(words) > 1 and topic.resolve_child(words[0]) is not None:
            return segments(f"不接受额外参数\n用法: /astro obj {words[0]}")
        return segments(await obj.handle_obj(subcommand_args))
    return segments(await run_sync(_SYNC_HANDLERS[subcommand], subcommand_args))


def _show_help(subcommand: str | None = None) -> str:
    """显示帮助信息"""
    if subcommand in _SUBCOMMAND_HELP:
        return f"🔭 天文工具 · {subcommand}\n\n{_SUBCOMMAND_HELP[subcommand]}\n\n输入 /astro help 查看全部帮助"
    return """
🔭 **天文工具**

**时间转换:**
• /astro time <时间值> - 转换 ISO、JD、MJD 或可识别的数值时间
• /astro time now - 显示当前天文时间
• /astro time jd <儒略日> - 儒略日转日期时间
• /astro time mjd <修正儒略日> - 修正儒略日转日期时间
• /astro time unix <时间戳> - 显式转换 Unix 时间戳

**坐标转换:**
• /astro coord <赤经> <赤纬> - ICRS 赤道坐标格式转换和多坐标系显示
• /astro coord galactic <银经> <银纬> - 银道坐标转 ICRS
• /astro coord ecliptic <黄经> <黄纬> - 黄道坐标转 ICRS

**单位转换:**
• /astro convert <数值> <源单位> <目标单位>
• 支持单位: Jy, mJy, pc, ly, AU, m, km, Hz, GHz, MHz, K, eV, keV, MeV 等，以及 astropy 支持的其他单位（/astro convert 查看完整列表）
• 示例: /astro convert 3 Jy mJy

**红移计算:**
• /astro redshift <红移值> - 计算红移对应的距离和年龄

**天文公式:**
• /astro formula - 查看可用公式列表
• /astro formula <公式名> - 查看公式详情
• /astro formula calc schwarzschild <质量(太阳质量)> - 计算史瓦西半径
• /astro formula calc luminosity <质量(太阳质量)> - 计算主序星光度
• /astro formula calc lifetime <质量(太阳质量)> - 计算主序星寿命

**天体信息:**
• /astro obj <天体名称> - 从SIMBAD查询天体信息
• /astro obj sun - 太阳信息
• /astro obj moon - 月球信息
• /astro obj earth - 地球信息
• /astro obj <行星名> - 太阳系行星信息

**天文常数:**
• /astro const - 查看可用常数列表
• /astro const <常数名> - 查询天文常数值

输入 /astro help 查看此帮助
""".strip()
