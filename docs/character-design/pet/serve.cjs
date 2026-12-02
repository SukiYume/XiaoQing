// Static file server for the viewer: the pipeline folder at /, the live2d-vendor folder at
// /vendor/.  Shared by the key-frame tools and the desktop pet.
//
//   node pet/serve.cjs [port]         serve the models for an OBS browser source (port 17320)
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');

const TYPES = {
  '.html': 'text/html', '.js': 'text/javascript', '.json': 'application/json', '.png': 'image/png',
  '.webp': 'image/webp', '.woff2': 'font/woff2', '.moc3': 'application/octet-stream', '.vert': 'text/plain', '.frag': 'text/plain',
};
const PIXEL_FONT = path.resolve(__dirname, '../../../plugins/xiaoqing_life/site/assets/fusion-pixel.woff2');

/** Starts the server on 127.0.0.1 (a free port unless one is given); resolves to { server, port }. */
function serve(root, vendor = null, port = 0) {
  const rootDir = path.resolve(root);
  const vendorDir = vendor ? path.resolve(vendor) : null;
  const server = http.createServer((request, response) => {
    const url = decodeURIComponent(new URL(request.url, 'http://local').pathname);
    if (url === '/fusion-pixel.woff2') {
      fs.readFile(PIXEL_FONT, (error, data) => {
        if (error) { response.writeHead(404); response.end(); return; }
        response.writeHead(200, { 'Content-Type': 'font/woff2', 'Cache-Control': 'no-store' });
        response.end(data);
      });
      return;
    }
    const fromVendor = vendorDir && url.startsWith('/vendor/');
    const base = fromVendor ? vendorDir : rootDir;
    const file = path.join(base, fromVendor ? url.slice(8) : url);
    if (!file.startsWith(base)) {
      response.writeHead(403);
      response.end();
      return;
    }
    fs.readFile(file, (error, data) => {
      if (error) {
        response.writeHead(404);
        response.end();
        return;
      }
      response.writeHead(200, { 'Content-Type': TYPES[path.extname(file)] ?? 'application/octet-stream', 'Cache-Control': 'no-store' });
      response.end(data);
    });
  });
  return new Promise((resolve) => server.listen(port, '127.0.0.1', () => resolve({ server, port: server.address().port })));
}

module.exports = { serve };

if (require.main === module) {
  const root = path.resolve(__dirname, '..');
  serve(root, null, Number(process.argv[2] ?? 17320)).then(({ port }) => {
    // Every package built under dist/ (each edition), its bust and full-figure links.
    const dist = path.join(root, 'dist');
    const packages = fs.existsSync(dist) ? fs.readdirSync(dist).filter((name) => !name.startsWith('.') && fs.existsSync(path.join(dist, name, 'xiaoqing.model3.json'))) : [];
    for (const edition of packages.sort()) {
      for (const frame of ['bust', 'full']) {
        console.log(`${edition} ${frame}: http://127.0.0.1:${port}/pet/public/index.html?model=/dist/${edition}/xiaoqing.model3.json&frame=${frame}`);
      }
    }
    if (fs.existsSync(path.join(dist, 'codex-pet', 'index.html'))) {
      console.log(`codex preview: http://127.0.0.1:${port}/dist/codex-pet/index.html`);
    }
  });
}
