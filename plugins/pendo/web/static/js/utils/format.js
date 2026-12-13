/** Pendo Web 共享的数据边界、纯日期、文本预览和分币种金额格式化工具。 */

const DATE_KEY_PATTERN = /^\d{4}-\d{2}-\d{2}$/;

export function isRecord(value) {
    return value !== null && typeof value === 'object' && !Array.isArray(value);
}

export function records(value) {
    return Array.isArray(value) ? value.filter(isRecord) : [];
}

export function finiteNumber(value, fallback = 0) {
    const number = Number(value);
    return Number.isFinite(number) ? number || 0 : fallback;
}

export function nonNegativeInteger(value) {
    return Math.max(0, Math.trunc(finiteNumber(value)));
}

/** 保留接口中的标量文本语义。对象和数组一律回退。 */
export function textValue(value, fallback = '') {
    if (typeof value === 'string') return value;
    if (typeof value === 'number' || typeof value === 'boolean') return String(value);
    return fallback;
}

/** 表单和标识字段只接受字符串，并在边界处去除首尾空白。 */
export function trimmedTextValue(value) {
    return typeof value === 'string' ? value.trim() : '';
}

export function errorMessage(error, fallback = '未知错误') {
    const nested = isRecord(error) ? trimmedTextValue(error.message) : '';
    return nested || trimmedTextValue(error) || fallback;
}

export function pad2(value) {
    return String(value).padStart(2, '0');
}

export function isoDate(date) {
    if (!(date instanceof Date) || Number.isNaN(date.getTime())) return '';
    return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}`;
}

export function parseDate(value) {
    let date;
    let text = '';

    if (value instanceof Date) {
        date = new Date(value.getTime());
    } else if (typeof value === 'number') {
        if (!Number.isFinite(value)) return null;
        date = new Date(value);
    } else if (typeof value === 'string') {
        text = value.trim();
        if (!text) return null;
        // 纯日期按墙钟午夜解析，避免浏览器把 YYYY-MM-DD 当作 UTC 后换日。
        date = new Date(DATE_KEY_PATTERN.test(text) ? `${text}T00:00:00` : text);
    } else {
        return null;
    }

    if (Number.isNaN(date.getTime())) return null;
    if (DATE_KEY_PATTERN.test(text) && isoDate(date) !== text) return null;
    return date;
}

export function isValidDateInput(value) {
    const text = String(value ?? '').trim();
    return DATE_KEY_PATTERN.test(text) && parseDate(text) !== null;
}

export function previewText(value, maxLength = 100) {
    const text = String(value ?? '').trim();
    if (!text) return '';

    const characters = Array.from(text);
    return characters.length <= maxLength ? text : `${characters.slice(0, maxLength).join('')}...`;
}

/** 在 length 个点里均匀取至多 maxCount 个下标，首尾必取，用于图表横轴标签。 */
export function evenIndexes(length, maxCount) {
    const count = Math.min(length, maxCount);
    if (count < 2) return count ? [0] : [];
    return Array.from({ length: count }, (_, index) => Math.round((index * (length - 1)) / (count - 1)));
}

function currencyPrefix(currency) {
    const code = String(currency || 'CNY').trim().toUpperCase();
    return code === 'CNY' ? '¥' : /^[A-Z]{3}$/.test(code) ? `${code} ` : '未知币种 ';
}

export function formatAmount(value, currency = 'CNY') {
    const amount = finiteNumber(value);
    const sign   = amount < 0 ? '-' : '';
    return `${sign}${currencyPrefix(currency)}${Math.abs(amount).toLocaleString('zh-CN', {
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
    })}`;
}

export function formatMoneyCompact(value, currency = 'CNY') {
    const amount   = finiteNumber(value);
    const sign     = amount < 0 ? '-' : '';
    const absolute = Math.abs(amount);
    if (absolute >= 10000) return `${sign}${currencyPrefix(currency)}${(absolute / 10000).toFixed(1)}万`;
    if (absolute >= 1000) return `${sign}${currencyPrefix(currency)}${(absolute / 1000).toFixed(1)}k`;
    return `${sign}${currencyPrefix(currency)}${absolute.toFixed(0)}`;
}
