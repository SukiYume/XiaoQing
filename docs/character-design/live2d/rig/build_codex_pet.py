# fmt: off

# 构建 Codex 桌宠精灵包：调用无头 Live2D 渲染正面 6 行，提取 live2d/art-meta/codex-pet/ 的 3 行透明 PNG，合成为 8x9 图集与清单。
#   1. 运行 node live2d/tools/render_codex_rows.mjs 把正面 6 行（idle、waving、failed、waiting、running、review）以 4x 透明 PNG 渲染到临时目录。
#   2. 对正面 6 行做 Lanczos 下采样与轻度锐化。
#   3. 从 live2d/art-meta/codex-pet/ 的无损透明 PNG 条提取 running-right（8 帧）、running-left（8 帧）与 jumping（5 帧），统一身高与脚底基线。
#   4. 按 Codex 8x9（1536x1872，单格 192x208）协议清零全透明像素 RGB，原子写入无损 WebP 与 pet.json，并复制预览页与共享字体。
# 输出：dist/codex-pet/spritesheet.webp、pet.json、index.html 与 fusion-pixel.woff2。
# 运行：python live2d/rig/build_codex_pet.py

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter
from scipy.ndimage import binary_dilation, find_objects, label

ROOT        = Path(__file__).resolve().parents[2]
REPO        = ROOT.parents[1]
ART_DIR     = ROOT / 'live2d' / 'art-meta' / 'codex-pet'
OUT_DIR     = ROOT / 'dist' / 'codex-pet'
PREVIEW_DIR = ROOT / 'live2d' / 'codex-preview'
FONT_FILE   = REPO / 'core' / 'sdk' / 'web_assets' / 'fusion-pixel.woff2'
RENDER_JS   = ROOT / 'live2d' / 'tools' / 'render_codex_rows.mjs'
CHIBI_MOC   = ROOT / 'dist' / 'models' / 'chibi' / 'xiaoqing.model3.json'

COLUMNS        = 8    # Codex 图集列数
ROWS           = 9    # Codex 图集行数
CELL_W         = 192  # 单格宽度（像素）
CELL_H         = 208  # 单格高度（像素）
FOOT_Y         = 202  # 1x 格内站立脚底基线（像素）
RUN_BODY_H     = 174  # 侧跑 1x 目标头顶至脚底身高（去呆毛，与待机一致，像素）
RUN_MAX_BOUNCE = 6    # 侧跑腾空帧头顶相对支撑帧中位高度的最大上浮（像素）
JUMP_H         = 186  # 跳跃落定帧 1x 站立高度，对齐 idle
HAIR_RGB       = np.array([173.0, 149.0, 163.0], dtype=np.float32)  # 与 Live2D 待机行对齐的目标发色 #AD95A3
FRONT_STATES   = ('idle', 'waving', 'failed', 'waiting', 'running', 'review')
ROW_ORDER      = ('idle', 'running-right', 'running-left', 'waving', 'jumping', 'failed', 'waiting', 'running', 'review')

PET_META = {
    'id'              : 'xiaoqing',
    'displayName'     : 'XiaoQing',
    'description'     : 'Chibi astronomy student XiaoQing in her misty-blue cardigan, brown bow, pleated skirt, and gold star earrings.',
    'spritesheetPath' : 'spritesheet.webp',
}


# 轻度锐化 RGB 通道，保持 Alpha 平滑并清零全透明像素的隐藏 RGB 残留
def sharpen_rgba(image, radius=0.75, percent=42):

    r, g, b, a             = image.split()
    rgb                    = Image.merge('RGB', (r, g, b)).filter(ImageFilter.UnsharpMask(radius=radius, percent=percent, threshold=2))
    sr, sg, sb             = rgb.split()
    arr                    = np.asarray(Image.merge('RGBA', (sr, sg, sb, a)), dtype=np.uint8).copy()
    arr[arr[:, :, 3] == 0] = 0

    return Image.fromarray(arr, 'RGBA')


# 将 4x Live2D 渲染帧下采样到单格 192x208
def downsample_live2d(path):

    small = Image.open(path).convert('RGBA').resize((CELL_W, CELL_H), Image.Resampling.LANCZOS)

    return sharpen_rgba(small)


# 从水平透明 PNG 条中按面积提取前 count 个独立人物连通区（从左到右排序），返回 (arr, labels, comps)
def find_strip_components(strip_path, count):

    arr        = np.asarray(Image.open(strip_path).convert('RGBA'), dtype=np.uint8)
    labels, n  = label(arr[:, :, 3] > 12, np.ones((3, 3)))
    if n < count:
        raise ValueError(f'{strip_path} 仅检测到 {n} 个前景连通块，少于预期 {count} 帧')
    counts    = np.bincount(labels.ravel())
    counts[0] = 0
    top_ids   = np.argsort(counts)[-count:]
    boxes     = find_objects(labels)
    comps     = sorted(((boxes[lbl - 1][1].start, int(lbl), boxes[lbl - 1][1], boxes[lbl - 1][0]) for lbl in top_ids), key=lambda item: item[0])

    return arr, labels, comps


# 裁出单个连通人物并清理极弱透明杂点与半透明偏薄边缘
def crop_component(arr, labels, lbl, sl_x, sl_y):

    mask                   = binary_dilation(labels[sl_y, sl_x] == lbl, iterations=2)
    sub                    = arr[sl_y, sl_x].copy()
    sub[~mask]             = 0
    sub[sub[:, :, 3] <= 8] = 0
    alpha                  = np.clip((sub[:, :, 3].astype(np.float32) - 6.0) * (255.0 / 245.0), 0.0, 255.0)
    sub[:, :, 3]           = np.round(alpha).astype(np.uint8)
    sub[sub[:, :, 3] == 0] = 0

    return Image.fromarray(sub, 'RGBA')


# 估算人物头顶行坐标（忽略细长呆毛，取宽度首次达到最大宽 40% 的行）
def head_crown_y(labels, lbl, sl_x, sl_y):

    row_w = (labels[sl_y, sl_x] == lbl).sum(axis=1)

    return sl_y.start + int(np.argmax(row_w >= 0.4 * row_w.max()))


# 估算像素属于淡紫灰头发区域的柔和权重（排除肤色、蓝开衫与金星耳坠）
def hair_weight(rgb):

    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    lum     = 0.299 * r + 0.587 * g + 0.114 * b
    sat     = np.max(rgb, axis=-1) - np.min(rgb, axis=-1)
    rb      = r - b
    bg      = b - g
    w_lum   = np.clip((lum - 85.0) / 28.0, 0.0, 1.0) * np.clip((208.0 - lum) / 22.0, 0.0, 1.0)
    w_sat   = np.clip((sat - 4.0) / 8.0, 0.0, 1.0) * np.clip((62.0 - sat) / 14.0, 0.0, 1.0)
    w_rb    = np.clip((rb + 18.0) / 10.0, 0.0, 1.0) * np.clip((24.0 - rb) / 8.0, 0.0, 1.0)
    w_bg    = np.clip((bg + 4.0) / 6.0, 0.0, 1.0)

    return w_lum * w_sat * w_rb * w_bg


# 在整张动作条上计算发色增益并按柔和权重把头部发色对齐到 Live2D 的 #AD95A3，不改动肤色、蓝开衫与金星耳坠
def match_strip_hair(arr, labels, comps):

    samples = []
    for _, lbl, sl_x, sl_y in comps:
        y_end = sl_y.start + int((sl_y.stop - sl_y.start) * 0.44)
        sub   = arr[sl_y.start:y_end, sl_x]
        rgb   = sub[..., :3].astype(np.float32)
        m     = (labels[sl_y.start:y_end, sl_x] == lbl) & (sub[..., 3] > 200) & (hair_weight(rgb) > 0.65)
        if m.any():
            samples.append(rgb[m])
    if not samples:
        return arr

    gain = np.clip(HAIR_RGB / np.median(np.vstack(samples), axis=0), 0.85, 1.18)
    out  = arr.copy()
    for _, lbl, sl_x, sl_y in comps:
        # 权重从头顶到胸口（42%..56% 身高）平滑衰减，避免触及裙摆与鞋袜
        h            = sl_y.stop - sl_y.start
        y_end        = sl_y.start + int(h * 0.56)
        sub          = out[sl_y.start:y_end, sl_x]
        rgb          = sub[..., :3].astype(np.float32)
        wy           = np.clip((0.56 - (np.arange(y_end - sl_y.start)[:, None] / max(h, 1))) / 0.14, 0.0, 1.0)
        w            = hair_weight(rgb) * wy * ((labels[sl_y.start:y_end, sl_x] == lbl) & (sub[..., 3] > 12))
        shifted      = np.clip(rgb * (1.0 + w[..., None] * (gain - 1.0)), 0.0, 255.0)
        sub[..., :3] = np.round(shifted).astype(np.uint8)

    return out


# 从 4 帧侧跑透明 PNG 条提取 4 格，按去呆毛身高统一比例并限制腾空上浮幅度，使左右跑头顶与视线齐平
def extract_run_strip(strip_path):

    arr, labels, comps = find_strip_components(strip_path, 4)
    arr                = match_strip_hair(arr, labels, comps)
    crowns             = [head_crown_y(labels, lbl, sl_x, sl_y) for _, lbl, sl_x, sl_y in comps]
    max_body_h         = max(sl_y.stop - cy for (_, _, _, sl_y), cy in zip(comps, crowns, strict=True))
    max_h              = max(sl_y.stop - sl_y.start for _, _, _, sl_y in comps)
    max_w              = max(sl_x.stop - sl_x.start for _, _, sl_x, _ in comps)
    scale              = min(RUN_BODY_H / max_body_h, (CELL_W - 14) / max_w, (FOOT_Y - 4) / max_h)
    max_bottom         = max(sl_y.stop for _, _, _, sl_y in comps)
    stance_crowns      = [FOOT_Y - (sl_y.stop - cy) * scale for (_, _, _, sl_y), cy in zip(comps[:3], crowns[:3], strict=True)]
    base_crown         = float(np.median(stance_crowns))

    frames = []
    for (_, lbl, sl_x, sl_y), cy in zip(comps, crowns, strict=True):
        crop         = crop_component(arr, labels, lbl, sl_x, sl_y)
        nw, nh       = max(1, round(crop.width * scale)), max(1, round(crop.height * scale))
        resized      = crop.resize((nw, nh), Image.Resampling.LANCZOS)
        crown_rel    = round((cy - sl_y.start) * scale)
        raw_top      = FOOT_Y - nh - (max_bottom - sl_y.stop) * scale
        target_crown = max(base_crown - RUN_MAX_BOUNCE, raw_top + crown_rel)
        top          = max(4, min(CELL_H - nh - 4, round(target_crown - crown_rel)))
        cell         = Image.new('RGBA', (CELL_W, CELL_H), (0, 0, 0, 0))
        cell.alpha_composite(resized, ((CELL_W - nw) // 2, top))
        frames.append(sharpen_rgba(cell, radius=0.7, percent=40))

    return frames


# 从 5 帧跳跃透明 PNG 条提取 5 格，以第 5 帧站立高度对齐 idle，完整保留屈膝与空中收腿弧线
def extract_jump_strip(strip_path):

    arr, labels, comps = find_strip_components(strip_path, 5)
    arr                = match_strip_hair(arr, labels, comps)
    stand_y0           = comps[-1][3].start
    stand_y1           = comps[-1][3].stop
    scale              = JUMP_H / (stand_y1 - stand_y0)
    stand_top_1x       = FOOT_Y - JUMP_H
    raw_rise_1x        = max(1.0, (stand_y0 - min(c[3].start for c in comps)) * scale)
    rise_scale         = min(1.0, (stand_top_1x - 2) / raw_rise_1x)

    frames = []
    for _, lbl, sl_x, sl_y in comps:
        crop    = crop_component(arr, labels, lbl, sl_x, sl_y)
        nw, nh  = max(1, round(crop.width * scale)), max(1, round(crop.height * scale))
        resized = crop.resize((nw, nh), Image.Resampling.LANCZOS)
        dy_top  = (sl_y.start - stand_y0) * scale
        top     = round(stand_top_1x + dy_top * rise_scale) if dy_top < 0 else round(FOOT_Y - nh)
        top     = max(2, min(CELL_H - nh - 2, top))
        cell    = Image.new('RGBA', (CELL_W, CELL_H), (0, 0, 0, 0))
        cell.alpha_composite(resized, ((CELL_W - nw) // 2, top))
        frames.append(sharpen_rgba(cell, radius=0.7, percent=40))

    return frames


# 将 9 行单格图像合成为 1536x1872 无损透明 WebP 并校验全透明像素无 RGB 残留
def compose_atlas(rows_by_state):

    atlas = Image.new('RGBA', (COLUMNS * CELL_W, ROWS * CELL_H), (0, 0, 0, 0))
    for row_idx, state in enumerate(ROW_ORDER):
        for col_idx, frame in enumerate(rows_by_state[state]):
            atlas.alpha_composite(frame, (col_idx * CELL_W, row_idx * CELL_H))

    arr                    = np.asarray(atlas, dtype=np.uint8).copy()
    arr[arr[:, :, 3] == 0] = 0

    return Image.fromarray(arr, 'RGBA')


if __name__ == '__main__':

    # 1. 入口检查输入模型、预览页资源与 5 张 PNG 源素材是否齐备
    required = [CHIBI_MOC, RENDER_JS, PREVIEW_DIR / 'index.html', FONT_FILE] + [ART_DIR / name for name in ('running-right-1.png', 'running-right-2.png', 'running-left-1.png', 'running-left-2.png', 'jumping.png')]
    missing  = [str(p) for p in required if not p.is_file()]
    if missing:
        raise FileNotFoundError('缺少构建输入：' + '；'.join(missing))

    # 2. 用临时目录渲染正面 6 行 4x Live2D 帧并处理为 192x208 透明帧
    rows_by_state = {}
    with tempfile.TemporaryDirectory(prefix='codex-pet-') as tmp:
        tmp_dir = Path(tmp)
        subprocess.run(['node', str(RENDER_JS), str(tmp_dir)], cwd=str(ROOT), check=True)
        for state in FRONT_STATES:
            rows_by_state[state] = [downsample_live2d(p) for p in sorted((tmp_dir / state).glob('*.png'))]

    # 3. 提取 3 行独立透明 PNG 动作（侧跑右、侧跑左、跳跃）
    rows_by_state['running-right'] = extract_run_strip(ART_DIR / 'running-right-1.png') + extract_run_strip(ART_DIR / 'running-right-2.png')
    rows_by_state['running-left']  = extract_run_strip(ART_DIR / 'running-left-1.png')  + extract_run_strip(ART_DIR / 'running-left-2.png')
    rows_by_state['jumping']       = extract_jump_strip(ART_DIR / 'jumping.png')

    # 4. 合成图集与预览页并原子写入 dist/codex-pet/
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    atlas    = compose_atlas(rows_by_state)
    tmp_webp = OUT_DIR / 'spritesheet.tmp.webp'
    out_webp = OUT_DIR / 'spritesheet.webp'
    atlas.save(tmp_webp, format='WEBP', lossless=True, quality=100, method=6, exact=True)
    tmp_webp.replace(out_webp)

    tmp_json = OUT_DIR / 'pet.tmp.json'
    out_json = OUT_DIR / 'pet.json'
    tmp_json.write_text(json.dumps(PET_META, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    tmp_json.replace(out_json)

    for src, name in ((PREVIEW_DIR / 'index.html', 'index.html'), (FONT_FILE, 'fusion-pixel.woff2')):
        tmp_preview = OUT_DIR / f'{name}.tmp'
        shutil.copyfile(src, tmp_preview)
        tmp_preview.replace(OUT_DIR / name)

    print(f'wrote {out_webp} ({atlas.size[0]}x{atlas.size[1]}), {out_json}, and preview assets')

# fmt: on
