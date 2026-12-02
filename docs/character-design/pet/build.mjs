// Bundles the viewer with the official Cubism Web Framework and copies the Cubism Core and shaders
// into public/.  The vendor directory holds CubismWebFramework/ and core/live2dcubismcore.min.js;
// set CUBISM_VENDOR to point elsewhere.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import * as esbuild from 'esbuild';

const here = path.dirname(fileURLToPath(import.meta.url));
const vendor = process.env.CUBISM_VENDOR ?? path.resolve(here, '../../../../live2d-vendor/cubism');
const framework = path.join(vendor, 'CubismWebFramework');
const publicDir = path.join(here, 'public');

fs.mkdirSync(publicDir, { recursive: true });
fs.copyFileSync(path.join(vendor, 'core/live2dcubismcore.min.js'), path.join(publicDir, 'live2dcubismcore.min.js'));
fs.rmSync(path.join(publicDir, 'shaders'), { recursive: true, force: true });
fs.cpSync(path.join(framework, 'Shaders/WebGL'), path.join(publicDir, 'shaders'), { recursive: true });

await esbuild.build({
  entryPoints: [path.join(here, 'src/main.ts')],
  bundle: true,
  format: 'iife',
  target: 'es2020',
  outfile: path.join(publicDir, 'viewer.js'),
  alias: { '@framework': path.join(framework, 'src') },
  logLevel: 'warning',
});
console.log('viewer built into', publicDir);
