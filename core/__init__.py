"""XiaoQing 的多通道运行时、插件调度与持久化服务。"""

from __future__ import annotations

import tomllib
from importlib.metadata import version
from pathlib import Path


def get_runtime_version() -> str:
    """在源码目录读取构建版本，在安装环境读取发行元数据。"""

    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    if pyproject.is_file():
        with pyproject.open("rb") as stream:
            return str(tomllib.load(stream)["project"]["version"])
    return version("xiaoqing")


VERSION = get_runtime_version()

__all__ = ["VERSION", "get_runtime_version"]
