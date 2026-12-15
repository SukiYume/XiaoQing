/** Pendo Web 列表分页：渲染上一页、下一页，并在异步切页期间锁住按钮。 */

export function renderPagination(container, { page, pageSize, total, onChange }) {
    const totalPages  = Math.max(1, Math.ceil(total / pageSize));
    const currentPage = Math.min(Math.max(1, page), totalPages);
    if (totalPages <= 1) {
        container.replaceChildren();
        return;
    }

    // 切页期间锁住可点的按钮，防止重复触发
    const enabledButtons = [];
    const setDisabled    = (disabled) => enabledButtons.forEach((button) => (button.disabled = disabled));
    let changing         = false;

    const pageButton = (label, nextPage) => {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'page-btn';
        button.textContent = label;
        button.disabled = nextPage < 1 || nextPage > totalPages;
        if (!button.disabled) {
            enabledButtons.push(button);
            button.onclick = async () => {
                if (changing) return;
                changing = true;
                setDisabled(true);
                try {
                    await onChange(nextPage);
                } finally {
                    changing = false;
                    setDisabled(false);
                }
            };
        }
        return button;
    };

    const pageInfo = document.createElement('span');
    pageInfo.className = 'page-info';
    pageInfo.setAttribute('aria-live', 'polite');
    pageInfo.textContent = `${currentPage} / ${totalPages}`;

    const previousButton = pageButton('‹ 上一页', currentPage - 1);
    const nextButton     = pageButton('下一页 ›', currentPage + 1);

    const pagination = document.createElement('nav');
    pagination.className = 'pagination';
    pagination.setAttribute('aria-label', '分页');
    pagination.append(previousButton, pageInfo, nextButton);
    container.replaceChildren(pagination);
}
