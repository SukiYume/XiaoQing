// Codex 桌宠正面 6 行关键帧渲染：用无头浏览器从 dist/models/chibi Live2D 模型以 4x (768x832) 导出透明 PNG。
//   1. 固定模型取景框，保证 6 行正面动作站立身高约 186px (1x)、脚底锁在 y=204，与侧跑/跳跃素材统一比例。
//   2. 逐行设置参数并按 60 FPS 步进物理，导出 idle、waving、failed、waiting、running、review 共 36 帧。
// 输出：<out_dir>/<state>/00.png..NN.png（由 live2d/rig/build_codex_pet.py 调用）。
// 运行：node live2d/tools/render_codex_rows.mjs <输出目录>

import fs from 'node:fs';
import path from 'node:path';
import { openViewer } from './browser.mjs';

const MODEL      = 'dist/models/chibi/xiaoqing.model3.json';
const WIDTH      = 768;                  // 4x 单格宽度（192 * 4）
const HEIGHT     = 832;                  // 4x 单格高度（208 * 4）
const BASE_FRAME = '180,-250,1946,3072'; // 上方预留净空，站立身高对齐 186px (1x)

const outRoot = process.argv[2];
if (!outRoot) {
  console.error('用法：node live2d/tools/render_codex_rows.mjs <输出目录>');
  process.exit(1);
}
fs.mkdirSync(outRoot, { recursive: true });

// 重置模型状态后逐帧设定参数，按 60 FPS 推进物理并保存透明 PNG
async function renderRow(page, state, frames, stepSeconds, { expression = null, warmup = null } = {}) {
  await page.evaluate(`(() => {
    const v = window.viewer;
    v.stopMotions();
    v.clearParams();
    v.clearExpression();
    v.resetPhysics();
    ${expression ? `v.setExpression(${JSON.stringify(expression)});` : ''}
    v.step(0.6, 60);
    ${warmup ? `v.setParams(${JSON.stringify(warmup)}); v.step(0.45, 60);` : ''}
  })()`);
  const dir = path.join(outRoot, state);
  fs.mkdirSync(dir, { recursive: true });
  for (let i = 0; i < frames.length; i++) {
    await page.evaluate(`(() => { window.viewer.setParams(${JSON.stringify(frames[i])}); window.viewer.step(${stepSeconds}, 60); })()`);
    await page.screenshot(path.join(dir, `${String(i).padStart(2, '0')}.png`));
  }
}

// 6 行正面动作关键帧定义（参数对应 dist/models/chibi 模型）
const ROWS = [
  // Row 0 idle（6 帧，280/110/110/140/140/320 ms）：纯 Live2D 柔和呼吸起伏 + 微幅眼神轻移 + 帧 3 单帧干净眨眼
  {
    state : 'idle',
    step  : 0.14,
    warmup: { ParamBreath: 0.05, ParamBodyAngleY: -1.0, ParamAngleY: -0.5, ParamAngleZ: -0.4, ParamBodyAngleZ: -0.2, ParamArmLA: -0.6, ParamArmRA: 0.6, ParamEyeBallX: -0.04, ParamMouthForm: 0.14 },
    frames: [
      { ParamBreath: 0.00, ParamBodyAngleY: -1.2, ParamAngleY: -0.6, ParamAngleZ: -0.4, ParamBodyAngleZ: -0.2, ParamArmLA: -0.8, ParamArmRA:  0.8, ParamEyeLOpen: 1.00, ParamEyeROpen: 1.00, ParamEyeBallX:  0.00, ParamEyeBallY: 0.00, ParamMouthForm: 0.14 },
      { ParamBreath: 0.45, ParamBodyAngleY:  0.4, ParamAngleY:  0.3, ParamAngleZ:  0.4, ParamBodyAngleZ:  0.2, ParamArmLA:  0.2, ParamArmRA: -0.2, ParamEyeLOpen: 1.00, ParamEyeROpen: 1.00, ParamEyeBallX:  0.14, ParamEyeBallY: 0.05, ParamMouthForm: 0.17 },
      { ParamBreath: 1.00, ParamBodyAngleY:  2.0, ParamAngleY:  1.2, ParamAngleZ:  0.9, ParamBodyAngleZ:  0.4, ParamArmLA:  1.4, ParamArmRA: -1.4, ParamEyeLOpen: 1.00, ParamEyeROpen: 1.00, ParamEyeBallX:  0.12, ParamEyeBallY: 0.04, ParamMouthForm: 0.20 },
      { ParamBreath: 0.85, ParamBodyAngleY:  1.4, ParamAngleY:  0.8, ParamAngleZ:  0.5, ParamBodyAngleZ:  0.2, ParamArmLA:  1.0, ParamArmRA: -1.0, ParamEyeLOpen: 0.00, ParamEyeROpen: 0.00, ParamEyeBallX:  0.00, ParamEyeBallY: 0.00, ParamMouthForm: 0.18 },
      { ParamBreath: 0.35, ParamBodyAngleY: -0.2, ParamAngleY: -0.2, ParamAngleZ: -0.3, ParamBodyAngleZ: -0.2, ParamArmLA: -0.2, ParamArmRA:  0.2, ParamEyeLOpen: 1.00, ParamEyeROpen: 1.00, ParamEyeBallX: -0.10, ParamEyeBallY: 0.02, ParamMouthForm: 0.15 },
      { ParamBreath: 0.05, ParamBodyAngleY: -1.0, ParamAngleY: -0.5, ParamAngleZ: -0.5, ParamBodyAngleZ: -0.2, ParamArmLA: -0.6, ParamArmRA:  0.6, ParamEyeLOpen: 1.00, ParamEyeROpen: 1.00, ParamEyeBallX: -0.04, ParamEyeBallY: 0.00, ParamMouthForm: 0.14 },
    ],
  },
  // Row 3 waving（4 帧，140/140/140/280 ms）：平滑左右摆手 + 眼神随动作微转
  {
    state : 'waving',
    step  : 0.14,
    warmup: { ParamArmLA: 14, ParamForearmL: 138, ParamHandL: -0.25, ParamHandPose: 0, ParamMouthForm: 0.78, ParamCheek: 0.32 },
    frames: [
      { ParamAngleX:  5, ParamAngleY: 3, ParamAngleZ: -9, ParamBodyAngleZ: -2.2, ParamArmLA: 15, ParamForearmL: 142, ParamHandL: -0.85, ParamHandPose: 0, ParamMouthOpenY: 0.18, ParamMouthForm: 0.80, ParamEyeLOpen: 1.05, ParamEyeROpen: 1.05, ParamEyeBallX: -0.22, ParamEyeBallY: 0.12, ParamCheek: 0.35 },
      { ParamAngleX:  2, ParamAngleY: 5, ParamAngleZ: -2, ParamBodyAngleZ: -0.5, ParamArmLA: 17, ParamForearmL: 148, ParamHandL:  0.00, ParamHandPose: 0, ParamMouthOpenY: 0.35, ParamMouthForm: 0.90, ParamEyeLOpen: 1.10, ParamEyeROpen: 1.10, ParamEyeBallX:  0.08, ParamEyeBallY: 0.18, ParamCheek: 0.35 },
      { ParamAngleX: -2, ParamAngleY: 4, ParamAngleZ:  5, ParamBodyAngleZ:  1.4, ParamArmLA: 15, ParamForearmL: 142, ParamHandL:  0.85, ParamHandPose: 0, ParamMouthOpenY: 0.25, ParamMouthForm: 0.85, ParamEyeLOpen: 1.05, ParamEyeROpen: 1.05, ParamEyeBallX:  0.28, ParamEyeBallY: 0.14, ParamCheek: 0.35 },
      { ParamAngleX:  3, ParamAngleY: 2, ParamAngleZ: -3, ParamBodyAngleZ: -0.8, ParamArmLA: 14, ParamForearmL: 138, ParamHandL: -0.25, ParamHandPose: 0, ParamMouthOpenY: 0.12, ParamMouthForm: 0.78, ParamEyeLOpen: 1.02, ParamEyeROpen: 1.02, ParamEyeBallX: -0.06, ParamEyeBallY: 0.10, ParamCheek: 0.35 },
    ],
  },
  // Row 5 failed（8 帧，140*7+240 ms）：Sad 表情下垂头闭眼轻摇头并叹气
  {
    state     : 'failed',
    step      : 0.15,
    expression: 'Sad',
    frames    : [
      { ParamAngleX:  0, ParamAngleY:  -8, ParamAngleZ: -1, ParamBodyAngleY: -3.5, ParamBodyAngleZ: -0.4, ParamEyeLOpen: 0.72, ParamEyeROpen: 0.72, ParamEyeLTilt: -0.65, ParamEyeRTilt: -0.65, ParamBrowLY: -0.75, ParamBrowRY: -0.75, ParamMouthForm: -0.60, ParamMouthOpenY: 0.08, ParamEyeBallY: -0.25 },
      { ParamAngleX: -3, ParamAngleY: -14, ParamAngleZ: -4, ParamBodyAngleY: -5.5, ParamBodyAngleZ: -1.5, ParamEyeLOpen: 0.45, ParamEyeROpen: 0.45, ParamEyeLTilt: -0.85, ParamEyeRTilt: -0.85, ParamBrowLY: -0.90, ParamBrowRY: -0.90, ParamMouthForm: -0.75, ParamMouthOpenY: 0.05, ParamEyeBallY: -0.40 },
      { ParamAngleX: -6, ParamAngleY: -19, ParamAngleZ: -6, ParamBodyAngleY: -7.5, ParamBodyAngleZ: -2.4, ParamEyeLOpen: 0.00, ParamEyeROpen: 0.00, ParamEyeLTilt: -1.00, ParamEyeRTilt: -1.00, ParamBrowLY: -1.00, ParamBrowRY: -1.00, ParamMouthForm: -0.85, ParamMouthOpenY: 0.00, ParamEyeBallY: -0.50 },
      { ParamAngleX:  5, ParamAngleY: -20, ParamAngleZ:  5, ParamBodyAngleY: -8.0, ParamBodyAngleZ:  2.0, ParamEyeLOpen: 0.00, ParamEyeROpen: 0.00, ParamEyeLTilt: -1.00, ParamEyeRTilt: -1.00, ParamBrowLY: -1.00, ParamBrowRY: -1.00, ParamMouthForm: -0.85, ParamMouthOpenY: 0.00, ParamEyeBallY: -0.50 },
      { ParamAngleX: -5, ParamAngleY: -19, ParamAngleZ: -5, ParamBodyAngleY: -7.2, ParamBodyAngleZ: -1.8, ParamEyeLOpen: 0.20, ParamEyeROpen: 0.20, ParamEyeLTilt: -0.95, ParamEyeRTilt: -0.95, ParamBrowLY: -0.95, ParamBrowRY: -0.95, ParamMouthForm: -0.80, ParamMouthOpenY: 0.03, ParamEyeBallY: -0.55 },
      { ParamAngleX:  3, ParamAngleY: -16, ParamAngleZ:  3, ParamBodyAngleY: -6.0, ParamBodyAngleZ:  1.0, ParamEyeLOpen: 0.48, ParamEyeROpen: 0.48, ParamEyeLTilt: -0.85, ParamEyeRTilt: -0.85, ParamBrowLY: -0.85, ParamBrowRY: -0.85, ParamMouthForm: -0.75, ParamMouthOpenY: 0.00, ParamEyeBallY: -0.55 },
      { ParamAngleX:  0, ParamAngleY: -13, ParamAngleZ: -1, ParamBodyAngleY: -5.0, ParamBodyAngleZ: -0.4, ParamEyeLOpen: 0.55, ParamEyeROpen: 0.55, ParamEyeLTilt: -0.80, ParamEyeRTilt: -0.80, ParamBrowLY: -0.80, ParamBrowRY: -0.80, ParamMouthForm: -0.70, ParamMouthOpenY: 0.06, ParamEyeBallY: -0.45 },
      { ParamAngleX:  0, ParamAngleY: -10, ParamAngleZ: -1, ParamBodyAngleY: -4.2, ParamBodyAngleZ: -0.3, ParamEyeLOpen: 0.65, ParamEyeROpen: 0.65, ParamEyeLTilt: -0.70, ParamEyeRTilt: -0.70, ParamBrowLY: -0.75, ParamBrowRY: -0.75, ParamMouthForm: -0.65, ParamMouthOpenY: 0.02, ParamEyeBallY: -0.32 },
    ],
  },
  // Row 6 waiting（6 帧，150*5+260 ms）：歪头微抬眼看用户的期待摇摆
  {
    state : 'waiting',
    step  : 0.16,
    frames: [
      { ParamAngleX: -4, ParamAngleY: 4, ParamAngleZ:  10, ParamBodyAngleY: 1.0, ParamBodyAngleZ:  2.6, ParamEyeLOpen: 1.05, ParamEyeROpen: 1.05, ParamEyeBallX:  0.16, ParamEyeBallY: 0.42, ParamMouthForm: 0.35, ParamArmLA:  4, ParamForearmL: 0, ParamArmRA: -3, ParamForearmR: 0, ParamCheek: 0.28 },
      { ParamAngleX: -2, ParamAngleY: 6, ParamAngleZ:  13, ParamBodyAngleY: 2.5, ParamBodyAngleZ:  3.4, ParamEyeLOpen: 1.08, ParamEyeROpen: 1.08, ParamEyeBallX:  0.08, ParamEyeBallY: 0.46, ParamMouthForm: 0.45, ParamArmLA:  6, ParamForearmL: 0, ParamArmRA: -4, ParamForearmR: 0, ParamCheek: 0.28 },
      { ParamAngleX:  2, ParamAngleY: 5, ParamAngleZ:   4, ParamBodyAngleY: 1.2, ParamBodyAngleZ:  1.0, ParamEyeLOpen: 1.00, ParamEyeROpen: 1.00, ParamEyeBallX: -0.04, ParamEyeBallY: 0.40, ParamMouthForm: 0.38, ParamArmLA:  2, ParamForearmL: 0, ParamArmRA: -2, ParamForearmR: 0, ParamCheek: 0.28 },
      { ParamAngleX:  5, ParamAngleY: 4, ParamAngleZ:  -8, ParamBodyAngleY: 0.0, ParamBodyAngleZ: -2.2, ParamEyeLOpen: 0.10, ParamEyeROpen: 0.10, ParamEyeBallX: -0.15, ParamEyeBallY: 0.32, ParamMouthForm: 0.36, ParamArmLA: -3, ParamForearmL: 0, ParamArmRA:  4, ParamForearmR: 0, ParamCheek: 0.28 },
      { ParamAngleX:  4, ParamAngleY: 6, ParamAngleZ: -10, ParamBodyAngleY: 1.8, ParamBodyAngleZ: -2.6, ParamEyeLOpen: 1.06, ParamEyeROpen: 1.06, ParamEyeBallX: -0.10, ParamEyeBallY: 0.44, ParamMouthForm: 0.46, ParamArmLA: -4, ParamForearmL: 0, ParamArmRA:  5, ParamForearmR: 0, ParamCheek: 0.28 },
      { ParamAngleX: -1, ParamAngleY: 4, ParamAngleZ:   3, ParamBodyAngleY: 0.6, ParamBodyAngleZ:  0.8, ParamEyeLOpen: 1.05, ParamEyeROpen: 1.05, ParamEyeBallX:  0.08, ParamEyeBallY: 0.40, ParamMouthForm: 0.36, ParamArmLA:  2, ParamForearmL: 0, ParamArmRA: -2, ParamForearmR: 0, ParamCheek: 0.28 },
    ],
  },
  // Row 7 running（6 帧，120*5+220 ms）：单拍顺滑讲解节奏（微倾点头 + 抬指轻强调 + 单次自然开口 + 眼神顺滑扫视）
  {
    state : 'running',
    step  : 0.14,
    warmup: { ParamAngleX: 1, ParamAngleY: -0.5, ParamAngleZ: -1, ParamBodyAngleY: -0.2, ParamBodyAngleZ: -0.3, ParamArmLA: 15, ParamForearmL: 136, ParamHandL: -0.06, ParamHandPose: 1, ParamMouthForm: 0.44, ParamCheek: 0.24 },
    frames: [
      { ParamAngleX: 2, ParamAngleY:  0.0, ParamAngleZ: -3, ParamBodyAngleY:  0.0, ParamBodyAngleZ: -0.8, ParamEyeBallX: -0.12, ParamEyeBallY: 0.08, ParamMouthOpenY: 0.00, ParamMouthForm: 0.45, ParamArmLA: 15, ParamForearmL: 136, ParamHandL: -0.05, ParamHandPose: 1, ParamCheek: 0.24 },
      { ParamAngleX: 4, ParamAngleY:  2.5, ParamAngleZ: -6, ParamBodyAngleY:  1.2, ParamBodyAngleZ: -1.4, ParamEyeBallX:  0.00, ParamEyeBallY: 0.12, ParamMouthOpenY: 0.16, ParamMouthForm: 0.55, ParamArmLA: 17, ParamForearmL: 142, ParamHandL:  0.12, ParamHandPose: 1, ParamCheek: 0.26 },
      { ParamAngleX: 5, ParamAngleY:  3.5, ParamAngleZ: -7, ParamBodyAngleY:  1.8, ParamBodyAngleZ: -1.6, ParamEyeBallX:  0.16, ParamEyeBallY: 0.14, ParamMouthOpenY: 0.26, ParamMouthForm: 0.58, ParamArmLA: 18, ParamForearmL: 145, ParamHandL:  0.20, ParamHandPose: 1, ParamCheek: 0.26 },
      { ParamAngleX: 3, ParamAngleY:  1.5, ParamAngleZ: -5, ParamBodyAngleY:  0.8, ParamBodyAngleZ: -1.1, ParamEyeBallX:  0.10, ParamEyeBallY: 0.10, ParamMouthOpenY: 0.14, ParamMouthForm: 0.52, ParamArmLA: 17, ParamForearmL: 142, ParamHandL:  0.10, ParamHandPose: 1, ParamCheek: 0.26 },
      { ParamAngleX: 1, ParamAngleY: -1.0, ParamAngleZ: -2, ParamBodyAngleY: -0.4, ParamBodyAngleZ: -0.5, ParamEyeBallX: -0.04, ParamEyeBallY: 0.06, ParamMouthOpenY: 0.00, ParamMouthForm: 0.45, ParamArmLA: 15, ParamForearmL: 137, ParamHandL: -0.04, ParamHandPose: 1, ParamCheek: 0.24 },
      { ParamAngleX: 1, ParamAngleY: -0.5, ParamAngleZ: -1, ParamBodyAngleY: -0.2, ParamBodyAngleZ: -0.3, ParamEyeBallX: -0.10, ParamEyeBallY: 0.06, ParamMouthOpenY: 0.00, ParamMouthForm: 0.44, ParamArmLA: 15, ParamForearmL: 136, ParamHandL: -0.06, ParamHandPose: 1, ParamCheek: 0.24 },
    ],
  },
  // Row 8 review（6 帧，150*5+280 ms）：摊开土星观测笔记本专注审阅，含双前臂收拢与视线左右扫读
  {
    state : 'review',
    step  : 0.16,
    warmup: { ParamPoseRead: 1, ParamReadOpen: 1, ParamReadLift: 0.10, ParamArmLA: 9, ParamArmRA: 9, ParamForearmL: -112, ParamForearmR: 99, ParamAngleY: -16, ParamBodyAngleY: -3 },
    frames: [
      { ParamPoseRead: 1, ParamReadOpen: 1, ParamReadLift: 0.05, ParamArmLA: 9, ParamArmRA: 9, ParamForearmL: -112, ParamForearmR: 99, ParamBreath: 0.15, ParamAngleX: -7, ParamAngleY: -16, ParamAngleZ: -4, ParamBodyAngleY: -3.5, ParamBodyAngleZ: -1.5, ParamEyeBallX: -0.75, ParamEyeBallY: -0.65, ParamEyeLOpen: 1.00, ParamEyeROpen: 1.00, ParamMouthForm: 0.22 },
      { ParamPoseRead: 1, ParamReadOpen: 1, ParamReadLift: 0.28, ParamArmLA: 9, ParamArmRA: 9, ParamForearmL: -112, ParamForearmR: 99, ParamBreath: 0.65, ParamAngleX: -2, ParamAngleY: -14, ParamAngleZ: -1, ParamBodyAngleY: -1.5, ParamBodyAngleZ: -0.4, ParamEyeBallX: -0.15, ParamEyeBallY: -0.60, ParamEyeLOpen: 1.00, ParamEyeROpen: 1.00, ParamMouthForm: 0.28 },
      { ParamPoseRead: 1, ParamReadOpen: 1, ParamReadLift: 0.42, ParamArmLA: 9, ParamArmRA: 9, ParamForearmL: -112, ParamForearmR: 99, ParamBreath: 0.90, ParamAngleX:  6, ParamAngleY: -15, ParamAngleZ:  4, ParamBodyAngleY: -2.0, ParamBodyAngleZ:  1.4, ParamEyeBallX:  0.65, ParamEyeBallY: -0.62, ParamEyeLOpen: 1.00, ParamEyeROpen: 1.00, ParamMouthForm: 0.35 },
      { ParamPoseRead: 1, ParamReadOpen: 1, ParamReadLift: 0.30, ParamArmLA: 9, ParamArmRA: 9, ParamForearmL: -112, ParamForearmR: 99, ParamBreath: 0.60, ParamAngleX:  3, ParamAngleY: -20, ParamAngleZ:  2, ParamBodyAngleY: -4.5, ParamBodyAngleZ:  0.8, ParamEyeBallX:  0.30, ParamEyeBallY: -0.68, ParamEyeLOpen: 0.08, ParamEyeROpen: 0.08, ParamMouthForm: 0.48 },
      { ParamPoseRead: 1, ParamReadOpen: 1, ParamReadLift: 0.18, ParamArmLA: 9, ParamArmRA: 9, ParamForearmL: -112, ParamForearmR: 99, ParamBreath: 0.35, ParamAngleX: -2, ParamAngleY: -13, ParamAngleZ: -2, ParamBodyAngleY: -1.2, ParamBodyAngleZ: -0.8, ParamEyeBallX: -0.25, ParamEyeBallY: -0.58, ParamEyeLOpen: 1.02, ParamEyeROpen: 1.02, ParamMouthForm: 0.55 },
      { ParamPoseRead: 1, ParamReadOpen: 1, ParamReadLift: 0.08, ParamArmLA: 9, ParamArmRA: 9, ParamForearmL: -112, ParamForearmR: 99, ParamBreath: 0.20, ParamAngleX: -6, ParamAngleY: -15, ParamAngleZ: -3, ParamBodyAngleY: -3.0, ParamBodyAngleZ: -1.2, ParamEyeBallX: -0.65, ParamEyeBallY: -0.64, ParamEyeLOpen: 1.00, ParamEyeROpen: 1.00, ParamMouthForm: 0.28 },
    ],
  },
];

const page = await openViewer({ model: MODEL, mode: 'test', size: [WIDTH, HEIGHT], frame: BASE_FRAME, margin: 0.015, bg: 'transparent', softwareRendering: true });
try {
  for (const row of ROWS) await renderRow(page, row.state, row.frames, row.step, row);
} finally {
  page.close();
}
