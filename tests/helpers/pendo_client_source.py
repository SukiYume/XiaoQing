"""运行真实 Pendo 页面模块，并提供浏览器交互与网络夹具。"""

from pathlib import Path

from tests.helpers.node_esm import assert_node_esm_contract
from tests.helpers.paths import REPOSITORY_ROOT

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
            window.addEventListener = (_type, callback) => { globalThis.__dataChangeCallback = callback; };
            window.removeEventListener = () => { globalThis.__unsubscribeCount += 1; };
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
                setUserTimeZone(globalThis.__userTimeZone || 'Asia/Shanghai');
                export async function fetchUserTimeZone() {
                    if (globalThis.__userTimeZoneError) throw __userTimeZoneError;
                    return setUserTimeZone(globalThis.__userTimeZone || 'Asia/Shanghai');
                }
            """,
            **(imports or {}),
        },
    )
