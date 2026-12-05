"""Pendo 迁移页面的范围、备份导入导出与请求生命周期。"""

from tests.helpers.paths import REPOSITORY_ROOT
from tests.helpers.pendo_client_source import assert_pendo_page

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


def test_transfer_export_validates_dates_and_previews_selected_range() -> None:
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
        resolve({data: {selection: {types:['task']}, counts: {task: '3.8'}, total: 999,
            warnings: ['<warning>']}});
        await flight;
        assert.match(root.innerHTML, /transfer-summary-value">3</);
        assert.match(root.innerHTML, /&lt;warning&gt;/);
        """
    )


def test_transfer_download_releases_url_and_anchor_after_one_request() -> None:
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


def test_transfer_import_reselection_and_confirmed_write() -> None:
    run_transfer(
        r"""
        const input = beginImport(client, 'same\r\nfile.pendo.zip');
        const inspect = node('#btn-transfer-inspect'), execute = node('#btn-transfer-execute');
        let resolve;
        handlers.upload = () => new Promise(done => { resolve = done; });
        const old = inspect.click();
        await inspect.click();
        input.onchange();
        resolve({ data: { warnings: ['obsolete'] } });
        await old;
        assert.doesNotMatch(root.innerHTML, /obsolete/);
        assert.deepEqual(__toastCalls, []);

        handlers.upload = () => ({ data: {
            summary: {types: ['task', 'unknown-type'], files: 1},
            counts: {valid: 1, errors: 0, total_samples: 1},
            warnings: ['<warning>'], samples: [{type:'task', id: 'record-id', title: '<sample>'}],
        }});
        await inspect.click();
        assert.match(root.innerHTML, /&lt;warning&gt;/);
        assert.match(root.innerHTML, /&lt;sample&gt;/);
        assert.doesNotMatch(root.innerHTML, /unknown-type/);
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
            types: ['task'], conflict_policy: 'isolate', invalid_policy: 'abort', force: false,
        });
        resolve({data: {summary: {types:['task']}, results: {inserted: 1},
            details: {inserted: [{type: 'task', id: '<id>', title: '<title>'}]}}});
        await write;
        assert.match(root.innerHTML, /导入已完成/);
        assert.match(root.innerHTML, /&lt;title&gt;/);
        """
    )


def test_transfer_sample_pagination_uses_initial_page_size() -> None:
    run_transfer(
        """
        beginImport(client);
        handlers.upload = () => ({ data: {
            summary: {types: ['task'], files: 1}, counts: {total_samples: 12},
            samples: [{type:'task', id: 'sample-1'}],
        }});
        await node('#btn-transfer-inspect').click();
        assert.match(root.innerHTML, /ID: sample-1</);
        handlers.upload = (_path, _file, headers) => {
            const page = Number(headers['X-Transfer-Page']);
            return {data: {samples: [{type: 'task', id: 'sample-' + (5 * (page - 1) + 1)}],
                page, page_size: 5, total: 12}};
        };
        for (const page of [2, 3]) {
            node('#btn-samples-next').click();
            await nextTurn();
            const [path, , headers] = calls.at(-1).args;
            assert.equal(path, '/transfer/import/samples');
            assert.equal(headers['X-Transfer-Page'], String(page));
            assert.equal(headers['X-Transfer-Page-Size'], '5');
            assert.ok(root.innerHTML.includes('ID: sample-' + (5 * (page - 1) + 1) + '<'));
            assert.ok(root.innerHTML.includes('第 ' + page + ' / 3 页'));
        }
        """
    )


def test_transfer_history_ignores_response_after_leaving_page() -> None:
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
