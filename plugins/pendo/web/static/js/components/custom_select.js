/** 无构建前端共用的可访问单选下拉框渲染与交互。 */

import { escapeHtml } from '../utils/ui.js';

const CHEVRON_SVG = `<svg class="pselect-chevron" width="13" height="13" viewBox="0 0 13 13" fill="none" aria-hidden="true">
    <path d="M3 5l3.5 3.5L10 5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>
</svg>`;

const changeCallbacks     = new WeakMap();
let documentClickAttached = false;

function normalizeOptions(options) {
    return options.map((option) => {
        if (typeof option !== 'object' || option === null) {
            const value = option ?? '';
            return { value, label: value };
        }
        return {
            value: option.value ?? '',
            label: option.label ?? option.value ?? '',
        };
    });
}

function closeCustomSelect(selectEl) {
    selectEl.classList.remove('pselect-open');
    const trigger = selectEl.querySelector('.pselect-trigger');
    const panel   = selectEl.querySelector('.pselect-panel');
    trigger.setAttribute('aria-expanded', 'false');
    trigger.removeAttribute('aria-activedescendant');
    panel.setAttribute('aria-hidden', 'true');
    panel.querySelectorAll('.pselect-option').forEach((option) => {
        option.classList.remove('pselect-active');
    });
}

function closeAllCustomSelects(except = null) {
    document.querySelectorAll('.pselect.pselect-open').forEach((selectEl) => {
        if (selectEl !== except) closeCustomSelect(selectEl);
    });
}

export function renderCustomSelect({
    id,
    name = '',
    options = [],
    selected = '',
    className = '',
    placeholder = '请选择',
    ariaLabel = '',
    labelledBy = '',
}) {
    const normalized  = normalizeOptions(options);
    let selectedIndex = normalized.findIndex((option) => String(option.value) === String(selected));
    const keptValue   = String(selected ?? '').trim();
    if (selectedIndex < 0 && keptValue) {
        // 已有值不在固定选项里（例如聊天端保存的自定义天气）：保留为一个可选项，
        // 不能静默改选第一项，否则保存其他字段时会把这个值清掉。
        normalized.push({ value: keptValue, label: keptValue });
        selectedIndex = normalized.length - 1;
    }
    if (selectedIndex < 0 && normalized.length) selectedIndex = 0;
    const current   = normalized[selectedIndex] ?? { value: '', label: placeholder };
    const disabled  = normalized.length === 0;
    const triggerId = `${id}-trigger`;
    const panelId   = `${id}-panel`;

    const optionHtml = normalized
        .map((option, index) => {
            const isSelected = index === selectedIndex;
            return `
                <div class="pselect-option${isSelected ? ' pselect-selected' : ''}"
                     id="${escapeHtml(`${id}-option-${index}`)}"
                     role="option"
                     aria-selected="${isSelected ? 'true' : 'false'}"
                     data-value="${escapeHtml(option.value)}">
                    ${escapeHtml(option.label)}
                </div>`;
        })
        .join('');
    const hiddenInput = name
        ? `<input type="hidden" class="form-input pselect-input" name="${escapeHtml(name)}" value="${escapeHtml(current.value)}">`
        : '';
    const rootClasses = `pselect${className ? ` ${escapeHtml(className)}` : ''}${disabled ? ' pselect-disabled' : ''}`;
    const accessibleName = labelledBy
        ? ` aria-labelledby="${escapeHtml(labelledBy)}"`
        : ` aria-label="${escapeHtml(ariaLabel || placeholder)}"`;

    return `
        <div class="${rootClasses}" id="${escapeHtml(id)}" data-value="${escapeHtml(current.value)}">
            ${hiddenInput}
            <button class="pselect-trigger"
                 id="${escapeHtml(triggerId)}"
                 type="button"
                 role="combobox"
                 tabindex="${disabled ? '-1' : '0'}"
                 aria-haspopup="listbox"
                 aria-expanded="false"
                 aria-controls="${escapeHtml(panelId)}"
                 aria-disabled="${disabled ? 'true' : 'false'}"${disabled ? ' disabled' : ''}${accessibleName}>
                <span class="pselect-label">${escapeHtml(current.label)}</span>
                ${CHEVRON_SVG}
            </button>
            <div class="pselect-panel"
                 id="${escapeHtml(panelId)}"
                 role="listbox"
                 aria-labelledby="${escapeHtml(triggerId)}"
                 aria-hidden="true">${optionHtml}</div>
        </div>`;
}

/** 筛选栏里带标签的下拉框，编号和类名由页面前缀 page 与 key 生成（如 events-filter-category）。 */
export function renderFilterSelect({ page, key, label, options, selected, placeholder }) {
    const id = `${page}-filter-${key}`;
    return `
        <div class="${page}-filter-field">
            <label id="${id}-label">${escapeHtml(label)}</label>
            ${renderCustomSelect({
                id,
                options,
                selected,
                className: `pselect-block pselect-theme-${page}`,
                placeholder,
                labelledBy: `${id}-label`,
            })}
        </div>`;
}

export function initCustomSelects(container, callbacks = {}) {
    if (!documentClickAttached) {
        document.addEventListener('click', () => closeAllCustomSelects());
        documentClickAttached = true;
    }

    container.querySelectorAll('.pselect').forEach((selectEl) => {
        const callback = callbacks[selectEl.id];
        if (callback) changeCallbacks.set(selectEl, callback);
        else changeCallbacks.delete(selectEl);

        if (selectEl.dataset.initialized === 'true') return;

        const trigger = selectEl.querySelector('.pselect-trigger');
        const panel   = selectEl.querySelector('.pselect-panel');
        const label   = selectEl.querySelector('.pselect-label');
        const input   = selectEl.querySelector('.pselect-input');

        const optionNodes = [...panel.querySelectorAll('.pselect-option')];
        selectEl.dataset.initialized = 'true';
        if (trigger.getAttribute('aria-disabled') === 'true' || !optionNodes.length) return;

        const markActive = (optionEl) => {
            optionNodes.forEach((option) => {
                option.classList.toggle('pselect-active', option === optionEl);
            });
            if (optionEl?.id) trigger.setAttribute('aria-activedescendant', optionEl.id);
            else trigger.removeAttribute('aria-activedescendant');
        };

        const openSelect = (preferredOption = null) => {
            closeAllCustomSelects(selectEl);
            selectEl.classList.add('pselect-open');
            trigger.setAttribute('aria-expanded', 'true');
            panel.setAttribute('aria-hidden', 'false');
            markActive(preferredOption || panel.querySelector('.pselect-selected') || optionNodes[0]);
        };

        const selectOption = (optionEl) => {
            const value = optionEl.dataset.value ?? '';
            selectEl.dataset.value = value;
            label.textContent = String(optionEl.textContent ?? '').trim();
            if (input) input.value = value;

            optionNodes.forEach((option) => {
                const isSelected = option === optionEl;
                option.classList.toggle('pselect-selected', isSelected);
                option.setAttribute('aria-selected', isSelected ? 'true' : 'false');
            });
            closeCustomSelect(selectEl);
            trigger.focus();
            changeCallbacks.get(selectEl)?.(value, selectEl);
        };

        const moveActive = (offset) => {
            const activeIndex = optionNodes.findIndex((option) => option.classList.contains('pselect-active'));
            const selectedIndex = optionNodes.findIndex((option) => option.classList.contains('pselect-selected'));
            const startIndex = activeIndex >= 0 ? activeIndex : Math.max(selectedIndex, 0);
            const nextIndex = Math.min(Math.max(startIndex + offset, 0), optionNodes.length - 1);
            markActive(optionNodes[nextIndex]);
        };

        trigger.addEventListener('click', (event) => {
            event.stopPropagation();
            if (selectEl.classList.contains('pselect-open')) closeCustomSelect(selectEl);
            else openSelect();
        });

        trigger.addEventListener('keydown', (event) => {
            const isOpen = selectEl.classList.contains('pselect-open');
            switch (event.key) {
                case 'ArrowDown':
                case 'ArrowUp':
                    event.preventDefault();
                    if (!isOpen) openSelect();
                    else moveActive(event.key === 'ArrowDown' ? 1 : -1);
                    break;
                case 'Home':
                case 'End':
                    event.preventDefault();
                    openSelect(optionNodes[event.key === 'Home' ? 0 : optionNodes.length - 1]);
                    break;
                case 'Enter':
                case ' ':
                    event.preventDefault();
                    if (!isOpen) {
                        openSelect();
                        break;
                    }
                    selectOption(panel.querySelector('.pselect-active') || panel.querySelector('.pselect-selected'));
                    break;
                case 'Escape':
                    if (isOpen) {
                        event.preventDefault();
                        event.stopPropagation();
                        closeCustomSelect(selectEl);
                    }
                    break;
                case 'Tab':
                    closeCustomSelect(selectEl);
                    break;
            }
        });

        panel.addEventListener('click', (event) => {
            event.stopPropagation();
            const optionEl = event.target.closest('.pselect-option');
            if (optionEl && optionNodes.includes(optionEl)) selectOption(optionEl);
        });
    });
}
