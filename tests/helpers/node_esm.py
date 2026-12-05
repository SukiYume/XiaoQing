"""在 Node.js 中执行浏览器 ESM 源码契约的共享测试辅助。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest


def assert_node_esm_contract(
    module: Path,
    script: str,
    *,
    cwd: Path,
    setup: str                     = "",
    imports: dict[str, str] | None = None,
) -> None:
    """从文件导入真实 ESM，用指定的浏览器和网络替身运行其对外契约。"""

    node = shutil.which("node")
    if node is None:
        if os.environ.get("XIAOQING_REQUIRE_NODE") == "1":
            pytest.fail("Node.js is required for browser ESM contract tests")
        pytest.skip("Node.js is not installed")
    loader = """
        let imports;
        export function initialize(data) { imports = data; }
        export function load(url, context, nextLoad) {
            if (Object.hasOwn(imports, url)) return { format: 'module', source: imports[url], shortCircuit: true };
            if (url.startsWith('file:') && url.endsWith('.js')) return nextLoad(url, { ...context, format: 'module' });
            return nextLoad(url, context);
        }
    """
    modules = {
        (module.parent / name).resolve().as_uri(): body for name, body in (imports or {}).items()
    }
    source = f"""
        import assert from 'node:assert/strict';
        import {{ register }} from 'node:module';
        register('data:text/javascript,' + encodeURIComponent({json.dumps(loader)}), {{data: {json.dumps(modules)}}});
        {setup}
        const client = await import({json.dumps(module.resolve().as_uri())});
        {script}
    """
    result = subprocess.run(
        [node, "--input-type=module"],
        cwd            = cwd,
        input          = source,
        text           = True,
        encoding       = "utf-8",
        errors         = "replace",
        capture_output = True,
        check          = False,
        timeout        = 30,
    )
    assert result.returncode == 0, result.stderr or result.stdout
