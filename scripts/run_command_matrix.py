"""在独立临时运行目录用私聊、群聊消息验证只读命令的实际路由与答复。

运行：python scripts/run_command_matrix.py
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

PROJECT_ROOT = Path(__file__).resolve().parents[1]
# 直接运行脚本时 Python 只把 scripts/ 放进 sys.path，导入不到同级的 core。
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.app import XiaoQingApp  # noqa: E402
from core.sdk.interfaces import DeliveryTarget  # noqa: E402
from core.sdk.types import CanonicalAction, CanonicalEvent, CanonicalSegment  # noqa: E402

TEST_USER  = 701001
TEST_GROUP = 701002
TEST_BOT   = 701003


@dataclass(frozen=True)
class Case:
    scope  : str
    command: str
    reply  : str


CASES = (
    Case("private", "/echo smoke-private", "smoke-private"),
    Case("group", "/回显 smoke-group", "smoke-group"),
    Case("private", "/hello", f"你好，{TEST_USER}！👋"),
)


def _prepare(root: Path) -> None:
    config = root / "config"
    config.mkdir()
    settings = {
        "channels": {
            "qq": {
                "type"                 : "onebot",
                "enable_ws_client"     : False,
                "enable_inbound_server": False,
                "default_group_ids"    : [],
            }
        },
        "bot_name"        : "小青",
        "command_prefixes": ["/"],
        "logging"         : {"console": False, "file": False},
    }
    (config / "config.json").write_text(json.dumps(settings), encoding="utf-8")
    (config / "secrets.json").write_text('{"admin_user_ids":[]}', encoding="utf-8")
    plugin = root / "plugins" / "echo"
    plugin.mkdir(parents=True)
    for name in ("__init__.py", "main.py", "plugin.json"):
        shutil.copyfile(PROJECT_ROOT / "plugins" / "echo" / name, plugin / name)


def _event(case: Case, message_id: int) -> CanonicalEvent:
    return CanonicalEvent(
        channel_id = "qq",
        platform   = "test",
        chat_type  = case.scope,
        self_id    = TEST_BOT,
        user_id    = TEST_USER,
        group_id   = TEST_GROUP if case.scope == "group" else None,
        message_id = message_id,
        segments=[CanonicalSegment(type="text", data={"text": case.command})],
    )


def check_reply(case: Case, actions: list[CanonicalAction]) -> None:
    """答复要恰好一条，发给原会话，正文和预期一致。"""

    expected = (
        DeliveryTarget("group", TEST_GROUP, "qq")
        if case.scope == "group"
        else DeliveryTarget("private", TEST_USER, "qq")
    )
    if (
        len(actions) != 1
        or actions[0].kind != "send_message"
        or actions[0].target != expected
        or [segment.model_dump() for segment in actions[0].segments]
        != [{"type": "text", "data": {"text": case.reply}}]
    ):
        raise ValueError(f"{case.scope} {case.command.split()[0]} 的答复数量、目标或正文不符")


async def smoke() -> None:
    with TemporaryDirectory(prefix="xiaoqing_command_smoke_") as temporary:
        root = Path(temporary)
        _prepare(root)
        app = XiaoQingApp(root)
        await app.start()
        try:
            for message_id, case in enumerate(CASES, start=1):
                actions = await app.channel_manager.receive(_event(case, message_id), inline=True)
                check_reply(case, actions)
                for action in actions:
                    if receipt := action.receipt:
                        await receipt.record(True)
                print(f"PASS {case.scope} {case.command.split()[0]}")
        finally:
            await app.stop()
        if app.shutdown_errors:
            raise RuntimeError("冒烟应用关闭时出错")


def main() -> int:
    argparse.ArgumentParser(description=__doc__).parse_args()
    try:
        asyncio.run(smoke())
    except Exception as exc:
        print(f"FAIL {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
