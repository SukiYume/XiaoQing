/** Pendo Web 的 hash 路由注册、页面生命周期和路由订阅边界。 */

import { errorMessage } from './utils/format.js';
import { escapeHtml } from './utils/ui.js';
import { fetchUserTimeZone } from './utils/timezone.js';

const routes               = new Map();
const routeChangeCallbacks = new Set();

let contentEl           = null;
let currentLifecycle    = null;
let requestedNavigation = 0;

export function registerRoute(path, loader) {
    routes.set(path, loader);
}

export function navigate(path) {
    window.location.hash = `#/${path}`;
}

export function getParams() {
    const hash       = window.location.hash.replace(/^#\/?/, '');
    const queryIndex = hash.indexOf('?');
    const path       = queryIndex >= 0 ? hash.slice(0, queryIndex) : hash;
    const params     = new URLSearchParams(queryIndex >= 0 ? hash.slice(queryIndex + 1) : '');
    return { path: path || 'dashboard', params };
}

function destroyLifecycle(lifecycle) {
    if (!lifecycle || lifecycle.destroyed) return;
    lifecycle.destroyed = true;

    if (typeof lifecycle.page?.destroy !== 'function') return;
    try {
        lifecycle.page.destroy();
    } catch (cause) {
        console.error('Pendo Web 页面清理失败:', cause);
    }
}

async function loadRoute({ path, params }, navigationId) {
    const loader = routes.get(path);
    if (!loader) {
        contentEl.innerHTML = '<div class="empty empty-state"><p>页面不存在</p></div>';
        return;
    }

    let lifecycle = null;
    try {
        if (path !== 'settings') await fetchUserTimeZone();
        if (navigationId !== requestedNavigation) return;
        const page = await loader();
        if (navigationId !== requestedNavigation) return;

        lifecycle = { page, destroyed: false };
        currentLifecycle = lifecycle;
        const pageRoot = document.createElement('div');
        pageRoot.className = 'route-page';
        pageRoot.dataset.module = path;
        contentEl.replaceChildren(pageRoot);
        await page.onRouteEnter?.(params);
        if (navigationId !== requestedNavigation) return;
        await page.render?.(pageRoot);

        if (navigationId !== requestedNavigation) {
            if (currentLifecycle === lifecycle) currentLifecycle = null;
            destroyLifecycle(lifecycle);
        }
    } catch (cause) {
        if (navigationId !== requestedNavigation) {
            destroyLifecycle(lifecycle);
            return;
        }

        console.error('Pendo Web 页面加载失败:', cause);
        if (currentLifecycle === lifecycle) currentLifecycle = null;
        destroyLifecycle(lifecycle);
        contentEl.innerHTML = `<div class="empty error-state"><p>加载失败：${escapeHtml(errorMessage(cause))}</p><button type="button" class="btn btn-primary" id="route-retry">重新加载</button></div>`;
        const retry = contentEl.querySelector?.('#route-retry');
        if (retry) retry.onclick = queueCurrentRoute;
    }
}

function queueCurrentRoute() {
    const navigationId = ++requestedNavigation;
    const route        = getParams();

    // 新导航立即独立加载。旧请求只能写入已移出的页面容器。
    const previous   = currentLifecycle;
    currentLifecycle = null;
    destroyLifecycle(previous);
    contentEl.innerHTML = '<div class="empty empty-state"><p>加载中…</p></div>';

    return loadRoute(route, navigationId);
}

window.addEventListener('hashchange', () => {
    const path = getParams().path;
    routeChangeCallbacks.forEach((callback) => callback(path));
    if (contentEl) return queueCurrentRoute();
});

export async function init(container) {
    contentEl = container;
    await queueCurrentRoute();
}

/** 订阅路由变化，订阅时立即以当前路径调用一次。 */
export function onRouteChange(callback) {
    routeChangeCallbacks.add(callback);
    callback(getParams().path);
    return () => routeChangeCallbacks.delete(callback);
}
