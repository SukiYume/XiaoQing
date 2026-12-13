"""Pendo Web 一次性登录、浏览器会话与 JWT 签名验证。"""

from __future__ import annotations

import hashlib
import os
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, cast

import jwt

from core.sdk.plugin_base import atomic_write_text

from ..config import PendoConfig

if TYPE_CHECKING:
    from ..services.db import Database

_ALGORITHM                : Final = "HS256"
_TOKEN_ISSUER             : Final = "pendo-web"
_TOKEN_TYPE               : Final = "pendo-web"
_WIDGET_KIND              : Final = "widget"
_WIDGET_SCOPE             : Final = "widget:read"
_MIN_SECRET_BYTES         : Final = 32
_LOGIN_CODE_DIGEST_DOMAIN : Final = b"pendo-login-code\0"
_WEB_SESSION_DIGEST_DOMAIN: Final = b"pendo-web-session\0"
_SECRET_LOCK                      = threading.Lock()


class AuthError(Exception):
    """可安全返回给认证调用方的失败。"""

    def __init__(self, message: str) -> None:
        """保存可展示消息，同时初始化标准异常文本。"""
        self.message = message
        super().__init__(message)


@dataclass(frozen=True)
class WebSession:
    """由服务端持久化、可撤销的浏览器会话。"""

    session_id: str
    device_id : str
    owner_id  : str
    csrf_token: str
    created_at: int
    expires_at: int
    demo      : bool = False


def _credential_digest(domain: bytes, credential: str) -> str:
    """持久化高熵凭据前按用途分域计算摘要，不保存原始值。"""

    return hashlib.sha256(domain + credential.encode("utf-8")).hexdigest()


def _signing_secret(db: Database) -> str:
    """取 JWT 签名密钥：环境变量 ``PENDO_WEB_TOKEN_SECRET`` 优先，否则用数据目录里的密钥文件。

    文件不存在时生成；生成过程串行化，避免两个线程各写一份。
    """

    if env_secret := os.getenv("PENDO_WEB_TOKEN_SECRET", "").strip():
        if len(env_secret.encode("utf-8")) < _MIN_SECRET_BYTES:
            raise RuntimeError(
                f"PENDO_WEB_TOKEN_SECRET must contain at least {_MIN_SECRET_BYTES} bytes"
            )
        return env_secret
    secret_file = Path(db.db_path).parent / "web_token_secret.txt"
    with _SECRET_LOCK:
        if secret_file.exists():
            return secret_file.read_text(encoding="utf-8").strip()
        secret = secrets.token_hex(32)
        atomic_write_text(secret_file, secret)
        return secret


def issue_login_code(
    owner_id: str,
    expires_seconds: int = PendoConfig.WEB_LOGIN_CODE_EXPIRE_SECONDS,
    *,
    db: Database,
) -> str:
    """签发可跨进程重启、绑定用户且只能消费一次的登录交换码。"""

    now  = int(time.time())
    code = secrets.token_urlsafe(32)
    db.register_login_code(
        _credential_digest(_LOGIN_CODE_DIGEST_DOMAIN, code),
        owner_id,
        issued_at  = now,
        expires_at = now + expires_seconds,
    )
    return code


def consume_login_code(code: str, *, db: Database) -> str:
    """原子消费登录码并返回其绑定用户。"""

    if not code.strip():
        raise AuthError("Missing login code")
    code_digest = _credential_digest(_LOGIN_CODE_DIGEST_DOMAIN, code.strip())
    owner_id = db.consume_login_code(code_digest, now=int(time.time()))
    if owner_id is None:
        raise AuthError("Login code is invalid, expired, or already used")
    return str(owner_id)


def create_web_session(
    owner_id: str,
    *,
    expires_seconds: int = PendoConfig.WEB_SESSION_EXPIRE_SECONDS,
    demo: bool           = False,
    db: Database,
) -> WebSession:
    """创建含 CSRF 令牌、可跨重启并可撤销的浏览器会话。"""

    now     = int(time.time())
    session = WebSession(
        session_id = secrets.token_urlsafe(32),
        device_id  = secrets.token_urlsafe(12),
        owner_id   = owner_id,
        csrf_token = secrets.token_urlsafe(32),
        created_at = now,
        expires_at = now + expires_seconds,
        demo       = demo,
    )
    db.register_web_session(
        _credential_digest(_WEB_SESSION_DIGEST_DOMAIN, session.session_id),
        session.device_id,
        session.owner_id,
        session.csrf_token,
        created_at = session.created_at,
        expires_at = session.expires_at,
        demo       = session.demo,
    )
    return session


def get_web_session(session_id: str | None, *, db: Database) -> WebSession:
    """读取未过期会话；缺失、撤销或过期均按认证失败处理。"""

    if not session_id:
        raise AuthError("Missing web session")
    session_digest = _credential_digest(_WEB_SESSION_DIGEST_DOMAIN, session_id)
    row = db.get_web_session_record(session_digest, now=int(time.time()))
    if row is None:
        raise AuthError("Web session is invalid or expired")
    return WebSession(
        session_id = session_id,
        device_id  = str(row["device_id"]),
        owner_id   = str(row["owner_id"]),
        csrf_token = str(row["csrf_token"]),
        created_at = cast(int, row["created_at"]),
        expires_at = cast(int, row["expires_at"]),
        demo       = bool(row["demo"]),
    )


def revoke_web_session(session_id: str, *, db: Database) -> None:
    """幂等撤销指定浏览器会话。"""

    session_digest = _credential_digest(_WEB_SESSION_DIGEST_DOMAIN, session_id)
    db.revoke_web_session(session_digest)


def generate_widget_token(
    owner_id: str,
    expires_seconds: int = PendoConfig.WEB_WIDGET_TOKEN_EXPIRE_SECONDS,
    *,
    db: Database,
) -> str:
    """签发只读 Widget JWT，并登记它的 jti 以便吊销。"""

    now      = int(time.time())
    token_id = secrets.token_urlsafe(24)
    payload  = {
        "owner_id": owner_id,
        "sub"     : owner_id,
        "typ"     : _TOKEN_TYPE,
        "iss"     : _TOKEN_ISSUER,
        "exp"     : now + expires_seconds,
        "iat"     : now,
        "kind"    : _WIDGET_KIND,
        "scope"   : _WIDGET_SCOPE,
        "jti"     : token_id,
    }
    token: str = jwt.encode(payload, _signing_secret(db), algorithm=_ALGORITHM)
    db.register_widget_token(token_id, owner_id, issued_at=now, expires_at=now + expires_seconds)
    return token


def verify_widget_token(token: str, *, db: Database) -> str:
    """验证 Widget JWT 的签名、期限和登记状态，返回令牌所属用户。"""

    try:
        payload: dict[str, Any] = jwt.decode(
            token,
            _signing_secret(db),
            algorithms = [_ALGORITHM],
            issuer     = _TOKEN_ISSUER,
            options    = {"require": ["exp", "iat", "iss", "owner_id", "jti"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise AuthError("Token has expired") from exc
    except jwt.InvalidTokenError as exc:
        raise AuthError("Invalid token") from exc
    owner_id = str(payload["owner_id"])
    if not db.is_widget_token_active(payload["jti"], owner_id, now=int(time.time())):
        raise AuthError("Widget token has been revoked")
    return owner_id
