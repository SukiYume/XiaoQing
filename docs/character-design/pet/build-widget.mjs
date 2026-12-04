// 构建通用网页 Live2D 挂件部署包（dist/web-pet/）：
//   1. 将 pet/src/widget.ts 打包为零依赖入口 xiaoqing-pet.js，并将 pet/src/widget-runtime.ts 与官方 Cubism Web Framework 打包为懒加载运行时 xiaoqing-pet-runtime.js；
//   2. 复制 live2dcubismcore.min.js、shaders/ 与独立展厅页 index.html；
//   3. 将 dist/models/<edition>/ 压制为 Web 轻量化模型（2048×2048 WebP 贴图，剔除 VTS 专用文件）。
// 环境变量 CUBISM_VENDOR 可指定 Cubism SDK 根目录，WEBP_TEXTURE_SIZE 可覆写贴图边长（默认 2048）。

import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import * as esbuild from 'esbuild';

const HERE         = path.dirname(fileURLToPath(import.meta.url));
const PIPELINE_DIR = path.resolve(HERE, '..');
const DIST_DIR     = path.join(PIPELINE_DIR, 'dist');
const MODELS_DIR   = path.join(DIST_DIR, 'models');
const OUT_DIR      = path.join(DIST_DIR, 'web-pet');
const VENDOR_DIR   = process.env.CUBISM_VENDOR ?? path.resolve(HERE, '../vendor/cubism');
const FRAMEWORK    = path.join(VENDOR_DIR, 'CubismWebFramework');
const TEXTURE_SIZE = Number(process.env.WEBP_TEXTURE_SIZE ?? '2048');
const EDITIONS     = ['chibi', 'chibi-summer', 'standard', 'standard-summer'];

const CONVERT_PY = `
import sys
from pathlib import Path
from PIL import Image

src, dst, size, quality = Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
dst.parent.mkdir(parents=True, exist_ok=True)
with Image.open(src) as im:
    im = im.convert("RGBA")
    if max(im.size) > size:
        im = im.resize((size, size) if im.width == im.height else (
            int(round(im.width * size / max(im.size))),
            int(round(im.height * size / max(im.size))),
        ), Image.Resampling.LANCZOS)
    im.save(dst, "WEBP", quality=quality, method=6)
`;

function convertWebp(src, dst, maxSize, quality) {
  const res = spawnSync('python', ['-c', CONVERT_PY, src, dst, String(maxSize), String(quality)], {
    encoding: 'utf8',
    stdio   : ['ignore', 'pipe', 'pipe'],
  });
  if (res.status !== 0) throw new Error(`WebP 转换失败 (${src}): ${res.stderr || res.error?.message}`);
}

function copyRequired(src, dst) {
  if (!fs.existsSync(src)) throw new Error(`缺少模型资源: ${src}`);
  fs.mkdirSync(path.dirname(dst), { recursive: true });
  fs.copyFileSync(src, dst);
}

// 以下 replaceDir 在 pet/build.mjs 与 pet/build-widget.mjs 中逐字相同，修改时两边同步。
// 用暂存目录原子替换目标目录，替换失败时恢复旧目录。
function replaceDir(stageDir, targetDir) {
  const backupDir = `${targetDir}.old-${process.pid}`;
  fs.rmSync(backupDir, { recursive: true, force: true });
  fs.mkdirSync(path.dirname(targetDir), { recursive: true });
  if (fs.existsSync(targetDir)) fs.renameSync(targetDir, backupDir);
  try {
    fs.renameSync(stageDir, targetDir);
  } catch (err) {
    if (fs.existsSync(backupDir)) fs.renameSync(backupDir, targetDir);
    throw err;
  }
  fs.rmSync(backupDir, { recursive: true, force: true });
}

function buildWebModel(edition, outRoot) {
  const srcDir   = path.join(MODELS_DIR, edition);
  const modelSrc = path.join(srcDir, 'xiaoqing.model3.json');
  if (!fs.existsSync(modelSrc)) throw new Error(`缺少版本模型配置 (${edition}): ${modelSrc}`);

  const dstDir = path.join(outRoot, 'models', edition);
  fs.mkdirSync(dstDir, { recursive: true });

  const setting = JSON.parse(fs.readFileSync(modelSrc, 'utf8'));
  const refs    = setting.FileReferences ?? {};
  if (!refs.Moc) throw new Error(`模型配置缺少 Moc 引用 (${edition}): ${modelSrc}`);

  for (const name of [refs.Moc, refs.Physics, refs.DisplayInfo, refs.Pose, 'viewer.json']) {
    if (name) copyRequired(path.join(srcDir, name), path.join(dstDir, name));
  }
  for (const list of Object.values(refs.Motions ?? {})) {
    for (const entry of list) copyRequired(path.join(srcDir, entry.File), path.join(dstDir, entry.File));
  }
  for (const entry of refs.Expressions ?? []) {
    copyRequired(path.join(srcDir, entry.File), path.join(dstDir, entry.File));
  }

  const textures = refs.Textures ?? [];
  if (!textures.length) throw new Error(`模型配置缺少贴图引用 (${edition}): ${modelSrc}`);

  let rawTexBytes  = 0;
  let webpTexBytes = 0;
  const webTextures = [];
  for (const texRel of textures) {
    const texSrc = path.join(srcDir, texRel);
    if (!fs.existsSync(texSrc)) throw new Error(`缺少模型贴图 (${edition}): ${texSrc}`);
    const outRel = `xiaoqing.${TEXTURE_SIZE}/${path.basename(texRel, path.extname(texRel))}.webp`;
    const texDst = path.join(dstDir, outRel);
    convertWebp(texSrc, texDst, TEXTURE_SIZE, 92);
    rawTexBytes  += fs.statSync(texSrc).size;
    webpTexBytes += fs.statSync(texDst).size;
    webTextures.push(outRel);
  }
  refs.Textures = webTextures;
  fs.writeFileSync(path.join(dstDir, 'xiaoqing.model3.json'), JSON.stringify(setting));

  const iconSrc = path.join(srcDir, 'icon.png');
  if (!fs.existsSync(iconSrc)) throw new Error(`缺少版本图标 (${edition}): ${iconSrc}`);
  convertWebp(iconSrc, path.join(dstDir, 'icon.webp'), 128, 90);

  return { edition, rawTexBytes, webpTexBytes, totalBytes: dirSize(dstDir) };
}

function dirSize(dir) {
  let total = 0;
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    total += entry.isDirectory() ? dirSize(full) : fs.statSync(full).size;
  }
  return total;
}

const fmtMB = (bytes) => `${(bytes / 1024 / 1024).toFixed(2)} MB`;
const fmtKB = (bytes) => `${(bytes / 1024).toFixed(1)} KB`;

const STAGE_DIR = `${OUT_DIR}.staging-${process.pid}`;
fs.rmSync(STAGE_DIR, { recursive: true, force: true });

try {
  // 1. 在暂存目录准备 Cubism Core、着色器与独立展示页
  fs.mkdirSync(STAGE_DIR, { recursive: true });
  fs.copyFileSync(path.join(VENDOR_DIR, 'core/live2dcubismcore.min.js'), path.join(STAGE_DIR, 'live2dcubismcore.min.js'));
  fs.cpSync(path.join(FRAMEWORK, 'Shaders/WebGL'), path.join(STAGE_DIR, 'shaders'), { recursive: true });
  fs.copyFileSync(path.join(HERE, 'src/widget.html'), path.join(STAGE_DIR, 'index.html'));

  // 2. 分别打包轻量化入口（零 Cubism 顶层依赖）与按需载入的 Live2D 运行时
  await Promise.all([
    esbuild.build({
      entryPoints: [path.join(HERE, 'src/widget.ts')],
      bundle     : true,
      minify     : true,
      format     : 'iife',
      target     : 'es2020',
      outfile    : path.join(STAGE_DIR, 'xiaoqing-pet.js'),
      logLevel   : 'warning',
    }),
    esbuild.build({
      entryPoints: [path.join(HERE, 'src/widget-runtime.ts')],
      bundle     : true,
      minify     : true,
      format     : 'iife',
      target     : 'es2020',
      outfile    : path.join(STAGE_DIR, 'xiaoqing-pet-runtime.js'),
      alias      : { '@framework': path.join(FRAMEWORK, 'src') },
      logLevel   : 'warning',
    }),
  ]);

  // 3. 逐版生成 Web 轻量化模型包并校验全部引用资源齐备
  const summaries = EDITIONS.map((ed) => buildWebModel(ed, STAGE_DIR));

  // 4. 全部成功后原子替换正式输出目录
  replaceDir(STAGE_DIR, OUT_DIR);

  const jsBytes      = fs.statSync(path.join(OUT_DIR, 'xiaoqing-pet.js')).size;
  const runtimeBytes = fs.statSync(path.join(OUT_DIR, 'xiaoqing-pet-runtime.js')).size;
  const coreBytes    = fs.statSync(path.join(OUT_DIR, 'live2dcubismcore.min.js')).size;

  console.log(`web-pet built into ${OUT_DIR}`);
  console.log(`  xiaoqing-pet.js        : ${fmtKB(jsBytes)}`);
  console.log(`  xiaoqing-pet-runtime.js: ${fmtKB(runtimeBytes)}`);
  console.log(`  live2dcubismcore.min.js: ${fmtKB(coreBytes)}`);
  for (const s of summaries) {
    console.log(`  models/${s.edition.padEnd(15)} : ${fmtMB(s.totalBytes)} (texture ${fmtMB(s.rawTexBytes)} -> ${fmtKB(s.webpTexBytes)})`);
  }
  console.log(`  total                  : ${fmtMB(dirSize(OUT_DIR))}`);
} catch (err) {
  fs.rmSync(STAGE_DIR, { recursive: true, force: true });
  throw err;
}
