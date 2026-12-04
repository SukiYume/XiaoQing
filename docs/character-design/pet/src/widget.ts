// 通用网页 Live2D 挂件轻量化入口（<xiaoqing-pet>）：
// 零 Cubism 顶层依赖（约 27 KB）；展开时按序懒加载 live2dcubismcore.min.js 与 xiaoqing-pet-runtime.js。
// 支持一行 <script src=".../xiaoqing-pet.js" defer></script> 自动挂载，也支持手动放置 <xiaoqing-pet> 标签。

import type { PetRuntime, RuntimeFactory } from './widget-runtime';

type Edition  = 'chibi' | 'chibi-summer' | 'standard' | 'standard-summer';
type LazyMode = 'idle' | 'click' | 'eager';
type Position = 'bottom-right' | 'bottom-left';
type Theme    = 'auto' | 'dark' | 'light';

const EDITIONS: readonly Edition[] = ['chibi', 'chibi-summer', 'standard', 'standard-summer'];

function isEdition(value: string | null | undefined): value is Edition {
  return Boolean(value && (EDITIONS as readonly string[]).includes(value));
}

interface SavedPrefs {
  collapsed?: boolean;
  edition?  : Edition;
  x?        : number | null;
  y?        : number | null;
  bx?       : number | null;
  by?       : number | null;
}

export interface WidgetMountOptions {
  base?    : string;
  edition? : Edition;
  model?   : string;
  frame?   : string;
  size?    : number;
  position?: Position;
  lazy?    : LazyMode;
  theme?   : Theme;
  greeting?: string;
  quiet?   : boolean;
}

const TAG_NAME     = 'xiaoqing-pet';
const STORAGE_KEY  = 'xiaoqing-web-pet';
const VIEWPORT_PAD = 16;
const DEFAULT_SIZE = 280;
const MIN_SIZE     = 160;
const MAX_SIZE     = 520;
const MOBILE_WIDTH = 768;
const MAX_DPR      = 2;
const BUBBLE_MS    = 4200;
const HIT_INTERVAL = 50;

const TAP_LINES: Record<string, string[]> = {
  Head: ['嗯？找我有事吗？', '别一直揉呆毛啦，会翘起来的。', '顺便看一眼今晚的天气吧？'],
  Body: ['哇，别突然戳人啊！', '差点把观测本掉地上了。', '有事直说就好，别吓我啦。'],
  Wake: ['唔……我刚才没睡着，在闭眼记星图。', '醒了醒了，有什么新发现？'],
};

const STYLES = `
:host {
  all: initial;
  color-scheme: dark;
  --xq-bg: rgba(22, 26, 44, 0.90);
  --xq-panel: rgba(24, 28, 48, 0.96);
  --xq-chip: rgba(255, 255, 255, 0.045);
  --xq-chip-border: rgba(164, 168, 206, 0.16);
  --xq-border: rgba(154, 158, 198, 0.30);
  --xq-text: #f2eee6;
  --xq-muted: #98a0be;
  --xq-accent: #ffda88;
  --xq-accent-bg: rgba(255, 218, 136, 0.14);
  --xq-hover: rgba(255, 255, 255, 0.09);
  --xq-shadow: 0 14px 36px rgba(6, 8, 18, 0.48);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
  color: var(--xq-text);
}
:host([data-resolved-theme="light"]) {
  color-scheme: light;
  --xq-bg: rgba(255, 252, 246, 0.94);
  --xq-panel: rgba(255, 253, 249, 0.97);
  --xq-chip: rgba(34, 42, 68, 0.04);
  --xq-chip-border: rgba(74, 86, 120, 0.14);
  --xq-border: rgba(84, 96, 130, 0.24);
  --xq-text: #22273a;
  --xq-muted: #68728c;
  --xq-accent: #445f8c;
  --xq-accent-bg: rgba(68, 95, 140, 0.12);
  --xq-hover: rgba(68, 95, 140, 0.08);
  --xq-shadow: 0 14px 36px rgba(28, 34, 56, 0.16);
}
.root {
  position: fixed;
  z-index: 2147483000;
  pointer-events: none;
  user-select: none;
  -webkit-user-select: none;
}
.stage {
  position: relative;
  display: block;
  pointer-events: none;
}
.stage[hidden], .badge[hidden], .bubble[hidden], .menu[hidden] {
  display: none;
}
canvas {
  display: block;
  width: 100%;
  height: 100%;
  pointer-events: none;
  touch-action: none;
}
canvas.hit {
  pointer-events: auto;
  cursor: grab;
}
canvas.dragging {
  pointer-events: auto;
  cursor: grabbing;
}
.tools {
  position: absolute;
  top: 6px;
  right: 6px;
  display: flex;
  gap: 4px;
  opacity: 0;
  transform: translateY(-2px);
  transition: opacity 0.16s ease, transform 0.16s ease;
  pointer-events: none;
}
.stage.active .tools, .tools:hover, .tools:focus-within {
  opacity: 1;
  transform: translateY(0);
  pointer-events: auto;
}
.tool-btn {
  width: 26px;
  height: 26px;
  border: 1px solid var(--xq-border);
  border-radius: 999px;
  background: var(--xq-bg);
  color: var(--xq-text);
  box-shadow: var(--xq-shadow);
  backdrop-filter: blur(8px);
  font: 600 13px/1 inherit;
  display: grid;
  place-items: center;
  cursor: pointer;
  padding: 0;
  transition: border-color 0.14s ease, color 0.14s ease;
}
.tool-btn:hover {
  border-color: var(--xq-accent);
  color: var(--xq-accent);
}
.bubble {
  position: absolute;
  bottom: calc(100% + 4px);
  left: 50%;
  transform: translateX(-50%);
  width: max-content;
  min-width: 112px;
  max-width: 236px;
  padding: 8px 12px;
  border: 1px solid var(--xq-border);
  border-radius: 12px;
  background: var(--xq-panel);
  color: var(--xq-text);
  box-shadow: var(--xq-shadow);
  backdrop-filter: blur(10px);
  font-size: 12.5px;
  line-height: 1.5;
  text-align: left;
  white-space: normal;
  word-break: break-word;
  pointer-events: auto;
  cursor: pointer;
}
.bubble::after {
  content: "";
  position: absolute;
  left: 50%;
  top: 100%;
  transform: translateX(-50%);
  border: 6px solid transparent;
  border-top-color: var(--xq-panel);
}
.bubble.align-right { left: auto; right: 4px; transform: none; }
.bubble.align-right::after { left: auto; right: 26px; transform: none; }
.bubble.align-left { left: 4px; transform: none; }
.bubble.align-left::after { left: 26px; transform: none; }
.bubble.below { bottom: auto; top: calc(100% + 6px); }
.bubble.below::after { top: auto; bottom: 100%; border-top-color: transparent; border-bottom-color: var(--xq-panel); }
.badge {
  position: relative;
  box-sizing: border-box;
  width: 48px;
  height: 48px;
  border-radius: 999px;
  border: 1.5px solid var(--xq-border);
  background: var(--xq-panel);
  color: var(--xq-text);
  box-shadow: var(--xq-shadow);
  backdrop-filter: blur(8px);
  padding: 0;
  overflow: hidden;
  display: grid;
  place-items: center;
  cursor: grab;
  pointer-events: auto;
  touch-action: none;
  transition: transform 0.16s ease, border-color 0.16s ease;
}
.badge:hover { transform: translateY(-2px) scale(1.04); border-color: var(--xq-accent); }
.badge.dragging { cursor: grabbing; transition: none; transform: none; }
.badge img { width: 100%; height: 100%; object-fit: cover; display: block; pointer-events: none; }
.badge .fallback { font-size: 16px; font-weight: 700; color: var(--xq-accent); }
.menu {
  position: fixed;
  z-index: 2147483001;
  width: 248px;
  max-height: calc(100vh - 24px);
  display: flex;
  flex-direction: column;
  border: 1px solid var(--xq-border);
  border-radius: 14px;
  background: var(--xq-panel);
  color: var(--xq-text);
  box-shadow: var(--xq-shadow), inset 0 1px 0 rgba(255, 255, 255, 0.06);
  backdrop-filter: blur(14px);
  pointer-events: auto;
  overflow: hidden;
  font-size: 12px;
}
.menu-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 12px 8px;
  border-bottom: 1px solid var(--xq-chip-border);
}
.menu-brand {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-weight: 600;
  font-size: 12.5px;
  letter-spacing: 0.02em;
}
.menu-star {
  color: var(--xq-accent);
  font-size: 12px;
}
.seg {
  display: inline-flex;
  padding: 2px;
  border-radius: 8px;
  background: var(--xq-chip);
  border: 1px solid var(--xq-chip-border);
  gap: 2px;
}
.seg button {
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--xq-muted);
  font: inherit;
  font-size: 11px;
  padding: 3px 8px;
  cursor: pointer;
  transition: background 0.14s ease, color 0.14s ease;
}
.seg button.active {
  background: var(--xq-accent-bg);
  color: var(--xq-accent);
  font-weight: 600;
}
.menu-tabs {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 4px;
  padding: 8px 10px 4px;
}
.menu-tab {
  border: 1px solid transparent;
  border-radius: 8px;
  background: transparent;
  color: var(--xq-muted);
  font: inherit;
  font-size: 12px;
  font-weight: 500;
  padding: 5px 0;
  cursor: pointer;
  transition: background 0.14s ease, color 0.14s ease, border-color 0.14s ease;
}
.menu-tab:hover {
  color: var(--xq-text);
  background: var(--xq-chip);
}
.menu-tab.active {
  color: var(--xq-accent);
  background: var(--xq-accent-bg);
  border-color: rgba(255, 218, 136, 0.24);
  font-weight: 600;
}
.menu-body {
  padding: 6px 10px 10px;
  overflow-y: auto;
  scrollbar-width: thin;
  scrollbar-color: var(--xq-border) transparent;
}
.menu-body::-webkit-scrollbar { width: 4px; }
.menu-body::-webkit-scrollbar-track { background: transparent; }
.menu-body::-webkit-scrollbar-thumb { background: var(--xq-border); border-radius: 999px; }
.menu-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 5px;
}
.chip {
  border: 1px solid var(--xq-chip-border);
  border-radius: 8px;
  background: var(--xq-chip);
  color: var(--xq-text);
  font: inherit;
  font-size: 11.5px;
  text-align: center;
  padding: 6px 4px;
  cursor: pointer;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  transition: background 0.13s ease, border-color 0.13s ease, color 0.13s ease;
}
.chip:hover {
  background: var(--xq-hover);
  border-color: var(--xq-border);
}
.chip.active {
  background: var(--xq-accent-bg);
  border-color: var(--xq-accent);
  color: var(--xq-accent);
  font-weight: 600;
}
.menu-foot {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  padding: 8px 10px 10px;
  border-top: 1px solid var(--xq-chip-border);
  background: var(--xq-chip);
}
.foot-btn {
  flex: 1 1 auto;
  border: 1px solid var(--xq-chip-border);
  border-radius: 7px;
  background: transparent;
  color: var(--xq-muted);
  font: inherit;
  font-size: 11px;
  padding: 4px 7px;
  cursor: pointer;
  white-space: nowrap;
  transition: background 0.13s ease, color 0.13s ease, border-color 0.13s ease;
}
.foot-btn:hover {
  color: var(--xq-text);
  background: var(--xq-hover);
}
.foot-btn.active {
  color: var(--xq-accent);
  border-color: var(--xq-accent);
  background: var(--xq-accent-bg);
  font-weight: 600;
}
`;

function findScriptElement(): HTMLScriptElement | null {
  if (document.currentScript instanceof HTMLScriptElement) return document.currentScript;
  for (let i = document.scripts.length - 1; i >= 0; i--) {
    const src = document.scripts[i].src;
    if (src && /xiaoqing-pet(\.min)?\.js([?#].*)?$/.test(src)) return document.scripts[i];
  }
  return null;
}

const SCRIPT_EL    = findScriptElement();
const DEFAULT_BASE = SCRIPT_EL?.src ? new URL('./', SCRIPT_EL.src).href : new URL('./', location.href).href;

let runtimePromise: Promise<RuntimeFactory> | null = null;

function loadScript(url: string): Promise<void> {
  return new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.src         = url;
    script.crossOrigin = 'anonymous';
    script.onload      = () => resolve();
    script.onerror     = () => reject(new Error(`无法加载 ${url}`));
    document.head.appendChild(script);
  });
}

// 严格按序加载 Cubism Core WASM → Live2D 渲染运行时（全局只执行一次）。
function ensureRuntime(baseUrl: string): Promise<RuntimeFactory> {
  const win = window as unknown as { Live2DCubismCore?: unknown; __XiaoQingPetRuntime?: RuntimeFactory };
  if (win.__XiaoQingPetRuntime) return Promise.resolve(win.__XiaoQingPetRuntime);
  if (!runtimePromise) {
    runtimePromise = (async () => {
      if (!win.Live2DCubismCore) await loadScript(new URL('live2dcubismcore.min.js', baseUrl).href);
      if (!win.__XiaoQingPetRuntime) await loadScript(new URL('xiaoqing-pet-runtime.js', baseUrl).href);
      if (!win.__XiaoQingPetRuntime) throw new Error('Live2D 运行时未注册');
      return win.__XiaoQingPetRuntime;
    })().catch((err) => { runtimePromise = null; throw err; });
  }
  return runtimePromise;
}

function loadPrefs(): SavedPrefs {
  try { return JSON.parse(localStorage.getItem(STORAGE_KEY) ?? '{}') as SavedPrefs; }
  catch { return {}; }
}

function savePrefs(patch: Partial<SavedPrefs>): void {
  try { localStorage.setItem(STORAGE_KEY, JSON.stringify({ ...loadPrefs(), ...patch })); }
  catch { /* 隐私模式或禁用存储时跳过 */ }
}

function clamp(value: number, low: number, high: number): number {
  return Math.min(high, Math.max(low, value));
}

// 取可见视口尺寸（扣除桌面端滚动条宽度，避免贴右下角被滚动条裁切）。
function viewportSize(): [number, number] {
  return [document.documentElement.clientWidth || window.innerWidth, document.documentElement.clientHeight || window.innerHeight];
}

export class XiaoQingPetElement extends HTMLElement {
  private readonly shadow: ShadowRoot;
  private readonly root  : HTMLDivElement;
  private readonly stage : HTMLDivElement;
  private readonly canvas: HTMLCanvasElement;
  private readonly tools : HTMLDivElement;
  private readonly bubble: HTMLDivElement;
  private readonly badge : HTMLButtonElement;
  private readonly menu  : HTMLDivElement;

  static get observedAttributes(): string[] {
    return ['theme'];
  }

  private gl            : WebGLRenderingContext | null                              = null;
  private runtime       : PetRuntime | null                                         = null;
  private loadedUrl     : string | null                                             = null;
  private loadingUrl    : string | null                                             = null;
  private themeQuery    : MediaQueryList | null                                     = null;
  private lastHitTest   : number                                                    = 0;
  private menuOpen      : boolean                                                   = false;
  private menuTab       : 'motions' | 'expressions'                                 = 'expressions';
  private collapsed     : boolean                                                   = false;
  private loading       : boolean                                                   = false;
  private activeToken   : number                                                    = 0;
  private idleTimer     : number | null                                             = null;
  private idleIsCallback: boolean                                                   = false;
  private bubbleTimer   : number | null                                             = null;
  private hideToolsTimer: number | null                                             = null;
  private pos           : [number, number] | null                                   = null;
  private badgePos      : [number, number] | null                                   = null;
  private stageWidth    : number                                                    = 158;
  private stageHeight   : number                                                    = DEFAULT_SIZE;
  private drag          : { x: number; y: number; moved: boolean; id: number; type: string; target: 'stage' | 'badge' } | null = null;
  private listeners     : AbortController | null                                    = null;
  private readyResolve  : (() => void) | null                                       = null;

  ready: Promise<void>;

  constructor() {
    super();
    this.ready  = new Promise<void>((resolve) => { this.readyResolve = resolve; });
    this.shadow = this.attachShadow({ mode: 'open' });
    this.shadow.innerHTML = `<style>${STYLES}</style>`
      + `<div class="root">`
      +   `<div class="stage" hidden>`
      +     `<div class="bubble" hidden></div>`
      +     `<canvas></canvas>`
      +     `<div class="tools">`
      +       `<button class="tool-btn" type="button" data-act="menu" title="动作与表情">⋯</button>`
      +       `<button class="tool-btn" type="button" data-act="collapse" title="收起小青">−</button>`
      +     `</div>`
      +   `</div>`
      +   `<button class="badge" type="button" hidden title="展开小青"></button>`
      +   `<div class="menu" hidden></div>`
      + `</div>`;

    this.root   = this.shadow.querySelector('.root') as HTMLDivElement;
    this.stage  = this.shadow.querySelector('.stage') as HTMLDivElement;
    this.canvas = this.shadow.querySelector('canvas') as HTMLCanvasElement;
    this.tools  = this.shadow.querySelector('.tools') as HTMLDivElement;
    this.bubble = this.shadow.querySelector('.bubble') as HTMLDivElement;
    this.badge  = this.shadow.querySelector('.badge') as HTMLButtonElement;
    this.menu   = this.shadow.querySelector('.menu') as HTMLDivElement;
  }

  private baseUrl(): string {
    const raw = this.getAttribute('base');
    if (!raw) return DEFAULT_BASE;
    return new URL(raw.endsWith('/') ? raw : `${raw}/`, location.href).href;
  }

  private edition(): Edition {
    const raw = this.getAttribute('edition');
    return isEdition(raw) ? raw : 'chibi';
  }

  private modelUrl(): string {
    const explicit = this.getAttribute('model');
    if (explicit) return new URL(explicit, location.href).href;
    return new URL(`models/${this.edition()}/xiaoqing.model3.json`, this.baseUrl()).href;
  }

  private frameName(): string {
    return this.getAttribute('frame') || 'full';
  }

  private positionMode(): Position {
    return this.getAttribute('position') === 'bottom-left' ? 'bottom-left' : 'bottom-right';
  }

  private lazyMode(): LazyMode {
    const raw = this.getAttribute('lazy');
    if (raw === 'click' || raw === 'eager' || raw === 'idle') return raw;
    return window.innerWidth < MOBILE_WIDTH ? 'click' : 'idle';
  }

  private targetHeight(): number {
    const parsed = Number(this.getAttribute('size'));
    const value  = Number.isFinite(parsed) && parsed > 0 ? parsed : DEFAULT_SIZE;
    const [, vh] = viewportSize();
    return clamp(Math.round(value), MIN_SIZE, Math.min(MAX_SIZE, Math.round(vh * 0.72)));
  }

  private isQuiet(): boolean {
    return this.hasAttribute('quiet') && this.getAttribute('quiet') !== 'false';
  }

  // ── 生命周期 ────────────────────────────────────────────────────────────────────────

  private cancelIdleBoot(): void {
    if (this.idleTimer == null) return;
    if (this.idleIsCallback && 'cancelIdleCallback' in window) window.cancelIdleCallback(this.idleTimer);
    else clearTimeout(this.idleTimer);
    this.idleTimer = null;
  }

  connectedCallback(): void {
    this.cancelIdleBoot();
    this.listeners?.abort();
    this.listeners = new AbortController();
    const { signal } = this.listeners;

    const prefs = loadPrefs();
    if (!this.hasAttribute('edition') && isEdition(prefs.edition)) {
      this.setAttribute('edition', prefs.edition);
    }
    if (typeof prefs.x === 'number' && typeof prefs.y === 'number') this.pos = [prefs.x, prefs.y];
    if (typeof prefs.bx === 'number' && typeof prefs.by === 'number') this.badgePos = [prefs.bx, prefs.by];

    this.applyTheme(signal);
    this.updateBadge();
    this.bindUi(signal);

    const lazy = this.lazyMode();
    if (lazy === 'click' || (lazy === 'idle' && prefs.collapsed === true)) {
      this.setCollapsed(true, false);
      return;
    }

    this.setCollapsed(false, false);
    if (lazy === 'eager') {
      void this.bootModel();
    } else {
      const kick = () => {
        this.idleTimer = null;
        if (!this.isConnected || this.collapsed || this.runtime || this.loading) return;
        void this.bootModel();
      };
      if ('requestIdleCallback' in window) {
        this.idleIsCallback = true;
        this.idleTimer      = window.requestIdleCallback(kick, { timeout: 1200 });
      } else {
        this.idleIsCallback = false;
        this.idleTimer      = window.setTimeout(kick, 450);
      }
    }
  }

  disconnectedCallback(): void {
    ++this.activeToken;
    this.loading    = false;
    this.loadingUrl = null;
    this.drag       = null;
    this.cancelIdleBoot();
    this.closeMenu();
    this.listeners?.abort();
    this.listeners = null;
    this.disposeRuntime();
    if (this.bubbleTimer != null) { clearTimeout(this.bubbleTimer); this.bubbleTimer = null; }
    if (this.hideToolsTimer != null) { clearTimeout(this.hideToolsTimer); this.hideToolsTimer = null; }
  }

  attributeChangedCallback(name: string): void {
    if (name === 'theme') this.syncTheme();
  }

  // ── 对外公共 API ────────────────────────────────────────────────────────────────────

  get isCollapsed(): boolean {
    return this.collapsed;
  }

  say(text: string, durationMs = BUBBLE_MS): void {
    if (this.collapsed || !text) return;
    if (this.bubbleTimer != null) clearTimeout(this.bubbleTimer);
    this.bubble.textContent = text;
    this.bubble.hidden      = false;
    this.alignBubble();
    if (durationMs > 0) {
      this.bubbleTimer = window.setTimeout(() => { this.bubble.hidden = true; this.bubbleTimer = null; }, durationMs);
    }
  }

  setExpression(name: string | null): void {
    this.runtime?.setExpression(name);
  }

  playMotion(group: string, index = 0): boolean {
    return this.runtime ? this.runtime.playMotion(group, index) : false;
  }

  async setEdition(edition: Edition): Promise<void> {
    if (!isEdition(edition)) return;
    this.setAttribute('edition', edition);
    this.removeAttribute('model');
    savePrefs({ edition });
    this.updateBadge();
    const targetUrl = this.modelUrl();
    if (this.collapsed) {
      if (this.loading && this.loadingUrl !== targetUrl) {
        ++this.activeToken;
        this.loading    = false;
        this.loadingUrl = null;
      }
      if (this.runtime && this.loadedUrl !== targetUrl) this.disposeRuntime();
      return;
    }
    await this.bootModel();
  }

  expand(): void {
    if (!this.collapsed) return;
    this.setCollapsed(false, true);
    const targetUrl = this.modelUrl();
    if (this.runtime && this.loadedUrl === targetUrl) {
      this.runtime.start();
    } else if (!this.loading || this.loadingUrl !== targetUrl) {
      void this.bootModel();
    }
    this.dispatchEvent(new CustomEvent('xiaoqing-pet:expand', { bubbles: true, composed: true }));
  }

  collapse(): void {
    if (this.collapsed) return;
    this.closeMenu();
    this.bubble.hidden = true;
    this.setCollapsed(true, true);
    this.runtime?.stop();
    this.dispatchEvent(new CustomEvent('xiaoqing-pet:collapse', { bubbles: true, composed: true }));
  }

  resetPosition(): void {
    this.pos      = null;
    this.badgePos = null;
    savePrefs({ x: null, y: null, bx: null, by: null });
    this.placeRoot();
  }

  // ── 主题、定位与事件绑定 ────────────────────────────────────────────────────────────

  private syncTheme(): void {
    const mode     = (this.getAttribute('theme') as Theme | null) ?? 'auto';
    const light    = this.themeQuery?.matches ?? window.matchMedia('(prefers-color-scheme: light)').matches;
    const resolved = mode === 'dark' || mode === 'light' ? mode : (light ? 'light' : 'dark');
    this.setAttribute('data-resolved-theme', resolved);
  }

  private applyTheme(signal: AbortSignal): void {
    this.themeQuery = window.matchMedia('(prefers-color-scheme: light)');
    this.syncTheme();
    this.themeQuery.addEventListener('change', () => this.syncTheme(), { signal });
  }

  private updateBadge(): void {
    const iconUrl = new URL(`models/${this.edition()}/icon.webp`, this.baseUrl()).href;
    this.badge.innerHTML = '';
    const img = document.createElement('img');
    img.src         = iconUrl;
    img.alt         = '小青';
    img.draggable   = false;
    img.crossOrigin = 'anonymous';
    img.onerror     = () => { this.badge.innerHTML = '<span class="fallback">青</span>'; };
    this.badge.appendChild(img);
  }

  private setCollapsed(value: boolean, persist: boolean): void {
    this.collapsed    = value;
    this.stage.hidden = value;
    this.badge.hidden = !value;
    if (persist) savePrefs({ collapsed: value });
    this.placeRoot();
  }

  private placeRoot(): void {
    const [vw, vh] = viewportSize();
    const width    = this.collapsed ? 48 : this.stageWidth;
    const height   = this.collapsed ? 48 : this.stageHeight;
    const saved    = this.collapsed ? this.badgePos : this.pos;

    this.root.style.width  = `${width}px`;
    this.root.style.height = `${height}px`;
    if (saved) {
      const maxX = Math.max(VIEWPORT_PAD, vw - width - VIEWPORT_PAD);
      const maxY = Math.max(VIEWPORT_PAD, vh - height - VIEWPORT_PAD);
      const x    = clamp(saved[0], VIEWPORT_PAD, maxX);
      const y    = clamp(saved[1], VIEWPORT_PAD, maxY);
      if (this.collapsed) this.badgePos = [x, y];
      else this.pos = [x, y];
      this.root.style.left   = `${Math.round(x)}px`;
      this.root.style.right  = 'auto';
      this.root.style.top    = `${Math.round(y)}px`;
      this.root.style.bottom = 'auto';
    } else {
      const isLeft = this.positionMode() === 'bottom-left';
      this.root.style.left   = isLeft ? `${VIEWPORT_PAD}px` : 'auto';
      this.root.style.right  = isLeft ? 'auto' : `${VIEWPORT_PAD}px`;
      this.root.style.top    = 'auto';
      this.root.style.bottom = `${VIEWPORT_PAD}px`;
    }
    if (!this.bubble.hidden) this.alignBubble();
  }

  private alignBubble(): void {
    const [vw] = viewportSize();
    const rect = this.stage.getBoundingClientRect();
    this.bubble.classList.remove('align-left', 'align-right', 'below');
    if (rect.left < 110) this.bubble.classList.add('align-left');
    else if (vw - rect.right < 110) this.bubble.classList.add('align-right');
    if (rect.top < 72) this.bubble.classList.add('below');
  }

  private syncCanvasSize(aspect = 0.54): void {
    const height = this.targetHeight();
    this.stageHeight        = height;
    this.stageWidth         = Math.round(height * aspect * 1.06);
    this.stage.style.width  = `${this.stageWidth}px`;
    this.stage.style.height = `${this.stageHeight}px`;
    const dpr = Math.min(MAX_DPR, window.devicePixelRatio || 1);
    this.canvas.width  = Math.round(this.stageWidth * dpr);
    this.canvas.height = Math.round(this.stageHeight * dpr);
  }

  private bindUi(signal: AbortSignal): void {
    // 键盘触发（detail === 0）直接展开；指针点击与拖拽由下方 pointer 事件统一区分。
    this.badge.addEventListener('click', (event) => { if (event.detail === 0) this.expand(); }, { signal });
    this.badge.addEventListener('pointerdown', (event) => {
      if (!this.collapsed || !event.isPrimary) return;
      if (event.pointerType === 'mouse' && event.button !== 0) return;
      event.preventDefault();
      event.stopPropagation();
      this.drag = { x: event.clientX, y: event.clientY, moved: false, id: event.pointerId, type: event.pointerType, target: 'badge' };
      this.badge.classList.add('dragging');
      try { this.badge.setPointerCapture(event.pointerId); } catch { /* 合成事件 */ }
    }, { signal });
    this.bubble.addEventListener('click', () => { this.bubble.hidden = true; }, { signal });

    this.tools.addEventListener('click', (event) => {
      const btn = (event.target as HTMLElement | null)?.closest('button[data-act]');
      const act = btn?.getAttribute('data-act');
      if (act === 'collapse') this.collapse();
      else if (act === 'menu') {
        if (this.menuOpen) this.closeMenu();
        else this.openMenuBesideStage();
      }
    }, { signal });

    const isUiEvent = (event: Event): boolean => {
      const path = event.composedPath();
      return path.includes(this.tools) || path.includes(this.menu) || path.includes(this.bubble) || path.includes(this.badge);
    };

    const showTools = (autoHideMs?: number): void => {
      if (this.hideToolsTimer != null) { clearTimeout(this.hideToolsTimer); this.hideToolsTimer = null; }
      this.stage.classList.add('active');
      if (autoHideMs != null) {
        this.hideToolsTimer = window.setTimeout(() => {
          this.hideToolsTimer = null;
          if (!this.menuOpen) this.stage.classList.remove('active');
        }, autoHideMs);
      }
    };

    // 透明区域穿透：拖拽阶段优先处理（展开角色与收起头像胶囊共用），其余仅鼠标悬停在人物像素上时拦截。
    window.addEventListener('pointermove', (event) => {
      if (this.drag) {
        if (event.pointerId !== this.drag.id) return;
        const dx = event.clientX - this.drag.x;
        const dy = event.clientY - this.drag.y;
        if (this.drag.moved || Math.hypot(dx, dy) > 4) {
          this.drag.moved = true;
          const cur  = this.root.getBoundingClientRect();
          const next = [cur.left + dx, cur.top + dy] as [number, number];
          if (this.drag.target === 'badge') this.badgePos = next;
          else this.pos = next;
          this.drag.x = event.clientX;
          this.drag.y = event.clientY;
          this.placeRoot();
        }
        return;
      }
      if (this.collapsed || !this.runtime) return;
      if (event.pointerType !== 'mouse') return;
      const now = performance.now();
      if (now - this.lastHitTest < HIT_INTERVAL) return;
      this.lastHitTest = now;
      const hit = this.runtime.isDrawnAt(event.clientX, event.clientY);
      this.canvas.classList.toggle('hit', hit);
      const tRect     = this.tools.getBoundingClientRect();
      const overTools = tRect.width > 0
        && event.clientX >= tRect.left - 8 && event.clientX <= tRect.right + 8
        && event.clientY >= tRect.top - 8 && event.clientY <= tRect.bottom + 8;
      if (hit || overTools || this.menuOpen) {
        showTools();
      } else if (this.hideToolsTimer == null) {
        this.hideToolsTimer = window.setTimeout(() => {
          this.hideToolsTimer = null;
          if (!this.menuOpen) this.stage.classList.remove('active');
        }, 380);
      }
    }, { signal });

    // 捕获阶段判定命中：触屏首次点按与无悬停点击直接作用于人物，透明区域仍完全穿透到宿主元素。
    window.addEventListener('pointerdown', (event) => {
      if (this.collapsed || !this.runtime || !event.isPrimary) return;
      if (event.pointerType === 'mouse' && event.button !== 0) return;
      if (isUiEvent(event) || !this.runtime.isDrawnAt(event.clientX, event.clientY)) return;
      event.preventDefault();
      event.stopPropagation();
      this.closeMenu();
      this.drag = { x: event.clientX, y: event.clientY, moved: false, id: event.pointerId, type: event.pointerType, target: 'stage' };
      this.canvas.classList.add('dragging');
      if (event.pointerType === 'mouse') this.canvas.classList.add('hit');
      try { this.canvas.setPointerCapture(event.pointerId); } catch { /* 合成事件 */ }
    }, { capture: true, signal });

    window.addEventListener('touchstart', (event) => {
      if (this.collapsed || !this.runtime || isUiEvent(event)) return;
      const touch = event.changedTouches[0];
      if (!touch || !this.runtime.isDrawnAt(touch.clientX, touch.clientY)) return;
      event.preventDefault();
      event.stopPropagation();
    }, { capture: true, passive: false, signal });

    const finishDrag = (event: PointerEvent, allowClick: boolean) => {
      if (!this.drag || event.pointerId !== this.drag.id) return;
      const { moved, type, target } = this.drag;
      this.drag = null;
      if (target === 'badge') {
        this.badge.classList.remove('dragging');
        try { this.badge.releasePointerCapture(event.pointerId); } catch { /* 已释放 */ }
        if (moved) {
          if (this.badgePos) savePrefs({ bx: Math.round(this.badgePos[0]), by: Math.round(this.badgePos[1]) });
        } else if (allowClick) {
          this.expand();
        }
        return;
      }
      this.canvas.classList.remove('dragging');
      if (type !== 'mouse') this.canvas.classList.remove('hit');
      try { this.canvas.releasePointerCapture(event.pointerId); } catch { /* 已释放 */ }
      if (moved) {
        if (this.pos) savePrefs({ x: Math.round(this.pos[0]), y: Math.round(this.pos[1]) });
      } else if (allowClick && this.runtime) {
        if (type !== 'mouse') showTools(2400);
        const area = this.runtime.onClick(event.clientX, event.clientY);
        if (area) this.handleTap(area);
      }
    };
    window.addEventListener('pointerup', (event) => {
      if (!this.drag || event.pointerId !== this.drag.id) return;
      if (event.pointerType === 'mouse' && event.button !== 0) return;
      event.stopPropagation();
      finishDrag(event, true);
    }, { capture: true, signal });
    window.addEventListener('pointercancel', (event) => finishDrag(event, false), { capture: true, signal });

    this.canvas.addEventListener('contextmenu', (event) => {
      if (!this.runtime?.isDrawnAt(event.clientX, event.clientY)) return;
      event.preventDefault();
      this.openMenuBesideStage();
    }, { signal });

    window.addEventListener('pointerdown', (event) => {
      if (!this.menuOpen) return;
      if (!event.composedPath().includes(this.menu) && !event.composedPath().includes(this.tools)) this.closeMenu();
    }, { signal });
    window.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && this.menuOpen) this.closeMenu();
    }, { signal });
    window.addEventListener('resize', () => {
      this.syncCanvasSize(this.runtime?.frameAspect());
      this.placeRoot();
    }, { signal });
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) this.runtime?.stop();
      else if (this.runtime && !this.collapsed) this.runtime.start();
    }, { signal });

    this.canvas.addEventListener('webglcontextlost', (event) => {
      event.preventDefault();
      this.runtime?.stop();
    }, { signal });
    this.canvas.addEventListener('webglcontextrestored', () => {
      const current = this.runtime;
      if (!current || !this.isConnected) return;
      const shaderUrl = new URL('shaders/', this.baseUrl()).href;
      void current.restoreContext(shaderUrl).then(() => {
        if (this.isConnected && this.runtime === current && !this.collapsed && !document.hidden) current.start();
      });
    }, { signal });
  }

  private handleTap(area: string): void {
    const event = new CustomEvent('xiaoqing-pet:tap', {
      detail    : { area },
      bubbles   : true,
      composed  : true,
      cancelable: true,
    });
    if (!this.dispatchEvent(event) || this.isQuiet()) return;
    const pool = TAP_LINES[area];
    if (pool?.length) this.say(pool[Math.floor(Math.random() * pool.length)], 3200);
  }

  // ── 懒加载运行时与模型 ──────────────────────────────────────────────────────────────

  private async bootModel(): Promise<void> {
    if (!this.isConnected) return;
    const token         = ++this.activeToken;
    const targetUrl     = this.modelUrl();
    const targetEdition = this.edition();
    this.loading    = true;
    this.loadingUrl = targetUrl;
    try {
      const factory = await ensureRuntime(this.baseUrl());
      if (token !== this.activeToken || !this.isConnected) return;

      if (!this.gl) {
        this.gl = this.canvas.getContext('webgl', {
          alpha                : true,
          premultipliedAlpha   : true,
          preserveDrawingBuffer: false,
          antialias            : true,
        });
      }
      if (!this.gl) throw new Error('WebGL 不可用');

      this.syncCanvasSize();
      const shaderUrl = new URL('shaders/', this.baseUrl()).href;
      const next = await factory.create(this.canvas, this.gl, targetUrl, shaderUrl, this.frameName());
      if (token !== this.activeToken || !this.isConnected) { next.dispose(); return; }

      this.disposeRuntime();
      this.runtime    = next;
      this.loadedUrl  = targetUrl;
      this.loading    = false;
      this.loadingUrl = null;
      this.syncCanvasSize(next.frameAspect());
      this.placeRoot();
      this.readyResolve?.();
      this.readyResolve = null;

      this.dispatchEvent(new CustomEvent('xiaoqing-pet:ready', {
        detail  : { edition: targetEdition },
        bubbles : true,
        composed: true,
      }));

      const greeting = this.getAttribute('greeting');
      if (greeting) this.say(greeting, BUBBLE_MS);
      if (!this.collapsed && !document.hidden) next.start();
    } catch (error) {
      if (token !== this.activeToken || !this.isConnected) return;
      this.loading    = false;
      this.loadingUrl = null;
      console.warn('[xiaoqing-pet] 模型初始化失败，已静默收起：', error);
      this.setCollapsed(true, false);
    }
  }

  private disposeRuntime(): void {
    this.runtime?.dispose();
    this.runtime   = null;
    this.loadedUrl = null;
  }

  // ── Shadow DOM 分页控制面板 ─────────────────────────────────────────────────────────

  private openMenuBesideStage(): void {
    if (!this.runtime) return;
    this.renderMenu();
    this.menu.hidden = false;
    this.menuOpen    = true;
    this.stage.classList.add('active');
    this.positionMenu();
  }

  private positionMenu(): void {
    const [vw, vh] = viewportSize();
    const sRect    = this.stage.getBoundingClientRect();
    const mRect    = this.menu.getBoundingClientRect();
    const putRight = sRect.left < mRect.width + VIEWPORT_PAD * 2;
    const rawLeft  = putRight ? sRect.right + 10 : sRect.left - mRect.width - 10;
    const rawTop   = sRect.bottom - mRect.height;
    const left     = clamp(rawLeft, VIEWPORT_PAD, Math.max(VIEWPORT_PAD, vw - mRect.width - VIEWPORT_PAD));
    const top      = clamp(rawTop, VIEWPORT_PAD, Math.max(VIEWPORT_PAD, vh - mRect.height - VIEWPORT_PAD));
    this.menu.style.left = `${Math.round(left)}px`;
    this.menu.style.top  = `${Math.round(top)}px`;
  }

  private renderMenu(): void {
    if (!this.runtime) return;
    const items      = this.runtime.menuItems();
    const exprs      = items.find((i) => i.label === '表情')?.submenu ?? [];
    const motions    = items.find((i) => i.label === '动作')?.submenu ?? [];
    const repeatItem = items.find((i) => i.id === 'repeat');
    const holdItem   = items.find((i) => i.id === 'hold');
    const currentEd  = this.edition();

    this.menu.innerHTML = '';

    // 顶栏：小青标题 + 体型（Q 版 / 标准）与服装（校园 / 夏日）双切换胶囊
    const head = document.createElement('div');
    head.className = 'menu-head';
    head.innerHTML = `<span class="menu-brand"><span class="menu-star">✦</span>小青</span>`;
    const bodyBase = currentEd.startsWith('standard') ? 'standard' : 'chibi';
    const isSummer = currentEd.endsWith('-summer');
    const controls = document.createElement('div');
    controls.style.cssText = 'display:flex;gap:4px;align-items:center;';
    const makeSeg = (pairs: readonly [string, boolean, () => Edition][]) => {
      const seg = document.createElement('div');
      seg.className = 'seg';
      for (const [text, active, target] of pairs) {
        const btn = document.createElement('button');
        btn.type        = 'button';
        btn.className   = active ? 'active' : '';
        btn.textContent = text;
        btn.addEventListener('click', () => {
          const next = target();
          if (next === currentEd) return;
          this.closeMenu();
          void this.setEdition(next);
        });
        seg.appendChild(btn);
      }
      return seg;
    };
    controls.appendChild(makeSeg([
      ['Q 版', bodyBase === 'chibi', () => (isSummer ? 'chibi-summer' : 'chibi')],
      ['标准', bodyBase === 'standard', () => (isSummer ? 'standard-summer' : 'standard')],
    ]));
    controls.appendChild(makeSeg([
      ['校园', !isSummer, () => bodyBase],
      ['夏日', isSummer, () => (bodyBase === 'standard' ? 'standard-summer' : 'chibi-summer')],
    ]));
    head.appendChild(controls);
    this.menu.appendChild(head);

    // 标签页切换：表情 / 动作（零滚动条）
    const tabs = document.createElement('div');
    tabs.className = 'menu-tabs';
    for (const [key, label] of [['expressions', '表情'], ['motions', '动作']] as const) {
      const btn = document.createElement('button');
      btn.type        = 'button';
      btn.className   = this.menuTab === key ? 'menu-tab active' : 'menu-tab';
      btn.textContent = label;
      btn.addEventListener('click', () => {
        this.menuTab = key;
        this.renderMenu();
        this.positionMenu();
      });
      tabs.appendChild(btn);
    }
    this.menu.appendChild(tabs);

    // 三列胶囊按钮区（点击即生效且面板保留，方便连续试表情/动作）
    const body = document.createElement('div');
    body.className = 'menu-body';
    const grid = document.createElement('div');
    grid.className = 'menu-grid';
    const activeList = this.menuTab === 'expressions' ? exprs : motions;
    for (const entry of activeList) {
      const btn = document.createElement('button');
      btn.type        = 'button';
      btn.className   = entry.checked ? 'chip active' : 'chip';
      const short     = entry.label.replace(/^待机：/, '').replace(/^被碰到/, '戳').replace(/^被/, '');
      btn.textContent = short;
      btn.title       = entry.label;
      btn.addEventListener('click', () => {
        if (entry.id && this.runtime) this.runtime.runCommand(entry.id);
        this.renderMenu();
      });
      grid.appendChild(btn);
    }
    body.appendChild(grid);
    this.menu.appendChild(body);

    // 固定底栏：循环 / 保持 / 恢复自动 / 复位 / 收起
    const foot = document.createElement('div');
    foot.className = 'menu-foot';
    const addFoot = (label: string, active: boolean, onClick: () => void) => {
      const btn = document.createElement('button');
      btn.type        = 'button';
      btn.className   = active ? 'foot-btn active' : 'foot-btn';
      btn.textContent = label;
      btn.addEventListener('click', onClick);
      foot.appendChild(btn);
    };
    addFoot('循环', Boolean(repeatItem?.checked), () => { this.runtime?.runCommand('repeat'); this.renderMenu(); });
    addFoot('保持', Boolean(holdItem?.checked), () => { this.runtime?.runCommand('hold'); this.renderMenu(); });
    addFoot('自动', false, () => { this.runtime?.runCommand('auto'); this.renderMenu(); });
    addFoot('复位', false, () => { this.resetPosition(); this.positionMenu(); });
    addFoot('收起', false, () => { this.collapse(); });
    this.menu.appendChild(foot);
  }

  private closeMenu(): void {
    this.menu.hidden = true;
    this.menuOpen    = false;
    this.stage.classList.remove('active');
  }
}

if (!customElements.get(TAG_NAME)) customElements.define(TAG_NAME, XiaoQingPetElement);

function mount(options: WidgetMountOptions = {}): XiaoQingPetElement {
  const existing = document.querySelector<XiaoQingPetElement>(TAG_NAME);
  if (existing) return existing;
  const el = document.createElement(TAG_NAME) as XiaoQingPetElement;
  if (options.base)     el.setAttribute('base', options.base);
  if (options.edition)  el.setAttribute('edition', options.edition);
  if (options.model)    el.setAttribute('model', options.model);
  if (options.frame)    el.setAttribute('frame', options.frame);
  if (options.size)     el.setAttribute('size', String(options.size));
  if (options.position) el.setAttribute('position', options.position);
  if (options.lazy)     el.setAttribute('lazy', options.lazy);
  if (options.theme)    el.setAttribute('theme', options.theme);
  if (options.greeting) el.setAttribute('greeting', options.greeting);
  if (options.quiet)    el.setAttribute('quiet', '');
  document.body.appendChild(el);
  return el;
}

const api = {
  mount,
  get instance(): XiaoQingPetElement | null {
    return document.querySelector<XiaoQingPetElement>(TAG_NAME);
  },
};
(window as unknown as { XiaoQingPet: typeof api }).XiaoQingPet = api;

function autoMount(): void {
  if (SCRIPT_EL?.hasAttribute('data-manual')) return;
  if (document.querySelector(TAG_NAME)) return;
  const d = SCRIPT_EL?.dataset;
  mount({
    base    : d?.base,
    edition : isEdition(d?.edition) ? d.edition : undefined,
    model   : d?.model,
    frame   : d?.frame,
    size    : d?.size ? Number(d.size) : undefined,
    position: d?.position === 'bottom-left' ? 'bottom-left' : d?.position === 'bottom-right' ? 'bottom-right' : undefined,
    lazy    : d?.lazy === 'click' || d?.lazy === 'eager' || d?.lazy === 'idle' ? d.lazy : undefined,
    theme   : d?.theme === 'dark' || d?.theme === 'light' || d?.theme === 'auto' ? d.theme : undefined,
    greeting: d?.greeting,
    quiet   : SCRIPT_EL?.hasAttribute('data-quiet'),
  });
}

if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', autoMount, { once: true });
else autoMount();
