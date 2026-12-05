"""从仓库里真实的 plugin.json 构建命令目录，供需要完整命令目录的测试使用。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from core.models import PluginManifest
from core.router import (
    CommandCatalogNode,
    CommandInvocation,
    CommandRouter,
    CommandSpec,
)
from tests.helpers.paths import REPOSITORY_ROOT


@dataclass(frozen=True, slots=True)
class CatalogFixture:
    roots      : tuple[CommandCatalogNode, ...]
    router     : CommandRouter
    invocations: list[CommandInvocation]


def shipped_commands(plugin: str, handler: Any) -> tuple[CommandSpec, ...]:
    """用发行清单和指定测试处理器生成 Core 的真实命令。"""
    path     = REPOSITORY_ROOT / "plugins" / plugin / "plugin.json"
    manifest = PluginManifest.model_validate_json(path.read_bytes())
    return tuple(
        CommandSpec.from_manifest(manifest.name, command.model_dump(), handler)
        for command in manifest.commands
    )


def load_production_catalog() -> CatalogFixture:
    """从生产 manifest 构建与 PluginManager 相同的不可变目录。"""

    roots: list[CommandCatalogNode]      = []
    router                               = CommandRouter()
    invocations: list[CommandInvocation] = []

    async def catalog_handler(
        request,
        context: Any,
    ) -> list[dict[str, Any]]:
        invocation = context.command_invocation
        invocations.append(invocation)
        return [{"type": "text", "data": {"text": invocation.node.code}}]

    for path in sorted((REPOSITORY_ROOT / "plugins").glob("*/plugin.json")):
        for spec in shipped_commands(path.parent.name, catalog_handler):
            router.register(spec)
            roots.append(spec.catalog)
    return CatalogFixture(tuple(roots), router, invocations)
