"""通过 Scriptable 的脚本启动、组件提交和日历通知接口验收小组件。"""

import json
from pathlib import Path

import pytest

from tests.helpers.node_esm import assert_node_esm_contract
from tests.helpers.paths import REPOSITORY_ROOT

WIDGET = REPOSITORY_ROOT / "plugins/pendo/web/scriptable/pendo_widget.js"


WIDGET_SETUP = r"""
    globalThis.config = { widgetFamily: 'medium', runsInWidget: false };
    globalThis.args = { widgetParameter: 'auto' };
    globalThis.__keychain = new Map();
    globalThis.Keychain = {
        contains: (key) => __keychain.has(key),
        get: (key) => {
            if (!__keychain.has(key)) throw new Error('missing key');
            return __keychain.get(key);
        },
        set: (key, value) => __keychain.set(key, value),
        remove: (key) => __keychain.delete(key),
    };
    globalThis.Color = class Color {
        constructor(value, alpha = 1) { this.value = value; this.alpha = alpha; }
        static dynamic(light, dark) { return { light, dark }; }
    };
        class FakeStack {
            constructor(root = null) {
                this.root = root || this;
                if (!root) this.texts = [];
            }
            addStack() { return new FakeStack(this.root); }
            addSpacer() {}
            addText(value) {
                const node = {};
                this.root.texts.push(String(value));
                return node;
            }
            addImage() { return {}; }
            layoutHorizontally() {}
            layoutVertically() {}
            centerAlignContent() {}
            setPadding() {}
        }
        globalThis.Size = class Size { constructor(width, height) { this.width = width; this.height = height; } };
        globalThis.Rect = class Rect { constructor(...args) { this.args = args; } };
        globalThis.LinearGradient = class LinearGradient {};
        globalThis.DrawContext = class DrawContext {
            setFillColor() {}
            fillEllipse() {}
            setStrokeColor() {}
            setLineWidth() {}
            strokeEllipse() {}
            getImage() { return {}; }
        };
        globalThis.ListWidget = class ListWidget extends FakeStack {};
        globalThis.Font = {
            systemFont: (size) => ({ size }),
            mediumSystemFont: (size) => ({ size }),
            mediumMonospacedSystemFont: (size) => ({ size }),
            semiboldSystemFont: (size) => ({ size }),
        };
        globalThis.SFSymbol = { named: (name) => ({ name, image: {} }) };

    globalThis.Script = { complete() {}, setWidget(widget) { globalThis.widget = widget; } };
    globalThis.messages = [];
    globalThis.Notification = class { async schedule() { messages.push(this.body); } };
"""


@pytest.fixture
def widget_script(tmp_path: Path):
    # 部署者在脚本顶部填写 Web 地址和令牌，并选择是否启用日历写入。
    source = WIDGET.read_text(encoding="utf-8")
    configured = source.replace("'https://example.com/pendo'", "'https://widget.test/pendo'", 1)
    configured = configured.replace("'PASTE_WIDGET_TOKEN_HERE'", "'widget-token'", 1)
    configured = configured.replace(
        "SYNC_CALENDAR_ENABLED = false", "SYNC_CALENDAR_ENABLED = true", 1
    )
    script = tmp_path / "pendo_widget.mjs"
    script.write_text(configured, encoding="utf-8")
    setup = WIDGET_SETUP + "const scriptUrl = " + json.dumps(script.as_uri()) + ";"
    setup += r"""
        let generation = 0;
        async function launch(action, family = 'medium') {
            config.runsInWidget = !action;
            config.widgetFamily = family;
            args.queryParameters = action ? { action } : {};
            await import(scriptUrl + '?run=' + (++generation));
            return messages.at(-1);
        }
        const requests = [];
        let summary = { generated_at: '2026-05-31T10:00:00Z', agenda: {} };
        let entries = [];
        let status = 200;
        let rawBody;
        let calendarResponse;
        const cursorKey = 'pendo.calendar-last-success:https://widget.test/pendo:Pendo';
        globalThis.Request = class {
            constructor(url) { this.url = url; this.response = { statusCode: status }; requests.push(this); }
            async loadString() {
                if (rawBody !== undefined) return rawBody;
                const params = new URL(this.url).searchParams;
                if (!params.has('start_date')) return JSON.stringify({ ok: true, data: summary });
                const start = params.get('start_date');
                const end = params.get('end_date');
                const after = new Date(Date.parse(end + 'T00:00:00Z') + 86400000).toISOString().slice(0,10);
                const data = { start_date: start, end_date: end, window_start: start+'T00:00:00Z',
                    window_end: after+'T00:00:00Z', items: entries };
                return JSON.stringify({ ok: true, data: calendarResponse ? calendarResponse(data) : data });
            }
        };
    """

    def run(case: str) -> None:
        assert_node_esm_contract(WIDGET, case, cwd=REPOSITORY_ROOT, setup=setup)

    return run


def test_cleanup_preserves_manual_events_and_requires_confirmation(widget_script) -> None:
    widget_script(r"""
        const marker = '[由 Pendo Widget 同步]';
        const removed = [];
        const responses = [];
        const alertMessages = [];
        let fields = ['Pendo', '2020', '2025'];
        const source = {title:'Pendo', allowsContentModifications:true};
        globalThis.Calendar = {forEvents: async () => [source, {title:'Pendo', allowsContentModifications:false}]};
        globalThis.CalendarEvent = {between: async (_from, _to, calendars) => {
            assert.deepEqual(calendars, [source]);
            return [marker+'\nPendo-ID: id', marker, 'Pendo-ID: manual', '手工'].map(
                (notes) => ({notes, startDate:new Date(2022, 4, 1), remove: async () => removed.push(notes)})
            );
        }};
        globalThis.Alert = class {
            addTextField() {} addAction() {} addCancelAction() {} addDestructiveAction() {}
            textFieldValue(i) { return fields[i]; }
            async presentAlert() {
                if (this.message) alertMessages.push(this.message);
                return responses.shift();
            }
        };
        Keychain.set(cursorKey, '2025-01-01');
        responses.push(0, -1);
        await launch('clean-calendar');
        assert.deepEqual(removed, []);
        assert.equal(Keychain.contains(cursorKey), true);
        responses.push(0, 0, 0);
        await launch('clean-calendar');
        assert.deepEqual(removed, [marker+'\nPendo-ID: id']);
        assert.equal(Keychain.contains(cursorKey), false);
        removed.length = 0;
        responses.push(0, 1, 0);
        await launch('clean-calendar');
        assert.deepEqual(removed, [marker+'\nPendo-ID: id', marker]);

        fields = ['  ', '2020', '2025'];
        responses.push(0, 0);
        await launch('clean-calendar');
        assert.match(alertMessages.at(-1), /请填写旧日历名称/);

        fields = ['Pendo', '1900', '2025'];
        responses.push(0, 0);
        await launch('clean-calendar');
        assert.match(alertMessages.at(-1), /不能超过 100 年/);
    """)


def test_widget_layouts_authenticated_requests_and_visible_failures(widget_script) -> None:
    widget_script(r"""        summary = {
            generated_at: '2026-05-01T09:00:00',
            agenda: {
                date: { weekday: '周五', day: 1 }, today_count: 1, tomorrow_count: 0,
                items: [{
                    title: '项目会议', day: '2026-05-01', meta: '10:00 · 会议室',
                    start_time: '2026-05-01T10:00:00',
                }],
            },
            links: {},
            panel: {
                section: 'tasks', title: '待办', summary: { primary: '1 项待办' },
                items: [{ title: '写报告', meta: '待办 · 今天' }],
            },
            panels: {
                tasks: {
                    section: 'tasks', title: '待办',
                    items: [{ title: '写报告', meta: '待办 · 今天' }],
                },
                ledger: {
                    section: 'ledger', title: '财务',
                    items: [{ title: '午饭', transaction_type: 'expense', amount_text: '-¥20' }],
                },
                notes: {
                    section: 'notes', title: '笔记', items: [{ title: '会议记录' }],
                },
            },
        };


        for (const [family, section, expected] of [
            ['small','auto','项目会议'], ['medium','tasks','写报告'], ['large','all','午饭'],
        ]) {
            args.widgetParameter = 'tasks';
            await launch(null, family);
            assert.ok(widget.texts.includes(expected));
            assert.ok(widget.url.endsWith(family === 'small' ? '/#/events' : '/#/dashboard'));
            assert.ok(widget.refreshAfterDate instanceof Date);
            const request = requests.at(-1);
            assert.equal(new URL(request.url).searchParams.get('section'), section);
            assert.equal(request.method, 'GET');
            assert.equal(request.timeoutInterval, 20);
            assert.equal(request.headers.Authorization, 'Bearer widget-token');
        }
        for (const [code, body, expected] of [
            [502, 'broken', '502'], [200, 'not-json', 'JSON'], [200, '{"ok":true,"data":[]}', '摘要结构无效'],
            [401, '{"ok":false,"message":"revoked"}', '失效'],
        ]) {
            status = code; rawBody = body;
            await launch(null);
            assert.ok(widget.texts.some(text => text.includes(expected)), widget.texts.join(' '));
        }
""")


def test_calendar_reconciles_owned_events_and_preserves_private_events(widget_script) -> None:
    widget_script(r"""
        const targetCalendar = { title: 'Pendo', allowsContentModifications: true };
        let removed = 0;
        let updated = 0;
        const editedEvent = {
            title: '会议旧标题',
            startDate: new Date('2026-05-01T09:00:00Z'),
            endDate: new Date('2026-05-01T10:00:00Z'),
            isAllDay: false,
            location: '旧会议室',
            notes: '[由 Pendo Widget 同步]\nPendo-ID: edited-meeting\n保留这行备注',
            save() { updated += 1; },
            remove() { removed += 1; },
        };
        const unchangedEvent = {
            title: '没有修改的会议',
            startDate: new Date('2026-05-03T10:00:00Z'),
            endDate: new Date('2026-05-03T11:00:00Z'),
            isAllDay: false,
            location: '会议室 B',
            notes: '[由 Pendo Widget 同步]\nPendo-ID: unchanged-meeting',
            save() { updated += 1; },
            remove() { removed += 1; },
        };
        const staleEvent = {
            title: '已删除的 Pendo 日程',
            startDate: new Date('2026-05-04T10:00:00Z'),
            endDate: new Date('2026-05-04T11:00:00Z'),
            isAllDay: false,
            location: '',
            notes: '[由 Pendo Widget 同步]\nPendo-ID: stale-meeting',
            save() { updated += 1; },
            remove() { removed += 1; },
        };
        const duplicateManagedEvent = {
            title: '没有修改的会议',
            startDate: new Date('2026-05-03T10:00:00Z'),
            endDate: new Date('2026-05-03T11:00:00Z'),
            isAllDay: false,
            location: '会议室 B',
            notes: '[由 Pendo Widget 同步]\nPendo-ID: unchanged-meeting',
            save() { updated += 1; },
            remove() { removed += 1; },
        };
        const userEvent = {
            title: '用户自己的会议',
            startDate: new Date('2026-05-05T10:00:00Z'),
            endDate: new Date('2026-05-05T11:00:00Z'),
            isAllDay: false,
            location: '',
            notes: '私人日程',
            save() { throw new Error('must not update user event'); },
            remove() { throw new Error('must not remove user event'); },
        };
        const markerMentionEvent = {
            title: '只在正文提到同步标记',
            startDate: new Date('2026-05-06T10:00:00Z'),
            endDate: new Date('2026-05-06T11:00:00Z'),
            isAllDay: false,
            location: '',
            notes: '普通说明中提到 [由 Pendo Widget 同步]\nPendo-ID: not-managed',
            save() { throw new Error('must not update marker mention'); },
            remove() { throw new Error('must not remove marker mention'); },
        };
        const existing = [
            editedEvent,
            unchangedEvent,
            duplicateManagedEvent,
            staleEvent,
            userEvent,
            markerMentionEvent,
        ];
        globalThis.Calendar = {
            forEvents: async () => [targetCalendar],
        };
        globalThis.__createdEvents = [];
        globalThis.CalendarEvent = class CalendarEvent {
            constructor() { __createdEvents.push(this); }
            static async between() { return existing; }
            save() { this.saved = true; }
        };

        entries = [
                    {
                        id: 'edited-meeting', title: '会议新标题', day: '2026-05-01',
                        start_time: '2026-05-01T10:00:00Z',
                        end_time: '2026-05-01T12:00:00Z', location: '',
                    },
                    {
                        id: 'unchanged-meeting', title: '没有修改的会议', day: '2026-05-03',
                        start_time: '2026-05-03T10:00:00Z',
                        end_time: '2026-05-03T11:00:00Z', location: '会议室 B',
                    },
                    {
                        id: 'new-meeting', title: '新会议', day: '2026-05-01',
                        start_time: '2026-05-01T12:00:00Z', end_time: '2026-05-01T11:00:00Z',
                        location: '会议室',
                    },
                    { id: 'all-day', title: '全天事项', day: '2026-05-02' },
                    {
                        id: 'manual-collision', title: '用户自己的会议', day: '2026-05-05',
                        start_time: '2026-05-05T10:00:00Z',
                    },
                ];
        const result = await launch('sync-calendar');
        assert.equal(result, '同步完成：新增 2，更新 1，删除 2，未变化 1，跳过 1');
        assert.equal(__createdEvents.length, 2);
        assert.equal(updated, 1);
        assert.equal(removed, 2);
        assert.equal(editedEvent.title, '会议新标题');
        assert.equal(editedEvent.startDate.getTime(), new Date('2026-05-01T10:00:00Z').getTime());
        assert.equal(editedEvent.endDate.getTime(), new Date('2026-05-01T12:00:00Z').getTime());
        assert.equal(editedEvent.location, '');
        assert.match(editedEvent.notes, /保留这行备注/);
        assert.equal(__createdEvents[0].saved, true);
        assert.match(__createdEvents[0].notes, /Pendo-ID: new-meeting/);
        assert.equal(__createdEvents[0].endDate.getTime() > __createdEvents[0].startDate.getTime(), true);
        assert.equal(__createdEvents[0].location, '会议室');
        assert.equal(__createdEvents[1].isAllDay, true);
        assert.equal(
            __createdEvents[1].endDate.getTime() - __createdEvents[1].startDate.getTime(),
            24 * 60 * 60 * 1000,
        );
        """)


def test_calendar_keeps_distinct_items_that_share_a_time(widget_script) -> None:
    widget_script(r"""
        const start = new Date('2026-05-01T10:00:00Z');
        const legacyStart = new Date('2026-05-01T11:00:00Z');
        const targetCalendar = { title: 'Pendo', allowsContentModifications: true };
        globalThis.Calendar = {
            forEvents: async () => [targetCalendar],
        };
        globalThis.__createdEvents = [];
        globalThis.CalendarEvent = class CalendarEvent {
            constructor() { __createdEvents.push(this); }
            static async between() {
                return [
                    {
                        title: '同步会议',
                        startDate: start,
                        endDate: new Date('2026-05-01T11:00:00Z'),
                        isAllDay: false,
                        location: '',
                        notes: '[由 Pendo Widget 同步]\nPendo-ID: already-synced',
                    },
                    {
                        title: '旧键会议',
                        startDate: legacyStart,
                        endDate: new Date('2026-05-01T12:00:00Z'),
                        isAllDay: false,
                        location: '',
                        notes: '[由 Pendo Widget 同步]',
                        save() { this.saved = true; },
                    },
                ];
            }
            save() { this.saved = true; }
        };

        const items = [
            { id: 'already-synced', title: '同步会议', start_time: '2026-05-01T10:00:00Z' },
            { id: 'distinct-a', title: '同步会议', start_time: '2026-05-01T10:00:00Z' },
            { id: 'distinct-b', title: '同步会议', start_time: '2026-05-01T10:00:00Z' },
            { id: 'legacy-a', title: '旧键会议', start_time: '2026-05-01T11:00:00Z' },
            { id: 'legacy-b', title: '旧键会议', start_time: '2026-05-01T11:00:00Z' },
        ];
        entries = items;
        const result = await launch('sync-calendar');
        assert.equal(result, '同步完成：新增 3，更新 1，未变化 1');
        assert.equal(__createdEvents.length, 3);
        assert.match(__createdEvents[0].notes, /Pendo-ID: distinct-a/);
        assert.match(__createdEvents[1].notes, /Pendo-ID: distinct-b/);
        assert.match(__createdEvents[2].notes, /Pendo-ID: legacy-b/);
        """)


def test_calendar_reads_all_segments_before_writing_or_advancing_cursor(widget_script) -> None:
    widget_script(r"""
        const calendar = { title: 'Pendo', allowsContentModifications: true };
        globalThis.Calendar = { forEvents: async () => [calendar] };
        const from = new Date('2020-01-01T00:00:00Z');
        const to = new Date('2029-01-01T00:00:00Z');
        const removed = [];
        let failRead = true;
        let queryCount = 0;
        globalThis.CalendarEvent = {
            async between(start, end) {
                queryCount++;
                assert.ok(end - start <= 1460 * 86400000);
                if (failRead && queryCount === 3) throw Error('calendar read failed');
                return [{
                    title: '跨段托管事件', startDate: from, endDate: to,
                    notes: '[由 Pendo Widget 同步]\nPendo-ID: long',
                    remove() { removed.push('long'); },
                }];
            },
        };

        summary.generated_at = '2028-12-02T10:00:00Z';
        Keychain.set(cursorKey, '2020-01-01');
        const failed = await launch('sync-calendar');
        assert.match(failed, /calendar read failed/);
        assert.deepEqual(removed, []);
        assert.equal(Keychain.get(cursorKey), '2020-01-01');
        queryCount = 0; failRead = false;
        await launch('sync-calendar');
        assert.equal(queryCount, 3);
        assert.deepEqual(removed, ['long']);
        assert.equal(Keychain.get(cursorKey), '2028-12-02');
        const range = new URL(requests.at(-1).url).searchParams;
        assert.equal(range.get('start_date'), '2020-01-01');
        assert.equal(range.get('end_date'), '2029-01-01');
""")


@pytest.mark.parametrize("zone", ["America/Los_Angeles", "Asia/Shanghai", "Asia/Tokyo"])
def test_calendar_window_timezone_and_partial_failure(widget_script, monkeypatch, zone) -> None:
    monkeypatch.setenv("TZ", zone)
    widget_script(r"""
        const target = { title: 'Pendo', allowsContentModifications: true };
        let writable = false;
        globalThis.Calendar = { forEvents: async () => writable ? [target] : [] };
        const created = [];
        let saveFails = false;
        globalThis.CalendarEvent = class {
            static async between() { return []; }
            save() { if (saveFails) throw Error('write failed'); created.push(this); }
        };
        summary.generated_at = '2030-03-31T12:00:00-04:00';
        Keychain.set(cursorKey, '2030-02-01');
        entries = [{ id: 'edge', title: '跨界', start_time: '2030-01-31T23:30:00-05:00',
            end_time: '2030-02-01T01:00:00-05:00' }, { id: 'whole', title: '全天', day: '2030-03-10' }];
        calendarResponse = data => ({ ...data,
            window_start: data.start_date + 'T00:00:00-05:00',
            window_end: data.window_end.slice(0,10) + 'T00:00:00-04:00',
        });
        assert.match(await launch('sync-calendar'), /未找到名为/);
        assert.equal(Keychain.get(cursorKey), '2030-02-01');
        writable = true; saveFails = true;
        assert.match(await launch('sync-calendar'), /write failed/);
        assert.equal(Keychain.get(cursorKey), '2030-02-01');
        saveFails = false;
        assert.match(await launch('sync-calendar'), /新增 2/);
        assert.equal(created[0].startDate.getTime(), Date.parse(entries[0].start_time));
        assert.equal(created[0].endDate.getTime(), Date.parse(entries[0].end_time));
        assert.equal(created[1].isAllDay, true);
        assert.equal(created[1].startDate.getDate(), 10);
        assert.equal(created[1].endDate.getDate(), 11);
        assert.equal(Keychain.get(cursorKey), '2030-03-31');
        calendarResponse = data => ({ ...data, window_start: 'missing-offset' });
        assert.match(await launch('sync-calendar'), /绝对时间窗口/);
""")
