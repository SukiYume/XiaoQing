"""Pendo 迁移页面的范围、备份导入导出与请求生命周期。"""

from __future__ import annotations

from typing import Final

from tests.helpers import REPOSITORY_ROOT
from tests.helpers.node_esm import FORM_MODULE, assert_pendo_page

TRANSFER = REPOSITORY_ROOT / "plugins/pendo/web/static/js/pages/transfer.js"

SETUP = r"""
    globalThis.calls = [];
    globalThis.handlers = {};
    function request(method, ...args) {
        calls.push({ method, args });
        return handlers[method](...args);
    }
    globalThis.__api = {
        get: (...args) => request('get', ...args),
        post: (...args) => request('post', ...args),
    };
    globalThis.__toastCalls = [];
    globalThis.download = (...args) => request('download', ...args);
    globalThis.upload = (...args) => request('upload', ...args);
    globalThis.nodes = new Map();
    globalThis.node = selector => {
        if (!nodes.has(selector)) nodes.set(selector, {
            dataset: {}, addEventListener(type, listener) { this[type] = listener; }
        });
        return nodes.get(selector);
    };
    globalThis.tabs = ['export', 'import', 'history'].map(transferTab => ({dataset: {transferTab}}));
    globalThis.custom = {dataset: {exportPreset: 'custom'}};
    globalThis.root = {
        innerHTML: '',
        querySelector: node,
        querySelectorAll(selector) {
            if (selector === '[data-transfer-tab]') return tabs;
            if (selector === '[data-export-preset]') return [custom];
            return [];
        },
    };
    globalThis.beginImport = (client, name = 'backup.pendo.zip') => {
        client.render(root);
        tabs[1].onclick();
        const input = node('#transfer-file-input');
        input.files = [{ name }];
        input.onchange();
        return input;
    };
    globalThis.nextTurn = () => new Promise(resolve => setImmediate(resolve));
"""


def run_transfer(script: str) -> None:
    assert_pendo_page(
        TRANSFER,
        script,
        SETUP,
        {
            "../api.js": """
            export const api = globalThis.__api, apiDownload = globalThis.download, apiUpload = globalThis.upload;
        """
        },
    )


def test_transfer_export_validates_dates_and_previews_selected_range():
    run_transfer(
        """
        client.render(root);
        custom.onclick();
        const start = node('#transfer-export-start'), end = node('#transfer-export-end');
        const preview = node('#btn-transfer-preview');
        start.value = '2026-02-30'; start.oninput();
        end.value = '2026-03-01'; end.oninput();
        await preview.click();
        assert.match(__toastCalls.at(-1)[0], /有效日期/);
        start.value = '2026-03-02'; start.oninput();
        await preview.click();
        assert.match(__toastCalls.at(-1)[0], /开始日期不能晚于结束日期/);
        assert.equal(calls.length, 0);

        end.value = '2026-03-03'; end.oninput();
        let resolve;
        handlers.post = () => new Promise(done => { resolve = done; });
        const flight = preview.click();
        await preview.click();
        assert.deepEqual(calls.map(row => row.args), [['/transfer/export/preview', {
            selection: { types: ['event', 'task', 'ledger', 'note', 'diary'], preset: 'custom',
                start: '2026-03-02', end: '2026-03-03', timezone: 'Asia/Shanghai' },
        }]]);
        resolve({data: {selection: {types: ['task', 'event_collection'], start: null, end: null},
            counts: {task: 3, event_collection: 1}, total: 4, warnings: ['<warning>']}});
        await flight;
        assert.match(root.innerHTML, /transfer-summary-value">3</);
        assert.match(root.innerHTML, /&lt;warning&gt;/);
        """
    )


def test_transfer_download_releases_url_and_anchor_after_one_request():
    run_transfer(
        """
        const events = [];
        globalThis.document = {
            body: {appendChild: anchor => events.push(['append', anchor.download])},
            createElement: tag => ({
                click() { events.push([tag, this.href]); },
                remove() { events.push(['remove']); },
            }),
        };
        URL.createObjectURL = blob => { events.push(['create', blob]); return 'blob:export'; };
        URL.revokeObjectURL = url => events.push(['revoke', url]);
        let resolve;
        handlers.download = () => new Promise(done => { resolve = done; });
        client.render(root);
        const button = node('#btn-transfer-download');
        const flight = button.click();
        await button.click();
        assert.deepEqual(calls.map(row => row.args[0]), ['/transfer/export/download']);
        resolve({ blob: 'packed', filename: 'safe.pendo.zip' });
        await flight;
        assert.deepEqual(events, [['create','packed'], ['append','safe.pendo.zip'],
            ['a','blob:export'], ['remove'], ['revoke','blob:export']]);
        assert.match(root.innerHTML, /aria-busy="false"/);
        """
    )


def test_transfer_import_reselection_and_confirmed_write():
    run_transfer(
        r"""
        const input = beginImport(client, 'same\r\nfile.pendo.zip');
        const inspect = node('#btn-transfer-inspect'), execute = node('#btn-transfer-execute');
        let resolve;
        handlers.upload = () => new Promise(done => { resolve = done; });
        const old = inspect.click();
        await inspect.click();
        input.onchange();
        resolve({ data: { samples: [{type: 'task', id: 'old', title: 'obsolete'}] } });
        await old;
        assert.doesNotMatch(root.innerHTML, /obsolete/);
        assert.deepEqual(__toastCalls, []);

        handlers.upload = () => ({ data: {
            summary: {types: ['task'], files: 1},
            counts: {valid: 1, errors: 0, total_samples: 1}, errors: [],
            samples: [{type:'task', id: 'record-id', title: '<sample>'}],
        }});
        await inspect.click();
        assert.match(root.innerHTML, /&lt;sample&gt;/);
        assert.equal(calls.length, 2);
        assert.deepEqual(calls.at(-1).args, ['/transfer/import/inspect', input.files[0], {
            'Content-Type': 'application/zip', 'X-Transfer-Filename': 'same__file.pendo.zip',
        }]);

        handlers.upload = () => new Promise(done => { resolve = done; });
        const write = execute.click();
        await execute.click();
        assert.equal(calls.length, 3);
        const [path, file, headers] = calls.at(-1).args;
        assert.equal(path, '/transfer/import/execute');
        assert.equal(file, input.files[0]);
        assert.deepEqual(JSON.parse(headers['X-Transfer-Options']), {
            types: ['task'], invalid_policy: 'abort',
        });
        const rows = Array.from({length: 151}, (_, i) => ({type: 'task', id: '<id>', title: '<title>', reason: '已存在' + i}));
        resolve({data: {results: {inserted: 0, skipped: rows.length, failed: 0},
            details: {inserted: [], skipped: rows, failed: []}}});
        await write;
        assert.match(root.innerHTML, /导入已完成/);
        assert.match(root.innerHTML, /跳过 151 条/);
        assert.match(root.innerHTML, /另有 51 条明细未展开/);
        assert.equal((root.innerHTML.match(/已存在\d+/g) || []).length, 100);
        assert.match(root.innerHTML, /&lt;id&gt;.*&lt;title&gt;.*已存在/);

        input.onchange();
        handlers.upload = () => ({data: {summary: {types: ['task']}, counts: {valid: 0, errors: 2},
            samples: [], errors: [{code: 'duplicate_source_id', path: 'tasks.ndjson', line: 2, message: '重复 ID'}]}});
        await inspect.click();
        assert.match(root.innerHTML, /id="btn-transfer-execute" disabled/);
        assert.match(root.innerHTML, /请修正备份中重复的来源 ID/);
        """
    )


def test_transfer_history_ignores_response_after_leaving_page():
    run_transfer(
        """
        let resolve;
        handlers.get = () => new Promise(done => { resolve = done; });
        client.render(root);
        tabs[2].onclick(); tabs[0].onclick(); tabs[2].onclick();
        assert.deepEqual(calls.map(row => row.args), [['/transfer/logs', {limit: 50}]]);
        client.destroy();
        root.innerHTML = '下一页';
        resolve({ data: { logs: [{ action: 'import', filename: 'late.zip' }] } });
        await nextTurn();
        assert.equal(root.innerHTML, '下一页');
        assert.deepEqual(__toastCalls, []);
        """
    )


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
    globalThis.__note = (fields) => ({
        id: 'note-1', title: '', content: '', category: '', tags: [], references: [], related_items: [],
        ...fields,
    });
    globalThis.__click = { preventDefault() {} };
    globalThis.__makeRoot = ({ nodes = {}, lists = {} } = {}) => ({
        innerHTML: '',
        // 页面渲染的元素都在，没列出的给一个空控件
        querySelector(selector) { return (nodes[selector] ??= __makeControl()); },
        querySelectorAll(selector) { return lists[selector] || []; },
    });
"""


def _run_notes_client(script: str) -> None:
    assert_pendo_page(
        NOTES_CLIENT,
        script,
        NOTES_SETUP,
        {
            "../components/form.js"      : FORM_MODULE,
            "../components/pagination.js": "export const renderPagination = () => {};",
        },
    )


def test_note_view_escapes_content_and_deletes_once_with_encoded_id():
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

        client.openNoteViewModal(__note({
            id: 'note/a b?',
            title: '<script>标题</script>',
            content: '<img src=x onerror=alert(1)>',
            references: [{ id: 'task/1', type: 'task', title: '<b>关联</b>' }],
        }));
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
        """
    )


def test_note_form_validates_payload_and_prevents_duplicate_create_or_edit():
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
        await nodes.get('#note-modal-save').onclick(__click);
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
        const firstCreate = nodes.get('#note-modal-save').onclick(__click);
        const secondCreate = nodes.get('#note-modal-save').onclick(__click);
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
        client.openNoteViewModal(__note({ id: 'note/a b?', title: '旧标题', version: 7 }));
        __modalContent = form;
        view.get('#note-edit').onclick();
        await nodes.get('#note-modal-save').onclick(__click);
        assert.equal(putCalls[0][0], '/items/note%2Fa%20b%3F');
        assert.equal(putCalls[0][1].title, '更新后');
        assert.equal(putCalls[0][1].version, 7);
        assert.equal(__dispatchedEvents.length, 2);
        """
    )
