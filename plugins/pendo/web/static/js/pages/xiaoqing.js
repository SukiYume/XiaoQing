/** Pendo Web 的“小青”页：她替你办的事、等你点头的事、你的定时任务、主动素材账本和她记着的关于你的那一页。
 *
 * 数据来自 /api/xiaoqing，服务端以登录的人此刻在私聊里的身份向小青的各插件取；哪一块的插件不在或关着，
 * 那一块显示不可用。所有来自模型和聊天的文字都经 escapeHtml 转义后再放进页面。
 */

import { api } from '../api.js';
import { showConfirmModal } from '../components/modal.js';
import { showToast } from '../components/toast.js';
import { errorMessage, isRecord, nonNegativeInteger, previewText, records, textValue } from '../utils/format.js';
import { formatZonedDateTime } from '../utils/timezone.js';
import { escapeHtml } from '../utils/ui.js';

const STATUS_WORDS = Object.freeze({
    done: '办完了',
    failed: '没办成',
    needs_user: '等你回答',
    cancelled: '停下了',
    interrupted: '被打断了',
});

let _container        = null;
let _data             = null;
let _loadError        = '';
let _busy             = false;
let _lifecycleVersion = 0;

function isCurrentLifecycle(container, version) {
    return _container === container && _lifecycleVersion === version;
}

// 服务端的时刻是 Unix 秒，按用户时区显示。
function when(seconds) {
    return formatZonedDateTime(Number(seconds) * 1000, '—');
}

// 渲染片段：标题和说明是页面自己的文字，卡片里的内容来自服务端，全部转义。
function panel(title, description, body) {
    return `
        <section class="settings-panel">
            <h3>${escapeHtml(title)}</h3>
            ${description ? `<p>${escapeHtml(description)}</p>` : ''}
            ${body}
        </section>`;
}

function card(title, detail, action = '') {
    return `
        <div class="settings-callout-card${action ? ' settings-transfer-card' : ''}">
            <div class="settings-callout-copy">
                <div class="settings-callout-title xiaoqing-text">${escapeHtml(title)}</div>
                ${detail ? `<div class="settings-callout-desc xiaoqing-text">${escapeHtml(detail)}</div>` : ''}
            </div>
            ${action}
        </div>`;
}

function listOrEmpty(items, emptyText) {
    return items.length ? items.join('') : `<p class="xiaoqing-empty">${escapeHtml(emptyText)}</p>`;
}

function button(action, id, label, tone) {
    return `<button type="button" class="btn btn-sm ${tone}" data-action="${action}" data-id="${escapeHtml(id)}" ${_busy ? 'disabled' : ''}>${escapeHtml(label)}</button>`;
}

function agentPanels(agent) {
    if (!isRecord(agent)) {
        return [panel('她替你办的事', '小青 agent 现在不可用：没有装、关着或正在重载。', '')];
    }
    const approvals = records(agent.approvals).map((item) => card(
        textValue(item.what),
        `${when(item.expires_at)} 前有效`,
        `<div class="xiaoqing-actions">${button('approve', textValue(item.id), '同意', 'btn-primary')}${button('reject', textValue(item.id), '不要', 'btn-secondary')}</div>`,
    ));
    const running = records(agent.running).map((task) => card(
        textValue(task.request),
        `${textValue(task.activity)} · 第 ${nonNegativeInteger(task.steps)} 步 · ${when(task.started_at)} 开始`,
    ));
    const recent = records(agent.recent).map((task) => card(
        textValue(task.request),
        [`${STATUS_WORDS[task.status] || textValue(task.status)} · ${when(task.finished_at)}`, textValue(task.result)]
            .filter(Boolean)
            .join('\n'),
    ));
    const schedules = records(agent.schedules).map((entry) => card(
        textValue(entry.task),
        `${entry.repeat ? `${textValue(entry.repeat)}，` : ''}下次 ${when(entry.next_run_at)}`,
        button('delete-schedule', textValue(entry.id), '删除', 'btn-danger'),
    ));
    return [
        panel(
            '等你点头的事',
            '定时任务到点时没有人在场，写入和对外的动作停在这里。同意就照存下来的原样执行，权限按你现在的身份。',
            listOrEmpty(approvals, '现在没有。'),
        ),
        panel('在跑的任务', '', listOrEmpty(running, '现在没有在跑的任务。')),
        panel('最近的任务', '你私聊里最近办完的事。', listOrEmpty(recent, '还没有。')),
        panel('定时任务', '你让她以后再办、或者每隔一段时间办一次的事。', listOrEmpty(schedules, '现在没有排着的定时任务。')),
    ];
}

function ledgerPanel(ledger) {
    if (!isRecord(ledger)) return panel('主动素材账本', '账本现在不可用：没有装、关着或正在重载。', '');
    const offers = records(ledger.offers).map((offer) => card(
        textValue(offer.title),
        [`来自 ${textValue(offer.source)} · ${textValue(offer.kind)}`, offer.due_at ? `时间 ${when(offer.due_at)}` : '']
            .filter(Boolean)
            .join(' · '),
    ));
    const outcomes = Object.entries(isRecord(ledger.outcomes) ? ledger.outcomes : {}).flatMap(
        ([source, kinds]) => Object.entries(isRecord(kinds) ? kinds : {}).map(([kind, counts]) => (
            `<li>${escapeHtml(source)} · ${escapeHtml(kind)}：说了 ${nonNegativeInteger(counts?.spoken)} 次，`
            + `有人接 ${nonNegativeInteger(counts?.engaged)} 次，推开 ${nonNegativeInteger(counts?.declined)} 次</li>`
        )),
    );
    const enabled = ledger.enabled === true;
    return panel('主动素材账本', '小青会从收集的素材里挑选合适的话题，主动和你聊。', `
        <div class="settings-toggle-row xiaoqing-ledger-toggle">
            <div>
                <label class="settings-toggle-title" for="xiaoqing-ledger">收集主动素材</label>
                <div class="settings-toggle-desc" id="xiaoqing-ledger-status">${enabled ? '已开启' : '已关闭'}${ledger.default === true ? ' · 跟随默认设置' : ''}</div>
            </div>
            <label class="settings-switch">
                <input type="checkbox" id="xiaoqing-ledger" aria-describedby="xiaoqing-ledger-status" ${enabled ? 'checked' : ''} ${_busy ? 'disabled' : ''}>
                <span class="settings-slider" aria-hidden="true"></span>
            </label>
        </div>
        <h4 class="xiaoqing-subtitle">还没说的（${offers.length} 条）</h4>
        ${listOrEmpty(offers, '现在没有。')}
        <h4 class="xiaoqing-subtitle">说过的各类素材</h4>
        ${outcomes.length ? `<ul class="xiaoqing-outcomes">${outcomes.join('')}</ul>` : '<p class="xiaoqing-empty">还没有。</p>'}`);
}

function memoryPanel(memory) {
    if (!isRecord(memory)) return panel('她眼里的你', '统一记忆现在不可用：没有装、关着或正在重载。', '');
    const page     = memory.page || {};
    const sections = records(page.sections).map(section => {
        const rows = records(section.items).map(item =>
            `<li>${escapeHtml(item.text)} <small>${escapeHtml(item.source)}${item.confirmed_at ? ` · 最近印证 ${escapeHtml(when(item.confirmed_at))}` : ""}</small></li>`
        );
        return `<h4 class="xiaoqing-subtitle">${escapeHtml(section.title)}</h4><ul class="xiaoqing-page">${rows.join('')}</ul>`;
    });
    const updated = page.updated_at ? `<p>画像更新于 ${escapeHtml(when(page.updated_at))}</p>` : '';
    const brief   = page.brief ? `<p>${escapeHtml(page.brief)}</p>` : '';
    return panel('她眼里的你', '画像随记忆整理更新。每条标出来源与最近印证时间，近期安排读取你当前的 Pendo 记录。', updated + brief + sections.join('') || '<p class="xiaoqing-empty">还没有。</p>');
}

function renderPage() {
    if (!_container) return;
    if (!_data) {
        _container.innerHTML = `
            <div class="settings-shell" aria-busy="${_loadError ? 'false' : 'true'}">
                <div class="settings-panel" role="status" aria-live="polite">
                    <h3>${_loadError ? '加载失败' : '正在加载...'}</h3>
                    ${_loadError ? `<p>${escapeHtml(_loadError)}</p><button class="btn btn-primary" id="xiaoqing-retry" type="button">重新加载</button>` : ''}
                </div>
            </div>`;
        const retry = _container.querySelector('#xiaoqing-retry');
        if (retry) retry.onclick = () => void reload(_container, _lifecycleVersion);
        return;
    }
    _container.innerHTML = `
        <div class="settings-shell">
            <div class="settings-stack">
                <section class="settings-hero pendo-page-header">
                    <div>
                        <span class="eyebrow"><i></i>XIAOQING</span>
                        <h2>小青</h2>
                        <p>她替你办的事、等你点头的事、你的主动素材账本和她记着的关于你的事。</p>
                    </div>
                </section>
                <section class="settings-layout">
                    <div class="settings-main-stack">${agentPanels(_data.agent).join('')}</div>
                    <div class="settings-side-stack">${ledgerPanel(_data.ledger)}${memoryPanel(_data.memory)}</div>
                </section>
            </div>
        </div>`;
    attachListeners();
}

// 写操作：同一时刻只做一件，做完重新取一次；迟到的响应不覆盖新页面。
async function act(run, done) {
    if (_busy || !_container) return;
    const container = _container;
    const version   = _lifecycleVersion;
    _busy = true;
    renderPage();
    try {
        const response = await run();
        if (isCurrentLifecycle(container, version)) done(response);
    } catch (error) {
        if (isCurrentLifecycle(container, version)) showToast(errorMessage(error, '没有办成'), 'error');
    } finally {
        if (isCurrentLifecycle(container, version)) {
            _busy = false;
            await reload(container, version);
        }
    }
}

async function decide(id, approve) {
    const item = records(_data?.agent?.approvals).find((entry) => entry.id === id);
    if (approve) {
        const confirmed = await showConfirmModal({
            title: '照原样执行？',
            message: textValue(item?.what, id),
            confirmText: '同意',
            tone: 'info',
        });
        if (!confirmed) return;
    }
    await act(
        () => api.post(`/xiaoqing/approvals/${encodeURIComponent(id)}`, { approve }),
        (response) => showToast(previewText(textValue(response?.data?.text, '好了'), 200), 'success'),
    );
}

async function deleteSchedule(id) {
    const entry     = records(_data?.agent?.schedules).find((item) => item.id === id);
    const confirmed = await showConfirmModal({
        title: '删除定时任务？',
        message: textValue(entry?.task, id),
        confirmText: '删除',
    });
    if (!confirmed) return;
    await act(
        () => api.delete(`/xiaoqing/schedules/${encodeURIComponent(id)}`),
        () => showToast('删掉了', 'success'),
    );
}

async function switchLedger(enabled) {
    await act(
        () => api.put('/xiaoqing/ledger', { enabled }),
        () => showToast(enabled ? '账本打开了' : '账本关上了', 'success'),
    );
}

function attachListeners() {
    if (!_container) return;
    _container.onclick = (event) => {
        const target = event.target?.closest?.('[data-action]');
        if (!target || target.disabled) return;
        const { action, id } = target.dataset;
        if (action === 'approve') void decide(id, true);
        if (action === 'reject') void decide(id, false);
        if (action === 'delete-schedule') void deleteSchedule(id);
    };
    const toggle = _container.querySelector('#xiaoqing-ledger');
    if (toggle) toggle.onchange = () => void switchLedger(toggle.checked);
}

async function reload(container, version) {
    try {
        const response = await api.get('/xiaoqing');
        if (!isCurrentLifecycle(container, version)) return;
        if (!isRecord(response?.data)) throw new TypeError('响应格式无效');
        _data = response.data;
        _loadError = '';
    } catch (error) {
        if (!isCurrentLifecycle(container, version)) return;
        _data = null;
        _loadError = errorMessage(error, '未知错误');
    }
    if (isCurrentLifecycle(container, version)) renderPage();
}

// 路由生命周期：render 等首屏数据，destroy 让在途请求的结果作废。
export async function render(container) {
    destroy();
    const version = _lifecycleVersion;
    _container = container;
    _loadError = '';
    renderPage();
    await reload(container, version);
}

export function destroy() {
    _lifecycleVersion += 1;
    _container = null;
    _data = null;
    _busy = false;
}
