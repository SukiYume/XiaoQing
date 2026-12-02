<h1 align="center">小青角色设计与 Live2D 模型</h1>

<p align="center">
  <img src="dist/standard/icon.png" alt="小青标准版" width="128">
  <img src="dist/chibi/icon.png" alt="小青 Q 版" width="128">
</p>

<p align="center">
  <strong>标准版（约六头身）与 Q 版（约三头身）角色设定集、Cubism 原生工程、直播运行包、桌面宠物与 Codex 精灵包</strong><br>
  支持 VTube Studio 面捕直播、OBS 透明浏览器源、Electron 桌面宠物与 Codex 桌宠。
</p>

<p align="center">
  <a href="#目录结构">目录结构</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#模型内容与参数">模型内容与参数</a> ·
  <a href="#重新构建">重新构建</a> ·
  <a href="#已知限制">已知限制</a>
</p>

---

## 概览

本目录集中存放小青的静态角色设定图册（[reference/README.md](reference/README.md)）、美术源文件、脚本化原生绑定管线、Cubism 工程、两套 Cubism 5.0 运行包、Codex 桌宠精灵包、网页查看器与桌面宠物外壳。

```mermaid
flowchart LR
    A["art/&lt;版本&gt;/gen + parts.json"] --> B["rig/build_parts.py"]
    B --> C["art/&lt;版本&gt;/xiaoqing.psd"]
    C --> D["rig/rig.py (Cubism 5.3 MCP)"]
    D --> E["dist/&lt;版本&gt;.cmo3"]
    D --> F["dist/&lt;版本&gt;/ (moc3 + physics + motions + vtube.json)"]
    F --> G["VTube Studio / OBS / pet"]
    F --> H["rig/build_codex_pet.py + pet/render_codex_rows.mjs"]
    I["art/codex-pet/ (侧跑与跳跃 PNG)"] --> H
    H --> J["dist/codex-pet/ (spritesheet.webp + pet.json)"]
```

## 目录结构

| 路径 | 说明 |
| --- | --- |
| `reference/` | 角色设定图册（`standard/` 与 `chibi/` 各 7 页高质量 WebP 设定图、`README.md`、`PROMPTS.md`） |
| `art/<版本>/` | 切件清单 `parts.json`（载入 PSD `xiaoqing.psd`、中性母图 `reference.png` 与切件原稿 `gen/` 体积较大，仅在本地重建时保留，不随公开仓库分发） |
| `art/codex-pet/` | Codex 桌宠所需的 5 张无损透明 PNG 源条（`running-right-1/2.png`、`running-left-1/2.png`、`jumping.png`） |
| `rig/` | 构建与绑定脚本（`build_parts.py`、`rig.py`、`shapes.py`、`shell.py`、`cubism.py`、`build_codex_pet.py`）、版本配置（`standard.json`、`chibi.json`）及共用表演配置（`performance.json`） |
| `dist/` | 构建产物：`standard/` 与 `chibi/` 两套 Cubism 5.0 运行包（含 `moc3`、贴图集、物理、动作、表情、`viewer.json`、`xiaoqing.vtube.json` 及 `_vts` 变体），以及 Codex 桌宠精灵包 `codex-pet/`（`spritesheet.webp`、`pet.json` 与交互预览页 `index.html`）；本地由 `rig/rig.py` 生成的 `standard.cmo3` / `chibi.cmo3` 不随仓库分发 |
| `pet/` | 桌面宠物、OBS 透明网页源与 Codex 桌宠渲染（`start-pet.cmd`、`main.js`、`preload.js`、`serve.cjs`、`render_codex_rows.mjs`、`src/`、`public/`、`build.mjs`、`smoke.mjs`）；基于 Cubism SDK 构建出的 `public/live2dcubismcore.min.js`、`public/viewer.js` 与 `public/shaders/` 不随仓库分发 |

## 快速开始

### 桌面宠物

公开仓库不包含 Live2D Cubism SDK for Web 的闭源运行库。首次克隆后需先自行下载官方 **Live2D Cubism SDK for Web**，将 `core/live2dcubismcore.min.js` 与 `CubismWebFramework/` 放到同一目录并通过 `CUBISM_VENDOR` 指定（默认读取仓库上级目录 `../live2d-vendor/cubism`），再在 `pet/` 安装依赖并构建查看器：

```powershell
cd pet
npm install
$env:CUBISM_VENDOR="你的\cubism-sdk\路径"
node build.mjs
```

构建完成后双击 `pet/start-pet.cmd` 启动透明无边框桌宠（默认停靠屏幕右下角，单实例运行）。启动脚本会把 Electron 运行时复制到 `%LOCALAPPDATA%\xiaoqing-pet\` 后启动。

- **交互**：启动时正视前方，移动鼠标后视线柔和跟随，鼠标静止 4 秒后自然回正；点击头部开心，点击身体受惊害羞；透明区域自动穿透点击，移出窗口立即恢复穿透。
- **拖拽与缩放**：按住人物拖动可移动位置（限制在屏幕工作区内），按住 `Ctrl` 滚动滚轮缩放，位置与缩放自动保存。
- **待机与睡眠**：首个待机播放呼吸，之后轮换观望、歪头与换重心，间隔触发挥手、抱书挥手、看书、指点讲解、点头、摇头或打哈欠；长时间无交互后入睡（帧率降至 30 FPS），点击醒来。
- **菜单**：右键人物可直接选择表情、动作、循环播放与保持状态；系统托盘可切换标准版 / Q 版、窗口大小、置顶状态、复位右下角与退出。

### VTube Studio 直播

将 `dist/standard` 或 `dist/chibi` 整个文件夹复制到 VTube Studio 模型目录，包内 `xiaoqing.vtube.json` 已附带面捕映射、自动呼吸、丢追待机与热键。

- **面捕、睁眼与对口型**：转头带动头与身体 XYZ、双眼独立开合（`[0.16, 0.80] → [0, 1]`，自然睁眼满开、睁大可达 `1.2`）、视线、双眉高度（`[0.15, 0.95] → [-0.24, 0.24]`）、腮红、VTS 原生自动呼吸（`ParamBreath`）以及丢追待机呼吸；口型由 `VoiceVolumePlusMouthOpen`（`[0.04, 0.82] → [0, 1]`）、`VoiceFrequencyPlusMouthSmile`（`[0.24, 0.74] → [-1, 1]`）和 `MouthX → ParamMouthSkew` 共同驱动，支持 `A / I / U / E / O` 圆滑五元音变化。
- **手势热键 `N1`–`N4`**：挥手、抱书挥手、看书、指点讲解（指向 `_vts` 变体，仅控制手臂，播放期间头眼嘴仍由面捕驱动）。
- **表演热键 `N5`–`N9`、`N0`、`Numpad1`**：点头、摇头、打哈欠、被摸头、被碰到身体、睡觉、醒来。
- **表情热键 `F1`–`F9`**：`F1` 清除全部表情，`F2`–`F9` 依次开关开心、得意、吃惊、不满、害羞、难过、困、兴奋；带张口参数的表情自动指向 `_vts` 变体把口型留给面捕，“不满”表情开口说话时平滑切到张口口型。

> [!NOTE]
> 在 VTube Studio 设置中开启 **麦克风（Use Microphone）** 并选择 **高级口型同步（Advanced Lipsync）**，校准 `A / I / U / E / O` 后可由语音频率与摄像头共同驱动口型；不开麦克风时自动退回摄像头口型。覆盖更新模型目录时连同 `xiaoqing.vtube.json` 一并覆盖以确保参数区间同步生效。

### Codex 桌宠

`dist/codex-pet/` 包含 `spritesheet.webp`（`1536 × 1872` 透明 8×9 无损图集，单格 `192 × 208`，正面 6 行由 `dist/chibi` 4× Live2D 渲染，左右侧跑与跳跃由 `art/codex-pet/` 无损透明 PNG 提取，共 57 帧）、`pet.json` 与独立交互预览页 `index.html`。直接用浏览器打开 `dist/codex-pet/index.html`（或通过 `node pet/serve.cjs` 访问）即可体验悬停跳跃、左右拖拽奔跑、四档背景切换与逐帧检视；部署到 Codex 时将 `spritesheet.webp` 与 `pet.json` 复制到 `~/.codex/pets/<pet-id>/` 即可启用。

### OBS 浏览器源

完成上方 `node pet/build.mjs` 后，启动本地静态服务并打印半身与全身地址（附带的 Codex 预览地址无需 Cubism SDK）：

```powershell
node pet/serve.cjs
```

将打印出的地址填入 OBS 浏览器源即可获得透明背景画面。在地址末尾附加 `&mic=1` 可开启麦克风音量驱动口型（OBS 启动参数需包含 `--enable-media-stream`，无交互手势时建议加 `--autoplay-policy=no-user-gesture-required`）。

## 模型内容与参数

### 表情与动作

- **9 种表情**：平静（`Calm`）、开心（`Happy`）、得意（`Smug`）、吃惊（`Surprised`）、不满（`Annoyed`）、害羞（`Shy`）、难过（`Sad`）、困（`Sleepy`）、兴奋（`Excited`）。
- **15 个动作**：`Idle`（4 段待机）、`Wave`、`WaveBook`、`Read`、`Point`、`Nod`、`ShakeHead`、`Yawn`、`TapHead`、`TapBody`、`Sleep`、`WakeUp`。

### 自定义参数

标准参数（`ParamAngleX/Y/Z`、`ParamBodyAngleX/Y/Z`、`ParamBreath`、`ParamEyeLOpen/ROpen`、`ParamEyeBallX/Y`、`ParamBrowLY/RY/LAngle/RAngle`、`ParamMouthOpenY`、`ParamMouthForm`、`ParamCheek`）按角色自身左右命名；扩展参数如下：

| 参数 | 作用 |
| --- | --- |
| `ParamEyeLTilt`、`ParamEyeRTilt` | 上眼睑倾斜（正值压内眼角表现生气，负值压外眼角表现难过） |
| `ParamMouthO`、`ParamMouthPout`、`ParamMouthSkew` | O 形嘴、噘嘴切换与嘴部左右偏斜 |
| `ParamArmLA`、`ParamArmRA` | 上臂绕肩关节摆动（±20°） |
| `ParamForearmL`、`ParamForearmR` | 前臂绕肘关节转动（度），随转角自动换件 |
| `ParamHandL`、`ParamHandPose` | 左手绕腕摆动与挥手 / 指点手型切换 |
| `ParamPoseRead`、`ParamReadLift` | 看书双臂与摊开笔记切换及抬放 |
| `ParamAhoge`、`ParamTuft`、`ParamEarring`、`ParamBowSway`、`ParamSkirt` | 物理驱动的呆毛、侧束发、星形耳坠、领结与裙摆摇动 |

## 重新构建

重建工程与运行包需要运行中的 **Cubism Editor 5.3**、**cubism53-native-mcp**（环境变量 `CUBISM53_MCP_DIR` 与 `CUBISM53_JDK_HOME` 可指定路径）与 **Node.js**。以下命令均在 `docs/character-design/` 下运行：

```powershell
# 1. 重建载入 PSD（修改 art/<版本>/parts.json 或 gen/ 后运行）
python rig/build_parts.py standard

# 2. 原生构建 Cubism 工程并导出运行包（将 standard 换成 chibi 构建 Q 版）
<mcp-python> -X utf8 rig/rig.py standard

# 3. 重建前端画布脚本（修改 pet/src/ 后运行）
node pet/build.mjs

# 4. 重建 Codex 桌宠精灵包（依赖 dist/chibi、art/codex-pet 与 Chrome）
python rig/build_codex_pet.py

# 5. 运行冒烟检查
node pet/smoke.mjs dist/standard/xiaoqing.model3.json work/smoke-standard
```

## 已知限制

- 基于正面立绘椭球投影，满行程转头约对应 15°–18° 偏转，更大侧脸角度需另绘侧脸素材。
- Live2D 模型不含走路动画，全部动作为双脚并排正面站姿；Codex 桌宠受客户端协议限制，固定为 `8 × 9` 帧动画（每行 4–8 帧、3–8 FPS）。
- 前臂跨换件角时袖褶轮廓与叠放层级会有一次切换；看书翻开瞬间笔记由合到开位置微跳且书页不翻动；在 VTube Studio 中看书期间切到其他热键不经过查看器的收书缓冲。
- VTube Studio 中无手部追踪，手臂动作通过热键触发；部分标准参数（`ParamEyeLSmile/RSmile`、`ParamBrowLX/RX/LForm/RForm`）未绑定关键形。
- 桌宠窗口在人物右侧预留了抬手挥动范围的透明区域，停靠右下角时人物距离屏幕右缘约 60 像素（中号窗口）。

---

<p align="center"><sub>XiaoQing Character Design &amp; Live2D · Standard &amp; Chibi</sub></p>
