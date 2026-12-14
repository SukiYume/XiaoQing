"""Widget 只读令牌的签发与核对。"""

from __future__ import annotations

import os
import secrets
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import jwt

from core.sdk.plugin_base import atomic_write_text

from ..config import PendoConfig

if TYPE_CHECKING:
    from ..services.db import Database

_ALGORITHM       : Final = "HS256"
_TOKEN_ISSUER    : Final = "pendo-web"
_TOKEN_TYPE      : Final = "pendo-web"
_WIDGET_KIND     : Final = "widget"
_WIDGET_SCOPE    : Final = "widget:read"
_MIN_SECRET_BYTES: Final = 32
_SECRET_LOCK             = threading.Lock()


class AuthError(Exception):
    """可安全返回给认证调用方的失败。"""

    def __init__(self, message: str) -> None:
        """保存可展示消息，同时初始化标准异常文本。"""
        self.message = message
        super().__init__(message)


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
