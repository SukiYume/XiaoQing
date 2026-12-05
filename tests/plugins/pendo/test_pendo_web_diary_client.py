"""Pendo Web 日记页的数据边界、渲染、表单与异步生命周期。"""

from __future__ import annotations

from typing import Final

from tests.helpers.paths import REPOSITORY_ROOT
from tests.helpers.pendo_client_source import FORM_MODULE, assert_pendo_page

ROOT        : Final = REPOSITORY_ROOT
DIARY_CLIENT: Final = ROOT / "plugins" / "pendo" / "web" / "static" / "js" / "pages" / "diary.js"
DIARY_SETUP : Final = r"""
    globalThis.__api = {
        get: async () => ({ data: {} }),
        post: async () => ({ data: {} }),
        put: async () => ({ data: {} }),
        delete: async () => ({ data: {} }),
    };
    globalThis.__toastCalls = [];
    globalThis.__modalCalls = [];
    globalThis.__closeModalCount = 0;
    globalThis.__confirmResult = true;
    globalThis.__modalContent = null;
    globalThis.__formData = {};
    globalThis.__unsubscribeCount = 0;
    globalThis.__dataChangeCallback = null;
    globalThis.__dispatchedEvents = [];
    globalThis.window = {
        dispatchEvent(event) { __dispatchedEvents.push(event); return true; },
    };
    globalThis.CustomEvent = class {
        constructor(type, init = {}) { this.type = type; this.detail = init.detail; }
    };
    globalThis.__flushPromises = async () => {
        await Promise.resolve();
        await Promise.resolve();
        await Promise.resolve();
    };
"""


def _run_diary_client(script: str) -> None:
    assert_pendo_page(
        DIARY_CLIENT,
        script,
        DIARY_SETUP,
        {"../components/form.js": FORM_MODULE},
    )


def test_diary_month_loads_ignore_stale_and_destroyed_responses() -> None:
    """切月时后发请求应胜出，销毁后的旧响应不得覆盖其他页面。"""

    _run_diary_client(
        r"""
        const requests = [];
        __api.get = (path, params = {}) => {
            if (path === '/config/diary/moods') {
                return Promise.resolve({ data: { moods: [] } });
            }
            return new Promise((resolve, reject) => {
                requests.push({ path, params, resolve, reject });
            });
        };
        const month = {
            value: '2026-03',
            addEventListener(type, callback) { if (type === 'keydown') this.keydown = callback; },
        };
        const container = {
            innerHTML: '',
            querySelector: selector => selector === '#diary-month-text' ? month : null,
            querySelectorAll: () => [],
        };
        client.render(container);
        assert.equal(requests.length, 2);

        __dataChangeCallback();
        assert.equal(requests.length, 4);
        const currentOverview = requests.slice(2).find((request) =>
            request.path === '/stats/diary/overview'
        );
        const currentItems = requests.slice(2).find((request) =>
            request.path === '/items'
        );
        currentOverview.resolve({ data: { summary: { entry_count: 3 } } });
        currentItems.resolve({ data: { items: [], total: 0 } });
        await new Promise(resolve => setImmediate(resolve));
        assert.match(container.innerHTML, /3 篇记录/);
        const newestMarkup = container.innerHTML;

        for (const request of requests.slice(0, 2)) {
            if (request.path === '/items') {
                request.resolve({ data: { items: [], total: 0 } });
            } else {
                request.resolve({ data: { summary: { entry_count: 99 } } });
            }
        }
        await __flushPromises();
        assert.equal(container.innerHTML, newestMarkup);

        const year = currentOverview.params.year - 1;
        month.value = year + '-03';
        const navigate = month.keydown({ key: 'Enter', preventDefault() {} });
        const selected = requests.slice(4);
        assert.equal(selected.find(request => request.path === '/items').params.start_date, year + '-03-01');
        for (const request of selected) request.resolve({ data: { items: [], total: 0 } });
        await navigate;
        client.destroy();
        assert.equal(__unsubscribeCount, 1);

        const requestStart = requests.length;
        client.render(container);
        const destroyedRequests = requests.slice(requestStart);
        client.destroy();
        container.innerHTML = '<main>其他页面</main>';
        for (const request of destroyedRequests) {
            if (request.path === '/items') {
                request.resolve({ data: { items: [], total: 0 } });
            } else {
                request.resolve({ data: { summary: { entry_count: 88 } } });
            }
        }
        await __flushPromises();
        assert.equal(container.innerHTML, '<main>其他页面</main>');
        assert.equal(__unsubscribeCount, 2);
        """
    )


def test_diary_modal_encodes_mutations_and_dispatches_one_refresh() -> None:
    """查看内容应安全，保存需防重复，保存和删除都只派发一次刷新事件。"""

    _run_diary_client(
        r"""
        const buttons = new Map();
        for (const id of [
            '#diary-view-close', '#diary-view-edit', '#diary-view-delete',
            '#diary-modal-cancel', '#diary-modal-delete', '#diary-modal-save',
        ]) {
            buttons.set(id, { disabled: false, onclick: null });
        }
        const form = { querySelectorAll: () => [] };
        __modalContent = {
            querySelector(selector) {
                if (selector === '#diary-form') return form;
                return buttons.get(selector) || null;
            },
        };

        assert.throws(() => client.openDiaryViewModal(null), /查看日记需要有效的条目/);
        client.openDiaryViewModal({
            id: 'entry/a b', version: 3,
            diary_date: '2026-03-02',
            title: '<script>title</script>',
            content: '<img src=x onerror=alert(1)>',
            mood_score: Number.POSITIVE_INFINITY,
        });
        const [, viewBody, viewOptions] = __modalCalls.at(-1);
        assert.ok(viewBody.includes('&lt;img src=x onerror=alert(1)&gt;'));
        assert.ok(!viewBody.includes('<img src=x'));
        assert.ok(!viewBody.includes('Infinity/10'));
        assert.ok(viewOptions.footer.includes('type="button"'));
        assert.ok(viewOptions.footer.includes('diary-delete-action'));

        const getCalls = [];
        __api.get = async (path) => {
            getCalls.push(path);
            return { data: { templates: [] } };
        };
        const putCalls = [];
        let resolvePut;
        __api.put = (...args) => {
            putCalls.push(args);
            return new Promise((resolve) => { resolvePut = resolve; });
        };
        __formData = {
            diary_date: '2026-03-02',
            entry_time: '2026-03-02T08:30',
            content: '正文',
        };
        buttons.get('#diary-view-edit').onclick();
        await new Promise(resolve => setImmediate(resolve));
        const saveButton = buttons.get('#diary-modal-save');
        const saving = saveButton.onclick();
        const duplicate = saveButton.onclick();
        assert.equal(putCalls.length, 1);
        assert.equal(saveButton.disabled, true);
        resolvePut({ data: {} });
        await Promise.all([saving, duplicate]);

        assert.equal(getCalls.length, 1);
        assert.deepEqual(putCalls[0], [
            '/items/entry%2Fa%20b',
            {
                diary_date: '2026-03-02',
                entry_time: '2026-03-02T00:30:00+00:00',
                content: '正文', version: 3,
            },
        ]);
        assert.equal(saveButton.disabled, false);
        assert.deepEqual(__toastCalls.at(-1), ['日记已更新', 'success']);
        assert.equal(__dispatchedEvents.length, 1);
        assert.deepEqual(__dispatchedEvents[0].detail, { type: 'diary' });

        const deleteCalls = [];
        __api.delete = async (...args) => { deleteCalls.push(args); };
        await buttons.get('#diary-view-delete').onclick();
        assert.deepEqual(deleteCalls, [['/items/entry%2Fa%20b']]);
        assert.equal(__dispatchedEvents.length, 2);
        assert.equal(getCalls.length, 1);
        """
    )
