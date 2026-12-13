import { api } from '../api.js';
import { showToast } from '../components/toast.js';
import { errorMessage, finiteNumber, formatAmount, isValidDateInput, nonNegativeInteger, records } from '../utils/format.js';
import { derivePresetRange, fetchItemRangeBounds, RANGE_PRESET_OPTIONS } from '../utils/date_ranges.js';
import { todayInUserTimeZone } from '../utils/timezone.js';
import { bindEnterAction, escapeHtml } from '../utils/ui.js';

const MODULES = ['ledger', 'note', 'diary', 'task', 'event'];
let page      = null;

function summaryCard(title, rows, url) {
    return `<section class="stats-card"><h3><a href="#/${url}">${title}</a></h3>
        <dl>${rows.map(([label, value]) => `<div><dt>${escapeHtml(label)}</dt><dd>${escapeHtml(String(value))}</dd></div>`).join('')}</dl></section>`;
}

function cards([ledger, notes, diary, tasks, events], currency) {
    const money   = ledger.by_currency?.[currency] || {};
    const n       = nonNegativeInteger;
    const note    = notes.summary || {};
    const journal = diary.summary || {};
    return [
        summaryCard('日程', [['日程数', n(events.total)], ...records(events.by_category).map(row => [row.category, n(row.count)])], 'events'),
        summaryCard('待办', [['新增', n(tasks.created_count)], ['完成', n(tasks.completed_count)], ['取消', n(tasks.cancelled_count)]], 'tasks'),
        summaryCard('账本', [['收入', formatAmount(money.income, currency)], ['支出', formatAmount(money.expense, currency)],
            ['转账', formatAmount(money.transfer, currency)], ['结余', formatAmount(money.balance, currency)], ['笔数', n(money.count)]], 'ledger'),
        summaryCard('笔记', [['笔记数', n(note.total_count)], ['近七天新增', n(note.week_new_count)], ['平均字数', finiteNumber(note.average_length)]], 'notes'),
        summaryCard('日记', [['篇数', n(journal.entry_count)], ['总字数', n(journal.total_words)], ['最长连续天数', n(journal.period_longest_streak)]], 'diary'),
    ].join('');
}

function paint(state) {
    const root = state.root;
    root.innerHTML = `<div class="stats-shell"><header class="pendo-page-header"><h2>统计</h2></header>
        <div class="stats-toolbar"><div class="stats-range-tabs" role="group" aria-label="统计周期">
        ${RANGE_PRESET_OPTIONS.map(({key,label}) => `<button class="stats-range-btn ${key === state.range ? 'active' : ''}" data-range="${key}" aria-pressed="${key === state.range}">${label}</button>`).join('')}
        </div>${state.range === 'custom' ? `<div class="stats-custom-range">
        <label>开始日期 <input type="date" id="stats-custom-start" value="${state.start}"></label>
        <label>结束日期 <input type="date" id="stats-custom-end" value="${state.end}"></label>
        <button class="btn btn-secondary" id="stats-custom-apply">应用</button></div>` : ''}
        <label>账本币种 <input id="stats-currency" maxlength="3" size="4" value="${state.currency}"></label>
        <button class="btn btn-secondary" id="stats-currency-apply">切换币种</button></div>
        <div class="stats-wall" aria-live="polite">${state.content}</div></div>`;
    root.querySelectorAll('.stats-range-btn[data-range]').forEach(button => {
        button.onclick = () => {
            if (button.dataset.range === state.range) return;
            state.range = button.dataset.range;
            return load(state);
        };
    });
    const start      = root.querySelector('#stats-custom-start');
    const end        = root.querySelector('#stats-custom-end');
    const applyDates = () => {
        if (!isValidDateInput(start.value) || !isValidDateInput(end.value)) return showToast('请填写有效日期', 'warning');
        if (start.value > end.value) return showToast('开始日期不能晚于结束日期', 'warning');
        if (start.value === state.start && end.value === state.end) return;
        state.start = start.value;
        state.end = end.value;
        return load(state);
    };
    if (state.range === 'custom') {
        root.querySelector('#stats-custom-apply').onclick = applyDates;
        bindEnterAction(start, applyDates);
        bindEnterAction(end, applyDates);
    }
    const input         = root.querySelector('#stats-currency');
    const applyCurrency = () => {
        const currency = input.value.trim().toUpperCase();
        if (!/^[A-Z]{3}$/.test(currency)) return showToast('请输入三位币种代码，如 CNY、USD', 'warning');
        if (currency === state.currency) return;
        state.currency = currency;
        return load(state);
    };
    root.querySelector('#stats-currency-apply').onclick = applyCurrency;
    bindEnterAction(input, applyCurrency);
}

async function load(state) {
    const version = ++state.version;
    const {range, currency} = state;
    const dates = derivePresetRange(range, {customStart:state.start, customEnd:state.end});
    state.content = '正在加载统计…';
    paint(state);
    try {
        const results = await Promise.all(MODULES.map(async type => {
            const {start, end} = range === 'all'
                ? await fetchItemRangeBounds(api, {type, currency:type === 'ledger' ? currency : undefined})
                : dates;
            if (page !== state || state.version !== version) return {};
            const span = {start_date:start, end_date:end};
            let response;
            if (type === 'ledger') response = await api.get('/stats/ledger', {...span, currency});
            else if (type === 'diary' || type === 'note') {
                const path = type === 'note' ? '/stats/notes/overview' : '/stats/diary/overview';
                response = await api.get(path, {...span, summary_only:true, today:type === 'note' && todayInUserTimeZone() < end ? todayInUserTimeZone() : end});
            } else response = await api.get(`/stats/${type}s`, {range:`${start}..${end}`});
            return response?.data || {};
        }));
        if (page !== state || state.version !== version) return;
        state.content = cards(results, currency);
    } catch (error) {
        if (page !== state || state.version !== version) return;
        state.content = '统计暂时不可用';
        showToast(`加载统计失败：${errorMessage(error)}`, 'error');
    }
    paint(state);
}

export function render(container) {
    const {start, end} = derivePresetRange('month');
    page = {root: container, range:'month', currency:'CNY', start, end, version:0, content:''};
    return load(page);
}

export function destroy() {
    page = null;
}
