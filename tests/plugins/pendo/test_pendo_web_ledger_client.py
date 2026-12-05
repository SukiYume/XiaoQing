"""从 Pendo 账本页的实际 ESM 入口验收列表、筛选、编辑和异步刷新。"""

from tests.helpers.node_esm import assert_node_esm_contract
from tests.helpers.paths import REPOSITORY_ROOT

LEDGER_CLIENT = REPOSITORY_ROOT / "plugins/pendo/web/static/js/pages/ledger.js"

SETUP = """
    globalThis.__api = { get: async () => ({ data: {} }) };
    const { setUserTimeZone } = await import('./plugins/pendo/web/static/js/utils/timezone.js');
    setUserTimeZone('Asia/Shanghai');
    globalThis.__toastCalls = [];
    globalThis.__dispatchedEvents = [];
    globalThis.__modalContent = null;
    globalThis.__formData = {};
    const listeners = new Map();
    globalThis.window = {
        addEventListener(type, fn) { listeners.set(type, fn); },
        removeEventListener(type, fn) { if (listeners.get(type) === fn) listeners.delete(type); },
        dispatchEvent(event) { __dispatchedEvents.push(event); return true; },
    };
    globalThis.CustomEvent = class {
        constructor(type, init = {}) { this.type = type; this.detail = init.detail; }
    };
"""
IMPORTS = {
    "../api.js"             : "export const api = globalThis.__api;",
    "../components/toast.js": "export const showToast = (...args) => __toastCalls.push(args);",
    "../components/modal.js": """
        export const showModal = () => __modalContent;
        export const closeModal = () => {};
        export const showConfirmModal = async () => true;
        export const safeHtml = value => value;
    """,
    "../components/form.js": """
        export const buildFormHTML = () => '';
        export const getFormData = () => ({ ...__formData });
        export const initFormInteractions = () => {};
        export const captureFormDraft = () => ({ fields: [], groups: [] });
        export const reopenWithDraft = (open) => open();
    """,
}


def _run_ledger_client(script: str) -> None:
    assert_node_esm_contract(
        LEDGER_CLIENT, script, cwd=REPOSITORY_ROOT, setup=SETUP, imports=IMPORTS
    )


def test_ledger_renders_external_values_and_refreshes_filtered_requests() -> None:
    _run_ledger_client(
        r"""
        const calls = [];
        __api.get = async (path, params) => {
            calls.push({ path, params });
            if (path === '/items') return { data: { items: [null, {
                id: 'entry', title: '<unsafe title>', ledger_category: '<category>',
                amount: Infinity, ledger_date: '2026-03-02', transaction_type: 'expense',
            }], total: '3' } };
            if (path === '/items/aggregate') return { data: { income: '5', expense: Infinity, count: 3 } };
            return { data: {} };
        };
        const currency = { value: ' usd ' };
        const apply = {};
        const container = { querySelector(selector) {
            if (selector === '#filter-currency') return currency;
            if (selector === '#filter-currency-apply') return apply;
            return null;
        }};
        await client.render(container);
        assert.match(container.innerHTML, /3 条账目/);
        assert.match(container.innerHTML, /&lt;unsafe title&gt;/);
        assert.match(container.innerHTML, /&lt;category&gt;/);
        assert.doesNotMatch(container.innerHTML, /<unsafe title>|<category>|Infinity|NaN/);
        calls.length = 0;
        await apply.onclick();
        for (const path of ['/items', '/items/aggregate', '/stats/ledger/insights']) {
            const { params } = calls.find(call => call.path === path);
            assert.equal(params.currency, 'USD');
            assert.ok(params.start_date <= params.end_date);
        }
        const list = calls.find(call => call.path === '/items');
        assert.equal(list.params.page, 1);
        assert.equal(list.params.type, 'ledger');
        client.destroy();
        """
    )


def test_ledger_loads_ignore_stale_and_destroyed_responses() -> None:
    """后发刷新必须胜出，销毁后的慢响应不得覆盖其他页面或重新订阅。"""

    _run_ledger_client(
        r"""
        const requests = [];
        __api.get = (path, params = {}) => new Promise((resolve, reject) => {
            requests.push({ path, params, resolve, reject });
        });
        const container = {
            innerHTML: '',
            querySelector: () => null,
        };
        const responseFor = (request, count) => {
            if (request.path === '/items') {
                return { data: { items: [], total: count } };
            }
            if (request.path === '/items/aggregate') {
                return { data: { income: count, expense: 0, balance: count, count } };
            }
            if (request.path === '/items/categories') {
                return { data: { categories: [`分类${count}`] } };
            }
            if (request.path === '/items/ledger/accounts') {
                return { data: { accounts: [`账户${count}`] } };
            }
            return { data: {} };
        };

        const initial = client.render(container);
        assert.equal(requests.length, 5);
        const refresh = listeners.get('pendo-data-changed')({ detail: { type: 'ledger' } });
        assert.equal(requests.length, 10);
        for (const request of requests.slice(5)) request.resolve(responseFor(request, 2));
        await refresh;
        const newestMarkup = container.innerHTML;
        assert.match(newestMarkup, /2 条账目/);

        for (const request of requests.slice(0, 5)) request.resolve(responseFor(request, 99));
        await initial;
        assert.equal(container.innerHTML, newestMarkup);
        client.destroy();
        assert.equal(listeners.size, 0);

        const requestStart = requests.length;
        const destroyedRender = client.render(container);
        const destroyedRequests = requests.slice(requestStart);
        assert.equal(destroyedRequests.length, 5);
        client.destroy();
        container.innerHTML = '<main>其他页面</main>';
        for (const request of destroyedRequests) request.resolve(responseFor(request, 88));
        await destroyedRender;
        assert.equal(container.innerHTML, '<main>其他页面</main>');
        assert.equal(listeners.size, 0);
        """
    )


def test_ledger_quick_add_validates_and_dispatches_once() -> None:
    """快速记账应严格校验金额/账户、防重复，并只广播一次刷新。"""

    _run_ledger_client(
        r"""
        const field = (value = '') => ({ value, addEventListener() {} });
        const elements = new Map([
            ['#qa-transaction-type', { dataset: { value: 'expense' } }],
            ['#qa-amount', field('12yuan')],
            ['#qa-title', field('午饭')],
            ['#qa-category', field('餐饮')],
            ['#qa-account', field('微信')],
            ['#qa-counter', field('')],
            ['#qa-merchant', field('食堂')],
            ['#qa-date', field('2026-03-02')],
            ['#qa-submit', { disabled: false, addEventListener(type, callback) { this[type] = callback; } }],
        ]);
        const container = {
            querySelector: (selector) => elements.get(selector) || null,
        };
        await client.render(container);
        await elements.get('#qa-submit').click();
        assert.deepEqual(__toastCalls.at(-1), ['请填写有效金额', 'warning']);

        elements.get('#qa-amount').value = '12.50';
        const postCalls = [];
        let resolvePost;
        __api.post = (...args) => {
            postCalls.push(args);
            return new Promise((resolve) => { resolvePost = resolve; });
        };
        const first = elements.get('#qa-submit').click();
        const duplicate = elements.get('#qa-submit').click();
        assert.equal(postCalls.length, 1);
        assert.equal(elements.get('#qa-submit').disabled, true);
        resolvePost({ data: {} });
        await Promise.all([first, duplicate]);
        assert.deepEqual(postCalls, [[
            '/items',
            {
                type: 'ledger', transaction_type: 'expense', amount: 12.5,
                title: '午饭', ledger_category: '餐饮', ledger_date: '2026-03-02',
                account_name: '微信', counter_account_name: '', merchant: '食堂',
                currency: 'CNY',
            },
        ]]);
        assert.equal(elements.get('#qa-submit').disabled, false);
        assert.equal(elements.get('#qa-amount').value, '');
        assert.equal(__dispatchedEvents.length, 1);
        assert.deepEqual(__dispatchedEvents[0].detail, { type: 'ledger' });

        elements.get('#qa-transaction-type').dataset.value = 'transfer';
        elements.get('#qa-amount').value = '5';
        elements.get('#qa-title').value = '内部转账';
        elements.get('#qa-account').value = '现金';
        elements.get('#qa-counter').value = '现金';
        await elements.get('#qa-submit').click();
        assert.deepEqual(__toastCalls.at(-1), ['转出账户和转入账户不能相同', 'warning']);
        assert.equal(postCalls.length, 1);
        """
    )


def test_ledger_edit_delete_encode_ids_block_duplicates_and_dispatch_once() -> None:
    """编辑和删除应编码编号、互斥提交、清理非转账字段并单次广播。"""

    _run_ledger_client(
        r"""
        const buttons = new Map([
            ['#modal-cancel', { onclick: null }],
            ['#modal-delete', { onclick: null }],
            ['#modal-save', { onclick: null, disabled: false, click() { return this.onclick(); } }],
        ]);
        const form = { onsubmit: null };
        __modalContent = {
            querySelector(selector) {
                if (selector === '#ledger-edit-form') return form;
                return buttons.get(selector) || null;
            },
        };
        __formData = {
            title: '午饭', amount: 18.5, currency: '',
            transaction_type: 'expense', ledger_category: '餐饮',
            ledger_date: '2026-03-02', account_name: '',
            counter_account_name: '旧转入账户', merchant: '', remark: '',
        };
        const putCalls = [];
        let resolvePut;
        __api.put = (...args) => {
            putCalls.push(args);
            return new Promise((resolve) => { resolvePut = resolve; });
        };
        const list = { addEventListener(type, fn) { this[type] = fn; } };
        const record = {
            id: 'ledger/a b', title: '旧记录', amount: 10, version: 9,
            transaction_type: 'transfer', ledger_date: '2026-03-01',
            account_name: '现金', counter_account_name: '银行卡',
        };
        __api.get = async (path) => ({ data: path === '/items' ? { items: [record], total: 1 } : {} });
        await client.render({ querySelector: (selector) => selector === '#ledger-list' ? list : null });
        const clickRow = (selector) => list.click({ target: {
            closest: (value) => value === selector ? { dataset: { id: record.id } } : null,
        }});
        await clickRow('.btn-edit-ledger');
        const saveButton = buttons.get('#modal-save');
        const first = saveButton.onclick();
        const duplicate = saveButton.onclick();
        assert.equal(putCalls.length, 1);
        assert.equal(saveButton.disabled, true);
        resolvePut({ data: {} });
        await Promise.all([first, duplicate]);
        assert.equal(putCalls[0][0], '/items/ledger%2Fa%20b');
        assert.equal(putCalls[0][1].currency, 'CNY');
        assert.equal(putCalls[0][1].version, 9);
        assert.equal(putCalls[0][1].account_name, '现金');
        assert.equal(putCalls[0][1].counter_account_name, '');
        assert.equal(saveButton.disabled, false);
        assert.equal(__dispatchedEvents.length, 1);
        assert.deepEqual(__dispatchedEvents[0].detail, { type: 'ledger' });

        const deleteCalls = [];
        __api.delete = async (...args) => { deleteCalls.push(args); };
        await clickRow('.btn-delete-ledger');
        assert.deepEqual(deleteCalls, [['/items/ledger%2Fa%20b']]);
        assert.equal(__dispatchedEvents.length, 2);
        assert.deepEqual(__dispatchedEvents[1].detail, { type: 'ledger' });
        """
    )
