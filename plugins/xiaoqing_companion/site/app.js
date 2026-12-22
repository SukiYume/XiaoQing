/** “小青”页的登录、数据读取和操作。来自模型和聊天的文字都经 escapeHtml 转义后再放进页面。 */

const STATUS_WORDS = {
    done: '办完了',
    failed: '没办成',
    needs_user: '等你回答',
    cancelled: '停下了',
    interrupted: '被打断了',
};

// 在 Pendo 等其他登录页面的框架里打开时，导航和退出由外面的页面提供。
document.documentElement.classList.toggle('embedded', window.self !== window.top);

const page   = document.getElementById('page');
const notice = document.getElementById('notice');
const dialog = document.getElementById('confirm');
const logout = document.getElementById('logout');

let csrfToken   = '';
let overview    = null;
let busy        = false;
let noticeTimer = 0;

function escapeHtml(value) {
    const entities = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
    return String(value ?? '').replace(/[&<>"']/g, (character) => entities[character]);
}

// 服务端的时刻是 Unix 秒，按小青所在的时区显示，和定时任务里写的钟点一致。
function when(seconds) {
    if (!seconds) return '—';
    return new Date(seconds * 1000).toLocaleString('sv-SE', { timeZone: overview.timezone }).slice(0, 16);
}

async function request(path, method = 'GET', body) {
    let response;
    try {
        response = await fetch(path, {
            method,
            headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken },
            body: body && JSON.stringify(body),
        });
    } catch {
        throw new Error('无法连接到网页服务');
    }
    const result = await response.json().catch(() => ({}));
    if (!response.ok) {
        const error = new Error(result.message || result.detail || '请求失败');
        error.status = response.status;
        throw error;
    }
    return result.data;
}

/* 登录 */

function openSession(session) {
    csrfToken     = session.csrf_token;
    logout.hidden = false;
    document.getElementById('sites').innerHTML = session.sites
        .filter((site) => site.path !== 'xiaoqing/')
        .map((site) => `<a href="../${escapeHtml(site.path)}">${escapeHtml(site.title)}</a>`)
        .join('');
    return load();
}

function showLogin(message = '') {
    overview      = null;
    logout.hidden = true;
    document.getElementById('sites').innerHTML = '';
    page.innerHTML = `
        <form class="panel login">
            <h2>登录</h2>
            <p>私聊发送 <code>/companion web</code>，把收到的一次性登录码粘贴到这里。</p>
            <input name="code" aria-label="登录码" autocomplete="one-time-code" spellcheck="false" required>
            <p class="error" role="alert">${escapeHtml(message)}</p>
            <button class="btn btn-primary" type="submit">进入</button>
        </form>`;
    const form = page.querySelector('form');
    form.code.focus();
    form.onsubmit = async (event) => {
        event.preventDefault();
        const submit = form.querySelector('button');
        submit.disabled = true;
        try {
            await openSession(await request('../session', 'POST', { code: form.code.value.trim() }));
        } catch (error) {
            form.querySelector('.error').textContent = error.message;
            submit.disabled = false;
        }
    };
}

/* 各块内容 */

function panel(title, description, body) {
    return `
        <section class="panel">
            <h3>${title}</h3>
            ${description ? `<p>${description}</p>` : ''}
            ${body}
        </section>`;
}

function card(title, detail, actions = '') {
    return `
        <div class="card item">
            <div>
                <strong class="multiline">${escapeHtml(title)}</strong>
                <small class="multiline">${escapeHtml(detail)}</small>
            </div>
            ${actions}
        </div>`;
}

function button(action, id, label, tone) {
    return `<button type="button" class="btn btn-sm ${tone}" data-action="${action}" data-id="${escapeHtml(id)}" ${busy ? 'disabled' : ''}>${label}</button>`;
}

function listOf(cards, emptyText) {
    return cards.join('') || `<p class="empty">${emptyText}</p>`;
}

function agentPanels(agent) {
    if (!agent) return panel('她替你办的事', '小青 agent 没有安装或没有开启。', '');
    const approvals = agent.approvals.map((item) => card(
        item.what,
        `${when(item.expires_at)} 前有效`,
        `<div class="actions">${button('approve', item.id, '同意', 'btn-primary')}${button('reject', item.id, '不要', 'btn-secondary')}</div>`,
    ));
    const running = agent.running.map((task) => card(
        task.request,
        `${task.activity} · 第 ${task.steps} 步 · ${when(task.started_at)} 开始`,
    ));
    const recent = agent.recent.map((task) => card(
        task.request,
        `${STATUS_WORDS[task.status] || task.status} · ${when(task.finished_at)}${task.result ? `\n${task.result}` : ''}`,
    ));
    const schedules = agent.schedules.map((entry) => card(
        entry.task,
        `${entry.repeat ? `${entry.repeat}，` : ''}下次 ${when(entry.next_run_at)}${entry.where ? `，${entry.where}` : ''}`,
        button('cancel', entry.id, '删除', 'btn-danger'),
    ));
    return [
        panel(
            '等你点头的事',
            '定时任务到点时没有人在场，写入和对外的动作停在这里。同意就照存下来的原样执行，权限按你现在的身份。',
            listOf(approvals, '现在没有。'),
        ),
        panel('在跑的任务', '', listOf(running, '现在没有在跑的任务。')),
        panel('最近的任务', '你私聊里最近办完的事。', listOf(recent, '还没有。')),
        panel('定时任务', '你让她以后再办、或者每隔一段时间办一次的事。', listOf(schedules, '现在没有排着的定时任务。')),
    ].join('');
}

function ledgerPanel(ledger) {
    const offers = ledger.offers.map((offer) => card(
        offer.title,
        `来自 ${offer.source} · ${offer.kind}${offer.due_at ? ` · 时间 ${when(offer.due_at)}` : ''}`,
    ));
    const outcomes = Object.entries(ledger.outcomes).flatMap(([source, kinds]) => (
        Object.entries(kinds).map(([kind, counts]) => `
            <li>${escapeHtml(`${source} · ${kind}：说了 ${counts.spoken} 次，有人接 ${counts.engaged} 次，推开 ${counts.declined} 次`)}</li>`)
    ));
    const state = `${ledger.enabled ? '已开启' : '已关闭'}${ledger.default ? ' · 跟随默认设置' : ''}`;
    return panel('主动素材账本', '小青会从收集的素材里挑选合适的话题，主动和你聊。', `
        <div class="card item">
            <div><strong>收集主动素材</strong><small>${state}</small></div>
            <label class="switch">
                <input type="checkbox" role="switch" aria-label="收集主动素材" ${ledger.enabled ? 'checked' : ''} ${busy ? 'disabled' : ''}>
                <span class="switch-slider" aria-hidden="true"></span>
            </label>
        </div>
        <h4>还没说的（${offers.length} 条）</h4>
        ${listOf(offers, '现在没有。')}
        <h4>说过的各类素材</h4>
        ${outcomes.length ? `<ul class="facts">${outcomes.join('')}</ul>` : '<p class="empty">还没有。</p>'}`);
}

function memoryPanel(memory) {
    if (!memory) return panel('她眼里的你', '统一记忆没有安装或没有开启。', '');
    const { brief, sections, updated_at: updatedAt } = memory.page;
    const parts = sections.map((section) => `
        <h4>${escapeHtml(section.title)}</h4>
        <ul class="facts">${section.items.map((item) => `
            <li>${escapeHtml(item.text)}<small>${escapeHtml(item.source)}${item.confirmed_at ? ` · 最近印证 ${when(item.confirmed_at)}` : ''}</small></li>`).join('')}
        </ul>`);
    return panel(
        '她眼里的你',
        '画像随记忆整理更新。每条标出来源与最近印证时间，近期安排读取你当前的 Pendo 记录。',
        (updatedAt ? `<p class="note">画像更新于 ${when(updatedAt)}</p>` : '')
            + (brief ? `<p class="note multiline">${escapeHtml(brief)}</p>` : '')
            + listOf(parts, '还没有。'),
    );
}

function render() {
    page.innerHTML = `
        <header class="page-header">
            <div>
                <span class="eyebrow"><i></i>XIAOQING</span>
                <h2>小青</h2>
                <p>她替你办的事、等你点头的事、你的主动素材账本和她记着的关于你的事。</p>
            </div>
        </header>
        <div class="columns">
            <div>${agentPanels(overview.agent)}</div>
            <div>${ledgerPanel(overview.ledger)}${memoryPanel(overview.memory)}</div>
        </div>`;
    page.querySelector('.switch input').onchange = (event) => {
        const enabled = event.target.checked;
        void act(() => request('api/ledger', 'PUT', { enabled }), () => (enabled ? '账本打开了' : '账本关上了'));
    };
}

async function load() {
    if (!overview) page.innerHTML = '<p class="empty">正在加载…</p>';
    try {
        overview = await request('api/overview');
        render();
    } catch (error) {
        if (error.status === 401) {
            showLogin('登录已失效，请重新登录');
            return;
        }
        page.innerHTML = `
            <section class="panel">
                <h3>加载失败</h3>
                <p>${escapeHtml(error.message)}</p>
                <button class="btn btn-primary" type="button" data-action="reload">重新加载</button>
            </section>`;
    }
}

/* 操作 */

function tell(text, failed = false) {
    clearTimeout(noticeTimer);
    notice.textContent = text;
    notice.classList.toggle('failed', failed);
    notice.hidden = false;
    noticeTimer   = setTimeout(() => { notice.hidden = true; }, 5000);
}

function confirmed(title, text, label) {
    document.getElementById('confirm-title').textContent = title;
    document.getElementById('confirm-text').textContent  = text;
    document.getElementById('confirm-ok').textContent    = label;
    dialog.returnValue = '';
    dialog.showModal();
    return new Promise((resolve) => {
        dialog.onclose = () => resolve(dialog.returnValue === 'ok');
    });
}

// 同一时刻只做一件，做完重新取一次。
async function act(run, message) {
    if (busy) return;
    busy = true;
    render();
    try {
        tell(message(await run()));
    } catch (error) {
        tell(error.message, true);
    }
    busy = false;
    await load();
}

page.onclick = async (event) => {
    const { action, id } = event.target.closest('[data-action]')?.dataset ?? {};
    if (action === 'reload') await load();
    if (action === 'approve' || action === 'reject') {
        const approve = action === 'approve';
        const item    = overview.agent.approvals.find((entry) => entry.id === id);
        if (approve && !(await confirmed('照原样执行？', item.what, '同意'))) return;
        await act(() => request(`api/approvals/${id}`, 'POST', { approve }), (result) => (result.text || '好了').slice(0, 200));
    }
    if (action === 'cancel') {
        const entry = overview.agent.schedules.find((schedule) => schedule.id === id);
        if (!(await confirmed('删除定时任务？', entry.task, '删除'))) return;
        await act(() => request(`api/schedules/${id}`, 'DELETE'), () => '删掉了');
    }
};

logout.onclick = async () => {
    try {
        await request('../session', 'DELETE');
        showLogin();
    } catch (error) {
        if (error.status === 401) showLogin();
        else tell(error.message, true);
    }
};

try {
    await openSession(await request('../session'));
} catch (error) {
    // 第一次来或会话自然过期时直接显示登录框
    showLogin(error.status === 401 ? '' : error.message);
}
