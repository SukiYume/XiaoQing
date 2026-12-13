"""分发并推进 Pendo 的多轮命令会话。"""

from __future__ import annotations

from typing import Any, Final

from core.sdk.interfaces import PluginContextProtocol
from core.sdk.session import Session

from ..config import PendoConfig
from ..core.types import CommandMessage, PendoServices
from ..utils.error_handlers import error_result, info_result

_EVENT_INFO_FIELDS: Final = (
    "start_time",
    "end_time",
    "location",
    "title",
    "content",
    "category",
    "tags",
    "remind_times",
)


def _merge_event_info(base_data: dict[str, Any], parsed: dict[str, Any]) -> dict[str, Any]:
    """只用补充消息填充缺失字段。"""

    merged = dict(base_data)
    # 所有者由已校验的入口参数决定；解析来源也不是 EventItem 持久化字段。
    merged.pop("owner_id", None)
    merged.pop("parse_source", None)
    for field in _EVENT_INFO_FIELDS:
        if not merged.get(field) and parsed.get(field):
            merged[field] = parsed[field]

    merged["type"] = "event"
    return merged


async def handle_session_message(
    user_id: str,
    text: str,
    session: Session,
    services: PendoServices,
    context: PluginContextProtocol,
) -> CommandMessage:
    """按会话类型分发消息；未知类型的会话会被清除以便用户重试。"""

    session_type = session.get("type")

    # 用户身份来自已完成作用域校验的入口，不信任会话中的身份副本。
    if session_type == PendoConfig.SESSION_TYPE_DIARY_TEMPLATE:
        return await services["diary_handler"].handle_session_message(
            user_id, text, context, session
        )
    if session_type == PendoConfig.SESSION_TYPE_EVENT_CONFLICT:
        return await _handle_event_conflict(user_id, text, session, services, context)
    if session_type == PendoConfig.SESSION_TYPE_EVENT_INFO:
        return await _handle_event_info(user_id, text, session, services, context)
    if session_type == PendoConfig.SESSION_TYPE_TASK_ADD:
        return await services["task_handler"].handle_session_step(user_id, text, session, context)
    if session_type == PendoConfig.SESSION_TYPE_LEDGER_ADD:
        return await services["ledger_handler"].handle_session_step(user_id, text, session, context)

    await context.end_session()
    return error_result(f"未知的会话类型: {session_type}")


async def _handle_event_conflict(
    user_id: str,
    text: str,
    session: Session,
    services: PendoServices,
    context: PluginContextProtocol,
) -> CommandMessage:
    """处理冲突确认；肯定和否定回答都会结束当前会话。"""

    response = text.strip().lower()

    if response in PendoConfig.CONFIRM_POSITIVE:
        # 创建过程会补默认分类和提醒，复制后不污染仍在事务中的会话快照。
        event_data = dict(session.get("data"))
        result     = await services["event_handler"].create_event(
            user_id, event_data, allow_conflict=True
        )
        await context.end_session()
        return result

    if response in PendoConfig.CONFIRM_NEGATIVE:
        await context.end_session()
        return info_result("已取消创建日程")

    return info_result("请输入 yes/no 或 是/否")


async def _handle_event_info(
    user_id: str,
    text: str,
    session: Session,
    services: PendoServices,
    context: PluginContextProtocol,
) -> CommandMessage:
    """解析日程补充信息，并根据创建结果替换或结束会话。"""

    event_handler = services["event_handler"]
    ai_parser     = services["ai_parser"]

    # AIParser 自身已实现规则降级；局部模式不会把“明天九点”误填成标题或正文。
    parsed = await ai_parser.parse_event_with_ai(text, user_id, partial=True)
    merged = _merge_event_info(session.get("data"), parsed)

    result = await event_handler.create_event(user_id, merged)
    status = result["status"]
    if status == "need_confirm":
        await context.create_session(
            initial_data={
                "type": PendoConfig.SESSION_TYPE_EVENT_CONFLICT,
                "data": dict(result.get("data") or merged),
            },
            timeout=PendoConfig.SESSION_TIMEOUT_SECONDS,
        )
    elif status == "need_info":
        session.set("data", dict(result.get("data") or merged))
    else:
        await context.end_session()

    return result
