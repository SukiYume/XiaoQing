/** Pendo Web 共享的标签表、数据边界、纯日期、文本预览与字数，以及分币种、带收支方向的金额格式化工具。 */

const DATE_KEY_PATTERN = /^\d{4}-\d{2}-\d{2}$/;

// 优先级 1 到 5 的名称：表单和看板用完整写法，待办页和统计页用短写法
export const PRIORITY_LABELS       = Object.freeze({ 1: '紧急', 2: '高优先', 3: '中优先', 4: '低优先', 5: '最低' });
export const PRIORITY_SHORT_LABELS = Object.freeze({ 1: '紧急', 2: '高', 3: '中', 4: '低', 5: '最低' });
// 周一开头的星期名
export const WEEKDAYS = Object.freeze(['周一', '周二', '周三', '周四', '周五', '周六', '周日']);
// 条目类型的名称（笔记关联和统计页的写法）
export const ITEM_TYPE_LABELS = Object.freeze({ event: '日程', task: '待办', ledger: '账目', note: '笔记', diary: '日记' });

function isRecord(value) {
    return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function finiteNumber(value) {
    const number = Number(value);
    return Number.isFinite(number) ? number || 0 : 0;
}

/** 保留接口中的标量文本语义。对象和数组一律当作空串。 */
export function textValue(value) {
    if (typeof value === 'string') return value;
    if (typeof value === 'number' || typeof value === 'boolean') return String(value);
    return '';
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

/** 日期键 YYYY-MM-DD 按墙钟午夜读成 Date（不让浏览器当作 UTC 后换日）；不是有效日期时为 null。 */
export function parseDate(value) {
    const text = String(value ?? '').trim();
    if (!DATE_KEY_PATTERN.test(text)) return null;
    const date = new Date(`${text}T00:00:00`);
    return isoDate(date) === text ? date : null;
}

/** 日期是星期几。 */
export function weekdayName(date) {
    return WEEKDAYS[(date.getDay() + 6) % 7];
}

export function isValidDateInput(value) {
    return parseDate(value) !== null;
}

export function previewText(value, maxLength = 100) {
    const text = String(value ?? '').trim();
    if (!text) return '';

    const characters = Array.from(text);
    return characters.length <= maxLength ? text : `${characters.slice(0, maxLength).join('')}...`;
}

/** 正文的字数：按字符计，服务端存的正文已去掉首尾空白。 */
export function wordCount(text) {
    return Array.from(text).length;
}

/** 在 length 个点里均匀取至多 maxCount 个下标，首尾必取，用于图表横轴标签。 */
export function evenIndexes(length, maxCount) {
    const count = Math.min(length, maxCount);
    if (count < 2) return count ? [0] : [];
    return Array.from({ length: count }, (_, index) => Math.round((index * (length - 1)) / (count - 1)));
}

// 币种代码由服务端写成大写三字母
function currencyPrefix(currency) {
    return currency === 'CNY' ? '¥' : `${currency} `;
}

export function formatAmount(value, currency = 'CNY') {
    const amount = finiteNumber(value);
    const sign   = amount < 0 ? '-' : '';
    return `${sign}${currencyPrefix(currency)}${Math.abs(amount).toLocaleString('zh-CN', {
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
    })}`;
}

// 账目金额前的收支方向
const LEDGER_SIGNS = Object.freeze({ income: '+', expense: '-', transfer: '↔ ' });

/**
 * 带收支方向的账目金额，默认按 formatAmount 写（如 -¥12.00）。看板的转账不写方向，
 * 传 transferSign: ''；搜索页写币种代码加两位小数（如 -CNY 12.00），传 plain: true。
 */
export function signedLedgerAmount(item, { transferSign = LEDGER_SIGNS.transfer, plain = false } = {}) {
    const sign   = item.transaction_type === 'transfer' ? transferSign : LEDGER_SIGNS[item.transaction_type];
    const amount = plain ? `${item.currency} ${item.amount.toFixed(2)}` : formatAmount(item.amount, item.currency);
    return `${sign}${amount}`;
}

/** 账目的账户：转账写成转出账户、separator、转入账户。 */
export function ledgerAccountLabel(item, separator = ' → ') {
    return item.transaction_type === 'transfer' ? `${item.account_name}${separator}${item.counter_account_name}` : item.account_name;
}

export function formatMoneyCompact(value, currency = 'CNY') {
    const amount   = finiteNumber(value);
    const sign     = amount < 0 ? '-' : '';
    const absolute = Math.abs(amount);
    if (absolute >= 10000) return `${sign}${currencyPrefix(currency)}${(absolute / 10000).toFixed(1)}万`;
    if (absolute >= 1000) return `${sign}${currencyPrefix(currency)}${(absolute / 1000).toFixed(1)}k`;
    return `${sign}${currencyPrefix(currency)}${absolute.toFixed(0)}`;
}
