<h1 align="center">小青角色设计与 Live2D 模型</h1>

<p align="center">
  <img src="dist/models/standard/icon.png" alt="小青标准版" width="112">
  <img src="dist/models/standard-summer/icon.png" alt="小青标准版 · 夏日连衣裙" width="112">
  <img src="dist/models/chibi/icon.png" alt="小青 Q 版" width="112">
  <img src="dist/models/chibi-summer/icon.png" alt="小青 Q 版 · 夏日连衣裙" width="112">
</p>

<p align="center">
  <strong>标准版（约六头身）与 Q 版（约三头身）角色设定集、Cubism 原生工程、直播运行包、桌面宠物与 Codex 精灵包</strong><br>
  支持 VTube Studio 面捕直播、OBS 透明浏览器源、Electron 桌面宠物、通用网页挂件与 Codex 桌宠。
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

本目录集中存放小青的[静态角色设定图册](reference/README.md)、美术源文件、脚本化原生绑定管线、Cubism 工程、四套 Cubism 5.0 运行包、Codex 桌宠精灵包、网页查看器与桌面宠物外壳。

人物经历和性格以[项目人物档案](../../core/persona.md)为准。

```mermaid
flowchart LR
    A["art/&lt;版本&gt;/gen + parts.json"] --> B["rig/build_parts.py"]
    B --> C["art/&lt;版本&gt;/xiaoqing.psd"]
    C --> D["rig/rig.py (Cubism 5.3 MCP)"]
    D --> E["dist/models/&lt;版本&gt;.cmo3"]
    D --> F["dist/models/&lt;版本&gt;/ (moc3 + physics + motions + vtube.json)"]
    F --> G["VTube Studio"]
    F --> V["pet/build.mjs → dist/viewer/ (OBS)"]
    F --> P["pet/build.mjs --desktop → dist/desktop-pet/ (独立桌面宠物)"]
    V --> P
    F --> W["pet/build-widget.mjs → dist/web-pet/ (通用网页挂件)"]
    F --> H["rig/build_codex_pet.py + pet/render_codex_rows.mjs"]
    I["art/codex-pet/ (侧跑与跳跃 PNG)"] --> H
    J["pet/codex-preview/ (预览页与字体)"] --> H
    H --> K["dist/codex-pet/ (spritesheet.webp + pet.json + index.html)"]
```

## 目录结构

| 路径 | 说明 |
| --- | --- |
| `reference/` | 角色设定图册（`standard/` 与 `chibi/` 各 8 页高质量 WebP 设定图、`README.md`、`PROMPTS.md`） |
| `art/<版本>/` | 切件清单 `parts.json`（载入 PSD `xiaoqing.psd`、中性母图 `reference.png` 与切件原稿 `gen/` 体积较大，仅在本地重建时保留，不随公开仓库分发） |
| `art/codex-pet/` | Codex 桌宠所需的 5 张无损透明 PNG 源条（`running-right-1/2.png`、`running-left-1/2.png`、`jumping.png`） |
| `rig/` | 构建与绑定脚本（`build_parts.py`、`rig.py`、`shapes.py`、`shell.py`、`cubism.py`、`build_codex_pet.py`）、版本配置（`standard.json`、`standard-summer.json`、`chibi.json`、`chibi-summer.json`）及共用表演配置（`performance.json`）。夏装从同版美术清单的 `base` 读取基础绑定，`parts` 和 `folders` 按名称覆盖，其他字段整项覆盖 |
| `pet/` | 桌面宠物外壳、通用网页挂件、OBS 透明网页源、本地静态服务与 Codex 桌宠渲染预览源码（`src/`、`codex-preview/`、`main.js`、`preload.js`、`menu.html`、`serve.cjs`、`start-pet.cmd`、`build.mjs`、`build-widget.mjs`、`browser.mjs`、`smoke.mjs`、`render_codex_rows.mjs`） |
| `dist/models/` | 四套 Cubism 5.0 运行包（`standard/`、`standard-summer/`、`chibi/`、`chibi-summer/`，含 `moc3`、贴图集、物理、动作、表情、`viewer.json`、`xiaoqing.vtube.json` 及 `_vts` 变体）；本地生成的 `*.cmo3` 工程文件不随仓库分发 |
| `dist/viewer/` | 独立 OBS 透明浏览器源部署包（含 `index.html`、`viewer.js`、`live2dcubismcore.min.js`、`shaders/`、`serve.cjs`），由 `node pet/build.mjs` 构建，不随仓库分发 |
| `dist/desktop-pet/` | 完全自包含的 Windows 桌面宠物单目录分发包（含 `start-pet.cmd`、`electron/`、`main.js`、`preload.js`、`menu.html`、`fusion-pixel.woff2`、`serve.cjs`、`package.json`、`viewer/` 与 `models/`），由 `node pet/build.mjs --desktop` 构建，不随仓库分发 |
| `dist/web-pet/` | 通用网页 Live2D 挂件静态部署包（含 `xiaoqing-pet.js`、`xiaoqing-pet-runtime.js`、`live2dcubismcore.min.js`、`shaders/`、`fusion-pixel.woff2`、`index.html` 与 `models/`），由 `node pet/build-widget.mjs` 构建，不随仓库分发 |
| `dist/codex-pet/` | Codex 桌宠精灵包（`spritesheet.webp`、`pet.json`）；交互预览页 `index.html` 与 `fusion-pixel.woff2` 由 `rig/build_codex_pet.py` 从 `pet/codex-preview/` 复制进来，不随仓库分发 |
| `vendor/` | 本地构建依赖，不随公开仓库分发（`cubism/` 存放闭源 Cubism SDK for Web，`cubism53-native-mcp/` 存放 Cubism 5.3 原生 MCP 桥接工具） |

## 快速开始

### 桌面宠物

公开仓库不包含 Live2D Cubism SDK for Web 的闭源运行库。首次克隆后需先自行下载官方 **Live2D Cubism SDK for Web**，把 SDK 的 `Core` 目录（含 `live2dcubismcore.min.js`）复制为 `vendor/cubism/core/`，再把 `CubismWebFramework/` 放到 `vendor/cubism/` 下（用 `CUBISM_VENDOR` 时，让它指向含这两个目录的根），再在 `pet/` 安装依赖并构建 Windows 桌宠：

```powershell
cd pet
npm install
$env:CUBISM_VENDOR="你的\cubism-sdk\路径"
npm run build:desktop
```

双击 `dist/desktop-pet/start-pet.cmd` 启动桌宠，或在 `pet/` 下运行 `npm start`。`dist/desktop-pet/` 是完全自包含的单目录包（内含 `start-pet.cmd`、`electron/`、外壳脚本、`viewer/` 与 `models/`），整体复制到任意位置即可独立运行，启动脚本将运行库缓存到 `%LOCALAPPDATA%\xiaoqing-pet\`。

- **交互**：启动时正视前方，移动鼠标后视线柔和跟随，鼠标静止 4 秒后自然回正；点击头部开心，点击身体受惊害羞；透明区域自动穿透点击，移出窗口立即恢复穿透。
- **拖拽与缩放**：按住人物拖动可移动位置（限制在屏幕工作区内），按住 `Ctrl` 滚动滚轮缩放，位置与缩放自动保存。
- **待机与睡眠**：首个待机播放呼吸，之后轮换观望、歪头与换重心，间隔触发挥手、抱书挥手、看书、指点讲解、点头、摇头或打哈欠；长时间无交互后入睡（帧率降至 30 FPS），点击醒来。
- **菜单**：右键人物弹出与网页挂件同款的像素浮窗控制面板，可直接切换体型（Q 版 / 标准）、服装（校园 / 夏日）、窗口大小（小 / 中 / 大）、表情与动作分页（支持连续点击、循环、保持与恢复自动），并内置置顶、复位与退出；系统托盘提供同步的两维切换与快捷控制。

### VTube Studio 直播

将所需的模型目录（`dist/models/standard`、`dist/models/standard-summer`、`dist/models/chibi`、`dist/models/chibi-summer`）分别复制到 VTube Studio 模型目录，包内 `xiaoqing.vtube.json` 已附带默认全身缩放（标准版 `0.86`、Q 版 `0.82`，为发梢与鞋底保留余量）、面捕映射、自动呼吸、丢追待机与热键。实际开播前需在 VTS 与 OBS 中按最终直播分辨率核对全身构图与授权标志显示。

- **面捕、睁眼与对口型**：转头带动头与身体 XYZ、双眼独立开合（`[0.16, 0.80] → [0, 1]`，自然睁眼满开、睁大可达 `1.2`）、视线、双眉高度（`[0.15, 0.95] → [-0.24, 0.24]`）、笑眼与腮红、VTS 原生自动呼吸（`ParamBreath`）以及丢追待机呼吸；口型由 `VoiceVolumePlusMouthOpen`（`[0.04, 0.82] → [0, 1]`）与 `VoiceFrequencyPlusMouthSmile`（`[0.24, 0.74] → [-1, 1]`）组合驱动（未配置五条独立的 `VoiceA / I / U / E / O` 映射）。
- **跟踪器通道边界**：普通摄像头（OpenSeeFace）提供头身三轴、眼开合、视线、双眉高度、微笑与口型音量／频率通道；`FaceAngry`（驱动眉角与眉形）与 `MouthX`（驱动 `ParamMouthSkew` 嘴角偏移）依赖 iOS ARKit 等支持对应输入的跟踪器，普通摄像头未提供这两类输入，不影响眉高与基础张嘴。
- **手势热键 `N1`–`N4`**：挥手、抱书挥手、看书、指点讲解（指向 `_vts` 变体，仅控制手臂与道具姿态，避开面捕通道与自动呼吸 `ParamBreath`）。
- **表演热键 `N5`–`N9`、`N0`、`Numpad1`**：点头、摇头、打哈欠、被摸头、被碰到身体、睡觉、醒来。
- **表情热键 `F1`–`F9`**：`F1` 清除全部表情，`F2`–`F9` 依次开关开心、得意、吃惊、不满、害羞、难过、困、兴奋；带张口参数的表情自动指向 `_vts` 变体把口型留给面捕，“不满”表情开口说话时平滑切到张口口型。

> [!NOTE]
> 在 VTube Studio 设置中开启 **麦克风（Use Microphone）** 并选择 **高级口型同步（Advanced Lipsync）**，可由语音频率与摄像头共同驱动口型；不开麦克风时自动退回摄像头口型。更新已安装模型时保留个人热键与校准，连同 `.moc3`、动作、表情和 `xiaoqing.vtube.json` 同步部署。

### 通用网页挂件（Web Pet）

`pet/build-widget.mjs` 读取 `dist/models/<版本>/` 并把 Live2D 内核与 Shadow DOM 组件（`pet/src/widget.ts`、`pet/src/widget-runtime.ts`）打包到独立的静态目录 `dist/web-pet/`（含约 31 KB 的零依赖入口 `xiaoqing-pet.js`、展开后按序懒加载的 `live2dcubismcore.min.js` 与 `xiaoqing-pet-runtime.js`、`shaders/`、像素字体 `fusion-pixel.woff2`、自动压制成 2048px WebP 贴图的 `models/<版本>/` 四套模型，以及独立在线展厅 `index.html`）。

```powershell
# 在 docs/character-design/ 下构建部署包（依赖 CUBISM_VENDOR 与 Python Pillow）
node pet/build-widget.mjs
```

将 `dist/web-pet/` 部署到任意静态目录（例如独立路径 `/xiaoqing-pet/`）后，任意网页（原生 HTML、Astro、VitePress、SPA 等）只需一行即可挂载：

```html
<script src="https://你的域名/xiaoqing-pet/xiaoqing-pet.js" data-edition="chibi" defer></script>
```

- **特性**：Shadow DOM 样式隔离、像素级透明区点击穿透、全局鼠标视线跟随、摸头/戳身互动与随机气泡、拖拽定位与角落头像胶囊收起（收起与切后台自动暂停渲染）、右键/悬浮菜单切换动作表情与四套模型（体型与服装）、亮/暗主题自适应。
- **可选属性**：`data-edition`（`chibi` / `chibi-summer` / `standard` / `standard-summer`）、`data-position`（`bottom-right` / `bottom-left`）、`data-size`（像素高度，默认 `280`）、`data-lazy`（`idle` / `click` / `eager`；手机端默认收起为头像框点击加载，桌面端默认空闲展开）、`data-theme`（`auto` / `dark` / `light`）、`data-greeting`、`data-quiet`、`data-manual`。
- **宿主联动 API**：通过 `window.XiaoQingPet.instance` 调用 `say(text, ms)`、`setExpression(name)`、`playMotion(group, index)`、`setEdition(ed)`、`expand()` / `collapse()`（可读取 `isCollapsed`），修改 `theme` 属性即可即时切换主题；监听 `xiaoqing-pet:tap` 事件（`e.detail.area` 为 `Head` / `Body` / `Wake`）可接管默认点击气泡。
- **跨站部署提示**：静态目录建议配 `Access-Control-Allow-Origin` 放行目标站点域名；若宿主站开启严格 CSP，需为 `script-src` 增加 `'wasm-unsafe-eval'` 并放行该静态目录来源。

### Codex 桌宠

`dist/codex-pet/` 包含 `spritesheet.webp`（`1536 × 1872` 透明 8×9 无损图集，单格 `192 × 208`，正面 6 行由 `dist/models/chibi` 4× Live2D 渲染，左右侧跑与跳跃由 `art/codex-pet/` 无损透明 PNG 提取，共 57 帧）与 `pet.json`；运行 `rig/build_codex_pet.py` 后，目录里还有独立交互预览页 `index.html`（源码位于 `pet/codex-preview/`）。直接用浏览器打开 `dist/codex-pet/index.html`（或通过 `node pet/serve.cjs` / `node dist/viewer/serve.cjs` 访问）即可体验悬停跳跃、左右拖拽奔跑、四档背景切换与逐帧检视；部署到 Codex 时将 `spritesheet.webp` 与 `pet.json` 复制到 `~/.codex/pets/<pet-id>/` 即可启用。

### OBS 浏览器源

构建 `dist/viewer/` 后，启动本地静态服务并打印半身与全身地址（附带的 Codex 与网页挂件预览地址无需额外配置）：

```powershell
# 运行源码目录或产物包内的服务脚本均可
node pet/serve.cjs
node dist/viewer/serve.cjs
```

将打印出的地址填入 OBS 浏览器源即可获得透明画面。在该地址末尾附加 `&mic=1` 可开启麦克风音量驱动口型（OBS 启动参数需包含 `--enable-media-stream`，无交互手势时建议加 `--autoplay-policy=no-user-gesture-required`）。

真人面捕直播使用 VTube Studio 的画面输出，在 OBS 中添加 Spout2 来源并选择 `VTubeStudioSpout` 即可接入透明画面。

## 模型内容与参数

### 表情与动作

- **9 种表情**：平静（`Calm`）、开心（`Happy`）、得意（`Smug`）、吃惊（`Surprised`）、不满（`Annoyed`）、害羞（`Shy`）、难过（`Sad`）、困（`Sleepy`）、兴奋（`Excited`）。
- **15 个动作**：`Idle`（4 段待机）、`Wave`、`WaveBook`、`Read`、`Point`、`Nod`、`ShakeHead`、`Yawn`、`TapHead`、`TapBody`、`Sleep`、`WakeUp`。

### 自定义参数

标准参数（`ParamAngleX/Y/Z`、`ParamBodyAngleX/Y/Z`、`ParamBreath`、`ParamEyeLOpen/ROpen`、`ParamEyeLSmile/RSmile`、`ParamEyeBallX/Y`、`ParamBrowLY/RY/LAngle/RAngle/LForm/RForm`、`ParamMouthOpenY`、`ParamMouthForm`、`ParamCheek`）按角色自身左右命名；扩展参数如下：

| 参数 | 作用 |
| --- | --- |
| `ParamEyeLTilt`、`ParamEyeRTilt` | 上眼睑倾斜（正值压内眼角表现生气，负值压外眼角表现难过） |
| `ParamEyeStar`、`ParamIrisScale` | 兴奋表情的四角星眼高光显隐与虹膜缩放（吃惊缩瞳、兴奋扩瞳） |
| `ParamMouthO`、`ParamMouthPout`、`ParamMouthSkew` | O 形嘴、噘嘴切换与嘴部左右偏斜 |
| `ParamArmLA`、`ParamArmRA` | 上臂绕肩关节摆动（±20°） |
| `ParamForearmL`、`ParamForearmR` | 前臂绕肘关节转动（度），随转角自动换件 |
| `ParamHandL`、`ParamHandPose` | 左手绕腕摆动与挥手 / 指点手型切换 |
| `ParamPoseRead`、`ParamReadOpen`、`ParamReadLift` | 看书姿态切换、笔记与双手连续开合及上下抬放 |
| `ParamBookReach` | 笔记本从裙后滑出至腰侧交接位与收回 |
| `ParamAhoge`、`ParamAhogeMood`、`ParamTuft`、`ParamEarring`、`ParamBowSway`、`ParamSkirt` | 物理驱动的呆毛、侧束发、星形耳坠、领结与裙摆摇动，以及随情绪竖起或下垂的呆毛高度 |

## 重新构建

重建工程与运行包需要运行中的 **Cubism Editor 5.3**、**cubism53-native-mcp**（默认读取 `vendor/cubism53-native-mcp/`，可通过 `CUBISM53_MCP_DIR` 与 `CUBISM53_JDK_HOME` 覆写路径）与 **Node.js**。以下命令均在 `docs/character-design/` 下运行：

```powershell
# 1. 重建载入 PSD（修改 art/<版本>/parts.json 或 gen/ 后运行）
python rig/build_parts.py standard

# 2. 原生构建 Cubism 工程并导出运行包（支持 standard / standard-summer / chibi / chibi-summer）
<mcp-python> -X utf8 rig/rig.py standard

# 3. 构建查看器与 Windows 桌宠；单独构建 OBS 查看器可运行 node pet/build.mjs
node pet/build.mjs --desktop

# 4. 重建通用网页 Live2D 挂件部署包（输出到 dist/web-pet/，依赖 CUBISM_VENDOR 与 Pillow，可用 PYTHON 指定解释器）
node pet/build-widget.mjs

# 5. 重建 Codex 桌宠精灵包（依赖 dist/models/chibi、art/codex-pet、pet/codex-preview 与 Chrome）
python rig/build_codex_pet.py

# 6. 运行冒烟检查
node pet/smoke.mjs dist/models/standard/xiaoqing.model3.json work/smoke-standard
```

冒烟检查优先使用 Chrome 的硬件加速。Codex 桌宠精灵图导出固定使用 SwiftShader，以保持各机器使用相同的渲染后端。

## 已知限制

- 基于正面立绘椭球投影，满行程转头约对应 15°–18° 偏转，更大侧脸角度需另绘侧脸素材。
- Live2D 模型不含走路动画，全部动作为双脚并排正面站姿；Codex 桌宠受客户端协议限制，固定为 `8 × 9` 帧动画（每行 4–8 帧、3–8 FPS）。
- 前臂跨换件角时袖褶轮廓与叠放层级会有一次切换；在 VTube Studio 中看书期间切到其他热键不经过查看器的收书缓冲。
- VTube Studio 中无手部追踪，手臂动作通过热键触发；部分标准参数（`ParamBrowLX/RX`）未绑定关键形。
- 桌宠窗口在人物四周预留了抬手挥动的透明余量，拖拽或停靠到屏幕边缘时允许透明余量探出屏幕外以紧贴边角，贴靠最右缘时向右大幅挥手可能部分超出屏幕边缘。

---

<p align="center"><sub>XiaoQing Character Design &amp; Live2D · Standard &amp; Chibi</sub></p>
