// Viewer entry: one model on a transparent (or coloured) WebGL canvas.
//
// Query parameters
//   model=<url of model3.json>            required
//   mode=live|pet|test                     live (default) runs on its own and reacts to clicks; pet adds
//                                          cursor following, idle actions and sleep; test waits for
//                                          window.viewer calls
//   bg=transparent|<css colour>            page background, transparent by default (OBS, desktop pet)
//   frame=full|bust|head|x0,y0,x1,y1       canvas-pixel rectangle to fit into the window (a name from
//                                          viewer.json Frames, or the rectangle itself)
//   margin=<fraction>                      empty border around the frame, 0.04 by default
//   mic=1                                  the microphone's level opens her mouth as she talks (the
//                                          browser asks for the microphone; OBS's browser source
//                                          needs OBS started with --enable-media-stream)
//
// In test mode nothing advances by itself; window.viewer exposes the calls the frame checker uses.
// window.viewer.status() is 'loading', 'ready', 'context-lost' (the WebGL context is gone; the page
// asks the browser for it back and rebuilds the renderer when it returns) or 'error: <reason>'.
// Whenever she is not drawn for one of those reasons a small notice says why, so a transparent OBS
// scene does not just stay empty.  Notices about the microphone go after NOTICE_SECONDS (she is
// drawn meanwhile, and a scene capturing the whole page would carry the text on).

import { CubismFramework, LogLevel, Option } from '@framework/live2dcubismframework';
import { CubismMatrix44 } from '@framework/math/cubismmatrix44';
import { AutoFlags, PRIORITY_FORCE, ViewerModel } from './model';
import { MenuItem, PetBrain } from './pet';

const params = new URLSearchParams(location.search);
const modelUrl = params.get('model');
const mode = params.get('mode') ?? 'live';
const background = params.get('bg') ?? 'transparent';
const margin = Number(params.get('margin') ?? '0.04');
const useMic = params.get('mic') === '1';
let frame = params.get('frame') ?? 'full';

document.body.style.background = background;
const canvas = document.getElementById('stage') as HTMLCanvasElement;
const gl = canvas.getContext('webgl', { alpha: true, premultipliedAlpha: true, preserveDrawingBuffer: true, antialias: true });

let status = 'loading';
let notice: HTMLDivElement | null = null;
const NOTICE_SECONDS = 8;

/** Sets the status; a message shows in the notice (for NOTICE_SECONDS if ``passing``), null removes
 * the notice. */
function setStatus(value: string, message: string | null = null, passing = false): void {
  status = value;
  // The browser paints a lost context's canvas as an opaque white box: hide it, as OBS would show it.
  canvas.style.visibility = value === 'context-lost' ? 'hidden' : '';
  if (message == null) {
    notice?.remove();
    notice = null;
    return;
  }
  if (!notice) {
    notice = document.createElement('div');
    notice.id = 'viewer-notice';
    notice.style.cssText = 'position: fixed; left: 8px; right: 8px; bottom: 8px; padding: 6px 10px; border-radius: 6px; '
      + 'background: rgba(120, 24, 24, 0.88); color: #fff; font: 13px/1.45 system-ui, sans-serif; '
      + 'white-space: pre-wrap; overflow-wrap: anywhere; z-index: 1;';
    document.body.appendChild(notice);
  }
  notice.textContent = message;
  if (passing) {
    const shown = notice;
    setTimeout(() => {
      if (notice === shown && shown.textContent === message) setStatus(status);
    }, NOTICE_SECONDS * 1000);
  }
}

function fail(title: string, error: unknown): void {
  console.error(error);
  const reason = error instanceof Error ? error.message : String(error);
  setStatus(`error: ${reason}`, `小青：${title}\n${reason}`);
}

function resize(): void {
  const ratio = window.devicePixelRatio || 1;
  canvas.width = Math.round(window.innerWidth * ratio);
  canvas.height = Math.round(window.innerHeight * ratio);
}
resize();

const option = new Option();
option.logFunction = (message: string) => console.log(message);
option.loggingLevel = LogLevel.LogLevel_Warning;
CubismFramework.startUp(option);
CubismFramework.initialize();

const model = new ViewerModel(modelUrl ?? '');
let loaded = false;

/** The canvas-pixel rectangle the current frame setting names. */
function frameRect(): number[] {
  if (/^-?[\d.]+(,-?[\d.]+){3}$/.test(frame)) return frame.split(',').map(Number);
  const named = model.view.Frames[frame];
  if (named) return named;
  const c = model.canvas();
  return [0, 0, c.width, c.height];
}

/** Model-to-clip matrix that fits frameRect() into the window, keeping the aspect ratio. */
function mvp(): CubismMatrix44 {
  const c = model.canvas();
  const [x0, y0, x1, y1] = frameRect();
  const aspect = canvas.width / canvas.height;
  let halfWidth = ((x1 - x0) / 2 / c.ppu) * (1 + margin * 2);
  let halfHeight = ((y1 - y0) / 2 / c.ppu) * (1 + margin * 2);
  if (halfWidth / halfHeight < aspect) halfWidth = halfHeight * aspect;
  else halfHeight = halfWidth / aspect;
  const centerX = ((x0 + x1) / 2 - c.originX) / c.ppu;
  const centerY = -((y0 + y1) / 2 - c.originY) / c.ppu;
  const matrix = new CubismMatrix44();
  matrix.scale(1 / halfWidth, 1 / halfHeight);
  matrix.translateRelative(-centerX, -centerY);
  return matrix;
}

/** Canvas pixel of the model → window pixel (CSS). */
function canvasToWindow(x: number, y: number): number[] {
  const m = mvp().getArray();
  const c = model.canvas();
  const clipX = m[0] * ((x - c.originX) / c.ppu) + m[12];
  const clipY = m[5] * (-(y - c.originY) / c.ppu) + m[13];
  return [((clipX + 1) / 2) * window.innerWidth, ((1 - clipY) / 2) * window.innerHeight];
}

/** Window pixel (CSS) → canvas pixel of the model. */
function windowToCanvas(clientX: number, clientY: number): number[] {
  const m = mvp().getArray();
  const c = model.canvas();
  const clipX = (clientX / window.innerWidth) * 2 - 1;
  const clipY = 1 - (clientY / window.innerHeight) * 2;
  const modelX = (clipX - m[12]) / m[0];
  const modelY = (clipY - m[13]) / m[5];
  return [c.originX + modelX * c.ppu, c.originY - modelY * c.ppu];
}

interface PetShell {
  drag(dx: number, dy: number): void;
  setClickThrough(through: boolean): void;
  showMenu(items: MenuItem[]): void;
  /** Scale her by whole steps (positive: larger). */
  zoom(steps: number): void;
}

/** Wheel distance per zoom step: one notch of a mouse wheel; a touchpad pinch adds up in small
 * amounts. */
const WHEEL_PER_ZOOM_STEP = 100;
/** How often the pixel under a still cursor is read back to decide click-through (ms). */
const THROUGH_EVERY = 80;
/** Frame rate cap in pet mode (awake / asleep) so high-refresh monitors do not spin the GPU idle. */
const PET_FPS = 60;
const SLEEP_FPS = 30;

/** Whether the rendered model covers the window pixel (CSS coordinates).  WebGL counts rows from
 * the bottom: the pixel at row y from the top is height - 1 - y. */
function isOpaque(clientX: number, clientY: number): boolean {
  const ratio = canvas.width / window.innerWidth;
  const x = Math.min(canvas.width - 1, Math.max(0, Math.floor(clientX * ratio)));
  const y = Math.min(canvas.height - 1, Math.max(0, Math.floor(clientY * ratio)));
  const pixel = new Uint8Array(4);
  gl.readPixels(x, canvas.height - 1 - y, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel);
  return pixel[3] > 24;
}

function render(): void {
  if (status !== 'ready' || gl.isContextLost()) return;
  gl.viewport(0, 0, canvas.width, canvas.height);
  gl.clearColor(0, 0, 0, 0);
  gl.clear(gl.COLOR_BUFFER_BIT);
  model.draw(gl, mvp(), [0, 0, canvas.width, canvas.height]);
}

/** Builds the renderer on the current context and draws; once after loading, again after each restore. */
async function setUpGraphics(): Promise<void> {
  await model.setUpRenderer(gl, 'shaders/', canvas.width, canvas.height);
  // Lost again while the shaders compiled: the next restore builds everything once more.
  if (gl.isContextLost()) return;
  setStatus('ready');
  render();
}

// Calling preventDefault on the loss is what lets the browser restore the context later.
canvas.addEventListener('webglcontextlost', (event) => {
  event.preventDefault();
  if (!status.startsWith('error')) setStatus('context-lost', '小青：显卡画面丢失了（WebGL 上下文），正在等它恢复…');
});
canvas.addEventListener('webglcontextrestored', () => {
  // While still loading, start() sets the renderer up on the restored context itself.
  if (loaded) setUpGraphics().catch((error) => fail('画面没能恢复', error));
});

const viewer = {
  ready: null as Promise<void> | null,
  model,
  status(): string {
    return status;
  },
  /** Pins parameters (absolute values) after all automatic updates; null releases one. */
  setParams(values: Record<string, number | null>): void {
    for (const [name, value] of Object.entries(values)) {
      if (value == null) model.overrides.delete(name);
      else model.overrides.set(name, value);
    }
  },
  clearParams(): void {
    model.overrides.clear();
  },
  /** Hides exactly these drawables (an empty list shows everything again). */
  setHidden(ids: string[]): void {
    model.hidden.clear();
    for (const id of ids) model.hidden.add(id);
  },
  setAuto(flags: Partial<AutoFlags>): void {
    Object.assign(model.auto, flags);
  },
  setFrame(value: string): void {
    frame = value;
  },
  startMotion(group: string, index: number): boolean {
    return model.startMotion(group, index, PRIORITY_FORCE);
  },
  stopMotions(): void {
    model.stopMotions();
  },
  setExpression(name: string | null): void {
    model.setExpression(name);
  },
  clearExpression(): void {
    model.clearExpressions();
  },
  resetPhysics(): void {
    model.resetPhysics();
  },
  lookAt(x: number, y: number): void {
    model.lookAt(x, y);
  },
  /** Advances the simulation by seconds in fixed steps, then draws once. */
  step(seconds: number, fps = 60): void {
    const frames = Math.max(1, Math.round(seconds * fps));
    for (let i = 0; i < frames; i++) model.update(1 / fps);
    render();
  },
  render,
  info() {
    return {
      canvas: model.canvas(),
      parameters: model.parameterIds(),
      motions: Array.from(model.motions.keys()),
      expressions: Array.from(model.expressions.keys()),
    };
  },
  value(name: string): number {
    return model.parameterValue(name);
  },
  drawableBox(id: string): number[] | null {
    return model.drawableBox(id);
  },
  windowToCanvas,
  canvasToWindow,
};
(window as unknown as { viewer: typeof viewer }).viewer = viewer;

async function start(): Promise<void> {
  if (!modelUrl) throw new Error('the page address has no model= parameter');
  if (!gl) throw new Error('WebGL is unavailable');
  await model.load(modelUrl);
  loaded = true;
  await setUpGraphics();
  if (mode === 'test') {
    model.auto.idleMotion = false;
    model.auto.eyeBlink = false;
    model.auto.breath = false;
    model.auto.look = false;
    model.update(0);
    render();
    return;
  }
  window.addEventListener('resize', resize);
  // The Electron shell (pet/preload.js) moves the window and toggles click-through.
  const shell = (window as unknown as { petShell?: PetShell }).petShell;
  const brain = new PetBrain(model, windowToCanvas, mode === 'pet', isOpaque);
  (viewer as unknown as { pet: PetBrain }).pet = brain;
  // Ctrl and the wheel over her scale her (the shell resizes the window); nothing else does, and
  // the page itself never zooms.
  let wheel = 0;
  window.addEventListener('wheel', (event) => {
    if (!event.ctrlKey || !shell) return;
    event.preventDefault();
    wheel -= event.deltaY;
    const steps = Math.trunc(wheel / WHEEL_PER_ZOOM_STEP);
    if (steps !== 0) {
      wheel -= steps * WHEEL_PER_ZOOM_STEP;
      shell.zoom(steps);
    }
  }, { passive: false });
  let press: { x: number; y: number; dragged: boolean; pointerId: number } | null = null;
  let dragDelta: [number, number] = [0, 0];
  window.addEventListener('pointerdown', (event) => {
    if (event.button !== 0) return;
    press = { x: event.screenX, y: event.screenY, dragged: false, pointerId: event.pointerId };
    try { canvas.setPointerCapture(event.pointerId); } catch { /* headless CDP synthetic events */ }
  });
  // Right-click: the shell shows the menu natively; the chosen entry comes back as a command.
  window.addEventListener('contextmenu', (event) => {
    event.preventDefault();
    shell?.showMenu(brain.menuItems());
  });
  // Clicks go through where she is not drawn: tested at the cursor every THROUGH_EVERY ms while it
  // is over the window, and reset to click-through as soon as the cursor leaves the window.
  let cursor: { x: number; y: number } | null = null;
  let cursorDirty = false;
  const keepCursor = (x: number, y: number) => {
    const inside = x >= 0 && y >= 0 && x < window.innerWidth && y < window.innerHeight;
    if (inside) {
      if (!cursor || cursor.x !== x || cursor.y !== y) cursorDirty = true;
      cursor = { x, y };
    } else if (cursor) {
      cursor = null;
      cursorDirty = false;
      if (!press) shell?.setClickThrough(true);
    }
  };
  window.addEventListener('message', (event) => {
    if (event.data && event.data.type === 'pet-command') brain.runCommand(String(event.data.id));
    if (event.data && event.data.type === 'pet-cursor') keepCursor(Number(event.data.x), Number(event.data.y));
  });
  window.addEventListener('pointermove', (event) => {
    keepCursor(event.clientX, event.clientY);
    if (press && shell && event.buttons & 1) {
      const dx = event.screenX - press.x;
      const dy = event.screenY - press.y;
      if (press.dragged || Math.hypot(dx, dy) > 4) {
        press.dragged = true;
        dragDelta[0] += dx;
        dragDelta[1] += dy;
        press.x = event.screenX;
        press.y = event.screenY;
      }
    }
  });
  const endPress = (event: PointerEvent, allowClick: boolean) => {
    if (!press || event.pointerId !== press.pointerId) return;
    if (allowClick && !press.dragged) brain.onClick(event.clientX, event.clientY);
    if (dragDelta[0] || dragDelta[1]) {
      shell?.drag(dragDelta[0], dragDelta[1]);
      dragDelta = [0, 0];
    }
    try { canvas.releasePointerCapture(event.pointerId); } catch { /* already released */ }
    press = null;
  };
  window.addEventListener('pointerup', (event) => { if (event.button === 0) endPress(event, true); });
  window.addEventListener('pointercancel', (event) => endPress(event, false));
  canvas.addEventListener('lostpointercapture', (event) => endPress(event, false));
  // The microphone is asked for without holding anything up: she moves on while the browser
  // waits for an answer, and the voice comes in once it is given.
  let voice: ((dt: number) => number) | null = null;
  if (useMic) void listen().then((found) => { voice = found; });
  let last = performance.now();
  let lastThroughTest = 0;
  const loop = (now: number) => {
    // Scheduled first, so a frame that throws does not stop the ones after it.
    requestAnimationFrame(loop);
    if (dragDelta[0] || dragDelta[1]) {
      shell?.drag(dragDelta[0], dragDelta[1]);
      dragDelta = [0, 0];
    }
    const elapsedMs = now - last;
    if (mode === 'pet') {
      const minInterval = 1000 / (brain.sleeping ? SLEEP_FPS : PET_FPS) - 1;
      if (elapsedMs < minInterval) return;
    }
    // A frame's time is never negative (the first animation frame can be stamped before the loop
    // was set up), so nothing driven by it can run backwards.
    const dt = Math.min(0.1, Math.max(0, elapsedMs / 1000));
    last = now;
    brain.update(dt);
    if (voice) model.lipSync = voice(dt);
    model.update(dt);
    render();
    if (shell && cursor && !press && (cursorDirty || now - lastThroughTest >= THROUGH_EVERY)) {
      cursorDirty = false;
      lastThroughTest = now;
      shell.setClickThrough(!isOpaque(cursor.x, cursor.y));
    }
  };
  requestAnimationFrame(loop);
}

/** The microphone as a function of the frame time giving the mouth's opening 0..1: the voice's
 * loudness above the room's noise, opening fast and closing a little slower. Null (and a notice)
 * when the microphone is unavailable. */
async function listen(): Promise<((dt: number) => number) | null> {
  setStatus(status, '小青：正在等麦克风授权，授权后口型跟着声音动', true);
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
    setStatus(status);
    const audio = new AudioContext();
    if (audio.state === 'suspended') await audio.resume().catch(() => {});
    const analyser = audio.createAnalyser();
    analyser.fftSize = 1024;
    audio.createMediaStreamSource(stream).connect(analyser);
    const samples = new Float32Array(analyser.fftSize);
    let level = 0;
    let noise = 0.01;
    return (frameSeconds: number) => {
      const dt = Math.max(0, frameSeconds);
      analyser.getFloatTimeDomainData(samples);
      let sum = 0;
      for (const v of samples) sum += v * v;
      const rms = Math.sqrt(sum / samples.length);
      // The room's noise follows the quietest moments, and is never below silence.
      noise = Math.max(0, Math.min(noise + dt * 0.002, rms < noise ? rms : noise));
      const target = Math.min(1, Math.max(0, (rms - noise * 1.8) * 9));
      level += (target - level) * Math.min(1, dt * (target > level ? 25 : 12));
      return level;
    };
  } catch (error) {
    console.error(error);
    setStatus(status, `小青：麦克风不可用，口型不跟声音（${error instanceof Error ? error.message : String(error)}）`, true);
    return null;
  }
}

viewer.ready = start();
viewer.ready.catch((error) => fail('模型没有加载出来', error));
