"""一次性清掉 xiaoqing_chat 停用功能留下的旧文件（所有会话）。

默认只列出会删的文件和大小，不读内容、不改任何东西；文件名里有 QQ 号和群号，输出不要公开。
加 ``--apply`` 才删除。删除前要先停掉 Bot；删了不能恢复，还没导入统一记忆的旧资料也会丢失。

用法::

    python scripts/clean_legacy_chat_data.py --data-dir <xiaoqing_chat 数据目录的绝对路径>
        [--life-data-dir <xiaoqing_life 数据目录的绝对路径>] [--apply]

1. 删掉旧人物资料、话题摘要、回想记录、规划和回复日志、事实抽取水位、未完话头和自我陈述，连同备份
   和写入中断留下的临时文件。每个会话的代际标记 ``person_profiles/<会话>/.generation`` 留着。
2. 去掉 ``memory_outbox.json`` 里的旧数据导入标记 ``migrated``，主文件和备份写成同一份。
3. 给了 ``--life-data-dir`` 时，列出里面的 ``state.json.corrupt``：它是读不出的整份旧状态，可能含几个
   会话的 QQ 号和群号。这里只列出，不删除。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
# 直接运行脚本时 Python 只把 scripts/ 放进 sys.path，导入不到同级的 core。
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.atomic_store import AtomicJsonStore  # noqa: E402

# 整个目录都是停用功能的旧文件
LEGACY_DIRS = (
    "hippo_memorizer",
    "thinking_back",
    "plan_reply_log",
    "fact_extraction",
    "life/open_loops",
)


def plugin_data_dir(value: str, name: str) -> Path:
    """命令行给的插件数据目录：必须是已存在的绝对路径，目录名是 ``name``。"""

    path = Path(value)
    if not path.is_absolute() or path.name != name or not path.is_dir():
        raise argparse.ArgumentTypeError(f"要给 {name} 数据目录的绝对路径，不能是 {value}")
    return path.resolve()


def legacy_files(data_dir: Path) -> list[Path]:
    """要删的旧文件；有文件经链接指到数据目录外面时抛出 ``ValueError``。"""

    files = [
        path
        for path in (data_dir / "person_profiles").rglob("*")
        if path.is_file() and path.name != ".generation"
    ]
    for name in LEGACY_DIRS:
        files += [path for path in (data_dir / name).rglob("*") if path.is_file()]
    # 主文件、备份和写入中断留下的临时文件
    files += (data_dir / "life").glob("*self_timeline.json*")
    for path in files:
        if not path.resolve().is_relative_to(data_dir):
            raise ValueError(f"文件在数据目录外面: {path}")
    return sorted(files)


def clear_import_marks(outbox: AtomicJsonStore) -> None:
    """去掉导入标记，主文件和备份写成同一份；两份都读不出时抛出 ``ValueError``。"""

    data = outbox.read_shared({})
    data.pop("migrated", None)
    outbox.write_with_backup(data)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="清掉 xiaoqing_chat 停用功能留下的旧文件")
    parser.add_argument(
        "--data-dir", required=True, type=lambda value: plugin_data_dir(value, "xiaoqing_chat")
    )
    parser.add_argument(
        "--life-data-dir", type=lambda value: plugin_data_dir(value, "xiaoqing_life")
    )
    parser.add_argument("--apply", action="store_true", help="真的删除；先停掉 Bot")
    args = parser.parse_args(argv)

    files      = legacy_files(args.data_dir)
    outbox     = AtomicJsonStore(args.data_dir / "memory_outbox.json")
    has_outbox = outbox.path.exists() or outbox.backup_path.exists()
    for path in files:
        print(f"{path.stat().st_size:>10}  {path.relative_to(args.data_dir).as_posix()}")
    print(f"旧文件共 {len(files)} 个")
    if has_outbox:
        print("memory_outbox.json：去掉 migrated（如果有），主文件和备份写成同一份")
    if args.life_data_dir is not None:
        corrupt = args.life_data_dir / "state.json.corrupt"
        if corrupt.is_file():
            print(f"只列出、不删除：{corrupt}（{corrupt.stat().st_size} 字节）")

    if not args.apply:
        print("没有改动任何文件；停掉 Bot 后加 --apply 才会删除")
        return 0
    # 读不出时在这里抛出，旧文件还一个没删
    if has_outbox:
        clear_import_marks(outbox)
    for path in files:
        path.unlink()
    print("已删除")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
