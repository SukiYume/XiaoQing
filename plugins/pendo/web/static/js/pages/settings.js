import { api, logout } from '../api.js';
import { showToast } from '../components/toast.js';
import { navigate } from '../router.js';
import { errorMessage } from '../utils/format.js';
import { setUserTimeZone } from '../utils/timezone.js';
import { createLatestGate, escapeHtml } from '../utils/ui.js';

const DEFAULT_CATEGORY = '未分类';

let _container          = null;
let _settings           = null;
let _saving             = false;
let _loggingOut         = false;
const _gate             = createLatestGate();
let _loadError          = '';
let _subscriptionActive = false;

function subscriptionStatus() {
    return _subscriptionActive ? '当前已启用订阅链接（链接仅在生成时显示一次）。' : '当前尚未生成订阅链接。';
}

// 所有插值都经过转义。
function toggleRow(id, title, description, checked) {
    const safeId    = escapeHtml(id);
    const safeTitle = escapeHtml(title);
    return `
        <div class="settings-toggle-row">
            <div>
                <div class="settings-toggle-title">${safeTitle}</div>
                <div class="settings-toggle-desc">${escapeHtml(description)}</div>
            </div>
            <label class="settings-switch">
                <input type="checkbox" id="${safeId}" aria-label="${safeTitle}" ${checked ? 'checked' : ''}>
                <span class="settings-slider" aria-hidden="true"></span>
            </label>
        </div>
    `;
}

function renderPage() {
    if (!_container) return;
    if (!_settings) {
        _container.innerHTML = `
            <div class="settings-shell" aria-busy="${_loadError ? 'false' : 'true'}">
                <div class="settings-panel" role="status" aria-live="polite">
                    <h3>${_loadError ? '设置加载失败' : '正在加载设置...'}</h3>
                    ${_loadError ? `<p>${escapeHtml(_loadError)}</p><button class="btn btn-primary" id="settings-retry" type="button">重新加载</button>` : ''}
                </div>
            </div>
        `;
        const retry = _container.querySelector('#settings-retry');
        if (retry) retry.onclick = () => {
            _loadError = '';
            renderPage();
            void loadAndRender(_gate.snapshot());
        };
        return;
    }

    const toggles = _settings.settings_json;
    _container.innerHTML = `
        <div class="settings-shell">
            <div class="settings-stack">
                <section class="settings-hero pendo-page-header">
                    <div>
                        <span class="eyebrow"><i></i>SETTINGS</span>
                        <h2>设置</h2>
                        <p>管理时区、提醒和默认设置。</p>
                    </div>
                    <button type="button" class="btn btn-primary" id="btn-save-settings" ${_saving ? 'disabled aria-busy="true"' : ''}>${_saving ? '保存中...' : '保存设置'}</button>
                </section>

                <section class="settings-layout">
                    <div class="settings-main-stack">
                        <div class="settings-panel">
                            <h3>时间与默认项</h3>
                            <p>默认时区为 Asia/Shanghai。日程与提醒采用你保存的时区。</p>
                            <div class="settings-form-grid">
                                <div class="settings-field full">
                                    <label for="setting-timezone">时区</label>
                                    <input id="setting-timezone" type="text" value="${escapeHtml(_settings.timezone)}" placeholder="Asia/Shanghai">
                                </div>
                                <div class="settings-field">
                                    <label for="setting-quiet-start">静默开始</label>
                                    <input id="setting-quiet-start" type="time" value="${escapeHtml(_settings.quiet_hours_start)}">
                                </div>
                                <div class="settings-field">
                                    <label for="setting-quiet-end">静默结束</label>
                                    <input id="setting-quiet-end" type="time" value="${escapeHtml(_settings.quiet_hours_end)}">
                                </div>
                                <div class="settings-field">
                                    <label for="setting-daily-report-time">日报时间</label>
                                    <input id="setting-daily-report-time" type="time" value="${escapeHtml(_settings.daily_report_time)}">
                                </div>
                                <div class="settings-field">
                                    <label for="setting-diary-remind-time">日记提醒</label>
                                    <input id="setting-diary-remind-time" type="time" value="${escapeHtml(_settings.diary_remind_time)}">
                                </div>
                                <div class="settings-field full">
                                    <label for="setting-default-category">默认分类</label>
                                    <input id="setting-default-category" type="text" value="${escapeHtml(_settings.default_category)}" placeholder="未分类">
                                </div>
                            </div>
                        </div>

                        <section class="settings-panel">
                            <h3>私有日历订阅</h3>
                            <p>在系统日历中订阅全部 Pendo 日程。持有链接的人可以读取这些日程。</p>
                            <div class="settings-calendar-status" id="calendar-status">${subscriptionStatus()}</div>
                            <div class="settings-calendar-actions">
                                <button type="button" class="btn btn-secondary" id="calendar-issue">生成或更换订阅链接</button>
                                <button type="button" class="btn btn-secondary" id="calendar-revoke" ${_subscriptionActive ? '' : 'disabled'}>撤销链接</button>
                            </div>
                            <div class="settings-field" id="calendar-link-field" hidden>
                                <label for="calendar-link">复制链接到 iPhone 日历的「添加订阅日历」</label>
                                <div class="settings-calendar-link-row">
                                    <input type="text" id="calendar-link" readonly autocomplete="off" spellcheck="false">
                                    <button type="button" class="btn btn-secondary" id="calendar-copy">复制链接</button>
                                </div>
                            </div>
                            <details class="settings-calendar-guide">
                                <summary>iPhone 日历操作速查</summary>
                                <div class="settings-guide-body">
                                    <h4>订阅 Pendo 日程</h4>
                                    <p>复制上方生成的链接，打开 iPhone「日历」，依次点「日历 → 添加日历 → 添加订阅日历」，粘贴链接。订阅后，iPhone 会自动刷新 Pendo 日程。</p>
                                    <h4>在 Scriptable 中运行脚本</h4>
                                    <p>点脚本默认打开小组件预览。使用订阅时，保留 <code>SYNC_CALENDAR_ENABLED = false</code>。需要写入旧日历时，将它改为 <code>true</code>，在 <code>SYNC_CALENDAR_NAME</code> 填入可写日历名称，再点脚本同步。</p>
                                    <h4>清理旧日历副本</h4>
                                    <p>先核对订阅中的历史日程，再解锁 iPhone，<a href="scriptable:///run/pendo_widget?action=clean-calendar">打开 Scriptable 清理旧副本</a>。填入旧日历名称和年份，点「查看匹配事件」。核对数量并确认后，脚本会删除带同步标记的副本。</p>
                                    <p>链接使用脚本名 <code>pendo_widget</code>。如果脚本已改名，将 <code>RUN_CLEAN_CALENDAR</code> 改为 <code>true</code> 后运行，清理完改回 <code>false</code>。</p>
                                </div>
                            </details>
                        </section>

                        <section class="settings-panel">
                            <h3>数据迁移</h3>
                            <p>导出完整备份，或从备份包导入历史记录。</p>
                            <div class="settings-callout-card settings-transfer-card">
                                <div class="settings-callout-copy">
                                    <div class="settings-callout-title">打开数据迁移页</div>
                                    <div class="settings-callout-desc">查看导出范围、预检备份内容，并选择需要导入的数据类型。</div>
                                </div>
                                <button type="button" class="btn btn-secondary settings-transfer-btn" id="btn-open-transfer">打开页面</button>
                            </div>
                        </section>
                    </div>

                    <div class="settings-side-stack">
                        <section class="settings-panel">
                            <h3>功能开关</h3>
                            <p>调整后点击页面顶部的“保存设置”。</p>
                            <div class="settings-toggle-list">
                                ${toggleRow('toggle-reminder-enabled', '提醒通知', '控制事件提醒与待办提醒是否整体启用。', toggles.reminder_enabled)}
                                ${toggleRow('toggle-daily-report-enabled', '每日简报', '决定是否按配置时间生成每日简报。', toggles.daily_briefing_enabled)}
                            </div>
                        </section>

                        <section class="settings-panel">
                            <h3>登录与令牌</h3>
                            <p>需要重新登录时，可以从这里退出当前状态。</p>
                            <div class="settings-callout-card">
                                <div class="settings-callout-copy">
                                    <div class="settings-callout-title">当前登录状态</div>
                                    <div class="settings-callout-desc">当前 Web 端已登录。如需重新生成令牌，请回到聊天里执行 <code>/pendo web token</code>。</div>
                                </div>
                            </div>
                            <div class="settings-danger">
                                <button type="button" class="btn btn-secondary" id="btn-logout" ${_loggingOut ? 'disabled aria-busy="true"' : ''}>${_loggingOut ? '正在退出...' : '退出登录'}</button>
                            </div>
                        </section>
                    </div>
                </section>

            </div>
        </div>
    `;
    attachListeners();
}

// 表单读取先于重渲染。空输入沿用当前值。
// 只提交与页面加载时不同的字段：其他入口在此期间写入的设置（例如撤回 AI 授权）
// 不会被这份旧快照改回去，界面没有展示的扩展开关也不会被回传。
function collectFormData(container) {
    const readText = (id, fallback) => container.querySelector(`#${id}`).value.trim() || fallback;
    const form     = {
        timezone: readText('setting-timezone', _settings.timezone),
        quiet_hours_start: readText('setting-quiet-start', _settings.quiet_hours_start),
        quiet_hours_end: readText('setting-quiet-end', _settings.quiet_hours_end),
        daily_report_time: readText('setting-daily-report-time', _settings.daily_report_time),
        diary_remind_time: readText('setting-diary-remind-time', _settings.diary_remind_time),
        default_category: readText('setting-default-category', DEFAULT_CATEGORY),
    };
    const toggles = {
        reminder_enabled: container.querySelector('#toggle-reminder-enabled').checked,
        daily_briefing_enabled: container.querySelector('#toggle-daily-report-enabled').checked,
    };

    const patch = {};
    for (const [key, value] of Object.entries(form)) {
        if (value !== _settings[key]) patch[key] = value;
    }
    const changedToggles = Object.fromEntries(
        Object.entries(toggles).filter(([key, value]) => value !== _settings.settings_json[key]),
    );
    if (Object.keys(changedToggles).length) patch.settings_json = changedToggles;
    return patch;
}

// 用户动作均带重复提交和生命周期保护，迟到响应不能覆盖新页面。
async function handleSave() {
    if (_saving || !_container || !_settings) return;

    const container = _container;
    const isCurrent = _gate.snapshot();
    const payload   = collectFormData(container);
    _saving = true;
    updateActionState(container);
    try {
        const response = await api.put('/settings', payload);
        if (!isCurrent()) return;
        _settings = response.data;
        setUserTimeZone(_settings.timezone);
        showToast('设置已更新', 'success');
    } catch (error) {
        if (isCurrent()) {
            showToast(`保存失败：${errorMessage(error)}`, 'error');
        }
    } finally {
        if (isCurrent()) {
            _saving = false;
            updateActionState(container);
        }
    }
}

async function handleLogout() {
    if (_loggingOut || !_container) return;

    const container = _container;
    const isCurrent = _gate.snapshot();
    _loggingOut = true;
    updateActionState(container);
    try {
        await logout();
        if (isCurrent()) window.location.reload();
    } catch (error) {
        if (isCurrent()) {
            showToast(`退出失败：${errorMessage(error)}`, 'error');
        }
    } finally {
        if (isCurrent()) {
            _loggingOut = false;
            updateActionState(container);
        }
    }
}

function updateActionState(container) {
    const save = container?.querySelector('#btn-save-settings');
    if (save) {
        save.disabled = _saving;
        save.textContent = _saving ? '保存中…' : '保存设置';
    }
    const exit = container?.querySelector('#btn-logout');
    if (exit) exit.disabled = _loggingOut;
}

function subscriptionUrl(path, baseURI = document.baseURI) {
    const base = new URL(baseURI);
    base.hash = '';
    base.search = '';
    if (!base.pathname.endsWith('/') && !base.pathname.endsWith('.html')) {
        base.pathname += '/';
    }
    return new URL(path, base).href;
}

function attachListeners() {
    if (!_container) return;
    _container.querySelector('#btn-save-settings').onclick = handleSave;
    _container.querySelector('#btn-logout').onclick = handleLogout;
    _container.querySelector('#btn-open-transfer').onclick = () => navigate('transfer');
    const issue      = _container.querySelector('#calendar-issue');
    const revoke     = _container.querySelector('#calendar-revoke');
    const status     = _container.querySelector('#calendar-status');
    const field      = _container.querySelector('#calendar-link-field');
    const link       = _container.querySelector('#calendar-link');
    const copy       = _container.querySelector('#calendar-copy');
    const syncStatus = () => {
        status.textContent = subscriptionStatus();
        revoke.disabled = !_subscriptionActive;
    };
    const manageLink = async (create) => {
        if (issue.disabled || (!create && revoke.disabled)) return;
        if (!window.confirm(create
            ? '生成新的私有订阅链接？已有链接将立即失效。'
            : '撤销当前订阅链接？已订阅的设备将停止获取更新。')) return;
        issue.disabled = revoke.disabled = true;
        try {
            const path = '/settings/calendar-subscription';
            if (create) {
                const response = await api.post(path);
                _subscriptionActive = true;
                link.value = subscriptionUrl(response.data.path);
                field.hidden = false;
                link.select();
            } else {
                await api.delete(path);
                _subscriptionActive = false;
                field.hidden = true;
                link.value = '';
                if (revoke.isConnected) showToast('已撤销订阅链接', 'success');
            }
        } catch (error) {
            if (issue.isConnected) showToast(errorMessage(error, '订阅操作失败'), 'error');
        } finally {
            issue.disabled = false;
            syncStatus();
        }
    };
    issue.onclick = () => manageLink(true);
    revoke.onclick = () => manageLink(false);
    link.onclick = () => link.select();
    copy.onclick = async () => {
        if (!link.value) return;
        try {
            await navigator.clipboard.writeText(link.value);
            showToast('已复制订阅链接', 'success');
        } catch {
            // 非安全上下文没有剪贴板接口，回退到选中输入框，由用户手动复制。
            link.select();
            showToast('请手动复制已选中的链接', 'info');
        }
    };
}

async function loadAndRender(isCurrent) {
    try {
        const response = await api.get('/settings');
        if (!isCurrent()) return;
        _settings = response.data;
        _subscriptionActive = _settings.calendar_subscription_active;
        _loadError = '';
        setUserTimeZone(_settings.timezone);
    } catch (error) {
        if (!isCurrent()) return;
        _settings = null;
        _loadError = errorMessage(error);
        showToast(`加载设置失败：${_loadError}`, 'error');
    }
    if (isCurrent()) renderPage();
}

// 路由生命周期：render 可等待首屏数据，destroy 使所有在途请求立即失效。
export async function render(container) {
    destroy();
    _container = container;
    _loadError = '';
    renderPage();
    await loadAndRender(_gate.snapshot());
}

export function destroy() {
    _gate.invalidate();
    _container = null;
    _settings = null;
    _saving = false;
    _loggingOut = false;
}
