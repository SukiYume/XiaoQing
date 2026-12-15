/** Pendo Web 的同源请求、会话与下载边界。 */

const SAFE_METHODS              = new Set(['GET', 'HEAD', 'OPTIONS']);
const DEFAULT_DOWNLOAD_FILENAME = 'download.bin';

// CSRF 令牌只保存在当前页面内存中，任何会话失效都会立即清空。
let csrfToken              = '';
let sessionOwnerId         = '';
let sessionSites           = [];
let sessionPath            = '';
let sessionExpiredNotified = false;

function formatErrorDetail(detail) {
    if (Array.isArray(detail)) {
        return detail.map(formatErrorDetail).filter(Boolean).join('；');
    }
    if (detail && typeof detail === 'object') {
        return formatErrorDetail(detail.msg ?? detail.message ?? detail.detail ?? '');
    }
    return detail == null ? '' : String(detail);
}

function isRead(options) {
    return SAFE_METHODS.has(options.method ?? 'GET');
}

// 响应体里的错误说明，取 message，其次 detail。
function errorText(data, fallback) {
    return formatErrorDetail(data?.message) || formatErrorDetail(data?.detail) || fallback;
}

function sessionHeaders(options) {
    const headers = new Headers(options.headers);
    if (typeof options.body === 'string' && !headers.has('Content-Type')) {
        headers.set('Content-Type', 'application/json');
    }
    if (!isRead(options) && csrfToken) {
        headers.set('X-CSRF-Token', csrfToken);
    }
    return headers;
}

const READ_TIMEOUT_MS = 20000;

// 读取期限覆盖响应头和响应体：服务器发完响应头后停住正文，页面也不会一直停在加载中。
// 写操作不设期限，结果未知时不能自动重试或当作失败。
async function withReadDeadline(options, run) {
    const controller = new AbortController();
    if (!isRead(options)) return run(controller.signal);
    let timer     = null;
    const expired = new Promise((_, reject) => {
        timer = setTimeout(() => {
            controller.abort();
            reject(new Error('请求超时，请重试'));
        }, READ_TIMEOUT_MS);
    });
    const work = Promise.resolve().then(() => run(controller.signal));
    try {
        return await Promise.race([work, expired]);
    } finally {
        clearTimeout(timer);
    }
}

async function fetchApi(path, options = {}, consume = (res) => res) {
    return withReadDeadline(options, async (signal) => {
        let res;
        try {
            res = await fetch(`api${path}`, {
                ...options,
                signal: options.signal || signal,
                headers: sessionHeaders(options),
                credentials: 'same-origin',
            });
        } catch (error) {
            if (signal.aborted) throw new Error('请求超时，请重试');
            throw error;
        }
        checkSession(res);
        return consume(res);
    });
}

function checkSession(res) {
    if (res.status === 401) {
        csrfToken = '';
        if (sessionOwnerId && !sessionExpiredNotified && typeof window !== 'undefined') {
            sessionExpiredNotified = true;
            window.dispatchEvent(new CustomEvent('pendo-session-expired', { detail: { ownerId: sessionOwnerId } }));
        }
        const error = new Error('登录已失效，请重新登录');
        error.status = 401;
        throw error;
    }
}

async function parseErrorResponse(res) {
    try {
        return errorText(await res.json(), 'Request failed');
    } catch {
        return 'Request failed';
    }
}

function request(path, options = {}) {
    return fetchApi(path, options, async (res) => {
        if (!res.ok) {
            throw new Error(await parseErrorResponse(res));
        }

        let data;
        try {
            data = await res.json();
        } catch {
            throw new Error('Request failed');
        }
        if (!data?.ok) {
            throw new Error(errorText(data, 'Request failed'));
        }
        return data;
    });
}

// 优先采用 RFC 5987 的 UTF-8 文件名，再回退到传统 filename 参数。
function downloadFilename(disposition) {
    let filename       = '';
    const encodedMatch = disposition.match(/filename\*\s*=\s*([^;]+)/i);
    if (encodedMatch) {
        const encoded = encodedMatch[1]
            .trim()
            .replace(/^"(.*)"$/, '$1')
            .replace(/^UTF-8'[^']*'/i, '');
        try {
            filename = decodeURIComponent(encoded);
        } catch {
            filename = encoded;
        }
    }

    if (!filename) {
        const quotedMatch = disposition.match(/filename\s*=\s*"((?:\\.|[^"])*)"/i);
        const plainMatch  = disposition.match(/filename\s*=\s*([^;]+)/i);
        filename = quotedMatch?.[1].replace(/\\([\\"])/g, '$1') || plainMatch?.[1].trim() || '';
    }

    filename = filename.replace(/[\\/\u0000-\u001F\u007F]/g, '_').trim();
    return filename && filename !== '.' && filename !== '..' ? filename : DEFAULT_DOWNLOAD_FILENAME;
}

// 自己的账号登录走 Core 的 session，演示空间走 api/demo，两者回答的形式相同。
async function requestSession(path, options, invalidMessage, connectionMessage = invalidMessage) {
    try {
        // 会话读取同样有期限：启动时连接挂起会回到可重试的登录界面，而不是一直空白。
        const [res, data] = await withReadDeadline(options, async (signal) => {
            const response = await fetch(path, {
                ...options,
                signal,
                credentials: 'same-origin',
            });
            return [response, await response.json().catch(() => ({}))];
        });
        if (!res.ok || !data?.ok) {
            csrfToken = '';
            return { ok: false, message: errorText(data, invalidMessage), httpStatus: res.status };
        }
        csrfToken = data.data.csrf_token;
        sessionOwnerId = data.data.owner_id;
        sessionSites = data.data.sites ?? [];
        sessionPath = path;
        sessionExpiredNotified = false;
        return { ok: true, ownerId: sessionOwnerId };
    } catch {
        csrfToken = '';
        return { ok: false, message: connectionMessage, httpStatus: null };
    }
}

export const api = {
    get(path, params) {
        const query = new URLSearchParams(params || {}).toString();
        return request(query ? `${path}?${query}` : path);
    },
    post(path, body) {
        return request(path, { method: 'POST', body: JSON.stringify(body) });
    },
    put(path, body) {
        return request(path, { method: 'PUT', body: JSON.stringify(body) });
    },
    delete(path) {
        return request(path, { method: 'DELETE' });
    },
};

export function apiUpload(path, body, headers) {
    return request(path, { method: 'POST', body, headers });
}

export async function apiDownload(path, body) {
    const options = { method: 'POST', body: JSON.stringify(body) };
    const res     = await fetchApi(path, options);
    if (!res.ok) {
        throw new Error(await parseErrorResponse(res));
    }

    const blob        = await res.blob();
    const disposition = res.headers.get('content-disposition') || '';
    return { blob, filename: downloadFilename(disposition) };
}

export async function getSession() {
    const session = await requestSession('session', {}, '登录已失效', '无法连接到 Web 服务');
    return session.httpStatus === 401 ? requestSession('api/demo', {}, '登录已失效', '无法连接到 Web 服务') : session;
}

/** 同一个登录能去的其他页面：``path`` 是相对 Pendo 的地址，``route`` 是它在侧栏里的路由名。 */
export function otherSites() {
    return sessionSites.filter(({ path }) => path).map((site) => ({ ...site, route: site.path.replace(/\/$/, '') }));
}

export function exchangeLoginCode(code) {
    return requestSession(
        'session',
        {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ code }),
        },
        '登录码无效或已失效',
        '无法连接到 Web 服务',
    );
}

export function createDemoSession() {
    return requestSession(
        'api/demo',
        {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
        },
        '无法创建演示空间',
    );
}

export async function logout() {
    // 网络失败保留令牌，用户可以恢复连接后直接重试。
    const response = await fetch(sessionPath, { method: 'DELETE', headers: { 'X-CSRF-Token': csrfToken } });
    if (!response.ok && response.status !== 401) throw new Error(await parseErrorResponse(response));
    csrfToken = '';
    sessionOwnerId = '';
}
