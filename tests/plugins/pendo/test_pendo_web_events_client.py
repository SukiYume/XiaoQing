"""Pendo Web 日程页的数据边界、编辑器与异步生命周期。"""

from __future__ import annotations

from typing import Final

from tests.helpers.paths import REPOSITORY_ROOT
from tests.helpers.pendo_client_source import assert_pendo_page

ROOT         : Final = REPOSITORY_ROOT
EVENTS_CLIENT: Final = ROOT / "plugins" / "pendo" / "web" / "static" / "js" / "pages" / "events.js"
EVENTS_SETUP : Final = r"""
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
    globalThis.__unsubscribeCount = 0;
    globalThis.__dataChangeCallback = null;
    globalThis.__dispatchedEvents = [];
    globalThis.__scrollCalls = [];
    globalThis.__selectHandlers = null;
    globalThis.window = {
        scrollY: 0,
        dispatchEvent(event) { __dispatchedEvents.push(event); return true; },
        requestAnimationFrame(callback) { callback(); return 1; },
        scrollTo(options) { __scrollCalls.push(options); },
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


def _run_events_client(script: str) -> None:
    assert_pendo_page(
        EVENTS_CLIENT,
        script,
        EVENTS_SETUP,
        {
            "../components/custom_select.js": """
            export const renderCustomSelect = () => '';
            export const initCustomSelects = (_root, callbacks) => { globalThis.__selectHandlers = callbacks; };
        """,
        },
    )


def test_event_detail_renders_future_reminder_toggle_and_disables_expired_rows() -> None:
    """未来提醒可提前确认或重开，到期提醒保留状态展示并禁用按钮。"""

    _run_events_client(
        r"""
        const data = {
            event: {
                title: '提醒按钮',
                start_time: '2099-01-02T09:00:00+00:00',
                reminders: [
                    { time: '2099-01-02T08:00:00+00:00', status: 'pending' },
                    { time: '2099-01-02T08:30:00+00:00', status: 'confirmed' },
                    { time: '2000-01-02T08:00:00+00:00', status: 'sent', repeat_count: 2 },
                ],
            },
        };

        __api.get = async () => ({ data });
        __modalContent = { querySelector: () => ({}), addEventListener() {} };
        await client.openEventDetail('event');
        const detail = __modalCalls[0][1];
        assert.match(
            detail,
            /data-reminder-time="2099-01-02T08:00:00\+00:00"\s+data-reminder-confirmed="false"\s*>提前确认<\/button>/,
        );
        assert.match(
            detail,
            /data-reminder-time="2099-01-02T08:30:00\+00:00"\s+data-reminder-confirmed="true"\s*>重新开启<\/button>/,
        );
        assert.match(
            detail,
            /data-reminder-time="2000-01-02T08:00:00\+00:00"\s+data-reminder-confirmed="false"\s+disabled\s*>提前确认<\/button>/,
        );
        assert.ok(detail.includes('已提前确认，本次不会发送'));
        assert.ok(detail.includes('已重复 2 次'));
        """
    )


def test_event_detail_reminder_toggle_updates_only_the_selected_row() -> None:
    """详情按钮调用单条接口，成功后原位更新状态并允许反向切换。"""

    _run_events_client(
        r"""
        const closeButton = { onclick: null };
        const editButton = { onclick: null };
        const deleteButton = { onclick: null };
        const statusElement = { className: 'events-status pending', textContent: '待发送' };
        const metaElement = { textContent: '等待发送' };
        const row = {
            querySelector(selector) {
                if (selector === '[data-reminder-status]') return statusElement;
                if (selector === '[data-reminder-meta]') return metaElement;
                return null;
            },
        };
        const reminderButton = {
            dataset: {
                reminderTime: '2099-01-02T08:00:00+00:00',
                reminderConfirmed: 'false',
            },
            disabled: false,
            textContent: '提前确认',
            closest(selector) {
                return selector === '.events-detail-row' ? row : null;
            },
        };
        let clickHandler = null;
        __modalContent = {
            querySelector(selector) {
                if (selector === '#events-detail-close') return closeButton;
                if (selector === '#events-detail-edit') return editButton;
                if (selector === '#events-detail-delete') return deleteButton;
                return null;
            },
            addEventListener(type, handler) {
                if (type === 'click') clickHandler = handler;
            },
        };

        __api.get = async () => ({
            data: {
                event: {
                    id: 'event/a b', title: '提醒按钮',
                    start_time: '2099-01-02T09:00:00+00:00',
                    reminders: [{
                        time: reminderButton.dataset.reminderTime,
                        status: 'pending', repeat_count: 0,
                    }],
                },
                related_instances: [],
            },
        });
        const putCalls = [];
        __api.put = async (path, body) => {
            putCalls.push([path, body]);
            return {
                data: {
                    reminder: {
                        time: body.remind_time,
                        status: body.confirmed ? 'confirmed' : 'pending',
                        repeat_count: 0,
                    },
                },
            };
        };

        await client.openEventDetail('event/a b');
        assert.equal(typeof clickHandler, 'function');
        const clickEvent = {
            target: {
                closest(selector) {
                    return selector === '[data-toggle-reminder]' ? reminderButton : null;
                },
            },
        };

        await clickHandler(clickEvent);
        assert.deepEqual(putCalls[0], [
            '/events/event%2Fa%20b/reminders/confirmation',
            { remind_time: '2099-01-02T08:00:00+00:00', confirmed: true },
        ]);
        assert.equal(reminderButton.disabled, false);
        assert.equal(reminderButton.dataset.reminderConfirmed, 'true');
        assert.equal(reminderButton.textContent, '重新开启');
        assert.equal(statusElement.className, 'events-status confirmed');
        assert.equal(statusElement.textContent, '已确认');
        assert.equal(metaElement.textContent, '已提前确认，本次不会发送');

        await clickHandler(clickEvent);
        assert.deepEqual(putCalls[1][1], {
            remind_time: '2099-01-02T08:00:00+00:00', confirmed: false,
        });
        assert.equal(reminderButton.dataset.reminderConfirmed, 'false');
        assert.equal(reminderButton.textContent, '提前确认');
        assert.equal(statusElement.className, 'events-status pending');
        assert.equal(metaElement.textContent, '等待发送');
        assert.equal(__dispatchedEvents.length, 2);
        """
    )


def test_events_filter_handlers_restrict_values_before_request() -> None:
    """筛选控件值必须在进入概览请求前收敛到接口白名单。"""

    _run_events_client(
        r"""
        const calls = [];
        const emptyOverview = {
            summary: { event_count: 0, multi_node_count: 0, reminder_count: 0 },
            categories: ['工作'],
            calendar_days: {},
            timeline_days: [],
            events: [],
        };
        __api.get = async (_path, params) => {
            calls.push(params);
            return { data: emptyOverview };
        };
        const root = {
            innerHTML: '',
            onclick: null,
            querySelector: () => null,
            querySelectorAll: () => [],
        };
        client.render(root);
        await __flushPromises();
        calls.length = 0;

        await __selectHandlers['events-filter-category']('<script>');
        await __selectHandlers['events-filter-kind']('<script>');
        await __selectHandlers['events-filter-reminder']('<script>');
        assert.equal(calls[0].category, '');
        assert.equal(calls[1].kind, 'all');
        assert.equal(calls[2].reminder, 'all');

        await __selectHandlers['events-filter-category']('工作');
        await __selectHandlers['events-filter-kind']('recurring');
        await __selectHandlers['events-filter-reminder']('with');
        assert.equal(calls[3].category, '工作');
        assert.equal(calls[4].kind, 'recurring');
        assert.equal(calls[5].reminder, 'with');
        """
    )


def test_events_loads_ignore_stale_and_destroyed_responses() -> None:
    """筛选刷新时后发请求应胜出，销毁后的慢响应不得覆盖其他页面。"""

    _run_events_client(
        r"""
        const requests = [];
        __api.get = (path, params = {}) => new Promise((resolve, reject) => {
            requests.push({ path, params, resolve, reject });
        });
        const container = {
            innerHTML: '',
            querySelector: () => null,
            querySelectorAll: () => [],
        };
        client.render(container);
        assert.equal(requests.length, 1);
        assert.match(container.innerHTML, /加载中/);

        __dataChangeCallback();
        assert.equal(requests.length, 2);
        requests[1].resolve({
            data: {
                summary: { event_count: 2 },
                calendar_days: { '2026-03-01': { items: [], count: 0 } },
            },
        });
        await __flushPromises();
        const newestMarkup = container.innerHTML;
        assert.match(newestMarkup, /2 条日程/);

        requests[0].resolve({ data: { summary: { event_count: 99 } } });
        await __flushPromises();
        assert.equal(container.innerHTML, newestMarkup);
        client.destroy();
        assert.equal(__unsubscribeCount, 1);

        client.render(container);
        assert.equal(requests.length, 3);
        client.destroy();
        container.innerHTML = '<main>其他页面</main>';
        requests[2].resolve({ data: { summary: { event_count: 88 } } });
        await __flushPromises();
        assert.equal(container.innerHTML, '<main>其他页面</main>');
        assert.equal(__unsubscribeCount, 2);
        """
    )
