// One Live2D model on the official Cubism Web Framework: loading, the per-frame update chain
// (motion, expression, eye blink, breath, look, physics, pose), starting motions (one whose
// cross-fade would reach a drawn set waits until the set is off), parameter overrides, drawing (with
// a renderer that can be rebuilt after a lost WebGL context) and hit tests on the deformed meshes.

import { CubismDefaultParameterId } from '@framework/cubismdefaultparameterid';
import { CubismModelSettingJson } from '@framework/cubismmodelsettingjson';
import { BreathParameterData, CubismBreath } from '@framework/effect/cubismbreath';
import { CubismEyeBlink } from '@framework/effect/cubismeyeblink';
import { CubismLook, LookParameterData } from '@framework/effect/cubismlook';
import { CubismIdHandle } from '@framework/id/cubismid';
import { CubismFramework } from '@framework/live2dcubismframework';
import { CubismMatrix44 } from '@framework/math/cubismmatrix44';
import { CubismUserModel } from '@framework/model/cubismusermodel';
import { ACubismMotion } from '@framework/motion/acubismmotion';
import { CubismBreathUpdater } from '@framework/motion/cubismbreathupdater';
import { CubismExpressionUpdater } from '@framework/motion/cubismexpressionupdater';
import { CubismEyeBlinkUpdater } from '@framework/motion/cubismeyeblinkupdater';
import { CubismLookUpdater } from '@framework/motion/cubismlookupdater';
import { CubismMotion } from '@framework/motion/cubismmotion';
import { CubismMotionQueueEntry } from '@framework/motion/cubismmotionqueueentry';
import { CubismMotionQueueEntryHandle } from '@framework/motion/cubismmotionqueuemanager';
import { CubismPhysicsUpdater } from '@framework/motion/cubismphysicsupdater';
import { CubismPoseUpdater } from '@framework/motion/cubismposeupdater';
import { CubismUpdateScheduler } from '@framework/motion/cubismupdatescheduler';
import { CubismShaderManager_WebGL } from '@framework/rendering/cubismshader_webgl';

const PRIORITY_IDLE = 1;
export const PRIORITY_NORMAL = 2;
export const PRIORITY_FORCE = 3;

/** Opacity below which a drawable counts as not shown (the faded-out closed eyes, open hand, ...). */
const SHOWN_OPACITY = 0.05;

/** Side of the texture clipped drawables (each iris inside its eye white) are masked through: at the
 * Framework's default 256 the mask edge comes out soft and stepped, at 2048 it matches the Editor. */
const MASK_BUFFER_SIZE = 2048;

/** Which automatic behaviours run each frame; tests switch them off to pose the model exactly. */
export interface AutoFlags {
  idleMotion: boolean;
  eyeBlink: boolean;
  breath: boolean;
  look: boolean;
  physics: boolean;
}

/** A reaction to a click on one hit area: a motion group (null: none in the package) and the
 * expressions one of which shows for so many seconds. */
export interface TapReaction {
  Motion: string | null;
  Expressions: string[];
  Seconds: number;
}

/** The stretch of a motion that shows a drawn set swapped in at one frame (the open notebook), in
 * seconds into the motion: the set is on from From until Until, and from Leave on the motion only
 * takes it off again (between From and Leave it holds still). */
export interface Hold {
  From: number;
  Leave: number;
  Until: number;
}

/** viewer.json, written next to the model3.json by live2d/rig/shell.py from the rig data: framing, hit
 * areas, gaze and the pet's behaviour, naming only motion groups and expressions the package has. */
export interface ViewConfig {
  /** Named canvas-pixel rectangles [x0, y0, x1, y1] to fit into the window (full, bust, head, ...). */
  Frames: Record<string, number[]>;
  /** Every drawable, by the area a click on it counts for. */
  HitAreas: Record<string, string[]>;
  /** Canvas point the gaze is measured from, and the distance (canvas pixels) that turns her fully. */
  LookCenter: number[];
  LookReach: number;
  /** The idle motion group, and the groups an occasional action is chosen from. */
  Idle: string;
  Actions: string[];
  Tap: Record<string, TapReaction>;
  Sleep: { Motion: string | null; Expression: string | null };
  Wake: string | null;
  /** Per motion group, one entry per motion of the group: the stretch where it shows a drawn set
   * (null, a group left out or no Holds at all: none). */
  Holds?: Record<string, (Hold | null)[]>;
  /** Menu names: per motion group in the group's order, and per expression. */
  Labels: { Motions: Record<string, string[]>; Expressions: Record<string, string> };
}

async function fetchBuffer(url: string): Promise<ArrayBuffer> {
  const response = await fetch(url);
  if (!response.ok) throw new Error(`${response.status} ${url}`);
  return response.arrayBuffer();
}

function loadImage(url: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const image = new Image();
    image.crossOrigin = 'anonymous';
    image.onload = () => resolve(image);
    image.onerror = () => reject(new Error(`image ${url}`));
    image.src = url;
  });
}

function uploadTexture(gl: WebGLRenderingContext, image: HTMLImageElement): WebGLTexture {
  const texture = gl.createTexture();
  gl.bindTexture(gl.TEXTURE_2D, texture);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
  gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, 1);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, image);
  gl.generateMipmap(gl.TEXTURE_2D);
  gl.bindTexture(gl.TEXTURE_2D, null);
  return texture;
}

/** Where a triangle mesh (vertex positions as x, y pairs; index triples) covers the point, as
 * its texture coordinates there (the triangle's UVs blended by the point's place in it), or null. */
function meshUvAt(vertices: Float32Array, indices: Uint16Array, uvs: Float32Array, x: number, y: number): number[] | null {
  for (let t = 0; t < indices.length; t += 3) {
    const [i, j, k] = [indices[t], indices[t + 1], indices[t + 2]];
    const ax = vertices[i * 2], ay = vertices[i * 2 + 1];
    const bx = vertices[j * 2], by = vertices[j * 2 + 1];
    const cx = vertices[k * 2], cy = vertices[k * 2 + 1];
    const area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
    if (Math.abs(area) < 1e-12) continue;
    const wb = ((x - ax) * (cy - ay) - (y - ay) * (cx - ax)) / area;
    const wc = ((bx - ax) * (y - ay) - (by - ay) * (x - ax)) / area;
    const wa = 1 - wb - wc;
    if (wa < -1e-6 || wb < -1e-6 || wc < -1e-6) continue;
    return [wa * uvs[i * 2] + wb * uvs[j * 2] + wc * uvs[k * 2], wa * uvs[i * 2 + 1] + wb * uvs[j * 2 + 1] + wc * uvs[k * 2 + 1]];
  }
  return null;
}

/** Model-to-clip projection matrix that fits a canvas-pixel rectangle into the given viewport aspect ratio. */
export function mvpMatrix(
  c: { originX: number; originY: number; ppu: number },
  rect: number[],
  aspect: number,
  margin: number,
): CubismMatrix44 {
  const [x0, y0, x1, y1] = rect;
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

/** Wraps an updater so its onLateUpdate only runs while enabled() returns true. */
function gateUpdater<T extends { onLateUpdate(model: unknown, dt: number): void }>(updater: T, enabled: () => boolean): T {
  const original = updater.onLateUpdate.bind(updater);
  updater.onLateUpdate = (model, dt) => {
    if (enabled()) original(model, dt);
  };
  return updater;
}

/** A layer counts as drawn at a point where its texture there is at least this opaque (times the
 * layer's own opacity): through the clear gaps of a hand in front of the face the face is hit, and
 * a click on a soft edge goes to the part that is mostly there.  A click on the faint outer rim
 * (shown, so the shell does not let it through, but under half opaque) gets no reaction. */
const DRAWN_ALPHA = 0.5;

export class ViewerModel extends CubismUserModel {
  setting: CubismModelSettingJson;
  readonly motions = new Map<string, CubismMotion>();
  readonly expressions = new Map<string, ACubismMotion>();
  /** An expression that changes nothing: starting it fades the current one out. */
  private neutralExpression: ACubismMotion | null = null;
  readonly auto: AutoFlags = { idleMotion: true, eyeBlink: true, breath: true, look: true, physics: true };
  /** Drawables a test hides to see which layer draws what. */
  readonly hidden = new Set<string>();
  /** Parameter values pinned after every updater, so a test sees exactly these values. */
  readonly overrides = new Map<string, number>();
  /** Voice level 0..1 from the microphone (main.ts, mic=1), opening the mouth over the motions; null when off. */
  lipSync: number | null = null;
  private readonly scheduler = new CubismUpdateScheduler();
  private motionUpdated = false;
  /** Starts the first idle cycle on the neutral breathing motion instead of a random side glance. */
  private idleStarted = false;
  /** The motion started last, as group_index; motionFinished() tells whether it still plays. */
  currentMotion: string | null = null;
  /** currentMotion's entry in the Framework's motion queue. */
  private playing: CubismMotionQueueEntryHandle = null;
  /** A motion asked for before currentMotion took its drawn set off; update() starts it. */
  private waiting: { key: string; priority: number } | null = null;
  /** Motions whose curves drive the eyelids; automatic blinking pauses while one plays. */
  private readonly blinkingMotions = new Set<string>();
  /** Motions whose curves already drive ParamBreath; CubismBreath leaves breath alone while one plays. */
  private readonly breathingMotions = new Set<string>();
  /** Smoothly fades held expressions out during non-Idle acting motions (and Sleep) so they do not conflict. */
  private expressionWeight = 1;
  private breathId: CubismIdHandle | null = null;
  /** Motions that show a drawn set (viewer.json Holds), by group_index. */
  private readonly holds = new Map<string, Hold>();
  private eyeBlinkIds: CubismIdHandle[] = [];
  private lipSyncIds: CubismIdHandle[] = [];
  /** The decoded textures, kept to upload again when a lost WebGL context comes back. */
  private readonly textureImages: HTMLImageElement[] = [];
  /** Each texture's alpha channel, read once the first time a point is tested against it. */
  private readonly textureAlpha = new Map<number, { alpha: Uint8Array; width: number; height: number }>();
  /** viewer.json next to the model3.json (see ViewConfig). */
  view: ViewConfig;

  /** Fetches the model with its viewer.json, motions, expressions, physics, pose and textures;
   * setUpRenderer draws it. */
  async load(modelJsonUrl: string) {
    const home = modelJsonUrl.substring(0, modelJsonUrl.lastIndexOf('/') + 1);
    const settingBuffer = await fetchBuffer(modelJsonUrl);
    this.setting = new CubismModelSettingJson(settingBuffer, settingBuffer.byteLength);
    const setting = this.setting;
    const [viewBuf, moc] = await Promise.all([
      fetchBuffer(home + 'viewer.json'),
      fetchBuffer(home + setting.getModelFileName()),
    ]);
    this.view = JSON.parse(new TextDecoder().decode(viewBuf));
    this.loadModel(moc, true);
    if (!this._model) throw new Error('moc3 failed to load (inconsistent or unsupported)');

    const exprBuffers = await Promise.all(
      Array.from({ length: setting.getExpressionCount() }, (_, i) => fetchBuffer(home + setting.getExpressionFileName(i))),
    );
    exprBuffers.forEach((buffer, i) => {
      const name = setting.getExpressionName(i);
      this.expressions.set(name, this.loadExpression(buffer, buffer.byteLength, name));
    });
    const neutral = new TextEncoder().encode(JSON.stringify({ Type: 'Live2D Expression', FadeInTime: 0.4, FadeOutTime: 0.4, Parameters: [] }));
    this.neutralExpression = this.loadExpression(neutral.buffer, neutral.byteLength, 'Neutral');
    if (this._expressionManager) {
      const exprUpdater = new CubismExpressionUpdater(this._expressionManager);
      const originalExpr = exprUpdater.onLateUpdate.bind(exprUpdater);
      exprUpdater.onLateUpdate = (model, dt) => {
        const w = this.expressionWeight;
        if (w <= 0) return;
        const count = model.getParameterCount();
        const saved = w < 1 ? Array.from({ length: count }, (_, i) => model.getParameterValueByIndex(i)) : null;
        originalExpr(model, dt);
        if (saved) {
          for (let i = 0; i < count; i++) {
            const next = model.getParameterValueByIndex(i);
            if (next !== saved[i]) model.setParameterValueByIndex(i, saved[i] + (next - saved[i]) * w);
          }
        }
      };
      this.scheduler.addUpdatableList(exprUpdater);
    }
    if (setting.getPhysicsFileName()) {
      const buffer = await fetchBuffer(home + setting.getPhysicsFileName());
      this.loadPhysics(buffer, buffer.byteLength);
      if (this._physics) {
        this.scheduler.addUpdatableList(gateUpdater(new CubismPhysicsUpdater(this._physics), () => this.auto.physics));
      }
    }
    if (setting.getPoseFileName()) {
      const buffer = await fetchBuffer(home + setting.getPoseFileName());
      this.loadPose(buffer, buffer.byteLength);
      if (this._pose) this.scheduler.addUpdatableList(new CubismPoseUpdater(this._pose));
    }
    if (setting.getEyeBlinkParameterCount() > 0) {
      this._eyeBlink = CubismEyeBlink.create(setting);
      // Blink automatically unless switched off or the playing motion animates the eyelids itself.
      const updater = new CubismEyeBlinkUpdater(
        () => !this.auto.eyeBlink || (this.motionUpdated && this.blinkingMotions.has(this.currentMotion)), this._eyeBlink);
      this.scheduler.addUpdatableList(updater);
    }
    for (let i = 0; i < setting.getEyeBlinkParameterCount(); i++) this.eyeBlinkIds.push(setting.getEyeBlinkParameterId(i));
    for (let i = 0; i < setting.getLipSyncParameterCount(); i++) this.lipSyncIds.push(setting.getLipSyncParameterId(i));

    const id = (name: string) => CubismFramework.getIdManager().getId(name);
    // A slow sway of head and body and the breath on top of whatever plays, and the head and eyes
    // following the cursor, in parameter units (ParamAngleX/Y/Z ±30, ParamBodyAngleX ±10).
    this.breathId = id(CubismDefaultParameterId.ParamBreath);
    this._breath = CubismBreath.create();
    this._breath.setParameters([
      new BreathParameterData(id(CubismDefaultParameterId.ParamAngleX), 0.0, 2.2, 6.5345, 0.5),
      new BreathParameterData(id(CubismDefaultParameterId.ParamAngleY), 0.0, 2.0, 3.5345, 0.5),
      new BreathParameterData(id(CubismDefaultParameterId.ParamAngleZ), 0.0, 1.8, 5.5345, 0.5),
      new BreathParameterData(id(CubismDefaultParameterId.ParamBodyAngleX), 0.0, 2.0, 15.5345, 0.5),
      new BreathParameterData(this.breathId, 0.5, 0.5, 3.2345, 1),
    ]);
    const breathUpdater = new CubismBreathUpdater(this._breath);
    const originalBreath = breathUpdater.onLateUpdate.bind(breathUpdater);
    breathUpdater.onLateUpdate = (model, dt) => {
      if (!this.auto.breath) return;
      const skipBreath = this.motionUpdated && this.currentMotion != null && this.breathingMotions.has(this.currentMotion);
      const saved = skipBreath && this.breathId ? model.getParameterValueById(this.breathId) : null;
      originalBreath(model, dt);
      if (saved != null && this.breathId) model.setParameterValueById(this.breathId, saved);
    };
    this.scheduler.addUpdatableList(breathUpdater);

    const look = CubismLook.create();
    look.setParameters([
      new LookParameterData(id(CubismDefaultParameterId.ParamAngleX), 12.5, 0.0, 0.0),
      new LookParameterData(id(CubismDefaultParameterId.ParamAngleY), 0.0, 16.0, 0.0),
      new LookParameterData(id(CubismDefaultParameterId.ParamAngleZ), 0.0, 0.0, -14.0),
      new LookParameterData(id(CubismDefaultParameterId.ParamBodyAngleX), 6.5, 0.0, 0.0),
      new LookParameterData(id(CubismDefaultParameterId.ParamEyeBallX), 1.0, 0.0, 0.0),
      new LookParameterData(id(CubismDefaultParameterId.ParamEyeBallY), 0.0, 1.0, 0.0),
    ]);
    this.scheduler.addUpdatableList(gateUpdater(new CubismLookUpdater(look, this._dragManager), () => this.auto.look));
    this.scheduler.sortUpdatableList();

    const motionSpecs: { group: string; index: number; file: string }[] = [];
    for (let g = 0; g < setting.getMotionGroupCount(); g++) {
      const group = setting.getMotionGroupName(g);
      for (let i = 0; i < setting.getMotionCount(group); i++) {
        motionSpecs.push({ group, index: i, file: setting.getMotionFileName(group, i) });
      }
    }
    const [motionBuffers, textures] = await Promise.all([
      Promise.all(motionSpecs.map((spec) => fetchBuffer(home + spec.file))),
      Promise.all(Array.from({ length: setting.getTextureCount() }, (_, i) => loadImage(home + setting.getTextureFileName(i)))),
    ]);
    motionSpecs.forEach(({ group, index }, idx) => {
      const buffer = motionBuffers[idx];
      const json = JSON.parse(new TextDecoder().decode(buffer));
      const curves = json.Curves ?? [];
      if (curves.some((curve: { Id: string }) => curve.Id === 'ParamEyeLOpen' || curve.Id === 'ParamEyeROpen')) {
        this.blinkingMotions.add(`${group}_${index}`);
      }
      if (curves.some((curve: { Id: string }) => curve.Id === 'ParamBreath')) {
        this.breathingMotions.add(`${group}_${index}`);
      }
      const hold = this.view.Holds?.[group]?.[index];
      if (hold) this.holds.set(`${group}_${index}`, hold);
      const motion = this.loadMotion(buffer, buffer.byteLength, `${group}_${index}`, null, null, setting, group, index);
      if (motion) {
        // The Framework ignores Meta.Loop unless told: loop exactly the motions that ask for it, and
        // run each loop straight on: fading in again every time round lets the pose underneath through
        // (she would open her eyes and lift her head every few seconds in her sleep).
        motion.setLoop(Boolean(json.Meta?.Loop));
        motion.setLoopFadeIn(false);
        motion.setEffectIds(this.eyeBlinkIds, this.lipSyncIds);
        this.motions.set(`${group}_${index}`, motion);
      }
    });
    this.textureImages.push(...textures);
    // Pose the meshes at the default parameters, so geometry queries work before the first update.
    this._model.update();
    this.setInitialized(true);
  }

  /**
   * Creates the renderer on gl and uploads the textures, after loading and again whenever a lost
   * WebGL context is restored.  Resolves once the shaders, which the Framework fetches and compiles
   * asynchronously, are ready to draw with.
   */
  async setUpRenderer(gl: WebGLRenderingContext, shaderPath: string, width: number, height: number, maskBufferSize = MASK_BUFFER_SIZE): Promise<void> {
    // The Framework caches compiled shaders per context object, and a restored context is the same
    // object with none of its programs left: drop the cache so they are compiled again.
    CubismShaderManager_WebGL.deleteInstance();
    this.createRenderer(width, height);
    const renderer = this.getRenderer();
    renderer.setClippingMaskBufferSize(maskBufferSize); // before startUp, which hands the masks their GL targets
    renderer.startUp(gl);
    renderer.loadShaders(shaderPath);
    renderer.setIsPremultipliedAlpha(true);
    this.textureImages.forEach((image, i) => renderer.bindTexture(i, uploadTexture(gl, image)));
    const shader = CubismShaderManager_WebGL.getInstance().getShader(gl);
    while (!shader._isShaderLoaded) {
      if (!shader._isShaderLoading) throw new Error(`shaders failed to load from ${shaderPath}`);
      await new Promise((resolve) => setTimeout(resolve, 20));
    }
  }

  /**
   * Starts a motion cross-fading over the playing one, if the priority lets it.  A cross-fade would
   * turn the one-frame swap of a drawn set into a ramp (the set half shown, the arms of both sets
   * mixed), so while the playing motion has a drawn set it has not taken off yet (Holds), the
   * asked-for motion waits, keeping its reserved priority, for the next update to start it (see
   * there).  A later request replaces the waiting one.
   */
  startMotion(group: string, index: number, priority = PRIORITY_NORMAL): boolean {
    const key = `${group}_${index}`;
    if (!this.motions.has(key)) return false;
    if (priority === PRIORITY_FORCE) {
      this._motionManager.setReservePriority(priority);
    } else if (!this._motionManager.reserveMotion(priority)) {
      return false;
    }
    if (this.playingHold()) this.waiting = { key, priority };
    else this.play(key, priority);
    return true;
  }

  /** currentMotion's hold, its time in seconds as last shown and its queue entry, until it has taken
   * its drawn set off (time < Until); null otherwise. */
  private playingHold(): { hold: Hold; time: number; entry: CubismMotionQueueEntry } | null {
    const hold = this.holds.get(this.currentMotion);
    if (!hold) return null;
    const entry = this._motionManager.getCubismMotionQueueEntry(this.playing);
    if (!entry?.isStarted()) return null;
    const time = entry.getStateTime() - entry.getStartTime();
    return time < hold.Until ? { hold, time, entry } : null;
  }

  /** Starts a motion in the Framework's queue now (startMotion and update decide when). */
  private play(key: string, priority: number): void {
    this.playing = this._motionManager.startMotionPriority(this.motions.get(key), false, priority);
    this.currentMotion = key;
  }

  startRandomMotion(group: string, priority = PRIORITY_NORMAL): boolean {
    const count = this.setting.getMotionCount(group);
    if (count === 0) return false;
    return this.startMotion(group, Math.floor(Math.random() * count), priority);
  }

  stopMotions(): void {
    // A waiting motion goes too, and the priority it reserved with it.
    this.waiting = null;
    this._motionManager.setReservePriority(0);
    this._motionManager.stopAllMotions();
    // The manager keeps the stopped motion's priority until its next update, and it updates only
    // while something plays: without this the idle loop (a lower priority) could not start again.
    this._motionManager.updateMotion(this._model, 0);
  }

  /** Fades to the named expression, or with null fades the current one out. */
  setExpression(name: string | null): void {
    const expression = name == null ? this.neutralExpression : this.expressions.get(name);
    if (expression) this._expressionManager.startMotion(expression, false);
  }

  /** Drops every expression at once (tests start each shot from a clean face). */
  clearExpressions(): void {
    this._expressionManager.stopAllMotions();
  }

  /** Puts every hair, bow and skirt pendulum back at rest (tests start each shot from a still model). */
  resetPhysics(): void {
    this._physics?.initialize();
  }

  motionFinished(): boolean {
    return this._motionManager.isFinished();
  }

  /** Points the head and eyes at (x, y) in view space, both in [-1, 1]. */
  lookAt(x: number, y: number): void {
    this.setDragging(x, y);
  }

  update(deltaSeconds: number): void {
    // Every parameter starts the frame at its default and the motion, expression and automatic
    // behaviours drive it from there, so nothing an interrupted or finished motion set lingers
    // (a waving arm would otherwise stay up after the wave is cut short).
    for (let i = 0; i < this._model.getParameterCount(); i++) {
      this._model.setParameterValueByIndex(i, this._model.getParameterDefaultValue(i));
    }
    this.motionUpdated = false;
    // A waiting motion starts now if the playing one, beginning its fade-out this frame, is gone by
    // the time its set comes on (From), or else once the set is off again (Until).  Meanwhile, as
    // soon as the set is on, the playing motion skips ahead to Leave (the hold before Leave is still,
    // so the skip does not show): the three times its queue entry recorded move back by the same
    // amount, as if it had started that much earlier, its start (the motion's time counts from it),
    // its fade-in's start and its end (a looping motion's -1, none, stays negative).
    if (this.waiting) {
      const held = this.playingHold();
      if (!held || held.time + deltaSeconds + held.entry.getCubismMotion().getFadeOutTime() <= held.hold.From) {
        this.play(this.waiting.key, this.waiting.priority);
        this.waiting = null;
      } else if (held.time >= held.hold.From && held.time < held.hold.Leave) {
        const skip = held.hold.Leave - held.time;
        held.entry.setStartTime(held.entry.getStartTime() - skip);
        held.entry.setFadeInStartTime(held.entry.getFadeInStartTime() - skip);
        held.entry.setEndTime(held.entry.getEndTime() - skip);
      }
    }
    if (this._motionManager.isFinished()) {
      if (this.auto.idleMotion) {
        if (!this.idleStarted) {
          this.idleStarted = true;
          this.startMotion(this.view.Idle, 0, PRIORITY_IDLE);
        } else {
          this.startRandomMotion(this.view.Idle, PRIORITY_IDLE);
        }
      }
    } else {
      this.motionUpdated = this._motionManager.updateMotion(this._model, deltaSeconds);
    }
    // Acting motions (anything outside Idle) choreograph their own face curves; fade the held
    // expression out smoothly while one plays so it never fights the motion (e.g. grinning in sleep).
    const acting = this.motionUpdated && this.currentMotion != null && !this.currentMotion.startsWith(`${this.view.Idle}_`);
    const targetWeight = acting ? 0 : 1;
    const rate = acting ? 1 / 0.15 : 1 / 0.35;
    this.expressionWeight += Math.max(-rate * deltaSeconds, Math.min(rate * deltaSeconds, targetWeight - this.expressionWeight));
    // The voice opens the mouth on top of whatever the motion does with it.
    if (this.lipSync != null) {
      for (const id of this.lipSyncIds) this._model.addParameterValueById(id, this.lipSync, 0.9);
    }
    // Pinned values go in before the automatic behaviours, so physics reacts to them, and again
    // after, so look and breath cannot move them.
    this.applyOverrides();
    this.scheduler.onLateUpdate(this._model, deltaSeconds);
    this.applyOverrides();
    this._model.update();
    if (this.hidden.size) {
      const drawables = this._model.getModel().drawables;
      for (let i = 0; i < drawables.count; i++) {
        if (this.hidden.has(drawables.ids[i])) drawables.opacities[i] = 0;
      }
    }
  }

  private applyOverrides(): void {
    for (const [name, value] of this.overrides) {
      this._model.setParameterValueById(CubismFramework.getIdManager().getId(name), value);
    }
  }

  /** Clears the canvas to transparent and draws the model into the width × height viewport. */
  draw(gl: WebGLRenderingContext, mvp: CubismMatrix44, width: number, height: number): void {
    gl.viewport(0, 0, width, height);
    gl.clearColor(0, 0, 0, 0);
    gl.clear(gl.COLOR_BUFFER_BIT);
    this.getRenderer().setMvpMatrix(mvp);
    this.getRenderer().setRenderState(gl.getParameter(gl.FRAMEBUFFER_BINDING), [0, 0, width, height]);
    this.getRenderer().drawModel();
  }

  /** Canvas geometry of the model in pixels, as stored in the moc3. */
  canvas() {
    const info = this._model.getModel().canvasinfo;
    return {
      width: info.CanvasWidth,
      height: info.CanvasHeight,
      originX: info.CanvasOriginX,
      originY: info.CanvasOriginY,
      ppu: info.PixelsPerUnit,
    };
  }

  parameterValue(name: string): number {
    return this._model.getParameterValueById(CubismFramework.getIdManager().getId(name));
  }

  /** Bounding box in canvas pixels of a drawable's current vertices, or null if absent. */
  drawableBox(drawableId: string): number[] | null {
    const index = this._model.getDrawableIndex(CubismFramework.getIdManager().getId(drawableId));
    return index < 0 ? null : this.vertexBox(index);
  }

  /** Bounding box in canvas pixels of every drawable shown now: the whole figure as posed. */
  figureBox(): number[] | null {
    let box: number[] | null = null;
    for (let i = 0; i < this._model.getDrawableCount(); i++) {
      if (!this.shown(i)) continue;
      const [x0, y0, x1, y1] = this.vertexBox(i);
      box = box ? [Math.min(box[0], x0), Math.min(box[1], y0), Math.max(box[2], x1), Math.max(box[3], y1)] : [x0, y0, x1, y1];
    }
    return box;
  }

  /**
   * The drawable drawn topmost at a canvas pixel: among the shown ones whose current (deformed)
   * mesh covers it, the first from the top whose texture is drawn there (a mesh also covers the
   * clear gaps of its drawing, between a hand's fingers), or null over empty space.  Clipping
   * masks are not applied (every clipped part lies on the face).
   */
  drawableAt(x: number, y: number): string | null {
    const c = this.canvas();
    const modelX = (x - c.originX) / c.ppu;
    const modelY = (c.originY - y) / c.ppu;
    const orders = this._model.getRenderOrders();
    const byOrder = Array.from({ length: this._model.getDrawableCount() }, (_, i) => i).sort((a, b) => orders[b] - orders[a]);
    for (const i of byOrder) {
      if (!this.shown(i)) continue;
      const uv = meshUvAt(this._model.getDrawableVertices(i), this._model.getDrawableVertexIndices(i),
        this._model.getDrawableVertexUvs(i), modelX, modelY);
      if (uv && this.textureAlphaAt(this._model.getDrawableTextureIndex(i), uv) * this._model.getDrawableOpacity(i) >= DRAWN_ALPHA) {
        return this._model.getModel().drawables.ids[i];
      }
    }
    return null;
  }

  /** The texture's opacity 0..1 at texture coordinates ``uv`` (v up, as the meshes store them). */
  private textureAlphaAt(texture: number, uv: number[]): number {
    let entry = this.textureAlpha.get(texture);
    if (!entry) {
      const image = this.textureImages[texture];
      const canvas = document.createElement('canvas');
      canvas.width = image.naturalWidth;
      canvas.height = image.naturalHeight;
      const context = canvas.getContext('2d', { willReadFrequently: true });
      if (!context) return 1;
      context.drawImage(image, 0, 0);
      const rgba = context.getImageData(0, 0, canvas.width, canvas.height).data;
      const alpha = new Uint8Array(canvas.width * canvas.height);
      for (let p = 0; p < alpha.length; p++) alpha[p] = rgba[p * 4 + 3];
      entry = { alpha, width: canvas.width, height: canvas.height };
      this.textureAlpha.set(texture, entry);
    }
    const x = Math.min(entry.width - 1, Math.max(0, Math.floor(uv[0] * entry.width)));
    const y = Math.min(entry.height - 1, Math.max(0, Math.floor((1 - uv[1]) * entry.height)));
    return entry.alpha[y * entry.width + x] / 255;
  }

  private shown(index: number): boolean {
    return this._model.getDrawableDynamicFlagIsVisible(index) && this._model.getDrawableOpacity(index) >= SHOWN_OPACITY;
  }

  private vertexBox(index: number): number[] {
    const vertices = this._model.getDrawableVertices(index);
    const c = this.canvas();
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (let i = 0; i < vertices.length; i += 2) {
      const x = c.originX + vertices[i] * c.ppu;
      const y = c.originY - vertices[i + 1] * c.ppu;
      x0 = Math.min(x0, x); y0 = Math.min(y0, y); x1 = Math.max(x1, x); y1 = Math.max(y1, y);
    }
    return [x0, y0, x1, y1];
  }
}
