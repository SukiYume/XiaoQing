"""Pendo Web 待办页的数据边界、写操作与异步生命周期。"""

from __future__ import annotations

from typing import Final

from tests.helpers.paths import REPOSITORY_ROOT
from tests.helpers.pendo_client_source import FORM_MODULE, assert_pendo_page

ROOT        : Final = REPOSITORY_ROOT
TASKS_CLIENT: Final = ROOT / "plugins" / "pendo" / "web" / "static" / "js" / "pages" / "tasks.js"
TASKS_SETUP : Final = r"""
    globalThis.__apiCalls = [];
    globalThis.__apiHandlers = {
        get: async () => ({ data: { all_tasks: [] } }),
        put: async () => ({ data: {} }),
        post: async () => ({ data: {} }),
        delete: async () => ({ data: {} }),
    };
    globalThis.__api = Object.fromEntries(
        ['get', 'put', 'post', 'delete'].map((method) => [method, async (...args) => {
            __apiCalls.push({ method, args });
            return __apiHandlers[method](...args);
        }]),
    );
    globalThis.__toastCalls = [];
    globalThis.__events = [];
    globalThis.__selectHandlers = {};
    globalThis.__unsubscribeCount = 0;
    globalThis.__modalCalls = [];
    globalThis.__closeModalCount = 0;
    globalThis.__modalContent = null;
    globalThis.__formData = {};
    globalThis.__confirmResult = true;

    globalThis.CustomEvent = class CustomEvent {
        constructor(type, options = {}) {
            this.type = type;
            this.detail = options.detail;
        }
    };
    globalThis.window = {
        dispatchEvent(event) {
            __events.push(event);
            return true;
        },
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
    globalThis.__makeButton = (extra = {}) => ({
        disabled: false,
        isConnected: true,
        dataset: {},
        attributes: {},
        _listeners: {},
        addEventListener(type, listener) { this._listeners[type] = listener; },
        click() { return this._listeners.click?.({ target: this, stopPropagation() {} }); },
        setAttribute(name, value) { this.attributes[name] = String(value); },
        removeAttribute(name) { delete this.attributes[name]; },
        getAttribute(name) { return this.attributes[name] ?? null; },
        ...extra,
    });
    globalThis.__makeRoot = ({ nodes = {}, lists = {} } = {}) => ({
        innerHTML: '',
        onclick: null,
        querySelector(selector) { return nodes[selector] || null; },
        querySelectorAll(selector) { return lists[selector] || []; },
    });
"""


def _run_tasks_client(script: str) -> None:
    assert_pendo_page(
        TASKS_CLIENT,
        script,
        TASKS_SETUP,
        {
            "../components/form.js"         : FORM_MODULE,
            "../components/custom_select.js": """
            export const renderCustomSelect = () => '';
            export const initCustomSelects = (_root, callbacks) => { globalThis.__selectHandlers = callbacks; };
        """,
        },
    )


def test_tasks_list_keeps_full_history_and_combines_filters() -> None:
    """两种视图均展示完整历史，日期、分类、状态和搜索共同筛选。"""

    _run_tasks_client(
        r"""
        const today = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai' }).format(new Date());
        const tasks = Array.from({ length: 24 }, (_, index) => ({
            id: `history-${index}`,
            title: `历史任务-${index}`,
            status: index % 2 ? 'cancelled' : 'done',
            category: index < 20 ? '工作' : '生活',
            plan_date: index < 18 ? today : '2000-04-01',
            updated_at: `2026-05-${String(index + 1).padStart(2, '0')}T00:00:00Z`,
        }));
        const root = __makeRoot();
        __apiHandlers.get = async () => ({ data: { all_tasks: tasks } });
        client.render(root);
        await new Promise(resolve => setImmediate(resolve));
        for (const task of tasks) assert.ok(root.innerHTML.includes(task.title));
        assert.ok(root.innerHTML.includes('24 项匹配'));
        assert.ok(root.innerHTML.includes('已结束'));
        __selectHandlers['tasks-filter-category']('工作');
        __selectHandlers['tasks-filter-plan']('today');
        __selectHandlers['tasks-filter-status']('done');
        assert.ok(root.innerHTML.includes('9 项匹配'));
        assert.ok(root.innerHTML.includes('历史任务-0'));
        assert.ok(!root.innerHTML.includes('历史任务-18'));
        assert.ok(!root.innerHTML.includes('历史任务-23'));

        """
    )


def test_tasks_modal_blocks_duplicate_save_and_drops_unknown_fields() -> None:
    """保存按钮在请求期间必须锁定，提交载荷不能夹带表单外字段。"""

    _run_tasks_client(
        r"""
        const save = __makeButton();
        const cancel = __makeButton();
        const form = {};
        __modalContent = __makeRoot({ nodes: {
            '#task-save': save,
            '#task-cancel': cancel,
            '#task-form': form,
        } });
        __formData = {
            title: ' 新任务 ', content: ' 内容 ', category: '', status: 'open', priority: '2',
            plan_date: '2026-05-21', deadline_at: '', injected: 'drop-me',
        };
        const deferred = __deferred();
        __apiHandlers.post = () => deferred.promise;

        await client.openTaskModal();
        const first = save.click();
        const duplicate = save.click();
        await duplicate;
        assert.equal(save.disabled, true);
        assert.equal(__apiCalls.length, 1);
        assert.deepEqual(__apiCalls[0], {
            method: 'post',
            args: ['/items', {
                type: 'task', title: '新任务', content: '内容', category: '未分类',
                status: 'open', priority: 2, plan_date: '2026-05-21', deadline_at: null,
            }],
        });
        deferred.resolve({ data: { id: 'new' } });
        await first;
        assert.equal(__closeModalCount, 1);
        assert.equal(__events.length, 1);
        assert.equal(save.disabled, false);
        """
    )


def test_tasks_closed_board_drop_preserves_cancelled_status() -> None:
    """取消任务拖回已结束栏不得被悄悄改成完成，拖回未完成栏才应恢复。"""

    _run_tasks_client(
        r"""
        const makeZone = (column) => ({
            dataset: { col: column },
            listeners: {},
            classList: { add() {}, remove() {} },
            contains() { return false; },
            addEventListener(type, listener) { this.listeners[type] = listener; },
        });
        const closedZone = makeZone('closed');
        const openZone = makeZone('open');
        const board = __makeButton({ dataset: { view: 'board' } });
        const root = __makeRoot({ lists: {
            '[data-view]': [board],
            '.tasks-board-card': [],
            '.tasks-board-list': [closedZone, openZone],
        } });
        __apiHandlers.get = async () => ({ data: { all_tasks: [{
            id: 'cancelled', title: '已取消', status: 'cancelled', version: 3,
        }] } });
        client.render(root);
        await new Promise(resolve => setImmediate(resolve));
        board.onclick();
        __apiCalls.length = 0;
        const event = {
            preventDefault() {},
            dataTransfer: { getData: () => 'cancelled' },
        };

        await closedZone.listeners.drop(event);
        assert.equal(__apiCalls.length, 0);

        await openZone.listeners.drop(event);
        assert.equal(__apiCalls.length, 1);
        assert.deepEqual(__apiCalls[0], {
            method: 'put', args: ['/items/cancelled', { status: 'open', version: 3 }],
        });
        """
    )


def test_tasks_latest_load_wins_and_destroy_ignores_late_response() -> None:
    """并发刷新必须以后发请求为准，销毁后的响应不得重新写回页面。"""

    _run_tasks_client(
        r"""
        const first = __deferred();
        const second = __deferred();
        let requestIndex = 0;
        __apiHandlers.get = () => (++requestIndex === 1 ? first.promise : second.promise);
        const root = __makeRoot();
        client.render(root);
        const secondLoad = __dataChangeCallback();
        second.resolve({ data: { all_tasks: [{ id: 'newer', title: '新响应' }] } });
        await secondLoad;
        first.resolve({ data: { all_tasks: [{ id: 'older', title: '旧响应' }] } });
        await new Promise(resolve => setImmediate(resolve));
        assert.ok(root.innerHTML.includes('新响应'));
        assert.ok(!root.innerHTML.includes('旧响应'));

        const late = __deferred();
        __apiHandlers.get = () => late.promise;
        const pending = __dataChangeCallback();
        client.destroy();
        root.innerHTML = '另一个页面';
        late.resolve({ data: { all_tasks: [{ id: 'late' }] } });
        await pending;
        assert.equal(root.innerHTML, '另一个页面');
        """
    )


def test_tasks_render_starts_one_request_and_initial_failure_is_retryable() -> None:
    """首次挂载只请求一次；加载失败必须显示转义后的可重试错误态。"""

    _run_tasks_client(
        r"""
        __apiHandlers.get = async () => { throw new Error('<network>'); };
        const retry = __makeButton();
        const root = __makeRoot({ nodes: { '#tasks-retry': retry } });
        client.render(root);
        await __flushPromises();
        assert.equal(__apiCalls.filter((call) => call.method === 'get').length, 1);
        assert.equal(typeof __dataChangeCallback, 'function');
        assert.ok(root.innerHTML.includes('role="alert"'));
        assert.ok(root.innerHTML.includes('&lt;network&gt;'));
        assert.ok(!root.innerHTML.includes('<network>'));
        assert.equal(__toastCalls.length, 1);
        assert.equal(typeof retry._listeners.click, 'function');

        client.destroy();
        assert.equal(__unsubscribeCount, 1);
        """
    )
