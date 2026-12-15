import { api, apiDownload, apiUpload } from '../api.js';
import { showToast } from '../components/toast.js';
import { errorMessage, isValidDateInput, nonNegativeInteger, trimmedTextValue as textValue } from '../utils/format.js';
import { formatZonedDateTime, getUserTimeZone } from '../utils/timezone.js';
import { escapeHtml, pageHeader } from '../utils/ui.js';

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
const TYPE_VALUES     = new Set(TYPE_OPTIONS.map((item) => item.value));
const TYPE_LABELS     = Object.fromEntries([...TYPE_OPTIONS.map((item) => [item.value, item.label]), ['event_collection', '日程集合']]);
const RESULT_LABELS   = { inserted: '新增', skipped: '跳过', failed: '失败' };
const MAX_DETAIL_ROWS = 100;

let _container = null;
let _state     = null;

const typeLabel = (type) => TYPE_LABELS[type];

// 页面只展示五个用户类别；导出预览和操作记录里的日程集合头不单独列出。
const userTypes = (types) => types.filter((type) => TYPE_VALUES.has(type));

function toExportPreview({ selection, counts: rawCounts, warnings }) {
    const types  = userTypes(selection.types);
    const counts = types.map((type) => ({ type, count: rawCounts[type] }));
    return {
        selection: { types, start: selection.start, end: selection.end },
        counts,
        total: counts.reduce((sum, item) => sum + item.count, 0),
        warnings: warnings.slice(0, MAX_DETAIL_ROWS),
    };
}

// 明细行数多时只展开前面一部分，剩余条数另行说明。
function toInspect(data) {
    return {
        ...data,
        already_imported: data.already_imported === true,
        duplicateIds: data.errors.some((error) => error.code === 'duplicate_source_id'),
        errors: data.errors.slice(0, MAX_DETAIL_ROWS).map((error) => ({
            path: error.path || '未知文件',
            line: nonNegativeInteger(error.line),
            message: error.message || '未知校验错误',
        })),
    };
}

// 失败明细是校验错误，不带类型，不在这里展开。
function toImportResult({ results, details }) {
    return {
        results,
        details: Object.fromEntries(
            Object.keys(RESULT_LABELS).map((kind) => [
                kind,
                details[kind].slice(0, MAX_DETAIL_ROWS).filter((row) => row.type in TYPE_LABELS),
            ]),
        ),
    };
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
    Object.assign(_state.import, {
        generation: _state.import.generation + 1,
        file: file ?? null,
        inspect: null,
        selectedTypes: [],
        invalidPolicy: 'abort',
        inspecting: false,
        executing: false,
        result: null,
    });
}

function transferFilename(file) {
    // 文件名按 UTF-8 百分号编码，保证 HTTP 请求头只含 ASCII。
    return encodeURIComponent(file.name.replace(/[\r\n]/g, '_').slice(0, 255));
}

function exportSelection() {
    const { selectedTypes: types, preset } = _state.export;
    const fail = (error) => ({ error, payload: null, signature: '' });
    let start  = null;
    let end    = null;
    if (!types.length) return fail('至少保留一个导出类别');
    if (preset === 'custom') {
        const customStart = textValue(_state.export.start);
        const customEnd   = textValue(_state.export.end);
        if (!isValidDateInput(customStart) || !isValidDateInput(customEnd)) return fail('自定义范围需要填写两个有效日期');
        if (customStart > customEnd) return fail('开始日期不能晚于结束日期');
        start = customStart;
        end   = customEnd;
    }

    const payload = { types, preset, start, end, timezone: getUserTimeZone() };
    return { error: '', payload, signature: JSON.stringify(payload) };
}

// 所有外部文本都在插入 HTML 前转义。
function renderPage() {
    if (!_container || !_state) return;
    const busy =
        (_state.tab === 'export' && (_state.export.loading || _state.export.downloading)) ||
        (_state.tab === 'import' &&
            (_state.import.inspecting || _state.import.executing)) ||
        (_state.tab === 'history' && _state.history.loading);
    _container.innerHTML = `
        <div class="page transfer-shell" aria-busy="${busy}">
            <div class="transfer-stack">
                ${pageHeader({
                    eyebrow: 'TRANSFER',
                    title: '数据迁移',
                    subtitle: '导出完整备份，或从备份包导入历史记录。',
                    actions: '<a class="btn btn-secondary" href="#/settings">‹ 返回设置</a>',
                })}
                <div class="transfer-tabs" role="group" aria-label="数据迁移视图">
                    <button type="button" class="seg transfer-tab ${_state.tab === 'export' ? 'active' : ''}" data-transfer-tab="export" aria-pressed="${_state.tab === 'export'}">导出</button>
                    <button type="button" class="seg transfer-tab ${_state.tab === 'import' ? 'active' : ''}" data-transfer-tab="import" aria-pressed="${_state.tab === 'import'}">导入</button>
                    <button type="button" class="seg transfer-tab ${_state.tab === 'history' ? 'active' : ''}" data-transfer-tab="history" aria-pressed="${_state.tab === 'history'}">操作记录</button>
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
            <div class="panel transfer-card">
                <h3>导出备份</h3>
                <p>完整备份包含全部类别、全部时间的有效记录，也包含未来日程。你可以调整类别和时间范围，预览后下载 <code>.pendo.zip</code> 文件。</p>
                <button type="button" class="transfer-btn secondary transfer-full-backup" id="btn-transfer-full-backup" ${busy ? 'disabled' : ''}>选择完整备份</button>
                <div class="transfer-section">
                    <div class="transfer-section-label">导出类别</div>
                    <div class="transfer-type-grid">${TYPE_OPTIONS.map(renderExportTypeCard).join('')}</div>
                </div>
                <div class="transfer-section">
                    <div class="transfer-section-label">时间范围</div>
                    <div class="transfer-preset-row" role="group" aria-label="导出时间范围">${PRESETS.map((item) => `<button type="button" class="seg transfer-pill ${state.preset === item.value ? 'active' : ''}" data-export-preset="${item.value}" aria-pressed="${state.preset === item.value}" ${busy ? 'disabled' : ''}>${item.label}</button>`).join('')}</div>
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
            <aside class="panel transfer-sidecard">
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
    return `<button type="button" class="card transfer-type-card ${active ? 'active' : ''}" data-export-type="${item.value}" aria-pressed="${active}" ${busy ? 'disabled' : ''}><div class="transfer-type-title">${item.label}</div><div class="transfer-type-hint">${item.hint}</div></button>`;
}

function renderExportPreview(preview) {
    if (!preview) {
        return `<div class="transfer-section"><div class="empty transfer-empty">点击“预览导出”查看记录数量与日期范围。</div></div>`;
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
                <article class="card transfer-summary-card"><div class="transfer-summary-label">总条数</div><div class="readout transfer-summary-value">${preview.total}</div><div class="transfer-summary-meta">本次备份预计导出的记录总数</div></article>
                <article class="card transfer-summary-card"><div class="transfer-summary-label">类别数</div><div class="readout transfer-summary-value">${preview.selection.types.length}</div><div class="transfer-summary-meta">当前勾选参与导出的模块</div></article>
                <article class="card transfer-summary-card"><div class="transfer-summary-label">时间范围</div><div class="readout transfer-summary-value range">${rangeText}</div><div class="transfer-summary-meta">按这个口径打包数据</div></article>
            </div>
            <div class="transfer-list">${preview.counts.map(({ type, count }) => `<div class="card transfer-list-row"><div><div class="transfer-list-title">${typeLabel(type)}</div><div class="transfer-list-meta">命中的 ${typeLabel(type)} 记录</div></div><div class="transfer-list-value">${count}</div></div>`).join('')}</div>
            ${warningsHtml}
        </div>`;
}

function renderImportTab() {
    const {file, inspect, selectedTypes, invalidPolicy, inspecting, executing, result} = _state.import;
    const busy  = inspecting || executing ? 'disabled' : '';
    const types = inspect?.summary.types ?? [];
    return `<section class="panel transfer-card">
        <h3>导入备份</h3>
        <label>选择 .pendo.zip 文件 <input id="transfer-file-input" type="file" accept=".zip" ${busy}></label>
        ${file ? `<p>${escapeHtml(file.name)}</p>` : ''}
        <button class="transfer-btn secondary" id="btn-transfer-inspect" ${!file || busy ? 'disabled' : ''}>${inspecting ? '正在预检…' : '预检文件'}</button>
        ${inspect ? `<h4>预检结果</h4>
            <p>可导入 ${inspect.counts.valid} 条 · 校验错误 ${inspect.counts.errors} 条</p>
            ${inspect.already_imported ? '<p>此备份已导入过。再次导入会跳过已有 ID。</p>' : ''}
            ${inspect.errors.length ? renderValidationErrors(inspect.errors, inspect.counts.errors, '') : ''}
            ${inspect.samples.length ? `<h4>记录示例</h4>${renderRows(inspect.samples)}` : ''}
            <fieldset ${busy}><legend>导入类别</legend>${types.map(type => `<label><input type="checkbox" data-import-type="${type}" ${selectedTypes.includes(type) ? 'checked' : ''}> ${typeLabel(type)}</label>`).join('')}</fieldset>
            <label><input id="skip-invalid" type="checkbox" ${inspect.duplicateIds ? 'disabled' : ''} ${invalidPolicy === 'skip_invalid' ? 'checked' : ''} ${busy}> 跳过校验错误的记录</label>
            <p>${inspect.duplicateIds ? '请修正备份中重复的来源 ID，然后重新预检。' : '提交时跳过已有 ID，并显示各类结果的数量与明细。'}</p>
            <button class="transfer-btn primary" id="btn-transfer-execute" ${busy || inspect.duplicateIds || !selectedTypes.length || (inspect.counts.errors && invalidPolicy === 'abort') ? 'disabled' : ''}>${executing ? '正在导入…' : '确认导入'}</button>` : ''}
        ${result ? `<h4>导入已完成</h4>${Object.entries(RESULT_LABELS).map(([kind, label]) => `<details ${kind === 'skipped' ? 'open' : ''}><summary>${label} ${result.results[kind]} 条</summary>${renderRows(result.details[kind], result.results[kind])}</details>`).join('')}` : ''}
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
        : `<div class="empty transfer-empty">${escapeHtml(emptyMessage)}</div>`;
    return `<div class="transfer-errors">${rows}${hiddenCount ? `<div class="empty transfer-empty">另有 ${hiddenCount} 条错误未在页面展开，请修复已显示问题后重新预检。</div>` : ''}</div>`;
}

function renderHistoryTab() {
    const state = _state.history;
    if (state.loading) {
        return `<div class="panel transfer-card"><div class="empty transfer-empty" role="status" aria-live="polite">正在加载操作记录...</div></div>`;
    }
    if (!state.logs.length) {
        return `<div class="panel transfer-card"><h3>操作记录</h3><p>这里会记录每次导入和导出操作的审计日志，方便追踪数据变更历史。</p><div class="transfer-section"><div class="empty transfer-empty">暂无操作记录。完成一次导入或导出后，这里会自动出现。</div></div></div>`;
    }
    return `
        <div class="panel transfer-card">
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
    const typesText = userTypes(log.types ?? []).map(typeLabel).join('、') || '未知';
    const summary   = log.result_summary ?? {};
    let detail      = `${log.record_count || 0} 条记录`;
    if (isImport && ['inserted', 'updated', 'skipped'].some((key) => key in summary)) {
        detail = `新增 ${summary.inserted ?? 0}，更新 ${summary.updated ?? 0}，跳过 ${summary.skipped ?? 0}`;
    }
    const time     = log.created_at ? formatZonedDateTime(log.created_at, '') : '';
    const filename = log.filename ? escapeHtml(log.filename) : '';
    return `
        <div class="transfer-log-row">
            <div class="transfer-log-icon ${isImport ? 'import' : 'export'}">${isImport ? '↓' : '↑'}</div>
            <div>
                <div class="transfer-log-title">${isImport ? '导入' : '导出'} · ${typesText}</div>
                <div class="transfer-log-meta">${detail}${filename ? ` · ${filename}` : ''}</div>
            </div>
            <div class="transfer-log-time">${time}</div>
        </div>
    `;
}

// 页面每次重绘后重新绑定当前节点，避免保留已经脱离 DOM 的监听器引用。
function attachListeners() {
    _container.querySelectorAll('[data-transfer-tab]').forEach((button) => {
        button.onclick = () => {
            const tab = button.dataset.transferTab;
            if (tab === _state.tab) return;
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
            if (preset === _state.export.preset || _state.export.loading || _state.export.downloading) return;
            _state.export.preset = preset;
            _state.export.preview = null;
            if (preset !== 'custom') {
                _state.export.start = '';
                _state.export.end = '';
            }
            renderPage();
        };
    });
    for (const [selector, key] of [['#transfer-export-start', 'start'], ['#transfer-export-end', 'end']]) {
        const input = _container.querySelector(selector);
        if (!input) continue;
        input.oninput = () => {
            if (_state.export.loading || _state.export.downloading) return;
            _state.export[key] = input.value;
            _state.export.preview = null;
            _container.querySelector('#transfer-export-preview').innerHTML = renderExportPreview(null);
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

function toggleExportType(type) {
    if (_state.export.loading || _state.export.downloading) return;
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
    if (state.export.loading || state.export.downloading) return;
    const selection = exportSelection();
    if (selection.error) {
        showToast(selection.error, 'warning');
        return;
    }

    state.export.loading = true;
    renderPage();
    try {
        const response = await api.post('/transfer/export/preview', {
            selection: selection.payload,
        });
        if (!isCurrentState(state) || exportSelection().signature !== selection.signature) return;
        state.export.preview = toExportPreview(response.data);
    } catch (error) {
        if (isCurrentState(state)) showToast(`导出预览失败：${errorMessage(error)}`, 'error');
    } finally {
        if (isCurrentState(state)) {
            state.export.loading = false;
            renderPage();
        }
    }
}

async function downloadExport() {
    const state = _state;
    if (state.export.loading || state.export.downloading) return;
    const selection = exportSelection();
    if (selection.error) {
        showToast(selection.error, 'warning');
        return;
    }

    state.export.downloading = true;
    renderPage();
    try {
        const { blob, filename } = await apiDownload('/transfer/export/download', {
            selection: selection.payload,
        });
        if (!isCurrentState(state) || exportSelection().signature !== selection.signature) return;
        const url    = URL.createObjectURL(blob);
        const anchor = document.createElement('a');
        anchor.href = url;
        anchor.download = filename;
        document.body.appendChild(anchor);
        try {
            anchor.click();
        } finally {
            anchor.remove();
            URL.revokeObjectURL(url);
        }
        state.history.loaded = false;
        showToast('备份已开始下载', 'success');
    } catch (error) {
        if (isCurrentState(state)) showToast(`导出失败：${errorMessage(error)}`, 'error');
    } finally {
        if (isCurrentState(state)) {
            state.export.downloading = false;
            renderPage();
        }
    }
}

async function inspectImportFile() {
    const state = _state;
    if (state.import.inspecting || state.import.executing) return;
    const file = state.import.file;
    if (!file) {
        showToast('请先选择一个 .pendo.zip 文件', 'warning');
        return;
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
        if (!isCurrentState(state) || state.import.file !== file || state.import.generation !== generation) return;
        const inspect = toInspect(response.data);
        state.import.inspect = inspect;
        state.import.selectedTypes = [...inspect.summary.types];
        showToast('文件预检完成', 'success');
    } catch (error) {
        if (isCurrentState(state) && state.import.file === file && state.import.generation === generation) {
            showToast(`预检失败：${errorMessage(error)}`, 'error');
        }
    } finally {
        if (isCurrentState(state) && state.import.file === file && state.import.generation === generation) {
            state.import.inspecting = false;
            renderPage();
        }
    }
}

async function executeImportFile() {
    const state = _state;
    if (state.import.inspecting || state.import.executing) return;
    const file    = state.import.file;
    const inspect = state.import.inspect;
    if (!file || !inspect) {
        showToast('请先完成文件预检', 'warning');
        return;
    }
    const selectedTypes = state.import.selectedTypes;
    if (!selectedTypes.length) {
        showToast('至少选择一个要导入的类别', 'warning');
        return;
    }
    if (inspect.duplicateIds) return;
    if (inspect.counts.errors && state.import.invalidPolicy === 'abort') {
        showToast('请修复文件或勾选跳过校验错误的记录', 'warning');
        return;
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
            return;
        state.import.result = toImportResult(response.data);
        showToast('导入已执行', 'success');
        state.history.loaded = false;
    } catch (error) {
        if (isCurrentState(state) && state.import.file === file && state.import.generation === generation) {
            showToast(`导入失败：${errorMessage(error)}`, 'error');
        }
    } finally {
        if (isCurrentState(state) && state.import.file === file && state.import.generation === generation) {
            state.import.executing = false;
            renderPage();
        }
    }
}

async function loadHistory() {
    const state = _state;
    if (state.history.loading) return;
    state.history.loading = true;
    renderPage();
    try {
        const response = await api.get('/transfer/logs', { limit: 50 });
        if (!isCurrentState(state)) return;
        state.history.logs = response.data.logs;
        state.history.loaded = true;
    } catch (error) {
        if (isCurrentState(state)) showToast(`加载操作记录失败：${errorMessage(error)}`, 'error');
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
