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
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))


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
        "bot_name"             : "小青",
        "command_prefixes"     : ["/"],
        "enable_ws_client"     : False,
        "enable_inbound_server": False,
        "onebot_http_base"     : "",
        "default_group_ids"    : [],
        "logging"              : {"console": False, "file": False},
    }
    (config / "config.json").write_text(json.dumps(settings), encoding="utf-8")
    (config / "secrets.json").write_text('{"admin_user_ids":[]}', encoding="utf-8")
    plugin = root / "plugins" / "echo"
    plugin.mkdir(parents=True)
    for name in ("__init__.py", "main.py", "plugin.json"):
        shutil.copyfile(ROOT / "plugins" / "echo" / name, plugin / name)


def _event(case: Case, message_id: int) -> dict[str, Any]:
    event = {
        "post_type"   : "message",
        "message_type": case.scope,
        "self_id"     : TEST_BOT,
        "user_id"     : TEST_USER,
        "message_id"  : message_id,
        "message"     : case.command,
        "sender"      : {"user_id": TEST_USER, "role": "member"},
    }
    if case.scope == "group":
        event["group_id"] = TEST_GROUP
    return event


def _check(case: Case, actions: list[dict[str, Any]]) -> None:
    target   = {"group_id": TEST_GROUP} if case.scope == "group" else {"user_id": TEST_USER}
    expected = {**target, "message": [{"type": "text", "data": {"text": case.reply}}]}
    if (
        len(actions) != 1
        or actions[0].get("action") != f"send_{case.scope}_msg"
        or actions[0].get("params") != expected
    ):
        raise ValueError(f"{case.scope} {case.command.split()[0]} 的答复数量、目标或正文不符")


async def smoke() -> None:
    from core.app import XiaoQingApp
    from core.delivery import receipt_from_action

    with TemporaryDirectory(prefix="xiaoqing_command_smoke_") as temporary:
        root = Path(temporary)
        _prepare(root)
        app = XiaoQingApp(root)
        await app.start()
        try:
            for message_id, case in enumerate(CASES, start=1):
                actions = await app._handle_inbound_event(_event(case, message_id))
                _check(case, actions)
                for action in actions:
                    if receipt := receipt_from_action(action):
                        await receipt.record(True)
                print(f"PASS {case.scope} {case.command.split()[0]}")
        finally:
            await app.stop()
        if app.shutdown_errors:
            raise RuntimeError("冒烟应用关闭时出错")


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    try:
        asyncio.run(smoke())
    except Exception as exc:
        print(f"FAIL {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
