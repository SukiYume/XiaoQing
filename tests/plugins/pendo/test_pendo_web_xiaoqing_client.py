"""Pendo Web “小青”页：来自模型和聊天的文字全部转义，按钮只发约定好的请求，插件不在的那块显示不可用。"""

from __future__ import annotations

from typing import Final

from tests.helpers.node_esm import assert_node_esm_contract
from tests.helpers.paths import REPOSITORY_ROOT

ROOT           : Final = REPOSITORY_ROOT
XIAOQING_CLIENT: Final = (
    ROOT / "plugins" / "pendo" / "web" / "static" / "js" / "pages" / "xiaoqing.js"
)

XIAOQING_SETUP: Final = r"""
    globalThis.__requests = [];
    globalThis.__toasts = [];
    globalThis.__confirms = [];
    globalThis.__confirmAnswer = true;
    globalThis.__page = {};
    globalThis.__api = {
        get: async (path) => { __requests.push(['GET', path]); return { data: __page }; },
        post: async (path, body) => { __requests.push(['POST', path, body]); return { data: { state: 'ok', text: '照原样执行了' } }; },
        delete: async (path) => { __requests.push(['DELETE', path]); return { data: { cancelled: true } }; },
        put: async (path, body) => { __requests.push(['PUT', path, body]); return { data: {} }; },
    };
    const { setUserTimeZone } = await import('./plugins/pendo/web/static/js/utils/timezone.js');
    setUserTimeZone('Asia/Shanghai');
    globalThis.__flush = async () => { for (let i = 0; i < 6; i += 1) await Promise.resolve(); };
    globalThis.__makeRoot = () => {
        let html = '';
        const toggle = { checked: false, onchange: null };
        return {
            toggle,
            onclick: null,
            get innerHTML() { return html; },
            set innerHTML(value) { html = value; },
            querySelector(selector) {
                if (selector === '#xiaoqing-ledger') return html.includes('id="xiaoqing-ledger"') ? toggle : null;
                return null;
            },
        };
    };
    globalThis.__button = (action, id) => ({
        disabled: false,
        dataset: { action, id },
        closest() { return this; },
    });
"""


def _run(script: str) -> None:
    assert_node_esm_contract(
        XIAOQING_CLIENT,
        script,
        cwd     = ROOT,
        setup   = XIAOQING_SETUP,
        imports = {
            "../api.js": "export const api = globalThis.__api;",
            "../components/modal.js": "export const showConfirmModal = async options => { __confirms.push(options); return __confirmAnswer; };",
            "../components/toast.js": "export const showToast = (...args) => __toasts.push(args);",
        },
    )


def test_text_from_models_and_chat_is_escaped_and_buttons_carry_the_ids() -> None:
    _run(
        r"""
        const evil = '<img src=x onerror=alert(1)>';
        __page = {
            agent: {
                running: [{ id: 't1', request: evil, activity: evil, steps: 2, started_at: 1 }],
                recent: [{ id: 't0', request: evil, status: 'done', result: evil, finished_at: 2 }],
                approvals: [{ id: 'a1b2c3', what: `[a1b2c3]（写入） /companion off ${evil}`, expires_at: 3 }],
                schedules: [{ id: 'cafe01', task: evil, next_run_at: 4, repeat: '每天 09:00' }],
            },
            ledger: {
                scope: 'u10001', enabled: true, default: false,
                offers: [{ id: 'o1', title: evil, source: evil, kind: evil, due_at: null }],
                outcomes: { [evil]: { [evil]: { spoken: 3, engaged: 1 } } },
            },
            memory: { scope: 'u10001', page: `〔在做的事〕\n- ${evil}` },
        };
        const root = __makeRoot();
        await client.render(root);

        assert.ok(!root.innerHTML.includes('<img'), '没有一处原样放进页面');
        assert.ok(root.innerHTML.includes('&lt;img src=x onerror=alert(1)&gt;'));
        assert.ok(root.innerHTML.includes('data-action="approve" data-id="a1b2c3"'));
        assert.ok(root.innerHTML.includes('data-action="reject" data-id="a1b2c3"'));
        assert.ok(root.innerHTML.includes('data-action="delete-schedule" data-id="cafe01"'));
        assert.ok(!root.innerHTML.includes('always'), '网页上没有“以后不用问”');
        assert.ok(root.innerHTML.includes('id="xiaoqing-ledger"') && root.innerHTML.includes('checked'));
        """
    )


def test_buttons_send_only_the_agreed_requests_and_reload() -> None:
    _run(
        r"""
        __page = {
            agent: {
                running: [], recent: [],
                approvals: [{ id: 'a1b2c3', what: '/companion off', expires_at: 3 }],
                schedules: [{ id: 'cafe01', task: '查新文章', next_run_at: 4, repeat: '' }],
            },
            ledger: { scope: 'u10001', enabled: false, default: true, offers: [], outcomes: {} },
            memory: { scope: 'u10001', page: '' },
        };
        const root = __makeRoot();
        await client.render(root);

        root.onclick({ target: __button('approve', 'a1b2c3') });
        await __flush();
        root.onclick({ target: __button('reject', 'a1b2c3') });
        await __flush();
        __confirmAnswer = false;
        root.onclick({ target: __button('delete-schedule', 'cafe01') });
        await __flush();
        __confirmAnswer = true;
        root.onclick({ target: __button('delete-schedule', 'cafe01') });
        await __flush();
        root.toggle.checked = true;
        root.toggle.onchange();
        await __flush();

        const writes = __requests.filter(([method]) => method !== 'GET');
        assert.deepEqual(writes, [
            ['POST', '/xiaoqing/approvals/a1b2c3', { approve: true }],
            ['POST', '/xiaoqing/approvals/a1b2c3', { approve: false }],
            ['DELETE', '/xiaoqing/schedules/cafe01'],
            ['PUT', '/xiaoqing/ledger', { enabled: true }],
        ]);
        assert.equal(__confirms[0].message, '/companion off', '同意前给他看完整的调用');
        assert.equal(__confirms.length, 3, '不要不用确认，删除没确认就不删');
        assert.equal(__requests.filter(([method]) => method === 'GET').length, 5, '每次写完都重新取一次');
        """
    )


def test_missing_plugins_show_as_unavailable_instead_of_breaking_the_page() -> None:
    _run(
        r"""
        __page = { agent: null, ledger: null, memory: null };
        const root = __makeRoot();
        await client.render(root);
        assert.equal((root.innerHTML.match(/class="settings-panel"/g) || []).length, 3, '三块各自显示不可用');
        assert.ok(!root.innerHTML.includes('data-action') && !root.innerHTML.includes('xiaoqing-ledger'));

        __api.get = async () => { throw new Error('<b>503</b>'); };
        await client.render(root);
        assert.ok(root.innerHTML.includes('&lt;b&gt;503&lt;/b&gt;') && root.innerHTML.includes('id="xiaoqing-retry"'));
        """
    )
