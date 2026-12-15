/** 列表与统计页面共享的用户时区自然日期范围和数据首尾边界查询。 */

import { api } from '../api.js';
import { isoDate, isValidDateInput, parseDate } from './format.js';
import { todayInUserTimeZone } from './timezone.js';

export const RANGE_PRESET_OPTIONS = [
    { key: 'week', label: '本周' },
    { key: 'month', label: '本月' },
    { key: 'quarter', label: '本季' },
    { key: 'year', label: '今年' },
    { key: 'last_year', label: '去年' },
    { key: 'custom', label: '自定义' },
    { key: 'all', label: '全部' },
];

// 取前 10 位作日期键，不是有效日期时返回空串。
function normalizeDateKey(value) {
    const key = String(value ?? '').trim().slice(0, 10);
    return isValidDateInput(key) ? key : '';
}

function resolveToday(today) {
    const key = normalizeDateKey(today) || todayInUserTimeZone();
    return { date: parseDate(key), key };
}

export function derivePresetRange(
    preset,
    { today, customStart = '', customEnd = '', customFallback = 'month', allStart = '', allEnd = '' } = {},
) {
    const { date: base, key: todayKey } = resolveToday(today);

    // 自然周期始终覆盖完整区间，不在今天提前截断。
    switch (preset) {
        case 'week': {
            const monday = new Date(base);
            monday.setDate(base.getDate() - ((base.getDay() + 6) % 7));
            const sunday = new Date(monday);
            sunday.setDate(monday.getDate() + 6);
            return { start: isoDate(monday), end: isoDate(sunday) };
        }
        case 'month':
            return {
                start: isoDate(new Date(base.getFullYear(), base.getMonth(), 1)),
                end: isoDate(new Date(base.getFullYear(), base.getMonth() + 1, 0)),
            };
        case 'quarter': {
            const firstMonth = Math.floor(base.getMonth() / 3) * 3;
            return {
                start: isoDate(new Date(base.getFullYear(), firstMonth, 1)),
                end: isoDate(new Date(base.getFullYear(), firstMonth + 3, 0)),
            };
        }
        case 'year':
            return {
                start: isoDate(new Date(base.getFullYear(), 0, 1)),
                end: isoDate(new Date(base.getFullYear(), 11, 31)),
            };
        case 'last_year': {
            const year = base.getFullYear() - 1;
            return { start: `${year}-01-01`, end: `${year}-12-31` };
        }
        case 'custom': {
            const start = normalizeDateKey(customStart);
            const end   = normalizeDateKey(customEnd);
            if (start && end) return { start, end };
            if (!customFallback) return { start: '', end: '' };
            return derivePresetRange(customFallback, {
                today: todayKey,
                allStart,
                allEnd,
                customFallback: '',
            });
        }
        case 'all':
            return {
                start: normalizeDateKey(allStart) || todayKey,
                end: normalizeDateKey(allEnd) || todayKey,
            };
        case 'today':
        default:
            return { start: todayKey, end: todayKey };
    }
}

/** 服务端按用户时区独立聚合全部记录的首尾日期；没有记录时首尾都取 fallbackEnd（默认今天）。 */
export async function fetchItemRangeBounds({ type, currency, filters = {}, fallbackEnd }) {
    const response = await api.get('/items/date-bounds', { ...filters, type, ...(currency ? { currency } : {}) });
    const fallback = resolveToday(fallbackEnd).key;
    return {
        start: normalizeDateKey(response.data.start) || fallback,
        end: normalizeDateKey(response.data.end) || fallback,
    };
}
