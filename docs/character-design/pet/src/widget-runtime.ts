// 网页挂件的 Live2D 渲染运行时（按需在 live2dcubismcore.min.js 加载完成后再载入）。
// 封装 CubismFramework、ViewerModel、PetBrain 与渲染循环，挂到 window.__XiaoQingPetRuntime 供 widget.ts 调用。

import { CubismFramework, LogLevel, Option } from '@framework/live2dcubismframework';
import { mvpMatrix, PRIORITY_FORCE, ViewerModel } from './model';
import { MenuItem, PetBrain } from './pet';

const MARGIN    = 0.03;
const MASK_SIZE = 1024;
const PET_FPS   = 60;
const SLEEP_FPS = 30;

export interface PetRuntime {
  frameAspect(): number;
  isDrawnAt(clientX: number, clientY: number): boolean;
  onClick(clientX: number, clientY: number): string | null;
  menuItems(): MenuItem[];
  runCommand(id: string): void;
  setExpression(name: string | null): void;
  playMotion(group: string, index: number): boolean;
  start(): void;
  stop(): void;
  restoreContext(shaderUrl: string): Promise<void>;
  dispose(): void;
}

export interface RuntimeFactory {
  create(
    canvas   : HTMLCanvasElement,
    gl       : WebGLRenderingContext,
    modelUrl : string,
    shaderUrl: string,
    frameName: string,
  ): Promise<PetRuntime>;
}

let frameworkReady = false;

function initFrameworkOnce(): void {
  if (frameworkReady) return;
  const option = new Option();
  option.logFunction  = () => {};
  option.loggingLevel = LogLevel.LogLevel_Warning;
  CubismFramework.startUp(option);
  CubismFramework.initialize();
  frameworkReady = true;
}

async function create(
  canvas   : HTMLCanvasElement,
  gl       : WebGLRenderingContext,
  modelUrl : string,
  shaderUrl: string,
  frameName: string,
): Promise<PetRuntime> {
  initFrameworkOnce();

  const model = new ViewerModel(modelUrl);
  await model.load(modelUrl);

  const frameRect = (): number[] => {
    const named = model.view.Frames[frameName];
    if (named) return named;
    const c = model.canvas();
    return [0, 0, c.width, c.height];
  };

  const mvp = () => mvpMatrix(model.canvas(), frameRect(), canvas.width / Math.max(1, canvas.height), MARGIN);

  const viewportToCanvas = (clientX: number, clientY: number): number[] => {
    const rect   = canvas.getBoundingClientRect();
    const localX = clientX - rect.left;
    const localY = clientY - rect.top;
    const m      = mvp().getArray();
    const c      = model.canvas();
    const clipX  = (localX / Math.max(1, rect.width)) * 2 - 1;
    const clipY  = 1 - (localY / Math.max(1, rect.height)) * 2;
    const modelX = (clipX - m[12]) / m[0];
    const modelY = (clipY - m[13]) / m[5];
    return [c.originX + modelX * c.ppu, c.originY - modelY * c.ppu];
  };

  const isDrawnAt = (clientX: number, clientY: number): boolean => {
    const rect = canvas.getBoundingClientRect();
    if (clientX < rect.left || clientX > rect.right || clientY < rect.top || clientY > rect.bottom) return false;
    const [cx, cy] = viewportToCanvas(clientX, clientY);
    return model.drawableAt(cx, cy) != null;
  };

  await model.setUpRenderer(gl, shaderUrl, canvas.width, canvas.height, MASK_SIZE);
  const brain = new PetBrain(model, viewportToCanvas, true, isDrawnAt);

  let rafId   : number | null = null;
  let lastTime: number        = 0;

  const stop = (): void => {
    if (rafId != null) { cancelAnimationFrame(rafId); rafId = null; }
  };

  const start = (): void => {
    if (rafId != null) return;
    lastTime = performance.now();
    const tick = (now: number) => {
      rafId = requestAnimationFrame(tick);
      if (gl.isContextLost()) return;
      const elapsed = now - lastTime;
      const minMs   = 1000 / (brain.sleeping ? SLEEP_FPS : PET_FPS) - 1;
      if (elapsed < minMs) return;
      const dt = Math.min(0.1, Math.max(0, elapsed / 1000));
      lastTime = now;
      brain.update(dt);
      model.update(dt);
      gl.viewport(0, 0, canvas.width, canvas.height);
      gl.clearColor(0, 0, 0, 0);
      gl.clear(gl.COLOR_BUFFER_BIT);
      model.draw(gl, mvp(), [0, 0, canvas.width, canvas.height]);
    };
    rafId = requestAnimationFrame(tick);
  };

  return {
    frameAspect() {
      const [x0, y0, x1, y1] = frameRect();
      return (x1 - x0) / Math.max(1, y1 - y0);
    },
    isDrawnAt,
    onClick       : (x, y) => brain.onClick(x, y),
    menuItems     : () => brain.menuItems(),
    runCommand    : (id) => brain.runCommand(id),
    setExpression : (name) => model.setExpression(name),
    playMotion    : (group, index) => model.startMotion(group, index, PRIORITY_FORCE),
    start,
    stop,
    restoreContext: (url) => model.setUpRenderer(gl, url, canvas.width, canvas.height, MASK_SIZE),
    dispose() {
      stop();
      brain.destroy();
      model.release();
    },
  };
}

(window as unknown as { __XiaoQingPetRuntime: RuntimeFactory }).__XiaoQingPetRuntime = { create };
