// Behaviour on top of the shared model, every motion group and expression of it named by the
// package's viewer.json (ViewConfig in model.ts).  In every interactive mode a click on her plays
// the reaction of the area it hits (Tap: the area's motion if the package has one, and one of its
// expressions for a few seconds).  In pet mode she also follows the global cursor, plays an
// occasional action (Actions), dozes off when left alone (the cursor moving about near her counts as
// company) and wakes on a click.  She stays where the window is; only a drag moves it.
//
// A click counts only where she is drawn: the topmost shown drawable whose texture is drawn at the
// point (at least half opaque there, its deformed mesh mapping the point onto it) decides, and
// HitAreas says which area that drawable belongs to, so the face between the fingers of a hand held
// before it is the head.  "LookCenter" and "LookReach" (canvas pixels) aim the gaze.
//
// Sleep is one state however it starts (left alone, or the Sleep motion chosen from the menu) and
// wake() is the only way out: a click, choosing an expression or another motion, holding or
// releasing all end it.  Asleep she looks down, stops blinking, shows the Sleep expression and plays
// the Sleep motion if the package has them; waking plays Wake if it has one.

import { PRIORITY_FORCE, PRIORITY_NORMAL, ViewerModel } from './model';

type Point = number[];

/** Frame rate caps awake and asleep, so high-refresh monitors do not spin the GPU idle. */
export const PET_FPS = 60;
export const SLEEP_FPS = 30;
const SLEEP_AFTER_SECONDS = 150;
const ACTION_EVERY_SECONDS = [25, 55];
/** Cursor movement this close to her (CSS pixels) postpones sleep. */
const NEAR_PIXELS = 40;
/** Where the page keeps the menu's state across the shell's reloads (sessionStorage). */
const STATE_KEY = 'xiaoqing-pet-state';

/** One entry of the right-click menu; the shell turns it into a native menu item. */
export interface MenuItem {
  label: string;
  id?: string;
  type?: 'normal' | 'checkbox' | 'separator';
  checked?: boolean;
  disabled?: boolean;
  submenu?: MenuItem[];
}

export class PetBrain {
  private idleSeconds = 0;
  private nextActionIn = this.randomActionDelay();
  sleeping = false;
  private expressionSeconds = 0;
  private cursor: Point | null = null;
  private cursorMoved = false;
  private cursorStillSeconds = 0;
  /** Drawable id → the hit area a click on it counts for (viewer.json HitAreas). */
  private readonly areas = new Map<string, string>();
  /** Set from the menu: no random actions, no expression timeout, no sleep, until released. */
  private held = false;
  private heldExpression: string | null = null;
  /** A motion chosen from the menu to play again whenever it ends. */
  private repeatMotion: [string, number] | null = null;
  private lastMotion: [string, number] | null = null;
  private readonly listeners = new AbortController();

  /**
   * @param petMode  the full desktop-pet behaviour; without it (live mode) only clicks react and
   *                 the gaze follows the pointer inside the page.
   * @param drawnAt  whether she is drawn at a window point (the rendered pixel, not the mesh around it)
   */
  constructor(
    private readonly model: ViewerModel,
    private readonly windowToCanvas: (x: number, y: number) => Point,
    private readonly petMode: boolean,
    private readonly drawnAt: (x: number, y: number) => boolean,
  ) {
    const { signal } = this.listeners;
    for (const [area, ids] of Object.entries(model.view.HitAreas)) for (const id of ids) this.areas.set(id, area);
    // The Electron shell reports the global cursor in window coordinates (it may lie outside).
    window.addEventListener('message', (event) => {
      const data = event.data;
      if (data && data.type === 'pet-cursor') this.moveCursor(data.x, data.y);
    }, { signal });
    window.addEventListener('pointermove', (event) => this.moveCursor(event.clientX, event.clientY), { signal });
    // The shell reloads the page to change edition: what was chosen from the menu (held, the
    // expression, the repeating motion, and the motion chosen last for the repeat toggle) and sleep
    // carry over to the new model.  A one-shot motion chosen earlier is not played again.
    if (petMode) {
      window.addEventListener('pagehide', () => this.saveState(), { signal });
      this.restoreState();
    }
  }

  destroy(): void {
    this.listeners.abort();
  }

  private saveState(): void {
    const state = { held: this.held, heldExpression: this.heldExpression, lastMotion: this.lastMotion,
      repeatMotion: this.repeatMotion, sleeping: this.sleeping };
    try {
      sessionStorage.setItem(STATE_KEY, JSON.stringify(state));
    } catch {
      // Storage refused (a private window): the new page starts afresh.
    }
  }

  private restoreState(): void {
    let state: { held?: boolean; heldExpression?: string | null; lastMotion?: [string, number] | null;
      repeatMotion?: [string, number] | null; sleeping?: boolean } | null = null;
    try {
      state = JSON.parse(sessionStorage.getItem(STATE_KEY) ?? 'null');
      sessionStorage.removeItem(STATE_KEY);
    } catch {
      return;
    }
    if (!state) return;
    // The other edition may lack a motion or expression that was chosen.
    const known = (motion: [string, number] | null | undefined) =>
      motion && this.model.motions.has(`${motion[0]}_${motion[1]}`) ? motion : null;
    if (state.held) {
      this.hold();
      this.heldExpression = state.heldExpression && this.model.expressions.has(state.heldExpression) ? state.heldExpression : null;
      this.lastMotion = known(state.lastMotion);
      this.repeatMotion = known(state.repeatMotion);
    }
    // The repeating motion starts on the first update, as whenever nothing plays.
    if (state.sleeping) this.fallAsleep();
    else if (this.held) this.model.setExpression(this.heldExpression);
  }

  private randomActionDelay(): number {
    const [low, high] = ACTION_EVERY_SECONDS;
    return low + Math.random() * (high - low);
  }

  /** The shell resends an unchanged cursor every 50 ms; only a real change counts as movement. */
  private moveCursor(x: number, y: number): void {
    if (!this.cursor || Math.hypot(x - this.cursor[0], y - this.cursor[1]) >= 2) this.cursorMoved = true;
    this.cursor = [x, y];
  }

  /** The hit area where she is drawn at a window point; the meshes reach a few pixels past the
   * painted outline, so the rendered pixel decides whether she is there at all. */
  private hitArea(x: number, y: number): string | null {
    if (!this.drawnAt(x, y)) return null;
    const [cx, cy] = this.windowToCanvas(x, y);
    const id = this.model.drawableAt(cx, cy);
    return id == null ? null : this.areas.get(id) ?? null;
  }

  /** Whether a window point lies within NEAR_PIXELS of the box around the figure as posed now. */
  private nearFigure([x, y]: Point): boolean {
    const box = this.model.figureBox();
    if (!box) return false;
    const [cx, cy] = this.windowToCanvas(x, y);
    const reach = Math.abs(this.windowToCanvas(NEAR_PIXELS, 0)[0] - this.windowToCanvas(0, 0)[0]);
    return cx >= box[0] - reach && cx <= box[2] + reach && cy >= box[1] - reach && cy <= box[3] + reach;
  }

  private fallAsleep(index: number | null = null): void {
    const sleep = this.model.view.Sleep;
    this.sleeping = true;
    this.model.lookAt(0, -0.3);
    this.model.setExpression(sleep.Expression);
    this.model.auto.idleMotion = false;
    this.model.auto.eyeBlink = false;
    if (sleep.Motion == null) this.model.stopMotions();
    else if (index == null) this.model.startRandomMotion(sleep.Motion, PRIORITY_FORCE);
    else this.model.startMotion(sleep.Motion, index, PRIORITY_FORCE);
  }

  /**
   * Ends sleep: blinking, idle motions and the held (or no) expression come back, a repeat of the
   * Sleep motion stops, and Wake (or nothing) replaces the looping Sleep motion, unless the caller
   * starts a motion of its own right after.
   */
  private wake(playWake = true): void {
    this.idleSeconds = 0;
    if (!this.sleeping) return;
    const view = this.model.view;
    this.sleeping = false;
    if (this.repeatMotion?.[0] === view.Sleep.Motion) this.repeatMotion = null;
    this.model.lookAt(0, 0);
    this.model.setExpression(this.held ? this.heldExpression : null);
    this.model.auto.idleMotion = true;
    this.model.auto.eyeBlink = true;
    if (playWake && (view.Wake == null || !this.model.startRandomMotion(view.Wake, PRIORITY_FORCE))) this.model.stopMotions();
  }

  /** A motion from the menu (or its repeat): the Sleep motion means falling asleep, any other ends
   * sleep first. */
  private playChosen([group, index]: [string, number]): void {
    if (group === this.model.view.Sleep.Motion) {
      this.fallAsleep(index);
      return;
    }
    this.wake(false);
    this.model.startMotion(group, index, PRIORITY_FORCE);
  }

  private tickExpression(dt: number): void {
    if (this.expressionSeconds > 0) {
      this.expressionSeconds -= dt;
      // A reaction's expression ends; while held, the chosen one comes back.
      if (this.expressionSeconds <= 0 && !this.sleeping) this.model.setExpression(this.held ? this.heldExpression : null);
    }
  }

  onClick(x: number, y: number): string | null {
    const area = this.hitArea(x, y);
    if (area == null) return null;
    if (this.sleeping) {
      this.wake();
      return 'Wake';
    }
    this.idleSeconds = 0;
    const tap = this.model.view.Tap[area];
    if (tap.Motion != null) this.model.startRandomMotion(tap.Motion, PRIORITY_FORCE);
    if (tap.Expressions.length > 0) {
      this.model.setExpression(tap.Expressions[Math.floor(Math.random() * tap.Expressions.length)]);
      this.expressionSeconds = tap.Seconds;
    }
    return area;
  }

  /** The right-click menu: every expression and motion of the package, and the hold controls. */
  menuItems(): MenuItem[] {
    const labels = this.model.view.Labels;
    const motions: MenuItem[] = [];
    for (const key of this.model.motions.keys()) {
      const [group, index] = key.split('_');
      const idx = Number(index);
      motions.push({
        label  : labels.Motions[group][idx],
        id     : `motion:${group}:${idx}`,
        checked: this.held && this.lastMotion?.[0] === group && this.lastMotion?.[1] === idx,
      });
    }
    // Asleep, the face is the Sleep expression whatever is held: none shows as chosen until she wakes.
    const showsHeld = this.held && !this.sleeping;
    const hasCalm   = this.model.expressions.has('Calm');
    const expressions: MenuItem[] = hasCalm
      ? []
      : [{ label: '平静', id: 'expression:', type: 'checkbox', checked: showsHeld && !this.heldExpression }];
    for (const name of this.model.expressions.keys()) {
      const checked = name === 'Calm'
        ? showsHeld && (!this.heldExpression || this.heldExpression === 'Calm')
        : showsHeld && this.heldExpression === name;
      expressions.push({ label: labels.Expressions[name], id: `expression:${name}`, type: 'checkbox', checked });
    }
    const canRepeat = this.lastMotion != null && this.lastMotion[0] !== this.model.view.Sleep.Motion;
    return [
      { label: '表情', submenu: expressions },
      { label: '动作', submenu: motions },
      { label: '重复播放刚选的动作', id: 'repeat', type: 'checkbox', checked: this.repeatMotion != null, disabled: !canRepeat },
      { label: '', type: 'separator' },
      { label: '保持（不随机动作、不睡）', id: 'hold', type: 'checkbox', checked: this.held },
      { label: '恢复自动', id: 'auto', type: 'checkbox', checked: !this.held },
    ];
  }

  /** Runs a menu entry by its id; choosing an expression or a motion also holds. */
  runCommand(id: string): void {
    const [kind, ...rest] = id.split(':');
    if (kind === 'expression') {
      this.hold();
      const chosen = rest[0] || null;
      this.heldExpression = chosen === 'Calm' ? null : chosen;
      if (this.sleeping) this.wake();
      else this.model.setExpression(this.heldExpression);
    } else if (kind === 'motion') {
      this.hold();
      this.lastMotion = [rest[0], Number(rest[1])];
      if (this.repeatMotion) {
        this.repeatMotion = this.lastMotion[0] === this.model.view.Sleep.Motion ? null : this.lastMotion;
      }
      this.playChosen(this.lastMotion);
    } else if (id === 'repeat') {
      if (this.repeatMotion) {
        this.repeatMotion = null;
      } else if (this.lastMotion && this.lastMotion[0] !== this.model.view.Sleep.Motion) {
        this.repeatMotion = this.lastMotion;
        this.hold();
      }
    } else if (id === 'hold') {
      if (this.held) {
        this.release();
      } else {
        this.hold();
        this.wake();
      }
    } else if (id === 'auto') {
      this.release();
    }
  }

  private hold(): void {
    this.held = true;
    this.idleSeconds = 0;
  }

  private release(): void {
    this.held = false;
    this.heldExpression = null;
    this.lastMotion = null;
    this.repeatMotion = null;
    this.expressionSeconds = 0;
    this.idleSeconds = 0;
    this.nextActionIn = this.randomActionDelay();
    if (this.sleeping) this.wake();
    else this.model.setExpression(null);
  }

  update(dt: number): void {
    if (this.repeatMotion && this.model.motionFinished()) this.playChosen(this.repeatMotion);
    const cursorMoved = this.cursorMoved;
    this.cursorMoved = false;
    if (!this.petMode) {
      if (this.cursor) {
        this.model.lookAt((this.cursor[0] / window.innerWidth) * 2 - 1, 1 - (this.cursor[1] / window.innerHeight) * 2);
      }
      this.tickExpression(dt);
      return;
    }
    this.idleSeconds += dt;
    if (cursorMoved) this.cursorStillSeconds = 0;
    else this.cursorStillSeconds += dt;
    if (cursorMoved && this.cursor && this.nearFigure(this.cursor)) this.idleSeconds = 0;
    this.tickExpression(dt);
    if (this.cursor && !this.sleeping) {
      const attn = Math.max(0, 1 - Math.max(0, this.cursorStillSeconds - 4) / 2);
      const { LookCenter: center, LookReach: reach } = this.model.view;
      const [cx, cy] = this.windowToCanvas(this.cursor[0], this.cursor[1]);
      this.model.lookAt(Math.tanh((cx - center[0]) / reach) * attn, Math.tanh(-(cy - center[1]) / reach) * attn);
    }
    if (this.sleeping || this.held) return;
    if (this.idleSeconds > SLEEP_AFTER_SECONDS) {
      this.fallAsleep();
      return;
    }
    // An occasional action pre-empts the idle loop; if another action is still playing the
    // reservation fails and the next attempt comes a few seconds later.
    this.nextActionIn -= dt;
    if (this.nextActionIn <= 0) {
      const actions = this.model.view.Actions;
      const started = actions.length > 0 && this.model.startRandomMotion(actions[Math.floor(Math.random() * actions.length)], PRIORITY_NORMAL);
      this.nextActionIn = started ? this.randomActionDelay() : 3;
    }
  }
}
