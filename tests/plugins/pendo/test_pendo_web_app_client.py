"""Pendo Web 浏览器入口的登录、路由和全局交互契约。"""

from __future__ import annotations

from typing import Final

import pytest

from tests.helpers.node_esm import assert_node_esm_contract
from tests.helpers.paths import REPOSITORY_ROOT

ROOT      : Final = REPOSITORY_ROOT
APP_CLIENT: Final = ROOT / "plugins" / "pendo" / "web" / "static" / "js" / "app.js"

APP_SETUP: Final = r"""
    globalThis.__state = {
        routes: [],
        routePath: 'tasks',
        routeChangeRegistrations: 0,
        exchangeCalls: [],
        errors: [],
        appended: [],
        renderOrder: [],
        scrollCalls: [],
        reduceMotion: false,
        replacedUrl: null,
        exchangeBehavior: async () => ({ ok: false, message: '登录失败' }),
        demoBehavior: async () => ({ ok: false, message: '演示失败' }),
        sessionBehavior: async () => ({ ok: false, message: '登录已失效' }),
    };

    class FakeStyle {
        constructor() {
            this.display = '';
            this.properties = {};
        }
        setProperty(name, value) { this.properties[name] = value; }
    }

    class FakeClassList {
        constructor() { this.values = new Set(); }
        contains(name) { return this.values.has(name); }
        toggle(name, force) {
            const enabled = force === undefined ? !this.values.has(name) : Boolean(force);
            if (enabled) this.values.add(name);
            else this.values.delete(name);
            return enabled;
        }
    }

    class FakeElement {
        constructor(id = '') {
            this.id = id;
            this.type = '';
            this.value = '';
            this.textContent = '';
            this.innerHTML = '';
            this.disabled = false;
            this.style = new FakeStyle();
            this.classList = new FakeClassList();
            this.attributes = {};
            this.listeners = {};
            this.focusCount = 0;
            this.onclick = null;
            this.onkeydown = null;
        }
        set innerHTML(value) { this.html = value; this.controls = {}; }
        get innerHTML() { return this.html; }
        addEventListener(type, callback) { this.listeners[type] = callback; }
        focus() { this.focusCount += 1; }
        setAttribute(name, value) { this.attributes[name] = value; }
        querySelector(selector) {
            this.controls ||= {};
            return this.controls[selector] ||= new FakeElement(selector);
        }
        remove() { __elements.delete(this.id); }
    }

    const elementIds = [
        'login-screen', 'app', 'login-btn', 'login-clear-btn', 'login-demo-btn',
        'token-input', 'login-error', 'login-helper', 'sidebar-container',
        'header-container', 'content',
    ];
    globalThis.__elements = new Map(elementIds.map((id) => [id, new FakeElement(id)]));
    const body = new FakeElement('body');
    body.appendChild = (element) => {
        __state.appended.push(element);
        __elements.set(element.id, element);
        return element;
    };
    globalThis.document = {
        title: 'Pendo Web',
        body,
        createElement: () => new FakeElement(),
        getElementById: (id) => __elements.get(id) || null,
    };

    globalThis.window = {
        location: { href: 'https://pendo.example/', reload() { __state.reloads = (__state.reloads || 0) + 1; } },
        history: {
            replaceState: (_state, _title, url) => { __state.replacedUrl = url; },
        },
        scrollY: 0,
        listeners: {},
        addEventListener(type, callback) { this.listeners[type] = callback; },
        matchMedia: () => ({ matches: __state.reduceMotion }),
        scrollTo: (options) => { __state.scrollCalls.push(options); },
    };
    globalThis.console.error = (...args) => {
        __state.errors.push(args.map((value) => String(value)).join(' '));
    };

    globalThis.__api = {
        createDemoSession: () => __state.demoBehavior(),
        exchangeLoginCode: (code) => {
            __state.exchangeCalls.push(code);
            return __state.exchangeBehavior(code);
        },
        getSession: () => __state.sessionBehavior(),
    };
    globalThis.__router = {
        init: async (container) => {
            __state.routerContainer = container.id;
            __state.routerInitDisplay = __elements.get('app').style.display;
        },
        onRouteChange: (callback) => {
            __state.routeChangeRegistrations += 1;
            __state.routeCallback = callback;
            callback(__state.routePath);
        },
        registerRoute: (path, loader) => { __state.routes.push({ path, loader }); },
    };
"""


def _run_app_client(script: str, setup: str = "") -> None:
    assert_node_esm_contract(
        APP_CLIENT,
        script,
        cwd     = ROOT,
        setup   = APP_SETUP + setup,
        imports = {
            "./api.js": "export const {createDemoSession, exchangeLoginCode, getSession} = globalThis.__api;",
            "./router.js": "export const {init, onRouteChange, registerRoute} = globalThis.__router;",
            "./components/sidebar.js": "export const renderSidebar = el => __state.renderOrder.push('sidebar:' + el.id);",
            "./components/header.js": "export const renderHeader = el => __state.renderOrder.push('header:' + el.id);",
        },
    )


def test_session_recovery_preserves_draft_and_recovers_same_account() -> None:
    _run_app_client(
        r"""
        const content = __elements.get('content');
        const draft = content.querySelector('textarea');
        draft.value = '尚未保存的正文';
        const expired = window.listeners['pendo-session-expired'];
        expired({ detail: { ownerId: 'owner-a' } });
        expired({ detail: { ownerId: 'owner-a' } });
        assert.equal(__state.appended.length, 1);
        const panel = __elements.get('session-recovery');
        panel.querySelector('input').value = 'new-login-code';
        __state.exchangeBehavior = async () => ({ ok: false, message: '登录码过期' });
        await panel.querySelector('button').onclick();
        assert.equal(panel.querySelector('.session-recovery-error').textContent, '登录码过期');
        assert.equal(content.querySelector('textarea'), draft);
        assert.equal(draft.value, '尚未保存的正文');
        __state.exchangeBehavior = async () => ({ ok: true, ownerId: 'owner-a' });
        await panel.querySelector('button').onclick();
        assert.equal(__elements.has('session-recovery'), false);
        assert.equal(content.querySelector('textarea'), draft);
        assert.equal(draft.value, '尚未保存的正文');
        assert.equal(__state.reloads || 0, 0);
        expired({ detail: { ownerId: 'owner-a' } });
        const changed = __elements.get('session-recovery');
        changed.querySelector('input').value = 'another-login-code';
        __state.exchangeBehavior = async () => ({ ok: true, ownerId: 'owner-b' });
        await changed.querySelector('button').onclick();
        assert.equal(__state.reloads, 1);
        """
    )


def test_app_registers_routes_extracts_codes_and_consumes_url_login_code() -> None:
    """入口应保持确定性路由顺序，并在显示错误前从地址栏安全消费一次性登录码。"""

    _run_app_client(
        r"""
        assert.deepEqual(
            __state.routes.map((route) => route.path),
            ['dashboard', 'events', 'tasks', 'ledger', 'notes', 'diary', 'search', 'stats', 'settings', 'transfer', 'xiaoqing'],
        );

        const code = 'Abcd_1234-Efgh_5678-Ijkl';
        assert.deepEqual(__state.exchangeCalls, [code]);
        assert.equal(__state.replacedUrl, '/?from=chat#/tasks');
        assert.equal(__elements.get('login-screen').style.display, 'flex');
        assert.equal(__elements.get('app').style.display, 'none');
        assert.equal(__elements.get('login-error').textContent, '链接已过期');
        """,
        setup="""
            __state.exchangeBehavior = async () => ({ ok: false, message: '链接已过期' });
            window.location.href = 'https://pendo.example/?code=Abcd_1234-Efgh_5678-Ijkl&from=chat#/tasks';
        """,
    )


@pytest.mark.parametrize(("status", "message"), [(401, ""), (503, "服务故障"), (None, "服务故障")])
def test_bootstrap_surfaces_session_failures(status: int | None, message: str) -> None:
    _run_app_client(
        f"""
        const error = __elements.get('login-error');
        assert.equal(__elements.get('login-screen').style.display, 'flex');
        assert.equal(error.textContent, '{message}');
        assert.equal(error.style.display, '{"block" if message else "none"}');
        """,
        setup=f"__state.sessionBehavior = async () => ({{ok: false, message:'服务故障', httpStatus:{status or 'null'}}});",
    )


def test_login_actions_are_single_flight_and_restore_every_control() -> None:
    """登录与 Demo 请求应串行执行，期间锁定全部控件，并在失败或异常后完整恢复。"""

    _run_app_client(
        r"""
        const loginButton = __elements.get('login-btn');
        const clearButton = __elements.get('login-clear-btn');
        const demoButton = __elements.get('login-demo-btn');
        const input = __elements.get('token-input');
        const error = __elements.get('login-error');
        const helper = __elements.get('login-helper');
        const code = 'Abcd_1234-Efgh_5678-Ijkl';

        let resolveExchange;
        __state.exchangeBehavior = () => new Promise((resolve) => { resolveExchange = resolve; });
        input.value = `https://pendo.example/?code=${code}`;
        const firstLogin = loginButton.onclick();
        const duplicateLogin = loginButton.onclick();
        assert.equal(__state.exchangeCalls.length, 1);
        assert.ok([loginButton, clearButton, demoButton, input].every((control) => control.disabled));
        assert.equal(input.value, code);
        resolveExchange({ ok: false, message: '登录码无效' });
        await Promise.all([firstLogin, duplicateLogin]);
        assert.ok([loginButton, clearButton, demoButton, input].every((control) => !control.disabled));
        assert.equal(loginButton.textContent, '进入 Pendo');
        assert.equal(error.textContent, '登录码无效');

        let resolveDemo;
        __state.demoBehavior = () => new Promise((resolve) => { resolveDemo = resolve; });
        const demoRequest = demoButton.onclick();
        assert.ok([loginButton, clearButton, demoButton, input].every((control) => control.disabled));
        resolveDemo({ ok: false, message: '演示空间已满' });
        await demoRequest;
        assert.ok([loginButton, clearButton, demoButton, input].every((control) => !control.disabled));
        assert.equal(error.textContent, '演示空间已满');

        __state.exchangeBehavior = async () => { throw new Error('component failed'); };
        input.value = code;
        await loginButton.onclick();
        assert.equal(error.textContent, '登录时发生错误，请稍后重试');
        assert.match(helper.textContent, /刷新页面/);
        assert.equal(__state.errors.length, 1);

        clearButton.onclick();
        assert.equal(input.value, '');
        assert.equal(error.style.display, 'none');
        assert.ok(input.focusCount >= 2);
        """
    )


def test_show_app_initializes_layout_and_one_accessible_back_to_top_button() -> None:
    """主界面应并行装载布局，并只建立一个尊重路由主题与减弱动画偏好的顶部按钮。"""

    _run_app_client(
        r"""
        __state.demoBehavior = async () => ({ok:true});
        await __elements.get('login-demo-btn').onclick();
        assert.deepEqual(__state.renderOrder, ['sidebar:sidebar-container', 'header:header-container']);
        assert.equal(__elements.get('login-screen').style.display, 'none');
        assert.equal(__elements.get('app').style.display, 'flex');
        assert.equal(__state.routerContainer, 'content');
        assert.equal(__state.routerInitDisplay, 'flex');

        const button = __elements.get('back-to-top');
        assert.ok(button);
        assert.equal(button.type, 'button');
        assert.equal(button.attributes['aria-label'], '回到顶部');
        assert.equal(button.style.properties['--btt-accent'], 'var(--color-tasks)');
        assert.equal(__state.appended.length, 1);
        assert.equal(__state.routeChangeRegistrations, 1);

        await __elements.get('login-demo-btn').onclick();
        assert.equal(__state.appended.length, 1);
        assert.equal(__state.routeChangeRegistrations, 1);

        window.scrollY = 300;
        window.listeners.scroll();
        assert.equal(button.classList.contains('btt-visible'), true);
        __state.routeCallback('notes');
        assert.equal(button.style.properties['--btt-accent'], 'var(--color-notes)');

        button.listeners.click();
        __state.reduceMotion = true;
        button.listeners.click();
        assert.deepEqual(__state.scrollCalls, [
            { top: 0, behavior: 'smooth' },
            { top: 0, behavior: 'auto' },
        ]);
        """
    )
