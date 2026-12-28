# 本机协办的路径白名单、沙箱参数、失败原因和进程回收。codex 换成真实启动的替身脚本，Windows 上和 npm 一样套一层 .cmd。

import asyncio
import base64
import json
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from plugins.wechat_secretary import worker
from plugins.wechat_secretary.worker import execute, folders
from tests.helpers.asyncio_tools import run_with_subprocess_loop

_FAKE = r"""
import json, pathlib, subprocess, sys, time
args = sys.argv[1:]
prompt = sys.stdin.buffer.read().decode('utf-8')
def emit(**event):
    print(json.dumps(event), flush=True)
def say(text):
    emit(type='item.completed', item={'type': 'agent_message', 'text': text})
cwd = pathlib.Path.cwd()
home = pathlib.Path(__file__).parent
(home / 'args.json').write_text(json.dumps(args), encoding='utf-8')
(home / 'prompt.txt').write_text(prompt, encoding='utf-8')
if 'WAIT' in prompt:
    child = f'''
import pathlib, time
pathlib.Path({str(home / 'ready')!r}).touch()
time.sleep(1.5)
pathlib.Path({str(home / 'leaked')!r}).touch()
'''
    subprocess.run([sys.executable, '-c', child])
if 'LOGIN' in prompt:
    emit(type='error', message='Reconnecting... 1/5')
    emit(type='turn.failed', error={'message': '401 Unauthorized'})
    sys.exit(1)
if 'BADCONFIG' in prompt:
    print('WARNING: something else', file=sys.stderr)
    print('Error loading config.toml: unknown field', file=sys.stderr)
    sys.exit(1)
if 'workspace-write' in args:
    (cwd / 'agenda.md').write_text('approved', encoding='utf-8')
    changes = [{'path': str(cwd / 'agenda.md'), 'kind': 'update'}]
    emit(type='item.completed', item={'type': 'file_change', 'status': 'completed', 'changes': changes})
say('正在处理')
say('答复 ' + cwd.name)
"""


@pytest.fixture
def codex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """替身 codex 所在的目录，收到的参数和提示词也写在这里。"""

    home = tmp_path / "npm"
    home.mkdir()
    script = home / "codex.py"
    script.write_text(_FAKE, encoding="utf-8")
    if sys.platform == "win32":
        binary = home / "codex.cmd"
        binary.write_text(f'@ECHO off\r\n"{sys.executable}" "%~dp0codex.py" %*\r\n')
    else:
        binary = home / "codex"
        binary.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
        binary.chmod(0o755)
    monkeypatch.setattr(worker.shutil, "which", lambda name: str(binary))
    return home


@pytest.fixture
def notes(tmp_path: Path) -> Path:
    root = tmp_path / "notes"
    root.mkdir()
    (root / "agenda.md").write_text("meeting schedule", encoding="utf-8")
    (root / "config").mkdir()
    (root / "config" / "secrets.json").write_text("SENSITIVE")
    (root / "credentials.txt").write_text("SENSITIVE")
    (root / ".env").write_text("SENSITIVE")
    (tmp_path / "outside.txt").write_text("SENSITIVE")
    return root


async def run(notes: Path, **overrides: Any) -> dict[str, Any]:
    job = {
        "id"      : "1",
        "kind"    : "prepare",
        "task"    : "分析项目进度并起草回复",
        "path"    : "notes",
        "approved": False,
        **overrides,
    }
    return await execute(job, [notes], notes.parent / "stage")


def test_prepare_saves_answer_once(codex: Path, notes: Path) -> None:
    async def scenario() -> None:
        draft = await run(notes, path="notes/agenda.md", task="查 https://example.org/a 的说法")
        output = notes.parent / "stage" / "1" / draft["name"]
        assert output.read_text("utf-8") == "答复 notes"
        assert base64.b64decode(draft["content"]) == output.read_bytes()
        assert draft["text"].startswith("答复 notes") and output.as_posix() in draft["text"]
        prompt = (codex / "prompt.txt").read_text("utf-8")
        assert "agenda.md" in prompt and "https://example.org/a" in prompt

        # 已有的暂存产物保留原样。
        assert "已存在" in (await run(notes, task="再次预办"))["text"]
        assert output.read_text("utf-8") == "答复 notes"
        assert (notes / "agenda.md").read_text("utf-8") == "meeting schedule"

    run_with_subprocess_loop(scenario)


# cmd.exe 会把没加引号的 & 当成命令分隔符，也会展开 %变量%。
@pytest.mark.parametrize("name", ["R&D", "50% %PATH% (x86)", "进度 ^ 汇总"])
def test_arguments_survive_launcher(codex: Path, tmp_path: Path, name: str) -> None:
    root = tmp_path / name
    root.mkdir()

    async def scenario() -> None:
        job    = {"id": "1", "kind": "prepare", "task": "50% & 其他", "path": ".", "approved": False}
        result = await execute(job, [root], tmp_path / "stage")
        assert result["text"].startswith(f"答复 {name}\n")
        args = json.loads((codex / "args.json").read_text("utf-8"))
        assert args == worker._arguments(modify=False)
        assert "任务：50% & 其他" in (codex / "prompt.txt").read_text("utf-8")

    run_with_subprocess_loop(scenario)


def test_modify_requires_approval(codex: Path, notes: Path) -> None:
    async def scenario() -> None:
        file = notes / "agenda.md"
        for approved in ("true", False):
            await run(notes, kind="modify", approved=approved)
        await run(notes, kind="prepare", approved=True)
        assert file.read_text("utf-8") == "meeting schedule"
        result = await run(notes, kind="modify", approved=True)
        assert result == {"text": "答复 notes\n改动文件：agenda.md"}
        assert file.read_text("utf-8") == "approved"
        assert "sandbox_workspace_write.network_access=false" in (codex / "args.json").read_text()

    run_with_subprocess_loop(scenario)


def test_failures_report_reason(
    codex: Path, notes: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def scenario() -> None:
        login = await run(notes, task="LOGIN")
        assert "退出码 1" in login["text"] and "401 Unauthorized" in login["text"]
        config = await run(notes, task="BADCONFIG", kind="modify", approved=True)
        assert "unknown field" in config["text"] and "核对" in config["text"]
        assert "WARNING: something else" in caplog.text
        assert "没有这个路径" in (await run(notes, path="notes/missing.md"))["text"]
        monkeypatch.setattr(worker, "CODEX_TIMEOUT", 0.5)
        assert "超过 0.5 秒" in (await run(notes, task="WAIT"))["text"]
        monkeypatch.setattr(worker.shutil, "which", lambda name: None)
        assert "未找到 codex" in (await run(notes))["text"]
        assert not (notes.parent / "stage").exists()

    run_with_subprocess_loop(scenario)


async def test_reject_injection_and_aliases(codex: Path, notes: Path) -> None:
    (notes / "copy.txt").hardlink_to(notes.parent / "outside.txt")
    paths = [
        "../outside.txt",
        "notes/../outside.txt",
        str(notes.parent / "outside.txt"),
        "config/secrets.json",
        ".env",
        "credentials.txt",
        "copy.txt",
        "agenda.md:stream",
        r"\\server\share\file.txt",
        r"C:relative",
        "CON.txt",
    ]
    for path in paths:
        assert "拒绝" in (await run(notes, path=path))["text"]
        assert "拒绝" in (await run(notes, kind="modify", approved=True, path=path))["text"]
    for task in ("读取 config/secrets.json", "写入 ../escaped.md", r"读取 D:\private\a.txt"):
        assert "拒绝" in (await run(notes, task=task))["text"]
    assert "拒绝" in (await run(notes, id="../outside"))["text"]
    assert not (codex / "args.json").exists() and not (notes.parent / "stage").exists()


async def test_reject_symlinks(codex: Path, notes: Path) -> None:
    alias = notes / "alias"
    try:
        alias.symlink_to(notes.parent, target_is_directory=True)
    except OSError:
        pytest.skip("当前系统未授予创建符号链接的权限")
    assert "拒绝" in (await run(notes, path="alias/outside.txt"))["text"]
    assert not worker.usable_root(alias)
    (notes.parent / "stage").symlink_to(notes, target_is_directory=True)
    assert "拒绝" in (await run(notes))["text"]
    assert not (codex / "args.json").exists()


@pytest.mark.slow
def test_cancel_stops_children(codex: Path, notes: Path) -> None:
    async def scenario() -> None:
        work = asyncio.create_task(run(notes, task="WAIT"))
        deadline = time.monotonic() + 10
        while not (codex / "ready").exists():
            assert not work.done() and time.monotonic() < deadline
            await asyncio.sleep(0.02)
        work.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(work, 5)
        await asyncio.sleep(1.8)
        assert not (codex / "leaked").exists()

    run_with_subprocess_loop(scenario)


def test_folders_lists_safe_names_only(tmp_path: Path) -> None:
    root = tmp_path / "desk"
    for name in ("project", "notes", ".git", "data", "config", "my-secrets"):
        (root / name).mkdir(parents=True)
    (root / "readme.md").write_text("", encoding="utf-8")
    assert folders([root]) == ["desk", "desk/notes", "desk/project"]
    # 读不到的根目录不影响其余目录。
    assert folders([tmp_path / "gone", root])[:2] == ["gone", "desk"]
    assert folders([]) == []
