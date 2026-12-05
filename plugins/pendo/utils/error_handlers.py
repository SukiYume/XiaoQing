"""Pendo 业务消息与字段校验提示。"""

from typing import Any

from pydantic import ValidationError


def validation_details(exc: ValidationError) -> str:
    """把结构化输入的校验错误压成一行“字段: 原因”。"""
    return "；".join(
        f"{'.'.join(map(str, error['loc']))}: {error['msg']}"
        for error in exc.errors(include_input=False, include_url=False)
    )


def success_result(message: str, **extra: Any) -> dict[str, Any]:
    """构造成功响应。"""
    return {"status": "success", "message": message, **extra}


def error_result(message: str, **extra: Any) -> dict[str, Any]:
    """构造失败响应。"""
    return {"status": "error", "message": message, **extra}


def info_result(message: str, **extra: Any) -> dict[str, Any]:
    """构造不改变数据的提示响应。"""
    return {"status": "info", "message": message, **extra}
