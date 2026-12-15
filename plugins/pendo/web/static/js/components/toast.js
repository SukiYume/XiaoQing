/** Pendo Web 的全局提示。 */

const DISPLAY_DURATION_MS = 3000;
const EXIT_DURATION_MS    = 250;

/** 显示一条全局提示，type 取 success、error、info、warning。消息按文本渲染，不会被当作 HTML。 */
export function showToast(message, type = 'info') {
    const toast = document.createElement('div');
    toast.className = `toast toast-${type}`;

    const messageElement = document.createElement('span');
    messageElement.className = 'toast-message';
    messageElement.textContent = message;

    const dismissButton = document.createElement('button');
    dismissButton.type = 'button';
    dismissButton.className = 'toast-dismiss';
    dismissButton.textContent = '×';
    dismissButton.setAttribute('aria-label', '关闭提示');
    toast.append(messageElement, dismissButton);

    // 手动关闭时清除自动计时器，只保留一次退场和节点移除。
    const dismiss = () => {
        clearTimeout(autoDismissTimer);
        toast.classList.remove('toast-show');
        setTimeout(() => toast.remove(), EXIT_DURATION_MS);
    };
    const autoDismissTimer = setTimeout(dismiss, DISPLAY_DURATION_MS);

    dismissButton.addEventListener('click', dismiss);
    document.getElementById('toast-container').appendChild(toast);

    // 节点挂载后再切换状态，确保浏览器能够播放进入动画。
    requestAnimationFrame(() => toast.classList.add('toast-show'));
}
