"""打包依赖、插件的导入边界和依赖声明，以及缺依赖时安装提示指向的 extra。"""

from __future__ import annotations

import ast
import json
import re
import sys
import tomllib
from importlib.util import resolve_name
from types import SimpleNamespace

from core.sdk.interfaces import PluginCapabilities
from core.sdk.message import PluginRequest
from tests.helpers import REPOSITORY_ROOT
from tests.helpers.assertions import text_segments_text


def _project() -> dict[str, object]:
    with (REPOSITORY_ROOT / "pyproject.toml").open("rb") as file:
        return tomllib.load(file)["project"]


def _names(requirements: list[str]) -> set[str]:
    return {
        requirement.split("[", 1)[0].split(">", 1)[0].split("=", 1)[0].lower()
        for requirement in requirements
    }


def test_core_and_pendo_web_dependencies_are_in_base_install():
    base = _names(_project()["dependencies"])

    assert {"fastapi", "starlette", "uvicorn", "pyjwt", "python-dateutil", "pillow"} <= base


def test_feature_extras_cover_their_runtime_imports():
    extras = _project()["optional-dependencies"]

    assert {"miservice", "qrcode"} <= _names(extras["xiaoai"])
    assert {"astropy", "scipy", "requests"} <= _names(extras["astro"])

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

    for manifest in (REPOSITORY_ROOT / "plugins").glob("*/plugin.json"):
        package = f"plugins.{manifest.parent.name}"
        for path in manifest.parent.rglob("*.py"):
            parent = ".".join(path.parent.relative_to(REPOSITORY_ROOT).parts)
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
    """每个插件的 dependencies：名字和描述非空、required 是布尔、同一插件内不重名。"""

    manifests = sorted((REPOSITORY_ROOT / "plugins").glob("*/plugin.json"))
    assert manifests
    # 字段类型和多余字段由 PluginManifest 校验；这里只查模型放行、但随附清单不该有的写法
    for path in manifests:
        dependencies = json.loads(path.read_text(encoding="utf-8")).get("dependencies", [])
        names = [dependency["name"] for dependency in dependencies]
        assert all(names) and len(names) == len(set(names)), path
        for dependency in dependencies:
            assert (dependency.get("description") or "").strip(), (path, dependency["name"])
            assert type(dependency.get("required", True)) is bool, (path, dependency["name"])


async def test_optional_plugins_return_actionable_install_hints(monkeypatch):
    from plugins.arxiv_filter import main as arxiv
    from plugins.jupyter import jupyter_manager
    from plugins.jupyter import main as jupyter

    # 可选依赖真的导入失败：jupyter_client、列表抓取模块（pandas 等）和推理模块（torch 等）都不可用。
    monkeypatch.setitem(sys.modules, "jupyter_client", None)
    monkeypatch.setattr(jupyter_manager, "JUPYTER_AVAILABLE", False)
    monkeypatch.setattr(jupyter_manager, "IMPORT_ERROR", None)
    monkeypatch.setattr(jupyter_manager, "KernelManager", None)
    monkeypatch.setitem(sys.modules, "plugins.arxiv_filter.inference.runner", None)
    monkeypatch.setitem(sys.modules, "plugins.arxiv_filter.arxiv_today", None)

    await jupyter.init(SimpleNamespace())
    jupyter_result = await jupyter.handle(
        PluginRequest(command="jupyter", args="print(1)"), SimpleNamespace()
    )
    arxiv_result = await arxiv.handle(
        PluginRequest(command="arxiv"), SimpleNamespace(capabilities=PluginCapabilities())
    )

    # 提示里的 extra 要在 pyproject 里，并且装得上缺的那个依赖
    extras = _project()["optional-dependencies"]
    for result, missing in ((jupyter_result, "jupyter-client"), (arxiv_result, "torch")):
        (extra,) = re.findall(r"xiaoqing\[([\w-]+)\]", text_segments_text(result))
        assert missing in _names(extras[extra])
