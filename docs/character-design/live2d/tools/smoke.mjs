// Smoke test of a runtime package in the viewer's interactive modes, in real time, in headless
// Chrome: live (the page an OBS browser source shows) and pet (the desktop pet's page, with a
// stand-in for the Electron shell; Electron itself is not started).  Every motion group, expression
// and hit area it uses is read from the package (model3.json and viewer.json).
//
//   node live2d/tools/smoke.mjs <model3.json under docs/character-design> [out dir]
//
// Package: the moc3 is moc version 5 or older, the newest VTube Studio 1.35's Cubism Core reads.
// Both modes: every motion plays and every expression reaches its values (Calm, which only holds the
// face at rest, keeps it there), each leaving a frame strip
// (<mode>_motion_<group>_<i>.png, <mode>_expression_<name>.png); a click on each hit area counts
// for that area and plays its reaction; the page throws nothing.
// Live: idle motion moves her; a lost WebGL context hides the canvas with a notice and a restored one
// draws her again; a missing model shows a visible error; with mic=1 Chrome's fake microphone opens
// the mouth, a silent microphone keeps it shut, a permission never answered leaves her moving with a
// notice.
// Framing: in a 16:9 bust picture, a 9:16 full picture and the pet's window (the full frame as the
// desktop pet sizes it) nothing drawn touches the sides or top on any frame of any action.
// Holds: a motion that swaps in the drawn set ParamPoseRead turns on, asked to give way while the set
// is on or just before it comes on, shows the set fully or not at all on every frame, shows it for no
// longer than the stretch viewer.json Holds gives for taking it off, and the motion asked for last
// plays (a motion with the set and no Holds entry fails).
// Pet: the gaze follows the cursor; a drag and Ctrl+wheel reach the shell as moves and zoom steps
// and the page never zooms; clicks go through where she leaves a still cursor; an empty spot inside
// the head's box gets no reaction; an action starts when due; the cursor moving near her postpones
// sleep and far away it does not; left alone she falls asleep, sleeps on with her eyes shut where the
// Sleep motion loops, and a click wakes her; a right-click asks for the menu of every expression and
// motion; a chosen expression stays while actions and sleep wait, a chosen motion plays, releasing
// fades the expression out; what was chosen survives the shell reloading the page, the reloaded page
// asks the shell for click-through from its first test, and a one-shot motion chosen before the
// reload (sleep, ended since) is not played again.
// Writes smoke.json with every check; exits non-zero when one fails.
import fs from 'node:fs';
import path from 'node:path';
import { openViewer, pipelineDir } from './browser.mjs';

const [model, rawOutDir] = process.argv.slice(2);
const outDir = rawOutDir ?? path.join(pipelineDir, 'local/work', `smoke-${path.basename(path.dirname(model))}`);
fs.mkdirSync(outDir, { recursive: true });
const home = path.dirname(path.join(pipelineDir, model));
const read = (file) => JSON.parse(fs.readFileSync(path.join(home, file), 'utf8'));
const setting = read(path.basename(model));
const view = read('viewer.json');
const motions = Object.entries(setting.FileReferences.Motions).flatMap(([group, entries]) =>
  entries.map((entry, index) => ({ group, index, seconds: read(entry.File).Meta.Duration })));
// moves: the expression changes something (Calm only holds the face at rest)
const expressions = setting.FileReferences.Expressions.map((entry) => {
  const parameters = read(entry.File).Parameters;
  const moves = parameters.some((p) => (p.Blend === 'Add' ? p.Value !== 0 : p.Blend === 'Multiply' ? p.Value !== 1 : true));
  return { name: entry.Name, ids: parameters.map((p) => p.Id), parameters, moves };
});
// what moves by itself under a held expression, the idle motions (a smile in the head tilt) and the
// automatic blink: the expression is read on the rest
const selfMoving = new Set([
  ...(setting.Groups ?? []).filter((group) => group.Name === 'EyeBlink').flatMap((group) => group.Ids),
  ...(setting.FileReferences.Motions[view.Idle] ?? []).flatMap((entry) => read(entry.File).Curves.map((c) => c.Id)),
]);

/** The values an expression's parameters head for from the given values (Add, Multiply or Overwrite). */
function targets(parameters, from) {
  return Object.fromEntries(parameters.map((p) => [p.Id, p.Blend === 'Add' ? from[p.Id] + p.Value : p.Blend === 'Multiply' ? from[p.Id] * p.Value : p.Value]));
}

const STRIP_FRAMES = 6;      // frames per motion strip
const STRIP_HEIGHT = 240;    // height of a strip cell, pixels
const HOLD_MARGIN  = 0.05;   // seconds past Until − Leave a drawn set may stay shown after a request
const HOLD_WATCH   = 0.5;    // seconds the motion asked for last is watched once it plays
const ROUNDING     = 1e-4;   // float32 rounding the Core leaves on an opacity of 0 or 1 (1 can come out as 0.99999994)
const wait = (seconds) => new Promise((resolve) => setTimeout(resolve, seconds * 1000));
const results = [];

function check(name, ok, detail) {
  results.push({ name, ok, detail });
  console.log(`${ok ? 'ok  ' : 'FAIL'} ${name} ${JSON.stringify(detail)}`);
}

async function values(page, ids) {
  return Object.fromEntries(await page.evaluate(`(${JSON.stringify(ids)}).map((id) => [id, window.viewer.value(id)])`));
}

async function click(page, [x, y], button = 'left') {
  await page.mouse('mousePressed', x, y, button === 'left' ? 1 : 2, button);
  await page.mouse('mouseReleased', x, y, 0, button);
}

/** Evaluates until done(value) holds or the time runs out; returns the last value. */
async function poll(page, expression, done, seconds) {
  let value = null;
  for (let i = 0; i < seconds * 10; i++) {
    value = await page.evaluate(expression).catch(() => null);
    if (value != null && done(value)) break;
    await wait(0.1);
  }
  return value;
}

// In-page helpers: grab() copies the picture into a labelled strip cell, strip() joins the cells
// grabbed since the last strip into one PNG (base64).  The WebGL canvas keeps its last frame.
const HELPERS = `window.smoke = {
  cells: [],
  grab(label) {
    const s = document.getElementById('stage'), h = ${STRIP_HEIGHT}, w = Math.round(s.width * h / s.height);
    const c = document.createElement('canvas'); c.width = w; c.height = h + 18;
    const g = c.getContext('2d'); g.fillStyle = '#cdcdcd'; g.fillRect(0, 0, w, h + 18); g.drawImage(s, 0, 0, w, h);
    g.fillStyle = '#000'; g.font = '12px sans-serif'; g.fillText(label, 3, h + 13); this.cells.push(c);
  },
  strip() {
    const c = document.createElement('canvas'); c.width = this.cells.reduce((sum, cell) => sum + cell.width + 4, 0); c.height = this.cells[0].height;
    const g = c.getContext('2d'); let x = 0; for (const cell of this.cells) { g.drawImage(cell, x, 0); x += cell.width + 4; }
    this.cells = []; return c.toDataURL('image/png').split(',')[1];
  },
};`;

async function saveStrip(page, name) {
  fs.writeFileSync(path.join(outDir, `${name}.png`), Buffer.from(await page.evaluate('window.smoke.strip()'), 'base64'));
}

/** Stand-in for the desktop pet's shell (live2d/desktop/preload.js): records what the page asks of it. */
const STAND_IN_SHELL = 'window.petShell = { drag() { window.drags = (window.drags ?? 0) + 1; }, setClickThrough(t) { window.through = t; }, '
  + 'showMenu(items) { window.shownMenu = items; }, zoom(steps) { (window.zooms ??= []).push(steps); } };';
const command = (id) => `window.viewer.pet.runCommand(${JSON.stringify(id)})`;

/** The viewer's notice (text and whether it can be seen), or null when there is none. */
const NOTICE = `(() => {
  const el = document.getElementById('viewer-notice');
  if (!el) return null;
  const r = el.getBoundingClientRect(), s = getComputedStyle(el);
  return { text: el.textContent, visible: r.width > 20 && r.height > 10 && r.top >= 0 && r.bottom <= innerHeight
    && s.display !== 'none' && s.visibility !== 'hidden' && s.backgroundColor !== 'rgba(0, 0, 0, 0)' };
})()`;

/** Rendered alpha at a window pixel. */
const alphaAt = ([x, y]) => `(() => { const gl = document.getElementById('stage').getContext('webgl'); const p = new Uint8Array(4);
  gl.readPixels(${Math.round(x)}, gl.drawingBufferHeight - 1 - ${Math.round(y)}, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, p); return p[3]; })()`;

/** Window point inside an area: the middle of the box of its largest drawable, a little below the
 * centre (on the face rather than the hair for the head). */
const areaPoint = (area) => `(() => { const v = window.viewer;
  const boxes = ${JSON.stringify(view.HitAreas[area])}.map((id) => v.drawableBox(id));
  const b = boxes.reduce((a, c) => ((c[2] - c[0]) * (c[3] - c[1]) > (a[2] - a[0]) * (a[3] - a[1]) ? c : a));
  return v.canvasToWindow((b[0] + b[2]) / 2, b[1] + (b[3] - b[1]) * 0.55); })()`;

/** The empty spot (nothing drawn within 3 pixels) closest to the middle of a head drawable's box. */
const EMPTY_IN_HEAD = `(() => {
  const v = window.viewer, gl = document.getElementById('stage').getContext('webgl');
  const w = gl.drawingBufferWidth, h = gl.drawingBufferHeight, px = new Uint8Array(w * h * 4);
  gl.readPixels(0, 0, w, h, gl.RGBA, gl.UNSIGNED_BYTE, px);
  const alpha = (x, y) => (x < 0 || y < 0 || x >= w || y >= h ? 0 : px[((h - 1 - y) * w + x) * 4 + 3]);
  const clear = (x, y) => { for (let dy = -3; dy <= 3; dy++) for (let dx = -3; dx <= 3; dx++) if (alpha(x + dx, y + dy)) return false; return true; };
  let best = null;
  for (const id of ${JSON.stringify(view.HitAreas.Head)}) {
    const b = v.drawableBox(id), [x0, y0] = v.canvasToWindow(b[0], b[1]).map(Math.round), [x1, y1] = v.canvasToWindow(b[2], b[3]).map(Math.round);
    for (let y = y0; y <= y1; y++) for (let x = x0; x <= x1; x++) {
      const d = Math.hypot(x - (x0 + x1) / 2, y - (y0 + y1) / 2);
      if ((!best || d < best[2]) && clear(x, y)) best = [x, y, d];
    }
  }
  return best && best.slice(0, 2);
})()`;

const REACTION = '({ motion: window.viewer.model.currentMotion, expressionSeconds: window.viewer.pet.expressionSeconds })';

/** What the pet's menu shows as chosen (held, repeat, the checked expression's id), whether she sleeps and the motion playing. */
const CHOSEN = `(() => { const items = window.viewer.pet.menuItems(), item = (label) => items.find((entry) => entry.label === label);
  return { held: item('保持（不随机动作、不睡）')?.checked, repeat: item('重复播放刚选的动作')?.checked,
    expression: (item('表情')?.submenu ?? []).find((entry) => entry.checked)?.id ?? null,
    sleeping: window.viewer.pet.sleeping, motion: window.viewer.model.currentMotion }; })()`;

/** Reloads the page, as the desktop pet's shell does to change edition, and waits until the viewer is ready again. */
async function reload(page) {
  await page.send('Page.reload', {});
  await poll(page, 'window.viewer && window.viewer.ready ? window.viewer.ready.then(() => "ok", () => "error") : null', (value) => value === 'ok', 20);
  await wait(1.0);
}

/** A click on each hit area counts for it and plays the area's reaction (its motion when the package
 * has one, an expression for a while when it lists some). */
async function tapChecks(page, mode) {
  for (const [area, tap] of Object.entries(view.Tap)) {
    await page.evaluate('window.viewer.stopMotions(); window.viewer.pet.expressionSeconds = 0');
    await wait(0.6);
    const at = await page.evaluate(areaPoint(area));
    const counted = await page.evaluate(`window.viewer.pet.hitArea(${at[0]}, ${at[1]})`);
    await click(page, at);
    await wait(0.4);
    const reaction = await page.evaluate(REACTION);
    await page.screenshot(path.join(outDir, `${mode}_tap_${area}.png`));
    check(`${mode}: a click on the ${area} counts for it and plays its reaction`,
      counted === area && (tap.Motion == null || String(reaction.motion).startsWith(tap.Motion))
        && (tap.Expressions.length === 0 || reaction.expressionSeconds > 0), { at: at.map(Math.round), counted, ...reaction, tap });
    await wait(tap.Seconds);
  }
}

/** Every motion and expression plays, with a frame strip each; start and stop are mode's way of
 * playing them (the viewer's calls in live mode, the menu's commands in pet mode). */
async function playEverything(page, mode, start) {
  await page.evaluate(HELPERS);
  await page.evaluate('window.viewer.setAuto({ eyeBlink: false })');
  for (const { group, index, seconds } of motions) {
    await page.evaluate(start.motion(group, index));
    const startedAt = Date.now();
    let playing = null;
    for (let i = 0; i < STRIP_FRAMES; i++) {
      const t = (seconds * i) / (STRIP_FRAMES - 1);
      await wait(Math.max(0, t - (Date.now() - startedAt) / 1000));
      if (i === 0) playing = await page.evaluate('window.viewer.model.currentMotion');
      await page.evaluate(`window.smoke.grab(${JSON.stringify(`${group}_${index} ${t.toFixed(1)}s`)})`);
    }
    await saveStrip(page, `${mode}_motion_${group}_${index}`);
    check(`${mode}: motion ${group}_${index} plays`, playing === `${group}_${index}`, { playing });
    await page.evaluate(start.stop);
  }
  // the expressions are read with no motion playing: idle motions move the face too (a smile in the head tilt)
  await page.evaluate('window.viewer.setAuto({ idleMotion: false }); window.viewer.stopMotions()');
  for (const { name, ids, parameters, moves } of expressions) {
    const before = await values(page, ids);
    const target = targets(parameters, before);
    await page.evaluate(start.expression(name));
    for (const [t, pause] of [[0, 0], [0.25, 0.25], [0.5, 0.25], [1, 0.5]]) {
      await wait(pause);
      await page.evaluate(`window.smoke.grab(${JSON.stringify(`${name} ${t}s`)})`);
    }
    const after = await values(page, ids);
    await saveStrip(page, `${mode}_expression_${name}`);
    // one changed parameter reaching its value is enough (the gaze follows the cursor in pet mode); Calm keeps the rest
    check(`${mode}: expression ${name} shows`, moves
      ? ids.some((id) => target[id] !== before[id] && Math.abs(after[id] - target[id]) < 0.1)
      : ids.every((id) => Math.abs(after[id] - before[id]) < 0.05), { before, after });
    await page.evaluate(start.stop);
    await wait(0.8);
  }
  await page.evaluate('window.viewer.setAuto({ eyeBlink: true, idleMotion: true })');
}

/** The package's moc3 is a version VTube Studio 1.35 loads (the version is the little-endian uint32
 * after the "MOC3" signature). */
function packageChecks() {
  const newest = 5;  // the newest moc version VTube Studio 1.35's Cubism Core reads
  const version = fs.readFileSync(path.join(home, setting.FileReferences.Moc)).readUInt32LE(4);
  check(`package: ${setting.FileReferences.Moc} is moc version ${newest} or older (VTube Studio 1.35)`, version <= newest, { version });
}

async function liveChecks() {
  const page = await openViewer({ model, mode: 'live', size: [420, 640], frame: 'full', bg: '#f1ece4' });
  // VTS 按模型单位取景，网页会按像素框自动居中，因此单看网页截图会漏掉导出原点或比例错误。
  const canvas = await page.evaluate('window.viewer.model.canvas()');
  check('package: the VTS export uses a centered canvas and one canvas width per model unit',
    canvas.originX === canvas.width / 2 && canvas.originY === canvas.height / 2 && canvas.ppu === canvas.width, canvas);
  await wait(0.5);
  const first = await values(page, ['ParamAngleX', 'ParamBreath']);
  await wait(2.0);
  const later = await values(page, ['ParamAngleX', 'ParamBreath']);
  await page.screenshot(path.join(outDir, 'live_idle.png'));
  check('live: the idle motion moves her', Object.keys(first).some((id) => Math.abs(first[id] - later[id]) > 1e-3), { first, later });
  await tapChecks(page, 'live');
  await playEverything(page, 'live', {
    motion: (group, index) => `window.viewer.startMotion(${JSON.stringify(group)}, ${index})`,
    expression: (name) => `window.viewer.setExpression(${JSON.stringify(name)})`,
    stop: 'window.viewer.stopMotions(); window.viewer.setExpression(null)',
  });

  // A lost WebGL context is reported and a restored one draws her again.
  const head = await page.evaluate(areaPoint('Head'));
  await page.evaluate(`window.lose = document.getElementById('stage').getContext('webgl').getExtension('WEBGL_lose_context'); window.lose.loseContext()`);
  await wait(0.5);
  const lost = { status: await page.evaluate('window.viewer.status()'), notice: await page.evaluate(NOTICE),
    canvas: await page.evaluate("getComputedStyle(document.getElementById('stage')).visibility") };
  check('live: a lost WebGL context is reported on the page', lost.status === 'context-lost' && lost.notice?.visible === true && lost.canvas === 'hidden', lost);
  await page.evaluate('window.lose.restoreContext()');
  const status = await poll(page, 'window.viewer.status()', (value) => value === 'ready', 10);
  await wait(0.5);
  const restored = { status, notice: await page.evaluate(NOTICE), alpha: await page.evaluate(alphaAt(head)) };
  check('live: a restored context draws her again', restored.status === 'ready' && restored.notice == null && restored.alpha > 200, restored);
  check('live: no page errors', page.errors.length === 0, page.errors.slice(0, 5));

  // Last, as the failed load logs an error on purpose.
  const url = new URL(await page.evaluate('location.href'));
  url.searchParams.set('model', '/missing/xiaoqing.model3.json');
  await page.send('Page.navigate', { url: url.href });
  const failed = await poll(page, 'window.viewer ? window.viewer.status() : null', (value) => value.startsWith('error'), 10);
  const missing = { status: failed, notice: await page.evaluate(NOTICE) };
  check('live: a missing model shows a visible error', String(failed).startsWith('error') && missing.notice?.visible === true, missing);
  page.close();
}

async function micChecks() {
  const open = async (init) => {
    const page = await openViewer({ model, mode: 'live', size: [420, 640], frame: 'head', bg: '#f1ece4', extra: { mic: '1' }, init });
    // up to 6 s: Chrome's fake microphone sometimes takes a few seconds to start sounding
    let widest = 0;
    for (let i = 0; i < 60 && widest <= 0.3; i++) {
      await wait(0.1);
      widest = Math.max(widest, (await values(page, ['ParamMouthOpenY'])).ParamMouthOpenY);
    }
    return [page, widest];
  };
  const [voiced, widest] = await open(null);
  check('live: with mic=1 the microphone opens her mouth', widest > 0.3, { widest });
  voiced.close();
  const [silent, shut] = await open('navigator.mediaDevices.getUserMedia = async () => new AudioContext().createMediaStreamDestination().stream;');
  check('live: a silent microphone leaves the mouth shut', shut < 0.05, { open: shut });
  silent.close();
  const pending = await openViewer({ model, mode: 'live', size: [420, 640], frame: 'head', bg: '#f1ece4', extra: { mic: '1' },
    init: 'navigator.mediaDevices.getUserMedia = () => new Promise(() => {});' });
  const before = await values(pending, ['ParamAngleX', 'ParamBreath']);
  await wait(2.5);
  const after = await values(pending, ['ParamAngleX', 'ParamBreath']);
  const notice = await pending.evaluate('document.getElementById("viewer-notice")?.textContent ?? ""');
  check('live: waiting for the microphone does not hold her still',
    Object.keys(before).some((id) => Math.abs(before[id] - after[id]) > 1e-3) && notice.includes('麦克风'), { before, after, notice });
  pending.close();
}

/** The desktop pet's window at its medium size (live2d/desktop/main.js windowSize): the full frame 560
 * pixels high, 4% wider for the page's 0.02 margin on each side. */
function petWindow() {
  const [x0, y0, x1, y1] = view.Frames.full;
  return [Math.round(560 * ((x1 - x0) / (y1 - y0)) * 1.04), 560];
}

/** In a 16:9 stream picture of the bust frame, a 9:16 one of the full frame and the desktop pet's
 * window, nothing drawn touches the picture's sides or top on any frame (30 a second) of any action. */
async function framingChecks() {
  const pictures = [
    { name: '16:9 bust', size: [960, 540], frame: 'bust', margin: 0.04 },
    { name: '9:16 full', size: [540, 960], frame: 'full', margin: 0.04 },
    { name: 'pet window', size: petWindow(), frame: 'full', margin: 0.02 },
  ];
  const touching = [];
  for (const picture of pictures) {
    const page = await openViewer({ model, size: picture.size, frame: picture.frame, margin: picture.margin, bg: 'transparent' });
    for (const { group, index, seconds } of motions.filter((m) => view.Actions.includes(m.group))) {
      const frames = await page.evaluate(`(() => { const v = window.viewer, gl = document.getElementById('stage').getContext('webgl');
        const w = gl.drawingBufferWidth, h = gl.drawingBufferHeight, column = new Uint8Array(h * 4), row = new Uint8Array(w * 4), out = [];
        const most = (pixels) => { let m = 0; for (let i = 3; i < pixels.length; i += 4) m = Math.max(m, pixels[i]); return m; };
        v.stopMotions(); v.resetPhysics(); v.startMotion(${JSON.stringify(group)}, ${index});
        for (let f = 1; f <= ${Math.round(seconds * 30)}; f++) {
          v.step(1 / 30);
          gl.readPixels(0, 0, 1, h, gl.RGBA, gl.UNSIGNED_BYTE, column); const left = most(column);
          gl.readPixels(w - 1, 0, 1, h, gl.RGBA, gl.UNSIGNED_BYTE, column); const right = most(column);
          gl.readPixels(0, h - 1, w, 1, gl.RGBA, gl.UNSIGNED_BYTE, row); const top = most(row);
          if (Math.max(left, right, top) > 40) out.push({ t: f / 30, left, right, top });
        }
        return out; })()`);
      touching.push(...frames.map((frame) => ({ picture: picture.name, group, index, ...frame })));
    }
    page.close();
  }
  check('framing: in a 16:9 bust picture, a 9:16 full picture and the pet window every action stays inside on every frame', touching.length === 0,
    touching.slice(0, 20));
}

/** Indices of the drawables of the set ParamPoseRead swaps in: shown with it at 1 and gone at 0, no motion playing. */
const POSE_READ_SET = `(() => { const v = window.viewer, m = v.model.getModel();
  const opacities = (value) => { v.setParams({ ParamPoseRead: value }); v.step(1 / 30); return Array.from({ length: m.getDrawableCount() }, (_, i) => m.getDrawableOpacity(i)); };
  v.stopMotions(); const on = opacities(1), off = opacities(0); v.clearParams();
  return on.flatMap((opacity, i) => (opacity > ${ROUNDING} && off[i] <= ${ROUNDING} ? [i] : [])); })()`;

/** Each motion that swaps in the drawn set ParamPoseRead turns on is asked to give way, with
 * PRIORITY_FORCE as a click on her, the menu, falling asleep and waking ask: halfway between From and
 * Leave (viewer.json Holds) by the head's tap motion at 30, 60 and 144 frames a second, and at 60 by
 * the tap motion and a frame later an action that replaces it; and at 60 by the tap motion 0.05 s
 * before From, where its fade-out would still reach the set.  On every frame from the request until
 * the motion asked for last has played HOLD_WATCH seconds, ParamPoseRead is 0 or 1 and the set's
 * drawables are fully shown or gone; the set is shown for at most Until − Leave and HOLD_MARGIN after
 * the request; the motion asked for last takes over from it directly and plays. */
async function holdChecks() {
  const swapping = motions.filter(({ group, index }) => read(setting.FileReferences.Motions[group][index].File).Curves.some((c) => c.Id === 'ParamPoseRead'));
  if (swapping.length === 0) return;
  const page = await openViewer({ model, size: [420, 640] });
  const set = await page.evaluate(POSE_READ_SET);
  const setIds = await page.evaluate(`(${JSON.stringify(set)}).map((i) => window.viewer.model.getModel().getModel().drawables.ids[i])`);
  const tap = motions.find((m) => m.group === view.Tap.Head.Motion);
  for (const { group, index } of swapping) {
    const name = `hold: ${group}_${index} gives way while its drawn set (ParamPoseRead) is on`;
    const hold = view.Holds?.[group]?.[index];
    if (!hold) {
      check(name, false, { error: `viewer.json has no Holds entry for ${group}_${index}`, Holds: view.Holds ?? null });
      continue;
    }
    const action = motions.find((m) => view.Actions.includes(m.group) && m.group !== group);
    const middle = (hold.From + hold.Leave) / 2;
    for (const [at, fps, asked] of [[middle, 30, [tap]], [middle, 60, [tap]], [middle, 144, [tap]], [middle, 60, [tap, action]], [hold.From - 0.05, 60, [tap]]]) {
      const keys = asked.map((m) => `${m.group}_${m.index}`);
      const { frames, finished } = await page.evaluate(`(() => { const v = window.viewer, m = v.model.getModel(), set = ${JSON.stringify(set)};
        const asked = ${JSON.stringify(asked.map((m) => [m.group, m.index]))}, frames = [];
        v.stopMotions(); v.resetPhysics(); v.startMotion(${JSON.stringify(group)}, ${index}); v.step(${at}, ${fps});
        for (let f = 0, played = 0; f < ${Math.ceil((hold.Until - hold.From + 1) * fps)} && played < ${HOLD_WATCH}; f++) {
          if (f < asked.length) v.startMotion(...asked[f]);
          v.step(1 / ${fps}, ${fps});
          frames.push({ t: (f + 1) / ${fps}, read: v.value('ParamPoseRead'), set: set.map((i) => m.getDrawableOpacity(i)), motion: v.model.currentMotion });
          if (v.model.currentMotion === ${JSON.stringify(keys.at(-1))}) played += 1 / ${fps};
        }
        return { frames, finished: v.model.motionFinished() }; })()`);
      const partial = frames.filter((frame) => (frame.read !== 0 && frame.read !== 1) || frame.set.some((o) => o > ROUNDING && o < 1 - ROUNDING));
      const shownFor = frames.filter((frame) => frame.set.some((o) => o > ROUNDING)).length / fps;
      const sequence = [...new Set(frames.map((frame) => frame.motion))];
      check(`${name}, asked at ${at.toFixed(2)} s at ${fps} fps for ${keys.join(' then ')}: the set switches whole, is shown at most Until − Leave after, ${keys.at(-1)} plays`,
        set.length > 0 && partial.length === 0 && shownFor <= hold.Until - hold.Leave + HOLD_MARGIN
          && JSON.stringify(sequence) === JSON.stringify([`${group}_${index}`, keys.at(-1)]) && !finished,
        { hold, set: setIds, shownFor, partial: partial.slice(0, 5), sequence, finished });
    }
  }
  page.close();
}

async function petChecks() {
  const page = await openViewer({ model, mode: 'pet', size: [420, 640], frame: 'full', bg: '#f1ece4', init: STAND_IN_SHELL });
  await wait(2);
  await page.screenshot(path.join(outDir, 'pet_idle.png'));
  await page.evaluate('window.viewer.pet.nextActionIn = 1e6');
  const head = await page.evaluate(areaPoint('Head'));

  // Gaze: the idle motion paused so the gaze alone is measured.
  await page.evaluate('window.viewer.model.auto.idleMotion = false; window.viewer.stopMotions()');
  await page.mouse('mouseMoved', 5, head[1]);
  await poll(page, "window.viewer.value('ParamAngleX')", (x) => x < -2.5, 3);
  const looking = await values(page, ['ParamAngleX', 'ParamEyeBallX']);
  await page.evaluate('window.viewer.model.auto.idleMotion = true');
  check('pet: the gaze follows the cursor to the left', looking.ParamAngleX < -2.5 && looking.ParamEyeBallX < -0.1, looking);

  // A drag and a plain wheel ask nothing of the zoom; Ctrl and the wheel do, a step a notch.
  await page.mouse('mousePressed', head[0], head[1], 1);
  for (let i = 1; i <= 4; i++) await page.mouse('mouseMoved', head[0] + 10 * i, head[1] + 5 * i, 1);
  await page.mouse('mouseReleased', head[0] + 40, head[1] + 20);
  const wheel = (deltaY, modifiers) => page.send('Input.dispatchMouseEvent', { type: 'mouseWheel', x: head[0], y: head[1], deltaX: 0, deltaY, modifiers });
  await wheel(120, 0);
  const shell = async () => JSON.parse(await page.evaluate('JSON.stringify({ drags: window.drags ?? 0, zooms: window.zooms ?? [], scale: window.visualViewport.scale })'));
  const before = await shell();
  for (const deltaY of [-120, -60, -60, 240]) await wheel(deltaY, 2);
  await wait(0.3);
  const after = await shell();
  check('pet: a drag and a plain wheel do not zoom; Ctrl+wheel asks the shell, a step a notch, and the page never zooms',
    before.drags > 0 && before.zooms.length === 0 && JSON.stringify(after.zooms) === '[1,1,-2]' && after.scale === 1, { before, after });

  // A still cursor over her: clicks go through while she is not drawn there, and not once she is back.
  await page.evaluate(`window.postMessage({ type: 'pet-cursor', x: ${head[0]}, y: ${head[1]} }, '*')`);
  await wait(0.3);
  const onHer = await page.evaluate('window.through');
  await page.evaluate('window.viewer.setHidden(Array.from(window.viewer.model.getModel().getModel().drawables.ids))');
  await wait(0.3);
  const gone = await page.evaluate('window.through');
  await page.evaluate('window.viewer.setHidden([])');
  await wait(0.3);
  const back = await page.evaluate('window.through');
  check('pet: clicks go through where she leaves a still cursor, and not once she is back', onHer === false && gone === true && back === false, { onHer, gone, back });

  const empty = await page.evaluate(EMPTY_IN_HEAD);
  await click(page, empty);
  await wait(0.4);
  const none = await page.evaluate(REACTION);
  check("pet: a click on an empty spot inside the head's box does nothing", !String(none.motion).startsWith('Tap') && none.expressionSeconds <= 0, { at: empty, ...none });
  await tapChecks(page, 'pet');

  if (view.Actions.length) {
    // the tap reactions above may still be playing, or a late click start one again: a due action
    // waits for them and tries again 3 s later
    const isAction = (motion) => view.Actions.some((group) => String(motion).startsWith(`${group}_`));
    await page.evaluate('window.viewer.stopMotions(); window.viewer.pet.nextActionIn = 0');
    let action = null;
    for (let i = 0; i < 45 && !isAction(action); i++, await wait(0.1)) action = await page.evaluate('window.viewer.model.currentMotion');
    check('pet: an action starts when due', isAction(action), { action });
    await page.evaluate('window.viewer.pet.nextActionIn = 1e6');
    await wait(4);
  }

  // Company and sleep.
  await page.evaluate('window.viewer.pet.idleSeconds = 148');
  for (let i = 0; i < 12; i++) {
    await page.mouse('mouseMoved', head[0] + (i % 2 ? 25 : -25), head[1] + 60 + i * 12);
    await wait(0.25);
  }
  const company = await page.evaluate('({ idleSeconds: window.viewer.pet.idleSeconds, sleeping: window.viewer.pet.sleeping })');
  check('pet: the cursor moving about near her postpones sleep', company.idleSeconds < 1 && !company.sleeping, company);
  await page.evaluate('window.viewer.pet.idleSeconds = 100');
  for (let i = 0; i < 8; i++) {
    await page.evaluate(`window.postMessage({ type: 'pet-cursor', x: ${-900 - i * 20}, y: ${-400 + i * 15} }, '*')`);
    await wait(0.25);
  }
  const alone = await page.evaluate('({ idleSeconds: window.viewer.pet.idleSeconds, sleeping: window.viewer.pet.sleeping })');
  check('pet: cursor movement far from her does not', alone.idleSeconds > 101.5 && !alone.sleeping, alone);
  // The awake eyes are read with the automatic blink paused and the action from above stopped (Read
  // and Yawn shut the eyes themselves), so the reading is the open eye whenever it is taken.
  await page.evaluate('window.viewer.setAuto({ eyeBlink: false }); window.viewer.stopMotions()');
  await wait(0.2);
  const awakeEyes = (await values(page, ['ParamEyeLOpen'])).ParamEyeLOpen;
  await page.evaluate('window.viewer.setAuto({ eyeBlink: true }); window.viewer.pet.idleSeconds = 1e6');
  await wait(1.5);
  const asleep = { sleeping: await page.evaluate('window.viewer.pet.sleeping'), ...(await values(page, ['ParamEyeLOpen', 'ParamAngleY'])) };
  await page.screenshot(path.join(outDir, 'pet_asleep.png'));
  check('pet: left alone she falls asleep (eyes lowered, head down)', asleep.sleeping && asleep.ParamEyeLOpen < awakeEyes - 0.2 && asleep.ParamAngleY < 0, { awakeEyes, ...asleep });
  // Longer than one round of the looping Sleep motion: her eyes stay shut where it starts over.
  const round = motions.find((m) => m.group === view.Sleep.Motion).seconds;
  let widestAsleep = 0;
  for (let t = 0; t < round + 0.5; t += 0.25, await wait(0.25)) widestAsleep = Math.max(widestAsleep, (await values(page, ['ParamEyeLOpen'])).ParamEyeLOpen);
  check('pet: she sleeps on through the loop of the Sleep motion (eyes stay shut)', widestAsleep < 0.2, { widestAsleep, round });
  await click(page, head);
  // Her eyes are open by the end of the Wake motion, which may keep them shut for a while first.
  const wakeSeconds = view.Wake ? motions.find((m) => m.group === view.Wake).seconds : 1;
  const woken = await poll(page, "({ sleeping: window.viewer.pet.sleeping, eyes: window.viewer.value('ParamEyeLOpen') })",
    (value) => !value.sleeping && value.eyes > 0.8, wakeSeconds + 1);
  check('pet: a click wakes her', !woken.sleeping && woken.eyes > 0.8, woken);

  // The menu, and what is chosen from it.
  await click(page, head, 'right');
  await wait(0.4);
  const menu = JSON.parse(await page.evaluate('JSON.stringify(window.shownMenu ?? null)'));
  const submenu = (label) => menu?.find((item) => item.label === label)?.submenu ?? [];
  const expectedExprCount = expressions.length + (expressions.some((e) => e.name === 'Calm') ? 0 : 1);
  check('pet: a right-click asks for the menu of every expression and motion',
    submenu('表情').length === expectedExprCount && submenu('动作').length === motions.length,
    { expressions: submenu('表情').map((e) => e.label), motions: submenu('动作').map((m) => m.label) });
  const held = expressions.find((e) => e.moves);
  await page.evaluate(command(`expression:${held.name}`));
  // Wait for any WakeUp acting motion from the click above to finish so the held expression fades back in.
  await poll(page, 'window.viewer.model.motionFinished() || String(window.viewer.model.currentMotion).startsWith("Idle_")', (ok) => ok, wakeSeconds + 1);
  await wait(1.0);
  const showing = await values(page, held.ids);
  await page.evaluate('window.viewer.pet.idleSeconds = 1e6; window.viewer.pet.nextActionIn = 0');
  await wait(1.5);
  const holding = { sleeping: await page.evaluate('window.viewer.pet.sleeping'), motion: await page.evaluate('window.viewer.model.currentMotion'), ...(await values(page, held.ids)) };
  check(`pet: a chosen expression (${held.name}) stays while actions and sleep wait`,
    !holding.sleeping && !view.Actions.some((group) => String(holding.motion).startsWith(`${group}_`))
      && held.ids.filter((id) => !selfMoving.has(id)).every((id) => Math.abs(holding[id] - showing[id]) < 0.05),
    { showing, holding });
  const chosen = motions.find((m) => m.group !== view.Idle) ?? motions[0];
  await page.evaluate(command(`motion:${chosen.group}:${chosen.index}`));
  await wait(0.5);
  const playing = await page.evaluate('window.viewer.model.currentMotion');
  check(`pet: a chosen motion (${chosen.group}_${chosen.index}) plays`, playing === `${chosen.group}_${chosen.index}`, { playing });
  await page.evaluate(command('repeat'));
  await reload(page);
  const reloaded = await page.evaluate(CHOSEN);
  check('pet: what was chosen from the menu survives the page reloading', reloaded.held === true && reloaded.repeat === true
    && reloaded.expression === `expression:${held.name}` && reloaded.motion === `${chosen.group}_${chosen.index}`, reloaded);
  // The shell keeps the window's click-through state over a reload and the page starts afresh, so the
  // page asks whatever the answer, not only a change: clicks through over the window's empty corner
  // (what the window starts with), not over her.
  const through = async ([x, y]) => {
    await page.evaluate(`window.postMessage({ type: 'pet-cursor', x: ${x}, y: ${y} }, '*')`);
    await wait(0.3);
    return page.evaluate('window.through');
  };
  const asked = { corner: await through([5, 5]), onHer: await through(head) };
  check('pet: the reloaded page asks the shell to let clicks through over an empty corner, and not over her', asked.corner === true && asked.onHer === false, asked);
  await page.evaluate(command('auto'));
  await wait(0.15);
  const fading = await values(page, held.ids);
  await wait(1.2);
  const released = await values(page, held.ids);
  const stillHeld = await page.evaluate("window.viewer.pet.menuItems().find((entry) => entry.id === 'hold').checked");
  check('pet: releasing fades the expression out', held.ids.some((id) => Math.abs(fading[id] - released[id]) > 0.05) && !stillHeld,
    { fading, released, stillHeld });

  // A one-shot motion chosen before is not played again by a reload: asleep from the menu, woken by
  // releasing, then an expression held; after the reload she is awake with it and the idle loop plays.
  if (view.Sleep.Motion != null) {
    await page.evaluate(command(`motion:${view.Sleep.Motion}:0`));
    await wait(1.0);
    await page.evaluate(command('auto'));
    await page.evaluate(command(`expression:${held.name}`));
    await wait(0.5);
    await reload(page);
    const awake = await page.evaluate(CHOSEN);
    check(`pet: a reload after sleep was chosen, released and ${held.name} held keeps the expression and does not put her to sleep`,
      awake.held === true && awake.expression === `expression:${held.name}` && !awake.sleeping && String(awake.motion).startsWith(`${view.Idle}_`), awake);
    await page.evaluate(command('auto'));
  }

  await page.evaluate('window.viewer.pet.nextActionIn = 1e6');
  await playEverything(page, 'pet', {
    motion: (group, index) => command(`motion:${group}:${index}`),
    expression: (name) => command(`expression:${name}`),
    stop: command('auto'),
  });
  check('pet: no page errors', page.errors.length === 0, page.errors.slice(0, 5));
  page.close();
}

packageChecks();
await liveChecks();
await micChecks();
await framingChecks();
await holdChecks();
await petChecks();
fs.writeFileSync(path.join(outDir, 'smoke.json'), JSON.stringify(results, null, 1));
const failures = results.filter((r) => !r.ok).length;
console.log(`${results.length - failures} of ${results.length} checks passed`);
process.exit(failures ? 1 : 0);
