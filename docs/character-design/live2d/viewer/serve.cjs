// 本地静态服务，供 OBS、桌宠与模型检查工具共用。
// node live2d/viewer/serve.cjs [端口] 或 node dist/viewer/serve.cjs [端口] 启动本地预览服务，默认端口 17320。
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');

const TYPES = {
  '.html': 'text/html', '.js': 'text/javascript', '.json': 'application/json', '.png': 'image/png',
  '.webp': 'image/webp', '.woff2': 'font/woff2', '.moc3': 'application/octet-stream', '.vert': 'text/plain', '.frag': 'text/plain',
};

// 在 127.0.0.1 启动静态服务（默认分配空闲端口），返回 { server, port }。
// root 可为目录路径（配合 prefix 挂载）或 { 路径前缀: 目录 } 挂载表。
function serve(root, port = 0, prefix = '/') {
  const mounts = typeof root === 'string'
    ? [[prefix, path.resolve(root)]]
    : Object.entries(root).map(([mountPrefix, dir]) => [mountPrefix, path.resolve(dir)]);
  const server = http.createServer((request, response) => {
    let url;
    try {
      url = decodeURIComponent(new URL(request.url, 'http://local').pathname);
    } catch {
      response.writeHead(400).end();
      return;
    }
    const mount = mounts.find(([mountPrefix]) => url.startsWith(mountPrefix));
    if (!mount) {
      response.writeHead(404).end();
      return;
    }
    const [mountPrefix, rootDir] = mount;
    let file = path.resolve(rootDir, url.slice(mountPrefix.length));
    const relative = path.relative(rootDir, file);
    if (relative === '..' || relative.startsWith('..' + path.sep) || path.isAbsolute(relative)) {
      response.writeHead(403);
      response.end();
      return;
    }
    if (fs.existsSync(file) && fs.statSync(file).isDirectory()) file = path.join(file, 'index.html');
    fs.readFile(file, (error, data) => {
      if (error) {
        response.writeHead(404);
        response.end();
        return;
      }
      response.writeHead(200, {
        'Content-Type': TYPES[path.extname(file)] ?? 'application/octet-stream',
        'Cache-Control': 'no-store',
        'Access-Control-Allow-Origin': '*',
      });
      response.end(data);
    });
  });
  return new Promise((resolve) => server.listen(port, '127.0.0.1', () => resolve({ server, port: server.address().port })));
}

module.exports = { serve };

if (require.main === module) {
  const dist = fs.existsSync(path.join(__dirname, 'models')) ? __dirname
    : fs.existsSync(path.join(__dirname, 'viewer.js')) ? path.resolve(__dirname, '..')
    : path.resolve(__dirname, '../../dist');
  const modelsDir = path.join(dist, 'models');
  serve(dist, Number(process.argv[2] ?? 17320), '/dist/').then(({ port }) => {
    // 列出 dist/models/ 下已构建的各版模型（半身与全身地址）以及 Codex、网页挂件与设定资料集预览页。
    const packages = fs.existsSync(modelsDir)
      ? fs.readdirSync(modelsDir).filter((name) => !name.startsWith('.') && fs.existsSync(path.join(modelsDir, name, 'xiaoqing.model3.json')))
      : [];
    for (const edition of packages.sort()) {
      for (const frame of ['bust', 'full']) {
        console.log(`${edition} ${frame}: http://127.0.0.1:${port}/dist/viewer/index.html?model=/dist/models/${edition}/xiaoqing.model3.json&frame=${frame}`);
      }
    }
    if (fs.existsSync(path.join(dist, 'codex-pet', 'index.html'))) {
      console.log(`codex preview: http://127.0.0.1:${port}/dist/codex-pet/index.html`);
    }
    if (fs.existsSync(path.join(dist, 'web-pet', 'index.html'))) {
      console.log(`web pet      : http://127.0.0.1:${port}/dist/web-pet/index.html`);
    }
    if (fs.existsSync(path.join(dist, 'book', 'index.html'))) {
      console.log(`book reader  : http://127.0.0.1:${port}/dist/book/index.html`);
    }
  });
}
