/** Pendo Web 各页面共用的“确认后删除”流程。 */

import { api } from '../api.js';
import { errorMessage } from '../utils/format.js';
import { emitDataChanged } from '../utils/ui.js';
import { showConfirmModal } from './modal.js';
import { showToast } from './toast.js';

/**
 * 弹窗确认后删除 path 指向的数据，成功后提示 doneText 并通知 type 类数据已变化。
 * confirm 是确认框的 title、message、可选的 confirmText 和 cancelText；
 * 取消时调用 onCancel，删除失败时调用 onFailure（比如带着草稿重新打开编辑弹窗）。
 */
export async function confirmAndDelete({ path, type, confirm, doneText, onCancel, onFailure }) {
    const confirmed = await showConfirmModal({ confirmText: '删除', ...confirm });
    if (!confirmed) {
        await onCancel?.();
        return;
    }
    try {
        await api.delete(path);
        showToast(doneText, 'success');
        emitDataChanged(type);
    } catch (error) {
        showToast(`删除失败：${errorMessage(error)}`, 'error');
        await onFailure?.();
    }
}
