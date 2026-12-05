// 小青 desktop pet: a transparent, frameless, always-on-top window showing the Live2D package in
// dist/models/<edition>/ (or ./models/<edition>/ in desktop-pet) with the viewer in pet mode.  Transparent pixels let clicks through, pressing on
// her and moving drags the window (the place is saved when the drag stops and kept, inside the
// screen, across size and edition changes; she never moves it herself), Ctrl and the wheel over her
// scale her with her feet staying put, the global cursor is forwarded so she can look at it,
// right-clicking her opens a menu of every expression and motion (with a hold, for checking one at
// leisure), and the tray menu switches edition and size (a size resets the wheel's scaling).
// Settings persist in the user data folder.
//
//   start-pet.cmd (or npm start)   run the pet from the Electron copy under %LOCALAPPDATA%
//   <that electron.exe> <this folder> --smoke <png>
//                                  open, wait, save a capture of the window and quit (self-check)
const { app, BrowserWindow, Menu, Tray, ipcMain, nativeImage, screen } = require('electron');
const fs   = require('node:fs');
const path = require('node:path');

const MODELS = path.resolve(__dirname, require('./package.json').modelDirectory);
const VIEWER = fs.existsSync(path.join(__dirname, 'viewer', 'index.html'))
  ? path.join(__dirname, 'viewer')
  : path.resolve(__dirname, '../dist/viewer');
const { serve } = require('./serve.cjs');
// The tray lists the editions whose package is built.
const EDITIONS = { standard: '标准版', 'standard-summer': '标准版 · 夏日裙', chibi: 'Q 版', 'chibi-summer': 'Q 版 · 夏日裙' };
const SIZES = { small: ['小', 420], medium: ['中', 560], large: ['大', 720] };
// Ctrl+wheel scales the chosen size by this much per step, within these bounds.
const ZOOM_STEP  = 1.1;
const ZOOM_RANGE = [0.5, 2];
// Under display scaling Windows rounds a window to whole device pixels, which can make it this much
// larger than asked (in window coordinates); the window is placed and sized to stay inside the
// screen's work area even then.
const ROUNDING = 1;
// The transparent window reserves empty canvas space around the idle figure for outstretched arms
// (especially on the right for Wave/Point), so allow that empty margin to overhang the screen edges
// while keeping the visible figure safely inside the work area.
const EDGE_OVERHANG = { left: 0.18, right: 0.32, top: 0.06, bottom: 0.05 };
const smokeIndex    = process.argv.indexOf('--smoke');
const smokeOut      = smokeIndex >= 0 ? process.argv[smokeIndex + 1] : null;
if (!smokeOut && !app.requestSingleInstanceLock()) {
  app.quit();
}
app.on('second-instance', () => {
  if (win && !win.isDestroyed()) win.show();
});

// x, y: the window's top-left corner where the user dragged it; null keeps it at the bottom right.
// zoom: the Ctrl+wheel scaling of the chosen size.
let settings = { edition: 'standard', size: 'medium', zoom: 1, onTop: true, x: null, y: null };
let win      = null;
// The window's size as placeWindow asked for it.
let size      = [0, 0];
let tray      = null;
let port      = 0;
let saveTimer = null;
// Whether clicks go through the window, as last set on it.
let clickThrough = true;

function settingsFile() {
  return path.join(app.getPath('userData'), 'settings.json');
}

function loadSettings() {
  try {
    settings = { ...settings, ...JSON.parse(fs.readFileSync(settingsFile(), 'utf8')) };
  } catch {
    // First run: defaults.
  }
  if (!EDITIONS[settings.edition] || !built(settings.edition)) settings.edition = Object.keys(EDITIONS).find(built);
  if (!settings.edition) {
    console.error(`No built Live2D package found under ${MODELS}`);
    app.exit(1);
    return;
  }
  if (!SIZES[settings.size]) settings.size = 'medium';
  if (!(settings.zoom >= ZOOM_RANGE[0] && settings.zoom <= ZOOM_RANGE[1])) settings.zoom = 1;
}

function saveSettings() {
  clearTimeout(saveTimer);
  saveTimer = null;
  fs.mkdirSync(path.dirname(settingsFile()), { recursive: true });
  fs.writeFileSync(settingsFile(), JSON.stringify(settings, null, 1));
}

/** Saves once things have been quiet for a moment: a drag writes the file when it stops. */
function saveSettingsSoon() {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(saveSettings, 400);
}

function built(edition) {
  return fs.existsSync(path.join(MODELS, edition, 'xiaoqing.model3.json'));
}

/** Window size for the edition: the full-figure frame at the chosen height, scaled by the zoom. */
function windowSize() {
  const view = JSON.parse(fs.readFileSync(path.join(MODELS, settings.edition, 'viewer.json'), 'utf8'));
  const [x0, y0, x1, y1] = view.Frames.full;
  const height = Math.round(SIZES[settings.size][1] * settings.zoom);
  return [Math.round(height * ((x1 - x0) / (y1 - y0)) * 1.04), height];
}

function modelUrl() {
  const query = new URLSearchParams({
    model: `/models/${settings.edition}/xiaoqing.model3.json`, mode: 'pet', frame: 'full', margin: '0.02',
  });
  return `http://127.0.0.1:${port}/viewer/index.html?${query}`;
}

/** Clamps a window top-left position so the visible figure stays inside the display work area while
 * allowing the transparent gesture padding around her to tuck past the screen edges. */
function clampToWorkArea(x, y, width, height) {
  const area = screen.getDisplayMatching({ x: Math.round(x), y: Math.round(y), width, height }).workArea;
  const minX = area.x - Math.round(width * EDGE_OVERHANG.left);
  const maxX = area.x + area.width - width - ROUNDING + Math.round(width * EDGE_OVERHANG.right);
  const minY = area.y - Math.round(height * EDGE_OVERHANG.top);
  const maxY = area.y + area.height - height - ROUNDING + Math.round(height * EDGE_OVERHANG.bottom);
  return {
    x: Math.max(minX, Math.min(Math.round(x), maxX)),
    y: Math.max(minY, Math.min(Math.round(y), maxY)),
  };
}

/**
 * Sizes the window for the edition and size and puts it where the user left it (or tucked neatly at
 * the bottom right), clamped to the work area of the display it lands on.  The saved place stays as
 * it was, so going back to a smaller size returns her exactly there.
 */
function placeWindow() {
  const [width, height] = windowSize();
  size = [width, height];
  const corner = screen.getPrimaryDisplay().workArea;
  const x      = settings.x ?? corner.x + corner.width - width + Math.round(width * 0.24);
  const y      = settings.y ?? corner.y + corner.height - height + Math.round(height * 0.03);
  const placed = clampToWorkArea(x, y, width, height);
  win.setBounds({ x: placed.x, y: placed.y, width, height });
  // Under display scaling Windows rounds the window to whole device pixels, which can leave it a
  // pixel or two larger than asked: re-clamp by the actual size it received.
  const got    = win.getBounds();
  const fitted = clampToWorkArea(got.x, got.y, got.width - ROUNDING, got.height - ROUNDING);
  if (fitted.x !== got.x || fitted.y !== got.y) moveTo(fitted.x, fitted.y);
}

/**
 * Moves the window with the size placeWindow gave it.  Under display scaling Windows rounds the
 * size again on every setPosition, so a drag (many small moves) moved that way would make the
 * window, and her with it, a little larger with each step.
 */
function moveTo(x, y) {
  win.setBounds({ x: Math.round(x), y: Math.round(y), width: size[0], height: size[1] });
}

function createWindow() {
  win = new BrowserWindow({
    width: 300, height: 560, transparent: true, frame: false, resizable: false, hasShadow: false,
    skipTaskbar: true, alwaysOnTop: settings.onTop, backgroundColor: '#00000000',
    webPreferences: { preload: path.join(__dirname, 'preload.js'), backgroundThrottling: false },
  });
  if (settings.onTop) win.setAlwaysOnTop(true, 'floating');
  placeWindow();
  win.setIgnoreMouseEvents(clickThrough, { forward: true });
  win.loadURL(modelUrl());
}

function rebuildTray() {
  const menu = Menu.buildFromTemplate([
    ...Object.entries(EDITIONS).filter(([edition]) => built(edition)).map(([edition, label]) => ({
      label, type: 'radio', checked: settings.edition === edition,
      click: () => {
        settings.edition = edition;
        saveSettings();
        rebuildTray();
        placeWindow();
        win.loadURL(modelUrl());
      },
    })),
    { type: 'separator' },
    ...Object.entries(SIZES).map(([sizeKey, [label]]) => ({
      label: `大小：${label}`, type: 'radio', checked: settings.size === sizeKey,
      click: () => {
        settings.size = sizeKey;
        settings.zoom = 1;
        saveSettings();
        placeWindow();
      },
    })),
    { type: 'separator' },
    {
      label: '总在最前', type: 'checkbox', checked: settings.onTop,
      click: (item) => {
        settings.onTop = item.checked;
        win.setAlwaysOnTop(item.checked, 'floating');
        saveSettings();
      },
    },
    {
      label: '回到右下角',
      click: () => {
        settings.x = null;
        settings.y = null;
        saveSettings();
        placeWindow();
      },
    },
    { type: 'separator' },
    { label: '退出', click: () => app.quit() },
  ]);
  tray.setContextMenu(menu);
}

// The page drags the window itself, so Windows reports no 'moved': the drag records the place,
// clamped to the display work area so she cannot be lost off-screen.
ipcMain.on('pet:drag', (_event, dx, dy) => {
  const [x, y] = win.getPosition();
  const [width, height] = size;
  const next = clampToWorkArea(x + dx, y + dy, width, height);
  moveTo(next.x, next.y);
  [settings.x, settings.y] = win.getPosition();
  saveSettingsSoon();
});

// Ctrl+wheel over her: the window grows or shrinks about her feet (the middle of its bottom edge),
// no taller than the screen's work area (past that her feet would go off the bottom).
ipcMain.on('pet:zoom', (_event, steps) => {
  const before = win.getBounds();
  const fits = (screen.getDisplayMatching(before).workArea.height - ROUNDING) / SIZES[settings.size][1];
  const largest = Math.min(ZOOM_RANGE[1], Math.max(fits, settings.zoom));
  const zoom = Math.min(largest, Math.max(ZOOM_RANGE[0], settings.zoom * ZOOM_STEP ** steps));
  if (Math.abs(zoom - settings.zoom) < 1e-3) return;
  settings.zoom = Math.round(zoom * 1000) / 1000;
  const [width, height] = windowSize();
  settings.x = Math.round(before.x + (before.width - width) / 2);
  settings.y = before.y + before.height - height;
  saveSettingsSoon();
  placeWindow();
});

// The page asks with every test of the pixel under the cursor (pet/src/main.ts THROUGH_EVERY),
// and only a change reaches the window.  The state is compared here, where it is set, so a page
// starting over a window left catching clicks (an edition switch with the cursor on her) has its
// first answer applied.
ipcMain.on('pet:click-through', (_event, through) => {
  if (through === clickThrough) return;
  clickThrough = through;
  win.setIgnoreMouseEvents(through, { forward: true });
});

/** The page's menu entries as a native menu whose clicks go back to the page as commands. */
function menuTemplate(items) {
  return items.map((item) => {
    if (item.type === 'separator') return { type: 'separator' };
    const entry = { label: item.label, type: item.type ?? 'normal', checked: Boolean(item.checked) };
    if (item.submenu) return { label: item.label, submenu: menuTemplate(item.submenu) };
    if (item.id != null) entry.click = () => win.webContents.send('pet:command', item.id);
    return entry;
  });
}

ipcMain.on('pet:menu', (_event, items) => {
  Menu.buildFromTemplate(menuTemplate(items)).popup({ window: win });
});

app.whenReady().then(async () => {
  loadSettings();
  ({ port } = await serve({ '/viewer/': VIEWER, '/models/': MODELS }));
  createWindow();
  const trayIcon = path.join(MODELS, settings.edition, 'icon.png');
  tray = new Tray(nativeImage.createFromPath(trayIcon));
  tray.setToolTip('小青');
  rebuildTray();
  // The page only sees the cursor while it is over the window; forward it from everywhere, only
  // when the relative position actually changes so an idle cursor does not generate IPC traffic,
  // and skip the stale initial cursor position on launch so she opens looking straight ahead.
  let lastCursorX = NaN;
  let lastCursorY = NaN;
  win.webContents.on('did-start-navigation', () => {
    lastCursorX = NaN;
    lastCursorY = NaN;
  });
  setInterval(() => {
    if (!win || win.isDestroyed()) return;
    const point  = screen.getCursorScreenPoint();
    const bounds = win.getBounds();
    const x      = point.x - bounds.x;
    const y      = point.y - bounds.y;
    if (x === lastCursorX && y === lastCursorY) return;
    const initial = Number.isNaN(lastCursorX);
    lastCursorX = x;
    lastCursorY = y;
    if (!initial) win.webContents.send('pet:cursor', { x, y });
  }, 50);
  if (smokeOut) {
    win.webContents.once('did-finish-load', async () => {
      await new Promise((resolve) => setTimeout(resolve, 4000));
      const status = await win.webContents.executeJavaScript('window.viewer.ready.then(() => window.viewer.status(), () => window.viewer.status())');
      const image = await win.webContents.capturePage();
      fs.writeFileSync(smokeOut, image.toPNG());
      console.log(`smoke: ${status}, captured ${image.getSize().width}x${image.getSize().height} to ${smokeOut}`);
      app.exit(status === 'ready' ? 0 : 1);
    });
  }
});

// A drag that stopped just before quitting has not been written yet.
app.on('before-quit', () => {
  if (saveTimer) saveSettings();
});
app.on('window-all-closed', () => app.quit());
