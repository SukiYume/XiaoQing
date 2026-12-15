import { api } from '../api.js';
import { showToast } from '../components/toast.js';
import { confirmAndDelete } from '../components/confirm_delete.js';
import { showModal, closeModal, safeHtml } from '../components/modal.js';
import { initCustomSelects, renderFilterSelect } from '../components/custom_select.js';
import { initFormInteractions } from '../components/form.js';
import { derivePresetRange, fetchItemRangeBounds, RANGE_PRESET_OPTIONS } from '../utils/date_ranges.js';
import { errorMessage, isoDate, isValidDateInput, pad2, parseDate } from '../utils/format.js';
import {
    createInstantMemory,
    fetchUserTimeZone,
    formatZonedDateTime,
    todayInUserTimeZone,
    zonedInstantEpoch,
} from '../utils/timezone.js';
import { bindEnterAction, bindFormSubmit, createLatestGate, emitDataChanged, escapeHtml, subscribeDataChanges } from '../utils/ui.js';

const WEEKDAYS = Object.freeze(['周一', '周二', '周三', '周四', '周五', '周六', '周日']);

let _container              = null;
let _unsubscribeDataChanges = null;
const _loadGate             = createLatestGate();
let _state                  = null;

function firstDayOfMonth(value) {
    return new Date(value.getFullYear(), value.getMonth(), 1);
}

function lastDayOfMonth(value) {
    return new Date(value.getFullYear(), value.getMonth() + 1, 0);
}

function addMonths(base, offset) {
    return new Date(base.getFullYear(), base.getMonth() + offset, 1);
}

function weekdayIndexMonday(date) {
    return (date.getDay() + 6) % 7;
}

function formatMonthLabel(value) {
    return `${value.getFullYear()}年${pad2(value.getMonth() + 1)}月`;
}

function formatDateLabel(day) {
    const date = parseDate(day);
    return `${date.getMonth() + 1}月${date.getDate()}日`;
}

function formatWeekday(day) {
    return WEEKDAYS[weekdayIndexMonday(parseDate(day))];
}

function initialState(todayKey) {
    return {
        viewMode: 'calendar',
        monthCursor: firstDayOfMonth(parseDate(todayKey)),
        selectedDate: todayKey,
        listRange: 'month',
        customStart: '',
        customEnd: '',
        allRangeStart: '',
        allRangeEnd: '',
        filters: {
            keyword: '',
            category: '',
            kind: 'all',
            reminder: 'all',
        },
        overview: null,
        loading: false,
    };
}

function eventsById() {
    return new Map(_state.overview.events.map((event) => [event.id, event]));
}

function canToggleReminder(value) {
    return zonedInstantEpoch(value) > Date.now();
}

// 提醒时间一到就禁用对应按钮：定时器停在最近一个未到期的提醒上。
function watchReminderExpiry(content) {
    let timerId   = null;
    const refresh = () => {
        timerId = null;
        const nowMs       = Date.now();
        let nearestFuture = Number.POSITIVE_INFINITY;
        for (const button of content.querySelectorAll('[data-toggle-reminder]')) {
            const remindAt = zonedInstantEpoch(button.dataset.reminderTime);
            if (remindAt <= nowMs) {
                button.disabled = true;
                continue;
            }
            nearestFuture = Math.min(nearestFuture, remindAt);
        }
        if (Number.isFinite(nearestFuture)) {
            const delay = Math.min(Math.max(nearestFuture - nowMs + 50, 50), 2_147_000_000);
            timerId = setTimeout(refresh, delay);
        }
    };

    refresh();
    return () => {
        if (timerId !== null) clearTimeout(timerId);
    };
}

function reminderStatusLabel(status, missed = false) {
    if (missed) return '已过期';
    if (status === 'confirmed') return '已确认';
    if (status === 'sent') return '已发送';
    return '待发送';
}

function reminderMetaLabel(status, repeatCount, wasSent = false, missed = false) {
    if (missed) return '提醒时间已过，未发送';
    if (status === 'confirmed') {
        return wasSent ? '已发送并确认' : '已提前确认，本次不会发送';
    }
    if (status === 'sent') return repeatCount ? `已重复 ${repeatCount} 次` : '已发送，等待确认';
    return '等待发送';
}

// 当前编辑器的原始时刻记忆：未改动的开始、结束和提醒时间原样提交，不做分钟级往返转换。
let _editorInstants = createInstantMemory();

function hasInvalidDatePrefix(value) {
    const text = typeof value === 'string' ? value.trim() : '';
    return /^\d{4}-\d{2}-\d{2}/.test(text) && !isValidDateInput(text.slice(0, 10));
}

function formatEventDateTime(value) {
    return hasInvalidDatePrefix(value) ? '未知时间' : formatZonedDateTime(value);
}

/** 把接口日期转成用户设置时区的 YYYY-MM-DDTHH:mm，非法值不进入表单。 */
function toInputDateTime(value, userTimeZone) {
    if (hasInvalidDatePrefix(value)) return '';
    return _editorInstants.display(value, userTimeZone);
}

/** 未改动的字段沿用原时刻；改动过的字段严格把用户时区墙钟转换为唯一 UTC 时刻。 */
function inputToIso(value, userTimeZone) {
    return _editorInstants.resolve(value, userTimeZone);
}

function reminderRulesFromTimes(startTime, remindTimes) {
    const start   = zonedInstantEpoch(startTime);
    const offsets = new Set();
    for (const value of remindTimes) {
        const offset = Math.round((start - zonedInstantEpoch(value)) / 1000);
        if (offset >= 0) offsets.add(offset);
    }
    return [...offsets].sort((a, b) => b - a).map((offset) => ({ offset_seconds: offset }));
}

function currentRange() {
    if (_state.viewMode === 'calendar') {
        return {
            start: isoDate(firstDayOfMonth(_state.monthCursor)),
            end: isoDate(lastDayOfMonth(_state.monthCursor)),
        };
    }
    if (_state.listRange === 'all' && _state.allRangeStart && _state.allRangeEnd) {
        return { start: _state.allRangeStart, end: _state.allRangeEnd };
    }
    return derivePresetRange(_state.listRange, {
        today: todayInUserTimeZone(),
        customStart: _state.customStart,
        customEnd: _state.customEnd,
        customFallback: '',
    });
}

function restoreScrollPosition(scrollY) {
    // 首次滚动后布局可能仍在收敛，下一帧再校准一次可避免筛选时页面跳动。
    window.requestAnimationFrame(() => {
        window.scrollTo({ top: scrollY });
        window.requestAnimationFrame(() => window.scrollTo({ top: scrollY }));
    });
}

function renderHero() {
    const summary = _state.overview?.summary || {};
    const range   = currentRange();
    return `
        <section class="events-hero pendo-page-header">
            <div>
                <span class="eyebrow"><i></i>SCHEDULE</span>
                <h2>日程</h2>
                <p>${_state.viewMode === 'calendar' ? `查看 ${range.start} 到 ${range.end} 的月度安排。` : '按时间顺序浏览当前范围内的日程。'}</p>
            </div>
            <div class="events-hero-actions">
                <div class="events-view-toggle" role="group" aria-label="日程视图">
                    <button type="button" class="events-toggle-btn ${_state.viewMode === 'calendar' ? 'active' : ''}" data-view-mode="calendar" aria-pressed="${_state.viewMode === 'calendar'}">月历</button>
                    <button type="button" class="events-toggle-btn ${_state.viewMode === 'timeline' ? 'active' : ''}" data-view-mode="timeline" aria-pressed="${_state.viewMode === 'timeline'}">时间线</button>
                </div>
                ${summary.event_count ? `<span class="events-summary-chip">${summary.event_count} 条日程</span>` : ''}
                <button type="button" class="btn btn-primary" id="events-add-top">＋ 新建日程</button>
            </div>
        </section>`;
}

function renderFilters() {
    const filters             = _state.filters;
    const categoryOptionsList = [
        { value: '', label: '全部分类' },
        ...(_state.overview?.categories || []).map((category) => ({ value: category, label: category })),
    ];
    const kindOptions = [
        { value: 'all', label: '全部事件' },
        { value: 'single', label: '单次事件' },
        { value: 'multi_node', label: '多节点事件' },
        { value: 'recurring', label: '重复实例' },
    ];
    const reminderOptions = [
        { value: 'all', label: '全部提醒' },
        { value: 'with', label: '有提醒' },
        { value: 'pending', label: '待发送' },
        { value: 'sent', label: '已发送' },
        { value: 'confirmed', label: '已确认' },
        { value: 'none', label: '无提醒' },
    ];
    return `
        <section class="events-filters">
            <div class="events-filter-field">
                <label for="events-filter-keyword">搜索</label>
                <input id="events-filter-keyword" type="search" placeholder="标题、地点、备注、节点名称" value="${escapeHtml(filters.keyword)}" aria-label="搜索日程">
            </div>
            ${renderFilterSelect({ page: 'events', key: 'category', label: '分类', options: categoryOptionsList, selected: filters.category, placeholder: '全部分类' })}
            ${renderFilterSelect({ page: 'events', key: 'kind', label: '事件类型', options: kindOptions, selected: filters.kind, placeholder: '全部事件' })}
            ${renderFilterSelect({ page: 'events', key: 'reminder', label: '提醒状态', options: reminderOptions, selected: filters.reminder, placeholder: '全部提醒' })}
        </section>`;
}

function renderCalendarCell(day, currentMonth, calendarDay, today) {
    const dayString = isoDate(day);
    const outside   = day.getMonth() !== currentMonth;
    const selected  = _state.selectedDate === dayString;
    const classes   = ['events-calendar-cell'];
    if (outside) classes.push('outside');
    if (selected) classes.push('selected');
    if (today === dayString) classes.push('today');

    const { count = 0, items = [] } = calendarDay ?? {};
    const selectionLabel = `${dayString}，${count} 条日程`;
    return `
        <div class="${classes.join(' ')}">
            <button type="button" class="events-calendar-head" data-select-day="${dayString}" aria-label="${selectionLabel}" aria-pressed="${selected}" ${outside ? 'disabled' : ''}>
                <span class="events-calendar-date">${day.getDate()}</span>
            </button>
            <div class="events-calendar-items">
                ${items
                    .map((item) => `<button type="button" class="events-calendar-chip ${item.kind}" data-event-id="${escapeHtml(item.event_id)}" title="${escapeHtml(item.label)}" aria-label="查看日程：${escapeHtml(item.label)}"><span class="events-calendar-chip-text">${escapeHtml(item.label)}</span></button>`)
                    .join('')}
                ${count > items.length ? `<div class="events-calendar-overflow">+${count - items.length}<span class="events-calendar-overflow-suffix"> 更多</span></div>` : ''}
            </div>
        </div>`;
}

function renderCalendarPanel() {
    const overview        = _state.overview;
    const calendarDays    = overview.calendar_days;
    const start           = firstDayOfMonth(_state.monthCursor);
    const daysInThisMonth = lastDayOfMonth(_state.monthCursor).getDate();
    const offset          = weekdayIndexMonday(start);
    const totalCells      = Math.ceil((offset + daysInThisMonth) / 7) * 7;
    const cells           = [];
    const currentMonth    = _state.monthCursor.getMonth();
    const today           = todayInUserTimeZone();

    for (let index = 0; index < totalCells; index += 1) {
        const dayNumber = index - offset + 1;
        const cellDate = new Date(_state.monthCursor.getFullYear(), _state.monthCursor.getMonth(), dayNumber);
        const key = isoDate(cellDate);
        cells.push(renderCalendarCell(cellDate, currentMonth, calendarDays[key], today));
    }

    return `
        <section class="events-panel">
            <div class="events-panel-header">
                <div>
                    <h3 class="events-panel-title">${formatMonthLabel(_state.monthCursor)}</h3>
                    <p class="events-panel-subtitle">按月查看每天的日程分布。</p>
                </div>
                <div class="events-month-nav">
                    <button type="button" class="events-month-btn" id="events-prev-month" aria-label="上个月">‹</button>
                    <button type="button" class="events-month-btn" id="events-next-month" aria-label="下个月">›</button>
                </div>
            </div>
            <div class="events-panel-body">
                <div class="events-summary-chips">
                    <span class="events-summary-chip">${overview.summary.event_count} 条日程</span>
                    <span class="events-summary-chip">${overview.summary.multi_node_count} 条多节点</span>
                    <span class="events-summary-chip">${overview.summary.reminder_count} 个提醒</span>
                </div>
                <div class="events-calendar-shell">
                    <div class="events-calendar-weekdays">
                        ${WEEKDAYS.map((weekday) => `<div class="events-weekday">${weekday}</div>`).join('')}
                    </div>
                    <div class="events-calendar-grid">${cells.join('')}</div>
                </div>
            </div>
/** 日程集合按类型的叫法：整体、其中每一条、详情里列出的同组日程。 */
const COLLECTION_WORDS = Object.freeze({
    multi_node: { name: '多节点日程', children: '节点', series: '全部节点' },
    recurring: { name: '重复日程', children: '各次日程', series: '同系列后续实例' },
});

        </section>`;
}

function kindPill(kind) {
    if (kind === 'multi_node') return '<span class="events-pill kind-multi-node">多节点</span>';
    if (kind === 'recurring') return '<span class="events-pill kind-recurring">重复实例</span>';
    return '<span class="events-pill kind-single">单次事件</span>';
}

function detailActionNoun(event) {
    if (
        event.kind === 'multi_node' ||
        event.event_role === 'multi_node_child' ||
        event.event_collection_kind === 'multi_node'
    ) {
        return '节点';
    }
    if (
        event.kind === 'recurring' ||
        event.event_role === 'recurring_occurrence' ||
        event.event_collection_kind === 'recurring'
    ) {
        return '实例';
    }
    return '事件';
}

function renderTimelineEntries(items, events) {
    return items
        .map((item) => {
            const eventId = item.event_id;
            const event = events.get(eventId);
            const dotKind = item.kind === 'multi_node' ? 'multi-node' : item.kind === 'recurring' ? 'recurring' : '';
            const collectionTitle = item.collection?.title || event.collection?.title || '';
            // 重复日程的实例与集合同名，只写一次。
            const nodeTitle = item.title || event.title || '(无标题)';
            const title     = collectionTitle && collectionTitle !== nodeTitle
                ? `${collectionTitle} · ${nodeTitle}`
                : nodeTitle;
            const reminderTotal = item.reminder_total;
            return `
                <article class="events-timeline-item">
                    <div class="events-timeline-time">${escapeHtml(item.time_label || '全天')}</div>
                    <div class="events-timeline-track"><span class="events-timeline-dot ${dotKind}"></span></div>
                    <button type="button" class="events-timeline-card" data-event-id="${escapeHtml(eventId)}" aria-label="查看日程：${escapeHtml(title)}">
                        <span class="events-timeline-title">${escapeHtml(title)}</span>
                        <span class="events-timeline-subtitle">${escapeHtml(item.subtitle)}</span>
                        <span class="events-timeline-meta">
                            ${kindPill(event.kind)}
                            ${event.category ? `<span class="events-pill">${escapeHtml(event.category)}</span>` : ''}
                            ${item.location ? `<span class="events-pill"><span class="pixel-icon" data-icon="pin" aria-hidden="true"></span>${escapeHtml(item.location)}</span>` : ''}
                            ${reminderTotal ? `<span class="events-pill"><span class="pixel-icon" data-icon="bell" aria-hidden="true"></span>${reminderTotal} 个提醒</span>` : ''}
                        </span>
                    </button>
                    <button type="button" class="btn btn-secondary btn-sm" data-open-detail="${escapeHtml(eventId)}">详情</button>
                </article>`;
        })
        .join('');
}

function renderTimelineItems(items) {
    if (!items.length) {
        return `
            <div class="events-empty">
                <strong>这一天没有日程</strong>
                <p>可以直接新建一条，或者切到别的日期继续查看。</p>
            </div>`;
    }

    return `<div class="events-timeline">${renderTimelineEntries(items, eventsById())}</div>`;
}

function renderSelectedDayPanel() {
    const selectedDate = _state.selectedDate;
    const items = _state.overview.timeline_days.find((row) => row.date === selectedDate)?.items ?? [];
    return `
        <section class="events-day-shell">
            <div class="events-day-head">
                <div>
                    <h3 class="events-day-title">${formatDateLabel(selectedDate)} · ${formatWeekday(selectedDate)}</h3>
                    <div class="events-day-subtitle">选中日期后查看当天日程、提醒和详情。</div>
                </div>
                <button type="button" class="btn btn-primary btn-sm" id="events-add-day" data-date="${selectedDate}">＋ 添加当天日程</button>
            </div>
            ${renderTimelineItems(items)}
        </section>`;
}

function renderTimelinePage() {
    const events       = eventsById();
    const timelineDays = _state.overview.timeline_days;
    return `
        <section class="events-panel">
            <div class="events-panel-header">
                <div>
                    <h3 class="events-panel-title">时间线列表</h3>
                    <p class="events-panel-subtitle">按时间顺序浏览当前范围内的日程。</p>
                </div>
                <div class="events-timeline-tools">
                    <div class="events-timeline-toolbar">
                        <div class="events-list-range" role="group" aria-label="时间范围">
                            ${RANGE_PRESET_OPTIONS.map((option) => `<button type="button" class="events-range-btn ${_state.listRange === option.key ? 'active' : ''}" data-list-range="${option.key}" aria-pressed="${_state.listRange === option.key}">${option.label}</button>`).join('')}
                        </div>
                    </div>
                    ${
                        _state.listRange === 'custom'
                            ? `
                        <div class="events-inline-dates">
                            <input class="events-inline-date" id="events-custom-start" type="text" inputmode="numeric" placeholder="YYYY-MM-DD" value="${escapeHtml(_state.customStart)}" aria-label="自定义开始日期">
                            <span class="events-inline-separator">至</span>
                            <input class="events-inline-date" id="events-custom-end" type="text" inputmode="numeric" placeholder="YYYY-MM-DD" value="${escapeHtml(_state.customEnd)}" aria-label="自定义结束日期">
                            <button type="button" class="events-range-btn" id="events-custom-apply">应用</button>
                        </div>`
                            : ''
                    }
                </div>
            </div>
            <div class="events-panel-body">
                ${
                    timelineDays.length
                        ? `
                    <div class="events-timeline events-timeline-continuous">
                        ${timelineDays
                            .map(
                                (row) => `
                            <div class="events-timeline-day-marker">
                                <div class="events-timeline-day-label">${formatDateLabel(row.date)}</div>
                                <div></div>
                                <div class="events-timeline-day-meta">${formatWeekday(row.date)} · ${row.items.length} 条</div>
                            </div>
                            ${renderTimelineEntries(row.items, events)}
                        `,
                            )
                            .join('')}
                    </div>
                `
                        : `
                    <div class="events-empty events-timeline-empty">
                        <strong>当前筛选下没有日程</strong>
                        <p>可以放宽筛选条件，或者直接新建一条新的日程。</p>
                    </div>
                `
                }
            </div>
        </section>`;
}

function renderLoading() {
    return `
        <div class="events-panel">
            <div class="events-panel-body">
                <div class="events-empty">
                    <strong>加载中</strong>
                    <p>正在加载当前日程和提醒。</p>
                </div>
            </div>
        </div>`;
}

function renderCalendarPage() {
    return `
        <div class="events-grid">
            <div>${renderCalendarPanel()}</div>
            <div>${renderSelectedDayPanel()}</div>
        </div>`;
}

function renderPage() {
    if (!_container) return;
    _container.innerHTML = `
        <div class="events-page">
            ${renderHero()}
            ${renderFilters()}
            ${_state.loading || !_state.overview ? renderLoading() : _state.viewMode === 'calendar' ? renderCalendarPage() : renderTimelinePage()}
        </div>
    `;
    attachPageListeners();
}

async function loadOverview({ preserveScroll = false } = {}) {
    const isCurrent         = _loadGate.begin();
    const scrollY           = preserveScroll ? window.scrollY : 0;
    const shouldShowLoading = !_state.overview && !preserveScroll;

    _state.loading = shouldShowLoading;
    if (shouldShowLoading) renderPage();

    try {
        if (_state.viewMode !== 'calendar' && _state.listRange === 'all') {
            const bounds = await fetchItemRangeBounds(api, {
                type: 'event',
                filters: { category: _state.filters.category, keyword: _state.filters.keyword },
            });
            if (!isCurrent()) return;
            _state.allRangeStart = bounds.start;
            _state.allRangeEnd = bounds.end;
        }
        const range = currentRange();
        const res   = await api.get('/events/overview', {
            start_date: range.start,
            end_date: range.end,
            keyword: _state.filters.keyword,
            category: _state.filters.category,
            kind: _state.filters.kind,
            reminder: _state.filters.reminder,
        });
        if (!isCurrent()) return;
        _state.overview = res.data;

        if (_state.viewMode === 'calendar') {
            if (!_state.overview.calendar_days[_state.selectedDate]) {
                _state.selectedDate = _state.overview.timeline_days[0]?.date || range.start;
            }
        } else if (_state.listRange === 'custom' && !_state.customStart && !_state.customEnd) {
            _state.customStart = range.start;
            _state.customEnd = range.end;
        }
    } catch (err) {
        if (!isCurrent()) return;
        _state.overview = {
            summary: { event_count: 0, multi_node_count: 0, reminder_count: 0 },
            categories: [],
            calendar_days: {},
            timeline_days: [],
            events: [],
        };
        showToast(`加载日程失败：${errorMessage(err)}`, 'error');
    } finally {
        if (!isCurrent()) return;
        _state.loading = false;
        renderPage();
        if (preserveScroll) restoreScrollPosition(scrollY);
    }
}

function reminderRowHTML(value = '') {
    return `
        <div class="events-editor-row" data-reminder-row>
            <input type="text" inputmode="numeric" placeholder="YYYY-MM-DD HH:mm" class="events-editor-reminder-input" value="${escapeHtml(value)}" aria-label="提醒时间">
            <button type="button" data-remove-row aria-label="删除提醒时间">×</button>
        </div>`;
}

function nodeRowHTML(name = '', time = '', notes = '') {
    return `
        <div class="events-editor-row" data-node-row>
            <input type="text" class="events-editor-node-name" placeholder="节点名称" value="${escapeHtml(name)}" aria-label="节点名称">
            <input type="text" inputmode="numeric" placeholder="YYYY-MM-DD HH:mm" class="events-editor-node-time" value="${escapeHtml(time)}" aria-label="节点时间">
            <input type="text" class="events-editor-node-notes" placeholder="节点备注（仅该节点提醒显示）" value="${escapeHtml(notes)}" aria-label="节点备注">
            <button type="button" data-remove-row aria-label="删除节点">×</button>
        </div>`;
}

function editorModalHTML(existing = null, prefillDate = '', userTimeZone) {
    const defaultDate = isValidDateInput(prefillDate) ? prefillDate : '';
    const startValue  = existing?.start_time
        ? toInputDateTime(existing.start_time, userTimeZone)
        : defaultDate
          ? `${defaultDate}T09:00`
          : '';
    const endValue  = existing?.end_time ? toInputDateTime(existing.end_time, userTimeZone) : '';
    const reminders = (existing?.reminders ?? []).map((row) => toInputDateTime(row.time, userTimeZone));
    const initialReminderValues = reminders.length ? reminders : existing ? [] : [startValue];
    const initialNodes          = [
        { time: defaultDate ? `${defaultDate}T09:00:00` : '' },
        { time: defaultDate ? `${defaultDate}T18:00:00` : '' },
    ];

    return `
        <form id="events-editor-form" data-mode="single">
            <div class="events-editor-grid">
                <div class="events-editor-field full">
                    <label for="events-editor-title">标题</label>
                    <input id="events-editor-title" name="title" type="text" value="${escapeHtml(existing?.title)}" placeholder="比如：产品评审、提审节点、出发前准备">
                </div>
                <div class="events-editor-field">
                    <label for="events-editor-category">分类</label>
                    <input id="events-editor-category" name="category" type="text" value="${escapeHtml(existing?.category)}" placeholder="会议、项目、个人等">
                </div>
                <div class="events-editor-field">
                    <label for="events-editor-location">地点</label>
                    <input id="events-editor-location" name="location" type="text" value="${escapeHtml(existing?.location)}" placeholder="可选">
                </div>
                ${
                    existing
                        ? ''
                        : `<div class="events-editor-field full">
                    <label>事件模式</label>
                    <div class="events-editor-mode" id="events-editor-mode">
                        <button type="button" class="active" data-editor-mode="single" aria-pressed="true">单次事件</button>
                        <button type="button" data-editor-mode="multi_node" aria-pressed="false">多节点事件</button>
                    </div>
                </div>`
                }
                <div class="events-editor-field" data-single-section>
                    <label for="events-editor-start-time">开始时间</label>
                    <input id="events-editor-start-time" name="start_time" type="text" inputmode="numeric" placeholder="YYYY-MM-DD HH:mm" value="${escapeHtml(startValue)}">
                </div>
                <div class="events-editor-field" data-single-section>
                    <label for="events-editor-end-time">结束时间</label>
                    <input id="events-editor-end-time" name="end_time" type="text" inputmode="numeric" placeholder="YYYY-MM-DD HH:mm" value="${escapeHtml(endValue)}">
                </div>
                ${
                    existing
                        ? ''
                        : `<div class="events-editor-field full" data-node-section hidden>
                    <label>时间节点</label>
                    <div class="events-editor-note">多节点事件会按节点时间生成当天时间线；保存时会自动用首尾节点推导整体起止时间。</div>
                    <div class="events-editor-rows" id="events-editor-nodes">
                        ${initialNodes.map((row) => nodeRowHTML('', toInputDateTime(row.time, userTimeZone), '')).join('')}
                    </div>
                    <button type="button" class="events-editor-add" id="events-add-node">＋ 添加节点</button>
                </div>`
                }
                <div class="events-editor-field full">
                    <label>提醒</label>
                    <div class="events-editor-rows" id="events-editor-reminders">
                        ${initialReminderValues
                            .filter(Boolean)
                            .map(reminderRowHTML)
                            .join('')}
                    </div>
                    <button type="button" class="events-editor-add" id="events-add-reminder">＋ 添加提醒时间</button>
                </div>
                <div class="events-editor-field full">
                    <label for="events-editor-notes">备注</label>
                    <textarea id="events-editor-notes" name="notes" data-text-limit="50000" placeholder="可选，用来记录背景、材料链接或执行说明">${escapeHtml(existing?.notes)}</textarea>
                    <small class="form-text-count" aria-live="polite"></small>
                </div>
                ${
                    existing?.series_id
                        ? `
                    <div class="events-editor-field full">
                        <div class="events-editor-note">当前是重复日程实例。Web 端编辑和删除只作用于当前这一条，不会批量改整个系列。</div>
                    </div>`
                        : ''
                }
            </div>
        </form>`;
}

function setEditorMode(content, mode) {
    content.querySelector('#events-editor-form').dataset.mode = mode;
    content.querySelectorAll('[data-editor-mode]').forEach((button) => {
        const active = button.dataset.editorMode === mode;
        button.classList.toggle('active', active);
        button.setAttribute('aria-pressed', String(active));
    });
    content.querySelectorAll('[data-single-section]').forEach((section) => {
        section.hidden = mode !== 'single';
    });
    content.querySelectorAll('[data-node-section]').forEach((section) => {
        section.hidden = mode !== 'multi_node';
    });
}

function collectEditorPayload(content, userTimeZone) {
    const form           = content.querySelector('#events-editor-form');
    const mode           = form.dataset.mode;
    const title          = form.querySelector('[name="title"]').value.trim();
    const category       = form.querySelector('[name="category"]').value.trim();
    const location       = form.querySelector('[name="location"]').value.trim();
    const notes          = form.querySelector('[name="notes"]').value.trim();
    const reminderInputs = [...form.querySelectorAll('.events-editor-reminder-input')]
        .map((input) => input.value.trim())
        .filter(Boolean);
    const remindTimes = reminderInputs.map((value) => inputToIso(value, userTimeZone));

    if (!title) throw new Error('请填写标题');
    if (remindTimes.some((value) => !value)) throw new Error('提醒时间格式无效');
    const uniqueRemindTimes = [...new Set(remindTimes)].sort();

    const payload = { title, category, location, notes, timezone: userTimeZone };

    if (mode === 'multi_node') {
        const nodes = [];
        for (const row of form.querySelectorAll('[data-node-row]')) {
            const name      = row.querySelector('.events-editor-node-name').value.trim();
            const rawTime   = row.querySelector('.events-editor-node-time').value.trim();
            const nodeNotes = row.querySelector('.events-editor-node-notes').value.trim();
            if (!name && !rawTime && !nodeNotes) continue;
            const time = inputToIso(rawTime, userTimeZone);
            if (!name) throw new Error('请填写节点名称');
            if (!time) throw new Error(`节点“${name}”的时间格式无效`);
            nodes.push({ name, time, ...(nodeNotes ? { notes: nodeNotes } : {}) });
        }
        nodes.sort((a, b) => a.time.localeCompare(b.time));

        if (nodes.length < 2) throw new Error('多节点事件至少需要 2 个有效节点');
        if (uniqueRemindTimes.some((value) => value > nodes[0].time)) {
            throw new Error('提醒时间不能晚于第一个节点');
        }
        payload.kind = 'multi_node';
        payload.reminder_rules = reminderRulesFromTimes(nodes[0].time, uniqueRemindTimes);
        payload.children = nodes.map((row) => ({
            title: row.name,
            start_time: row.time,
            ...(row.notes ? { notes: row.notes } : {}),
        }));
    } else {
        const startTime = inputToIso(form.querySelector('[name="start_time"]').value, userTimeZone);
        const rawEndTime = form.querySelector('[name="end_time"]').value.trim();
        const endTime = inputToIso(rawEndTime, userTimeZone);
        if (!startTime) throw new Error('请填写有效的开始时间');
        if (rawEndTime && !endTime) throw new Error('结束时间格式无效');
        if (endTime && endTime < startTime) throw new Error('结束时间不能早于开始时间');
        if (uniqueRemindTimes.some((value) => value > startTime)) {
            throw new Error('提醒时间不能晚于开始时间');
        }
        payload.start_time = startTime;
        payload.end_time = endTime || null;
        payload.reminder_rules = reminderRulesFromTimes(startTime, uniqueRemindTimes);
    }

    return payload;
}

async function openEventEditor(existing = null, prefillDate = '') {
    _editorInstants = createInstantMemory();
    let userTimeZone;
    try {
        userTimeZone = await fetchUserTimeZone();
    } catch (error) {
        showToast(`无法读取用户时区：${errorMessage(error)}`, 'error');
        return;
    }
    const existingTimes = [existing?.start_time, existing?.end_time, ...(existing?.reminders ?? []).map((row) => row.time)];
    if (existingTimes.filter(Boolean).some((value) => !toInputDateTime(value, userTimeZone))) {
        showToast('日程包含无法解析的时间，已阻止编辑以免覆盖原值', 'error');
        return;
    }
    const title = existing ? '编辑日程' : '新建日程';
    const content = showModal(title, safeHtml(editorModalHTML(existing, prefillDate, userTimeZone)), {
        footer: safeHtml(`
            <button type="button" class="btn btn-secondary" id="events-editor-cancel">取消</button>
            <button type="button" class="btn btn-primary" id="events-editor-save">保存</button>
        `),
    });

    initFormInteractions(content);
    content.querySelector('#events-editor-cancel').onclick = closeModal;
    content.querySelector('#events-add-reminder').onclick = () => {
        content.querySelector('#events-editor-reminders').insertAdjacentHTML('beforeend', reminderRowHTML(''));
    };
    const addNodeButton = content.querySelector('#events-add-node');
    if (addNodeButton) {
        addNodeButton.onclick = () => {
            content.querySelector('#events-editor-nodes').insertAdjacentHTML('beforeend', nodeRowHTML('', '', ''));
        };
    }

    content.addEventListener('click', (event) => {
        const modeButton = event.target.closest('[data-editor-mode]');
        if (modeButton) {
            setEditorMode(content, modeButton.dataset.editorMode);
            return;
        }
        const removeButton = event.target.closest('[data-remove-row]');
        if (removeButton) {
            removeButton.closest('[data-reminder-row], [data-node-row]').remove();
        }
    });

    const saveButton = content.querySelector('#events-editor-save');
    const editorForm = content.querySelector('#events-editor-form');
    bindFormSubmit(editorForm, saveButton);
    let saving = false;
    saveButton.onclick = async () => {
        if (saving) return;
        saving = true;
        saveButton.disabled = true;
        try {
            const payload = collectEditorPayload(content, userTimeZone);
            if (existing) {
                await api.put(`/items/${encodeURIComponent(existing.id)}`, { ...payload, version: existing.version });
                showToast('日程已更新', 'success');
            } else if (payload.children?.length) {
                await api.post('/events/collections', payload);
                showToast('多节点日程已创建', 'success');
            } else {
                await api.post('/items', { type: 'event', ...payload });
                showToast('日程已创建', 'success');
            }
            closeModal(content);
            emitDataChanged('event');
        } catch (err) {
            showToast(errorMessage(err, '保存失败'), 'error');
        } finally {
            saving = false;
            saveButton.disabled = false;
        }
    };
}

function deleteEvent(event) {
    return confirmAndDelete({
        path: `/items/${encodeURIComponent(event.id)}`,
        type: 'event',
        confirm: {
            title: '删除日程',
            message: `确定要删除“${event.title || '这条日程'}”吗？删除后当前页面和时间线会立即移除它。`,
        },
        doneText: '日程已删除',
    });
}

function deleteCollection(collection) {
    return confirmAndDelete({
        path: `/events/collections/${encodeURIComponent(collection.id)}`,
        type: 'event',
        confirm: {
            title: `删除整个${COLLECTION_WORDS[collection.kind].name}`,
            message: `确定要删除“${collection.title || '这个日程集合'}”以及它的全部${COLLECTION_WORDS[collection.kind].children}吗？`,
            confirmText: '删除全部',
        },
        doneText: `${COLLECTION_WORDS[collection.kind].name}已删除`,
    });
}

function collectionEditorHTML(collection) {
    return `
        <form id="events-collection-editor-form" class="events-editor-grid">
            <div class="events-editor-field full">
                <label for="events-collection-title">集合标题</label>
                <input id="events-collection-title" name="title" type="text" value="${escapeHtml(collection.title)}">
            </div>
            <div class="events-editor-field">
                <label for="events-collection-category">分类</label>
                <input id="events-collection-category" name="category" type="text" value="${escapeHtml(collection.category)}">
            </div>
            <div class="events-editor-field">
                <label for="events-collection-location">地点</label>
                <input id="events-collection-location" name="location" type="text" value="${escapeHtml(collection.location)}">
            </div>
            <div class="events-editor-field full">
                <label for="events-collection-notes">备注</label>
                <textarea id="events-collection-notes" name="notes" data-text-limit="50000">${escapeHtml(collection.notes)}</textarea>
                <small class="form-text-count" aria-live="polite"></small>
            </div>
        </form>`;
}

function openCollectionEditor(collection) {
    const content = showModal(`编辑${COLLECTION_WORDS[collection.kind].name}`, safeHtml(collectionEditorHTML(collection)), {
        footer: safeHtml(`
            <button type="button" class="btn btn-secondary" id="events-collection-editor-cancel">取消</button>
            <button type="button" class="btn btn-primary" id="events-collection-editor-save">保存</button>
        `),
    });
    initFormInteractions(content);
    content.querySelector('#events-collection-editor-cancel').onclick = closeModal;
    const saveButton = content.querySelector('#events-collection-editor-save');
    const editorForm = content.querySelector('#events-collection-editor-form');
    bindFormSubmit(editorForm, saveButton);
    let saving = false;
    saveButton.onclick = async () => {
        if (saving) return;
        const payload = {
            version: collection.version,
            title: editorForm.querySelector('[name="title"]').value.trim(),
            category: editorForm.querySelector('[name="category"]').value.trim(),
            location: editorForm.querySelector('[name="location"]').value.trim(),
            notes: editorForm.querySelector('[name="notes"]').value.trim(),
        };
        if (!payload.title) {
            showToast('请填写集合标题', 'error');
            return;
        }
        saving = true;
        saveButton.disabled = true;
        try {
            await api.put(`/events/collections/${encodeURIComponent(collection.id)}`, payload);
            showToast('多节点日程已更新', 'success');
            closeModal(content);
            emitDataChanged('event');
        } catch (err) {
            showToast(`保存失败：${errorMessage(err)}`, 'error');
        } finally {
            saving = false;
            saveButton.disabled = false;
        }
    };
}

function renderCollectionDetailBody({ collection, children }) {
    return `
        <div class="events-detail-shell">
            <section class="events-detail-summary">
                <div class="events-detail-meta">
                    <span class="events-pill kind-multi-node">多节点</span>
                    ${collection.category ? `<span class="events-pill">${escapeHtml(collection.category)}</span>` : ''}
                    ${collection.location ? `<span class="events-pill"><span class="pixel-icon" data-icon="pin" aria-hidden="true"></span>${escapeHtml(collection.location)}</span>` : ''}
                </div>
                <h3 class="events-detail-title">${escapeHtml(collection.title || '(无标题)')}</h3>
                ${collection.notes ? `<div class="events-detail-notes">${escapeHtml(collection.notes)}</div>` : ''}
            </section>
            <section class="card events-detail-block">
                <h4>${COLLECTION_WORDS[collection.kind].children}</h4>
                <div class="events-detail-list">
                    ${children
                        .map((child) => `
                        <div class="events-detail-row">
                            <div>
                                <div class="events-detail-row-title">${escapeHtml(child.title || '(无标题)')}</div>
                                <div class="events-detail-row-meta">${escapeHtml(formatEventDateTime(child.start_time))} · ${escapeHtml(child.id)}</div>
                            </div>
                            <button type="button" class="btn btn-secondary btn-sm" data-open-detail="${escapeHtml(child.id)}">详情</button>
                        </div>
                    `)
                        .join('')}
                </div>
            </section>
        </div>`;
}

async function openCollectionDetail(collectionId) {
    try {
        const res = await api.get(`/events/collections/${encodeURIComponent(collectionId)}/detail`);
        const detail = res.data;
        const collection = detail.collection;
        const content = showModal(COLLECTION_WORDS[collection.kind].name, safeHtml(renderCollectionDetailBody(detail)), {
            footer: safeHtml(`
                <button type="button" class="btn btn-secondary" id="events-collection-close">关闭</button>
                <button type="button" class="btn btn-primary" id="events-collection-edit">编辑整体</button>
                <button type="button" class="btn btn-danger" id="events-collection-delete">删除整体</button>
            `),
        });
        content.querySelector('#events-collection-close').onclick = closeModal;
        content.querySelector('#events-collection-edit').onclick = () => {
            closeModal(content);
            openCollectionEditor(collection);
        };
        content.querySelector('#events-collection-delete').onclick = () => {
            closeModal(content);
            return deleteCollection(collection);
        };
        content.addEventListener('click', async (event) => {
            const trigger = event.target.closest('[data-open-detail]');
            if (trigger?.dataset.openDetail) {
                closeModal(content);
                await openEventDetail(trigger.dataset.openDetail);
            }
        });
    } catch (err) {
        showToast(`加载集合失败：${errorMessage(err)}`, 'error');
    }
}

function renderDetailBody({ event, series }) {
    const { collection, reminders } = event;
    return `
        <div class="events-detail-shell">
            <section class="events-detail-summary">
                <div class="events-detail-meta">
                    ${kindPill(event.kind)}
                    ${event.category ? `<span class="events-pill">${escapeHtml(event.category)}</span>` : ''}
                    ${event.location ? `<span class="events-pill"><span class="pixel-icon" data-icon="pin" aria-hidden="true"></span>${escapeHtml(event.location)}</span>` : ''}
                </div>
                ${collection ? `<div class="events-detail-collection">${escapeHtml(collection.title || COLLECTION_WORDS[collection.kind].name)}</div>` : ''}
                <h3 class="events-detail-title">${escapeHtml(event.title || '(无标题)')}</h3>
                <div class="events-detail-time">${escapeHtml(formatEventDateTime(event.start_time))}${event.end_time ? ` - ${escapeHtml(formatEventDateTime(event.end_time))}` : ''}</div>
                ${event.notes ? `<div class="events-detail-notes">${escapeHtml(event.notes)}</div>` : ''}
            </section>
            <section class="events-detail-block">
                <h4>提醒</h4>
                ${
                    reminders.length
                        ? `
                    <div class="events-detail-list">
                        ${reminders
                            .map((row) => {
                                const isConfirmed = row.status === 'confirmed';
                                return `
                            <div class="events-detail-row">
                                <div>
                                    <div class="events-detail-row-title">${escapeHtml(formatEventDateTime(row.time))}</div>
                                    <div class="events-detail-row-meta" data-reminder-meta>${escapeHtml(reminderMetaLabel(row.status, row.repeat_count, Boolean(row.sent_at), row.missed))}</div>
                                </div>
                                <div class="events-detail-reminder-actions">
                                    <button
                                        type="button"
                                        class="btn btn-secondary btn-sm events-reminder-toggle"
                                        data-toggle-reminder
                                        data-reminder-time="${escapeHtml(row.time)}"
                                        data-reminder-confirmed="${isConfirmed ? 'true' : 'false'}"
                                        ${canToggleReminder(row.time) ? '' : 'disabled'}
                                    >${isConfirmed ? '重新开启' : '提前确认'}</button>
                                    <span class="events-status ${row.status}" data-reminder-status>${reminderStatusLabel(row.status, row.missed)}</span>
                                </div>
                            </div>
                        `;
                            })
                            .join('')}
                    </div>`
                        : '<div class="events-detail-empty">当前没有提醒。</div>'
                }
            </section>
            ${
                series.length
                    ? `
                <section class="card events-detail-block">
                    <h4>${COLLECTION_WORDS[collection.kind].series}</h4>
                    <div class="events-detail-list">
                        ${series
                            .map(
                                (item) => `
                            <div class="events-detail-row">
                                <div>
                                ${item.current ? '<span class="tag events-pill">当前</span>' : `<button type="button" class="btn btn-secondary btn-sm" data-open-detail="${escapeHtml(item.id)}">详情</button>`}
                                    <div class="events-detail-row-title">${escapeHtml(item.title || '(无标题)')}</div>
                                    <div class="events-detail-row-meta">${escapeHtml(formatEventDateTime(item.start_time))}</div>
                                </div>
                            </div>
                        `,
                            )
                            .join('')}
                    </div>
                </section>`
                    : ''
            }
            ${
                collection
                    ? `
                <section class="events-detail-block">
                    <h4>整体</h4>
                    <button type="button" class="btn btn-secondary btn-sm" data-open-collection="${escapeHtml(collection.id)}">管理“${escapeHtml(collection.title || COLLECTION_WORDS[collection.kind].name)}”</button>
                </section>`
                    : ''
            }
        </div>`;
}

export async function openEventDetail(eventId) {
    try {
        const res    = await api.get(`/events/${encodeURIComponent(eventId)}/detail`);
        const detail = res.data;
        const event  = detail.event;
        if (!event) throw new Error('日程数据不完整');
        const actionNoun              = detailActionNoun(event);
        let stopReminderExpiryWatcher = () => {};
        const content                 = showModal('日程详情', safeHtml(renderDetailBody(detail)), {
            footer: safeHtml(`
                <button type="button" class="btn btn-secondary" id="events-detail-close">关闭</button>
                ${event.collection ? '<button type="button" class="btn btn-secondary" id="events-detail-group">管理整体</button>' : ''}
                <button type="button" class="btn btn-primary" id="events-detail-edit">编辑${actionNoun}</button>
                <button type="button" class="btn btn-danger" id="events-detail-delete">删除${actionNoun}</button>
            `),
            onClose: () => stopReminderExpiryWatcher(),
        });
        stopReminderExpiryWatcher = watchReminderExpiry(content);
        content.querySelector('#events-detail-close').onclick = closeModal;
        const groupButton = content.querySelector('#events-detail-group');
        if (groupButton) {
            groupButton.onclick = async () => {
                closeModal(content);
                await openCollectionDetail(event.collection.id);
            };
        }
        content.querySelector('#events-detail-edit').onclick = () => {
            closeModal(content);
            openEventEditor(event);
        };
        content.querySelector('#events-detail-delete').onclick = () => {
            closeModal(content);
            return deleteEvent(event);
        };
        content.addEventListener('click', async (clickEvent) => {
            const reminderButton = clickEvent.target.closest('[data-toggle-reminder]');
            if (reminderButton) {
                const remindTime = reminderButton.dataset.reminderTime;
                if (!canToggleReminder(remindTime)) {
                    reminderButton.disabled = true;
                    showToast('提醒时间已到，不能再修改确认状态', 'error');
                    return;
                }

                const shouldConfirm = reminderButton.dataset.reminderConfirmed !== 'true';
                reminderButton.disabled = true;
                try {
                    const response = await api.put(
                        `/events/${encodeURIComponent(eventId)}/reminders/confirmation`,
                        { remind_time: remindTime, confirmed: shouldConfirm },
                    );
                    const reminder      = response.data.reminder;
                    const status        = reminder.status;
                    const row           = reminderButton.closest('.events-detail-row');
                    const statusElement = row?.querySelector('[data-reminder-status]');
                    const metaElement   = row?.querySelector('[data-reminder-meta]');

                    reminderButton.dataset.reminderConfirmed = status === 'confirmed' ? 'true' : 'false';
                    reminderButton.textContent = status === 'confirmed' ? '重新开启' : '提前确认';
                    reminderButton.disabled = !canToggleReminder(remindTime);
                    if (statusElement) {
                        statusElement.className = `events-status ${status}`;
                        statusElement.textContent = reminderStatusLabel(status);
                    }
                    if (metaElement) {
                        metaElement.textContent = reminderMetaLabel(status, reminder.repeat_count, Boolean(reminder.sent_at));
                    }

                    emitDataChanged('event');
                    showToast(shouldConfirm ? '已提前确认，本次提醒不会发送' : '提醒已重新开启', 'success');
                } catch (err) {
                    const message = errorMessage(err);
                    const expired = message.includes('提醒时间已到');
                    reminderButton.disabled = expired || !canToggleReminder(remindTime);
                    showToast(`操作失败：${message}`, 'error');
                }
                return;
            }

            const trigger = clickEvent.target.closest('[data-open-collection]');
            if (trigger?.dataset.openCollection) {
            const sibling = clickEvent.target.closest('[data-open-detail]');
            if (sibling?.dataset.openDetail) {
                closeModal(content);
                await openEventDetail(sibling.dataset.openDetail);
            }
                closeModal(content);
                await openCollectionDetail(trigger.dataset.openCollection);
            }
        });
    } catch (err) {
        showToast(`加载详情失败：${errorMessage(err)}`, 'error');
    }
}

function attachPageListeners() {
    const root = _container;

    initCustomSelects(root, {
        'events-filter-category': async (value) => {
            _state.filters.category = value;
            await loadOverview({ preserveScroll: true });
        },
        'events-filter-kind': async (value) => {
            _state.filters.kind = value;
            await loadOverview({ preserveScroll: true });
        },
        'events-filter-reminder': async (value) => {
            _state.filters.reminder = value;
            await loadOverview({ preserveScroll: true });
        },
    });

    root.querySelectorAll('[data-view-mode]').forEach((button) => {
        button.onclick = async () => {
            const nextMode = button.dataset.viewMode;
            if (_state.viewMode === nextMode) return;
            _state.viewMode = nextMode;
            await loadOverview({ preserveScroll: true });
        };
    });

    root.querySelector('#events-add-top').onclick = () => openEventEditor(null, _state.selectedDate);

    const keywordInput = root.querySelector('#events-filter-keyword');
    keywordInput.onchange = async () => {
        _state.filters.keyword = keywordInput.value.trim();
        await loadOverview({ preserveScroll: true });
    };

    const prevMonth = root.querySelector('#events-prev-month');
    if (prevMonth) {
        prevMonth.onclick = async () => {
            _state.monthCursor = addMonths(_state.monthCursor, -1);
            _state.selectedDate = isoDate(_state.monthCursor);
            await loadOverview({ preserveScroll: true });
        };
    }
    const nextMonth = root.querySelector('#events-next-month');
    if (nextMonth) {
        nextMonth.onclick = async () => {
            _state.monthCursor = addMonths(_state.monthCursor, 1);
            _state.selectedDate = isoDate(_state.monthCursor);
            await loadOverview({ preserveScroll: true });
        };
    }

    const addDay = root.querySelector('#events-add-day');
    if (addDay) addDay.onclick = () => openEventEditor(null, addDay.dataset.date);

    root.onclick = async (event) => {
        const dayButton = event.target.closest('[data-select-day]');
        if (dayButton?.dataset.selectDay) {
            _state.selectedDate = dayButton.dataset.selectDay;
            renderPage();
            return;
        }

        const detailTrigger = event.target.closest('[data-open-detail], [data-event-id]');
        if (detailTrigger) {
            const eventId = detailTrigger.dataset.openDetail || detailTrigger.dataset.eventId;
            if (eventId) await openEventDetail(eventId);
            return;
        }

        const rangeButton = event.target.closest('[data-list-range]');
        if (rangeButton) {
            const nextRange = rangeButton.dataset.listRange;
            if (_state.listRange !== nextRange) {
                _state.listRange = nextRange;
                if (nextRange === 'custom' && !_state.customStart && !_state.customEnd) {
                    const range = currentRange();
                    _state.customStart = range.start;
                    _state.customEnd = range.end;
                }
                await loadOverview({ preserveScroll: true });
            }
        }
    };

    const customStart      = root.querySelector('#events-custom-start');
    const customEnd        = root.querySelector('#events-custom-end');
    const customApply      = root.querySelector('#events-custom-apply');
    const applyCustomRange = async () => {
        const nextStart = customStart.value.trim();
        const nextEnd   = customEnd.value.trim();
        if (!isValidDateInput(nextStart) || !isValidDateInput(nextEnd)) {
            showToast('请输入有效日期，格式为 YYYY-MM-DD', 'error');
            return;
        }
        if (nextStart > nextEnd) {
            showToast('开始日期不能晚于结束日期', 'error');
            return;
        }
        _state.customStart = nextStart;
        _state.customEnd = nextEnd;
        await loadOverview({ preserveScroll: true });
    };
    bindEnterAction(customStart, applyCustomRange);
    bindEnterAction(customEnd, applyCustomRange);
    if (customApply) customApply.onclick = applyCustomRange;
}

export function render(container) {
    destroy();
    _container = container;
    _state = initialState(todayInUserTimeZone());
    renderPage();
    void loadOverview();

    _unsubscribeDataChanges = subscribeDataChanges('event', () => loadOverview({ preserveScroll: true }));
}

export function destroy() {
    _loadGate.invalidate();
    _unsubscribeDataChanges?.();
    _unsubscribeDataChanges = null;
    _container = null;
}
