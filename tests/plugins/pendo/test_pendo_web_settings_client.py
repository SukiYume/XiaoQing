"""Pendo Web 设置页的数据边界、交互与异步生命周期。"""

from __future__ import annotations

from typing import Final

from tests.helpers.node_esm import assert_node_esm_contract
from tests.helpers.paths import REPOSITORY_ROOT

ROOT           : Final = REPOSITORY_ROOT
SETTINGS_CLIENT: Final = (
    ROOT / "plugins" / "pendo" / "web" / "static" / "js" / "pages" / "settings.js"
)

SETTINGS_SETUP: Final = r"""
    globalThis.__api = {
        get: async () => ({ data: {} }),
        put: async (_path, payload) => ({ data: payload }),
    };
    globalThis.__logoutCalls = 0;
    globalThis.__logout = async () => { __logoutCalls += 1; };
    globalThis.__toastCalls = [];
    globalThis.__navigateCalls = [];
    const { getUserTimeZone } = await import('./plugins/pendo/web/static/js/utils/timezone.js');
    globalThis.__reloadCount = 0;
    globalThis.window = {
        location: { reload() { __reloadCount += 1; } },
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
        value: '',
        checked: false,
        disabled: false,
        onclick: null,
        ...extra,
    });
    globalThis.__makeRoot = ({ nodes = {}, onHtml = null } = {}) => {
        let html = '';
        return {
            get innerHTML() { return html; },
            set innerHTML(value) {
                html = value;
                if (onHtml) onHtml(value);
            },
            querySelector(selector) { return nodes[selector] || null; },
        };
    };
"""


def _run_settings_client(script: str) -> None:
    imports = {
        "../api.js": "export const api = globalThis.__api; export const logout = () => globalThis.__logout();",
        "../components/toast.js": "export const showToast = (...args) => __toastCalls.push(args);",
        "../router.js": "export const navigate = (...args) => __navigateCalls.push(args);",
    }
    assert_node_esm_contract(
        SETTINGS_CLIENT, script, cwd=ROOT, setup=SETTINGS_SETUP, imports=imports
    )


def test_settings_render_is_safe_accessible_and_binds_native_buttons() -> None:
    """首屏应转义后端文本，并绑定明确类型的原生按钮。"""

    _run_settings_client(
        r"""
        const saveButton = __makeControl();
        const logoutButton = __makeControl();
        const transferButton = __makeControl();
        const issue = __makeControl();
        const revoke = __makeControl();
        const status = { textContent: '' };
        const field = { hidden: true };
        const link = __makeControl({ select() {} });
        const copy = __makeControl();
        const root = __makeRoot({ nodes: {
            '#btn-save-settings': saveButton,
            '#btn-logout': logoutButton,
            '#btn-open-transfer': transferButton,
            '#calendar-issue': issue, '#calendar-revoke': revoke,
            '#calendar-status': status,
            '#calendar-link-field': field, '#calendar-link': link, '#calendar-copy': copy,
        } });
        __api.get = async () => ({ data: {
            timezone: 'Asia/Shanghai', default_category: '<script>时区</script>',
            settings_json: { reminder_enabled: 'false' },
            calendar_subscription_active: false,
        } });
        await client.render(root);

        assert.ok(root.innerHTML.includes('&lt;script&gt;时区&lt;/script&gt;'));
        assert.ok(!root.innerHTML.includes('<script>时区</script>'));
        assert.match(root.innerHTML, /id="toggle-reminder-enabled"[^>]*>/);
        assert.ok(!/id="toggle-reminder-enabled"[^>]*checked/.test(root.innerHTML));
        assert.equal(typeof saveButton.onclick, 'function');
        assert.equal(typeof logoutButton.onclick, 'function');
        assert.equal(typeof transferButton.onclick, 'function');

        transferButton.onclick();
        assert.deepEqual(__navigateCalls, [['transfer']]);
        globalThis.document = { baseURI: 'https://example.org/pendo#/settings' };
        let copiedText = '';
        Object.defineProperty(globalThis, 'navigator', {
            configurable: true,
            value: { clipboard: { writeText: async (value) => { copiedText = value; } } },
        });
        window.confirm = () => true;
        const manage = '/settings/calendar-subscription';
        __api.post = async (path) => {
            assert.equal(path, manage);
            return { data: { path: 'api/calendar/pendo.ics?key=sample' } };
        };
        __api.delete = async (path) => assert.equal(path, manage);
        await issue.onclick();
        assert.equal(link.value, 'https://example.org/pendo/api/calendar/pendo.ics?key=sample');
        assert.equal(field.hidden, false);
        assert.equal(revoke.disabled, false);
        await copy.onclick();
        assert.equal(copiedText, link.value);
        await revoke.onclick();
        assert.equal(field.hidden, true);
        assert.equal(link.value, '');
        assert.equal(revoke.disabled, true);
        client.destroy();
        """
    )


def test_settings_save_preserves_live_draft_and_extension_keys() -> None:
    """保存期间保留表单输入和 JSON 扩展键。"""

    _run_settings_client(
        r"""
        const controls = {
            '#setting-timezone': __makeControl({ value: ' Europe/Paris ' }),
            '#setting-quiet-start': __makeControl({ value: '22:15' }),
            '#setting-quiet-end': __makeControl({ value: '' }),
            '#setting-daily-report-time': __makeControl({ value: '07:45' }),
            '#setting-diary-remind-time': __makeControl({ value: '20:30' }),
            '#setting-default-category': __makeControl({ value: '  ' }),
            '#toggle-reminder-enabled': __makeControl({ checked: false }),
            '#toggle-daily-report-enabled': __makeControl({ checked: true }),
        };
        const saveButton = __makeControl();
        controls['#btn-save-settings'] = saveButton;
        let mounted = false;
        let formCleared = false;
        const root = __makeRoot({
            nodes: controls,
            onHtml() {
                if (!mounted) return;
                formCleared = true;
                for (const control of Object.values(controls)) control.value = '';
            },
        });
        __api.get = async () => ({ data: {
                timezone: 'Asia/Shanghai',
                quiet_hours_end: '06:30',
                settings_json: {
                    reminder_enabled: true,
                    daily_briefing_enabled: false,
                    privacy_mode: true,
                    extension_flag: { nested: true },
                },
        } });
        await client.render(root);
        mounted = true;
        const pending = __deferred();
        const payloads = [];
        __api.put = (_path, payload) => {
            payloads.push(payload);
            return pending.promise;
        };
        const first = saveButton.onclick();
        const duplicate = saveButton.onclick();
        assert.equal(formCleared, false);
        controls['#setting-timezone'].value = 'Asia/Tokyo';
        assert.equal(payloads.length, 1);
        // 只提交改动过的字段：未改的时间和页面没有展示的扩展键都不回传，
        // 读取后其他入口写入的设置不会被这份旧快照覆盖。
        assert.equal(payloads[0].timezone, 'Europe/Paris');
        assert.equal('quiet_hours_end' in payloads[0], false);
        assert.deepEqual(payloads[0].settings_json, { reminder_enabled: false, daily_briefing_enabled: true });

        pending.resolve({ data: {
            timezone: 'Europe/Paris',
            settings_json: { reminder_enabled: 'false' },
        } });
        await Promise.all([first, duplicate]);
        assert.equal(formCleared, false);
        assert.equal(controls['#setting-timezone'].value, 'Asia/Tokyo');
        assert.equal(saveButton.disabled, false);
        assert.equal(getUserTimeZone(), 'Europe/Paris');
        assert.deepEqual(__toastCalls, [['设置已更新', 'success']]);
        """
    )


def test_settings_save_failure_recovers_and_destroy_ignores_late_response() -> None:
    """失败保存应恢复按钮；页面销毁后，迟到保存不得写状态或提示成功。"""

    _run_settings_client(
        r"""
        const input = __makeControl({ value: 'Asia/Tokyo' });
        const saveButton = __makeControl();
        const root = __makeRoot({ nodes: { '#setting-timezone': input, '#btn-save-settings': saveButton } });
        __api.get = async () => ({ data: { timezone: 'Asia/Shanghai', settings_json: { extension: 'keep' } } });
        await client.render(root);
        __api.put = async () => { throw new Error('网络失败'); };
        await saveButton.onclick();
        assert.equal(saveButton.disabled, false);
        assert.equal(input.value, 'Asia/Tokyo');
        assert.deepEqual(__toastCalls.at(-1), ['保存失败：网络失败', 'error']);

        __toastCalls.length = 0;
        const pending = __deferred();
        __api.put = () => pending.promise;
        const save = saveButton.onclick();
        await __flushPromises();
        const htmlBeforeDestroy = root.innerHTML;
        client.destroy();
        pending.resolve({ data: { timezone: 'Etc/UTC' } });
        await save;
        assert.equal(root.innerHTML, htmlBeforeDestroy);
        assert.deepEqual(__toastCalls, []);
        """
    )


def test_settings_latest_load_wins_and_current_load_failure_offers_retry() -> None:
    """最新加载控制页面；加载失败时显示重试入口。"""

    _run_settings_client(
        r"""
        const oldRequest = __deferred();
        const newRequest = __deferred();
        let calls = 0;
        __api.get = () => (++calls === 1 ? oldRequest.promise : newRequest.promise);
        const oldRoot = __makeRoot();
        const newRoot = __makeRoot();
        const oldRender = client.render(oldRoot);
        const newRender = client.render(newRoot);
        newRequest.resolve({ data: { timezone: 'Etc/UTC' } });
        await newRender;
        const latestHtml = newRoot.innerHTML;
        assert.ok(latestHtml.includes('Etc/UTC'));
        assert.equal(getUserTimeZone(), 'Etc/UTC');

        oldRequest.resolve({ data: { timezone: 'Asia/Tokyo' } });
        await oldRender;
        assert.equal(newRoot.innerHTML, latestHtml);
        assert.ok(!newRoot.innerHTML.includes('Asia/Tokyo'));

        __api.get = async () => { throw {}; };
        const retry = __makeControl();
        const failedRoot = __makeRoot({ nodes: { '#settings-retry': retry } });
        await client.render(failedRoot);
        assert.ok(failedRoot.innerHTML.includes('重新加载'));
        assert.ok(!failedRoot.innerHTML.includes('setting-timezone'));
        assert.deepEqual(__toastCalls.at(-1), ['加载设置失败：未知错误', 'error']);
        __api.get = async () => ({ data: { timezone: 'Asia/Tokyo' } });
        await retry.onclick();
        assert.ok(failedRoot.innerHTML.includes('Asia/Tokyo'));
        """
    )


def test_settings_logout_deduplicates_recovers_and_respects_destroy() -> None:
    """退出登录应防重复、报告失败，并在销毁后忽略迟到结果。"""

    _run_settings_client(
        r"""
        const logoutButton = __makeControl();
        const root = __makeRoot({ nodes: { '#btn-logout': logoutButton } });
        await client.render(root);
        const firstLogout = __deferred();
        __logout = () => {
            __logoutCalls += 1;
            return firstLogout.promise;
        };
        const first = logoutButton.onclick();
        const duplicate = logoutButton.onclick();
        assert.equal(__logoutCalls, 1);
        firstLogout.resolve();
        await Promise.all([first, duplicate]);
        assert.equal(__reloadCount, 1);
        assert.equal(logoutButton.disabled, false);

        __logout = async () => {
            __logoutCalls += 1;
            throw new Error('会话服务不可用');
        };
        await logoutButton.onclick();
        assert.deepEqual(__toastCalls.at(-1), ['退出失败：会话服务不可用', 'error']);
        assert.equal(logoutButton.disabled, false);

        __toastCalls.length = 0;
        const lateLogout = __deferred();
        __logout = () => lateLogout.promise;
        const late = logoutButton.onclick();
        client.destroy();
        lateLogout.reject(new Error('迟到错误'));
        await late;
        assert.deepEqual(__toastCalls, []);
        assert.equal(__reloadCount, 1);
        """
    )
