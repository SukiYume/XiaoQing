import { api } from '../api.js';
import { showToast } from '../components/toast.js';
import { confirmAndDelete } from '../components/confirm_delete.js';
import { showModal, closeModal, safeHtml } from '../components/modal.js';
import {
    buildFormHTML,
    captureFormDraft,
    getFormData,
    initFormInteractions,
    reopenWithDraft,
} from '../components/form.js';
import { initCustomSelects, renderFilterSelect } from '../components/custom_select.js';
import { derivePresetRange } from '../utils/date_ranges.js';
import {
    errorMessage,
    isoDate,
    isValidDateInput,
    pad2,
    parseDate,
    trimmedTextValue as textValue,
} from '../utils/format.js';
import {
    createInstantMemory,
    fetchUserTimeZone,
    todayInUserTimeZone,
    zonedDateKey,
    zonedDateParts,
} from '../utils/timezone.js';
import { createLatestGate, emitDataChanged, escapeHtml, subscribeDataChanges } from '../utils/ui.js';

const TODAY           = () => parseDate(todayInUserTimeZone());
const DEFAULT_FILTERS = Object.freeze({
    search: '',
    plan: '',
    category: '',
    status: '',
    customStart: '',
    customEnd: '',
});

const STATUS_META = {
    open: { label: '未完成', tone: 'var(--amber)', bg: 'var(--amber-soft)' },
    done: { label: '已完成', tone: 'var(--mint)', bg: 'var(--mint-soft)' },
    cancelled: { label: '已取消', tone: 'var(--faint)', bg: 'var(--sunken)' },
};
const STATUS_OPTIONS = Object.entries(STATUS_META).map(([value, { label }]) => ({ value, label }));

const PRIORITY_INFO = {
    1: { label: '紧急', color: 'var(--red)' },
    2: { label: '高', color: 'var(--amber)' },
    3: { label: '中', color: 'var(--gold)' },
    4: { label: '低', color: 'var(--mint)' },
    5: { label: '最低', color: 'var(--faint)' },
};
const priorityFlag = (priority) =>
    `<span class="pixel-icon" data-icon="flag" style="color:${priority.color};" aria-hidden="true"></span>`;

const TASK_FIELDS = [
    { name: 'title', label: '标题', type: 'text', required: true },
    { name: 'priority', label: '优先级', type: 'priority', value: 3 },
    { name: 'status', label: '状态', type: 'select', options: STATUS_OPTIONS, selectThemeClass: 'pselect-theme-tasks' },
    { name: 'plan_date', label: '计划日期', type: 'date' },
    { name: 'deadline_at', label: '截止时间', type: 'datetime' },
    { name: 'category', label: '分类', type: 'text', placeholder: '例如：工作、学习' },
    { name: 'content', label: '备注', type: 'textarea' },
];
const PLAN_FILTER_OPTIONS = [
    { value: '', label: '全部计划日期' },
    { value: 'today', label: '今天' },
    { value: 'week', label: '本周' },
    { value: 'month', label: '本月' },
    { value: 'future', label: '更晚' },
    { value: 'undated', label: '未安排日期' },
    { value: 'custom', label: '自定义时间段' },
];
const STATUS_FILTER_OPTIONS = [{ value: '', label: '全部状态' }, ...STATUS_OPTIONS];

// 列表行上的动作对应的目标状态。
const TASK_ACTION_STATUS = { done: 'done', resume: 'open', cancel: 'cancelled' };

let _container              = null;
let _unsubscribeDataChanges = null;
let _viewMode               = 'list';
let _loading                = false;
let _loadError              = '';
let _tasks                  = null;
let _dragTaskId             = null;
let _filters                = { ...DEFAULT_FILTERS };
const _loadGate             = createLatestGate();
const _pendingTaskIds       = new Set();

const isClosed = (task) => task.status !== 'open';

function taskTextCategory(task) {
    return task.category === '未分类' ? '' : task.category;
}

// 计划日期优先，没有时取用户时区的截止日。
function taskPlanDateKey(task) {
    return task.plan_date || zonedDateKey(task.deadline_at);
}

function formatPlanDate(value) {
    const [, month, day] = value.split('-');
    return `${Number(month)}/${Number(day)}`;
}

function describePlanDate(value, todayKey = todayInUserTimeZone()) {
    if (!value) return '未安排日期';
    if (value === todayKey) return `今天 · ${formatPlanDate(value)}`;
    if (value < todayKey) return `已滞后 · ${formatPlanDate(value)}`;
    return `计划 · ${formatPlanDate(value)}`;
}

function planDateMatches(task, todayKey) {
    const plan = _filters.plan;
    if (!plan) return true;

    const planKey = taskPlanDateKey(task);
    if (plan === 'undated') return !planKey;
    if (!planKey) return false;

    if (plan === 'today') return planKey === todayKey;
    if (plan === 'future') return planKey > derivePresetRange('month', { today: todayKey }).end;
    if (plan === 'custom') {
        const [start, end] = [_filters.customStart, _filters.customEnd].sort();
        return planKey >= start && planKey <= end;
    }
    const { start, end } = derivePresetRange(plan, { today: todayKey });
    return planKey >= start && planKey <= end;
}

function formatShortDate(value) {
    const parts = zonedDateParts(value);
    return `${parts.month}/${parts.day} ${pad2(parts.hour)}:${pad2(parts.minute)}`;
}

// 晚上 8 点以后新建的任务默认排到明天。
function defaultTaskPlanDateValue() {
    const now    = new Date();
    const target = parseDate(zonedDateKey(now));
    if (zonedDateParts(now).hour >= 20) target.setDate(target.getDate() + 1);
    return isoDate(target);
}

function buildTaskPayload(formData, userTimeZone, instants) {
    const planDate = textValue(formData.plan_date);
    if (planDate && !isValidDateInput(planDate)) throw new RangeError('请输入有效的计划日期，格式为 YYYY-MM-DD');
    const deadline   = textValue(formData.deadline_at);
    const deadlineAt = deadline ? instants.resolve(deadline, userTimeZone) : '';
    if (deadline && !deadlineAt) throw new RangeError('请输入有效的截止时间');

    return {
        title: textValue(formData.title),
        content: textValue(formData.content),
        category: textValue(formData.category) || '未分类',
        status: formData.status,
        priority: formData.priority,
        plan_date: planDate || null,
        deadline_at: deadlineAt || null,
    };
}

function itemPath(taskId) {
    return `/items/${encodeURIComponent(taskId)}`;
}

// 按优先级、计划日、截止时间、创建时间排序。
function sortTasks(tasks) {
    const keyed = tasks.map((task) => ({
        task,
        key: [
            task.priority,
            taskPlanDateKey(task) || '9999-12-31',
            task.deadline_at || '9999-12-31T99:99:99',
            task.created_at,
        ],
    }));
    keyed.sort((a, b) => {
        for (let i = 0; i < a.key.length; i += 1) {
            if (a.key[i] < b.key[i]) return -1;
            if (a.key[i] > b.key[i]) return 1;
        }
        return 0;
    });
    return keyed.map(({ task }) => task);
}

// 已结束的任务按结束时间从近到远。
function sortDone(tasks) {
    const endedAt = (task) => task.completed_at || task.cancelled_at || task.updated_at;
    return [...tasks].sort((a, b) => endedAt(b).localeCompare(endedAt(a)));
}

function filteredTasks() {
    const keyword  = textValue(_filters.search).toLowerCase();
    const todayKey = todayInUserTimeZone();
    return _tasks.filter((task) => {
        if (!planDateMatches(task, todayKey)) return false;
        if (_filters.category && taskTextCategory(task) !== _filters.category) return false;
        if (_filters.status && task.status !== _filters.status) return false;
        if (!keyword) return true;
        const haystack = [
            task.title,
            task.content,
            task.category,
            taskTextCategory(task),
            taskPlanDateKey(task),
            task.deadline_at,
        ]
            .join('\n')
            .toLowerCase();
        return haystack.includes(keyword);
    });
}

// 筛选后在客户端重新分桶，保证列表、看板和概览数字使用同一份任务集合。
function deriveDisplayModel(tasks) {
    const today    = TODAY();
    const todayKey = isoDate(today);
    const next7End = new Date(today);
    next7End.setDate(next7End.getDate() + 7);
    const next7EndKey  = isoDate(next7End);
    const active       = tasks.filter((task) => !isClosed(task));
    const done         = tasks.filter((task) => task.status === 'done');
    const cancelled    = tasks.filter((task) => task.status === 'cancelled');
    const closed       = [...done, ...cancelled];
    const overdueTasks = [];
    const todayTasks   = [];
    const upNextTasks  = [];
    const laterTasks   = [];
    const backlogTasks = [];

    active.forEach((task) => {
        const planKey = taskPlanDateKey(task);
        if (planKey && planKey < todayKey) overdueTasks.push(task);
        else if (planKey === todayKey) todayTasks.push(task);
        else if (planKey && planKey <= next7EndKey) upNextTasks.push(task);
        else if (planKey) laterTasks.push(task);
        else backlogTasks.push(task);
    });

    const completionDays = Array.from({ length: 7 }, (_, index) => {
        const day = new Date(today);
        day.setDate(day.getDate() - (6 - index));
        const key   = isoDate(day);
        const count = done.filter((task) => zonedDateKey(task.completed_at || task.updated_at) === key).length;
        return { label: `${day.getMonth() + 1}/${day.getDate()}`, count };
    });

    const planCounts = new Map();
    active.forEach((task) => {
        const planKey = taskPlanDateKey(task);
        if (planKey) planCounts.set(planKey, (planCounts.get(planKey) || 0) + 1);
    });
    const planLoad = [...planCounts.entries()]
        .sort(([a], [b]) => a.localeCompare(b))
        .slice(0, 6)
        .map(([plan, count]) => ({ plan, count, share: count / active.length }));

    const closedTasks = sortDone(closed);
    return {
        summary: {
            active_count: active.length,
            focus_count: overdueTasks.length + todayTasks.length,
            overdue_count: overdueTasks.length,
            done_count: done.length,
            cancelled_count: cancelled.length,
            closed_count: closed.length,
            completion_rate: active.length + done.length ? done.length / (active.length + done.length) : 0,
        },
        focus_tasks: [...sortTasks(overdueTasks), ...sortTasks(todayTasks)],
        up_next_tasks: sortTasks(upNextTasks),
        later_tasks: sortTasks(laterTasks),
        backlog_tasks: sortTasks(backlogTasks),
        closed_tasks: closedTasks,
        plan_load: planLoad,
        text_category_count: new Set(active.map(taskTextCategory).filter(Boolean)).size,
        completion_bars: completionDays,
        match_count: tasks.length,
        board_columns: { open: sortTasks(active), closed: closedTasks },
    };
}

function categoryOptions() {
    const categories = [...new Set(_tasks.map(taskTextCategory).filter(Boolean))].sort();
    return [{ value: '', label: '全部分类' }, ...categories.map((category) => ({ value: category, label: category }))];
}

function renderHero(model) {
    const summary = model.summary;
    return `
        <section class="tasks-hero pendo-page-header">
            <div>
                <span class="eyebrow"><i></i>QUEST LOG</span>
                <h2>待办</h2>
                <p>${summary.active_count} 项待完成，${summary.focus_count} 项安排在今天或已逾期。</p>
            </div>
            <div class="tasks-hero-actions">
                <div class="tasks-view-toggle" role="group" aria-label="待办视图">
                    <button type="button" class="tasks-toggle-btn ${_viewMode === 'list' ? 'active' : ''}" id="task-view-list" data-view="list" aria-pressed="${_viewMode === 'list'}">执行列表</button>
                    <button type="button" class="tasks-toggle-btn ${_viewMode === 'board' ? 'active' : ''}" id="task-view-board" data-view="board" aria-pressed="${_viewMode === 'board'}">双栏总览</button>
                </div>
                <button type="button" class="btn btn-primary" id="tasks-add-top">＋ 新建任务</button>
            </div>
        </section>`;
}

function renderInsights(model) {
    const summary    = model.summary;
    const completion = Math.round(summary.completion_rate * 100);
    const maxBar     = Math.max(1, ...model.completion_bars.map((item) => item.count));
    return `
        <section class="tasks-layout">
            <div class="tasks-panel">
                <div class="tasks-panel-head">
                    <div>
                        <h3>执行状态</h3>
                        <p>查看当前推进情况、截止风险和完成节奏。</p>
                    </div>
                        <div class="task-pill">${completion}% 完成率</div>
                </div>
                <div class="tasks-panel-body">
                    <div class="tasks-stat-grid">
                        <div class="tasks-stat-card">
                            <div class="tasks-stat-label">未完成</div>
                            <div class="tasks-stat-value">${summary.active_count}</div>
                            <div class="tasks-stat-meta">包含所有仍需处理的任务</div>
                        </div>
                        <div class="tasks-stat-card">
                            <div class="tasks-stat-label">今天与滞后</div>
                            <div class="tasks-stat-value">${summary.focus_count}</div>
                            <div class="tasks-stat-meta">优先看今天计划和已经拖后的事项</div>
                        </div>
                        <div class="tasks-stat-card">
                            <div class="tasks-stat-label">已滞后</div>
                            <div class="tasks-stat-value">${summary.overdue_count}</div>
                            <div class="tasks-stat-meta">计划日期早于今天的未完成任务</div>
                        </div>
                        <div class="tasks-stat-card">
                            <div class="tasks-stat-label">已结束</div>
                            <div class="tasks-stat-value">${summary.closed_count}</div>
                            <div class="tasks-stat-meta">完成 ${summary.done_count} 项，取消 ${summary.cancelled_count} 项</div>
                        </div>
                    </div>
                    <div class="tasks-meter">
                        ${model.completion_bars
                            .map(
                                (item) => `
                            <div class="tasks-meter-bar">
                                <div class="tasks-meter-value">${item.count}</div>
                                <div class="tasks-meter-stick" style="height:${14 + (item.count / maxBar) * 66}px;"></div>
                                <div class="tasks-meter-label">${item.label}</div>
                            </div>`,
                            )
                            .join('')}
                    </div>
                </div>
            </div>
            <div class="tasks-panel">
                <div class="tasks-panel-head">
                    <div>
                        <h3>计划分布</h3>
                        <p>按计划日期安排任务，使用分类整理不同事项。</p>
                    </div>
                </div>
                <div class="tasks-panel-body">
                    ${
                        model.plan_load.length
                            ? `
                        <div class="tasks-category-list">
                            ${model.plan_load
                                .map(
                                    (item) => `
                                <div class="tasks-category-row">
                                    <div>
                                        <div class="tasks-category-top">
                                            <span class="tasks-category-name">${describePlanDate(item.plan)}</span>
                                            <span class="tasks-category-count">${item.count} 项</span>
                                        </div>
                                        <div class="tasks-category-track">
                                            <div class="tasks-category-fill" style="width:${Math.max(10, Math.round(item.share * 100))}%;"></div>
                                        </div>
                                    </div>
                                    <div class="task-pill">${Math.round(item.share * 100)}%</div>
                                </div>`,
                                )
                                .join('')}
                        </div>`
                            : `<div class="tasks-empty">当前没有带计划日期的未完成任务；如果录入了文字分类，可以直接用上方筛选器查看。</div>`
                    }
                    ${model.text_category_count ? `<div class="task-pill" style="margin-top:14px;">${model.text_category_count} 个文字分类可筛选</div>` : ''}
                </div>
            </div>
        </section>`;
}

function renderFilters() {
    const showCustomRange = _filters.plan === 'custom';
    return `
        <section class="tasks-filter-bar">
            <div class="tasks-filter-field">
                <label for="tasks-filter-search">搜索</label>
                <input id="tasks-filter-search" type="search" placeholder="标题、备注、分类" value="${escapeHtml(_filters.search)}" aria-label="搜索待办">
            </div>
            ${renderFilterSelect({ page: 'tasks', key: 'plan', label: '计划日期', options: PLAN_FILTER_OPTIONS, selected: _filters.plan, placeholder: '全部计划日期' })}
            ${renderFilterSelect({ page: 'tasks', key: 'category', label: '分类', options: categoryOptions(), selected: _filters.category, placeholder: '全部分类' })}
            ${renderFilterSelect({ page: 'tasks', key: 'status', label: '状态', options: STATUS_FILTER_OPTIONS, selected: _filters.status, placeholder: '全部状态' })}
            ${
                showCustomRange
                    ? `
                <div class="tasks-filter-field tasks-filter-field--range">
                    <label>自定义范围</label>
                    <div class="tasks-filter-range">
                        <input id="tasks-filter-plan-start" type="text" inputmode="numeric" pattern="\\d{4}-\\d{2}-\\d{2}" maxlength="10" autocomplete="off" spellcheck="false" placeholder="YYYY-MM-DD" value="${escapeHtml(_filters.customStart)}" aria-label="计划开始日期">
                        <span>至</span>
                        <input id="tasks-filter-plan-end" type="text" inputmode="numeric" pattern="\\d{4}-\\d{2}-\\d{2}" maxlength="10" autocomplete="off" spellcheck="false" placeholder="YYYY-MM-DD" value="${escapeHtml(_filters.customEnd)}" aria-label="计划结束日期">
                    </div>
                </div>`
                    : ''
            }
        </section>`;
}

function taskRowHTML(task) {
    const priority     = PRIORITY_INFO[task.priority];
    const status       = STATUS_META[task.status];
    const closed       = isClosed(task);
    const textCategory = taskTextCategory(task);
    const planKey      = taskPlanDateKey(task);
    const scheduleText = closed
        ? `${task.status === 'cancelled' ? '结束于' : '完成于'} · ${formatShortDate(task.completed_at || task.cancelled_at || task.updated_at)}`
        : task.deadline_at
          ? `${planKey < todayInUserTimeZone() ? '已滞后' : '截止'} · ${formatShortDate(task.deadline_at)}`
          : describePlanDate(planKey);
    const taskId = escapeHtml(task.id);
    const pending = _pendingTaskIds.has(task.id);
    const pendingAttrs = pending ? ' disabled aria-busy="true"' : '';
    const content = task.content ? `<div class="task-row-note">${escapeHtml(task.content)}</div>` : '';
    const metaParts = [
        planKey ? formatPlanDate(planKey) : '',
        textCategory || (!planKey ? '未分类' : ''),
        scheduleText,
    ].filter(Boolean);
    return `
        <article class="task-row">
            <div class="task-row-priority" style="background:${priority.color};"></div>
            <div class="task-row-main">
                <div class="task-row-title-line">
                    <button type="button" class="task-row-title" data-action="edit" data-id="${taskId}"${pendingAttrs}>${escapeHtml(task.title || '(无标题)')}</button>
                    <span class="task-status-badge" style="--task-pill-color:${status.tone};--task-pill-bg:${status.bg};">${status.label}</span>
                </div>
                ${content}
                <div class="task-row-meta">
                    <span>${priorityFlag(priority)}${priority.label}</span>
                    ${metaParts.map((part) => `<span>${escapeHtml(part)}</span>`).join('')}
                </div>
            </div>
            <div class="task-row-actions">
                ${closed ? `<button type="button" class="task-action-btn" data-action="resume" data-id="${taskId}"${pendingAttrs}>恢复</button>` : `<button type="button" class="task-action-btn primary" data-action="done" data-id="${taskId}"${pendingAttrs}>完成</button>`}
                ${closed ? '' : `<button type="button" class="task-action-btn" data-action="cancel" data-id="${taskId}"${pendingAttrs}>取消</button>`}
                <button type="button" class="task-action-btn" data-action="edit" data-id="${taskId}"${pendingAttrs}>编辑</button>
            </div>
        </article>`;
}

function renderSection(title, subtitle, tasks) {
    return `
        <section class="tasks-section">
            <div class="tasks-section-head">
                <div>
                    <div class="tasks-section-title">${escapeHtml(title)}</div>
                    <div class="tasks-section-meta">${escapeHtml(subtitle)}</div>
                </div>
                <div class="tasks-section-count">${tasks.length} 项</div>
            </div>
            ${
                tasks.length
                    ? `<div class="tasks-task-list">${tasks.map(taskRowHTML).join('')}</div>`
                    : `<div class="tasks-empty">当前没有内容。</div>`
            }
        </section>`;
}

function renderListView(model) {
    const showActive = !_filters.status || _filters.status === 'open';
    const showClosed = !_filters.status || _filters.status === 'done' || _filters.status === 'cancelled';
    return `
        <div class="tasks-sections">
            ${showActive ? renderSection('今天与滞后', '优先清理今天计划和已经拖后的任务。', model.focus_tasks) : ''}
            ${showActive ? renderSection('未来 7 天', '接下来一周内需要继续跟进的事项。', model.up_next_tasks) : ''}
            ${showActive ? renderSection('更晚与未安排', '更晚的计划日期，以及尚未安排日期的任务。', [...model.later_tasks, ...model.backlog_tasks]) : ''}
            ${showClosed ? renderSection('已结束', '全部匹配的已完成和已取消任务，按结束时间从近到远排列。', model.closed_tasks) : ''}
        </div>`;
}

function boardCardHTML(task) {
    const priority     = PRIORITY_INFO[task.priority];
    const status       = STATUS_META[task.status];
    const textCategory = taskTextCategory(task);
    const planKey      = taskPlanDateKey(task);
    const taskId       = escapeHtml(task.id);
    const pending      = _pendingTaskIds.has(task.id);
    const pendingAttrs = pending ? ' disabled aria-busy="true"' : '';
    return `
        <div class="tasks-board-card" data-task-id="${taskId}" draggable="${!pending}">
            <button type="button" class="tasks-board-card-title" data-action="edit" data-id="${taskId}"${pendingAttrs}>${escapeHtml(task.title || '(无标题)')}</button>
            ${task.content ? `<p>${escapeHtml(task.content)}</p>` : ''}
            <div class="tasks-board-meta">
                <span class="task-pill">${priorityFlag(priority)}${priority.label}</span>
                ${planKey ? `<span class="task-pill">${formatPlanDate(planKey)}</span>` : ''}
                ${textCategory ? `<span class="task-pill">${escapeHtml(textCategory)}</span>` : ''}
                <span class="task-pill status" style="--task-pill-color:${status.tone};--task-pill-bg:${status.bg};">${status.label}</span>
            </div>
        </div>`;
}

function renderBoardView(model) {
    const columns = [
        { key: 'open', label: '未完成', color: 'var(--amber)' },
        { key: 'closed', label: '已结束', color: 'var(--mint)' },
    ];
    return `
        <div class="tasks-board">
            ${columns
                .map(
                    (column) => `
                <section class="tasks-board-col">
                    <div class="tasks-board-head">
                        <div class="tasks-board-title">
                            <span class="tasks-board-dot" style="background:${column.color};"></span>
                            ${column.label}
                        </div>
                        <span class="tasks-board-count">${model.board_columns[column.key].length}</span>
                    </div>
                    <div class="tasks-board-list" data-col="${column.key}">
                        ${
                            model.board_columns[column.key].length
                                ? model.board_columns[column.key].map(boardCardHTML).join('')
                                : `<div class="tasks-empty">暂无任务</div>`
                        }
                    </div>
                    ${column.key === 'open' ? `<div class="tasks-board-add"><button type="button" id="tasks-add-board">＋ 添加任务</button></div>` : ''}
                </section>`,
                )
                .join('')}
        </div>`;
}

function renderWorkspace(model) {
    const subtitle =
        _viewMode === 'list' ? '按计划日期和完成情况安排接下来要处理的事。' : '把未完成和已结束分成两栏快速浏览。';
    return `
        <section class="tasks-workspace">
            <div class="tasks-workspace-head">
                <div>
                    <h3 class="tasks-workspace-title">${_viewMode === 'list' ? '执行列表' : '双栏总览'}</h3>
                    <p class="tasks-workspace-subtitle">${subtitle}</p>
                </div>
                <div class="task-pill">${model.match_count} 项匹配</div>
            </div>
            <div class="tasks-content">
                ${_viewMode === 'list' ? renderListView(model) : renderBoardView(model)}
            </div>
        </section>`;
}

function renderPage() {
    if (!_container) return;

    if (_loading && !_tasks) {
        _container.innerHTML = `<div class="tasks-shell" aria-busy="true"><div class="tasks-empty" role="status" aria-live="polite">正在加载待办...</div></div>`;
        return;
    }

    if (_loadError && !_tasks) {
        _container.innerHTML = `
            <div class="tasks-shell">
                <div class="tasks-empty" role="alert">
                    <p>待办加载失败：${escapeHtml(_loadError)}</p>
                    <button type="button" class="btn btn-secondary" id="tasks-retry">重新加载</button>
                </div>
            </div>`;
        _container.querySelector('#tasks-retry').onclick = loadAndRender;
        return;
    }

    const tasks = filteredTasks();
    const model = deriveDisplayModel(tasks);

    _container.innerHTML = `
        <div class="tasks-shell" aria-busy="${_loading}">
            ${renderHero(model)}
            ${renderFilters()}
            ${renderWorkspace(model)}
            <details class="pendo-analysis"><summary>查看待办分析</summary>${renderInsights(model)}</details>
        </div>
    `;

    attachListeners();
}

async function updateTaskStatus(taskId, status) {
    const task = _tasks.find((item) => item.id === taskId);
    if (_pendingTaskIds.has(taskId) || !task || task.status === status) return;

    _pendingTaskIds.add(taskId);
    renderPage();
    try {
        await api.put(itemPath(taskId), { status, version: task.version });
        showToast('任务状态已更新', 'success');
        emitDataChanged('task');
    } catch (error) {
        showToast(`状态更新失败：${errorMessage(error)}`, 'error');
    } finally {
        _pendingTaskIds.delete(taskId);
        renderPage();
    }
}

// 新建与编辑共用字段定义，但保存和删除各自锁定，防止双击产生重复写入。
export async function openTaskModal(task = null) {
    let userTimeZone;
    try {
        userTimeZone = await fetchUserTimeZone();
    } catch (error) {
        showToast(`无法读取用户时区：${errorMessage(error)}`, 'error');
        return;
    }
    const instants      = createInstantMemory();
    const deadlineValue = task ? instants.display(task.deadline_at, userTimeZone) : '';
    if (task?.deadline_at && !deadlineValue) {
        showToast('截止时间格式无效，已阻止编辑以免覆盖原值', 'error');
        return;
    }
    const fields = TASK_FIELDS.map((field) => {
        let value = field.value ?? '';
        if (task) {
            if (field.name === 'deadline_at') value = deadlineValue;
            else if (field.name === 'category') value = taskTextCategory(task);
            else value = task[field.name] ?? field.value ?? '';
        } else if (field.name === 'plan_date') {
            value = defaultTaskPlanDateValue();
        }
        return { ...field, value };
    });

    const content = showModal(
        task ? '编辑任务' : '新建任务',
        safeHtml(`<form id="task-form">${buildFormHTML(fields)}</form>`),
        {
            footer: safeHtml(`
            ${task ? `<button type="button" class="btn btn-danger btn-sm" id="task-delete" style="margin-right:auto;">删除</button>` : ''}
            <button type="button" class="btn btn-secondary" id="task-cancel">取消</button>
            <button type="button" class="btn btn-primary" id="task-save">保存</button>
        `),
        },
    );

    initFormInteractions(content);
    content.querySelector('#task-cancel').onclick = closeModal;
    let submitting = false;

    if (task) {
        content.querySelector('#task-delete').onclick = async () => {
            if (submitting) return;
            submitting = true;
            const draft  = captureFormDraft(content.querySelector('#task-form'));
            const reopen = () => reopenWithDraft(() => openTaskModal(task), draft, '#task-form');
            closeModal(content);
            await confirmAndDelete({
                path: itemPath(task.id),
                type: 'task',
                confirm: {
                    title: '删除任务',
                    message: `确定要删除“${task.title || '这个任务'}”吗？删除后会从执行列表和看板里一起移除。`,
                    cancelText: '返回编辑',
                },
                doneText: '任务已删除',
                onCancel: reopen,
                onFailure: reopen,
            });
            submitting = false;
        };
    }

    const saveButton = content.querySelector('#task-save');
    saveButton.onclick = async () => {
        if (submitting) return;
        const form = content.querySelector('#task-form');
        let payload;
        try {
            payload = buildTaskPayload(getFormData(form), userTimeZone, instants);
        } catch (error) {
            showToast(errorMessage(error), 'warning');
            return;
        }
        if (!payload.title) {
            showToast('请填写标题', 'warning');
            return;
        }
        submitting = true;
        saveButton.disabled = true;
        saveButton.setAttribute('aria-busy', 'true');
        try {
            if (task) {
                await api.put(itemPath(task.id), { ...payload, version: task.version });
                showToast('任务已更新', 'success');
            } else {
                await api.post('/items', { type: 'task', ...payload });
                showToast('任务已创建', 'success');
            }
            closeModal(content);
            emitDataChanged('task');
        } catch (error) {
            showToast(`保存失败：${errorMessage(error)}`, 'error');
        } finally {
            submitting = false;
            if (saveButton.isConnected) {
                saveButton.disabled = false;
                saveButton.removeAttribute('aria-busy');
            }
        }
    };
}

function attachListeners() {
    if (!_container) return;

    initCustomSelects(_container, {
        'tasks-filter-plan': (value) => {
            _filters.plan = value;
            if (!value) {
                _filters.customStart = '';
                _filters.customEnd = '';
            }
            if (value === 'custom' && (!_filters.customStart || !_filters.customEnd)) {
                const range = derivePresetRange('month', { today: todayInUserTimeZone() });
                _filters.customStart = range.start;
                _filters.customEnd = range.end;
            }
            renderPage();
        },
        'tasks-filter-category': (value) => {
            _filters.category = value;
            renderPage();
        },
        'tasks-filter-status': (value) => {
            _filters.status = value;
            renderPage();
        },
    });

    _container.querySelectorAll('[data-view]').forEach((button) => {
        button.onclick = () => {
            if (button.dataset.view === _viewMode) return;
            _viewMode = button.dataset.view;
            renderPage();
        };
    });

    _container.querySelector('#tasks-add-top').onclick = () => openTaskModal(null);
    const addBoard = _container.querySelector('#tasks-add-board');
    if (addBoard) addBoard.onclick = () => openTaskModal(null);

    const search = _container.querySelector('#tasks-filter-search');
    search.onchange = () => {
        _filters.search = textValue(search.value);
        renderPage();
    };

    const updateCustomDate = (key, input) => {
        const value = textValue(input.value);
        if (!isValidDateInput(value)) {
            input.setCustomValidity('请输入有效日期，格式为 YYYY-MM-DD');
            input.reportValidity();
            return;
        }
        input.setCustomValidity('');
        _filters[key] = value;
        renderPage();
    };
    const customStart = _container.querySelector('#tasks-filter-plan-start');
    if (customStart) {
        customStart.onchange = () => updateCustomDate('customStart', customStart);
    }

    const customEnd = _container.querySelector('#tasks-filter-plan-end');
    if (customEnd) {
        customEnd.onchange = () => updateCustomDate('customEnd', customEnd);
    }

    _container.onclick = async (event) => {
        const actionButton = event.target.closest('[data-action]');
        if (!actionButton) return;
        event.stopPropagation();
        const { id: taskId, action } = actionButton.dataset;
        if (action === 'edit') openTaskModal(_tasks.find((item) => item.id === taskId));
        else await updateTaskStatus(taskId, TASK_ACTION_STATUS[action]);
    };

    if (_viewMode === 'board') {
        _container.querySelectorAll('.tasks-board-card').forEach((card) => {
            card.addEventListener('dragstart', (event) => {
                if (card.getAttribute('draggable') !== 'true') {
                    event.preventDefault();
                    return;
                }
                _dragTaskId = card.dataset.taskId;
                card.classList.add('dragging');
                event.dataTransfer.effectAllowed = 'move';
                event.dataTransfer.setData('text/plain', _dragTaskId);
            });
            card.addEventListener('dragend', () => {
                card.classList.remove('dragging');
                _dragTaskId = null;
            });
        });

        _container.querySelectorAll('.tasks-board-list').forEach((zone) => {
            zone.addEventListener('dragover', (event) => {
                event.preventDefault();
                zone.classList.add('drag-over');
            });
            zone.addEventListener('dragleave', (event) => {
                if (!zone.contains(event.relatedTarget)) zone.classList.remove('drag-over');
            });
            zone.addEventListener('drop', async (event) => {
                event.preventDefault();
                zone.classList.remove('drag-over');
                const taskId = _dragTaskId || event.dataTransfer.getData('text/plain');
                const task   = _tasks.find((item) => item.id === taskId);
                if (!task) return;
                const nextStatus = zone.dataset.col === 'open' ? 'open' : task.status === 'open' ? 'done' : task.status;
                await updateTaskStatus(taskId, nextStatus);
            });
        });
    }
}

// 递增版本号实现 latest-wins。路由销毁也会递增版本，使迟到响应自动失效。
async function loadAndRender() {
    const isCurrent = _loadGate.begin();
    _loading = true;
    if (!_tasks) _loadError = '';
    renderPage();
    try {
        const res = await api.get('/stats/tasks/overview');
        if (!isCurrent()) return;
        _tasks = res.data.all_tasks;
        _loadError = '';
    } catch (error) {
        if (!isCurrent()) return;
        _loadError = errorMessage(error);
        showToast(`加载任务失败：${_loadError}`, 'error');
    } finally {
        if (isCurrent()) {
            _loading = false;
            renderPage();
        }
    }
}

export function render(container) {
    destroy();
    _container = container;
    _viewMode = 'list';
    _unsubscribeDataChanges = subscribeDataChanges('task', loadAndRender);
    void loadAndRender();
}

export function destroy() {
    _unsubscribeDataChanges?.();
    _unsubscribeDataChanges = null;
    _loadGate.invalidate();
    _container = null;
    _tasks = null;
    _loading = false;
    _loadError = '';
    _dragTaskId = null;
    _filters = { ...DEFAULT_FILTERS };
    _pendingTaskIds.clear();
}
