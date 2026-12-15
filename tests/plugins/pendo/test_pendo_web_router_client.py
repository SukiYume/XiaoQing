"""Pendo Web hash 路由的解析、订阅和异步页面生命周期。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Final

import pytest

from plugins.pendo.web.api.widget import build_widget_calendar
from tests.helpers import REPOSITORY_ROOT
from tests.helpers.node_esm import assert_node_esm_contract
from tests.helpers.pendo_test_support import insert_item

ROOT           : Final = REPOSITORY_ROOT
STATIC_JS      : Final = ROOT / "plugins" / "pendo" / "web" / "static" / "js"
ROUTER_CLIENT  : Final = STATIC_JS / "router.js"
MODAL_CLIENT   : Final = STATIC_JS / "components" / "modal.js"
TIMEZONE_CLIENT: Final = STATIC_JS / "utils" / "timezone.js"

ROUTER_SETUP: Final = r"""
    globalThis.__state = {
        errors: [],
        listenerCounts: {},
    };
    globalThis.window = {
        location: { hash: '' },
        listeners: {},
        addEventListener(type, callback) {
            __state.listenerCounts[type] = (__state.listenerCounts[type] || 0) + 1;
            this.listeners[type] = callback;
        },
    };
    globalThis.console.error = (...args) => {
        __state.errors.push(args.map((value) => String(value)).join(' '));
    };
    globalThis.__timeZoneLoads = 0;
    globalThis.__createContainer = () => {
        let html = '';
        let children = [];
        const retry = { onclick: null };
        return {
            dataset: {},
            get innerHTML() { return children.length ? children.map(child => child.innerHTML).join('') : html; },
            set innerHTML(value) { html = value; children = []; },
            replaceChildren(...nodes) { children = nodes; html = ''; },
            querySelector(selector) { return selector === '#route-retry' && html.includes('route-retry') ? retry : null; },
        };
    };
    globalThis.document = { createElement: () => __createContainer() };
    globalThis.__fetchUserTimeZone = async () => {
        __timeZoneLoads += 1;
        return 'Asia/Shanghai';
    };
"""


def _run_router_client(script: str) -> None:
    """在最小浏览器桩上执行真实路由模块。"""

    assert_node_esm_contract(
        ROUTER_CLIENT,
        script,
        cwd     = ROOT,
        setup   = ROUTER_SETUP,
        imports = {
            "./utils/timezone.js": "export const fetchUserTimeZone = globalThis.__fetchUserTimeZone;"
        },
    )


def test_router_parses_hashes_and_builds_navigation_targets():
    """空路由、标准路由和无斜线 hash 都应稳定解析出页面和查询参数。"""

    _run_router_client(
        r"""
        const entered = [];
        for (const name of ['dashboard', 'tasks']) {
            client.registerRoute(name, async () => ({
                onRouteEnter(params) { entered.push([name, Object.fromEntries(params)]); },
                render() {},
            }));
        }
        for (const hash of ['', '#/tasks?q=a+b&tag=x', '#tasks?x=1', '#/?from=empty']) {
            window.location.hash = hash;
            await client.init(__createContainer());
        }
        assert.deepEqual(entered, [
            ['dashboard', {}],
            ['tasks', { q: 'a b', tag: 'x' }],
            ['tasks', { x: '1' }],
            ['dashboard', { from: 'empty' }],
        ]);

        client.navigate('search?q=%E6%B5%8B%E8%AF%95');
        assert.equal(window.location.hash, '#/search?q=%E6%B5%8B%E8%AF%95');
        """
    )


def test_router_isolates_async_pages_and_only_loads_the_latest_route():
    """快速连续跳转时旧页只清理一次，中间页不装载，最终页独占内容区。"""

    _run_router_client(
        r"""
        const calls = { slowDestroy: 0, middleLoad: 0, fastLoad: 0 };
        const order = [];
        let releaseSlow;
        let markSlowStarted;
        const slowStarted = new Promise((resolve) => { markSlowStarted = resolve; });
        const slowRelease = new Promise((resolve) => { releaseSlow = resolve; });

        client.registerRoute('slow', async () => ({
            async render(container) {
                container.innerHTML = 'slow-started';
                markSlowStarted();
                await slowRelease;
                container.innerHTML = 'slow-finished';
            },
            destroy() { calls.slowDestroy += 1; },
        }));
        client.registerRoute('middle', async () => {
            calls.middleLoad += 1;
            return { render(container) { container.innerHTML = 'middle'; } };
        });
        client.registerRoute('fast', async () => {
            calls.fastLoad += 1;
            return {
                async onRouteEnter(params) {
                    order.push(`enter:${params.get('source')}`);
                    await Promise.resolve();
                    order.push('entered');
                },
                render(container) {
                    order.push('render');
                    container.innerHTML = 'fast';
                },
            };
        });

        const container = __createContainer();
        window.location.hash = '#/slow';
        const initialNavigation = client.init(container);
        await slowStarted;

        window.location.hash = '#/middle';
        const middleNavigation = window.listeners.hashchange();
        assert.equal(calls.slowDestroy, 1);
        assert.match(container.innerHTML, /加载中/);

        window.location.hash = '#/fast?source=latest';
        const fastNavigation = window.listeners.hashchange();
        await fastNavigation;
        assert.equal(container.innerHTML, 'fast');
        releaseSlow();
        await Promise.all([initialNavigation, middleNavigation, fastNavigation]);

        assert.equal(calls.slowDestroy, 1);
        assert.equal(calls.middleLoad, 0);
        assert.equal(calls.fastLoad, 1);
        assert.deepEqual(order, ['enter:latest', 'entered', 'render']);
        assert.equal(container.innerHTML, 'fast');
        """
    )


def test_router_escapes_errors_cleans_pages_and_recovers_a_rejected_queue():
    """未知页与失败页应安全呈现；一次意外队列拒绝后仍可继续导航。"""

    _run_router_client(
        r"""
        window.location.hash = '#/missing';
        const initialContainer = __createContainer();
        await client.init(initialContainer);
        assert.match(initialContainer.innerHTML, /页面不存在/);

        let destroyCount = 0;
        client.registerRoute('broken', async () => ({
            render() { throw new Error('<bad>'); },
            destroy() { destroyCount += 1; },
        }));

        let brittleHtml = '';
        let rejectErrorMarkup = true;
        const brittleContainer = {
            replaceChildren(child) { brittleHtml = child.innerHTML; },
            get innerHTML() { return brittleHtml; },
            set innerHTML(value) {
                if (rejectErrorMarkup && value.includes('error-state')) {
                    rejectErrorMarkup = false;
                    throw new Error('container failed');
                }
                brittleHtml = value;
            },
        };
        window.location.hash = '#/broken';
        await assert.rejects(client.init(brittleContainer), /container failed/);
        assert.equal(destroyCount, 1);

        const recoveredContainer = __createContainer();
        await client.init(recoveredContainer);
        assert.equal(destroyCount, 2);
        assert.match(recoveredContainer.innerHTML, /加载失败：&lt;bad&gt;/);
        assert.ok(!recoveredContainer.innerHTML.includes('加载失败：<bad>'));

        client.registerRoute('noisy', async () => ({
            render(container) { container.innerHTML = 'noisy'; },
            destroy() { throw new Error('destroy failed'); },
        }));
        client.registerRoute('safe', async () => ({
            render(container) { container.innerHTML = 'safe'; },
        }));
        window.location.hash = '#/noisy';
        await window.listeners.hashchange();
        window.location.hash = '#/safe';
        await window.listeners.hashchange();

        assert.equal(recoveredContainer.innerHTML, 'safe');
        assert.ok(__state.errors.some((message) => message.includes('页面加载失败')));
        assert.ok(__state.errors.some((message) => message.includes('页面清理失败')));
        """
    )


def test_router_failed_load_has_a_retry_and_settings_owns_its_loading_state():
    """首次加载故障提供重试；设置页独立管理读取和错误态。"""
    _run_router_client(
        r"""
        const root = __createContainer();
        let attempts = 0;
        client.registerRoute('recover', async () => {
            if (++attempts === 1) throw new Error('temporary failure');
            return { render(container) { container.innerHTML = 'ready'; } };
        });
        window.location.hash = '#/recover';
        await client.init(root);
        assert.match(root.innerHTML, /temporary failure/);
        await root.querySelector('#route-retry').onclick();
        assert.equal(root.innerHTML, 'ready');
        const previousLoads = __timeZoneLoads;
        client.registerRoute('settings', async () => ({
            render(container) { container.innerHTML = 'settings form'; },
        }));
        window.location.hash = '#/settings';
        await window.listeners.hashchange();
        assert.equal(root.innerHTML, 'settings form');
        assert.equal(__timeZoneLoads, previousLoads);
        """
    )


MODAL_SETUP: Final = r"""
    globalThis.__state = { templateHtml: [], errors: [] };
    globalThis.console.error = (...args) => {
        __state.errors.push(args.map((value) => String(value)).join(' '));
    };

    class FakeClassList {
        constructor() { this.values = new Set(); }
        add(...names) { names.forEach((name) => this.values.add(name)); }
        remove(...names) { names.forEach((name) => this.values.delete(name)); }
        contains(name) { return this.values.has(name); }
    }

    class FakeNode {
        constructor() {
            this.parentElement = null;
            this.isConnected = false;
        }
    }

    const connectTree = (node, connected) => {
        node.isConnected = connected;
        for (const child of node.children || []) connectTree(child, connected);
    };

    const parseButtons = (html) => {
        const fragment = { isFragment: true, children: [] };
        const pattern = /<button\b([^>]*)>([\s\S]*?)<\/button>/gi;
        for (const match of html.matchAll(pattern)) {
            const button = new FakeElement('button');
            const attrs = match[1];
            button.id = attrs.match(/\bid="([^"]*)"/)?.[1] || '';
            button.className = attrs.match(/\bclass="([^"]*)"/)?.[1] || '';
            button.type = attrs.match(/\btype="([^"]*)"/)?.[1] || '';
            button.textContent = match[2].replace(/<[^>]*>/g, '');
            fragment.children.push(button);
        }
        return fragment;
    };

    class FakeElement extends FakeNode {
        constructor(tagName = 'div') {
            super();
            this.tagName = String(tagName).toLowerCase();
            this.children = [];
            this.style = {};
            this.className = '';
            this.classList = new FakeClassList();
            this.textContent = '';
            this.id = '';
            this.type = '';
            this.disabled = false;
            this.hidden = false;
            this.attributes = new Map();
            this.onclick = null;
            this.focusCount = 0;
            this._innerHTML = '';
            if (this.tagName === 'template') {
                this.content = { cloneNode: () => parseButtons(this._innerHTML) };
            }
        }
        set innerHTML(value) {
            this._innerHTML = String(value);
            if (this.tagName === 'template') __state.templateHtml.push(this._innerHTML);
        }
        get innerHTML() { return this._innerHTML; }
        append(...nodes) { nodes.forEach((node) => this.appendChild(node)); }
        appendChild(node) {
            if (node?.isFragment) {
                for (const child of node.children) this.appendChild(child);
                return node;
            }
            node.parentElement = this;
            this.children.push(node);
            connectTree(node, this.isConnected);
            return node;
        }
        replaceChildren(...nodes) {
            for (const child of this.children) connectTree(child, false);
            this.children = [];
            this.append(...nodes);
        }
        setAttribute(name, value) { this.attributes.set(name, String(value)); }
        getAttribute(name) { return this.attributes.get(name) ?? null; }
        removeAttribute(name) { this.attributes.delete(name); }
        matches(selector) {
            if (selector.startsWith('#')) return this.id === selector.slice(1);
            if (selector.startsWith('.')) {
                return this.className.split(/\s+/).includes(selector.slice(1));
            }
            return false;
        }
        descendants() {
            const result = [];
            const visit = (node) => {
                for (const child of node.children) {
                    result.push(child);
                    visit(child);
                }
            };
            visit(this);
            return result;
        }
        querySelector(selector) {
            return this.descendants().find((node) => node.matches(selector)) || null;
        }
        querySelectorAll(selector) {
            const nodes = this.descendants();
            if (selector.includes('button:not([disabled])')) {
                const focusableTags = new Set(['button', 'a', 'input', 'select', 'textarea']);
                return nodes.filter((node) =>
                    !node.disabled
                    && !node.hidden
                    && (focusableTags.has(node.tagName)
                        || (node.getAttribute('tabindex') !== null
                            && node.getAttribute('tabindex') !== '-1')),
                );
            }
            return nodes.filter((node) => node.matches(selector));
        }
        focus() {
            this.focusCount += 1;
            document.activeElement = this;
        }
        click(target = this) { return this.onclick?.({ target }); }
    }

    const listeners = new Map();
    const overlay = new FakeElement('div');
    overlay.id = 'modal-overlay';
    overlay.style.display = 'none';
    const content = new FakeElement('div');
    content.id = 'modal-content';
    overlay.appendChild(content);
    connectTree(overlay, true);
    const documentBody = new FakeElement('body');
    connectTree(documentBody, true);
    const trigger = new FakeElement('button');
    trigger.id = 'trigger';
    connectTree(trigger, true);

    globalThis.document = {
        body: documentBody,
        activeElement: trigger,
        createElement: (tagName) => new FakeElement(tagName),
        getElementById(id) {
            if (id === 'modal-overlay') return overlay;
            if (id === 'modal-content') return content;
            return null;
        },
        addEventListener(type, callback) {
            if (!listeners.has(type)) listeners.set(type, new Set());
            listeners.get(type).add(callback);
        },
        removeEventListener(type, callback) { listeners.get(type)?.delete(callback); },
        emit(type, init = {}) {
            const event = {
                key: init.key,
                shiftKey: Boolean(init.shiftKey),
                isComposing: Boolean(init.isComposing),
                defaultPrevented: Boolean(init.defaultPrevented),
                preventDefault() { this.defaultPrevented = true; },
            };
            for (const callback of [...(listeners.get(type) || [])]) callback(event);
            return event;
        },
        listenerCount(type) { return listeners.get(type)?.size || 0; },
    };
    globalThis.Node = FakeNode;
    globalThis.__FakeElement = FakeElement;
    globalThis.__overlay = overlay;
    globalThis.__content = content;
    globalThis.__trigger = trigger;
"""


def _run_modal_client(script: str) -> None:
    """在最小 DOM 桩中执行模态框真实 ESM 模块。"""

    assert_node_esm_contract(MODAL_CLIENT, script, cwd=ROOT, setup=MODAL_SETUP)


def test_old_modal_completion_preserves_new_instance_and_consumed_escape():
    _run_modal_client(r"""
        const footer  = { footer: client.safeHtml('<button type="button">保存</button>') };
        const oldForm = client.showModal('旧表单', client.safeHtml('<p>旧草稿</p>'), footer);
        client.closeModal(oldForm);
        const newForm = client.showModal('新表单', client.safeHtml('<p>新草稿</p>'), footer);
        client.closeModal(oldForm);
        assert.equal(newForm.isConnected, true);
        assert.equal(__overlay.style.display, 'flex');
        document.emit('keydown', { key: 'Escape', defaultPrevented: true });
        assert.equal(newForm.isConnected, true);
        client.closeModal(newForm);
        assert.equal(__overlay.style.display, 'none');
    """)


def test_confirm_modal_settles_once_and_escapes_all_visible_values():
    """确认、取消和 Escape 应各自只结算一次，HTML 中的文案必须转义。"""

    _run_modal_client(
        r"""
        const attack = '</p><script>bad()</script>';
        const cancelled = client.showConfirmModal({
            title: attack,
            message: attack,
            cancelText: attack,
            confirmText: attack,
        });
        assert.equal(__content.querySelector('#modal-title').textContent, attack);
        const cancelButton = __content.querySelector('#confirm-cancel');
        assert.equal(cancelButton.type, 'button');
        cancelButton.click();
        cancelButton.click();
        assert.equal(await cancelled, false);

        const generatedHtml = __state.templateHtml.join('\n');
        assert.ok(generatedHtml.includes('&lt;/p&gt;&lt;script&gt;bad()&lt;/script&gt;'));
        assert.ok(!generatedHtml.includes('<script>'));
        assert.ok(!generatedHtml.includes('style='));

        const confirmed = client.showConfirmModal({ title: '删除', message: '确定吗', confirmText: '删除' });
        __content.querySelector('#confirm-ok').click();
        assert.equal(await confirmed, true);

        const escaped = client.showConfirmModal({ title: '删除', message: '确定吗', confirmText: '删除' });
        document.emit('keydown', { key: 'Escape' });
        assert.equal(await escaped, false);
        """
    )


def _run_timezone_client(script: str) -> None:
    """浏览器在洛杉矶时区，当前时刻固定为 2026-05-01T16:30:00Z，用户设置是上海。"""

    assert_node_esm_contract(
        TIMEZONE_CLIENT,
        script,
        cwd     = ROOT,
        imports = {"../api.js": "export const api = globalThis.__api;"},
        setup   = (
            "process.env.TZ = 'America/Los_Angeles';\n"
            "const RealDate = Date, NOW = RealDate.parse('2026-05-01T16:30:00Z');\n"
            "globalThis.Date = class extends RealDate {\n"
            "    constructor(...args) { super(...(args.length ? args : [NOW])); }\n"
            "    static now() { return NOW; }\n"
            "};\n"
            "globalThis.__api = { get: async () => "
            "({ data: { timezone: 'Asia/Shanghai' } }) };"
        ),
    )


def test_timezone_client_reads_now_in_the_configured_zone_not_the_browser_zone():
    """“现在”和“今天”按设置里的时区取，改了时区立即按新时区取。"""

    _run_timezone_client(
        r"""
        await client.fetchUserTimeZone();
        assert.equal(client.nowInUserTimeZone(), '2026-05-02T00:30');
        assert.equal(client.todayInUserTimeZone(), '2026-05-02');
        client.setUserTimeZone('America/New_York');
        assert.equal(client.nowInUserTimeZone(), '2026-05-01T12:30');
        assert.throws(() => client.setUserTimeZone('Not/A_Zone'), RangeError);
        """
    )


def test_timezone_client_formats_api_times_and_returns_unchanged_form_times_verbatim():
    """接口时间直接截取日期和钟点；表单里没改的时间换回接口原值，新输入的是墙钟时间。"""

    _run_timezone_client(
        r"""
        const original = '2026-11-01T01:30:45-04:00';
        assert.equal(client.formatDateTime(original), '2026-11-01 01:30');
        assert.equal(client.formatMonthDay(original), '11/1');
        assert.equal(client.formatMonthDay('2026-05-09'), '5/9');
        assert.equal(client.toFormTime(original), '2026-11-01T01:30');
        assert.equal(client.toFormTime(null), '');

        assert.equal(client.fromFormTime('2026-11-01T01:30', original), original);
        assert.equal(client.fromFormTime(' 2026-11-01 01:30 ', original), original);
        assert.equal(client.fromFormTime('2026-11-01 01:31', original), '2026-11-01T01:31');
        assert.equal(client.fromFormTime('2026-11-01T01:31:05'), '2026-11-01T01:31:05');
        for (const text of ['', '2026-02-30T10:00', '2026-05-01T24:00', '2026-05-01T9:00', '明天 9 点']) {
            assert.equal(client.fromFormTime(text, original), '', text);
        }
        """
    )


def test_widget_preserves_the_configured_timezone_instant(db):
    db.update_user_settings("u", {"timezone": "Asia/Shanghai"})
    insert_item(db, "u", "event", "凌晨", start_time="2030-01-02T01:00:00+08:00")
    item = build_widget_calendar(db, "u", start_date="2030-01-02", end_date="2030-01-02")["items"][
        0
    ]
    assert (
        datetime.fromisoformat(item["start_time"]).astimezone(UTC).isoformat()
        == "2030-01-01T17:00:00+00:00"
    )


@pytest.mark.parametrize("offset", ["-07:00", "-08:00"])
def test_widget_preserves_each_dst_overlap_instant(db, offset):
    """夏令时回拨当天两次相同墙钟分别同步到原始真实时刻。"""
    db.update_user_settings("u", {"timezone": "America/Los_Angeles"})
    start = f"2026-11-01T01:30:00{offset}"
    end   = f"2026-11-01T01:45:00{offset}"
    insert_item(db, "u", "event", "重复墙钟", start_time=start, end_time=end)
    item = build_widget_calendar(db, "u", start_date="2026-11-01", end_date="2026-11-01")["items"][
        0
    ]
    assert item["start_time"] == start
    assert item["end_time"] == end
