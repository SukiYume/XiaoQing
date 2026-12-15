/** Pendo Web 账目洞察面板的原生 SVG 图表。 */

import { evenIndexes, formatAmount, formatMoneyCompact } from '../utils/format.js';
import { categoryColors } from '../utils/palette.js';
import { escapeHtml } from '../utils/ui.js';

const FOCUS_COPY = Object.freeze({
    expense: Object.freeze({ label: '支出', verb: '消费' }),
    income: Object.freeze({ label: '收入', verb: '入账' }),
    transfer: Object.freeze({ label: '转账', verb: '流转' }),
});

const CHART_PALETTE = Object.freeze(categoryColors('red'));

// 洞察接口请求失败时显示的空状态，字段与接口返回一致。
const EMPTY_INSIGHTS = Object.freeze({
    currency: 'CNY',
    summary: {
        focus_transaction_type: 'expense',
        focus_total: 0,
        average_focus_amount: 0,
        bucket_mode: 'day',
        peak_bucket_label: '',
        peak_bucket_total: 0,
        delta_label: '无对比周期',
        delta_vs_previous: null,
        first_occurrence: false,
    },
    expense_timeline: [],
    expense_categories: [],
    expense_candles: [],
});

function formatPercent(value, focusLabel, firstOccurrence) {
    // 首次发生由后端单独标记；比例 1 就是正常的 +100%。
    if (firstOccurrence) return `首次有${focusLabel}`;
    if (value == null) return '无对比';

    const percent = Math.abs(value) * 100;
    return `${value >= 0 ? '+' : '-'}${percent.toFixed(percent >= 10 ? 0 : 1)}%`;
}

function renderMoneyAxis(ticks, left, currency) {
    return ticks.map(({ value, y }) =>
        `<text class="ledger-insight-y-label" x="${left - 8}" y="${(y + 4).toFixed(2)}" text-anchor="end">${escapeHtml(formatMoneyCompact(value, currency))}</text>`
    ).join('');
}

function renderEmptyCard(title, subtitle, body) {
    return `
        <section class="card ledger-insight-card">
            <div class="ledger-insight-card-head">
                <div>
                    <h3>${escapeHtml(title)}</h3>
                    <p>${escapeHtml(subtitle)}</p>
                </div>
            </div>
            <div class="empty ledger-insight-empty">${escapeHtml(body)}</div>
        </section>`;
}

function buildTrendSvg(points, currency) {
    const width       = 500;
    const height      = 200;
    const pad         = { top: 18, right: 18, bottom: 30, left: 48 };
    const maxValue    = Math.max(...points.map((point) => point.total), 1);
    const innerWidth  = width - pad.left - pad.right;
    const innerHeight = height - pad.top - pad.bottom;
    const stepX       = points.length > 1 ? innerWidth / (points.length - 1) : 0;
    const ticks       = [1, 0.66, 0.33, 0].map((ratio) => ({
        value: maxValue * ratio,
        y: pad.top + innerHeight - innerHeight * ratio,
    }));
    const coords = points.map((point, index) => ({
        ...point,
        x: pad.left + stepX * index,
        y: pad.top + innerHeight - (point.total / maxValue) * innerHeight,
    }));

    const linePath = coords
        .map((point, index) => `${index === 0 ? 'M' : 'L'} ${point.x.toFixed(2)} ${point.y.toFixed(2)}`)
        .join(' ');
    const baselineY = (pad.top + innerHeight).toFixed(2);
    const areaPath = `${linePath} L ${(pad.left + innerWidth).toFixed(2)} ${baselineY} L ${pad.left} ${baselineY} Z`;

    const gridLines = ticks
        .map(
            ({ y }) =>
                `<line x1="${pad.left}" y1="${y.toFixed(2)}" x2="${(pad.left + innerWidth).toFixed(2)}" y2="${y.toFixed(2)}" stroke="var(--line)" stroke-dasharray="4 6"/>`,
        )
        .join('');
    const pointsHtml = coords
        .map(
            (point) => `
                <g>
                    <title>${escapeHtml(point.label)} ${escapeHtml(formatAmount(point.total, currency))} · ${point.count} 笔</title>
                    <circle cx="${point.x.toFixed(2)}" cy="${point.y.toFixed(2)}" r="2.7" fill="var(--panel)" stroke="var(--color-ledger)" stroke-width="1.45"/>
                </g>`,
        )
        .join('');

    const labelIndexes = new Set(evenIndexes(coords.length, 5));
    const labels       = coords
        .map((point, index) => {
            if (!labelIndexes.has(index)) return '';
            return `<text x="${point.x.toFixed(2)}" y="${height - 6}" text-anchor="middle">${escapeHtml(point.label)}</text>`;
        })
        .join('');

    return `
        <svg class="ledger-insight-svg ledger-insight-svg-trend" viewBox="0 0 ${width} ${height}" aria-hidden="true">
            <defs>
                <linearGradient id="ledgerTrendArea" x1="0" x2="0" y1="0" y2="1">
                    <stop offset="0%" stop-color="var(--color-ledger)" stop-opacity="0.3"/>
                    <stop offset="100%" stop-color="var(--color-ledger)" stop-opacity="0.02"/>
                </linearGradient>
            </defs>
            ${gridLines}
            ${renderMoneyAxis(ticks, pad.left, currency)}
            <path d="${areaPath}" fill="url(#ledgerTrendArea)"></path>
            <path d="${linePath}" fill="none" stroke="var(--color-ledger)" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"></path>
            ${pointsHtml}
            <g class="ledger-insight-axis-labels">${labels}</g>
        </svg>`;
}

function polarToCartesian(cx, cy, radius, angle) {
    const radians = ((angle - 90) * Math.PI) / 180;
    return {
        x: cx + radius * Math.cos(radians),
        y: cy + radius * Math.sin(radians),
    };
}

function arcPath(cx, cy, outerRadius, innerRadius, startAngle, endAngle) {
    const startOuter = polarToCartesian(cx, cy, outerRadius, endAngle);
    const endOuter   = polarToCartesian(cx, cy, outerRadius, startAngle);
    const startInner = polarToCartesian(cx, cy, innerRadius, endAngle);
    const endInner   = polarToCartesian(cx, cy, innerRadius, startAngle);
    const largeArc   = endAngle - startAngle > 180 ? 1 : 0;

    return [
        `M ${startOuter.x} ${startOuter.y}`,
        `A ${outerRadius} ${outerRadius} 0 ${largeArc} 0 ${endOuter.x} ${endOuter.y}`,
        `L ${endInner.x} ${endInner.y}`,
        `A ${innerRadius} ${innerRadius} 0 ${largeArc} 1 ${startInner.x} ${startInner.y}`,
        'Z',
    ].join(' ');
}

// 起止点重合时单个 SVG 圆弧不可见，完整圆环必须拆成两个半圆。
function fullRingPath(cx, cy, outerRadius, innerRadius) {
    return [
        `M ${cx} ${cy - outerRadius}`,
        `A ${outerRadius} ${outerRadius} 0 1 1 ${cx} ${cy + outerRadius}`,
        `A ${outerRadius} ${outerRadius} 0 1 1 ${cx} ${cy - outerRadius}`,
        `M ${cx} ${cy - innerRadius}`,
        `A ${innerRadius} ${innerRadius} 0 1 0 ${cx} ${cy + innerRadius}`,
        `A ${innerRadius} ${innerRadius} 0 1 0 ${cx} ${cy - innerRadius}`,
        'Z',
    ].join(' ');
}

function buildRingSvg(categories, total, centerLabel, currency) {
    const width          = 220;
    const height         = 220;
    const cx             = 110;
    const cy             = 110;
    const outerRadius    = 84;
    const innerRadius    = 56;
    const topCategories  = categories.slice(0, 5);
    const remainingTotal = categories.slice(5).reduce((sum, item) => sum + item.total, 0);
    const segments       = [...topCategories];
    if (remainingTotal > 0) {
        segments.push({ category: '其他', total: remainingTotal });
    }

    const segmentTotal = segments.reduce((sum, item) => sum + item.total, 0);
    const displayTotal = Math.max(total, segmentTotal);
    let startAngle     = 0;
    const arcs         = segments
        .map((item, index) => {
            const share    = item.total / displayTotal;
            const slice    = share * 360;
            const endAngle = startAngle + slice;
            const path     = slice >= 359.999
                    ? fullRingPath(cx, cy, outerRadius, innerRadius)
                    : arcPath(cx, cy, outerRadius, innerRadius, startAngle, endAngle);
            startAngle = endAngle;
            return `
                <path d="${path}" fill="${CHART_PALETTE[index % CHART_PALETTE.length]}" fill-rule="evenodd" stroke="var(--panel)" stroke-width="1.5">
                    <title>${escapeHtml(item.category)} ${escapeHtml(formatAmount(item.total, currency))} · ${(share * 100).toFixed(1)}%</title>
                </path>`;
        })
        .join('');

    const legend = segments
        .map(
            (item, index) => `
                <div class="ledger-insight-legend-item">
                    <span class="ledger-insight-legend-dot" style="background:${CHART_PALETTE[index % CHART_PALETTE.length]};"></span>
                    <span class="ledger-insight-legend-name">${escapeHtml(item.category)}</span>
                    <span class="ledger-insight-legend-value">${escapeHtml(formatMoneyCompact(item.total, currency))}</span>
                </div>`,
        )
        .join('');

    return `
        <div class="ledger-insight-ring-wrap">
            <svg class="ledger-insight-svg ledger-insight-svg-ring" viewBox="0 0 ${width} ${height}" aria-hidden="true">
                <circle cx="${cx}" cy="${cy}" r="${outerRadius}" fill="var(--sunken)"></circle>
                ${arcs}
                <circle cx="${cx}" cy="${cy}" r="${innerRadius - 1}" fill="var(--panel)"></circle>
                <text x="${cx}" y="${cy - 4}" text-anchor="middle" class="readout ledger-ring-center-value">${escapeHtml(formatMoneyCompact(displayTotal, currency))}</text>
                <text x="${cx}" y="${cy + 20}" text-anchor="middle" class="ledger-ring-center-label">${escapeHtml(centerLabel)}</text>
            </svg>
            <div class="ledger-insight-legend">${legend}</div>
        </div>`;
}

function buildHotspots(categories, total, currency) {
    const denominator = Math.max(total, ...categories.map((item) => item.total));
    return `
        <div class="ledger-hotspot-list">
            ${categories
                .slice(0, 5)
                .map((item, index) => {
                    const share    = (item.total / denominator) * 100;
                    const barWidth = Math.max(share, 8);
                    return `
                        <div class="card ledger-hotspot-row">
                            <div class="ledger-hotspot-row-head">
                                <span class="ledger-hotspot-rank">${String(index + 1).padStart(2, '0')}</span>
                                <span class="ledger-hotspot-name">${escapeHtml(item.category)}</span>
                                <span class="ledger-hotspot-amount">${escapeHtml(formatAmount(item.total, currency))}</span>
                            </div>
                            <div class="ledger-hotspot-track">
                                <div class="ledger-hotspot-fill" style="width:${barWidth.toFixed(2)}%;"></div>
                            </div>
                            <div class="ledger-hotspot-meta">${share.toFixed(1)}% · ${item.count} 笔</div>
                        </div>`;
                })
                .join('')}
        </div>`;
}

function buildCandleSvg(candles, timeline, currency) {
    const width       = 500;
    const height      = 200;
    const pad         = { top: 18, right: 18, bottom: 28, left: 48 };
    const innerWidth  = width - pad.left - pad.right;
    const innerHeight = height - pad.top - pad.bottom;
    const maxValue    = Math.max(...candles.map((item) => item.high), 1);
    const minValue    = Math.min(...candles.map((item) => item.low), 0);
    const spread      = Math.max(maxValue - minValue, 1);

    // 横轴包含零支出的日期，蜡烛按键落在对应位置。
    const domainIndex     = new Map(timeline.map((point, index) => [point.key, index]));
    const domainStep      = timeline.length > 1 ? innerWidth / (timeline.length - 1) : innerWidth;
    const xForDomainIndex = (index) =>
        timeline.length <= 1 ? pad.left + innerWidth / 2 : pad.left + domainStep * index;
    const candleWidth = Math.max(4, Math.min(12, domainStep * 0.34));
    const ticks       = [1, 0.66, 0.33, 0].map((ratio) => ({
        value: minValue + spread * ratio,
        y: pad.top + innerHeight - innerHeight * ratio,
    }));

    const grid = ticks
        .map(
            ({ y }) =>
                `<line x1="${pad.left}" y1="${y.toFixed(2)}" x2="${(pad.left + innerWidth).toFixed(2)}" y2="${y.toFixed(2)}" stroke="var(--line)"/>`,
        )
        .join('');
    const candlesHtml = candles
        .map((item) => {
            const x = xForDomainIndex(domainIndex.get(item.key));
            const highY = pad.top + innerHeight - ((item.high - minValue) / spread) * innerHeight;
            const lowY = pad.top + innerHeight - ((item.low - minValue) / spread) * innerHeight;
            const openY = pad.top + innerHeight - ((item.open - minValue) / spread) * innerHeight;
            const closeY = pad.top + innerHeight - ((item.close - minValue) / spread) * innerHeight;
            const bodyTop = Math.min(openY, closeY);
            const bodyHeight = Math.max(Math.abs(closeY - openY), 5);
            const isUp = item.close >= item.open;
            const fill = isUp ? 'var(--amber)' : 'var(--red)';
            return `
                <g>
                    <title>${escapeHtml(item.label)} 高:${escapeHtml(formatAmount(item.high, currency))} 低:${escapeHtml(formatAmount(item.low, currency))} 开:${escapeHtml(formatAmount(item.open, currency))} 收:${escapeHtml(formatAmount(item.close, currency))}</title>
                    <line x1="${x.toFixed(2)}" y1="${highY.toFixed(2)}" x2="${x.toFixed(2)}" y2="${lowY.toFixed(2)}" stroke="${fill}" stroke-width="1.4"></line>
                    <rect x="${(x - candleWidth / 2).toFixed(2)}" y="${bodyTop.toFixed(2)}" width="${candleWidth.toFixed(2)}" height="${bodyHeight.toFixed(2)}" fill="${fill}"></rect>
                </g>`;
        })
        .join('');

    const labelIndexes = new Set(evenIndexes(timeline.length, 5));
    const labels       = timeline
        .map((point, index) => {
            if (!labelIndexes.has(index)) return '';
            const x = xForDomainIndex(index);
            return `<text x="${x.toFixed(2)}" y="${height - 6}" text-anchor="middle">${escapeHtml(point.label)}</text>`;
        })
        .join('');

    return `
        <svg class="ledger-insight-svg ledger-insight-svg-kline" viewBox="0 0 ${width} ${height}" aria-hidden="true">
            ${grid}
            ${renderMoneyAxis(ticks, pad.left, currency)}
            ${candlesHtml}
            <g class="ledger-insight-axis-labels">${labels}</g>
        </svg>`;
}

export function renderLedgerInsightsPanel(data) {
    const {
        currency,
        summary,
        expense_timeline  : timeline,
        expense_categories: allCategories,
        expense_candles   : candles,
    } = data ?? EMPTY_INSIGHTS;
    const { focus_transaction_type: focusTransactionType, first_occurrence: firstOccurrence } = summary;
    const { label: focusLabel, verb: focusVerb } = FOCUS_COPY[focusTransactionType];
    const bucketLabel = summary.bucket_mode === 'month' ? '按月' : '按日';

    const categories = allCategories
        .filter((item) => item.total > 0)
        .map((item) => ({ ...item, category: item.category || '未分类' }));
    const focusTotal = summary.focus_total;
    const peakLabel  = summary.peak_bucket_label || '暂无峰值';
    const deltaValue = summary.delta_vs_previous;
    const deltaText  = formatPercent(deltaValue, focusLabel, firstOccurrence);
    const deltaLabel = summary.delta_label;
    const deltaClass = firstOccurrence ? 'is-up' : deltaValue == null ? '' : deltaValue >= 0 ? 'is-up' : 'is-down';

    const trendCard = timeline.some((point) => point.total > 0)
        ? `
            <section class="card ledger-insight-card">
                <div class="ledger-insight-card-head">
                    <div>
                        <h3>${focusLabel}脉搏</h3>
                        <p>当前筛选范围内的${focusVerb}节奏</p>
                    </div>
                    <span class="ledger-insight-badge">${bucketLabel}</span>
                </div>
                <div class="ledger-pulse-metrics">
                    <div class="card ledger-pulse-metric">
                        <span class="ledger-pulse-label">总${focusLabel}</span>
                        <strong class="readout">${escapeHtml(formatAmount(focusTotal, currency))}</strong>
                    </div>
                    <div class="card ledger-pulse-metric">
                        <span class="ledger-pulse-label">单笔均值</span>
                        <strong class="readout">${escapeHtml(formatAmount(summary.average_focus_amount, currency))}</strong>
                    </div>
                    <div class="card ledger-pulse-metric">
                        <span class="ledger-pulse-label">峰值时段</span>
                        <strong class="readout">${escapeHtml(peakLabel)}</strong>
                        <small>${escapeHtml(formatMoneyCompact(summary.peak_bucket_total, currency))}</small>
                    </div>
                    <div class="card ledger-pulse-metric">
                        <span class="ledger-pulse-label">${escapeHtml(deltaLabel)}</span>
                        <strong class="readout ${deltaClass}">${deltaText}</strong>
                    </div>
                </div>
                ${buildTrendSvg(timeline, currency)}
            </section>`
        : renderEmptyCard(
              `${focusLabel}脉搏`,
              `当前筛选结果里暂无${focusLabel}变化`,
              `调整筛选条件后，这里会显示${focusLabel}随时间的变化。`,
          );

    const ringCard = categories.length
        ? `
            <section class="card ledger-insight-card">
                <div class="ledger-insight-card-head">
                    <div>
                        <h3>分类构成</h3>
                        <p>${focusLabel}主要落在哪些类别</p>
                    </div>
                </div>
                ${buildRingSvg(categories, focusTotal, `${focusLabel}总额`, currency)}
            </section>`
        : renderEmptyCard(
              '分类构成',
              `当前筛选结果里暂无${focusLabel}分类`,
              `有${focusLabel}数据后，这里会显示分类占比。`,
          );

    const hotspotCard = categories.length
        ? `
            <section class="card ledger-insight-card">
                <div class="ledger-insight-card-head">
                    <div>
                        <h3>${focusLabel}热点</h3>
                        <p>本期${focusLabel}最高的类别排行</p>
                    </div>
                </div>
                ${buildHotspots(categories, focusTotal, currency)}
            </section>`
        : renderEmptyCard(
              `${focusLabel}热点`,
              '当前筛选结果里暂无排行',
              `当有${focusLabel}数据时，这里会显示热点排行。`,
          );

    const klineCard = candles.length
        ? `
            <section class="card ledger-insight-card">
                <div class="ledger-insight-card-head">
                    <div>
                        <h3>${focusLabel} K 线</h3>
                        <p>每个时段单笔${focusLabel}的开高低收</p>
                    </div>
                </div>
                ${buildCandleSvg(candles, timeline, currency)}
            </section>`
        : renderEmptyCard(
              `${focusLabel} K 线`,
              `当前筛选结果里暂无足够的${focusLabel}波动`,
              `出现单笔${focusLabel}后，这里会显示类 K 线波动。`,
          );

    return `
        <section class="ledger-insights-panel">
            <div class="ledger-insights-main">
                ${trendCard}
                ${klineCard}
            </div>
            <div class="ledger-insights-side">
                ${ringCard}
                ${hotspotCard}
            </div>
        </section>`;
}
