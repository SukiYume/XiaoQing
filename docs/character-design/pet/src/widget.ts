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
  ax?       : number | null;
  ay?       : number | null;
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
const PIXEL_FONT   = 'XiaoQingPixel';
const BADGE_SIZE   = 48;
const VIEWPORT_PAD = 16;
const DEFAULT_SIZE  = 280;
const MOBILE_SIZE   = 210;
const MIN_SIZE      = 140;
const MAX_SIZE      = 520;
const MOBILE_WIDTH  = 768;
const MAX_DPR       = 2;
const BUBBLE_MS     = 4200;
const HIT_INTERVAL  = 50;

const TAP_LINES: Record<string, string[]> = {
  Head: ['嗯？找我有事吗？', '别一直揉呆毛啦，会翘起来的。', '顺便看一眼今晚的天气吧？'],
  Body: ['哇，别突然戳人啊！', '差点把观测本掉地上了。', '有事直说就好，别吓我啦。'],
  Wake: ['唔……我刚才没睡着，在闭眼记星图。', '醒了醒了，有什么新发现？'],
};

const STYLES = `
:host {
  all: initial;
  color-scheme: dark;
  --xq-panel: #1c2036;
  --xq-panel-2: #24263c;
  --xq-chip: #171a30;
  --xq-hover: #32354b;
  --xq-border: #85819b;
  --xq-line: #43455e;
  --xq-shadow: #090b18;
  --xq-cream: #fff3d7;
  --xq-text: #ece5dc;
  --xq-muted: #beb8ce;
  --xq-gold: #ffda88;
  --xq-gold-ink: #262238;
  --xq-gold-bevel: #c79b5d;
  --xq-mint: #99dec4;
  --xq-mint-ink: #162426;
  --xq-mint-bevel: #64b498;
  --xq-bubble-bg: #fff3d7;
  --xq-bubble-ink: #30283c;
  --xq-bubble-line: #35283e;
  font-family: "${PIXEL_FONT}", "Fusion", "Microsoft YaHei", "PingFang SC", sans-serif;
  color: var(--xq-text);
}
:host([data-resolved-theme="light"]) {
  color-scheme: light;
  --xq-panel: #f7eed6;
  --xq-panel-2: #ebdcb9;
  --xq-chip: #fff7e2;
  --xq-hover: #e4d2aa;
  --xq-border: #6e5a49;
  --xq-line: #bfa882;
  --xq-shadow: #35283e;
  --xq-cream: #30283c;
  --xq-text: #352c2e;
  --xq-muted: #705c48;
  --xq-gold: #ffda88;
  --xq-gold-ink: #262238;
  --xq-gold-bevel: #c79b5d;
  --xq-mint: #1f7a64;
  --xq-mint-ink: #fff7e2;
  --xq-mint-bevel: #155344;
  --xq-bubble-bg: #fff8e6;
  --xq-bubble-ink: #30283c;
  --xq-bubble-line: #35283e;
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
  gap: 5px;
  opacity: 0;
  transform: translateY(-2px);
  transition: opacity 0.14s steps(3), transform 0.14s steps(3);
  pointer-events: none;
}
.stage.active .tools, .tools:hover, .tools:focus-within {
  opacity: 1;
  transform: translateY(0);
  pointer-events: auto;
}
.tool-btn {
  box-sizing: border-box;
  width: 26px;
  height: 26px;
  border: 2px solid var(--xq-border);
  border-radius: 0;
  background: var(--xq-panel);
  color: var(--xq-cream);
  box-shadow: 2px 2px 0 var(--xq-shadow);
  font: normal 14px/1 inherit;
  display: grid;
  place-items: center;
  cursor: pointer;
  padding: 0;
}
.tool-btn:hover {
  border-color: var(--xq-shadow);
  background: var(--xq-gold);
  color: var(--xq-gold-ink);
  box-shadow: inset 0 -2px var(--xq-gold-bevel), 2px 2px 0 var(--xq-shadow);
  transform: translateY(-1px);
}
.tool-btn:active {
  transform: translate(1px, 1px);
  box-shadow: 1px 1px 0 var(--xq-shadow);
}
.bubble {
  position: absolute;
  bottom: calc(100% + 8px);
  left: 50%;
  transform: translateX(calc(-50% + var(--xq-shift, 0px)));
  width: max-content;
  min-width: 112px;
  max-width: min(244px, calc(100vw - 24px));
  padding: 8px 12px;
  border: 2px solid var(--xq-bubble-line);
  border-radius: 0;
  background: var(--xq-bubble-bg);
  color: var(--xq-bubble-ink);
  box-shadow: 3px 3px 0 var(--xq-bubble-line);
  font-size: 13.5px;
  line-height: 1.55;
  text-align: left;
  white-space: normal;
  word-break: break-word;
  pointer-events: auto;
  cursor: pointer;
}
.bubble::before, .bubble::after {
  content: "";
  position: absolute;
  left: 50%;
  transform: translateX(-50%);
  border-style: solid;
}
.bubble::before {
  top: 100%;
  border-width: 8px 7px 0;
  border-color: var(--xq-bubble-line) transparent transparent;
}
.bubble::after {
  top: calc(100% - 1px);
  border-width: 6px 5px 0;
  border-color: var(--xq-bubble-bg) transparent transparent;
}
.bubble.align-right { left: auto; right: 4px; transform: translateX(var(--xq-shift, 0px)); }
.bubble.align-right::before { left: auto; right: 22px; transform: none; }
.bubble.align-right::after { left: auto; right: 24px; transform: none; }
.bubble.align-left { left: 4px; transform: translateX(var(--xq-shift, 0px)); }
.bubble.align-left::before { left: 22px; transform: none; }
.bubble.align-left::after { left: 24px; transform: none; }
.bubble.below { bottom: auto; top: calc(100% + 8px); }
.bubble.below::before {
  top: auto;
  bottom: 100%;
  border-width: 0 7px 8px;
  border-color: transparent transparent var(--xq-bubble-line);
}
.bubble.below::after {
  top: auto;
  bottom: calc(100% - 1px);
  border-width: 0 5px 6px;
  border-color: transparent transparent var(--xq-bubble-bg);
}
.bubble.inside-top {
  bottom: auto;
  top: 6px;
}
.bubble.inside-top::before, .bubble.inside-top::after {
  display: none;
}
.badge {
  position: relative;
  box-sizing: border-box;
  width: ${BADGE_SIZE}px;
  height: ${BADGE_SIZE}px;
  border-radius: 0;
  border: 2px solid var(--xq-border);
  border-bottom: 3px solid var(--xq-gold);
  background: var(--xq-panel-2);
  color: var(--xq-cream);
  box-shadow: 3px 3px 0 var(--xq-shadow);
  padding: 0;
  overflow: visible;
  display: grid;
  place-items: center;
  cursor: grab;
  pointer-events: auto;
  touch-action: none;
}
.badge::after {
  content: "";
  position: absolute;
  right: -3px;
  bottom: -4px;
  width: 7px;
  height: 7px;
  background: var(--xq-mint);
  border: 1px solid var(--xq-shadow);
  pointer-events: none;
}
.badge:hover {
  transform: translate(-1px, -1px);
  border-color: var(--xq-gold);
  box-shadow: 4px 4px 0 var(--xq-shadow);
}
.badge.dragging {
  cursor: grabbing;
  transform: none;
  box-shadow: 3px 3px 0 var(--xq-shadow);
}
.badge img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: block;
  pointer-events: none;
  image-rendering: pixelated;
}
.badge .fallback {
  font-size: 18px;
  font-weight: normal;
  color: var(--xq-gold);
}
.menu {
  position: fixed;
  z-index: 2147483001;
  width: min(266px, calc(100vw - 24px));
  max-height: calc(100vh - 24px);
  display: flex;
  flex-direction: column;
  border: 2px solid var(--xq-border);
  border-radius: 0;
  background: var(--xq-panel);
  color: var(--xq-text);
  box-shadow: 4px 4px 0 var(--xq-shadow);
  pointer-events: auto;
  overflow: hidden;
  font-size: 13px;
}
.menu-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 10px;
  background: var(--xq-panel-2);
  border-bottom: 2px solid var(--xq-border);
}
.menu-brand {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  color: var(--xq-cream);
  font-size: 15px;
  letter-spacing: 0.04em;
  white-space: nowrap;
}
.menu-star {
  display: inline-block;
  width: 14px;
  height: 14px;
  background: var(--xq-gold);
  clip-path: polygon(43% 0, 57% 0, 57% 24%, 69% 24%, 69% 36%, 81% 36%, 81% 43%, 100% 43%, 100% 57%, 78% 57%, 78% 66%, 66% 66%, 66% 79%, 56% 79%, 56% 100%, 43% 100%, 43% 79%, 32% 79%, 32% 67%, 20% 67%, 20% 57%, 0 57%, 0 43%, 21% 43%, 21% 34%, 34% 34%, 34% 23%, 43% 23%);
}
.seg {
  display: inline-flex;
  border: 2px solid var(--xq-line);
  border-radius: 0;
  background: var(--xq-chip);
}
.seg button {
  border: 0;
  border-radius: 0;
  background: transparent;
  color: var(--xq-muted);
  font: inherit;
  font-size: 12px;
  padding: 3px 7px;
  cursor: pointer;
}
.seg button + button {
  border-left: 1px solid var(--xq-line);
}
.seg button:hover {
  color: var(--xq-cream);
  background: var(--xq-hover);
}
.seg button.active {
  background: var(--xq-gold);
  color: var(--xq-gold-ink);
  box-shadow: inset 0 -2px var(--xq-gold-bevel);
}
.menu-tabs {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 6px;
  padding: 8px 10px 4px;
}
.menu-tab {
  border: 2px solid var(--xq-line);
  border-radius: 0;
  background: var(--xq-chip);
  color: var(--xq-muted);
  font: inherit;
  font-size: 13.5px;
  padding: 5px 0;
  cursor: pointer;
}
.menu-tab:hover {
  color: var(--xq-cream);
  background: var(--xq-hover);
  border-color: var(--xq-border);
}
.menu-tab.active {
  background: var(--xq-gold);
  color: var(--xq-gold-ink);
  border-color: var(--xq-shadow);
  box-shadow: inset 0 -3px var(--xq-gold-bevel), 2px 2px 0 var(--xq-shadow);
}
.menu-body {
  padding: 6px 10px 10px;
  overflow-y: auto;
  scrollbar-width: thin;
  scrollbar-color: var(--xq-border) transparent;
}
.menu-body::-webkit-scrollbar { width: 6px; }
.menu-body::-webkit-scrollbar-track { background: var(--xq-chip); }
.menu-body::-webkit-scrollbar-thumb { background: var(--xq-border); }
.menu-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 5px;
}
.chip {
  border: 2px solid var(--xq-line);
  border-radius: 0;
  background: var(--xq-chip);
  color: var(--xq-text);
  font: inherit;
  font-size: 12.5px;
  text-align: center;
  padding: 5px 4px;
  cursor: pointer;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.chip:hover {
  background: var(--xq-hover);
  border-color: var(--xq-gold);
  color: var(--xq-cream);
}
.chip.active {
  background: var(--xq-gold);
  border-color: var(--xq-shadow);
  color: var(--xq-gold-ink);
  box-shadow: inset 0 -2px var(--xq-gold-bevel);
}
.menu-foot {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  padding: 8px 10px 10px;
  border-top: 2px solid var(--xq-line);
  background: var(--xq-panel-2);
}
.foot-btn {
  flex: 1 1 auto;
  border: 2px solid var(--xq-line);
  border-radius: 0;
  background: var(--xq-chip);
  color: var(--xq-muted);
  font: inherit;
  font-size: 12px;
  padding: 4px 6px;
  box-shadow: 2px 2px 0 var(--xq-shadow);
  cursor: pointer;
  white-space: nowrap;
}
.foot-btn:hover:not(:disabled) {
  color: var(--xq-cream);
  border-color: var(--xq-gold);
  background: var(--xq-hover);
}
.foot-btn:disabled {
  opacity: 0.42;
  cursor: not-allowed;
  box-shadow: none;
}
.foot-btn.active {
  color: var(--xq-mint-ink);
  border-color: var(--xq-shadow);
  background: var(--xq-mint);
  box-shadow: inset 0 -2px var(--xq-mint-bevel), 2px 2px 0 var(--xq-shadow);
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
let fontPromise   : Promise<void> | null           = null;

// 在宿主 document.fonts 注册像素字体（宿主已声明 Fusion 时直接复用，避免重复下载 678 KB）。
function ensurePixelFont(baseUrl: string): void {
  if (fontPromise || typeof FontFace === 'undefined' || !document.fonts) return;
  for (const face of document.fonts) {
    const family = face.family.replace(/^["']|["']$/g, '');
    if (family === PIXEL_FONT || family === 'Fusion') return;
  }
  const url = new URL('fusion-pixel.woff2', baseUrl).href;
  fontPromise = (async () => {
    try {
      const face   = new FontFace(PIXEL_FONT, `url("${url}") format("woff2")`, { display: 'swap' });
      const loaded = await face.load();
      document.fonts.add(loaded);
    } catch { /* 字体加载失败时静默回退到系统字体 */ }
  })();
}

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
  try {
    const merged: SavedPrefs = { ...loadPrefs(), ...patch };
    if ('ax' in patch || 'ay' in patch) {
      delete merged.x;
      delete merged.y;
      delete merged.bx;
      delete merged.by;
    }
    localStorage.setItem(STORAGE_KEY, JSON.stringify(merged));
  } catch { /* 隐私模式或禁用存储时跳过 */ }
}

function clamp(value: number, low: number, high: number): number {
  return Math.min(high, Math.max(low, value));
}

// 取当前可见视口尺寸（兼容桌面滚动条扣除与移动端地址栏伸缩）。
function viewportSize(): [number, number] {
  const vv = window.visualViewport;
  const dw = document.documentElement.clientWidth || window.innerWidth;
  const dh = document.documentElement.clientHeight || window.innerHeight;
  const vw = vv ? Math.min(dw, Math.round(vv.width)) : Math.min(dw, window.innerWidth);
  const vh = vv ? Math.min(dh, Math.round(vv.height)) : Math.min(dh, window.innerHeight);
  return [Math.max(160, vw), Math.max(160, vh)];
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
  private menuTab       : 'motions' | 'expressions'                                 = 'expressions';
  private collapsed     : boolean                                                   = false;
  private activeToken   : number                                                    = 0;
  private idleTimer     : number | null                                             = null;
  private idleIsCallback: boolean                                                   = false;
  private bubbleTimer   : number | null                                             = null;
  private hideToolsTimer: number | null                                             = null;
  private anchor        : [number, number] | null                                   = null;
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

  private isMobileViewport(): boolean {
    const [vw, vh] = viewportSize();
    return vw < MOBILE_WIDTH || (window.matchMedia('(pointer: coarse)').matches && Math.min(vw, vh) < MOBILE_WIDTH);
  }

  private lazyMode(): LazyMode {
    const raw = this.getAttribute('lazy');
    if (raw === 'click' || raw === 'eager') return raw;
    return this.isMobileViewport() ? 'click' : 'idle';
  }

  private viewportPad(): number {
    const [vw] = viewportSize();
    return vw < MOBILE_WIDTH ? 10 : VIEWPORT_PAD;
  }

  private targetHeight(): number {
    const [vw, vh] = viewportSize();
    const isMobile = vw < MOBILE_WIDTH;
    const parsed   = Number(this.getAttribute('size'));
    const value    = Number.isFinite(parsed) && parsed > 0 ? parsed : (isMobile ? MOBILE_SIZE : DEFAULT_SIZE);
    const pad      = this.viewportPad();
    const maxByH   = Math.round(vh * (isMobile ? 0.38 : 0.72));
    const maxByW   = Math.round((vw - pad * 2) / 0.65);
    const fitH     = Math.max(64, vh - pad * 2);
    const upper    = Math.min(MAX_SIZE, fitH, Math.max(Math.min(MIN_SIZE, fitH), Math.min(maxByH, maxByW)));
    return clamp(Math.round(value), Math.min(MIN_SIZE, upper), upper);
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

    this.syncCanvasSize();

    const prefs = loadPrefs();
    if (!this.hasAttribute('edition') && isEdition(prefs.edition)) {
      this.setAttribute('edition', prefs.edition);
    }
    if (typeof prefs.ax === 'number' && typeof prefs.ay === 'number') {
      this.anchor = [prefs.ax, prefs.ay];
    } else if (typeof prefs.x === 'number' && typeof prefs.y === 'number') {
      this.anchor = [prefs.x + this.stageWidth / 2, prefs.y + this.stageHeight];
    } else if (typeof prefs.bx === 'number' && typeof prefs.by === 'number') {
      this.anchor = [prefs.bx + BADGE_SIZE / 2, prefs.by + BADGE_SIZE];
    } else {
      this.anchor = null;
    }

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
        if (!this.isConnected || this.collapsed || this.runtime || this.loadingUrl !== null) return;
        void this.bootModel();
      };
      if (typeof window.requestIdleCallback === 'function') {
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

  get theme(): Theme {
    const raw = this.getAttribute('theme');
    return raw === 'dark' || raw === 'light' ? raw : 'auto';
  }

  set theme(value: Theme) {
    if (value === 'dark' || value === 'light' || value === 'auto') this.setAttribute('theme', value);
  }

  say(text: string, durationMs = BUBBLE_MS): void {
    if (this.collapsed || !text) return;
    ensurePixelFont(this.baseUrl());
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
      if (this.loadingUrl !== null && this.loadingUrl !== targetUrl) {
        ++this.activeToken;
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
    } else if (this.loadingUrl !== targetUrl) {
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
    this.anchor = null;
    savePrefs({ ax: null, ay: null });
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
    if (persist && !this.isMobileViewport()) savePrefs({ collapsed: value });
    this.placeRoot();
  }

  private boxSize(): [number, number] {
    return this.collapsed ? [BADGE_SIZE, BADGE_SIZE] : [this.stageWidth, this.stageHeight];
  }

  private placeRoot(): void {
    const [vw, vh]        = viewportSize();
    const [width, height] = this.boxSize();
    const pad             = this.viewportPad();

    this.root.style.width  = `${width}px`;
    this.root.style.height = `${height}px`;
    if (this.anchor) {
      const maxX = Math.max(pad, vw - width - pad);
      const maxY = Math.max(pad, vh - height - pad);
      const left = clamp(this.anchor[0] - width / 2, pad, maxX);
      const top  = clamp(this.anchor[1] - height, pad, maxY);
      this.root.style.left   = `${Math.round(left)}px`;
      this.root.style.right  = 'auto';
      this.root.style.top    = `${Math.round(top)}px`;
      this.root.style.bottom = 'auto';
    } else {
      const isLeft = this.positionMode() === 'bottom-left';
      this.root.style.left   = isLeft ? `${pad}px` : 'auto';
      this.root.style.right  = isLeft ? 'auto' : `${pad}px`;
      this.root.style.top    = 'auto';
      this.root.style.bottom = `${pad}px`;
    }
    if (!this.bubble.hidden) this.alignBubble();
    if (!this.menu.hidden) this.positionMenu();
  }

  private alignBubble(): void {
    const [vw, vh] = viewportSize();
    const pad      = this.viewportPad();
    const rect     = this.stage.getBoundingClientRect();
    this.bubble.classList.remove('align-left', 'align-right', 'below', 'inside-top');
    this.bubble.style.setProperty('--xq-shift', '0px');

    const bRect = this.bubble.getBoundingClientRect();
    const half  = Math.max(110, bRect.width / 2);
    const cx    = rect.left + rect.width / 2;
    if (cx - half < pad) this.bubble.classList.add('align-left');
    else if (cx + half > vw - pad) this.bubble.classList.add('align-right');
    if (rect.top < Math.max(72, bRect.height + pad + 8)) {
      if (rect.bottom + bRect.height + pad + 8 <= vh) this.bubble.classList.add('below');
      else this.bubble.classList.add('inside-top');
    }

    // 窄屏或靠近边缘时再做一次水平视口微调，确保气泡完整留在屏内。
    const after = this.bubble.getBoundingClientRect();
    if (after.left < pad) this.bubble.style.setProperty('--xq-shift', `${Math.round(pad - after.left)}px`);
    else if (after.right > vw - pad) this.bubble.style.setProperty('--xq-shift', `${Math.round(vw - pad - after.right)}px`);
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
        if (!this.menu.hidden) this.closeMenu();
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
          if (this.menu.hidden) this.stage.classList.remove('active');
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
          const [vw, vh]        = viewportSize();
          const [width, height] = this.boxSize();
          const pad  = this.viewportPad();
          const cur  = this.root.getBoundingClientRect();
          const maxX = Math.max(pad, vw - width - pad);
          const maxY = Math.max(pad, vh - height - pad);
          const left = clamp(cur.left + dx, pad, maxX);
          const top  = clamp(cur.top + dy, pad, maxY);
          this.anchor = [left + width / 2, top + height];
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
      if (hit || overTools || !this.menu.hidden) {
        showTools();
      } else if (this.hideToolsTimer == null) {
        this.hideToolsTimer = window.setTimeout(() => {
          this.hideToolsTimer = null;
          if (this.menu.hidden) this.stage.classList.remove('active');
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
          if (this.anchor) savePrefs({ ax: Math.round(this.anchor[0]), ay: Math.round(this.anchor[1]) });
        } else if (allowClick) {
          this.expand();
        }
        return;
      }
      this.canvas.classList.remove('dragging');
      if (type !== 'mouse') this.canvas.classList.remove('hit');
      try { this.canvas.releasePointerCapture(event.pointerId); } catch { /* 已释放 */ }
      if (moved) {
        if (this.anchor) savePrefs({ ax: Math.round(this.anchor[0]), ay: Math.round(this.anchor[1]) });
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
      if (this.menu.hidden) return;
      if (!event.composedPath().includes(this.menu) && !event.composedPath().includes(this.tools)) this.closeMenu();
    }, { signal });
    window.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && !this.menu.hidden) this.closeMenu();
    }, { signal });
    const onViewportChange = () => {
      this.syncCanvasSize(this.runtime?.frameAspect());
      this.placeRoot();
    };
    window.addEventListener('resize', onViewportChange, { signal });
    window.visualViewport?.addEventListener('resize', onViewportChange, { signal });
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
    ensurePixelFont(this.baseUrl());
    const token         = ++this.activeToken;
    const targetUrl     = this.modelUrl();
    const targetEdition = this.edition();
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
      this.loadingUrl = null;
      console.warn('[xiaoqing-pet] 模型初始化失败，已静默收起：', error);
      this.runtime?.stop();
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
    ensurePixelFont(this.baseUrl());
    this.renderMenu();
    this.menu.hidden = false;
    this.stage.classList.add('active');
    this.positionMenu();
  }

  private positionMenu(): void {
    const [vw, vh] = viewportSize();
    const pad      = this.viewportPad();
    const sRect    = this.stage.getBoundingClientRect();
    const mRect    = this.menu.getBoundingClientRect();
    const putRight = sRect.left < mRect.width + pad * 2;
    const rawLeft  = putRight ? sRect.right + 10 : sRect.left - mRect.width - 10;
    const rawTop   = sRect.bottom - mRect.height;
    const left     = clamp(rawLeft, pad, Math.max(pad, vw - mRect.width - pad));
    const top      = clamp(rawTop, pad, Math.max(pad, vh - mRect.height - pad));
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
    const autoItem   = items.find((i) => i.id === 'auto');
    const currentEd  = this.edition();

    this.menu.innerHTML = '';

    // 顶栏：小青标题 + 体型（Q 版 / 标准）与服装（校园 / 夏日）双切换胶囊
    const head = document.createElement('div');
    head.className = 'menu-head';
    head.innerHTML = `<span class="menu-brand"><span class="menu-star" aria-hidden="true"></span>小青</span>`;
    const bodyBase = currentEd.startsWith('standard') ? 'standard' : 'chibi';
    const isSummer = currentEd.endsWith('-summer');
    const controls = document.createElement('div');
    controls.style.cssText = 'display:flex;gap:4px;align-items:center;';
    const makeSeg = (pairs: readonly [string, boolean, Edition][]) => {
      const seg = document.createElement('div');
      seg.className = 'seg';
      for (const [text, active, next] of pairs) {
        const btn = document.createElement('button');
        btn.type        = 'button';
        btn.className   = active ? 'active' : '';
        btn.textContent = text;
        btn.addEventListener('click', () => {
          if (next === currentEd) return;
          this.closeMenu();
          void this.setEdition(next);
        });
        seg.appendChild(btn);
      }
      return seg;
    };
    controls.appendChild(makeSeg([
      ['Q 版', bodyBase === 'chibi', isSummer ? 'chibi-summer' : 'chibi'],
      ['标准', bodyBase === 'standard', isSummer ? 'standard-summer' : 'standard'],
    ]));
    controls.appendChild(makeSeg([
      ['校园', !isSummer, bodyBase],
      ['夏日', isSummer, bodyBase === 'standard' ? 'standard-summer' : 'chibi-summer'],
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

    // 固定底栏：循环 / 保持 / 自动 / 复位 / 收起
    const foot = document.createElement('div');
    foot.className = 'menu-foot';
    const addFoot = (label: string, active: boolean, onClick: () => void, disabled = false, tip = '') => {
      const btn = document.createElement('button');
      btn.type        = 'button';
      btn.className   = active ? 'foot-btn active' : 'foot-btn';
      btn.textContent = label;
      btn.disabled    = disabled;
      if (tip) btn.title = tip;
      btn.addEventListener('click', onClick);
      foot.appendChild(btn);
    };
    const repeatDisabled = Boolean(repeatItem?.disabled);
    addFoot('循环', Boolean(repeatItem?.checked), () => { this.runtime?.runCommand('repeat'); this.renderMenu(); },
      repeatDisabled, repeatDisabled ? '请先选择一个动作' : '重复播放当前动作');
    addFoot('保持', Boolean(holdItem?.checked), () => { this.runtime?.runCommand('hold'); this.renderMenu(); },
      false, '锁住当前状态，不随机动作、不入睡');
    addFoot('自动', Boolean(autoItem?.checked), () => { this.runtime?.runCommand('auto'); this.renderMenu(); },
      false, '恢复自动待机与入睡，清除表情与循环');
    addFoot('复位', false, () => { this.resetPosition(); this.positionMenu(); }, false, '回到默认角落');
    addFoot('收起', false, () => { this.collapse(); }, false, '收起为角落头像');
    this.menu.appendChild(foot);
  }

  private closeMenu(): void {
    this.menu.hidden = true;
    this.stage.classList.remove('active');
  }
}

if (!customElements.get(TAG_NAME)) customElements.define(TAG_NAME, XiaoQingPetElement);

function mount(options: WidgetMountOptions = {}): XiaoQingPetElement {
  const existing = document.querySelector<XiaoQingPetElement>(TAG_NAME);
  if (existing) return existing;
  const el = document.createElement(TAG_NAME) as XiaoQingPetElement;
  for (const key of ['base', 'edition', 'model', 'frame', 'size', 'position', 'lazy', 'theme', 'greeting'] as const) {
    const value = options[key];
    if (value) el.setAttribute(key, String(value));
  }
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
