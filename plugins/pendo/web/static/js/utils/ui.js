/** Pendo Web 共享的 HTML 转义和页面级 DOM 生命周期工具。 */

export function escapeHtml(value) {
    return String(value ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

/** 通知其他页面某类数据已变化，订阅了该类型的页面会刷新。 */
export function emitDataChanged(type) {
    window.dispatchEvent(new CustomEvent('pendo-data-changed', { detail: { type } }));
}

/** 订阅跨页面数据失效事件，并返回退订函数。 */
export function subscribeDataChanges(expectedType, refresh) {
    const handler = (event) => {
        const changedType = event.detail?.type;
        // 省略 type 表示全局失效。带 type 时只刷新对应页面。
        if (expectedType && changedType && changedType !== expectedType) return;
        return refresh(event);
    };
    window.addEventListener('pendo-data-changed', handler);
    return () => window.removeEventListener('pendo-data-changed', handler);
}

/**
 * “后发请求胜出”的门禁。begin() 登记一次新请求并返回检查它是否仍是最新的函数，
 * snapshot() 只取当前状态不登记，invalidate() 让所有在途请求作废（页面销毁时调用）。
 */
export function createLatestGate() {
    let version    = 0;
    const snapshot = () => {
        const mine = version;
        return () => mine === version;
    };
    return {
        snapshot,
        begin() {
            version += 1;
            return snapshot();
        },
        invalidate() {
            version += 1;
        },
    };
}

/** 把表单提交统一转交给已承载防重与加载状态的主按钮。 */
export function bindFormSubmit(form, submitButton) {
    form.onsubmit = (event) => {
        event.preventDefault();
        submitButton.click();
    };
}

/** 给日期等单行输入绑定一致的非输入法回车动作。 */
export function bindEnterAction(element, action) {
    if (!element) return;
    element.onkeydown = async (event) => {
        if (event.key === 'Enter' && !event.isComposing) {
            event.preventDefault();
            await action();
        }
    };
}

/** 页头：眉题、标题和一句说明，标签排在说明下面，右边放操作。各段内容由调用方转义。 */
export function pageHeader({ eyebrow, title, subtitle = '', tags = '', actions = '' }) {
    return `
        <header class="page-header">
            <div>
                <span class="eyebrow"><i></i>${eyebrow}</span>
                <h2>${title}</h2>
                ${subtitle ? `<p>${subtitle}</p>` : ''}
                ${tags ? `<div class="page-tags">${tags}</div>` : ''}
            </div>
            ${actions ? `<div class="page-actions">${actions}</div>` : ''}
        </header>`;
}
