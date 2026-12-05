import { api, apiDownload, apiUpload } from '../api.js';
import { showToast } from '../components/toast.js';
import {
    errorMessage,
    isRecord,
    isValidDateInput,
    nonNegativeInteger,
    trimmedTextValue as textValue,
} from '../utils/format.js';
import { formatZonedDateTime, getUserTimeZone } from '../utils/timezone.js';
import { escapeHtml } from '../utils/ui.js';

const TYPE_OPTIONS = [
    { value: 'event', label: '日程', hint: '安排与提醒' },
    { value: 'task', label: '待办', hint: '执行清单' },
    { value: 'ledger', label: '记账', hint: '收支记录' },
    { value: 'note', label: '笔记', hint: '知识沉淀' },
    { value: 'diary', label: '日记', hint: '书写记录' },
];
const PRESETS = [
    { value: 'week', label: '本周至今' },
    { value: 'month', label: '本月至今' },
    { value: 'quarter', label: '本季至今' },
    { value: 'year', label: '今年至今' },
    { value: 'last_year', label: '去年' },
    { value: 'custom', label: '自定义' },
    { value: 'all', label: '全部时间' },
];
const TABS                = new Set(['export', 'import', 'history']);
const TYPE_VALUES         = new Set(TYPE_OPTIONS.map((item) => item.value));
const DISPLAY_TYPE_VALUES = new Set([...TYPE_VALUES, 'event_collection']);
const TYPE_LABELS         = new Map(TYPE_OPTIONS.map((item) => [item.value, item.label]));
const PRESET_VALUES       = new Set(PRESETS.map((item) => item.value));
const RESULT_KINDS        = ['inserted', 'skipped', 'failed'];
const MAX_DETAIL_ROWS     = 100;


let _container = null;
let _state     = null;

// 所有接口响应先收敛到稳定结构，模板和动作层不再反复判断畸形数据。
function normalizeTypes(value) {
    if (!Array.isArray(value)) return [];
    const seen    = new Set();
    return value.reduce((types, rawType) => {
        const type = textValue(rawType);
        if (TYPE_VALUES.has(type) && !seen.has(type)) {
            seen.add(type);
            types.push(type);
        }
        return types;
    }, []);
}

function normalizeSample(value) {
    if (!isRecord(value)) return null;
    const type = textValue(value.type);
    if (!DISPLAY_TYPE_VALUES.has(type)) return null;
    return {
        type,
        id: textValue(value.id),
        title: textValue(value.title),
        reason: textValue(value.reason),
    };
}

function normalizeMessages(value) {
    if (!Array.isArray(value)) return [];
    return value
        .map((message) => textValue(message))
        .filter(Boolean)
        .slice(0, MAX_DETAIL_ROWS);
}

function normalizeValidationErrors(value) {
    if (!Array.isArray(value)) return [];
    return value
        .filter(isRecord)
        .map((error) => ({
            path: textValue(error.path) || '未知文件',
            line: nonNegativeInteger(error.line),
            message: textValue(error.message) || '未知校验错误',
        }))
        .slice(0, MAX_DETAIL_ROWS);
}

function normalizeExportPreview(value) {
    if (!isRecord(value)) return null;
    const selection = isRecord(value.selection) ? value.selection : {};
    const types     = normalizeTypes(selection.types);
    const rawCounts = isRecord(value.counts) ? value.counts : {};
    const counts    = types.map((type) => ({
        type,
        count: nonNegativeInteger(rawCounts[type]),
    }));
    const rawStart = textValue(selection.start);
    const rawEnd   = textValue(selection.end);
    const start    = isValidDateInput(rawStart) ? rawStart : '';
    const end      = isValidDateInput(rawEnd) ? rawEnd : '';
    const range    = start && end && start <= end ? { start, end } : { start: '', end: '' };
    return {
        selection: {
            types,
            preset: PRESET_VALUES.has(selection.preset) ? selection.preset : 'all',
            ...range,
        },
        counts,
        total: counts.reduce((sum, item) => sum + item.count, 0),
        warnings: normalizeMessages(value.warnings),
    };
}

function normalizeInspect(value) {
    if (!isRecord(value)) return null;
    const summary = isRecord(value.summary) ? value.summary : {};
    const counts  = isRecord(value.counts) ? value.counts : {};
    const samples = Array.isArray(value.samples) ? value.samples.map(normalizeSample).filter(Boolean).slice(0, 5) : [];
    return {
        summary: {
            types: normalizeTypes(summary.types),
        },
        counts: {
            valid: nonNegativeInteger(counts.valid),
            errors: nonNegativeInteger(counts.errors),
        },
        already_imported: value.already_imported === true,
        duplicateIds: Array.isArray(value.errors) && value.errors.some(error => error?.code === 'duplicate_source_id'),
        warnings: normalizeMessages(value.warnings),
        errors: normalizeValidationErrors(value.errors),
        samples,
    };
}

function normalizeImportResult(value) {
    if (!isRecord(value)) return null;
    const rawResults = isRecord(value.results) ? value.results : {};
    const rawDetails = isRecord(value.details) ? value.details : {};
    const details    = {};
    RESULT_KINDS.forEach((kind) => {
        details[kind] = Array.isArray(rawDetails[kind])
            ? rawDetails[kind].slice(0, MAX_DETAIL_ROWS).map(normalizeSample).filter(Boolean)
            : [];
    });
    return {
        results: Object.fromEntries(RESULT_KINDS.map((kind) => [kind, nonNegativeInteger(rawResults[kind])])),
        details,
    };
}

function normalizeLogs(value) {
    if (!Array.isArray(value)) return [];
    return value.reduce((logs, rawLog) => {
        if (!isRecord(rawLog)) return logs;
        const action = textValue(rawLog.action);
        if (!['import', 'export'].includes(action)) return logs;
        const summary = isRecord(rawLog.result_summary) ? rawLog.result_summary : {};
        logs.push({
            action,
            filename: textValue(rawLog.filename),
            types: normalizeTypes(rawLog.types),
            record_count: nonNegativeInteger(rawLog.record_count),
            has_result_counts: ['inserted', 'updated', 'skipped'].some((key) => Object.hasOwn(summary, key)),
            result_summary: {
                inserted: nonNegativeInteger(summary.inserted),
                updated: nonNegativeInteger(summary.updated),
                skipped: nonNegativeInteger(summary.skipped),
            },
            created_at: textValue(rawLog.created_at),
        });
        return logs;
    }, []);
}

function defaultState() {
    return {
        tab: 'export',
        export: {
            selectedTypes: TYPE_OPTIONS.map((item) => item.value),
            preset: 'all',
            start: '',
            end: '',
            preview: null,
            loading: false,
            downloading: false,
        },
        import: {
            generation: 0,
            file: null,
            inspect: null,
            selectedTypes: [],
            invalidPolicy: 'abort',
            inspecting: false,
            executing: false,
            result: null,
        },
        history: {
            logs: [],
            loading: false,
            loaded: false,
        },
    };
}

function isCurrentState(state) {
    return Boolean(_container && _state === state);
}

function setImportFile(file) {
    if (!_state) return;
    const nextFile = file && typeof file.name === 'string' ? file : null;
    Object.assign(_state.import, {
        generation: _state.import.generation + 1,
        file: nextFile,
        inspect: null,
        selectedTypes: [],
        invalidPolicy: 'abort',
        inspecting: false,
        executing: false,
        result: null,
    });
}

function transferFilename(file) {
    return (textValue(file?.name) || 'bundle.pendo.zip').replace(/[\r\n]/g, '_').slice(0, 255);
}

function exportSelection() {
    const state = _state?.export;
    if (!state) return { error: '导出页面已关闭', payload: null, signature: '' };

    const types       = normalizeTypes(state.selectedTypes);
    const preset      = PRESET_VALUES.has(state.preset) ? state.preset : 'month';
    const customStart = textValue(state.start);
    const customEnd   = textValue(state.end);
    let start         = null;
    let end           = null;
    if (!types.length) return { error: '至少保留一个导出类别', payload: null, signature: '' };
    if (preset === 'custom') {
        if (!isValidDateInput(customStart) || !isValidDateInput(customEnd)) {
            return {
                error: '自定义范围需要填写两个有效日期',
                payload: null,
                signature: '',
            };
        }
        if (customStart > customEnd) {
            return {
                error: '开始日期不能晚于结束日期',
                payload: null,
                signature: '',
            };
        }
        start = customStart;
        end = customEnd;
    }

    const timezone = getUserTimeZone();
    const payload  = { types, preset, start, end, timezone };
    return { error: '', payload, signature: JSON.stringify(payload) };
}

// 页面模板只读取规范化后的状态。所有外部文本都在插入 HTML 前转义。
function renderPage() {
    if (!_container || !_state) return;
    const busy =
        (_state.tab === 'export' && (_state.export.loading || _state.export.downloading)) ||
        (_state.tab === 'import' &&
            (_state.import.inspecting || _state.import.executing)) ||
        (_state.tab === 'history' && _state.history.loading);
    _container.innerHTML = `
        <div class="transfer-shell" aria-busy="${busy}">
            <div class="transfer-stack">
                <section class="transfer-hero pendo-page-header">
                    <a class="transfer-parent" href="#/settings">‹ 返回设置</a>
                    <h2>数据迁移</h2>
                </section>
                <div class="transfer-tabs" role="group" aria-label="数据迁移视图">
                    <button type="button" class="transfer-tab ${_state.tab === 'export' ? 'active' : ''}" data-transfer-tab="export" aria-pressed="${_state.tab === 'export'}">导出</button>
                    <button type="button" class="transfer-tab ${_state.tab === 'import' ? 'active' : ''}" data-transfer-tab="import" aria-pressed="${_state.tab === 'import'}">导入</button>
                    <button type="button" class="transfer-tab ${_state.tab === 'history' ? 'active' : ''}" data-transfer-tab="history" aria-pressed="${_state.tab === 'history'}">操作记录</button>
                </div>
                ${_state.tab === 'export' ? renderExportTab() : _state.tab === 'import' ? renderImportTab() : renderHistoryTab()}
            </div>
        </div>
    `;
    attachListeners();
}

function renderExportTab() {
    const state = _state.export;
    const busy  = state.loading || state.downloading;
    return `
        <section class="transfer-grid">
            <div class="transfer-card">
                <h3>导出备份</h3>
                <p>完整备份包含全部类别、全部时间的有效记录，也包含未来日程。你可以调整类别和时间范围，预览后下载 <code>.pendo.zip</code> 文件。</p>
                <button type="button" class="transfer-btn secondary transfer-full-backup" id="btn-transfer-full-backup" ${busy ? 'disabled' : ''}>选择完整备份</button>
                <div class="transfer-section">
                    <div class="transfer-section-label">导出类别</div>
                    <div class="transfer-type-grid">${TYPE_OPTIONS.map(renderExportTypeCard).join('')}</div>
                </div>
                <div class="transfer-section">
                    <div class="transfer-section-label">时间范围</div>
                    <div class="transfer-preset-row" role="group" aria-label="导出时间范围">${PRESETS.map((item) => `<button type="button" class="transfer-pill ${state.preset === item.value ? 'active' : ''}" data-export-preset="${item.value}" aria-pressed="${state.preset === item.value}" ${busy ? 'disabled' : ''}>${item.label}</button>`).join('')}</div>
                    ${
                        state.preset === 'custom'
                            ? `
                        <div class="transfer-date-row">
                            <div class="transfer-field"><label for="transfer-export-start">开始日期</label><input id="transfer-export-start" type="text" inputmode="numeric" pattern="\\d{4}-\\d{2}-\\d{2}" maxlength="10" autocomplete="off" spellcheck="false" placeholder="YYYY-MM-DD" value="${escapeHtml(state.start)}" ${busy ? 'disabled' : ''}></div>
                            <div class="transfer-field"><label for="transfer-export-end">结束日期</label><input id="transfer-export-end" type="text" inputmode="numeric" pattern="\\d{4}-\\d{2}-\\d{2}" maxlength="10" autocomplete="off" spellcheck="false" placeholder="YYYY-MM-DD" value="${escapeHtml(state.end)}" ${busy ? 'disabled' : ''}></div>
                        </div>`
                            : ''
                    }
                </div>
                <div class="transfer-section">
                    <div class="transfer-actions">
                        <button type="button" class="transfer-btn secondary" id="btn-transfer-preview" ${busy ? 'disabled' : ''} aria-busy="${state.loading}">${state.loading ? '预览中...' : '预览导出'}</button>
                        <button type="button" class="transfer-btn primary" id="btn-transfer-download" ${busy ? 'disabled' : ''} aria-busy="${state.downloading}">${state.downloading ? '生成中...' : '下载备份'}</button>
                    </div>
                </div>
                <div id="transfer-export-preview">${renderExportPreview(state.preview)}</div>
            </div>
            <aside class="transfer-sidecard">
                <h3>格式说明</h3>
                <p>导出文件内部包含 <code>manifest.json</code> 和按类型分开的 <code>ndjson</code> 数据文件，后续可以按全部类别或部分类别重新导入。</p>
                <div class="transfer-note">时间范围按各模块主业务时间字段筛选：日程按开始时间，待办按截止时间或创建时间，记账按账目日期，笔记按创建时间，日记按日记日期。时间以设置页保存的用户时区为准。</div>
            </aside>
        </section>
    `;
}

function renderExportTypeCard(item) {
    const active = _state.export.selectedTypes.includes(item.value);
    const busy   = _state.export.loading || _state.export.downloading;
    return `<button type="button" class="transfer-type-card ${active ? 'active' : ''}" data-export-type="${item.value}" aria-pressed="${active}" ${busy ? 'disabled' : ''}><div class="transfer-type-title">${item.label}</div><div class="transfer-type-hint">${item.hint}</div></button>`;
}

function renderExportPreview(preview) {
    if (!preview) {
        return `<div class="transfer-section"><div class="transfer-empty">点击“预览导出”查看记录数量与日期范围。</div></div>`;
    }
    const rangeText =
        preview.selection.start && preview.selection.end
            ? `${escapeHtml(preview.selection.start)} 至 ${escapeHtml(preview.selection.end)}`
            : '全部时间';
    const warningsHtml = preview.warnings.length
        ? `<div class="transfer-note preview-warnings">导出校验警告（${preview.warnings.length} 条）：${preview.warnings
              .slice(0, 5)
              .map((warning) => escapeHtml(warning))
              .join('；')}${preview.warnings.length > 5 ? '……' : ''}</div>`
        : '';
    return `
        <div class="transfer-section">
            <div class="transfer-section-label">预览结果</div>
            <div class="transfer-summary-grid three">
                <article class="transfer-summary-card"><div class="transfer-summary-label">总条数</div><div class="transfer-summary-value">${preview.total}</div><div class="transfer-summary-meta">本次备份预计导出的记录总数</div></article>
                <article class="transfer-summary-card"><div class="transfer-summary-label">类别数</div><div class="transfer-summary-value">${preview.selection.types.length}</div><div class="transfer-summary-meta">当前勾选参与导出的模块</div></article>
                <article class="transfer-summary-card"><div class="transfer-summary-label">时间范围</div><div class="transfer-summary-value range">${rangeText}</div><div class="transfer-summary-meta">按这个口径打包数据</div></article>
            </div>
            <div class="transfer-list">${preview.counts.map(({ type, count }) => `<div class="transfer-list-row"><div><div class="transfer-list-title">${typeLabel(type)}</div><div class="transfer-list-meta">命中的 ${typeLabel(type)} 记录</div></div><div class="transfer-list-value">${count}</div></div>`).join('')}</div>
            ${warningsHtml}
        </div>`;
}

function renderImportTab() {
    const {file, inspect, selectedTypes, invalidPolicy, inspecting, executing, result} = _state.import;
    const busy  = inspecting || executing ? 'disabled' : '';
    const types = inspect?.summary.types || [];
    return `<section class="transfer-card">
        <h3>导入备份</h3>
        <label>选择 .pendo.zip 文件 <input id="transfer-file-input" type="file" accept=".zip" ${busy}></label>
        ${file ? `<p>${escapeHtml(file.name)}</p>` : ''}
        <button class="transfer-btn secondary" id="btn-transfer-inspect" ${!file || busy ? 'disabled' : ''}>${inspecting ? '正在预检…' : '预检文件'}</button>
        ${inspect ? `<h4>预检结果</h4>
            <p>可导入 ${inspect.counts.valid} 条 · 校验错误 ${inspect.counts.errors} 条</p>
            ${inspect.already_imported ? '<p>此备份已导入过。再次导入会跳过已有 ID。</p>' : ''}
            ${inspect.warnings.map(w => `<p>${escapeHtml(w)}</p>`).join('')}
            ${inspect.errors.length ? renderValidationErrors(inspect.errors, inspect.counts.errors, '') : ''}
            ${inspect.samples.length ? `<h4>记录示例</h4>${renderRows(inspect.samples)}` : ''}
            <fieldset ${busy}><legend>导入类别</legend>${types.map(type => `<label><input type="checkbox" data-import-type="${type}" ${selectedTypes.includes(type) ? 'checked' : ''}> ${typeLabel(type)}</label>`).join('')}</fieldset>
            <label><input id="skip-invalid" type="checkbox" ${inspect.duplicateIds ? 'disabled' : ''} ${invalidPolicy === 'skip_invalid' ? 'checked' : ''} ${busy}> 跳过校验错误的记录</label>
            <p>${inspect.duplicateIds ? '请修正备份中重复的来源 ID，然后重新预检。' : '提交时跳过已有 ID，并显示各类结果的数量与明细。'}</p>
            <button class="transfer-btn primary" id="btn-transfer-execute" ${busy || inspect.duplicateIds || !selectedTypes.length || (inspect.counts.errors && invalidPolicy === 'abort') ? 'disabled' : ''}>${executing ? '正在导入…' : '确认导入'}</button>` : ''}
        ${result ? `<h4>导入已完成</h4>${RESULT_KINDS.map((kind, index) => `<details ${kind === 'skipped' ? 'open' : ''}><summary>${['新增','跳过','失败'][index]} ${result.results[kind]} 条</summary>${renderRows(result.details[kind], result.results[kind])}</details>`).join('')}` : ''}
    </section>`;
}

function renderRows(rows, total = rows.length) {
    const remaining = total - rows.length;
    return `<ul>${rows.map(row => `<li>${escapeHtml(typeLabel(row.type))} · ${escapeHtml(row.id)} · ${escapeHtml(row.title)} ${escapeHtml(row.reason)}</li>`).join('')}</ul>${remaining > 0 ? `<p>另有 ${remaining} 条明细未展开。</p>` : ''}`;
}

function renderValidationErrors(errors, total, emptyMessage) {
    const hiddenCount = Math.max(0, total - errors.length);
    const rows        = errors.length
        ? errors
              .map(
                  (error) =>
                      `<div class="transfer-error-row"><div class="transfer-error-title">${escapeHtml(error.path)} · 第 ${error.line || '?'} 行</div><div class="transfer-error-meta">${escapeHtml(error.message)}</div></div>`,
              )
              .join('')
        : `<div class="transfer-empty">${escapeHtml(emptyMessage)}</div>`;
    return `<div class="transfer-errors">${rows}${hiddenCount ? `<div class="transfer-empty">另有 ${hiddenCount} 条错误未在页面展开，请修复已显示问题后重新预检。</div>` : ''}</div>`;
}

function renderHistoryTab() {
    const state = _state.history;
    if (state.loading) {
        return `<div class="transfer-card"><div class="transfer-empty" role="status" aria-live="polite">正在加载操作记录...</div></div>`;
    }
    if (!state.logs.length) {
        return `<div class="transfer-card"><h3>操作记录</h3><p>这里会记录每次导入和导出操作的审计日志，方便追踪数据变更历史。</p><div class="transfer-section"><div class="transfer-empty">暂无操作记录。完成一次导入或导出后，这里会自动出现。</div></div></div>`;
    }
    return `
        <div class="transfer-card">
            <h3>操作记录</h3>
            <p>最近 50 条导入和导出操作记录。</p>
            <div class="transfer-section">
                <div class="transfer-list">
                    ${state.logs.map(renderLogRow).join('')}
                </div>
            </div>
        </div>
    `;
}

function renderLogRow(log) {
    const isImport  = log.action === 'import';
    const icon      = isImport ? '↓' : '↑';
    const iconClass = isImport ? 'import' : 'export';
    const label     = isImport ? '导入' : '导出';
    const types     = Array.isArray(log.types) ? log.types : [];
    const typesText = types.map(typeLabel).join('、') || '未知';
    const summary   = log.result_summary || {};
    let detail      = `${log.record_count || 0} 条记录`;
    if (isImport && log.has_result_counts) {
        detail = `新增 ${summary.inserted}，更新 ${summary.updated || 0}，跳过 ${summary.skipped || 0}`;
    }
    const time     = log.created_at ? formatZonedDateTime(log.created_at, '') : '';
    const filename = log.filename ? escapeHtml(log.filename) : '';
    return `
        <div class="transfer-log-row">
            <div class="transfer-log-icon ${iconClass}">${icon}</div>
            <div>
                <div class="transfer-log-title">${label} · ${typesText}</div>
                <div class="transfer-log-meta">${detail}${filename ? ` · ${filename}` : ''}</div>
            </div>
            <div class="transfer-log-time">${time}</div>
        </div>
    `;
}

// 页面每次重绘后重新绑定当前节点，避免保留已经脱离 DOM 的监听器引用。
function attachListeners() {
    if (!_container || !_state) return;
    _container.querySelectorAll('[data-transfer-tab]').forEach((button) => {
        button.onclick = () => {
            const tab = button.dataset.transferTab;
            if (!TABS.has(tab) || tab === _state.tab) return;
            _state.tab = tab;
            if (tab === 'history' && !_state.history.loaded) {
                if (_state.history.loading) renderPage();
                else void loadHistory();
                return;
            }
            renderPage();
        };
    });
    if (_state.tab === 'export') return attachExportListeners();
    if (_state.tab === 'import') return attachImportListeners();
}

function attachExportListeners() {
    _container.querySelectorAll('[data-export-type]').forEach((button) => {
        button.onclick = () => toggleExportType(button.dataset.exportType);
    });
    const fullBackup = _container.querySelector('#btn-transfer-full-backup');
    if (fullBackup) fullBackup.onclick = () => {
        if (_state.export.loading || _state.export.downloading) return;
        _state.export.selectedTypes = TYPE_OPTIONS.map(item => item.value);
        _state.export.preset = 'all';
        _state.export.start = '';
        _state.export.end = '';
        _state.export.preview = null;
        renderPage();
    };
    _container.querySelectorAll('[data-export-preset]').forEach((button) => {
        button.onclick = () => {
            const preset = button.dataset.exportPreset;
            if (
                !PRESET_VALUES.has(preset) ||
                preset === _state.export.preset ||
                _state.export.loading ||
                _state.export.downloading
            )
                return;
            _state.export.preset = preset;
            _state.export.preview = null;
            if (preset !== 'custom') {
                _state.export.start = '';
                _state.export.end = '';
            }
            renderPage();
        };
    });
    const startInput = _container.querySelector('#transfer-export-start');
    const endInput   = _container.querySelector('#transfer-export-end');
    if (startInput) {
        startInput.oninput = () => {
            if (!_state.export.loading && !_state.export.downloading) {
                _state.export.start = startInput.value;
                _state.export.preview = null;
                const preview = _container.querySelector('#transfer-export-preview');
                if (preview) preview.innerHTML = renderExportPreview(null);
            }
        };
    }
    if (endInput) {
        endInput.oninput = () => {
            if (!_state.export.loading && !_state.export.downloading) {
                _state.export.end = endInput.value;
                _state.export.preview = null;
                const preview = _container.querySelector('#transfer-export-preview');
                if (preview) preview.innerHTML = renderExportPreview(null);
            }
        };
    }
    _container.querySelector('#btn-transfer-preview')?.addEventListener('click', previewExport);
    _container.querySelector('#btn-transfer-download')?.addEventListener('click', downloadExport);
}

function attachImportListeners() {
    const fileInput  = _container.querySelector('#transfer-file-input');
    if (fileInput) fileInput.onchange = () => {
        setImportFile(fileInput.files?.[0]);
        renderPage();
    };
    _container.querySelector('#btn-transfer-inspect')?.addEventListener('click', inspectImportFile);
    _container.querySelector('#btn-transfer-execute')?.addEventListener('click', executeImportFile);
    const skip = _container.querySelector('#skip-invalid');
    if (skip) skip.onchange = () => {
        _state.import.invalidPolicy = skip.checked ? 'skip_invalid' : 'abort';
        renderPage();
    };
    _container.querySelectorAll('[data-import-type]').forEach((input) => {
        input.onchange = () => updateImportType(input.dataset.importType, input.checked);
    });
}

function updateImportType(type, checked) {
    const state = _state.import;
    if (state.inspecting || state.executing || !state.inspect?.summary.types.includes(type)) return;
    state.selectedTypes = state.selectedTypes.filter(value => value !== type);
    if (checked) state.selectedTypes.push(type);
    renderPage();
}

function typeLabel(type) {
    if (type === 'event_collection') return '日程集合';
    return TYPE_LABELS.get(type) || '未知类型';
}

function toggleExportType(type) {
    if (!TYPE_VALUES.has(type) || _state.export.loading || _state.export.downloading) return;
    const selected = _state.export.selectedTypes;
    if (selected.includes(type)) {
        if (selected.length === 1) return showToast('至少保留一个导出类别', 'warning');
        _state.export.selectedTypes = selected.filter((value) => value !== type);
    } else {
        _state.export.selectedTypes = [...selected, type];
    }
    _state.export.preview = null;
    renderPage();
}

// 所有异步动作都捕获本轮状态，并在回写前确认页面、文件和选择条件仍然有效。
async function previewExport() {
    const state = _state;
    if (!state || state.export.loading || state.export.downloading) return false;
    const selection = exportSelection();
    if (selection.error) {
        showToast(selection.error, 'warning');
        return false;
    }

    state.export.loading = true;
    renderPage();
    try {
        const response = await api.post('/transfer/export/preview', {
            selection: selection.payload,
        });
        if (!isCurrentState(state) || exportSelection().signature !== selection.signature) return false;
        const preview = normalizeExportPreview(response?.data);
        if (!preview) throw new Error('预览响应格式无效');
        state.export.preview = preview;
        return true;
    } catch (error) {
        if (isCurrentState(state)) showToast(`导出预览失败：${errorMessage(error)}`, 'error');
        return false;
    } finally {
        if (isCurrentState(state)) {
            state.export.loading = false;
            renderPage();
        }
    }
}

async function downloadExport() {
    const state = _state;
    if (!state || state.export.loading || state.export.downloading) return false;
    const selection = exportSelection();
    if (selection.error) {
        showToast(selection.error, 'warning');
        return false;
    }

    state.export.downloading = true;
    renderPage();
    try {
        const { blob, filename } = await apiDownload('/transfer/export/download', {
            selection: selection.payload,
        });
        if (!isCurrentState(state) || exportSelection().signature !== selection.signature) return false;
        const url  = URL.createObjectURL(blob);
        let anchor = null;
        try {
            anchor = document.createElement('a');
            anchor.href = url;
            anchor.download = textValue(filename) || 'pendo-export.pendo.zip';
            document.body.appendChild(anchor);
            anchor.click();
        } finally {
            anchor?.remove();
            URL.revokeObjectURL(url);
        }
        state.history.loaded = false;
        showToast('备份已开始下载', 'success');
        return true;
    } catch (error) {
        if (isCurrentState(state)) showToast(`导出失败：${errorMessage(error)}`, 'error');
        return false;
    } finally {
        if (isCurrentState(state)) {
            state.export.downloading = false;
            renderPage();
        }
    }
}

async function inspectImportFile() {
    const state = _state;
    if (!state || state.import.inspecting || state.import.executing) return false;
    const file = state.import.file;
    if (!file) {
        showToast('请先选择一个 .pendo.zip 文件', 'warning');
        return false;
    }

    const generation = state.import.generation;
    state.import.inspecting = true;
    state.import.inspect = null;
    state.import.selectedTypes = [];
    state.import.result = null;
    renderPage();
    try {
        const response = await apiUpload('/transfer/import/inspect', file, {
            'Content-Type': 'application/zip',
            'X-Transfer-Filename': transferFilename(file),
        });
        if (!isCurrentState(state) || state.import.file !== file || state.import.generation !== generation)
            return false;
        const inspect = normalizeInspect(response?.data);
        if (!inspect) throw new Error('预检响应格式无效');
        state.import.inspect = inspect;
        state.import.selectedTypes = [...inspect.summary.types];
        showToast('文件预检完成', 'success');
        return true;
    } catch (error) {
        if (isCurrentState(state) && state.import.file === file && state.import.generation === generation) {
            showToast(`预检失败：${errorMessage(error)}`, 'error');
        }
        return false;
    } finally {
        if (isCurrentState(state) && state.import.file === file && state.import.generation === generation) {
            state.import.inspecting = false;
            renderPage();
        }
    }
}

async function executeImportFile() {
    const state = _state;
    if (!state || state.import.inspecting || state.import.executing) return false;
    const file    = state.import.file;
    const inspect = state.import.inspect;
    if (!file || !inspect) {
        showToast('请先完成文件预检', 'warning');
        return false;
    }
    const selectedTypes = normalizeTypes(state.import.selectedTypes).filter((type) =>
        inspect.summary.types.includes(type),
    );
    if (!selectedTypes.length) {
        showToast('至少选择一个要导入的类别', 'warning');
        return false;
    }
    if (inspect.duplicateIds) return false;
    if (inspect.counts.errors && state.import.invalidPolicy === 'abort') {
        showToast('请修复文件或勾选跳过校验错误的记录', 'warning');
        return false;
    }

    const generation = state.import.generation;
    state.import.executing = true;
    state.import.result = null;
    renderPage();
    try {
        const response = await apiUpload('/transfer/import/execute', file, {
            'Content-Type': 'application/zip',
            'X-Transfer-Filename': transferFilename(file),
            'X-Transfer-Options': JSON.stringify({
                types: selectedTypes,
                invalid_policy: state.import.invalidPolicy,
            }),
        });
        if (
            !isCurrentState(state) ||
            state.import.file !== file ||
            state.import.inspect !== inspect ||
            state.import.generation !== generation
        )
            return false;
        const result = normalizeImportResult(response?.data);
        if (!result) throw new Error('导入响应格式无效');
        state.import.result = result;
        showToast('导入已执行', 'success');
        state.history.loaded = false;
        return true;
    } catch (error) {
        if (isCurrentState(state) && state.import.file === file && state.import.generation === generation) {
            showToast(`导入失败：${errorMessage(error)}`, 'error');
        }
        return false;
    } finally {
        if (isCurrentState(state) && state.import.file === file && state.import.generation === generation) {
            state.import.executing = false;
            renderPage();
        }
    }
}

async function loadHistory() {
    const state = _state;
    if (!state || state.history.loading) return false;
    state.history.loading = true;
    renderPage();
    try {
        const response = await api.get('/transfer/logs', { limit: 50 });
        if (!isCurrentState(state)) return false;
        state.history.logs = normalizeLogs(response?.data?.logs);
        state.history.loaded = true;
        return true;
    } catch (error) {
        if (isCurrentState(state)) showToast(`加载操作记录失败：${errorMessage(error)}`, 'error');
        return false;
    } finally {
        if (isCurrentState(state)) {
            state.history.loading = false;
            renderPage();
        }
    }
}

// 路由生命周期只保留当前页面状态。销毁后，迟到的请求会被 isCurrentState 拦截。
export function render(container) {
    _container = container;
    _state = defaultState();
    renderPage();
}

export function destroy() {
    _container = null;
    _state = null;
}
