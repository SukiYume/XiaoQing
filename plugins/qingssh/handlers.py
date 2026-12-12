"""处理 QingSSH 的连接、配置和状态等一次性命令。"""

from contextlib import suppress
from pathlib import Path
from typing import Any

from core.sdk.args import tokenize
from core.sdk.delivery import command_result
from core.sdk.interfaces import COMMAND_RUNNER_EVENT_KEY, PluginContextProtocol
from core.sdk.plugin_base import Segments, segments

from .config import ADD_SERVER_TIMEOUT, SESSION_TIMEOUT, SessionKeys, SessionState
from .message_formatter import DIVIDER, format_error, format_section, format_server_added
from .ssh_manager import PARAMIKO_AVAILABLE, SSHManager, has_jump_host, ssh_config_path
from .validators import validate_hostname, validate_port, validate_server_name, validate_username


def _show_ssh_help(manager: SSHManager) -> Segments:
    """显示已保存目标、SSH config 目标和常用入口。"""
    servers          = manager.list_servers()
    ssh_config_hosts = manager.get_ssh_config_hosts()

    lines: list[str] = []

    if servers:
        lines.append("📦 已保存的服务器:")
        for name in sorted(servers):
            lines.append(f"  • {name}")

    if ssh_config_hosts:
        if lines:
            lines.append("")
        lines.append("🔧 ~/.ssh/config 中的 Host:")
        for host in ssh_config_hosts[:10]:
            mark = "✓" if host in servers else " "
            lines.append(f"  {mark} {host}")
        if len(ssh_config_hosts) > 10:
            lines.append(f"  ... (共 {len(ssh_config_hosts)} 个)")

    lines.extend(
        [
            "",
            "📝 使用方式:",
            "  /ssh <名称> - 直接连接",
            "  /ssh <用户名>@<名称> - 以指定用户连接",
            "  /ssh import - 从 ~/.ssh/config 导入",
            "  /ssh list - 查看详细列表",
            "  连接后输入 showimg <路径或通配符> [--page N] - 分页发送图片",
        ]
    )

    if not servers and not ssh_config_hosts:
        lines.append("")
        lines.append("💡 使用 /ssh add 手动添加服务器")

    return segments(format_section("🖥️ SSH 远程控制", *lines))


async def _connect_to_server(
    server_name: str,
    context: PluginContextProtocol,
    manager: SSHManager,
    username_override: str | None = None,
) -> Segments:
    """连接到指定服务器，并在会话创建失败时回收连接。"""
    # 未持久化的名称仍可直接引用显式声明的 OpenSSH Host；连接时 manager 会按同一规则再解析。
    server = manager.resolve_server(server_name, username_override=username_override)
    if server is None:
        return command_result(
            format_error(
                f"服务器 '{server_name}' 不存在\n\n使用 /ssh list 或 /ssh config 查看可用服务器"
            ),
            "error",
        )

    user_id  = str(context.current_user_id)
    group_id = str(context.current_group_id) if context.current_group_id is not None else None
    success, message = await manager.connect(
        user_id, group_id, server_name, username_override=username_override
    )

    if not success:
        return command_result(message, "error")

    try:
        await context.create_session(
            initial_data={
                SessionKeys.SERVER_NAME  : server_name,
                SessionKeys.COMMAND_COUNT: 0,
                SessionKeys.STATE        : SessionState.CONNECTED,
            },
            timeout=SESSION_TIMEOUT,
        )
    except BaseException:
        # 会话没有建立时不能留下无法再由用户管理的 SSH 客户端。
        with suppress(Exception):
            manager.disconnect(user_id, group_id, server_name)
        raise

    return command_result(
        format_section(
            "🖥️ SSH 会话已开始",
            f"服务器: {server_name}",
            f"主机: {server['host']}",
            f"用户: {server['username']}",
            DIVIDER,
            "🎯 直接发送命令开始执行",
            "💡 输入「退出」/「取消」结束会话",
            "💡 输入「帮助」查看可用命令",
        )
    )


async def handle_ssh_main(
    args: str, event: dict[str, Any], context: PluginContextProtocol, manager: SSHManager
) -> Segments:
    """处理主 SSH 命令。"""

    if not PARAMIKO_AVAILABLE:
        return command_result(
            format_section("❌ SSH 功能不可用", "", "请安装 paramiko 库:", "pip install paramiko"),
            "error",
        )

    existing_session = await context.get_session()
    if existing_session is not None:
        if existing_session.plugin_name != "qingssh":
            return command_result("❌ 请先结束当前会话后再连接 SSH", "error")
        server_name = existing_session.get(SessionKeys.SERVER_NAME)
        user_id = str(context.current_user_id)
        group_id = str(context.current_group_id) if context.current_group_id is not None else None
        if server_name and manager.is_connected(user_id, group_id, server_name):
            return command_result(
                format_section(
                    "🖥️ 你已在SSH会话中",
                    f"当前连接: {server_name}",
                    "",
                    "直接发送命令执行",
                    "输入「退出」/「取消」结束会话",
                )
            )
        # 清除已经失去底层连接的旧 QingSSH 会话。
        await context.end_session()

    args = args.strip()
    if not args:
        return _show_ssh_help(manager)

    username_override = None
    server_name       = args

    if "@" in args:
        username_override, server_name = args.split("@", 1)
        if not username_override or not server_name or "@" in server_name:
            return command_result(
                "❌ 连接格式错误\n用法: /ssh <服务器名> 或 /ssh <用户名>@<服务器名>", "error"
            )
        is_valid, error_msg = validate_username(username_override)
        if not is_valid:
            return command_result(format_error(error_msg), "error")

    if event.get(COMMAND_RUNNER_EVENT_KEY):
        # 交互连接按“用户 + 会话 + 服务器”登记：替调用方连接会顶掉本人正在用的同名连接。
        return command_result(
            "❌ /ssh 交互连接只接受真人消息。agent 请用 ssh_run，一次性连接执行，"
            "不会占用或替换本人的 /ssh 会话。",
            "error",
        )

    return await _connect_to_server(
        server_name, context, manager, username_override=username_override
    )


async def handle_ssh_disconnect(
    args: str, event: dict[str, Any], context: PluginContextProtocol, manager: SSHManager
) -> Segments:
    """断开指定连接，未指定名称时处理当前 QingSSH 会话。"""
    session = await context.get_session()

    user_id       = str(context.current_user_id)
    group_id      = str(context.current_group_id) if context.current_group_id is not None else None
    target_server = args.strip() or None
    if target_server and any(character.isspace() for character in target_server):
        return command_result("❌ 用法: /ssh disconnect [服务器名]", "error")

    if session is not None and session.plugin_name == "qingssh":
        current_server = session.get(SessionKeys.SERVER_NAME)
        server_name    = target_server or current_server

        if server_name and manager.disconnect(user_id, group_id, server_name):
            if current_server == server_name:
                await context.end_session()
            return command_result(f"🔌 已断开SSH连接: {server_name}")

        if target_server:
            return command_result(f"❌ 服务器 '{target_server}' 未连接", "error")

        if current_server:
            await context.end_session()
            return command_result(f"🔌 已断开SSH连接: {current_server}")
        return command_result("❌ 当前没有活跃的SSH会话", "error")

    if target_server:
        if manager.disconnect(user_id, group_id, target_server):
            return command_result(f"🔌 已断开SSH连接: {target_server}")
        return command_result(f"❌ 服务器 '{target_server}' 未连接", "error")

    return command_result("❌ 当前没有活跃的SSH会话", "error")


async def handle_ssh_list(
    args: str, event: dict[str, Any], context: PluginContextProtocol, manager: SSHManager
) -> Segments:
    """列出已保存服务器及当前用户的连接状态。"""
    if args.strip():
        return segments("❌ 用法: /ssh list")
    servers = manager.list_servers()

    if not servers:
        return segments(
            f"📋 SSH 服务器列表\n{DIVIDER}\n暂无保存的服务器\n\n使用 /ssh add 来添加服务器"
        )

    lines = ["📋 SSH 服务器列表", DIVIDER]

    user_id  = str(context.current_user_id)
    group_id = str(context.current_group_id) if context.current_group_id is not None else None

    for name, config in sorted(servers.items()):
        status = "🟢" if manager.is_connected(user_id, group_id, name) else "⚪"
        lines.append(f"{status} {name}")
        username = config.get("username", "?")
        host     = config.get("host", "?")
        port     = config.get("port", "?")
        if has_jump_host(config):
            lines.append(f"   {username}@{host} (跳板机)")
        else:
            lines.append(f"   {username}@{host}:{port}")

    lines.append(DIVIDER)
    lines.append("使用 /ssh <名称> 连接服务器")

    return segments("\n".join(lines))


async def handle_ssh_status(
    args: str, event: dict[str, Any], context: PluginContextProtocol, manager: SSHManager
) -> Segments:
    """显示全部活跃 SSH 连接。"""
    if args.strip():
        return segments("❌ 用法: /ssh status")
    active_conns = manager.get_active_connections()

    if not active_conns:
        return segments("📊 当前没有任何活跃的 SSH 连接")

    lines = [f"📊 当前活跃 SSH 连接: {len(active_conns)} 个", DIVIDER]

    for conn in active_conns:
        s_name = conn["server_name"]
        u_id   = conn["user_id"]
        g_id   = conn["group_id"]

        info = f"🔌 {s_name}"
        if g_id is not None:
            info += f" [群: {g_id}]"
        info += f" [用户: {u_id}]"

        lines.append(info)

    lines.append(DIVIDER)

    return segments("\n".join(lines))


async def handle_ssh_add(
    args: str, event: dict[str, Any], context: PluginContextProtocol, manager: SSHManager
) -> Segments:
    """快速添加服务器，或在无参数时开始引导式会话。"""

    existing_session = await context.get_session()
    if existing_session is not None:
        return command_result("❌ 请先结束当前会话后再添加服务器", "error")

    try:
        parts = tokenize(args, strict=True)
    except ValueError:
        return command_result("❌ 参数中的引号没有闭合", "error")

    if not parts:
        await context.create_session(
            initial_data={
                SessionKeys.STATE        : SessionState.ADDING,
                SessionKeys.STEP         : "name",
                SessionKeys.SERVER_CONFIG: {},
            },
            timeout=ADD_SERVER_TIMEOUT,
        )
        return command_result(
            f"➕ 添加SSH服务器\n{DIVIDER}\n请输入服务器名称（用于标识）:\n\n💡 发送「取消」退出添加",
            "incomplete",
        )

    if len(parts) < 2:
        return command_result("❌ 参数不足\n用法: /ssh add <名称> <主机> [端口] [用户名]", "error")
    if len(parts) > 4:
        return command_result("❌ 参数过多\n用法: /ssh add <名称> <主机> [端口] [用户名]", "error")

    name = parts[0]
    is_valid, error_msg = validate_server_name(name)
    if not is_valid:
        return command_result(format_error(error_msg), "error")

    host = parts[1]

    is_valid, error_msg = validate_hostname(host)
    if not is_valid:
        return command_result(format_error(error_msg), "error")

    port = 22
    if len(parts) > 2:
        is_valid, port, error_msg = validate_port(parts[2])
        if not is_valid:
            return command_result(format_error(error_msg), "error")

    username = parts[3] if len(parts) > 3 else "root"
    is_valid, error_msg = validate_username(username)
    if not is_valid:
        return command_result(format_error(error_msg), "error")

    # 快速模式不接收聊天密码，默认使用 SSH Agent/本机密钥。
    if not await manager.add_server(name, host, port, username, auth_type="agent"):
        return command_result(f"❌ 服务器 '{name}' 已存在", "error")

    return command_result(
        format_server_added(name, host, port, username, "agent")
        + "\n💡 如需密码认证，请在管理员私聊中使用引导式 /ssh add"
    )


async def handle_ssh_remove(
    args: str, event: dict[str, Any], context: PluginContextProtocol, manager: SSHManager
) -> Segments:
    """删除服务器配置及相关连接。"""
    name = args.strip()

    if not name:
        return command_result(
            "❌ 请指定要删除的服务器名称\n\n用法: /ssh remove <服务器名>", "error"
        )
    if any(character.isspace() for character in name):
        return command_result("❌ 用法: /ssh remove <服务器名>", "error")

    if await manager.remove_server(name):
        return command_result(f"✅ 服务器 '{name}' 已删除")
    return command_result(f"❌ 服务器 '{name}' 不存在", "error")


async def handle_ssh_import(
    args: str, event: dict[str, Any], context: PluginContextProtocol, manager: SSHManager
) -> Segments:
    """从 ``~/.ssh/config`` 导入服务器。"""

    if not ssh_config_path().exists():
        return segments(
            f"❌ 未找到 ~/.ssh/config 文件\n{DIVIDER}\n请确保文件存在，或使用 /ssh add 手动添加服务器"
        )

    await manager.reload_ssh_config()

    args = args.strip()

    if args:
        if any(character.isspace() for character in args):
            return command_result("❌ 用法: /ssh import [Host名|all|全部]", "error")
        if args.lower() == "all" or args == "全部":
            count, imported = await manager.import_all_from_ssh_config()
            if count == 0:
                hosts = manager.get_ssh_config_hosts()
                if not hosts:
                    return command_result("❌ ~/.ssh/config 中没有找到有效的 Host 配置", "error")
                return command_result(
                    "ℹ️ 没有需要导入的新 Host：已全部导入，或其配置无法转换", "error"
                )

            lines = [f"✅ 成功导入 {count} 个服务器", DIVIDER]
            for name in imported[:10]:
                lines.append(f"  ✓ {name}")
            if len(imported) > 10:
                lines.append(f"  ... 及其他 {len(imported) - 10} 个")
            lines.append(DIVIDER)
            lines.append("使用 /ssh <名称> 连接")
            return command_result("\n".join(lines))

        success, message = await manager.import_from_ssh_config(args)
        if success:
            return command_result(f"{message}\n\n使用 /ssh {args} 连接")
        return command_result(f"❌ {message}", "error")

    hosts = manager.get_ssh_config_hosts()
    if not hosts:
        return command_result(
            f"❌ ~/.ssh/config 中没有找到有效的 Host 配置\n{DIVIDER}\n请检查 ~/.ssh/config 文件格式是否正确",
            "error",
        )

    servers = manager.list_servers()

    lines = ["📥 从 ~/.ssh/config 导入", DIVIDER]
    lines.append("可导入的 Host:")

    new_hosts      = [host for host in hosts if host not in servers]
    existing_count = len(hosts) - len(new_hosts)

    if new_hosts:
        for host in new_hosts[:15]:
            config = manager.get_ssh_config_for_host(host)
            if config:
                if has_jump_host(config):
                    lines.append(f"  • {host} → {config['user']}@{config['hostname']} (跳板机)")
                else:
                    lines.append(f"  • {host} → {config['user']}@{config['hostname']}")
            else:
                lines.append(f"  • {host}")
        if len(new_hosts) > 15:
            lines.append(f"  ... (共 {len(new_hosts)} 个可导入)")
    else:
        lines.append("  (所有 Host 都已导入)")

    if existing_count:
        lines.append("")
        lines.append(f"已导入: {existing_count} 个")

    lines.append("")
    lines.append("📝 用法:")
    lines.append("  /ssh import <Host名> - 导入单个")
    lines.append("  /ssh import all - 导入全部")

    return segments("\n".join(lines))


async def handle_ssh_config_list(
    args: str, event: dict[str, Any], context: PluginContextProtocol, manager: SSHManager
) -> Segments:
    """列出 ``~/.ssh/config`` 中可直接使用的 Host。"""

    if args.strip():
        return segments("❌ 用法: /ssh config")

    await manager.reload_ssh_config()

    hosts = manager.get_ssh_config_hosts()

    if not hosts:
        if not ssh_config_path().exists():
            return segments("❌ 未找到 ~/.ssh/config 文件")
        return segments("❌ ~/.ssh/config 中没有找到有效的 Host 配置")

    lines = ["🔧 ~/.ssh/config 配置", DIVIDER]

    servers = manager.list_servers()

    for host in hosts[:20]:
        config   = manager.get_ssh_config_for_host(host)
        imported = "✓" if host in servers else " "

        if config:
            identity = ""
            if config.get("identityfile"):
                key_file = Path(config["identityfile"][0]).name
                identity = f" 🔑{key_file}"
            lines.append(f"{imported} {host}")
            if has_jump_host(config):
                lines.append(f"    {config['user']}@{config['hostname']} 🔀跳板机{identity}")
            else:
                lines.append(
                    f"    {config['user']}@{config['hostname']}:{config['port']}{identity}"
                )
        else:
            lines.append(f"{imported} {host}")

    if len(hosts) > 20:
        lines.append(f"... (共 {len(hosts)} 个 Host)")

    lines.append(DIVIDER)
    lines.append("✓ = 已导入到插件")
    lines.append("")
    lines.append("💡 可直接使用 /ssh <Host名> 连接")
    lines.append("💡 使用 /ssh import <Host名> 保存配置")

    return segments("\n".join(lines))
