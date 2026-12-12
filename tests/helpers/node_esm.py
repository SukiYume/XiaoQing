"""在 Node.js 中执行浏览器 ESM 源码契约的共享测试辅助。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.helpers import REPOSITORY_ROOT


def assert_node_esm_contract(
    module: Path, script: str, *, cwd: Path, setup: str = "", imports: dict[str, str] | None = None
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


FORM_MODULE = """
    export const buildFormHTML = () => '';
    export const getFormData = () => ({ ...globalThis.__formData });
    export const initFormInteractions = () => {};
    export const captureFormDraft = () => ({ fields: [], groups: [] });
    export const reopenWithDraft = async open => { await open(); };
"""


def assert_pendo_page(
    module: Path, script: str, setup: str, imports: dict[str, str] | None = None
) -> None:
    """加载真实页面。浏览器窗口、HTTP、弹窗与通知由调用场景控制。"""

    assert_node_esm_contract(
        module,
        script,
        cwd   = REPOSITORY_ROOT,
        setup = setup
        + """
            globalThis.window ??= {};
            window.addEventListener = () => {};
            window.removeEventListener = () => {};
        """,
        imports={
            "../api.js": "export const api = globalThis.__api;",
            "../components/toast.js": "export const showToast = (...args) => __toastCalls.push(args);",
            "../components/modal.js": """
                export const showModal = (...args) => { __modalCalls.push(args); return __modalContent; };
                export const closeModal = () => { globalThis.__closeModalCount += 1; };
                export const showConfirmModal = async () => __confirmResult;
                export const safeHtml = value => value;
            """,
            "../utils/timezone.js": """
                export * from './timezone.js?actual';
                import { setUserTimeZone } from './timezone.js?actual';
                setUserTimeZone('Asia/Shanghai');
                export async function fetchUserTimeZone() { return setUserTimeZone('Asia/Shanghai'); }
            """,
            **(imports or {}),
        },
    )
