"""Pendo 处理器与数据库测试的共享导入和辅助：临时数据库、会话上下文、处理器替身、批量日程数据。"""

from core.session import SessionManager
from plugins.pendo.services.db import Database


class PendoSessionTestContext:
    plugin_name      = "pendo"
    current_user_id  = 1001
    current_group_id = None

    def __init__(self, manager: SessionManager, services: dict[str, object]) -> None:
        self.session_manager   = manager
        self.state             = {"pendo_runtime": {"services": services}}
        self.get_session_calls = 0

    async def get_session(self):
        self.get_session_calls += 1
        raise AssertionError("handle_session must use the transaction Session argument")

    async def create_session(self, initial_data=None, timeout=300.0):
        return await self.session_manager.create(
            self.current_user_id,
            self.current_group_id,
            self.plugin_name,
            initial_data,
            timeout,
        )

    async def end_session(self):
        return await self.session_manager.delete(self.current_user_id, self.current_group_id)


class _SessionEventHandler:
    async def create_event(self, user_id, parsed_data, allow_conflict=False):
        return {
            "status" : "need_confirm",
            "message": "需要确认冲突",
            "data"   : dict(parsed_data),
        }


class _SessionAiParser:
    async def parse_event_with_ai(self, text, user_id, *, partial=False):
        _ = (text, user_id)
        assert partial is True
        return {"start_time": "2030-01-01T10:00:00"}


def pendo_session_services() -> dict[str, object]:
    return {
        "event_handler": _SessionEventHandler(),
        "ai_parser"    : _SessionAiParser(),
    }


def seed_event_batch_fixture(db: Database, owner_id: str = "u-event-batch") -> list[str]:
    collection_specs = (
        ("aaaabbbb", "项目甲"),
        ("ccccdddd", "项目乙"),
    )
    event_ids: list[str] = []
    for collection_index, (collection_id, title) in enumerate(collection_specs, 1):
        db.create_event_collection(
            {
                "id"        : collection_id,
                "owner_id"  : owner_id,
                "kind"      : "multi_node",
                "title"     : title,
                "category"  : "工作",
                "start_time": f"2030-01-0{collection_index}T10:00:00",
                "end_time"  : f"2030-01-0{collection_index}T12:00:00",
            }
        )
        for event_index in range(1, 4):
            event_id    = f"{collection_id}_m{event_index:02d}"
            remind_time = f"2030-01-0{collection_index}T0{event_index}:00:00"
            db.insert_item(
                {
                    "id"                   : event_id,
                    "owner_id"             : owner_id,
                    "type"                 : "event",
                    "title"                : f"节点 {collection_index}-{event_index}",
                    "category"             : "工作",
                    "start_time"           : f"2030-01-0{collection_index}T1{event_index}:00:00",
                    "remind_times"         : [remind_time],
                    "event_role"           : "multi_node_child",
                    "event_collection_id"  : collection_id,
                    "event_collection_kind": "multi_node",
                    "event_index"          : event_index,
                }
            )
            stored_remind_time = db.get_item(event_id, owner_id).remind_times[0]
            db.confirm_reminder(
                event_id,
                user_action  = "preconfirmed",
                owner_id     = owner_id,
                remind_time  = stored_remind_time,
                allow_future = True,
            )
            event_ids.append(event_id)
    return event_ids
