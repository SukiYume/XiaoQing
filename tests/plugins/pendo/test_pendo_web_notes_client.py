"""Pendo Web 笔记页的数据边界、表单操作与异步生命周期。"""

from __future__ import annotations

from typing import Final

from tests.helpers.paths import REPOSITORY_ROOT
from tests.helpers.pendo_client_source import FORM_MODULE, assert_pendo_page

ROOT        : Final = REPOSITORY_ROOT
NOTES_CLIENT: Final = ROOT / "plugins" / "pendo" / "web" / "static" / "js" / "pages" / "notes.js"
NOTES_SETUP : Final = r"""
    globalThis.__api = {
        get: async () => ({ data: {} }),
        post: async () => ({ data: {} }),
        put: async () => ({ data: {} }),
        delete: async () => ({ data: {} }),
    };
    globalThis.__toastCalls = [];
    globalThis.__modalCalls = [];
    globalThis.__modalContent = null;
    globalThis.__closeModalCount = 0;
    globalThis.__confirmResult = true;
    globalThis.document = { addEventListener() {} };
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
    globalThis.__deferred = () => {
        let resolve;
        let reject;
        const promise = new Promise((ok, fail) => { resolve = ok; reject = fail; });
        return { promise, resolve, reject };
    };
    globalThis.__makeControl = (extra = {}) => ({
        disabled: false,
        value: '',
        dataset: {},
        onclick: null,
        onsubmit: null,
        listeners: {},
        addEventListener(type, listener) {
            (this.listeners[type] ||= []).push(listener);
        },
        ...extra,
    });
    globalThis.__makeRoot = ({ nodes = {}, lists = {} } = {}) => ({
        innerHTML: '',
        querySelector(selector) { return nodes[selector] || null; },
        querySelectorAll(selector) { return lists[selector] || []; },
    });
"""


def _run_notes_client(script: str) -> None:
    assert_pendo_page(NOTES_CLIENT, script, NOTES_SETUP, {"../components/form.js": FORM_MODULE})


def test_notes_latest_load_wins_and_destroy_blocks_late_results() -> None:
    """快速切换筛选及销毁页面后，旧请求不能覆盖当前 DOM。"""

    _run_notes_client(
        r"""
        const root = __makeRoot();
        const pending = [];
        __api.get = (path, params) => {
            const deferred = __deferred();
            pending.push({ path, params, ...deferred });
            return deferred.promise;
        };

        const first = client.render(root);
        await __flushPromises();
        assert.equal(pending.length, 2);
        const second = __dataChangeCallback();
        await __flushPromises();
        assert.equal(pending.length, 4);

        pending[2].resolve({ data: { summary: { total_count: 1 }, all_categories: ['新分类'] } });
        pending[3].resolve({ data: { total: 1, items: [{ id: 'new', title: '新结果' }] } });
        await second;
        const latestHtml = root.innerHTML;
        assert.ok(latestHtml.includes('新结果'));

        pending[0].resolve({ data: { summary: { total_count: 1 }, all_categories: ['旧分类'] } });
        pending[1].resolve({ data: { total: 1, items: [{ id: 'old', title: '旧结果' }] } });
        await first;
        assert.equal(root.innerHTML, latestHtml);
        assert.ok(!root.innerHTML.includes('旧结果'));

        const late = [];
        __api.get = (path) => {
            const deferred = __deferred();
            late.push({ path, ...deferred });
            return deferred.promise;
        };
        const third = __dataChangeCallback();
        await __flushPromises();
        const htmlBeforeDestroy = root.innerHTML;
        client.destroy();
        late[0].resolve({ data: { summary: { total_count: 1 } } });
        late[1].resolve({ data: { total: 1, items: [{ id: 'late', title: '迟到结果' }] } });
        await third;
        assert.equal(root.innerHTML, htmlBeforeDestroy);
        assert.ok(!root.innerHTML.includes('迟到结果'));
        """
    )


def test_note_view_escapes_content_and_deletes_once_with_encoded_id() -> None:
    """详情正文和关联项必须安全，双击删除只能发出一次编码请求和一次广播。"""

    _run_notes_client(
        r"""
        const buttons = new Map([
            ['#note-close', __makeControl()],
            ['#note-edit', __makeControl()],
            ['#note-delete', __makeControl()],
        ]);
        __modalContent = { querySelector: (selector) => buttons.get(selector) || null };
        const confirmation = __deferred();
        __confirmResult = confirmation.promise;
        const deleteCalls = [];
        __api.delete = async (...args) => { deleteCalls.push(args); return { data: {} }; };

        client.openNoteViewModal({
            id: 'note/a b?',
            title: '<script>标题</script>',
            content: '<img src=x onerror=alert(1)>',
            references: [{ id: 'task/1', type: 'task', title: '<b>关联</b>' }],
        });
        const [, body, options] = __modalCalls.at(-1);
        assert.ok(body.includes('&lt;img src=x onerror=alert(1)&gt;'));
        assert.ok(body.includes('&lt;b&gt;关联&lt;/b&gt;'));
        assert.ok(!body.includes('<script>'));
        assert.ok(!body.includes('style="'));
        assert.ok(options.footer.includes('type="button"'));

        const first = buttons.get('#note-delete').onclick();
        const second = buttons.get('#note-delete').onclick();
        confirmation.resolve(true);
        await Promise.all([first, second]);
        assert.deepEqual(deleteCalls, [['/items/note%2Fa%20b%3F']]);
        assert.equal(__dispatchedEvents.length, 1);
        assert.equal(__dispatchedEvents[0].detail.type, 'note');
        assert.equal(__closeModalCount, 1);

        client.openNoteViewModal({ title: '缺少 ID' });
        assert.ok(__toastCalls.at(-1)[0].includes('无效笔记'));
        """
    )


def test_note_form_validates_payload_and_prevents_duplicate_create_or_edit() -> None:
    """新增和编辑应收敛字段、编码路径，并阻止双击重复写入。"""

    _run_notes_client(
        r"""
        const makeFormModal = (editing = false) => {
            const nodes = new Map([
                ['#note-form', __makeControl()],
                ['#note-modal-cancel', __makeControl()],
                ['#note-modal-save', __makeControl()],
            ]);
            if (editing) nodes.set('#note-modal-delete', __makeControl());
            __modalContent = { querySelector: (selector) => nodes.get(selector) || null };
            return nodes;
        };

        let nodes = makeFormModal();
        __formData = { title: '   ' };
        const add = __makeControl();
        await client.render(__makeRoot({ nodes: { '#notes-add-top': add } }));
        add.onclick();
        await nodes.get('#note-modal-save').onclick();
        assert.ok(__toastCalls.at(-1)[0].includes('请填写标题'));

        const create = __deferred();
        const postCalls = [];
        __api.post = (...args) => {
            postCalls.push(args);
            return create.promise;
        };
        __formData = {
            title: '  新笔记  ',
            category: '  学习  ',
            tags: '阅读, 阅读，READING',
            related_items: 'task/1, task/1，event/2',
            content: '正文',
            ignored: '不得透传',
        };
        const firstCreate = nodes.get('#note-modal-save').onclick();
        const secondCreate = nodes.get('#note-modal-save').onclick();
        assert.equal(postCalls.length, 1);
        create.resolve({ data: {} });
        await Promise.all([firstCreate, secondCreate]);
        const [createPath, createPayload] = postCalls[0];
        assert.equal(createPath, '/items');
        assert.deepEqual(createPayload, {
            type: 'note',
            title: '新笔记',
            category: '学习',
            tags: ['阅读', 'READING'],
            related_items: ['task/1', 'event/2'],
            references: [
                { kind: 'item', id: 'task/1' },
                { kind: 'item', id: 'event/2' },
            ],
            content: '正文',
        });
        assert.ok(!('ignored' in createPayload));
        assert.equal(__dispatchedEvents.length, 1);

        nodes = makeFormModal(true);
        __formData = {
            title: '更新后', category: '', tags: '', related_items: '', content: '新正文',
        };
        const putCalls = [];
        __api.put = async (...args) => { putCalls.push(args); return { data: {} }; };
        const view = new Map(['#note-close', '#note-edit', '#note-delete'].map(id => [id, __makeControl()]));
        const form = __modalContent;
        __modalContent = { querySelector: selector => view.get(selector) || null };
        client.openNoteViewModal({ id: 'note/a b?', title: '旧标题', version: 7 });
        __modalContent = form;
        view.get('#note-edit').onclick();
        await nodes.get('#note-modal-save').onclick();
        assert.equal(putCalls[0][0], '/items/note%2Fa%20b%3F');
        assert.equal(putCalls[0][1].title, '更新后');
        assert.equal(putCalls[0][1].version, 7);
        assert.equal(__dispatchedEvents.length, 2);
        """
    )
