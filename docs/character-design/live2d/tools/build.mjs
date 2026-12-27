// 构建 OBS 透明网页源（dist/viewer/）与独立 Windows 桌宠分发包（dist/desktop-pet/）：
//   1. 复制 index.html、live2dcubismcore.min.js、WebGL shaders 与 serve.cjs，将 live2d/viewer/src/main.ts 与 Cubism Web Framework 打包为 viewer.js；
//   2. 传入 --desktop 时，组装包含 start-pet.cmd、electron/、壳脚本、viewer/ 与 models/ 的单目录桌面宠物包。
// 环境变量 CUBISM_VENDOR 可指定 Cubism SDK 根目录（含 CubismWebFramework/ 与 core/live2dcubismcore.min.js）。
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import * as esbuild from 'esbuild';

const here        = path.dirname(fileURLToPath(import.meta.url));
const designDir   = path.resolve(here, '../..');
const live2dDir   = path.resolve(here, '..');
const fontFile    = path.resolve(here, '../../../../core/sdk/web_assets/fusion-pixel.woff2');
const vendor      = process.env.CUBISM_VENDOR ?? path.join(designDir, 'local/vendor/cubism');
const framework   = path.join(vendor, 'CubismWebFramework');
const distDir     = path.join(designDir, 'dist');
const outDir      = path.join(distDir, 'viewer');
const modelsDir   = path.join(distDir, 'models');
const withDesktop = process.argv.includes('--desktop');
const desktopDir  = path.join(distDir, 'desktop-pet');

// 用暂存目录原子替换目标目录，替换失败时恢复旧目录。
export function replaceDir(stageDir, targetDir) {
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

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const viewerStage  = `${outDir}.staging-${process.pid}`;
  const desktopStage = `${desktopDir}.staging-${process.pid}`;
  fs.rmSync(viewerStage, { recursive: true, force: true });
  fs.rmSync(desktopStage, { recursive: true, force: true });

  try {
    fs.mkdirSync(viewerStage, { recursive: true });
    fs.copyFileSync(path.join(live2dDir, 'viewer/src/index.html'), path.join(viewerStage, 'index.html'));
    fs.copyFileSync(path.join(vendor, 'core/live2dcubismcore.min.js'), path.join(viewerStage, 'live2dcubismcore.min.js'));
    fs.cpSync(path.join(framework, 'Shaders/WebGL'), path.join(viewerStage, 'shaders'), { recursive: true });
    fs.copyFileSync(path.join(live2dDir, 'viewer/serve.cjs'), path.join(viewerStage, 'serve.cjs'));

    await esbuild.build({
      entryPoints: [path.join(live2dDir, 'viewer/src/main.ts')],
      bundle     : true,
      format     : 'iife',
      target     : 'es2020',
      outfile    : path.join(viewerStage, 'viewer.js'),
      alias      : { '@framework': path.join(framework, 'src') },
      logLevel   : 'warning',
    });

    if (withDesktop) {
      const pkg      = JSON.parse(fs.readFileSync(path.join(live2dDir, 'package.json'), 'utf8'));
      // 桌宠外壳、查看器、运行时模型与 Electron 打包为完全自包含的单目录分发包。
      const electron = path.dirname((await import('electron')).default);
      const editions = fs.existsSync(modelsDir)
        ? fs.readdirSync(modelsDir, { withFileTypes: true }).filter((d) => d.isDirectory() && fs.existsSync(path.join(modelsDir, d.name, 'xiaoqing.model3.json')))
        : [];
      if (!editions.length) throw new Error(`未找到已导出的模型目录: ${modelsDir}`);

      fs.mkdirSync(desktopStage, { recursive: true });
      for (const file of ['main.js', 'preload.js', 'menu.html', 'start-pet.cmd']) {
        fs.copyFileSync(path.join(live2dDir, 'desktop', file), path.join(desktopStage, file));
      }
      fs.copyFileSync(path.join(live2dDir, 'viewer/serve.cjs'), path.join(desktopStage, 'serve.cjs'));
      fs.copyFileSync(fontFile, path.join(desktopStage, 'fusion-pixel.woff2'));
      fs.writeFileSync(path.join(desktopStage, 'package.json'), JSON.stringify({
        name: pkg.name, version: pkg.version, main: 'main.js', modelDirectory: './models',
      }, null, 2));
      fs.cpSync(electron, path.join(desktopStage, 'electron'), { recursive: true });
      fs.cpSync(viewerStage, path.join(desktopStage, 'viewer'), { recursive: true });
      for (const ed of editions) {
        fs.cpSync(path.join(modelsDir, ed.name), path.join(desktopStage, 'models', ed.name), { recursive: true });
      }
    }

    replaceDir(viewerStage, outDir);
    console.log('viewer built into', outDir);
    if (withDesktop) {
      replaceDir(desktopStage, desktopDir);
      console.log('desktop pet built into', desktopDir);
    }
  } catch (err) {
    fs.rmSync(viewerStage, { recursive: true, force: true });
    fs.rmSync(desktopStage, { recursive: true, force: true });
    throw err;
  }
}
