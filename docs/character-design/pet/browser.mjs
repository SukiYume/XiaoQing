// Headless Chrome driven over the DevTools protocol, with the viewer served locally.  Each page has a
// browser of its own with a fresh profile folder (%TEMP%\viewer-*), removed when the page closes, or
// when the process exits for a page left open.
//
//   const page = await openViewer({ model, mode, size, frame, margin, bg });
//   await page.evaluate('window.viewer.info()');
//   await page.screenshot(file);
//   page.close();
import fs from 'node:fs';
import net from 'node:net';
import path from 'node:path';
import { spawn } from 'node:child_process';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

function freePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.unref();
    srv.on('error', reject);
    srv.listen(0, '127.0.0.1', () => {
      const { port } = srv.address();
      srv.close(() => resolve(port));
    });
  });
}

const here = path.dirname(fileURLToPath(import.meta.url));
export const pipelineDir = path.resolve(here, '..');
const { serve } = createRequire(import.meta.url)('./serve.cjs');
const chrome = process.env.CHROME ?? 'C:/Program Files/Google/Chrome/Application/chrome.exe';
const PROFILE_TRIES = 100;   // tries at removing a closed browser's profile folder
const PROFILE_PAUSE = 50;    // ms between two tries
const pause = new Int32Array(new SharedArrayBuffer(4));  // waited on to sleep without returning to the event loop

/** Removes a closed browser's profile folder.  Its processes hold files in it for a moment after the
 * browser is killed (about 150 ms, longer on a busy machine), and fs.rmSync gives up on the first
 * refusal even with maxRetries (Node 24), so this tries again itself, synchronously, as close() also
 * runs while the process exits.  A folder still held after the last try stays behind with a warning:
 * the run's results do not depend on it. */
function removeProfile(dir) {
  for (let attempt = 1; ; attempt++) {
    try {
      fs.rmSync(dir, { recursive: true, force: true });
      return;
    } catch (error) {
      if (!['EPERM', 'EBUSY', 'ENOTEMPTY'].includes(error.code)) throw error;
      if (attempt === PROFILE_TRIES) {
        console.error(`left behind (still in use): ${dir}`);
        return;
      }
      Atomics.wait(pause, 0, 0, PROFILE_PAUSE);
    }
  }
}

// init: script run in the page before its own (a stand-in for the desktop pet's shell, say).
// extra: more page parameters (mic: '1' runs Chrome with its fake microphone, a steady tone).
export async function openViewer({ model, mode = 'test', size = [900, 1200], frame = 'full', margin = 0.04, bg = 'transparent', init = null,
  extra = {}, softwareRendering = false }) {
  const { server, port } = await serve(pipelineDir);
  const userDir = fs.mkdtempSync(path.join(process.env.TEMP ?? '/tmp', 'viewer-'));
  const debugPort = await freePort();
  const browser = spawn(chrome, ['--headless=new', `--remote-debugging-port=${debugPort}`, `--user-data-dir=${userDir}`,
    '--no-first-run', '--no-default-browser-check', softwareRendering ? '--use-angle=swiftshader' : '--enable-gpu', '--enable-unsafe-swiftshader', '--hide-scrollbars',
    ...(extra.mic ? ['--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream', '--autoplay-policy=no-user-gesture-required'] : []),
    'about:blank'], { stdio: 'ignore' });
  let socket = null;
  // Ends the browser and the server and removes the browser's profile folder.  page.close() runs it;
  // a run that fails or stops without closing the page runs it as this process exits.
  const close = () => {
    process.off('exit', close);
    socket?.close();
    browser.kill();
    server.close();
    removeProfile(userDir);
  };
  process.on('exit', close);
  let target = null;
  for (let attempt = 0; attempt < 100 && !target; attempt++) {
    await new Promise((resolve) => setTimeout(resolve, 100));
    try {
      target = await (await fetch(`http://127.0.0.1:${debugPort}/json/new?about:blank`, { method: 'PUT' })).json();
    } catch {
      target = null;
    }
  }
  socket = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolve) => socket.addEventListener('open', resolve));
  let nextId = 1;
  const pending = new Map();
  const errors = [];
  socket.addEventListener('message', (event) => {
    const message = JSON.parse(event.data);
    if (message.id && pending.has(message.id)) {
      pending.get(message.id)(message);
      pending.delete(message.id);
    } else if (message.method === 'Runtime.exceptionThrown') {
      errors.push(message.params.exceptionDetails.exception?.description ?? message.params.exceptionDetails.text);
    } else if (message.method === 'Runtime.consoleAPICalled' && message.params.type === 'error') {
      errors.push(message.params.args.map((a) => a.value ?? a.description).join(' '));
    }
  });
  const send = (method, params = {}) => new Promise((resolve) => {
    const id = nextId++;
    pending.set(id, resolve);
    socket.send(JSON.stringify({ id, method, params }));
  });
  const evaluate = async (expression) => {
    const reply = await send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
    if (reply.result?.exceptionDetails) throw new Error(reply.result.exceptionDetails.exception?.description ?? 'evaluate failed');
    return reply.result?.result?.value;
  };
  await send('Runtime.enable');
  await send('Emulation.setDeviceMetricsOverride', { width: size[0], height: size[1], deviceScaleFactor: 1, mobile: false });
  await send('Emulation.setDefaultBackgroundColorOverride', { color: { r: 0, g: 0, b: 0, a: 0 } });
  const clean = model.replaceAll('\\', '/');
  const modelUrl = clean.startsWith('/') ? clean : `/${clean}`;
  const query = new URLSearchParams({ model: modelUrl, mode, bg, frame, margin: String(margin), ...extra });
  if (init) {
    await send('Page.enable');
    await send('Page.addScriptToEvaluateOnNewDocument', { source: init });
  }
  await send('Page.navigate', { url: `http://127.0.0.1:${port}/dist/viewer/index.html?${query}` });
  for (let attempt = 0; attempt < 300; attempt++) {
    await new Promise((resolve) => setTimeout(resolve, 100));
    const state = await evaluate('window.viewer && window.viewer.ready ? window.viewer.ready.then(() => "ok", (e) => "error: " + e) : "wait"').catch(() => 'wait');
    if (state === 'ok') break;
    if (String(state).startsWith('error')) throw new Error(`${state} ${errors.join(' | ')}`);
  }
  return {
    send,
    evaluate,
    errors,
    async screenshot(file) {
      const capture = await send('Page.captureScreenshot', { format: 'png' });
      fs.writeFileSync(file, Buffer.from(capture.result.data, 'base64'));
    },
    async mouse(type, x, y, buttons = 0, button = null) {
      const pressed = button ?? (type === 'mouseMoved' ? (buttons ? 'left' : 'none') : 'left');
      await send('Input.dispatchMouseEvent', { type, x, y, button: pressed, buttons, clickCount: type === 'mouseMoved' ? 0 : 1 });
    },
    close,
  };
}
