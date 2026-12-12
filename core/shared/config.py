# 部署配置与通道共用的地址校验、凭据检查和快照读取。
import copy
import hmac
import ipaddress
import re
from collections.abc import Mapping
from enum import Enum
from pathlib import Path
from typing import Any, Literal
from urllib.parse import SplitResult, urlsplit


def default_root() -> Path:
    """源码运行以仓库为根，安装后使用启动目录。"""
    root = Path(__file__).resolve().parents[2]
    return root if (root / "pyproject.toml").is_file() else Path.cwd()


class ConfigSourceStatus(str, Enum):
    VALID        = "valid"
    MISSING      = "missing"
    INVALID      = "invalid"
    UNAVAILABLE  = "unavailable"
    INCONSISTENT = "inconsistent"


InboundTransport = Literal["http", "ws"]


def verify_bearer_token(auth_header: str, expected_token: str | None) -> bool:
    if not expected_token:
        return False
    return hmac.compare_digest(auth_header.encode(), f"Bearer {expected_token}".encode())


def is_loopback_host(host: str) -> bool:
    normalized = host.rstrip(".").lower()
    if normalized == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def parse_inbound_listener(value: object, transport: InboundTransport) -> SplitResult | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        parts = urlsplit(raw)
        port  = parts.port
    except ValueError as exc:
        raise ValueError(f"invalid inbound {transport.upper()} listener URL") from exc

    secure_scheme = "https" if transport == "http" else "wss"
    if parts.scheme.lower() == secure_scheme:
        raise ValueError(
            f"{secure_scheme}:// inbound listeners are not supported because XiaoQing "
            "does not terminate TLS; use a trusted TLS reverse proxy"
        )
    if parts.scheme.lower() != transport or not parts.hostname or port is None:
        raise ValueError(
            f"inbound {transport.upper()} listener must be an absolute "
            f"{transport}:// URL with an explicit port"
        )
    if parts.username is not None or parts.password is not None:
        raise ValueError("inbound listener URLs must not contain user information")
    if parts.query or parts.fragment:
        raise ValueError("inbound listener URLs must not contain a query or fragment")
    if transport == "http" and parts.path not in {"", "/"}:
        raise ValueError("inbound HTTP listener must not contain a path")
    return parts


def validate_inbound_listener(
    value: object, transport: InboundTransport, *, trusted_tls_proxy: bool
) -> SplitResult | None:
    """绑定非环回接口前须显式确认前置代理提供 TLS。"""

    parts = parse_inbound_listener(value, transport)
    if parts is None:
        return None
    host = parts.hostname or ""
    if not is_loopback_host(host) and trusted_tls_proxy is not True:
        raise ValueError(
            f"non-loopback inbound {transport.upper()} listener {host!r} is plaintext; "
            "bind to loopback or set the channel TLS proxy option only when a "
            "trusted TLS proxy protects the listener"
        )
    return parts


def materialize_snapshot_value(value: Any) -> Any:
    """返回与不可变快照分离的可变 JSON 数据副本。"""

    if isinstance(value, Mapping):
        return {key: materialize_snapshot_value(child) for key, child in value.items()}
    if isinstance(value, (tuple, list)):
        return [materialize_snapshot_value(child) for child in value]
    return copy.deepcopy(value)


def lookup_dotted(namespace: Any, path: str) -> Any:
    """按 ``a.b.c`` 逐级读取并返回脱离原结构的副本；路径不存在时返回 None。"""

    current = namespace
    for part in path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return None
        current = current[part]
    return materialize_snapshot_value(current)


def secret_path_parts(path: str) -> list[str]:
    """把点分隔的密钥路径拆成各段；每段只允许字母、数字、下划线和连字符，否则抛 ValueError。"""

    parts = str(path or "").split(".")
    if any(not re.fullmatch(r"[A-Za-z0-9_-]+", part) for part in parts):
        raise ValueError("invalid secret path")
    return parts
