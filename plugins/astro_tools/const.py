"""
天文常数查询模块
"""

from core.sdk.router import CommandCatalogNode

# 常数的中文名，按帮助里的分组；键是 plugin.json 里 /astro const 子命令的规范名，别名只写在 plugin.json
_CONST_GROUPS = {
    "基本物理常数": {
        "c"    : "光速",
        "g"    : "引力常数",
        "h"    : "普朗克常数",
        "k"    : "玻尔兹曼常数",
        "sigma": "斯特藩-玻尔兹曼常数",
        "me"   : "电子质量",
        "mp"   : "质子质量",
    },
    "天文常数": {
        "m_sun": "太阳质量",
        "r_sun": "太阳半径",
        "l_sun": "太阳光度",
        "au"   : "天文单位",
        "pc"   : "秒差距",
        "ly"   : "光年",
        "h0"   : "哈勃常数 (近似值)",
    },
}
_CONST_LABELS = {name: label for labels in _CONST_GROUPS.values() for name, label in labels.items()}


def _const_help(catalog: CommandCatalogNode) -> str:
    """按分组列出每个常数的规范名、别名和中文名；不需要 Astropy。"""

    aliases = {child.name: child.aliases for child in catalog.children}
    lines   = ["🔢 可用常数列表"]
    for title, labels in _CONST_GROUPS.items():
        lines.extend(("", f"{title}:"))
        lines.extend(
            f"{', '.join((name, *aliases[name]))} - {label}" for name, label in labels.items()
        )
    lines.extend(("", "用法: /astro const <常数名>"))
    return "\n".join(lines)


def handle_const(args: str, catalog: CommandCatalogNode) -> str:
    """处理天文常数查询命令；常数的规范名和别名取自 ``catalog``（``/astro const`` 的命令目录）。"""
    args = args.strip().casefold()
    if not args:
        return _const_help(catalog)

    from astropy import constants as const
    from astropy import units as u

    # 取值只按规范名登记；别名先按命令目录归一化
    values = {
        "c"    : const.c,
        "g"    : const.G,
        "h"    : const.h,
        "k"    : const.k_B,
        "sigma": const.sigma_sb,
        "me"   : const.m_e,
        "mp"   : const.m_p,
        "m_sun": const.M_sun,
        "r_sun": const.R_sun,
        "l_sun": const.L_sun,
        "au"   : const.au,
        "pc"   : const.pc,
        "ly"   : 1 * u.lightyear,
        "h0"   : 70.0 * (u.km / u.s / u.Mpc),
    }

    node = catalog.resolve_child(args)
    if node is not None and node.name in values:
        value = values[node.name]
        return f"🔢 {_CONST_LABELS[node.name]}\n值: {value}\n单位: {value.unit}\n数值: {value.value:.6e}"

    available_names = sorted(
        word
        for child in catalog.children
        if child.name in _CONST_LABELS
        for word in (child.name, *child.aliases)
    )
    return f"未找到常数: {args}\n\n可用常数: {', '.join(available_names)}"
