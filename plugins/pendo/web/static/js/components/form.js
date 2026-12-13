/** Pendo Web 通用编辑表单的安全标记、取值和互斥按钮交互。 */

import { initCustomSelects, renderCustomSelect } from './custom_select.js';
import { moodIcon, pixelIcon } from '../utils/icons.js';
import { escapeHtml } from '../utils/ui.js';

const PRIORITY_OPTIONS = [
    { value: '1', label: '紧急' },
    { value: '2', label: '高优先' },
    { value: '3', label: '中优先' },
    { value: '4', label: '低优先' },
    { value: '5', label: '最低' },
];

/** 按字段定义生成表单标记。字段取 name、label、type、value、required、placeholder 和各类型的专用项，select 与 mood 的 options 是 { value, label } 列表。 */
export function buildFormHTML(fields) {
    return fields
        .map((field, index) => {
            const rawName         = field.name;
            const rawFieldId      = `form-field-${rawName}-${index}`;
            const rawLabelId      = `${rawFieldId}-label`;
            const name            = escapeHtml(rawName);
            const fieldId         = escapeHtml(rawFieldId);
            const labelId         = escapeHtml(rawLabelId);
            const label           = escapeHtml(field.label);
            const placeholderText = field.placeholder ?? '';
            const placeholder     = escapeHtml(placeholderText);
            const value           = field.value ?? '';
            const required        = field.required ? ' required' : '';
            let labelForId        = rawFieldId;
            let input;

            switch (field.type) {
                case 'select': {
                    const themeClass = field.selectThemeClass || 'pselect-theme-ledger';
                    input = renderCustomSelect({
                        id: rawFieldId,
                        name: rawName,
                        options: field.options,
                        selected: value,
                        placeholder: placeholderText || '请选择',
                        className: `pselect-form pselect-block ${themeClass}`,
                        labelledBy: rawLabelId,
                    });
                    labelForId = `${rawFieldId}-trigger`;
                    break;
                }
                case 'textarea':
                    input = `<textarea id="${fieldId}" name="${name}" class="form-input" rows="${escapeHtml(field.rows || 4)}" placeholder="${placeholder}" aria-labelledby="${labelId}" data-text-limit="${rawName === 'remark' ? 2000 : 50000}"${required}>${escapeHtml(value)}</textarea><small class="form-text-count" aria-live="polite"></small>`;
                    break;
                case 'datetime':
                    input = `<input id="${fieldId}" type="text" name="${name}" class="form-input" value="${escapeHtml(value)}" inputmode="numeric" placeholder="${escapeHtml(placeholderText || 'YYYY-MM-DD HH:mm')}" aria-labelledby="${labelId}"${required}>`;
                    break;
                case 'date':
                    input = `<input id="${fieldId}" type="text" name="${name}" class="form-input" value="${escapeHtml(value)}" inputmode="numeric" placeholder="${escapeHtml(placeholderText || 'YYYY-MM-DD')}" aria-labelledby="${labelId}"${required}>`;
                    break;
                case 'number': {
                    const min  = field.min == null ? '' : ` min="${escapeHtml(field.min)}"`;
                    const max  = field.max == null ? '' : ` max="${escapeHtml(field.max)}"`;
                    const step = escapeHtml(field.step ?? 'any');
                    input = `<input id="${fieldId}" type="number" name="${name}" class="form-input" value="${escapeHtml(value)}"${min}${max} step="${step}" placeholder="${placeholder}" aria-labelledby="${labelId}"${required}>`;
                    break;
                }
                case 'checkbox':
                    input = `<label class="form-checkbox"><input id="${fieldId}" type="checkbox" name="${name}" class="form-input" aria-labelledby="${labelId}"${value ? ' checked' : ''}${required}> <span>${escapeHtml(field.checkboxLabel || '启用')}</span></label>`;
                    break;
                case 'priority': {
                    const selectedPriority = String(value);
                    input = `<div class="priority-selector" data-name="${name}" role="group" aria-labelledby="${labelId}">
                        ${PRIORITY_OPTIONS.map((option) => {
                            const active = selectedPriority === option.value;
                            return `<button type="button" class="priority-btn priority-${option.value}${active ? ' active' : ''}" data-value="${option.value}" title="${option.label}" aria-label="${option.label}" aria-pressed="${active ? 'true' : 'false'}">${pixelIcon('flag')}</button>`;
                        }).join('')}
                    </div>`;
                    labelForId = '';
                    break;
                }
                case 'mood': {
                    input = `<div class="mood-selector" data-name="${name}" role="group" aria-labelledby="${labelId}">
                        ${field.options
                            .map((option) => {
                                const active = option.value === value;
                                return `<button type="button" class="mood-btn${active ? ' active' : ''}" data-value="${escapeHtml(option.value)}" title="${escapeHtml(option.label)}" aria-label="${escapeHtml(option.label)}" aria-pressed="${active ? 'true' : 'false'}">${moodIcon(option.value)}</button>`;
                            })
                            .join('')}
                    </div>`;
                    labelForId = '';
                    break;
                }
                default:
                    input = `<input id="${fieldId}" type="text" name="${name}" class="form-input" value="${escapeHtml(value)}" placeholder="${placeholder}" aria-labelledby="${labelId}"${required}>`;
            }

            const forAttribute = labelForId ? ` for="${escapeHtml(labelForId)}"` : '';
            return `<div class="form-group">
                <label class="form-label" id="${labelId}"${forAttribute}>${label}${field.required ? ' <span class="text-danger">*</span>' : ''}</label>
                ${input}
            </div>`;
        })
        .join('');
}

export function getFormData(container) {
    const data = {};

    container.querySelectorAll('.form-input').forEach((element) => {
        const name = element.name;
        if (!name) return;

        if (element.type === 'checkbox') {
            data[name] = element.checked;
        } else if (element.type === 'number') {
            const text   = element.value.trim();
            const number = Number(text);
            data[name] = text && Number.isFinite(number) ? number : null;
        } else {
            data[name] = element.value === '' ? null : element.value;
        }
    });

    container.querySelectorAll('.priority-selector .active').forEach((element) => {
        data[element.closest('.priority-selector').dataset.name] = Number(element.dataset.value);
    });
    container.querySelectorAll('.mood-selector .active').forEach((element) => {
        data[element.closest('.mood-selector').dataset.name] = element.dataset.value;
    });
    return data;
}

/**
 * 记下编辑表单当前的全部输入（含尚未保存的草稿），供关闭弹窗后原样恢复。
 * 删除确认会替换掉编辑弹窗；取消删除或删除失败时用它回到用户离开时的状态。
 */
export function captureFormDraft(container) {
    const draft = { fields: [], groups: [] };
    container.querySelectorAll('.form-input').forEach((element) => {
        if (!element.name) return;
        draft.fields.push({ name: element.name, value: element.value, checked: element.checked });
    });
    container.querySelectorAll('.priority-selector, .mood-selector').forEach((group) => {
        const active = group.querySelector('.active');
        draft.groups.push({ name: group.dataset.name, value: active?.dataset.value ?? null });
    });
    return draft;
}

function restoreFormDraft(container, draft) {
    if (!container) return;
    const pending = new Map();
    for (const field of draft.fields) {
        if (!pending.has(field.name)) pending.set(field.name, []);
        pending.get(field.name).push(field);
    }
    container.querySelectorAll('.form-input').forEach((element) => {
        const field = pending.get(element.name)?.shift();
        if (!field) return;
        if (element.type === 'checkbox') element.checked = field.checked;
        else element.value = field.value;
        const select = element.closest('.pselect');
        if (!select) return;
        // 自定义选择框的可见标签与选中态跟随恢复的值。
        select.dataset.value = field.value;
        select.querySelectorAll('.pselect-option').forEach((option) => {
            const selected = (option.dataset.value ?? '') === field.value;
            option.classList.toggle('pselect-selected', selected);
            option.setAttribute('aria-selected', selected ? 'true' : 'false');
            if (selected) {
                const label = select.querySelector('.pselect-label');
                if (label) label.textContent = option.textContent.trim();
            }
        });
    });
    for (const group of draft.groups) {
        const element = [...container.querySelectorAll('.priority-selector, .mood-selector')]
            .find((candidate) => candidate.dataset.name === group.name);
        element?.querySelectorAll('[data-value]').forEach((button) => {
            const active = group.value !== null && button.dataset.value === group.value;
            button.classList.toggle('active', active);
            button.setAttribute('aria-pressed', active ? 'true' : 'false');
        });
    }
}

/** 重新打开编辑弹窗，并把之前记下的草稿填回去。 */
export async function reopenWithDraft(open, draft, formSelector) {
    await open();
    const form = document.getElementById('modal-content').querySelector(formSelector);
    restoreFormDraft(form, draft);
}

// 优先级与心情都属于单选按钮组，共用同一套状态同步逻辑。
function initExclusiveButtonGroups(container, groupSelector, buttonSelector) {
    container.querySelectorAll(groupSelector).forEach((group) => {
        const buttons = [...group.querySelectorAll(buttonSelector)];
        buttons.forEach((button) => {
            button.onclick = () => {
                buttons.forEach((candidate) => {
                    const active = candidate === button;
                    candidate.classList.toggle('active', active);
                    candidate.setAttribute('aria-pressed', active ? 'true' : 'false');
                });
            };
        });
    });
}

export function initFormInteractions(container) {
    initCustomSelects(container);
    initExclusiveButtonGroups(container, '.priority-selector', '.priority-btn');
    initExclusiveButtonGroups(container, '.mood-selector', '.mood-btn');
    const limited      = [...container.querySelectorAll('[data-text-limit]')];
    const updateLimits = () => {
        let valid = true;
        for (const input of limited) {
            const count   = [...input.value].length;
            const limit   = Number(input.dataset.textLimit);
            const message = count > limit ? `最多 ${limit} 字，当前 ${count} 字，请缩短内容后保存` : '';
            input.setCustomValidity(message);
            if (input.nextElementSibling?.classList.contains('form-text-count')) {
                input.nextElementSibling.textContent = `${count} / ${limit} 字${message ? ' · 已超限' : ''}`;
                input.nextElementSibling.classList.toggle('text-danger', Boolean(message));
            }
            valid = valid && !message;
        }
        return valid;
    };
    limited.forEach((input) => input.addEventListener('input', updateLimits));
    updateLimits();
    const guard = (event) => {
        if (event.type === 'click' && !/(?:save|submit|create|add)$/.test(event.target?.closest?.('button')?.id || '')) return;
        if (updateLimits()) return;
        event.preventDefault();
        event.stopImmediatePropagation();
        limited.find((input) => !input.checkValidity())?.reportValidity();
    };
    container.addEventListener('submit', guard, true);
    container.addEventListener('click', guard, true);
}
