/** 统计页：上面是读数、关键洞察和全年活动，下面按模块把各种图表排成瀑布流。没有数据的模块只占一行。 */

import { api } from '../api.js';
import { columnChart, heatGrid, rankList, stackBar, trendChart, yearCalendar } from '../components/charts.js';
import { showToast } from '../components/toast.js';
import { derivePresetRange, RANGE_PRESET_OPTIONS } from '../utils/date_ranges.js';
import { errorMessage, formatAmount, formatMoneyCompact, isValidDateInput } from '../utils/format.js';
import { bindEnterAction, escapeHtml, pageHeader } from '../utils/ui.js';

const WEEKDAYS   = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];
const SLOTS      = ['凌晨', '早上', '上午', '中午', '下午', '傍晚', '夜里']; // 0、6、9、12、14、18、21 点起
const PRIORITIES = ['紧急', '高', '中', '低', '最低'];
const KINDS      = { event: '日程', task: '待办', ledger: '账目', note: '笔记', diary: '日记' };
// 多系列图的颜色。待办的三色用调色板校验脚本挑过，两两之间在色盲和正常视觉下都分得开。
const COLORS = {
    income   : 'var(--mint)',
    expense  : 'var(--red)',
    previous : 'var(--cream)',
    created  : 'var(--violet)',
    done     : 'var(--mint)',
    cancelled: 'var(--amber)',
};
const MODULES = {
    ledger: { name: '收支', color: 'var(--color-ledger)' },
    tasks : { name: '待办', color: 'var(--color-tasks)' },
    events: { name: '日程', color: 'var(--color-events)' },
    notes : { name: '笔记', color: 'var(--color-notes)' },
    diary : { name: '日记', color: 'var(--color-diary)' },
};

let page = null;

const count = (value) => `${Math.round(value).toLocaleString('zh-CN')}`;

/** 一张图表卡片：模块名、标题、一句说明和图。 */
function card(module, title, subtitle, body) {
    return `
        <section class="panel stats-card" data-module="${module}">
            <header>
                <span class="stats-module">${MODULES[module].name}</span>
                <h3>${escapeHtml(title)}</h3>
                ${subtitle ? `<p>${escapeHtml(subtitle)}</p>` : ''}
            </header>
            ${body}
        </section>`;
}

function emptyModule(module, text) {
    return `<section class="panel stats-card stats-card-empty" data-module="${module}"><span class="stats-module">${MODULES[module].name}</span><p>${escapeHtml(text)}</p></section>`;
}

/* 各模块的卡片 */

function ledgerCards(data, labels, currency) {
    const { totals, trend } = data.ledger;
    if (!totals.count) return [emptyModule('ledger', `这段时间没有 ${currency} 账目。`)];
    const money   = (value) => formatAmount(value, currency);
    const compact = (value) => formatMoneyCompact(value, currency);
    const cards   = [
        card('ledger', '收支走势', `收入 ${money(totals.income)}，支出 ${money(totals.expense)}。`, trendChart({
            labels,
            series: [
                { name: '支出', color: COLORS.expense, values: trend.map((row) => row.expense) },
                { name: '收入', color: COLORS.income, values: trend.map((row) => row.income) },
            ],
            format: compact,
            label : '收支走势',
        })),
    ];
    if (data.ledger.expense_categories.length) {
        cards.push(card('ledger', '支出分类', '钱主要花在哪里。', rankList({ rows: data.ledger.expense_categories, color: COLORS.expense, format: money, label: '支出分类' })));
    }
    if (data.ledger.income_categories.length) {
        cards.push(card('ledger', '收入来源', '进账来自哪些分类。', rankList({ rows: data.ledger.income_categories, color: COLORS.income, format: money, label: '收入来源' })));
    }
    cards.push(card('ledger', '同比 · 环比', `截至所选时段的近 ${data.ledger.months.length} 个月，短横是去年同月的支出。`, columnChart({
        labels: data.ledger.months.map((row) => `${Number(row.month.slice(5))}月`),
        series: [
            { name: '收入', color: COLORS.income, values: data.ledger.months.map((row) => row.income) },
            { name: '支出', color: COLORS.expense, values: data.ledger.months.map((row) => row.expense) },
        ],
        marker: { name: '去年同月支出', color: COLORS.previous, values: data.ledger.months.map((row) => row.yoy_expense) },
        format: compact,
        label : '近几个月的收支对比',
    })));
    if (totals.expense) {
        cards.push(card('ledger', '单笔金额分布', '每笔支出多少钱（元）：<20 是不到 20 元，1000+ 是 1000 元以上。', columnChart({
            labels: data.ledger.amounts.map((row) => row.label),
            series: [{ name: '笔数', color: COLORS.expense, values: data.ledger.amounts.map((row) => row.value) }],
            format: (value) => `${count(value)} 笔`,
            label : '单笔支出金额分布',
        })));
        cards.push(card('ledger', '星期分布', '一周里哪几天花得多。', columnChart({
            labels: WEEKDAYS,
            series: [{ name: '支出', color: COLORS.expense, values: data.ledger.weekdays }],
            format: compact,
            label : '按星期的支出',
        })));
        cards.push(card('ledger', '支出账户', '支出从哪些账户付出。', rankList({ rows: data.ledger.accounts, color: COLORS.expense, format: money, label: '支出账户' })));
    }
    return cards;
}

function taskCards(data, labels) {
    const { totals, flow } = data.tasks;
    if (!totals.created && !totals.done && !totals.cancelled && !totals.open) return [emptyModule('tasks', '这段时间没有待办。')];
    const items   = (value) => `${count(value)} 项`;
    const outcome = totals.done + totals.cancelled
        ? stackBar({
            parts: [
                { name: '完成', value: totals.done, color: COLORS.done },
                { name: '取消', value: totals.cancelled, color: COLORS.cancelled },
            ],
            format: items,
            label : '时段内完成和取消的待办',
        })
        : '<p class="empty">这段时间没有完成或取消的待办。</p>';
    const cards   = [
        card('tasks', '待办结果', `时段内新增 ${totals.created} 项，结束的待办里完成和取消各占多少。现在还有 ${totals.open} 项没完成。`, outcome),
        card('tasks', '新增与收口', '每段时间新建、完成和取消了多少。', trendChart({
            labels,
            series: [
                { name: '新增', color: COLORS.created, values: flow.map((row) => row.created) },
                { name: '完成', color: COLORS.done, values: flow.map((row) => row.done) },
                { name: '取消', color: COLORS.cancelled, values: flow.map((row) => row.cancelled) },
            ],
            format: items,
            label : '待办的新增与收口',
        })),
    ];
    if (totals.open) {
        cards.push(card('tasks', '优先级分布', '没完成的待办里，高优先的有没有堆着。', columnChart({
            labels: PRIORITIES,
            series: [{ name: '未完成', color: MODULES.tasks.color, values: data.tasks.priorities.map((row) => row.value) }],
            format: items,
            label : '未完成待办的优先级',
        })));
        cards.push(card('tasks', '计划分布', '没完成的待办排在什么时候。', rankList({ rows: data.tasks.plans.filter((row) => row.value), color: MODULES.tasks.color, format: items, label: '未完成待办的计划日期' })));
    }
    if (data.tasks.categories.length) {
        cards.push(card('tasks', '待办分类', '没完成的待办压在哪些分类。', rankList({ rows: data.tasks.categories, color: MODULES.tasks.color, format: items, label: '未完成待办的分类' })));
    }
    return cards;
}

function eventCards(data, labels) {
    const events = data.events;
    if (!events.total) return [emptyModule('events', '这段时间没有日程。')];
    const items = (value) => `${count(value)} 场`;
    return [
        card('events', '日程密度', `共 ${events.total} 场安排。`, trendChart({
            labels,
            series: [{ name: '日程', color: MODULES.events.color, values: events.density }],
            format: items,
            label : '日程密度',
        })),
        card('events', '常见时段', '一天里哪些时段最常被安排占据。', columnChart({
            labels: SLOTS,
            series: [{ name: '日程', color: MODULES.events.color, values: events.slots }],
            format: items,
            label : '日程的时段分布',
        })),
        card('events', '周内时段', '安排更容易扎堆在哪几天的哪个时段。', heatGrid({
            rows   : WEEKDAYS,
            columns: SLOTS,
            values : events.heat,
            color  : MODULES.events.color,
            format : items,
            label  : '一周七天各时段的日程数',
        })),
        card('events', '日程分类', '安排都是哪类事。', rankList({ rows: events.categories, color: MODULES.events.color, format: items, label: '日程分类' })),
    ];
}

function noteCards(data, labels) {
    const notes = data.notes;
    if (!notes.total) return [emptyModule('notes', '这段时间没有新笔记。')];
    const items = (value) => `${count(value)} 条`;
    const cards = [
        card('notes', '笔记节奏', `新增 ${notes.total} 条，${Math.round(notes.summary.tagged_rate * 100)}% 带标签。`, trendChart({
            labels,
            series: [{ name: '笔记', color: MODULES.notes.color, values: notes.trend }],
            format: items,
            label : '笔记节奏',
        })),
    ];
    if (notes.categories.length) cards.push(card('notes', '笔记分类', '知识沉淀在哪些主题。', rankList({ rows: notes.categories, color: MODULES.notes.color, format: items, label: '笔记分类' })));
    if (notes.tags.length) cards.push(card('notes', '高频标签', '用得最多的标签。', rankList({ rows: notes.tags, color: MODULES.notes.color, format: items, label: '高频标签' })));
    return cards;
}

function diaryCards(data, labels) {
    const { summary, trend, moods, templates } = data.diary;
    if (!summary.entry_count) return [emptyModule('diary', '这段时间没有日记。')];
    const cards = [
        card('diary', '书写密度', `写了 ${summary.entry_count} 篇、${count(summary.total_words)} 字，最长连续 ${summary.period_longest_streak} 天。`, trendChart({
            labels,
            series: [{ name: '字数', color: MODULES.diary.color, values: trend.map((row) => row.words) }],
            format: (value) => `${count(value)} 字`,
            label : '日记字数',
        })),
    ];
    if (trend.some((row) => row.mood !== null)) {
        cards.push(card('diary', '心情走势', '心情分数的平均值，没写日记的时段断开。', trendChart({
            labels,
            series: [{ name: '心情', color: MODULES.diary.color, values: trend.map((row) => row.mood) }],
            format: (value) => `${Number(value).toFixed(1)} 分`,
            label : '心情走势',
        })));
    }
    if (moods.length) cards.push(card('diary', '心情分布', '常见的情绪落点。', rankList({ rows: moods, color: MODULES.diary.color, format: (value) => `${count(value)} 篇`, label: '心情分布' })));
    if (templates.length) cards.push(card('diary', '模板使用', '常用的日记模板。', rankList({ rows: templates, color: MODULES.diary.color, format: (value) => `${count(value)} 次`, label: '模板使用' })));
    return cards;
}

/* 读数、洞察和全年活动 */

function tiles(data, currency) {
    const { ledger, tasks, events, notes, diary } = data;
    const rows = [
        ['events', '日程', `${events.total}`, '场安排'],
        ['tasks', '完成待办', `${tasks.totals.done}`, `新增 ${tasks.totals.created} 项`],
        ['ledger', '支出', formatMoneyCompact(ledger.totals.expense, currency), `${ledger.totals.count} 笔账目`],
        ['ledger', '结余', formatMoneyCompact(ledger.totals.balance, currency), `收入 ${formatMoneyCompact(ledger.totals.income, currency)}`],
        ['notes', '新增笔记', `${notes.total}`, `平均 ${Math.round(notes.summary.average_length)} 字`],
        ['diary', '日记', `${diary.summary.entry_count}`, `${count(diary.summary.total_words)} 字`],
    ];
    return `<div class="stats-tiles">${rows
        .map(([module, title, value, note]) => `
            <div class="tile stats-tile" data-module="${module}">
                <span>${escapeHtml(title)}</span>
                <strong class="readout">${escapeHtml(value)}</strong>
                <small>${escapeHtml(note)}</small>
            </div>`)
        .join('')}</div>`;
}

function insights(data, currency) {
    const { ledger, tasks, events, notes, diary } = data;
    const lines = [];
    const top   = ledger.expense_categories[0];
    if (top && ledger.totals.expense) {
        lines.push(`支出最多的是「${top.name}」，${formatAmount(top.value, currency)}，占 ${Math.round((top.value / ledger.totals.expense) * 100)}%。`);
    }
    if (events.total) {
        const cells = events.heat.flatMap((row, day) => row.map((value, slot) => ({ value, day, slot })));
        const busy  = cells.reduce((best, cell) => (cell.value > best.value ? cell : best));
        lines.push(`日程最常落在${WEEKDAYS[busy.day]}${SLOTS[busy.slot]}，${busy.value} 场。`);
    }
    if (tasks.totals.created || tasks.totals.done) lines.push(`新增 ${tasks.totals.created} 项待办，完成 ${tasks.totals.done} 项，取消 ${tasks.totals.cancelled} 项。`);
    if (diary.summary.entry_count) lines.push(`写了 ${diary.summary.entry_count} 篇日记，最长连续 ${diary.summary.period_longest_streak} 天。`);
    if (notes.total) lines.push(`新增 ${notes.total} 条笔记，${Math.round(notes.summary.tagged_rate * 100)}% 带标签。`);
    return `
        <section class="panel stats-insights">
            <h3>关键洞察</h3>
            ${lines.length ? `<ul>${lines.map((line) => `<li>${escapeHtml(line)}</li>`).join('')}</ul>` : '<p class="empty">这段时间还没有记录。</p>'}
        </section>`;
}

function activity(data) {
    const { year, kinds, days } = data.activity;
    const total = days.reduce((sum, [, ...counts]) => sum + counts.reduce((a, b) => a + b, 0), 0);
    return `
        <section class="panel stats-activity">
            <h3>${year} 年全年活动</h3>
            <p>每天新增的日程、待办、账目、笔记和日记，全年 ${count(total)} 条。时段只决定看哪一年。</p>
            ${yearCalendar({ year, kinds: kinds.map((kind) => KINDS[kind]), days, color: 'var(--gold)', label: `${year} 年每天的记录数` })}
        </section>`;
}

/* 页面 */

function header(state) {
    const ranges = RANGE_PRESET_OPTIONS.map(({ key, label }) => `<button type="button" class="seg" data-range="${key}" aria-pressed="${key === state.range}">${label}</button>`).join('');
    const coins  = state.currencies.length > 1
        ? `<div class="stats-switch" role="group" aria-label="账本币种">${state.currencies.map((code) => `<button type="button" class="seg" data-currency="${code}" aria-pressed="${code === state.currency}">${code}</button>`).join('')}</div>`
        : '';
    const span = state.data ? `${state.data.range.start} 到 ${state.data.range.end}` : '所选时段';
    return pageHeader({
        eyebrow : 'STATISTICS',
        title   : '统计',
        subtitle: `${span}，各模块的走势、分布和排行。`,
        actions : `<div class="stats-switch" role="group" aria-label="统计时段">${ranges}</div>${coins}`,
    });
}

function customRange(state) {
    if (state.range !== 'custom') return '';
    return `
        <div class="panel stats-custom">
            <label>开始日期 <input type="date" id="stats-start" value="${state.start}"></label>
            <label>结束日期 <input type="date" id="stats-end" value="${state.end}"></label>
            <button type="button" class="btn btn-secondary" id="stats-apply">应用</button>
        </div>`;
}

function paint(state) {
    const data = state.data;
    let body   = `<p class="empty">${escapeHtml(state.message)}</p>`;
    if (data) {
        const labels = data.range.buckets;
        const wall   = [
            ...ledgerCards(data, labels, data.currency),
            ...taskCards(data, labels),
            ...eventCards(data, labels),
            ...noteCards(data, labels),
            ...diaryCards(data, labels),
        ];
        body = `
            ${tiles(data, data.currency)}
            <div class="stats-lead">${insights(data, data.currency)}${activity(data)}</div>
            <div class="stats-wall">${wall.join('')}</div>`;
    }
    state.root.innerHTML = `<div class="page stats-page">${header(state)}${customRange(state)}<div aria-live="polite">${body}</div></div>`;

    state.root.querySelectorAll('[data-range]').forEach((button) => {
        button.onclick = () => {
            if (button.dataset.range === state.range) return;
            state.range = button.dataset.range;
            if (state.range === 'custom') return paint(state);
            return load(state);
        };
    });
    state.root.querySelectorAll('[data-currency]').forEach((button) => {
        button.onclick = () => {
            if (button.dataset.currency === state.currency) return;
            state.currency = button.dataset.currency;
            return load(state);
        };
    });
    if (state.range === 'custom') {
        const start = state.root.querySelector('#stats-start');
        const end   = state.root.querySelector('#stats-end');
        const apply = () => {
            if (!isValidDateInput(start.value) || !isValidDateInput(end.value)) return showToast('请填写有效日期', 'warning');
            if (start.value > end.value) return showToast('开始日期不能晚于结束日期', 'warning');
            state.start = start.value;
            state.end   = end.value;
            return load(state);
        };
        state.root.querySelector('#stats-apply').onclick = apply;
        bindEnterAction(start, apply);
        bindEnterAction(end, apply);
    }
}

async function load(state) {
    const version = ++state.version;
    const dates   = derivePresetRange(state.range, { customStart: state.start, customEnd: state.end });
    const params  = state.range === 'all' ? { range: 'all' } : { start_date: dates.start, end_date: dates.end };
    state.message = '正在加载统计…';
    paint(state);
    try {
        const response = await api.get('/stats/overview', { ...params, currency: state.currency });
        if (page !== state || state.version !== version) return;
        state.data       = response.data;
        state.currencies = response.data.currencies;
        if (state.currencies.length && !state.currencies.includes(state.currency)) {
            state.currency = state.currencies[0];
            return load(state);
        }
    } catch (error) {
        if (page !== state || state.version !== version) return;
        state.data    = null;
        state.message = '统计暂时不可用';
        showToast(`加载统计失败：${errorMessage(error)}`, 'error');
    }
    paint(state);
}

export function render(container) {
    const { start, end } = derivePresetRange('month');
    page = { root: container, range: 'month', currency: 'CNY', currencies: [], start, end, version: 0, data: null, message: '' };
    return load(page);
}

export function destroy() {
    page = null;
}
