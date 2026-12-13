/** Pendo Web 列表分页：渲染上一页、下一页，并在异步切页期间锁住按钮。 */

export function renderPagination(container, { page, pageSize, total, onChange }) {
    const totalPages  = Math.max(1, Math.ceil(total / pageSize));
    const currentPage = Math.min(Math.max(1, page), totalPages);
    if (totalPages <= 1) {
        container.replaceChildren();
        return;
    }

    const pageButton = (label, nextPage) => {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'page-btn';
        button.textContent = label;
        button.dataset.page = String(nextPage);
        button.disabled = nextPage < 1 || nextPage > totalPages;
        return button;
    };

    const pageInfo = document.createElement('span');
    pageInfo.className = 'page-info';
    pageInfo.setAttribute('aria-live', 'polite');
    pageInfo.textContent = `${currentPage} / ${totalPages}`;

    const previousButton = pageButton('‹ 上一页', currentPage - 1);
    const nextButton     = pageButton('下一页 ›', currentPage + 1);
    const enabledButtons = [previousButton, nextButton].filter((button) => !button.disabled);
    const setDisabled    = (disabled) => enabledButtons.forEach((button) => (button.disabled = disabled));
    let changing         = false;
    for (const button of enabledButtons) {
        button.onclick = async () => {
            if (changing) return;
            changing = true;
            setDisabled(true);
            try {
                await onChange(Number(button.dataset.page));
            } finally {
                changing = false;
                setDisabled(false);
            }
        };
    }

    const pagination = document.createElement('nav');
    pagination.className = 'pagination';
    pagination.setAttribute('aria-label', '分页');
    pagination.append(previousButton, pageInfo, nextButton);
    container.replaceChildren(pagination);
}
