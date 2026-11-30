"""一次性清理旧聊天资料的脚本：默认不改文件，``--apply`` 只删旧文件，代际标记和在用的文件留着。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.atomic_store import AtomicJsonStore
from scripts import clean_legacy_chat_data as cleaner

KEPT = (
    "person_profiles/u1001/.generation",
    "person_profiles/g2001/.generation",
    "life/proactive_state.json",
    "u1001.json",
)
REMOVED = (
    "person_profiles/u1001/1001.json",
    "person_profiles/u1001/1001.json.bak",
    "person_profiles/g2001/.1001.json.abcd",
    "hippo_memorizer/u1001.json",
    "thinking_back/g2001.jsonl",
    "plan_reply_log/u1001.jsonl",
    "fact_extraction/0a1b.json",
    "life/open_loops/g2001.json.bak",
    "life/self_timeline.json",
    "life/self_timeline.json.bak",
)


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def _fill(root: Path) -> tuple[Path, Path]:
    chat, life = root / "xiaoqing_chat", root / "xiaoqing_life"
    for name in (*KEPT, *REMOVED):
        path = chat / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("旧资料", encoding="utf-8")
    AtomicJsonStore(chat / "memory_outbox.json").write_with_backup(
        {"version": 1, "chats": {"u1001": {}}, "migrated": {"u1001": {}, "g2001": {}}}
    )
    life.mkdir()
    (life / "state.json.corrupt").write_text("旧状态", encoding="utf-8")
    return chat, life


def test_lists_by_default_and_deletes_only_legacy_files_with_apply(tmp_path, capsys) -> None:
    chat, life = _fill(tmp_path)
    before = _snapshot(tmp_path)
    args   = ["--data-dir", str(chat), "--life-data-dir", str(life)]

    assert cleaner.main(args) == 0
    listed = capsys.readouterr().out
    assert _snapshot(tmp_path) == before
    assert all(name in listed for name in (*REMOVED, "state.json.corrupt"))
    assert not any(name in listed for name in (*KEPT[:3], "旧资料", "旧状态"))

    for _ in range(2):
        assert cleaner.main([*args, "--apply"]) == 0
        after = _snapshot(chat)
        assert after.keys() == {*KEPT, "memory_outbox.json", "memory_outbox.json.bak"}
        assert json.loads(after["memory_outbox.json"]) == {"version": 1, "chats": {"u1001": {}}}
        assert after["memory_outbox.json"] == after["memory_outbox.json.bak"]
        assert all(after[name] == before[f"xiaoqing_chat/{name}"] for name in KEPT)
    assert (life / "state.json.corrupt").exists()


def test_deletes_nothing_when_the_outbox_is_unreadable(tmp_path) -> None:
    chat, _life = _fill(tmp_path)
    for name in ("memory_outbox.json", "memory_outbox.json.bak"):
        (chat / name).write_text("{broken", encoding="utf-8")
    before = _snapshot(tmp_path)
    with pytest.raises(ValueError):
        cleaner.main(["--data-dir", str(chat), "--apply"])
    assert _snapshot(tmp_path) == before


def test_requires_an_absolute_chat_data_directory(tmp_path, monkeypatch) -> None:
    chat, life = _fill(tmp_path)
    before = _snapshot(tmp_path)
    monkeypatch.chdir(tmp_path)
    for args in ([], *(["--data-dir", str(path)] for path in (chat.name, life, tmp_path))):
        with pytest.raises(SystemExit):
            cleaner.main([*args, "--apply"])
    assert _snapshot(tmp_path) == before
