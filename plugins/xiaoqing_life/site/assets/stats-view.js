// 生活统计的图表墙：读数、七日活动表、每日经历、想分享的时刻、记录日历和手帐。
// 数值一律用文字色，颜色只区分系列；带 data-tip 的元素悬停或聚焦时显示提示。
const ACTIVITIES = [
  ["hot_scroll", "刷热榜"], ["interest_dive", "兴趣浏览"], ["thread_continue", "查小课题"],
  ["work_on", "做小作品"], ["term_lookup", "翻百科"], ["requested_watch", "看朋友推荐"],
];
const RESEARCH = [["rounds", "研究轮次"], ["findings", "整理要点"], ["terms", "新词条"], ["hits", "查到释义"], ["misses", "查无释义"]];
const STATUS   = [["在查", ["open", "reviewing"], "var(--gold)"], ["已收尾", ["done"], "var(--violet)"], ["放下了", ["parked", "dropped"], "var(--dim)"]];
const WEEKDAYS = "日一二三四五六";
const CALENDAR_WEEKS = 26;

const dot      = day => day.replaceAll("-", ".");
const shortDay = day => day.slice(5).replace("-", "/");
const weekday  = day => WEEKDAYS[new Date(day + "T00:00Z").getUTCDay()];
const addDays  = (day, n) => new Date(Date.parse(day + "T00:00Z") + n * 86400000).toISOString().slice(0, 10);
const total    = values => values.reduce((sum, value) => sum + (value ?? 0), 0);
// 经历算在她的哪一天：凌晨 5 点前算前一天，和插件的生活日一致。
const lifeDay  = at => +at.slice(11, 13) < 5 ? addDays(at.slice(0, 10), -1) : at.slice(0, 10);

function legend(series) {
  return `<div class="legend">${series.map(({name, color, value}) =>
    `<span><i style="--series:${color}"></i>${name}${value === undefined ? "" : `<b>${value}</b>`}</span>`).join("")}</div>`;
}
function panel(title, note, body, wide = false) {
  return `<section class="panel${wide ? " wide" : ""}"><h2>${title}</h2><p>${note}</p>${body}</section>`;
}
function tiles(week, sharedThisWeek, journal) {
  const tracked = week.filter(day => day.recorded);
  const sum     = key => total(tracked.map(day => day[key]));
  const missing = week.length - tracked.length;
  const unknown = tracked.filter(day => day.findings === null).length;
  const diaries = journal.filter(row => row.kind === "diary" && row.date >= week[0].day);
  const rows    = [
    ["上网", sum("sessions"), "次", missing ? `${missing} 天缺记录` : "七天都有记录"],
    ["新增经历", sum("experiences"), "条", `其中想分享 ${sharedThisWeek} 条`],
    ["查小课题", total(tracked.map(day => day.activities.thread_continue)), "次", unknown
      ? `${unknown} 天没记下要点${sum("findings") ? `，其余整理出 ${sum("findings")} 条` : ""}` : `整理出 ${sum("findings")} 条要点`],
    ["日记", diaries.length, "篇", diaries.length ? `最近一篇 ${dot(diaries[0].date)}` : "这七天还没写"],
  ];
  return `<dl class="tiles">${rows.map(([label, value, unit, note]) =>
    `<div class="tile"><dt>${label}</dt><dd>${value}<small>${unit}</small></dd><dd class="tile-note">${note}</dd></div>`).join("")}</dl>`;
}
// 一行一项、一列一天，格子按同组最大值着色；缺记录的天写 –，研究日没记下明细写 ?。
function logTable(week) {
  function cell(value, max) {
    if (value === undefined) return '<td class="gap">–</td>';
    if (value === null) return '<td class="gap" data-tip="这天查了小课题，但没记下轮次和要点">?</td>';
    const level = value ? Math.round(20 + 55 * value / max) : 0;
    return `<td class="${value ? (level >= 45 ? "hot" : "") : "zero"}" style="--level:${level}%">${value}</td>`;
  }
  function group(title, rows) {
    const max = Math.max(1, ...rows.flatMap(([, values]) => values.filter(Number.isFinite)));
    return `<tbody><tr class="log-group"><th colspan="${week.length + 2}" scope="rowgroup">${title}</th></tr>${rows.map(([label, values]) =>
      `<tr><th scope="row">${label}</th>${values.map(value => cell(value, max)).join("")}
        <td class="sum">${values.every(value => value === undefined) ? "–" : total(values)}${values.includes(null) ? "<small>+?</small>" : ""}</td></tr>`).join("")}</tbody>`;
  }
  const read  = pick => week.map(day => day.recorded ? pick(day) : undefined);
  const notes = [
    week.some(day => !day.recorded) && "– 这天缺记录",
    week.some(day => day.recorded && day.findings === null) && "? 查了小课题，但没记下轮次和要点",
  ].filter(Boolean);
  return `<div class="log-scroll"><table class="log"><thead><tr><td></td>${week.map(day =>
    `<th scope="col"><span class="month">${day.day.slice(5, 7)}/</span>${day.day.slice(8)}<small>${weekday(day.day)}</small></th>`).join("")}<th scope="col">合计</th></tr></thead>
    ${group("上网", ACTIVITIES.map(([key, label]) => [label, read(day => day.activities[key])]))}
    ${group("研究与查词", RESEARCH.map(([key, label]) => [label, read(day => day[key])]))}</table></div>
    ${notes.length ? `<p class="chart-note">${notes.join("　")}</p>` : ""}`;
}
// 柱状：每组一到两根柱，只在第一个系列最高的那组上写数；整组悬停或聚焦时显示提示。
function columns({labels, series, tips, label, gap = 6}) {
  const max   = Math.max(1, ...series.flatMap(row => row.values).filter(Number.isFinite));
  const first = series[0].values.map(value => value ?? 0);
  const peak  = first.indexOf(Math.max(...first));
  const bars  = index => series.map(({color, values}) =>
    Number.isFinite(values[index]) ? `<i style="--series:${color};height:${values[index] / max * 100}%"></i>` : "").join("");
  return `<figure class="cols" role="img" aria-label="${label}">${series.length > 1 ? legend(series) : ""}
    <div class="cols-plot" style="--groups:${labels.length};--gap:${gap}px">${labels.map((text, index) =>
      `<div class="cols-group" tabindex="0" data-tip="${tips[index]}"><div class="cols-stage">
        ${index === peak && first[index] ? `<b style="bottom:${first[index] / max * 100}%">${first[index]}</b>` : ""}${bars(index)}</div>
        <span>${text}</span></div>`).join("")}</div></figure>`;
}
// 记录日历：最近半年，一列一周（周一在上），格子按当天想分享的条数分五档，写了日记的天加一个点。
function calendar(sharedByDay, diaries, today) {
  const monday = addDays(today, -((new Date(today + "T00:00Z").getUTCDay() + 6) % 7));
  const start  = addDays(monday, -7 * (CALENDAR_WEEKS - 1));
  const days   = Array.from({length: Math.round((Date.parse(today) - Date.parse(start)) / 86400000) + 1}, (_, i) => addDays(start, i));
  const counts = days.map(day => sharedByDay[day] ?? 0);
  const sorted = counts.filter(Boolean).sort((a, b) => a - b);
  const cuts   = [0.25, 0.5, 0.75].map(ratio => sorted[Math.floor(ratio * (sorted.length - 1))] ?? 0);
  const level  = count => count && 1 + cuts.filter(bound => count > bound).length;
  // 月份写在含 1 号的那一周上；第一周离下个月太近时不写，免得两个月份挤在一起
  const months = days.flatMap((day, i) => day.endsWith("-01") || (i === 0 && +day.slice(8) <= 14)
    ? [`<span style="grid-column:${Math.floor(i / 7) + 2}">${+day.slice(5, 7)}月</span>`] : []);
  const cells  = days.map((day, i) => `<i class="l${level(counts[i])}${diaries.has(day) ? " diary" : ""}" style="grid-column:${Math.floor(i / 7) + 2};grid-row:${i % 7 + 2}"
    data-tip="${dot(day)} 周${weekday(day)}\n想分享 ${counts[i]} 条${diaries.has(day) ? " · 写了日记" : ""}"></i>`);
  return `<figure class="calendar" role="img" aria-label="最近 ${CALENDAR_WEEKS} 周每天想分享的经历和日记" style="--weeks:${CALENDAR_WEEKS}">
    ${months.join("")}${["一", "三", "五"].map((name, i) => `<span class="weekday" style="grid-row:${i * 2 + 2}">${name}</span>`).join("")}${cells.join("")}</figure>
    <p class="chart-note calendar-key">少${[0, 1, 2, 3, 4].map(step => `<i class="l${step}"></i>`).join("")}多　<i class="l0 diary"></i>写了日记</p>`;
}
function shelf({journal, episodes, threads, learnings}) {
  const diaries  = journal.filter(row => row.kind === "diary").length;
  const verified = learnings.filter(row => row.verified).length;
  const parts    = STATUS.map(([name, statuses, color]) => ({name, color, value: threads.filter(row => statuses.includes(row.status)).length}));
  const links    = [
    ["diary", "日记本", `${diaries} 篇日记 · ${journal.length - diaries} 篇周记`],
    ["timeline", "校园足迹", `${episodes.length} 条想分享的经历`],
    ["research", "研究手帐", `${threads.length} 个课题 · ${verified} / ${learnings.length} 条收获已核实`],
  ];
  return `<div class="shelf">${links.map(([href, title, detail]) =>
    `<a href="${href}"><strong>${title}</strong><span>${detail}</span><i aria-hidden="true">→</i></a>`).join("")}</div>
    ${threads.length ? `<div class="stack" role="img" aria-label="课题状态：${parts.map(part => part.name + " " + part.value + " 个").join("，")}">${parts.filter(part => part.value).map(part =>
      `<i style="--series:${part.color};flex-grow:${part.value}" data-tip="${part.name}：${part.value} 个课题"></i>`).join("")}</div>${legend(parts)}` : ""}`;
}
// 悬停提示：整页一个浮层，跟着指针或焦点走。
function attachTips(host) {
  const tip = document.createElement("div");
  tip.className = "tip";
  tip.setAttribute("role", "tooltip");
  tip.hidden = true;
  document.body.append(tip);
  function place(x, y) {
    tip.style.left = Math.min(x + 12, innerWidth - tip.offsetWidth - 12) + "px";
    tip.style.top  = (y - tip.offsetHeight - 12 < 0 ? y + 12 : y - tip.offsetHeight - 12) + "px";
  }
  function show(target, x, y) {
    tip.textContent = target.dataset.tip;
    tip.hidden = false;
    place(x, y);
  }
  host.addEventListener("pointerover", event => {
    const target = event.target.closest("[data-tip]");
    if (target) show(target, event.clientX, event.clientY);
  });
  host.addEventListener("pointermove", event => { if (!tip.hidden) place(event.clientX, event.clientY); });
  host.addEventListener("pointerout", event => { if (event.target.closest("[data-tip]")) tip.hidden = true; });
  host.addEventListener("focusin", event => {
    const target = event.target.closest("[data-tip]");
    if (!target) return;
    const rect = target.getBoundingClientRect();
    show(target, rect.left + rect.width / 2, rect.top);
  });
  host.addEventListener("focusout", () => { tip.hidden = true; });
}

export function showStats(host, data) {
  const {week, journal, episodes} = data;
  const today       = week.at(-1).day;
  const sharedByDay = {};
  for (const row of episodes) sharedByDay[lifeDay(row.at)] = (sharedByDay[lifeDay(row.at)] ?? 0) + 1;
  const hours       = Array(24).fill(0);
  for (const row of episodes) hours[+row.at.slice(11, 13)] += 1;
  const diaries = new Set(journal.filter(row => row.kind === "diary").map(row => row.date));
  const shared  = week.map(day => sharedByDay[day.day] ?? 0);
  host.innerHTML = tiles(week, total(shared), journal)
    + panel("七日活动表", "每天上网做了什么、研究和查词的结果，颜色越深次数越多。", logTable(week), true)
    + '<div class="wall-side">' + panel("每日经历", "每天新增的经历，和其中想分享到足迹的。", columns({
      labels: week.map(day => shortDay(day.day)),
      series: [
        {name: "新增经历", color: "var(--gold)", values: week.map(day => day.recorded ? day.experiences : null)},
        {name: "想分享", color: "var(--violet)", values: shared},
      ],
      tips: week.map((day, i) => `${shortDay(day.day)} 周${weekday(day.day)}\n新增经历：${day.recorded ? day.experiences + " 条" : "缺记录"}\n想分享：${shared[i]} 条`),
      label: "最近七个生活日每天新增的经历和想分享的经历",
    }))
    + panel("想分享的时刻", `全部 ${episodes.length} 条想分享的经历，按刷到时的钟点分布。`, episodes.length ? columns({
      labels: hours.map((_, hour) => hour % 6 ? "" : String(hour)),
      series: [{name: "想分享的经历", color: "var(--gold)", values: hours}],
      tips: hours.map((count, hour) => `${hour}:00–${hour + 1}:00\n${count} 条`),
      label: "想分享的经历按钟点分布",
      gap: 2,
    }) : '<p class="empty">还没有想分享的经历。</p>') + "</div>"
    + panel("记录日历", "最近半年每天想分享的经历和日记，凌晨 5 点前算前一天。", calendar(sharedByDay, diaries, today), true)
    + panel("手帐", "目前保存的全部记录。", shelf(data));
  attachTips(host);
}
