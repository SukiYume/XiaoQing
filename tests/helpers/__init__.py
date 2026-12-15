"""测试共用的仓库根目录、打包声明和会话范围。"""

import tomllib
from pathlib import Path

from core.sdk.address import format_scope

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]


def packaging_config():
    with (REPOSITORY_ROOT / "pyproject.toml").open("rb") as source:
        return tomllib.load(source)["tool"]["setuptools"]


def declared_files(plugin: str | None = None):
    # 资源核对遍历全包。集成测试只装载指定插件的源码和声明资源。
    config = packaging_config()
    data   = config["package-data"]
    for package in config["packages"]:
        if plugin and not (
            package == f"plugins.{plugin}" or package.startswith(f"plugins.{plugin}.")
        ):
            continue
        patterns = [*data.get("*", []), *data.get(package, [])]
        if plugin:
            patterns.append("*.py")
        directory = REPOSITORY_ROOT.joinpath(*package.split("."))
        for pattern in patterns:
            for path in directory.glob(pattern):
                if path.is_file():
                    yield path.relative_to(REPOSITORY_ROOT)


def private_scope(user):
    return format_scope("qq", "private", user)


def group_scope(group):
    return format_scope("qq", "group", group)
