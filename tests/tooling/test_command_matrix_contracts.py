"""只读命令冒烟的真实入口、结果校验和错误退出。"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from scripts import run_command_matrix as matrix


def test_cli_exercises_shipped_handlers_in_an_isolated_runtime(tmp_path):
    result = subprocess.run(
        [sys.executable, "-X", "utf8", str(matrix.ROOT / "scripts" / "run_command_matrix.py")],
        cwd            = tmp_path,
        env            = {**os.environ, "TEMP": str(tmp_path), "TMP": str(tmp_path)},
        capture_output = True,
        encoding       = "utf-8",
        timeout        = 30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "PASS private /echo",
        "PASS group /回显",
        "PASS private /hello",
    ]
    assert not list(tmp_path.glob("xiaoqing_command_smoke_*"))


@pytest.mark.parametrize(
    "failure", ["missing", "extra", "wrong_action", "wrong_group", "wrong_text"]
)
def test_unsuccessful_replies_exit_nonzero(monkeypatch, capsys, failure):
    case   = matrix.CASES[1]
    action = {
        "action": "send_group_msg",
        "params": {
            "group_id": matrix.TEST_GROUP,
            "message" : [{"type": "text", "data": {"text": case.reply}}],
        },
    }
    actions = [action]
    if failure == "missing":
        actions.clear()
    elif failure == "extra":
        actions.append(action)
    elif failure == "wrong_action":
        action["action"] = "send_private_msg"
    elif failure == "wrong_group":
        action["params"]["group_id"] = matrix.TEST_GROUP + 1
    else:
        action["params"]["message"][0]["data"]["text"] = "命令执行失败"

    async def smoke():
        matrix._check(case, actions)

    monkeypatch.setattr(matrix, "smoke", smoke)
    assert matrix.main([]) == 1
    assert "FAIL" in capsys.readouterr().err


def test_cli_rejects_arbitrary_endpoint_before_startup():
    with pytest.raises(SystemExit) as exc:
        matrix.main(["--endpoint", "https://example.invalid"])
    assert exc.value.code == 2
