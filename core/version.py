# 版本来源：源码读取构建元数据，安装包读取发行元数据。
from __future__ import annotations

import tomllib
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path


def get_runtime_version() -> str:
    """在源码目录读取构建版本，在安装环境读取发行元数据。"""

    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    if pyproject.is_file():
        with pyproject.open("rb") as stream:
            project = tomllib.load(stream).get("project")
        project_version = project.get("version") if isinstance(project, dict) else None
        if not isinstance(project_version, str) or not project_version.strip():
            raise RuntimeError("pyproject.toml has no valid project.version")
        return project_version
    try:
        return version("xiaoqing")
    except PackageNotFoundError as exc:
        raise RuntimeError("XiaoQing version metadata is unavailable") from exc


VERSION = get_runtime_version()


__all__ = ["VERSION", "get_runtime_version"]
