"""只读命令冒烟的真实入口和答复校验。"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from scripts import run_command_matrix as matrix
from tests.helpers import REPOSITORY_ROOT
from tests.helpers.assertions import message_action


def test_cli_exercises_shipped_handlers_in_an_isolated_runtime(tmp_path):
    result = subprocess.run(
        [sys.executable, "-X", "utf8", str(REPOSITORY_ROOT / "scripts" / "run_command_matrix.py")],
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
def test_unsuccessful_replies_are_rejected(failure):
    case = matrix.CASES[1]
    action = message_action(case.reply, group_id=matrix.TEST_GROUP)
    actions = [action]
    if failure == "missing":
        actions.clear()
    elif failure == "extra":
        actions.append(action)
    elif failure == "wrong_action":
        actions[0] = message_action(case.reply, user_id=matrix.TEST_USER)
    elif failure == "wrong_group":
        actions[0] = message_action(case.reply, group_id=matrix.TEST_GROUP + 1)
    else:
        action.segments[0].data["text"] = "命令执行失败"

    with pytest.raises(ValueError):
        matrix.check_reply(case, actions)
