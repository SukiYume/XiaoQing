"""QingSSH 的服务器配置、连接、命令执行与 SFTP 管理。"""

import asyncio
import codecs
import fnmatch
import json
import logging
import os
import re
import shlex
import threading
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine, Mapping
from contextlib import ExitStack, asynccontextmanager, suppress
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass
from functools import wraps
from io import StringIO
from pathlib import Path
from typing import Any, ParamSpec, TypedDict, TypeVar, cast
from weakref import WeakValueDictionary

from core.sdk.address import PeerId, channel_name, format_scope, parse_scope
from core.sdk.args import parse_int
from core.sdk.plugin_base import atomic_write_text
from core.sdk.public_errors import public_error_message
from core.shared.lifecycle import (
    DeferredCancellation,
    await_owned,
    await_owned_task,
    to_thread_owned,
)
from core.shared.log import LogEvent

from .config import (
    COMMAND_TIMEOUT,
    CONNECT_TIMEOUT,
    EXIT_CODE_ERROR,
    EXIT_CODE_INTERRUPTED,
    EXIT_CODE_TIMEOUT,
    MAX_OUTPUT_LENGTH,
)

# agent 一次性命令的输出预算；调用方会再按自己的上下文预算截断。
SERVICE_OUTPUT_CHARS = 32_000

# 连接每个阶段的上限；建立代理通道时也按它等待。
_DIAL_TIMEOUTS = {
    "timeout"        : CONNECT_TIMEOUT,
    "banner_timeout" : CONNECT_TIMEOUT,
    "auth_timeout"   : CONNECT_TIMEOUT,
    "channel_timeout": CONNECT_TIMEOUT,
}

# Paramiko 是可选依赖；未安装时仍允许框架发现并加载插件。
try:
    import paramiko
    from paramiko.config import SSHConfig

    PARAMIKO_AVAILABLE = True
except ImportError:
    PARAMIKO_AVAILABLE = False
    paramiko           = cast(Any, None)
    SSHConfig          = cast(Any, None)

log                                              = logging.getLogger(__name__)
_CURRENT_REQUEST_CONTEXT: ContextVar[Any | None] = ContextVar(
    "qingssh_current_request_context", default=None
)

_SSH_OPTIONS_WITH_ARG = {
    "-B",
    "-b",
    "-c",
    "-D",
    "-E",
    "-e",
    "-F",
    "-I",
    "-i",
    "-J",
    "-L",
    "-l",
    "-m",
    "-O",
    "-o",
    "-p",
    "-Q",
    "-R",
    "-S",
    "-W",
    "-w",
}


@dataclass(frozen=True)
class CommandTerminationResult:
    """一次远端命令终止及本地资源回收的结果。"""

    found           : bool
    local_cleaned   : bool
    remote_confirmed: bool

    @property
    def remote_unknown(self) -> bool:
        return self.found and not self.remote_confirmed


class UnsupportedProxyCommand(ValueError):
    """ProxyCommand 不是受支持的安全 ``ssh -W`` 形式。"""


class SSHConfigurationError(ValueError):
    """服务器配置里的凭据不可用。"""


class UnknownHostKeyError(Exception):
    """主机指纹不在本机 known_hosts 里，参数是主机名。"""


class _KnownHostsOnly:
    """只连接 known_hosts 里核对过的主机。"""

    def missing_host_key(self, client: Any, hostname: str, key: Any) -> None:
        raise UnknownHostKeyError(hostname)


class _ActiveCommand(TypedDict):
    """活跃命令通道及其远端进程组首进程。"""

    channel   : Any
    remote_pid: int | None


OutputCallback = Callable[[str], Awaitable[Any]]
_P             = ParamSpec("_P")
_T             = TypeVar("_T")


class _BoundedOutputCollector:
    """作为输出回调收集命令输出，最多保留 ``limit`` 个字符并记录是否被截断。"""

    def __init__(self, limit: int) -> None:
        self._limit             = limit
        self._chunks: list[str] = []
        self._captured          = 0
        self.truncated          = False

    async def __call__(self, text: str) -> None:
        remaining = self._limit - self._captured
        if remaining <= 0:
            self.truncated = self.truncated or bool(text)
            return
        piece = text[:remaining]
        self._chunks.append(piece)
        self._captured += len(piece)
        self.truncated = self.truncated or len(text) > remaining

    @property
    def text(self) -> str:
        return "".join(self._chunks)


# SFTP 通道默认 timeout=None：网络半断时 stat/get/listdir 会无限等待，取消也只能干等线程。
_SFTP_IO_TIMEOUT_SECONDS = 30.0


def _open_sftp_bounded(client: Any) -> Any:
    """打开 SFTP 会话并给底层通道设置读写超时，阻塞读取到期即抛错，线程得以结束。"""

    sftp = client.open_sftp()
    sftp.get_channel().settimeout(_SFTP_IO_TIMEOUT_SECONDS)
    return sftp


def _owned_edit(
    method: Callable[_P, Coroutine[Any, Any, _T]],
) -> Callable[_P, Coroutine[Any, Any, _T]]:
    """写盘、存取密码和断开连接一起做完，期间收到的取消最后才传播：磁盘、密钥和内存始终一致。"""

    @wraps(method)
    async def run(*args: _P.args, **kwargs: _P.kwargs) -> _T:
        return await await_owned(method(*args, **kwargs))

    return run


def _close_resource(resource: Any) -> bool:
    """独立关闭每个资源，单个失败仍能继续回收其余资源。"""
    try:
        resource.close()
    except Exception as exc:
        log.error(LogEvent("ssh_resource.close_failed", error=exc))
        return False
    return True


def _close_client(client: Any) -> None:
    jump = getattr(client, "_jump_client", None)
    _close_resource(client)
    if jump is not None:
        _close_resource(jump)


def has_jump_host(config: Mapping[str, Any]) -> bool:
    """服务器或 ``~/.ssh/config`` 条目是否声明了跳板（ProxyCommand 或 ProxyJump）。"""

    return bool(config.get("proxycommand") or config.get("proxyjump"))


def ssh_config_path() -> Path:
    """当前用户的 OpenSSH 客户端配置文件路径。"""

    return Path.home() / ".ssh" / "config"


def _expand_proxycommand(proxycommand: str, server: dict[str, Any]) -> str:
    return (
        proxycommand.replace("%h", server["host"])
        .replace("%p", str(server["port"]))
        .replace("%r", server["username"])
    )


def _parse_proxyjump_command(proxycommand: str) -> dict[str, Any] | None:
    try:
        parts = shlex.split(proxycommand, posix=(os.name != "nt"))
    except ValueError:
        return None

    if not parts:
        return None

    executable = Path(parts[0]).name.lower()
    if executable not in {"ssh", "ssh.exe"}:
        return None

    jump_host  = None
    jump_user  = None
    jump_port  = None
    saw_tunnel = False
    idx        = 1

    while idx < len(parts):
        part = parts[idx]

        if part == "-W":
            if idx + 1 >= len(parts):
                return None
            saw_tunnel = True
            idx += 2
            continue
        if part.startswith("-W") and len(part) > 2:
            saw_tunnel = True
            idx += 1
            continue
        if part == "-l":
            if idx + 1 >= len(parts):
                return None
            jump_user = parts[idx + 1]
            idx += 2
            continue
        if part.startswith("-l") and len(part) > 2:
            jump_user = part[2:]
            idx += 1
            continue
        if part == "-p":
            if idx + 1 >= len(parts):
                return None
            jump_port = parse_int(parts[idx + 1], minimum=1, maximum=65535)
            if jump_port is None:
                return None
            idx += 2
            continue
        if part.startswith("-p") and len(part) > 2:
            jump_port = parse_int(part[2:], minimum=1, maximum=65535)
            if jump_port is None:
                return None
            idx += 1
            continue
        if part in _SSH_OPTIONS_WITH_ARG:
            if idx + 1 >= len(parts):
                return None
            idx += 2
            continue
        if part.startswith("-"):
            idx += 1
            continue

        jump_host = part
        idx += 1

    if not saw_tunnel or not jump_host:
        return None

    if "@" in jump_host and not jump_user:
        jump_user, jump_host = jump_host.split("@", 1)

    if not jump_host or jump_user == "":
        return None

    return {"jump_host": jump_host, "jump_user": jump_user, "jump_port": jump_port}


def _parse_proxyjump_spec(proxyjump: str) -> dict[str, Any] | None:
    """解析单跳 ``[user@]host[:port]``，拒绝链式或含空白的目标。"""

    if (
        not proxyjump
        or proxyjump != proxyjump.strip()
        or proxyjump.casefold() == "none"
        or "," in proxyjump
        or any(character.isspace() for character in proxyjump)
    ):
        return None

    target    = proxyjump
    jump_user = None
    if "@" in target:
        jump_user, target = target.split("@", 1)
        if not jump_user or "@" in target:
            return None

    jump_port = None
    if target.startswith("["):
        closing = target.find("]")
        if closing <= 1:
            return None
        jump_host = target[1:closing]
        suffix    = target[closing + 1 :]
        if suffix:
            if not suffix.startswith(":"):
                return None
            jump_port = parse_int(suffix[1:], minimum=1, maximum=65535)
            if jump_port is None:
                return None
    else:
        if target.count(":") > 1:
            return None
        jump_host, separator, port_text = target.rpartition(":")
        if not separator:
            jump_host = target
        else:
            jump_port = parse_int(port_text, minimum=1, maximum=65535)
            if jump_port is None:
                return None

    if not jump_host:
        return None
    return {"jump_host": jump_host, "jump_user": jump_user, "jump_port": jump_port}


def _open_command_channel(transport: Any, command: str, cancelled: threading.Event) -> Any:
    ch = transport.open_session()
    try:
        if cancelled.is_set():
            ch.close()
            return None
        ch.set_combine_stderr(True)
        # setsid 让命令独占进程组，停止时能整组收回；Git Bash 和 macOS 没有 setsid，
        # 退回普通后台进程，停止时只能直接结束该进程。
        quoted  = shlex.quote(command)
        wrapped = (
            f"if command -v setsid >/dev/null 2>&1; then setsid sh -c {quoted} & "
            f"else sh -c {quoted} & fi; pid=$!; "
            'printf \'__XQ_PID__%s\\n\' "$pid"; wait "$pid"'
        )
        if cancelled.is_set():
            ch.close()
            return None
        ch.exec_command(wrapped)
        return ch
    except BaseException:
        ch.close()
        raise


class SSHManager:
    """按“用户、群、服务器”隔离 SSH 客户端与活跃命令。"""

    def __init__(self, data_dir: Path, context: Any | None = None) -> None:
        self.data_dir = data_dir
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.servers_file                       = data_dir / "servers.json"
        self._base_context                      = context
        self.servers: dict[str, dict[str, Any]] = {}
        # servers.json 加载失败后为 True：内存里的空快照不能再写回磁盘覆盖原文件。
        self._servers_load_failed                       = False
        self.connections: dict[str, Any]                = {}
        self.active_channels: dict[str, _ActiveCommand] = {}
        self._ssh_config: Any | None                    = None
        self._config_lock                               = asyncio.Lock()
        self._initialize_lock                           = asyncio.Lock()
        # 持有者与等待者持有强引用，最后一个协程离开后该键自动释放。
        self._connection_locks: WeakValueDictionary[str, asyncio.Lock]  = WeakValueDictionary()
        self._termination_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self._pending_connection_keys: set[str]                         = set()
        # xiaoqing_agent 的一次性连接不属于任何会话，孤儿清理必须跳过它们。
        self.service_connection_keys: set[str]                 = set()
        self._service_tasks: set[asyncio.Task[dict[str, Any]]] = set()
        self._initialized                                      = False

    @property
    def context(self) -> Any:
        """返回当前任务绑定的请求上下文，否则回退到生命周期上下文。"""

        return _CURRENT_REQUEST_CONTEXT.get() or self._base_context

    def _unexpected_error_message(self, exc: BaseException, *, component: str) -> str:
        """记 ``public_error`` 日志，返回给会话的公开错误说明。"""

        return cast(str, public_error_message(self.context, exc, component=component))

    # ──────────────────── 初始化与持久化配置 ────────────────────

    async def initialize(self) -> None:
        """仅初始化一次，避免并发入口重复加载并覆盖配置。"""

        if self._initialized:
            return
        async with self._initialize_lock:
            if self._initialized:
                return
            await self._load_servers()
            await self.reload_ssh_config()
            self._initialized = True

    async def _load_servers(self) -> None:
        try:
            text = await asyncio.to_thread(self.servers_file.read_text, encoding="utf-8")
            self.servers = json.loads(text)
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as exc:
            log.error(LogEvent("servers.load_failed", error=exc))
            self._servers_load_failed = True

    async def _save_servers(self, servers: dict[str, dict[str, Any]]) -> None:
        """原子写盘成功后才换上新配置。"""

        if self._servers_load_failed:
            raise RuntimeError(
                "SSH 服务器配置加载失败，已阻止写入以免覆盖原文件；修复 servers.json 后重新加载插件"
            )
        payload = json.dumps(servers, ensure_ascii=False, indent=4)
        await asyncio.to_thread(atomic_write_text, self.servers_file, payload)
        self.servers = servers

    async def _delete_secret(self, password_ref: str) -> None:
        """尽力删除不再有服务器引用的密码。"""

        try:
            await asyncio.to_thread(self.context.delete_secret, password_ref)
        except Exception as exc:
            log.error(LogEvent("secret_delete.failed", error=exc))

    async def reload_ssh_config(self) -> None:
        """重新读取 ``~/.ssh/config``；文件消失或解析失败时清空旧缓存。"""

        self._ssh_config = None
        if not PARAMIKO_AVAILABLE:
            return
        config_path = ssh_config_path()
        if not config_path.is_file():
            return
        try:
            text = await asyncio.to_thread(config_path.read_text, encoding="utf-8")
            config = SSHConfig()
            config.parse(StringIO(text))
            self._ssh_config = config
        except Exception as exc:
            log.warning(LogEvent("ssh_config.load_failed", error=exc))

    # ──────────────────── OpenSSH config 导入 ────────────────────

    def get_ssh_config_hosts(self) -> list[str]:
        """获取 ~/.ssh/config 中的所有 Host 名称"""
        if self._ssh_config is None:
            return []

        return sorted(
            host for host in self._ssh_config.get_hostnames() if "*" not in host and "?" not in host
        )

    def get_ssh_config_for_host(self, host: str) -> dict[str, Any] | None:
        """获取 ~/.ssh/config 中特定 Host 的配置"""
        if self._ssh_config is None or host not in self.get_ssh_config_hosts():
            return None

        try:
            config    = self._ssh_config.lookup(host)
            port      = int(config.get("port", 22))
            proxyjump = config.get("proxyjump")
        except Exception as exc:
            log.error(LogEvent("config_lookup", status="failed", payload=host, error=exc))
            return None
        if not 1 <= port <= 65535:
            return None
        return {
            "hostname"    : config.get("hostname", host),
            "port"        : port,
            "user"        : config.get("user", "root"),
            "identityfile": config.get("identityfile", []),
            "proxycommand": config.get("proxycommand"),
            "proxyjump"   : None if (proxyjump or "").casefold() == "none" else proxyjump,
        }

    def _build_imported_server(self, host_name: str) -> dict[str, Any] | None:
        """把一个 OpenSSH Host 条目转换为插件持久化格式。"""

        config = self.get_ssh_config_for_host(host_name)
        if config is None:
            return None
        server: dict[str, Any] = {
            "host"     : config["hostname"],
            "port"     : config["port"],
            "username" : config["user"],
            "auth_type": "key" if config["identityfile"] else "agent",
        }
        if config["identityfile"]:
            server["key_path"] = Path(config["identityfile"][0]).expanduser().as_posix()
        for field in ("proxycommand", "proxyjump"):
            if config[field]:
                server[field] = config[field]
        return server

    @_owned_edit
    async def import_from_ssh_config(self, host_name: str) -> tuple[bool, str]:
        """从 ~/.ssh/config 导入一个服务器配置，保存名与 Host 名相同。"""

        server = self._build_imported_server(host_name)
        if server is None:
            return False, f"在 ~/.ssh/config 中未找到 Host: {host_name}"
        async with self._config_lock:
            if host_name in self.servers:
                return False, f"服务器 '{host_name}' 已存在"
            await self._save_servers({**self.servers, host_name: server})
        if has_jump_host(server):
            return True, f"✅ 已导入: {host_name}（使用跳板机）"
        return True, f"✅ 已导入: {host_name} ({server['host']}:{server['port']})"

    @_owned_edit
    async def import_all_from_ssh_config(self) -> list[str]:
        """在一次原子写盘中导入全部尚未保存的有效 Host，返回它们的名字。"""

        async with self._config_lock:
            imported = {
                host: server
                for host in self.get_ssh_config_hosts()
                if host not in self.servers and (server := self._build_imported_server(host))
            }
            if imported:
                await self._save_servers({**self.servers, **imported})
        return list(imported)

    @_owned_edit
    async def add_server(
        self,
        name: str,
        host: str,
        port: int            = 22,
        username: str        = "root",
        auth_type: str       = "password",
        password: str | None = None,
        key_path: str | None = None,
    ) -> bool:
        """新增服务器；密码先写入 Core 密钥存储，再与配置文件以同一逻辑事务提交。"""

        server: dict[str, Any] = {
            "host"     : host,
            "port"     : port,
            "username" : username,
            "auth_type": auth_type,
        }
        if key_path:
            server["key_path"] = key_path
        async with self._config_lock:
            if name in self.servers:
                return False
            try:
                if password is not None:
                    server["password_ref"] = f"passwords.{uuid.uuid4().hex}"
                    await asyncio.to_thread(
                        self.context.set_secret, server["password_ref"], password
                    )
                await self._save_servers({**self.servers, name: server})
            except Exception:
                if password is not None:
                    await self._delete_secret(server["password_ref"])
                raise
        log.info(
            LogEvent("server_add", status="success", payload="\0".join((name, host, str(port))))
        )
        return True

    @_owned_edit
    async def remove_server(self, name: str) -> bool:
        """先提交配置删除，再回收密码引用和该名称的所有连接。"""

        async with self._config_lock:
            server = self.servers.get(name)
            if server is None:
                return False
            await self._save_servers({key: row for key, row in self.servers.items() if key != name})
        if server.get("password_ref"):
            await self._delete_secret(server["password_ref"])
        for key in list(self.connections):
            if self.parse_connection_key(key)[2] == name:
                self.disconnect_key(key)
        return True

    def get_server(self, name: str) -> dict[str, Any] | None:
        """返回单个配置副本，防止调用方绕过持久化事务修改状态。"""

        server = self.servers.get(name)
        return deepcopy(server) if server is not None else None

    def list_servers(self) -> dict[str, dict[str, Any]]:
        """返回全部配置的防御性副本。"""

        return deepcopy(self.servers)

    # ──────────────────── 连接索引与资源回收 ────────────────────

    @staticmethod
    def build_connection_key(user_id: PeerId | None, group_id: PeerId | None, name: str) -> str:
        """生成 ``用户:群:服务器`` 隔离键。"""

        user  = format_scope(channel_name(), "private", str(user_id))
        group = None if group_id is None else format_scope(channel_name(), "group", group_id)
        return f"{user}:{group}:{name}"

    @staticmethod
    def parse_connection_key(key: str) -> tuple[str, str | None, str]:
        user_id, group_id, name = key.split(":", 2)
        return (
            parse_scope(user_id).target_id,
            None if group_id == "None" else parse_scope(group_id).target_id,
            name,
        )

    def disconnect_key(self, key: str, *, send_interrupt: bool = True) -> bool:
        active = self.active_channels.pop(key, None)
        if active is not None:
            channel = active["channel"]
            if send_interrupt:
                with suppress(Exception):
                    if channel.send_ready():
                        channel.send("\x03")
            _close_resource(channel)

        client = self.connections.pop(key, None)
        if client is not None:
            _close_client(client)
        return client is not None or active is not None

    def _configured_max_connections(self) -> int:
        plugin_config = (
            {}
            if self.context is None
            else self.context.get_settings_snapshot().plugin_config("qingssh")
        )
        try:
            configured = int(plugin_config.get("max_connections", 32))
        except (TypeError, ValueError):
            configured = 32
        return max(1, configured)

    def resolve_server(
        self, name: str, *, username_override: str | None = None
    ) -> dict[str, Any] | None:
        """解析已保存配置；找不到时再回退到显式声明的 OpenSSH Host，并套用用户名覆盖。"""

        server = self.get_server(name) or self._build_imported_server(name)
        if server is not None and username_override:
            server["username"] = username_override
        return server

    def _target_connect_kwargs(self, server: dict[str, Any]) -> dict[str, Any]:
        """``paramiko`` 的连接参数；没写认证方式时由它自己尝试 SSH Agent 和默认密钥。"""

        connect_kwargs: dict[str, Any] = {
            "hostname": server["host"],
            "port"    : server["port"],
            "username": server["username"],
            **_DIAL_TIMEOUTS,
        }
        auth_type = server.get("auth_type", "agent")
        if auth_type == "key":
            connect_kwargs["key_filename"] = server["key_path"]
        elif auth_type == "password":
            password_ref = server.get("password_ref")
            password     = self.context.get_secret(password_ref) if password_ref else None
            if not password:
                raise SSHConfigurationError("密码凭据不存在或为空")
            connect_kwargs.update(password=password, allow_agent=False, look_for_keys=False)
        return connect_kwargs

    async def _configure_proxy_jump(
        self,
        server: dict[str, Any],
        connect_kwargs: dict[str, Any],
        client: Any,
        cleanup: ExitStack,
    ) -> None:
        if not has_jump_host(server):
            return
        if server.get("proxyjump"):
            jump_target = _parse_proxyjump_spec(server["proxyjump"])
        else:
            jump_target = _parse_proxyjump_command(
                _expand_proxycommand(server["proxycommand"], server)
            )
        if not jump_target:
            raise UnsupportedProxyCommand

        jump_host_name              = jump_target["jump_host"]
        jump_conf                   = self.get_ssh_config_for_host(jump_host_name) or {}
        jump_kwargs: dict[str, Any] = {
            "hostname": jump_conf.get("hostname", jump_host_name),
            "port"    : jump_target["jump_port"] or jump_conf.get("port", 22),
            "username": jump_target["jump_user"] or jump_conf.get("user", "root"),
            **_DIAL_TIMEOUTS,
        }
        if jump_conf.get("identityfile"):
            jump_kwargs["key_filename"] = os.path.expanduser(jump_conf["identityfile"][0])

        jump = self._new_client(cleanup)
        await to_thread_owned(jump.connect, **jump_kwargs)

        def create_proxy_socket() -> None:
            sock = jump.get_transport().open_channel(
                "direct-tcpip", (server["host"], server["port"]), ("0.0.0.0", 0)
            )
            cleanup.callback(_close_resource, sock)
            connect_kwargs["sock"] = sock

        await to_thread_owned(create_proxy_socket)
        client._jump_client = jump
        log.info(LogEvent("jump_connect", status="success", payload=jump_host_name))

    def _new_client(self, cleanup: ExitStack) -> Any:
        """只信任本机 known_hosts 里的主机指纹；文件读不了时记警告继续。"""

        client = paramiko.SSHClient()
        cleanup.callback(_close_resource, client)
        client.set_missing_host_key_policy(_KnownHostsOnly())
        try:
            client.load_system_host_keys()
        except Exception as exc:
            log.warning(LogEvent("host_keys.load_failed", error=exc))
        known_hosts = Path.home() / ".ssh" / "known_hosts"
        if known_hosts.exists():
            try:
                client.load_host_keys(str(known_hosts))
            except Exception as exc:
                log.warning(LogEvent("known_hosts.load_failed", error=exc))
        return client

    @staticmethod
    def _authentication_failure_message(server: dict[str, Any]) -> str:
        return (
            "❌ 认证失败\n"
            f"服务器: {server['host']}:{server['port']}\n"
            f"用户: {server['username']}\n\n"
            "💡 请检查:\n"
            "  1. 用户名和密码是否正确\n"
            "  2. 如使用密钥，确保 ssh-agent 已运行\n"
            "  3. 如使用私钥，请确认私钥配置可用"
        )

    async def _connect_resolved_server(
        self, *, key: str, name: str, server: dict[str, Any]
    ) -> tuple[bool, str]:
        cleanup     = ExitStack()
        audit_value = "\0".join((name, server["host"], str(server["port"]), server["username"]))
        try:
            client         = self._new_client(cleanup)
            connect_kwargs = self._target_connect_kwargs(server)
            await self._configure_proxy_jump(server, connect_kwargs, client, cleanup)
            log.info(LogEvent("connect", status="started", payload=audit_value))
            await to_thread_owned(client.connect, **connect_kwargs)
            previous = self.connections.pop(key, None)
            if previous is not None:
                await to_thread_owned(_close_client, previous)
            self.connections[key] = client
            cleanup.pop_all()
            log.info(LogEvent("connect", status="success", payload=audit_value))
            return True, f"✅ 成功连接到 {name} ({server['host']})"
        except UnsupportedProxyCommand:
            return (False, "❌ 仅支持单跳 ProxyJump 或安全的 ssh -W ProxyCommand，请检查 SSH 配置")
        except SSHConfigurationError as exc:
            return False, f"❌ 服务器配置无效: {exc}"
        except paramiko.AuthenticationException as exc:
            log.warning(LogEvent("connect", status="failed", payload=audit_value, error=exc))
            return False, self._authentication_failure_message(server)
        except UnknownHostKeyError as exc:
            log.warning(LogEvent("connect", status="failed", payload=audit_value, error=exc))
            return (
                False,
                f"❌ {exc} 的主机指纹不在本机 known_hosts 里\n\n"
                "请从可信渠道核对指纹，写入 Bot 账户的 ~/.ssh/known_hosts 后再连接",
            )
        except paramiko.BadHostKeyException as exc:
            log.warning(LogEvent("connect", status="failed", payload=audit_value, error=exc))
            return (
                False,
                "❌ SSH Host Key 不匹配\n\n"
                "这通常发生在：\n"
                "  • 服务器重新安装了系统\n"
                "  • 服务器重新生成了密钥\n\n"
                "请核对主机指纹，并确认本机 known_hosts 中的记录",
            )
        except asyncio.CancelledError as exc:
            log.warning(LogEvent("connect", status="failed", payload=audit_value, error=exc))
            raise
        except Exception as exc:
            log.warning(LogEvent("connect", status="failed", payload=audit_value, error=exc))
            return False, self._unexpected_error_message(exc, component="qingssh.connect")
        finally:
            cleanup.close()

    async def connect(
        self,
        user_id: PeerId | None,
        group_id: PeerId | None,
        name: str,
        username_override: str | None = None,
    ) -> tuple[bool, str]:
        """解析配置、预留容量并原子安装一个隔离的 SSH 客户端。"""

        if not PARAMIKO_AVAILABLE:
            return False, "❌ 未安装 paramiko 库，请运行: pip install paramiko"

        key = self.build_connection_key(user_id, group_id, name)
        async with self._connection_locks.setdefault(key, asyncio.Lock()):
            self.get_active_connections()
            maximum  = self._configured_max_connections()
            occupied = self.connections.keys() | self._pending_connection_keys
            if key not in occupied and len(occupied) >= maximum:
                return False, f"❌ SSH 活跃连接已达到配置上限 ({maximum})"
            # 容量检查和预留都在同一事件循环中完成，中间没有等待点。
            self._pending_connection_keys.add(key)
            try:
                server = self.resolve_server(name, username_override=username_override)
                if server is None:
                    return False, f"❌ 服务器 '{name}' 不存在"
                return await self._connect_resolved_server(key=key, name=name, server=server)
            finally:
                self._pending_connection_keys.discard(key)

    def disconnect(self, user_id: PeerId | None, group_id: PeerId | None, name: str) -> bool:
        """断开连接（用户+群隔离）"""
        return self.disconnect_key(self.build_connection_key(user_id, group_id, name))

    def is_connected(self, user_id: PeerId | None, group_id: PeerId | None, name: str) -> bool:
        """检查是否已连接（用户+群隔离）"""
        return (
            self._connected_client(self.build_connection_key(user_id, group_id, name)) is not None
        )

    def _connected_client(self, key: str) -> Any:
        client = self.connections.get(key)
        if client is None:
            return None
        try:
            transport = client.get_transport()
            active    = transport is not None and transport.is_active()
        except Exception:
            active = False
        if not active:
            self.disconnect_key(key, send_interrupt=False)
            return None
        return client

    def get_active_connections(self) -> list[dict[str, str | None]]:
        """返回真实存活的连接，并顺手清除底层已断开的客户端。"""

        active_list: list[dict[str, str | None]] = []
        for key in list(self.connections):
            if self._connected_client(key) is not None:
                user_id, group_id, server_name = self.parse_connection_key(key)
                active_list.append(
                    {"user_id": user_id, "group_id": group_id, "server_name": server_name}
                )
        return active_list

    # ──────────────────── 远端命令执行与终止 ────────────────────

    async def stop_command(
        self, user_id: PeerId | None, group_id: PeerId | None, name: str
    ) -> CommandTerminationResult:
        """
        停止指定服务器上正在运行的命令（用户+群隔离）

        先尝试向远端进程组发送 TERM/KILL，再无条件关闭本地通道。
        """
        key = self.build_connection_key(user_id, group_id, name)
        return await self._terminate_active_command(key)

    async def _terminate_active_command(
        self, key: str, expected: _ActiveCommand | None = None
    ) -> CommandTerminationResult:
        """串行清理同一隔离键，避免停止、超时和取消重复操作同一通道。"""

        async with self._termination_locks.setdefault(key, asyncio.Lock()):
            return await self._terminate_active_command_locked(key, expected)

    async def _terminate_active_command_locked(
        self, key: str, expected: _ActiveCommand | None
    ) -> CommandTerminationResult:
        captured = self.active_channels.get(key)
        if expected is not None and expected is not captured:
            # 旧任务迟到的取消只回收自己取得的通道；同键的新任务继续运行。
            stale = expected["channel"]
            if stale is not None and not stale.closed:
                _close_resource(stale)
        if captured is None or (expected is not None and expected is not captured):
            return CommandTerminationResult(found=False, local_cleaned=True, remote_confirmed=False)
        channel          = captured["channel"]
        remote_pid       = captured["remote_pid"]
        client           = self.connections.get(key)
        remote_confirmed = False

        async def wait_for_remote_exit() -> bool:
            for _ in range(20):
                if channel.exit_status_ready() or not channel.active:
                    return True
                await asyncio.sleep(0.1)
            return False

        try:
            if remote_pid is not None and client is not None:
                for signal_name in ("TERM", "KILL"):
                    command = (
                        f"kill -{signal_name} -- -{remote_pid} 2>/dev/null"
                        f" || kill -{signal_name} {remote_pid}"
                    )
                    try:
                        await asyncio.wait_for(
                            asyncio.to_thread(client.exec_command, command), timeout=5
                        )
                    except Exception as exc:
                        log.warning(LogEvent("terminate", status="signal_failed", error=exc))
                        continue
                    if await wait_for_remote_exit():
                        remote_confirmed = True
                        break
        finally:
            local_cleaned = _close_resource(channel)
            if self.active_channels.get(key) is captured:
                self.active_channels.pop(key, None)

        if not remote_confirmed:
            log.warning(LogEvent("terminate", status="remote_unknown", payload=key))
        return CommandTerminationResult(
            found=True, local_cleaned=local_cleaned, remote_confirmed=remote_confirmed
        )

    async def execute_command_stream(
        self,
        user_id: PeerId | None,
        group_id: PeerId | None,
        name: str,
        command: str,
        output_callback: OutputCallback,
        *,
        timeout: float = COMMAND_TIMEOUT,
    ) -> int:
        """
        流式执行命令（用户+群隔离），``timeout`` 为 0 时不限时。

        通过回调函数实时推送命令输出。
        """
        key                    = self.build_connection_key(user_id, group_id, name)
        record: _ActiveCommand = {"channel": None, "remote_pid": None}
        try:
            async with asyncio.timeout(timeout or None):
                return await self._execute_command_stream_impl(
                    key, record, command, output_callback
                )
        except TimeoutError:
            termination = await self._terminate_active_command(key, record)
            if termination.remote_unknown:
                await output_callback("\n⚠️ 远端进程终止状态未知，请登录服务器确认")
            return int(EXIT_CODE_TIMEOUT)
        except asyncio.CancelledError:
            try:
                await await_owned(self._terminate_active_command(key, record))
            except Exception as exc:
                log.error(LogEvent("cancel_cleanup", status="failed", payload=key, error=exc))
            raise

    async def _execute_command_stream_impl(
        self, key: str, record: _ActiveCommand, command: str, output_callback: OutputCallback
    ) -> int:
        client = self._connected_client(key)
        if client is None:
            await output_callback("❌ 未连接到服务器")
            return int(EXIT_CODE_ERROR)

        channel: Any                         = None
        keep_registered                      = False
        active_record: _ActiveCommand | None = None

        try:
            # 建通道线程持有资源直至交接；取消标记阻止尚未发出的远端执行。
            cancelled = threading.Event()
            opening   = asyncio.create_task(
                asyncio.to_thread(_open_command_channel, client.get_transport(), command, cancelled)
            )
            try:
                channel = await asyncio.shield(opening)
            except asyncio.CancelledError as exc:
                cancelled.set()
                cancellation = DeferredCancellation()
                cancellation.capture(exc)
                channel = await await_owned_task(opening, cancellation)
                cancellation.raise_if_requested()

            record["channel"]         = channel
            active_record             = record
            self.active_channels[key] = active_record

            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

            marker_buffer = ""
            marker_seen   = False

            async def emit_data(data: bytes) -> None:
                nonlocal marker_buffer, marker_seen
                text = decoder.decode(data)
                if marker_seen:
                    if text:
                        await output_callback(text)
                    return
                marker_buffer += text
                if "\n" not in marker_buffer:
                    return
                lines = marker_buffer.splitlines(keepends=True)
                marker_buffer = ""
                for line in lines:
                    match = re.fullmatch(r"__XQ_PID__(\d+)\r?\n?", line)
                    if match:
                        if self.active_channels.get(key) is active_record:
                            active_record["remote_pid"] = int(match.group(1))
                        marker_seen = True
                    elif line:
                        await output_callback(line)

            while not channel.exit_status_ready():
                if channel.recv_ready():
                    # 有数据就持续排空，只让出一次事件循环；固定节流会让大输出被 SSH 窗口反压到超时。
                    data = await asyncio.to_thread(channel.recv, 65536)
                    if data:
                        await emit_data(data)
                    await asyncio.sleep(0)
                else:
                    await asyncio.sleep(0.05)

                if self.active_channels.get(key) is not active_record:
                    return int(EXIT_CODE_INTERRUPTED)

            # recv_ready() 不能代表 EOF，命令结束后继续读取到空字节。
            while True:
                data = await asyncio.to_thread(channel.recv, 4096)
                if not data:
                    break
                await emit_data(data)

            remaining = decoder.decode(b"", final=True)
            if marker_buffer:
                remaining = marker_buffer + remaining
            if remaining:
                await output_callback(remaining)

            return int(channel.exit_status)

        except asyncio.CancelledError:
            # 已注册的通道交给外层取消处理发送 TERM/KILL；注册前则由 finally 回收。
            keep_registered = active_record is not None
            raise
        except Exception as exc:
            await output_callback(
                "\n❌ " + self._unexpected_error_message(exc, component="qingssh.execute_stream")
            )
            log.error(LogEvent("execute_stream", status="failed", payload=command, error=exc))
            return int(EXIT_CODE_ERROR)
        finally:
            if not keep_registered and self.active_channels.get(key) is active_record:
                self.active_channels.pop(key, None)
            if channel is not None and not keep_registered:
                await to_thread_owned(_close_resource, channel)

    async def execute_command(
        self, user_id: PeerId | None, group_id: PeerId | None, name: str, command: str
    ) -> tuple[bool, str]:
        """以默认超时执行命令；输出超过 ``MAX_OUTPUT_LENGTH`` 个字符时截断并附提示。"""
        if not self.is_connected(user_id, group_id, name):
            return False, "❌ 未连接到服务器"

        collector = _BoundedOutputCollector(MAX_OUTPUT_LENGTH)

        try:
            exit_code = await self.execute_command_stream(
                user_id, group_id, name, command, collector
            )

            if exit_code == EXIT_CODE_TIMEOUT:
                return False, f"❌ 命令执行超时 ({COMMAND_TIMEOUT}s)"
            result = collector.text
            if collector.truncated:
                result += "\n\n... (输出被截断)"
            output = result.strip() or "(无输出)"
            if exit_code != 0:
                return False, output
            return True, output
        except Exception as exc:
            return False, self._unexpected_error_message(exc, component="qingssh.execute")

    def list_server_summaries(self) -> list[dict[str, Any]]:
        """返回不含认证材料的服务器摘要，供 agent 选择目标。"""

        summaries: list[dict[str, Any]] = []
        for name, config in sorted(self.servers.items()):
            summaries.append(
                {
                    "name"    : name,
                    "host"    : config["host"],
                    "port"    : config["port"],
                    "username": config["username"],
                    "via_jump": has_jump_host(config),
                }
            )
        return summaries

    def start_service_command(
        self, name: str, command: str, *, timeout: float
    ) -> asyncio.Task[dict[str, Any]]:
        """在后台启动一次性命令并交回 Task；插件串行执行通道不必等远端命令结束。"""

        task = asyncio.create_task(
            self.run_service_command(name, command, timeout=timeout),
            name=f"qingssh-agent-command:{name}",
        )
        self._service_tasks.add(task)
        task.add_done_callback(self._service_tasks.discard)
        return task

    async def run_service_command(
        self,
        name: str,
        command: str,
        *,
        timeout: float,
        max_output_chars: int = SERVICE_OUTPUT_CHARS,
    ) -> dict[str, Any]:
        """用独立的一次性连接执行命令，结束后立即断开，不占用任何用户会话。"""

        owner = f"agent-{uuid.uuid4().hex[:12]}"
        key   = self.build_connection_key(owner, None, name)
        self.service_connection_keys.add(key)
        collector = _BoundedOutputCollector(max_output_chars)

        try:
            connected, message = await self.connect(owner, None, name)
            if not connected:
                return {"ok": False, "exit_code": None, "output": message, "timed_out": False}
            exit_code = await self.execute_command_stream(
                owner, None, name, command, collector, timeout=timeout
            )
            return {
                "ok"       : exit_code == 0,
                "exit_code": exit_code,
                "output"   : collector.text,
                "truncated": collector.truncated,
                "timed_out": exit_code == EXIT_CODE_TIMEOUT,
            }
        finally:
            self.disconnect(owner, None, name)
            self.service_connection_keys.discard(key)

    # ──────────────────── SFTP 文件读取 ────────────────────

    @asynccontextmanager
    async def _sftp_session(self, client: Any) -> AsyncIterator[Any]:
        """打开带读写超时的 SFTP 会话；取消和失败路径都会等线程收尾并关闭会话。"""

        opened: list[Any] = []
        try:
            await to_thread_owned(lambda: opened.append(_open_sftp_bounded(client)))
            yield opened[0]
        finally:
            for sftp in opened:
                await to_thread_owned(_close_resource, sftp)

    async def download_file(
        self,
        user_id: PeerId | None,
        group_id: PeerId | None,
        name: str,
        remote_path: str,
        local_path: str,
        *,
        max_bytes: int = 10 * 1024 * 1024,
    ) -> tuple[bool, str]:
        """下载单个受大小限制的文件，成功后再原子替换目标路径。"""

        client = self._connected_client(self.build_connection_key(user_id, group_id, name))
        if client is None:
            return False, "❌ 未连接到服务器"

        target_path    = Path(local_path)
        temporary_path = target_path.with_name(f".{target_path.name}.{uuid.uuid4().hex}.part")
        try:
            async with self._sftp_session(client) as sftp:
                remote = await to_thread_owned(sftp.stat, remote_path)
                if (remote.st_size or 0) > max_bytes:
                    return False, f"❌ 文件超过 {max_bytes} 字节安全上限"
                await to_thread_owned(sftp.get, remote_path, str(temporary_path))
                if temporary_path.stat().st_size > max_bytes:
                    return False, f"❌ 文件超过 {max_bytes} 字节安全上限"
                os.replace(temporary_path, target_path)
                return True, f"✅ 文件已下载: {remote_path}"
        except FileNotFoundError:
            return False, f"❌ 远程文件不存在: {remote_path}"
        except PermissionError:
            return False, f"❌ 权限不足，无法访问: {remote_path}"
        except Exception as exc:
            log.error(
                LogEvent(
                    "download",
                    status  = "failed",
                    payload = "\0".join((remote_path, local_path)),
                    error   = exc,
                )
            )
            return False, self._unexpected_error_message(exc, component="qingssh.download")
        finally:
            with suppress(OSError):
                temporary_path.unlink(missing_ok=True)

    async def list_files(
        self,
        user_id: PeerId | None,
        group_id: PeerId | None,
        name: str,
        remote_dir: str,
        pattern: str,
    ) -> list[str]:
        """按文件名顺序列出远端目录中全部区分大小写的匹配；没有连接或读不了时为空。"""

        client = self._connected_client(self.build_connection_key(user_id, group_id, name))
        if client is None:
            return []

        try:
            async with self._sftp_session(client) as sftp:
                all_files = await to_thread_owned(sftp.listdir, remote_dir)
                # 返回全部匹配，分页由上层控制；在这里截断会让 showimg 的后续页不可达。
                return sorted(
                    filename for filename in all_files if fnmatch.fnmatchcase(filename, pattern)
                )
        except Exception as exc:
            log.warning(
                LogEvent(
                    "list_files",
                    status  = "failed",
                    payload = "\0".join((remote_dir, pattern)),
                    error   = exc,
                )
            )
            return []

    # ──────────────────── 生命周期关闭 ────────────────────

    def close_all(self) -> None:
        """关闭全部连接和命令通道，供卸载或重启流程调用。"""

        log.info(LogEvent("connections.close_all", count=len(self.connections)))

        for key in set(self.connections) | set(self.active_channels):
            self.disconnect_key(key, send_interrupt=False)

    async def shutdown(self) -> None:
        pending = tuple(self._service_tasks)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        await asyncio.to_thread(self.close_all)


async def get_manager(context: Any) -> SSHManager:
    """获取上下文共享的管理器，并在并发初始化前先发布唯一实例。"""

    # ContextVar 跟随当前事件循环任务：长命令的公开错误回复、密钥读写和配置快照始终用
    # 发起它的请求上下文，其他请求复用同一管理器时不会覆盖。
    _CURRENT_REQUEST_CONTEXT.set(context)

    manager: SSHManager | None = context.state.get("ssh_manager")
    if manager is None:
        manager = context.state["ssh_manager"] = SSHManager(Path(context.data_dir), context=context)
    await manager.initialize()
    return manager
