"""发布包完整：插件资源与源码子包都写进了打包声明。"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path, PurePosixPath

from tests.helpers import REPOSITORY_ROOT, declared_files, packaging_config

ROOT             = REPOSITORY_ROOT
_SOURCE_SUFFIXES = {".py", ".pyi"}


def _is_plugin_document(path: Path) -> bool:
    """插件根目录包含使用说明和 Agent 运行时提示。"""

    return path.suffix.lower() == ".md" and len(path.parts) == 3 and path.name != "agent.md"


def _package_files() -> list[str]:
    """从工作树索引及标准忽略规则读取待打包文件。"""

    env = os.environ.copy()
    env.pop("GIT_INDEX_FILE", None)
    result = subprocess.run(
        [
            "git",
            "ls-files",
            "--cached",
            "--others",
            "--exclude-standard",
            "-z",
            "--",
            "core",
            "plugins",
        ],
        cwd            = ROOT,
        env            = env,
        check          = True,
        capture_output = True,
        encoding       = "utf-8",
    )
    return [path for path in result.stdout.split("\0") if path and (ROOT / path).is_file()]


def _tracked_plugin_assets() -> set[str]:
    """列出已跟踪及新增的非忽略插件资源，使提交前检查覆盖新插件。"""

    return {
        path
        for path in _package_files()
        if Path(path).suffix.lower() not in _SOURCE_SUFFIXES and not _is_plugin_document(Path(path))
    }


def test_every_tracked_plugin_asset_is_covered_by_package_data():
    """新增运行时资源必须同步进入 wheel/sdist 的声明，不能静默漏发。"""

    assert {path.as_posix() for path in declared_files()} == _tracked_plugin_assets()


def _pruned_source_dirs() -> list[PurePosixPath]:
    """MANIFEST.in 明确不发布的目录（训练、迁移、实验脚本等）。"""

    return [
        PurePosixPath(line.split(None, 1)[1].strip())
        for line in (ROOT / "MANIFEST.in").read_text(encoding="utf-8").splitlines()
        if line.startswith("prune ")
    ]


def _source_packages() -> set[str]:
    """列出 核心、协议适配器和插件中所有含 Python 源码、且不在 prune 名单里的目录。"""

    pruned             = _pruned_source_dirs()
    packages: set[str] = set()
    for path in _package_files():
        if PurePosixPath(path).suffix != ".py":
            continue
        directory = PurePosixPath(path).parent
        if any(directory == item or item in directory.parents for item in pruned):
            continue
        packages.add(".".join(directory.parts))
    return packages


def test_every_source_package_is_declared_for_the_wheel():
    """packages 是显式列表：新增子包不写进去，wheel 里就没有它，安装后导入直接失败。"""

    assert set(packaging_config()["packages"]) == _source_packages()
