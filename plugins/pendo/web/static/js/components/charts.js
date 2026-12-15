/** 图表的基础画法：时间走势、柱状、排行条、热力格、全年日历和分段条。
 *
 * 坐标轴和数值用 HTML 文字，线条用拉伸的 SVG（线宽不随缩放变化），卡片多宽字都一样大。
 * 颜色只标记系列，文字一律用文字色；两个以上系列配图例。带 data-tip 的元素悬停或聚焦时显示提示。
 */

import { evenIndexes } from '../utils/format.js';
import { escapeHtml } from '../utils/ui.js';


/* 悬停提示：全页一个浮层，跟着指针或焦点走。 */

const tip = document.createElement('div');
tip.className = 'chart-tip';
tip.setAttribute('role', 'tooltip');
tip.hidden = true;
document.body.append(tip);

function placeTip(x, y) {
    const margin = 12;
    const width  = tip.offsetWidth;
    const height = tip.offsetHeight;
    tip.style.left = `${Math.min(x + margin, innerWidth - width - margin)}px`;
    tip.style.top  = `${y - height - margin < 0 ? y + margin : y - height - margin}px`;
}

function showTip(target, x, y) {
    tip.textContent = target.dataset.tip;
    tip.hidden = false;
    placeTip(x, y);
}

document.addEventListener('pointerover', (event) => {
    const target = event.target.closest?.('[data-tip]');
    if (target) showTip(target, event.clientX, event.clientY);
});
document.addEventListener('pointermove', (event) => {
    if (!tip.hidden) placeTip(event.clientX, event.clientY);
});
document.addEventListener('pointerout', (event) => {
    if (event.target.closest?.('[data-tip]')) tip.hidden = true;
});
document.addEventListener('focusin', (event) => {
    const target = event.target.closest?.('[data-tip]');
    if (!target) return;
    const rect = target.getBoundingClientRect();
    showTip(target, rect.left + rect.width / 2, rect.top);
});
document.addEventListener('focusout', () => {
    tip.hidden = true;
});

/* 公用小件 */

function legend(series) {
    if (series.length < 2) return '';
    return `<div class="chart-legend">${series
        .map(({ name, color, marker }) => `<span><i class="${marker ? 'is-marker' : ''}" style="--series:${color}"></i>${escapeHtml(name)}</span>`)
        .join('')}</div>`;
}

function percent(value, max) {
    return max ? (value / max) * 100 : 0;
}

// 纵轴上限取 1、2、5 乘 10 的整数次幂里不小于最大值的那个，中间一档是它的一半；两档文字相同时只留一档。
function axisTicks(max, format) {
    const scale = 10 ** Math.floor(Math.log10(max));
    const top   = [1, 2, 5, 10].map((step) => step * scale).find((value) => value >= max);
    const ticks = [top, top / 2, 0];
    return ticks.filter((tick, index) => ticks.findIndex((other) => format(other) === format(tick)) === index);
}

/** 时间走势：一到三条折线，第一条下面铺浅色面积；``null`` 表示那一段没有数据，线在那里断开。 */
export function trendChart({ labels, series, format, label }) {
    const values = series.flatMap((row) => row.values).filter((value) => value !== null);
    const ticks  = axisTicks(Math.max(...values, 1), format);
    const max    = ticks[0];
    const last   = Math.max(labels.length - 1, 1);
    const x      = (index) => (labels.length > 1 ? (index / last) * 100 : 50);
    const y      = (value) => 100 - percent(value, max);

    // 第一条线下面铺面积，只在它没有断开时铺；断开后只剩一个点的那段画成方块
    const runs = series.map(({ values: points }) => {
        const parts = [[]];
        points.forEach((value, index) => (value === null ? parts.push([]) : parts.at(-1).push(index)));
        return parts.filter((part) => part.length);
    });
    const lines = series
        .map(({ color, values: points }, order) => {
            const path = (part) => part.map((index) => `${x(index).toFixed(2)},${y(points[index]).toFixed(2)}`).join(' ');
            const area = order === 0 && !points.includes(null) && points.length > 1
                ? `<polygon class="chart-area" style="--series:${color}" points="${x(0)},100 ${path(runs[0][0])} ${x(points.length - 1)},100"></polygon>`
                : '';
            return area + runs[order].filter((part) => part.length > 1).map((part) => `<polyline class="chart-line" style="--series:${color}" points="${path(part)}"></polyline>`).join('');
        })
        .join('');
    // 点不多时给有数的点画方块，零值留在线上不另画
    const dotted = (value, index, order) => value !== null && (labels.length <= 31 ? value : runs[order].some((part) => part.length === 1 && part[0] === index));
    const dots   = series
        .flatMap(({ color, values: points }, order) => points.map((value, index) => (dotted(value, index, order) ? `<span class="chart-dot" style="--series:${color};left:${x(index)}%;top:${y(value)}%"></span>` : '')))
        .join('');
    const hits = labels
        .map((text, index) => {
            const rows  = series.map(({ name, values: points }) => `${name}：${points[index] === null ? '—' : format(points[index])}`);
            const width = 100 / labels.length;
            return `<span class="chart-hit" style="left:${(x(index) - width / 2).toFixed(2)}%;width:${width.toFixed(2)}%" data-tip="${escapeHtml([text, ...rows].join('\n'))}"></span>`;
        })
        .join('');

    return `
        <figure class="chart chart-trend" role="img" aria-label="${escapeHtml(label)}">
            ${legend(series)}
            <div class="chart-body">
                <div class="chart-y" aria-hidden="true">${ticks.map((tick) => `<span style="top:${y(tick)}%">${escapeHtml(format(tick))}</span>`).join('')}</div>
                <div class="chart-plot">
                    <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true" focusable="false">
                        ${ticks.map((tick) => `<line class="chart-grid" x1="0" x2="100" y1="${y(tick)}" y2="${y(tick)}"></line>`).join('')}
                        ${lines}
                    </svg>
                    ${dots}${hits}
                </div>
                <span></span>
                <div class="chart-x" aria-hidden="true">${evenIndexes(labels.length, labels[0]?.length > 5 ? 4 : 6).map((index) => `<span style="left:${x(index)}%">${escapeHtml(labels[index])}</span>`).join('')}</div>
            </div>
        </figure>`;
}

/** 柱状：每个类目一组柱子，多个系列并排；``marker`` 在最后一个系列的柱子上画一道短横（例如去年同月）。 */
export function columnChart({ labels, series, marker, format, label }) {
    const max = Math.max(...series.flatMap((row) => row.values), ...(marker?.values ?? []), 1);
    const top = series.length === 1 ? series[0].values.indexOf(Math.max(...series[0].values)) : -1;
    return `
        <figure class="chart chart-columns" role="img" aria-label="${escapeHtml(label)}">
            ${legend(marker ? [...series, { ...marker, marker: true }] : series)}
            <div class="chart-bars" style="--groups:${labels.length}">
                ${labels
                    .map((text, index) => {
                        const tipLines = [text, ...series.map(({ name, values }) => `${name}：${format(values[index])}`)];
                        if (marker) tipLines.push(`${marker.name}：${format(marker.values[index])}`);
                        return `
                    <div class="chart-group" tabindex="0" data-tip="${escapeHtml(tipLines.join('\n'))}">
                        <div class="chart-stage">
                            ${index === top && series[0].values[index] ? `<b class="chart-peak" style="bottom:${percent(series[0].values[index], max)}%">${escapeHtml(format(series[0].values[index]))}</b>` : ''}
                            ${series.map(({ color, values }) => `<i class="chart-bar" style="--series:${color};height:${percent(values[index], max)}%"></i>`).join('')}
                            ${marker && marker.values[index] ? `<i class="chart-marker" style="--series:${marker.color};bottom:${percent(marker.values[index], max)}%"></i>` : ''}
                        </div>
                        <span class="chart-label">${escapeHtml(text)}</span>
                    </div>`;
                    })
                    .join('')}
            </div>
        </figure>`;
}

/** 排行条：一行一个名字，条长按最大值，右侧写数值和占比。 */
export function rankList({ rows, color, format, label }) {
    const max   = Math.max(...rows.map((row) => row.value), 1);
    const total = rows.reduce((sum, row) => sum + row.value, 0);
    return `
        <ol class="chart-rank" aria-label="${escapeHtml(label)}" style="--series:${color}">
            ${rows
                .map(({ name, value }) => `
                <li>
                    <span class="chart-rank-name">${escapeHtml(name)}</span>
                    <span class="chart-rank-value">${escapeHtml(format(value))}<small>${Math.round(percent(value, total))}%</small></span>
                    <span class="chart-track"><i style="width:${percent(value, max)}%"></i></span>
                </li>`)
                .join('')}
        </ol>`;
}

/** 热力格：行和列交叉处的数量，颜色由浅到深。 */
export function heatGrid({ rows, columns, values, color, format, label }) {
    const max = Math.max(...values.flat(), 1);
    return `
        <figure class="chart chart-heat" role="img" aria-label="${escapeHtml(label)}" style="--series:${color};--columns:${columns.length}">
            <span></span>${columns.map((column) => `<span class="chart-heat-col">${escapeHtml(column)}</span>`).join('')}
            ${rows
                .map((row, rowIndex) => `<span class="chart-heat-row">${escapeHtml(row)}</span>${values[rowIndex]
                    .map((value, columnIndex) => `<i style="--level:${Math.round(percent(value, max))}%" data-tip="${escapeHtml(`${row} ${columns[columnIndex]}：${format(value)}`)}"></i>`)
                    .join('')}`)
                .join('')}
        </figure>`;
}

/** 全年日历：一列一周，一格一天，颜色按当天条目数分五档；提示里列出各模块的条数。 */
export function yearCalendar({ year, kinds, days, color, label }) {
    const totals = days.map(([, ...counts]) => counts.reduce((sum, count) => sum + count, 0));
    const sorted = totals.filter(Boolean).sort((a, b) => a - b);
    const cut    = [0.25, 0.5, 0.75].map((ratio) => sorted[Math.floor(ratio * (sorted.length - 1))] ?? 0);
    const level  = (total) => (total === 0 ? 0 : 1 + cut.filter((bound) => total > bound).length);
    const offset = (new Date(year, 0, 1).getDay() + 6) % 7;
    const months = Array.from({ length: 12 }, (_, month) => {
        const day = Math.round((new Date(year, month, 1) - new Date(year, 0, 1)) / 86400000);
        return `<span style="grid-column:${Math.floor((day + offset) / 7) + 2}">${month + 1}月</span>`;
    });
    return `
        <figure class="chart chart-year" role="img" aria-label="${escapeHtml(label)}" style="--series:${color}">
            <div class="chart-year-grid">
                ${months.join('')}
                ${['一', '三', '五'].map((name, index) => `<span class="chart-year-weekday" style="grid-row:${index * 2 + 3}">${name}</span>`).join('')}
                ${days
                    .map(([date, ...counts], index) => {
                        const detail = kinds.map((kind, kindIndex) => (counts[kindIndex] ? `${kind} ${counts[kindIndex]}` : '')).filter(Boolean).join('，');
                        const place  = index + offset;
                        return `<i class="level-${level(totals[index])}" style="grid-column:${Math.floor(place / 7) + 2};grid-row:${(place % 7) + 2}" data-tip="${escapeHtml(`${date}\n${detail || '没有记录'}`)}"></i>`;
                    })
                    .join('')}
            </div>
            <div class="chart-year-scale" aria-hidden="true">少${[0, 1, 2, 3, 4].map((step) => `<i class="level-${step}"></i>`).join('')}多</div>
        </figure>`;
}

/** 分段条：几部分占总数的比例，各段之间留 2px 缝，下面是带数值的图例。 */
export function stackBar({ parts, format, label }) {
    const total = parts.reduce((sum, part) => sum + part.value, 0);
    return `
        <figure class="chart chart-stack" role="img" aria-label="${escapeHtml(label)}">
            <div class="chart-stack-bar">${parts
                .filter((part) => part.value)
                .map(({ name, value, color }) => `<i style="--series:${color};flex-grow:${value}" data-tip="${escapeHtml(`${name}：${format(value)}，${Math.round(percent(value, total))}%`)}"></i>`)
                .join('')}</div>
            <div class="chart-stack-legend">${parts
                .map(({ name, value, color }) => `<span><i style="--series:${color}"></i>${escapeHtml(name)}<b>${escapeHtml(format(value))}</b></span>`)
                .join('')}</div>
        </figure>`;
}
