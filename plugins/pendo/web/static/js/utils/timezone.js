/**
 * Pendo Web 的用户时区。接口给出的时间戳是用户时区带偏移的 ISO 文本，日期和钟点直接截取；
 * 表单提交的新时间是用户时区的墙钟时间，由服务端按用户时区读。时区名只用来取用户时区的“现在”。
 */

import { api } from '../api.js';
import { isValidDateInput } from './format.js';

const WALL_TIME_PATTERN = /^(\d{4}-\d{2}-\d{2})T(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?$/;

let _nowFormatter = null;  // 按用户时区写出当前日期和钟点

export function setUserTimeZone(timeZone) {
    _nowFormatter = new Intl.DateTimeFormat('en-US', {
        timeZone,
        year: 'numeric',
        month: '2-digit',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
        hourCycle: 'h23',
    });
}

export async function fetchUserTimeZone() {
    const response = await api.get('/settings');
    setUserTimeZone(response.data.timezone);
}

/** 用户时区的当前墙钟时间 YYYY-MM-DDTHH:MM。 */
export function nowInUserTimeZone() {
    const parts = Object.fromEntries(_nowFormatter.formatToParts(new Date()).map(({ type, value }) => [type, value]));
    return `${parts.year}-${parts.month}-${parts.day}T${parts.hour}:${parts.minute}`;
}

export function todayInUserTimeZone() {
    return nowInUserTimeZone().slice(0, 10);
}

/** 时间戳的钟点 HH:MM。 */
export function formatClock(value) {
    return value.slice(11, 16);
}

/** 时间戳写成 YYYY-MM-DD HH:MM。 */
export function formatDateTime(value) {
    return `${value.slice(0, 10)} ${formatClock(value)}`;
}

/** 日期或时间戳写成 M/D。 */
export function formatMonthDay(value) {
    return `${Number(value.slice(5, 7))}/${Number(value.slice(8, 10))}`;
}

/** 表单里的时间只显示到分钟：YYYY-MM-DDTHH:MM，没有值时是空串。 */
export function toFormTime(value) {
    return value ? value.slice(0, 16) : '';
}

/**
 * 表单里的时间换成发给接口的值。没改过（仍是 toFormTime(original) 的样子）时提交这个字段在接口里的原值 original，
 * 保留秒数和偏移；新输入的是用户时区的墙钟时间 YYYY-MM-DDTHH:MM[:SS]，日期和钟点之间写空格也可以。格式不对时返回空串。
 */
export function fromFormTime(text, original) {
    const value = text.trim().replace(' ', 'T');
    if (original && value === toFormTime(original)) return original;
    const match = value.match(WALL_TIME_PATTERN);
    return match && isValidDateInput(match[1]) ? value : '';
}
