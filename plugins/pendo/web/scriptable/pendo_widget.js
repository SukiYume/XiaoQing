// Variables used by Scriptable.
// These must be at the very top of the file. Do not edit.
// icon-color: deep-purple; icon-glyph: magic;

// 使用前填写 Pendo Web 地址和 `/pendo web widget-token` 返回的只读令牌。
const BASE_URL               = normalizeBaseUrl('https://example.com/pendo');
const TOKEN                  = 'PASTE_WIDGET_TOKEN_HERE';
const DEFAULT_MEDIUM_SECTION = 'auto';
const SHOW_DECORATIONS       = true; // 光晕与弧线；设为 false 可单独关闭装饰图层。
// 订阅 .ics 时保持 false。手动写入日历时设为 true，并指定可写日历的名称。
const SYNC_CALENDAR_ENABLED = false;
const SYNC_CALENDAR_NAME    = 'Pendo';
// 设为 true 后在 Scriptable App 内直接运行即可清理旧版同步事件，用完改回 false。
const RUN_CLEAN_CALENDAR                  = false;
const SYNC_MARKER                         = '[由 Pendo Widget 同步]';
const CALENDAR_SYNC_INITIAL_LOOKBACK_DAYS = 30;
const CALENDAR_SYNC_LOOKAHEAD_DAYS        = 30;
const CALENDAR_SYNC_MAX_RANGE_DAYS        = 3660;
const CALENDAR_CLEANUP_MAX_YEARS          = 100;
const calendarSyncCursorKey               = (calendarName) => `pendo.calendar-last-success:${BASE_URL}:${calendarName}`;
const CALENDAR_SYNC_CURSOR_KEY            = calendarSyncCursorKey(SYNC_CALENDAR_NAME);
const CALENDAR_EVENT_ID_PREFIX            = 'Pendo-ID: ';
const PANEL_SECTIONS                      = new Set(['tasks', 'ledger', 'notes']);
const widgetToken                         = TOKEN.trim();

// ---------- 主题（日夜自动切换） ----------
const dyn = (light, dark) => Color.dynamic(new Color(light), new Color(dark));
let COLORS;
function widgetColors() {
    return {
        text: dyn('#17171B', '#F5F7FA'),
        subtext: dyn('#55606E', '#A7AFBF'),
        line: dyn('#D1D6E0', '#343844'),
        accent: new Color('#FF6A5C'),
        good: new Color('#44D17A'),
        accentBg: Color.dynamic(new Color('#FF6A5C', 0.15), new Color('#FF6A5C', 0.2)),
    };
}

// ---------- 动态背景（原生 LinearGradient 支持自动日夜切换） ----------
// 原生渐变支持动态颜色，避免静态画布无法跟随系统主题切换。
function getDynamicGradient() {
    const gradient = new LinearGradient();
    gradient.locations = [0, 0.35, 0.65, 1];
    gradient.colors = [
        // 四个关键色共同维持浅色与深色主题的层次。
        Color.dynamic(new Color('#FDF6F0'), new Color('#0F0F14')),
        Color.dynamic(new Color('#F7EEF5'), new Color('#161228')),
        Color.dynamic(new Color('#EDE8F5'), new Color('#13111D')),
        Color.dynamic(new Color('#F5F7FA'), new Color('#17171B')),
    ];
    return gradient;
}

// ---------- 装饰背景层（透明静态层，叠加在原生渐变之上） ----------
function drawTransparentDecorations(fam) {
    // 按组件一半的宽高绘制透明图，三个尺寸共用同一套相对坐标。
    const w    = fam === 'small' ? 170 : 360;
    const h    = fam === 'large' ? 380 : 170;
    const base = Math.min(w, h);
    const ctx  = new DrawContext();
    ctx.size = new Size(w, h);
    ctx.opaque = false; // 关键：透明镂空背景
    ctx.respectScreenScale = false;

    // 低透明度装饰在两种主题下都不会盖住正文。
    const orbs = [
        // 右上角光晕
        {
            x: w * 0.85,
            y: h * 0.05,
            r: base * 0.38,
            color: '#FF6A5C',
            alpha: 0.06,
        },
        // 左下角光晕
        {
            x: w * 0.05,
            y: h * 0.85,
            r: base * 0.32,
            color: '#7B68EE',
            alpha: 0.06,
        },
        // 中偏右光晕
        {
            x: w * 0.55,
            y: h * 0.5,
            r: base * 0.2,
            color: '#44D17A',
            alpha: 0.045,
        },
    ];
    for (const o of orbs) {
        ctx.setFillColor(new Color(o.color, o.alpha));
        ctx.fillEllipse(new Rect(o.x - o.r, o.y - o.r, o.r * 2, o.r * 2));
    }

    // 右下角装饰弧线
    ctx.setStrokeColor(new Color('#FF6A5C', 0.08));
    ctx.setLineWidth(0.75);
    const acx = w * 0.92,
        acy = h * 0.92;
    for (let a = 0; a < 3; a++) {
        const ar = base * (0.18 + a * 0.07);
        ctx.strokeEllipse(new Rect(acx - ar, acy - ar, ar * 2, ar * 2));
    }

    return ctx.getImage();
}

// 在 Scriptable App 内直接运行：默认预览，启用日历写入后改为同步日历。
const runsInEditor = config.runsInApp && !config.runsInWidget && !config.runsWithSiri &&
    !config.runsInActionExtension && !config.runsInNotification && !config.runsFromHomeScreen;
const appAction = config.runsInWidget ? null : args.queryParameters?.action;
const previewRequested = appAction === 'preview';
const cleanupRequested = appAction === 'clean-calendar' || (runsInEditor && RUN_CLEAN_CALENDAR && !appAction);
const syncEnabled = SYNC_CALENDAR_ENABLED && Boolean(SYNC_CALENDAR_NAME);
const calendarOnly = appAction === 'sync-calendar' || (runsInEditor && syncEnabled && !appAction);
const nativeFamily = config.widgetFamily || (runsInEditor || previewRequested ? 'large' : 'medium');
const family = ['extraLarge', 'extraLargePortrait'].includes(nativeFamily) ? 'large' : nativeFamily;
const isAccessory = family.startsWith('accessory');
// 字体与间距集中管理，保持 small / medium / large 三种尺寸同步。
const TYPE_SCALE = {
    item: 12,
    agendaLead: 10,
    sectionTitle: 16,
    panelSummary: 10,
};
const FONTS = {
    body: (size) => Font.mediumSystemFont(size),
    bodyMono: (size) => Font.mediumMonospacedSystemFont(size),
    section: (size) => Font.semiboldSystemFont(size),
};
const SECTION_ICONS = {
    events: 'calendar',
    tasks: 'checkmark.circle',
    ledger: 'creditcard',
    notes: 'doc.plaintext',
};
// 布局参数：像素值基于 iPhone 14 系列尺寸估算。
// leadWidth = 日程时间列宽度。markerWidth = 面板标记列宽度。countGap = 今天与明天计数之间的间距。
const LAYOUTS = {
    small: {
        padding: [11, 12, 11, 12],
        headerBodyGap: 10,
        header: {
            dateSize: 18,
            weekdaySize: 12,
            countSize: 8,
            countGap: 4,
            gap: 4,
        },
        agenda: {
            size: TYPE_SCALE.item,
            leadSize: TYPE_SCALE.agendaLead,
            leadWidth: 66,
            gap: 0,
            titleLimit: 7,
            rowGap: 3,
        },
    },
    medium: {
        padding: [14, 14, 14, 14],
        topSpacing: 8,
        headerBodyGap: 10,
        leftColWidth: 164,
        rightColWidth: 128,
        header: {
            dateSize: 19,
            weekdaySize: 13,
            countSize: 9,
            countGap: 8,
            gap: 10,
            titleSize: TYPE_SCALE.sectionTitle,
            summarySize: TYPE_SCALE.panelSummary,
            rightTitleOffset: 4,
        },
        agenda: {
            size: TYPE_SCALE.item,
            leadSize: TYPE_SCALE.agendaLead,
            leadWidth: 64,
            gap: 2,
            titleLimit: 12,
            rowGap: 6,
        },
        panel: {
            size: TYPE_SCALE.item,
            titleLimit: 8,
            rowGap: 6,
            markerWidth: 14,
            markerGap: 4,
        },
    },
    large: {
        padding: [16, 20, 16, 12],
        dividerGap: 6,
        rowSpacing: 8,
        quadWidth: 160,
        headerBodyGap: 12,
        header: {
            dateSize: 22,
            weekdaySize: 14,
            countSize: 10,
            countGap: 8,
            gap: 14,
            titleSize: TYPE_SCALE.sectionTitle,
            titleBottomGap: 7,
        },
        agenda: {
            size: TYPE_SCALE.item,
            leadSize: TYPE_SCALE.agendaLead,
            leadWidth: 64,
            gap: 2,
            titleLimit: 12,
            rowGap: 6,
        },
        panel: {
            size: TYPE_SCALE.item,
            titleLimit: 7,
            rowGap: 6,
            markerWidth: 14,
            markerGap: 4,
        },
        rightQuadWidth: 144,
        ledger: { titleLimit: 8 },
        notes: { titleLimit: 10 },
    },
};

// ---------- 通用辅助 ----------
function errorMessage(error) {
    return String(error?.message || error || '未知错误');
}

// 去掉地址里的页面片段、查询串、接口路径和末尾斜杠。
function normalizeBaseUrl(value) {
    return value
        .trim()
        .split('#')[0]
        .split('?')[0]
        .replace(/\/api\/widget\/summary\/?$/i, '')
        .replace(/\/api\/?$/i, '')
        .replace(/\/+$/, '');
}

function appUrl(path) {
    return `${BASE_URL}/${path}`;
}

function truncate(text, limit) {
    const chars = Array.from(text);
    return chars.length <= limit ? text : `${chars.slice(0, limit - 1).join('')}…`;
}

function addText(stack, text, { size, font = Font.systemFont(size), color = COLORS.text, lineLimit = 1, minimumScaleFactor }) {
    const node = stack.addText(text);
    node.font = font;
    node.textColor = color;
    node.lineLimit = lineLimit;
    if (minimumScaleFactor != null) node.minimumScaleFactor = minimumScaleFactor;
}

function renderSectionTitle(stack, title, { size, icon }) {
    const row = stack.addStack();
    row.layoutHorizontally();
    row.centerAlignContent();
    const img = row.addImage(SFSymbol.named(icon).image);
    img.imageSize = new Size(size, size);
    img.tintColor = COLORS.subtext;
    row.addSpacer(5);
    addText(row, title, {
        size,
        font: FONTS.section(size),
    });
}

function addSizedTextColumn(parent, text, width, opts) {
    const column = parent.addStack();
    column.layoutHorizontally();
    column.size = new Size(width, 0);
    addText(column, text, opts);
    column.addSpacer();
}

function getMetaParts(value) {
    return value
        .split('·')
        .map((part) => part.trim())
        .filter(Boolean);
}

function firstMetaPart(value) {
    return getMetaParts(value)[0] || '';
}

// 日程前导列：今天、明天或 月/日，后接开始时刻。
function agendaLeadLabel(item, data) {
    const todayKey    = data.generated_at.slice(0, 10);
    const tomorrowKey = localDateKey(addLocalDays(parseDateKey(todayKey), 1));
    const [, month, day] = item.day.split('-').map(Number);
    let dayText          = `${month}/${day}`;
    if (item.day === todayKey) dayText = '今天';
    else if (item.day === tomorrowKey) dayText = '明天';
    const timeText = firstMetaPart(item.meta);
    return timeText ? `${dayText} ${timeText}` : dayText;
}

// ---------- 数据请求 ----------
function resolveWidgetSection() {
    if (family === 'large') return 'all';
    if (family !== 'medium') return 'auto';
    const section = (args.widgetParameter || DEFAULT_MEDIUM_SECTION).trim().toLowerCase();
    return section === 'auto' || PANEL_SECTIONS.has(section) ? section : DEFAULT_MEDIUM_SECTION;
}

async function fetchWidgetApi(url) {
    const request = new Request(url);
    request.headers = { Authorization: `Bearer ${widgetToken}` };
    request.timeoutInterval = 20;
    const raw    = await request.loadString();
    const status = request.response.statusCode;
    if (status === 401) {
        throw new Error('Widget Token 已失效或被吊销；请更新脚本顶部的 TOKEN');
    }
    let result;
    try {
        result = JSON.parse(raw);
    } catch {
        throw new Error(`HTTP ${status}: 接口未返回 JSON。请检查 BASE_URL 只填 Pendo Web 根地址，不要带 #/dashboard。`);
    }
    if (result?.ok !== true || status < 200 || status >= 300) {
        throw new Error(result?.message || result?.detail || `HTTP ${status}: Widget 请求失败`);
    }
    return result.data;
}

// ---------- 渲染组件 ----------
function renderDateHeader(stack, data, { dateSize, weekdaySize }) {
    const line = stack.addStack();
    line.layoutHorizontally();
    line.centerAlignContent();

    const pill = line.addStack();
    pill.backgroundColor = COLORS.accentBg;
    pill.cornerRadius = 6;
    pill.setPadding(3, 5, 3, 5);
    pill.layoutHorizontally();
    pill.centerAlignContent();
    pill.spacing = 4;

    addText(pill, data.agenda.date.weekday, {
        size: weekdaySize,
        color: COLORS.accent,
        font: FONTS.section(weekdaySize),
        minimumScaleFactor: 1,
    });
    addText(pill, String(data.agenda.date.day), {
        size: dateSize,
        color: COLORS.accent,
        font: FONTS.section(dateSize),
        minimumScaleFactor: 1,
    });
}

function renderCountsInline(stack, data, { countSize, countGap }) {
    addText(stack, '今天', { size: countSize, color: COLORS.subtext });
    stack.addSpacer(2);
    addText(stack, `${data.agenda.today_count}`, {
        size: countSize + 2,
        color: COLORS.accent,
        font: FONTS.section(countSize + 2),
    });
    stack.addSpacer(countGap);
    addText(stack, '明天', { size: countSize, color: COLORS.subtext });
    stack.addSpacer(2);
    addText(stack, `${data.agenda.tomorrow_count}`, {
        size: countSize + 2,
        color: COLORS.good,
        font: FONTS.section(countSize + 2),
    });
}

// 日程顶栏：日期 + 今天/明天计数。
function renderAgendaSummaryBar(parent, data, { width = 0, url, header }) {
    const bar = parent.addStack();
    bar.layoutHorizontally();
    bar.centerAlignContent();
    if (width) bar.size = new Size(width, 0);
    if (url) bar.url = url;

    renderDateHeader(bar, data, header);
    bar.addSpacer(header.gap);
    renderCountsInline(bar, data, header);
    bar.addSpacer();
}

// 日程列表：使用固定宽度等宽字体的前导列，保证日期/时间视觉对齐、不随内容跳动。
function renderAgendaList(stack, data, opts) {
    const { size, leadSize, leadWidth, gap, titleLimit, columnWidth, rowGap } = opts;
    const items = data.agenda.items;
    if (!items.length) {
        addText(stack, data.agenda.empty_text, {
            size,
            color: COLORS.subtext,
            lineLimit: 2,
        });
        return;
    }
    const titleWidth = columnWidth ? Math.max(0, columnWidth - leadWidth - gap) : 0;
    for (let i = 0; i < items.length; i++) {
        const item = items[i];
        const row  = stack.addStack();
        row.layoutHorizontally();
        row.centerAlignContent();
        row.spacing = gap;
        if (columnWidth) row.size = new Size(columnWidth, 0);
        const titleText = truncate(item.title, titleLimit);

        addSizedTextColumn(row, agendaLeadLabel(item, data), leadWidth, {
            size: leadSize,
            color: COLORS.subtext,
            font: FONTS.bodyMono(leadSize),
        });

        if (titleWidth) {
            addSizedTextColumn(row, titleText, titleWidth, {
                size,
                font: FONTS.body(size),
            });
        } else {
            addText(row, titleText, {
                size,
                font: FONTS.body(size),
            });
        }

        if (i < items.length - 1) stack.addSpacer(rowGap);
    }
}

function panelItemMarker(section, item) {
    if (section === 'ledger') {
        if (item.transaction_type === 'expense') return { icon: 'arrow.down.right', color: COLORS.accent };
        if (item.transaction_type === 'transfer') return { icon: 'arrow.left.arrow.right', color: COLORS.subtext };
        return { icon: 'arrow.up.right', color: COLORS.good };
    }
    if (section === 'notes') return { icon: 'doc.text.fill', color: COLORS.subtext };
    const status = firstMetaPart(item.meta);
    if (status === '已完成') return { icon: 'checkmark.circle.fill', color: COLORS.good };
    if (status === '已取消') return { icon: 'xmark.circle.fill', color: COLORS.subtext };
    return { icon: 'circle', color: COLORS.subtext };
}

// 统一面板列表渲染器，覆盖 tasks / ledger / notes。差异仅在标记样式、标题截断和尾部文字。
function renderPanelList(stack, panel, opts) {
    const { size, titleLimit, columnWidth, markerWidth, markerGap, rowGap, inlineTaskStatus } = opts;
    const items = panel.items;
    if (!items.length) {
        addText(stack, panel.empty_text, {
            size,
            color: COLORS.subtext,
            lineLimit: 2,
        });
        return;
    }
    for (let i = 0; i < items.length; i++) {
        const item = items[i];
        const row  = stack.addStack();
        row.layoutHorizontally();
        row.centerAlignContent();
        row.size = new Size(columnWidth, 0);
        const marker    = panelItemMarker(panel.section, item);
        const markerBox = row.addStack();
        markerBox.layoutHorizontally();
        markerBox.size = new Size(markerWidth, 0);

        const img = markerBox.addImage(SFSymbol.named(marker.icon).image);
        img.imageSize = new Size(size, size);
        img.tintColor = marker.color;
        row.addSpacer(markerGap);

        addText(row, truncate(item.title, titleLimit), {
            size,
            font: FONTS.body(size),
        });

        if (item.amount_text) {
            row.addSpacer();
            addText(row, item.amount_text, { size, color: marker.color, font: FONTS.body(size) });
        } else if (panel.section === 'tasks') {
            if (inlineTaskStatus) row.addSpacer(8);
            else row.addSpacer();
            addText(row, truncate(getMetaParts(item.meta).at(-1), 6), {
                size: size - 1,
                color: COLORS.subtext,
            });
            if (inlineTaskStatus) row.addSpacer();
        } else {
            row.addSpacer();
        }
        if (i < items.length - 1) stack.addSpacer(rowGap);
    }
}

// ---------- 布局 ----------
function renderSmall(widget, data) {
    const layout = LAYOUTS.small;
    widget.setPadding(...layout.padding);

    renderAgendaSummaryBar(widget, data, {
        header: layout.header,
    });

    widget.addSpacer(layout.headerBodyGap);

    renderAgendaList(widget, data, layout.agenda);
}

function renderMedium(widget, data) {
    const layout = LAYOUTS.medium;
    const panel  = data.panel;
    widget.setPadding(...layout.padding);

    const top = widget.addStack();
    top.layoutHorizontally();
    top.centerAlignContent();
    top.spacing = layout.topSpacing;

    renderAgendaSummaryBar(top, data, {
        width: layout.leftColWidth,
        url: appUrl(data.links.events),
        header: layout.header,
    });

    const rightHead = top.addStack();
    rightHead.layoutHorizontally();
    rightHead.centerAlignContent();
    rightHead.setPadding(layout.header.rightTitleOffset, 0, 0, 0);
    rightHead.size = new Size(layout.rightColWidth, 0);
    rightHead.url = appUrl(panel.path);

    renderSectionTitle(rightHead, panel.title, {
        size: layout.header.titleSize,
        icon: SECTION_ICONS[panel.section],
    });
    rightHead.addSpacer(6);
    addText(rightHead, panel.summary.primary, {
        size: layout.header.summarySize,
        color: COLORS.subtext,
    });
    rightHead.addSpacer();

    widget.addSpacer(layout.headerBodyGap);

    const body = widget.addStack();
    body.layoutHorizontally();
    body.spacing = layout.topSpacing;

    const left = body.addStack();
    left.layoutVertically();
    left.size = new Size(layout.leftColWidth, 0);
    left.url = appUrl(data.links.events);
    renderAgendaList(left, data, { ...layout.agenda, columnWidth: layout.leftColWidth });

    const right = body.addStack();
    right.layoutVertically();
    right.size = new Size(layout.rightColWidth, 0);
    right.url = rightHead.url;
    renderPanelList(right, panel, {
        ...layout.panel,
        columnWidth: layout.rightColWidth,
    });
}

function renderQuadrant(parent, title, url, bodyFn, { width, titleSize, icon, titleBottomGap }) {
    const col = parent.addStack();
    col.layoutVertically();
    col.size = new Size(width, 0);
    col.url = url;

    renderSectionTitle(col, title, { size: titleSize, icon });
    col.addSpacer(titleBottomGap);
    bodyFn(col);
    col.addSpacer();
}

function renderLarge(widget, data) {
    const layout = LAYOUTS.large;
    widget.setPadding(...layout.padding);
    const { tasks, ledger, notes } = data.panels;

    renderAgendaSummaryBar(widget, data, {
        url: appUrl(data.links.dashboard),
        header: layout.header,
    });

    widget.addSpacer(layout.headerBodyGap);

    const quadWidth = layout.quadWidth;
    const rows      = [
        [
            {
                title: '日程',
                url: appUrl(data.links.events),
                width: quadWidth,
                icon: SECTION_ICONS.events,
                render: (stack) => {
                    renderAgendaList(stack, data, {
                        ...layout.agenda,
                        columnWidth: quadWidth,
                    });
                },
            },
            {
                title: tasks.title,
                url: appUrl(tasks.path),
                width: layout.rightQuadWidth,
                icon: SECTION_ICONS.tasks,
                render: (stack) => {
                    renderPanelList(stack, tasks, {
                        ...layout.panel,
                        columnWidth: layout.rightQuadWidth,
                        inlineTaskStatus: true,
                    });
                },
            },
        ],
        [
            {
                title: ledger.title,
                url: appUrl(ledger.path),
                width: quadWidth,
                icon: SECTION_ICONS.ledger,
                render: (stack) => {
                    renderPanelList(stack, ledger, {
                        ...layout.panel,
                        titleLimit: layout.ledger.titleLimit,
                        columnWidth: quadWidth,
                    });
                },
            },
            {
                title: notes.title,
                url: appUrl(notes.path),
                width: layout.rightQuadWidth,
                icon: SECTION_ICONS.notes,
                render: (stack) => {
                    renderPanelList(stack, notes, {
                        ...layout.panel,
                        titleLimit: layout.notes.titleLimit,
                        columnWidth: layout.rightQuadWidth,
                    });
                },
            },
        ],
    ];

    rows.forEach((specs, index) => {
        if (index > 0) {
            widget.addSpacer(layout.dividerGap);
            const line = widget.addStack();
            line.size = new Size(0, 1);
            line.backgroundColor = COLORS.line;
            widget.addSpacer(layout.dividerGap);
        }
        const row = widget.addStack();
        row.layoutHorizontally();
        row.spacing = layout.rowSpacing;
        specs.forEach((spec) => {
            renderQuadrant(row, spec.title, spec.url, spec.render, {
                width: spec.width,
                titleSize: layout.header.titleSize,
                icon: spec.icon,
                titleBottomGap: layout.header.titleBottomGap,
            });
        });
    });
}

// ---------- 刷新调度 ----------
// iOS 对 widget 刷新有节流，`refreshAfterDate` 只是建议。
// 策略（按最早者取）：
//   1. 下一个未开始的日程前 5 分钟 —— 临近事件时主动刷新
//      若事件已在 5 分钟内，改为 1 分钟后尽快刷新
//   2. 次日 00:05 —— 跨天时更新"今天/明天"计数
//   3. 兜底 30 分钟
function computeNextRefresh(data) {
    const now      = new Date();
    const earliest = now.getTime() + 60 * 1000;

    const rollover = new Date(now);
    rollover.setDate(rollover.getDate() + 1);
    rollover.setHours(0, 5, 0, 0);

    let next = Math.min(rollover.getTime(), now.getTime() + 30 * 60 * 1000);
    for (const item of data.agenda.items) {
        const start = new Date(item.start_time);
        if (start > now) next = Math.min(next, Math.max(start.getTime() - 5 * 60 * 1000, earliest));
    }
    return new Date(next);
}

// ---------- 日历同步 ----------
// 手动运行和日历同步 URL 共用对账流程。桌面小组件只读取摘要。
// Keychain 游标记录“上次成功运行日”。每次至少回看 30 天并覆盖未来 30 天。
// 游标更早时从游标续传，既补齐间隔，也重新对账近期修改和删除。
// 服务端一次返回完整窗口，设备按日历查询上限分段读取。
function localDateKey(value) {
    const year  = value.getFullYear();
    const month = String(value.getMonth() + 1).padStart(2, '0');
    const day   = String(value.getDate()).padStart(2, '0');
    return `${year}-${month}-${day}`;
}

function addLocalDays(value, days) {
    const result = new Date(value);
    result.setDate(result.getDate() + days);
    return result;
}

// 把 YYYY-MM-DD 解析为当天本地零点；格式或日期无效时返回 null。
function parseDateKey(value) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return null;
    const [year, month, day] = value.split('-').map(Number);
    const date = new Date(year, month - 1, day);
    const valid = date.getFullYear() === year && date.getMonth() === month - 1 && date.getDate() === day;
    return valid ? date : null;
}

// 带 Z 或 ±HH:MM 偏移、且能解析的 ISO 时刻。
function isAbsoluteTime(text) {
    return /(?:Z|[+-]\d{2}:\d{2})$/.test(text) && !Number.isNaN(Date.parse(text));
}

function buildCalendarSyncWindow(referenceDay) {
    const today       = parseDateKey(referenceDay);
    const plannedEnd  = addLocalDays(today, CALENDAR_SYNC_LOOKAHEAD_DAYS);
    const lastSuccess = Keychain.contains(CALENDAR_SYNC_CURSOR_KEY)
        ? parseDateKey(Keychain.get(CALENDAR_SYNC_CURSOR_KEY))
        : null;

    // 始终回看最近一段时间，确保已同步日程的修改和删除也能被重新对账。
    // 若上次成功运行更早，则仍从旧游标开始补齐完整缺口。
    const initialStart         = addLocalDays(today, -CALENDAR_SYNC_INITIAL_LOOKBACK_DAYS);
    const requestedStart       = lastSuccess && lastSuccess < initialStart ? lastSuccess : initialStart;
    const earliestAllowedStart = addLocalDays(plannedEnd, -(CALENDAR_SYNC_MAX_RANGE_DAYS - 1));
    const rangeStart           = requestedStart < earliestAllowedStart ? earliestAllowedStart : requestedStart;
    const nextCursor           = lastSuccess && lastSuccess > today ? lastSuccess : today;
    return {
        startKey: localDateKey(rangeStart),
        endKey: localDateKey(plannedEnd),
        nextCursorKey: localDateKey(nextCursor),
    };
}

function parseCalendarSyncItem(item, rangeStart, rangeEnd) {
    if (!isAbsoluteTime(item.start_time) || (item.end_time && !isAbsoluteTime(item.end_time))) {
        throw new Error('日历同步的日程时刻需要有效的 UTC 偏移，请检查 Pendo 服务');
    }
    const startDate = new Date(item.start_time);
    const parsedEnd = item.end_time ? new Date(item.end_time) : null;
    // 没有结束时刻，或结束不晚于开始时，默认持续 1 小时。
    const endDate   = parsedEnd && parsedEnd > startDate ? parsedEnd : new Date(startDate.getTime() + 3600000);
    // 跨天日程可以从窗口之前开始，只要仍与本次完整窗口相交。
    if (startDate >= rangeEnd || endDate <= rangeStart) {
        throw new Error('日历同步响应包含窗口外的日程');
    }
    return {
        id: item.id,
        title: item.title,
        startDate,
        endDate,
        location: item.location,
    };
}

// 校验日历接口响应与请求一致且时刻带偏移，再逐条解析日程；任何一项不符都在写入日历前中止。
function parseCalendarSyncData(value, window) {
    if (value.start_date !== window.startKey || value.end_date !== window.endKey) {
        throw new Error('日历同步响应窗口与请求不一致');
    }
    const rangeStart = new Date(value.window_start);
    const rangeEnd   = new Date(value.window_end);
    if (!isAbsoluteTime(value.window_start) || !isAbsoluteTime(value.window_end) || rangeStart >= rangeEnd) {
        throw new Error('日历同步响应缺少有效的绝对时间窗口，请更新 Pendo 服务');
    }
    const dayAfterEnd = localDateKey(addLocalDays(parseDateKey(window.endKey), 1));
    if (!value.window_start.startsWith(`${window.startKey}T00:00:00`) ||
        !value.window_end.startsWith(`${dayAfterEnd}T00:00:00`)) {
        throw new Error('日历同步的绝对时间与请求日期不一致');
    }
    return {
        rangeStart,
        rangeEnd,
        items: value.items.map((item) => parseCalendarSyncItem(item, rangeStart, rangeEnd)),
    };
}

async function fetchCalendarSyncData(window) {
    const query = `start_date=${window.startKey}&end_date=${window.endKey}`;
    return parseCalendarSyncData(await fetchWidgetApi(`${BASE_URL}/api/widget/calendar?${query}`), window);
}

// 同名同刻的键：用来识别用户自己创建的同一条日程。
function calendarEventKey(title, startDate) {
    return `${title}|${startDate.getTime()}`;
}

function calendarSyncMetadata(notes) {
    const lines = (notes || '').split(/\r?\n/);
    if (!lines.includes(SYNC_MARKER)) return { managed: false, id: '' };
    const idLine = lines.find((line) => line.startsWith(CALENDAR_EVENT_ID_PREFIX));
    return { managed: true, id: idLine ? idLine.slice(CALENDAR_EVENT_ID_PREFIX.length).trim() : '' };
}

function addIndexedCalendarEvent(index, key, event) {
    const matches = index.get(key) || [];
    matches.push(event);
    index.set(key, matches);
}

async function findWritableSyncCalendar(name) {
    const calendars = await Calendar.forEvents();
    const matches   = calendars.filter((calendar) =>
        calendar.title === name && calendar.allowsContentModifications
    );
    if (matches.length > 1) throw new Error(`存在多个名为「${name}」的可写日历，请使用唯一名称`);
    return matches[0] || null;
}

// 带 Pendo-ID 的事件按 ID 归类；其余事件（用户自己的事件）按同名同刻归类。
function indexExistingCalendarEvents(existing) {
    const index = {
        managedById: new Map(),
        unmanagedByKey: new Map(),
    };
    for (const event of existing) {
        const { id } = calendarSyncMetadata(event.notes);
        if (id) addIndexedCalendarEvent(index.managedById, id, event);
        else addIndexedCalendarEvent(index.unmanagedByKey, calendarEventKey(event.title, event.startDate), event);
    }
    return index;
}

function updateCalendarEventFields(event, item) {
    let changed = false;
    if (event.title !== item.title) {
        event.title = item.title;
        changed = true;
    }
    if (event.startDate.getTime() !== item.startDate.getTime()) {
        event.startDate = item.startDate;
        changed = true;
    }
    if (event.endDate.getTime() !== item.endDate.getTime()) {
        event.endDate = item.endDate;
        changed = true;
    }
    if ((event.location || '') !== item.location) {
        event.location = item.location;
        changed = true;
    }
    return changed;
}

async function reconcileCalendarItem(item, index, targetCalendar, retainedEvents) {
    const matched = (index.managedById.get(item.id) || [])[0];
    if (matched) {
        retainedEvents.add(matched);
        if (updateCalendarEventFields(matched, item)) {
            await matched.save();
            return 'updated';
        }
        return 'unchanged';
    }

    // 不接管用户自行创建的事件。同名同刻只消费一个匹配，其他 Pendo ID
    // 仍分别写入，避免把不同条目错误合并。
    if (index.unmanagedByKey.get(calendarEventKey(item.title, item.startDate))?.shift()) return 'skipped';

    const event = new CalendarEvent();
    event.title = item.title;
    event.startDate = item.startDate;
    event.endDate = item.endDate;
    event.calendar = targetCalendar;
    event.location = item.location;
    event.notes = `${SYNC_MARKER}\n${CALENDAR_EVENT_ID_PREFIX}${item.id}`;
    await event.save();
    return 'created';
}

async function removeUnretainedManagedEvents(managedById, retainedEvents) {
    let removed = 0;
    for (const matches of managedById.values()) {
        for (const event of matches) {
            if (retainedEvents.has(event)) continue;
            await event.remove();
            removed++;
        }
    }
    return removed;
}

function formatCalendarSyncCounts(counts) {
    const parts = [`新增 ${counts.created}`];
    for (const [key, label] of [
        ['updated', '更新'],
        ['removed', '删除'],
        ['unchanged', '未变化'],
        ['skipped', '跳过'],
    ]) {
        if (counts[key]) parts.push(`${label} ${counts[key]}`);
    }
    return `同步完成：${parts.join('，')}`;
}

async function applyAgendaItemsToCalendar(items, rangeStart, rangeEnd) {
    const targetCalendar = await findWritableSyncCalendar(SYNC_CALENDAR_NAME);
    if (!targetCalendar) {
        return {
            completed: false,
            message: `未找到名为「${SYNC_CALENDAR_NAME}」的日历，请先在系统日历 App 中创建`,
        };
    }

    const readEvents = await readCalendarEvents(targetCalendar, rangeStart.getTime(), rangeEnd.getTime());
    const existing   = readEvents.filter(
        (event) => event.startDate < rangeEnd && (event.startDate >= rangeStart || event.endDate > rangeStart),
    );
    const index          = indexExistingCalendarEvents(existing);
    const retainedEvents = new Set();
    const counts         = { created: 0, updated: 0, removed: 0, unchanged: 0, skipped: 0 };
    for (const item of items) {
        const action = await reconcileCalendarItem(item, index, targetCalendar, retainedEvents);
        counts[action]++;
    }
    counts.removed = await removeUnretainedManagedEvents(index.managedById, retainedEvents);

    return { completed: true, message: formatCalendarSyncCounts(counts) };
}

async function syncCalendarFromServer(referenceDay) {
    const window = buildCalendarSyncWindow(referenceDay);
    const data   = await fetchCalendarSyncData(window);
    // 服务端提供用户时区自然日对应的绝对时间，结束时刻采用右开边界。
    const result = await applyAgendaItemsToCalendar(data.items, data.rangeStart, data.rangeEnd);
    if (result.completed) {
        Keychain.set(CALENDAR_SYNC_CURSOR_KEY, window.nextCursorKey);
    }
    return result.message;
}

// ---------- 主流程 ----------
function createWidget(data) {
    const widget = new ListWidget();
    widget.refreshAfterDate = computeNextRefresh(data);
    widget.url = appUrl(family === 'small' || isAccessory ? data.links.events : data.links.dashboard);
    if (isAccessory) {
        const count = data.agenda.today_count;
        widget.addText(family === 'accessoryCircular' ? String(count) : `今日日程 ${count} 项`);
        return widget;
    }
    COLORS = widgetColors();
    widget.setPadding(0, 0, 0, 0);
    widget.backgroundGradient = getDynamicGradient();
    const body = widget.addStack();
    body.layoutVertically();
    if (SHOW_DECORATIONS) {
        try {
            body.backgroundImage = drawTransparentDecorations(family);
        } catch (error) {
            console.log(`装饰图层加载失败：${errorMessage(error)}`);
        }
    }
    body.addSpacer();
    const content = body.addStack();
    content.layoutVertically();
    body.addSpacer();

    if (family === 'small') renderSmall(content, data);
    else if (family === 'large') renderLarge(content, data);
    else renderMedium(content, data);

    return widget;
}

function createErrorWidget(error) {
    // 错误卡使用系统文字和背景，绘图失败时也能提交原始错误。
    const widget = new ListWidget();
    if (isAccessory) {
        widget.addText('Pendo 加载失败');
        return widget;
    }
    widget.addText('Pendo');
    widget.addSpacer(6);
    widget.addText('组件加载失败');
    widget.addText(truncate(errorMessage(error), 100)).lineLimit = 4;
    return widget;
}

// EventKit 每次最多查询四年。跨分段的事件只取首次命中。first、last 是毫秒时间戳。
async function readCalendarEvents(calendar, first, last) {
    const result  = [];
    const chunkMs = 1460 * 86400000;
    for (let from = first; from < last; from += chunkMs) {
        const to     = Math.min(from + chunkMs, last);
        const events = await CalendarEvent.between(new Date(from), new Date(to), [calendar]);
        for (const event of events) {
            if (event.startDate < to && (from === first || event.startDate >= from)) result.push(event);
        }
    }
    return result;
}

async function cleanCalendar() {
    const year = new Date().getFullYear();
    const form = new Alert();
    form.title = '清理旧版 Pendo 日历';
    form.message = '填写原可写日历名称和起止年份。下一步预览匹配数量。';
    form.addTextField('旧日历名称', SYNC_CALENDAR_NAME || 'Pendo');
    form.addTextField('起始年份', String(year - 10));
    form.addTextField('结束年份', String(year + 10));
    form.addAction('查看匹配事件');
    form.addCancelAction('取消');
    if (await form.presentAlert() !== 0) return;
    const name   = form.textFieldValue(0).trim();
    const years  = [form.textFieldValue(1).trim(), form.textFieldValue(2).trim()];
    let removed  = 0;
    const result = new Alert();
    result.title = 'Pendo 日历清理';
    try {
        if (!name) throw new Error('请填写旧日历名称');
        if (!years.every((value) => /^[1-9]\d{3}$/.test(value)) || years[1] < years[0]) {
            throw new Error('请填写从早到晚的四位年份');
        }
        const startYear = Number(years[0]);
        const endYear   = Number(years[1]);
        if (endYear - startYear + 1 > CALENDAR_CLEANUP_MAX_YEARS) {
            throw new Error(`单次清理年份跨度不能超过 ${CALENDAR_CLEANUP_MAX_YEARS} 年`);
        }
        const calendar = await findWritableSyncCalendar(name);
        if (!calendar) throw new Error(`未找到名为「${name}」的可写日历`);
        const first      = +new Date(startYear, 0, 1);
        const last       = +new Date(endYear + 1, 0, 1);
        const identified = [];
        const legacy     = [];
        for (const event of await readCalendarEvents(calendar, first, last)) {
            if (event.startDate < first) continue;
            const metadata = calendarSyncMetadata(event.notes);
            if (metadata.managed) (metadata.id ? identified : legacy).push(event);
        }
        const confirm = new Alert();
        confirm.title = `「${name}」· ${years.join('–')}`;
        confirm.message = `含同步标记和 ID 的事件 ${identified.length} 个，仅含旧同步标记的事件 ${legacy.length} 个。\n手工事件按备注中的同步标记区分。删除会同步到这个日历的其他设备。`;
        if (identified.length) confirm.addDestructiveAction(`删除带 ID 的 ${identified.length} 个`);
        if (legacy.length) confirm.addDestructiveAction(`含旧标记在内，共删除 ${identified.length + legacy.length} 个`);
        confirm.addCancelAction('关闭');
        const choice = await confirm.presentAlert();
        if (choice < 0 || (!identified.length && !legacy.length)) return;
        const targets = identified.length && choice === 0 ? identified : identified.concat(legacy);
        for (const event of targets) {
            await event.remove();
            removed++;
        }
        const cursorKey = calendarSyncCursorKey(name);
        if (Keychain.contains(cursorKey)) Keychain.remove(cursorKey);
        const resetHint = RUN_CLEAN_CALENDAR
            ? '\n如需恢复正常预览，请将脚本顶部的 RUN_CLEAN_CALENDAR 改回 false。'
            : '';
        result.message = `已从「${name}」删除 ${removed} 个事件。${resetHint}`;
    } catch (error) {
        result.message = `已删除 ${removed} 个。清理中止：${errorMessage(error)}。可重新运行以检查剩余事件。`;
    }
    result.addAction('完成');
    await result.presentAlert();
}

async function runWidget() {
    let widget;
    let syncMessage = '';
    try {
        if (!/^https?:\/\/[^/\s?#]+(?:\/[^\s?#]*)?$/i.test(BASE_URL) || /^https?:\/\/example\.com(?::\d+)?(?:\/|$)/i.test(BASE_URL)) {
            throw new Error('请先把脚本里的 BASE_URL 改成你自己的 Pendo Web 地址');
        }
        if (!widgetToken || widgetToken === 'PASTE_WIDGET_TOKEN_HERE') {
            throw new Error('请先把脚本顶部的 TOKEN 改成 /pendo web widget-token 返回的令牌');
        }
        if (calendarOnly && !syncEnabled) throw new Error('日历同步已关闭；如需写入，请启用 SYNC_CALENDAR_ENABLED 并设置日历名称');
        const section = calendarOnly ? 'auto' : resolveWidgetSection();
        const data    = await fetchWidgetApi(`${BASE_URL}/api/widget/summary?section=${section}`);
        if (calendarOnly) {
            // 同步窗口采用 Pendo 用户的自然日，设备跨时区时也沿用摘要中的日期。
            syncMessage = await syncCalendarFromServer(data.generated_at.slice(0, 10));
            console.log(syncMessage);
        } else {
            widget = createWidget(data);
        }
    } catch (error) {
        if (calendarOnly) {
            syncMessage = `日历同步失败：${errorMessage(error)}`;
            console.error(syncMessage);
        } else {
            console.error(errorMessage(error));
            widget = createErrorWidget(error);
        }
    }

    if (syncMessage) {
        try {
            const note = new Notification();
            note.title = 'Pendo 日历同步';
            note.body = syncMessage;
            await note.schedule();
        } catch (error) {
            console.error(`日历通知发送失败：${errorMessage(error)}`);
        }
    }
    if (calendarOnly) return;

    if (config.runsInWidget) {
        try {
            Script.setWidget(widget);
        } catch (error) {
            console.error(`组件提交失败：${errorMessage(error)}`);
            Script.setWidget(createErrorWidget(error));
        }
    } else {
        await widget.presentLarge();
    }
}

if (cleanupRequested) await cleanCalendar();
else if (config.runsInWidget || runsInEditor || calendarOnly || previewRequested) await runWidget();
Script.complete();
