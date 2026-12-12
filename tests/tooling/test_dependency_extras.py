"""Plugin dependency declarations match the packaging extras and install hints."""

from __future__ import annotations

import ast
import asyncio
import json
import sys
import tomllib
from importlib.util import resolve_name
from types import SimpleNamespace

from core.sdk.interfaces import PluginCapabilities
from core.sdk.message import PluginRequest
from tests.helpers import REPOSITORY_ROOT
from tests.helpers.assertions import text_segments_text

ROOT = REPOSITORY_ROOT


def _project() -> dict[str, object]:
    with (ROOT / "pyproject.toml").open("rb") as file:
        return tomllib.load(file)["project"]


def _names(requirements: list[str]) -> set[str]:
    return {
        requirement.split("[", 1)[0].split(">", 1)[0].split("=", 1)[0].lower()
        for requirement in requirements
    }


def test_default_on_pendo_web_dependencies_are_in_base_install():
    base = _names(_project()["dependencies"])

    assert {"fastapi", "starlette", "uvicorn", "pyjwt", "python-dateutil"} <= base


def test_feature_extras_cover_their_runtime_imports():
    extras = _project()["optional-dependencies"]

    assert {"miservice", "qrcode"} <= _names(extras["xiaoai"])

    assert "web" in extras
    assert {"jupyter-client", "ipykernel"} <= _names(extras["jupyter"])
    assert {
        "torch",
        "transformers",
        "pandas",
        "requests",
        "beautifulsoup4",
        "urllib3",
        "numpy",
        "feedparser",
        "joblib",
        "scikit-learn",
        "sentence-transformers",
        "tqdm",
    } <= _names(extras["arxiv-ml"])

    all_target = extras["all"][0]
    assert "web" in all_target
    assert "jupyter" in all_target
    assert "arxiv-ml" in all_target


def test_plugins_import_only_their_own_implementation():
    """跨插件调用使用 Core 服务，插件只依赖公共通道契约。"""
    from core.channels import BUILTINS

    for manifest in (ROOT / "plugins").glob("*/plugin.json"):
        package = f"plugins.{manifest.parent.name}"
        for path in manifest.parent.rglob("*.py"):
            parent = ".".join(path.parent.relative_to(ROOT).parts)
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
                if isinstance(node, ast.Import):
                    imports = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    module  = resolve_name("." * node.level + (node.module or ""), parent)
                    imports = [f"{module}.{alias.name}" for alias in node.names]
                else:
                    continue
                for name in imports:
                    if name.startswith("plugins."):
                        assert name == package or name.startswith(package + "."), (path, name)
                    assert not name.startswith(("core.app.", "core.runtime.")), (path, name)
                    if name.startswith("core.channels."):
                        assert name.split(".")[2] not in BUILTINS, (path, name)


def test_every_plugin_manifest_declares_well_formed_dependencies():
    """每个插件的 dependencies：描述非空、required 是布尔、同一插件内不重名。"""

    manifests = sorted((ROOT / "plugins").glob("*/plugin.json"))
    assert manifests
    for manifest_path in manifests:
        plugin_name = manifest_path.parent.name
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        dependencies = manifest.get("dependencies", [])
        assert isinstance(dependencies, list), plugin_name
        seen: set[str] = set()
        for dependency in dependencies:
            assert isinstance(dependency, dict), plugin_name
            name        = dependency.get("name")
            description = dependency.get("description")
            assert isinstance(name, str) and name, plugin_name
            assert isinstance(description, str) and description.strip(), f"{plugin_name}:{name}"
            assert type(dependency.get("required", True)) is bool, f"{plugin_name}:{name}"
            assert name not in seen, f"{plugin_name}:{name}"
            seen.add(name)


def test_optional_plugins_return_actionable_install_hints(monkeypatch):
    from plugins.arxiv_filter import main as arxiv
    from plugins.jupyter import jupyter_manager
    from plugins.jupyter import main as jupyter

    # 可选依赖真的导入失败：jupyter_client 与推理模块（torch 等）都不可用。
    monkeypatch.setitem(sys.modules, "jupyter_client", None)
    monkeypatch.setattr(jupyter_manager, "JUPYTER_AVAILABLE", False)
    monkeypatch.setattr(jupyter_manager, "IMPORT_ERROR", None)
    monkeypatch.setattr(jupyter_manager, "KernelManager", None)
    monkeypatch.setattr(jupyter, "_DEPENDENCY_PROBED", False)
    monkeypatch.setitem(sys.modules, "plugins.arxiv_filter.inference.runner", None)
    monkeypatch.setattr(arxiv, "_inference_func", None)

    jupyter_result = asyncio.run(
        jupyter.handle(PluginRequest(command="jupyter", args="print(1)"), SimpleNamespace())
    )
    monkeypatch.setattr(arxiv, "_check_arxiv_update_date", lambda: "2026-08-06")
    arxiv_result = asyncio.run(
        arxiv.handle(
            PluginRequest(command="arxiv"), SimpleNamespace(capabilities=PluginCapabilities())
        )
    )

    assert 'pip install "xiaoqing[jupyter]"' in text_segments_text(jupyter_result)
    assert 'pip install "xiaoqing[arxiv-ml]"' in text_segments_text(arxiv_result)
