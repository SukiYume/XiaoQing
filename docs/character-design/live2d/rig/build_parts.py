# fmt: off

# 分件素材：把原稿去底、配准到统一画布，直接写出 Cubism 载入 PSD（local/psd/<版本>/xiaoqing.psd）。
#   1. frames 步骤：按 parts.json 的取景框把高清中性稿裁成生图输入稿 gen/frame_<取景>.png，
#      把设定图上的参考格裁成 gen/design_<名>.png，供重新绘制单件时参考。
#   2. 基础版：去绿底 → ECC 配准与分格校色 → 调色摆放 → 左右切分、擦除、垫底、描线、肘部补圆头与程序化合成 → 眼白垫底与截底。
#   3. 换装变体（parts.json 含 base）：继承基础版 PSD 的头、手与书本图层，替换新服装原稿并按需收平短袖、收窄披肩、柔化膝影与合成裸前臂。
# 输出：local/psd/<版本>/xiaoqing.psd；local/work/art-<版本>/review/（基础版输出 eyes.png，变体输出 preview.png 与 arms.png）。
# 运行：python live2d/rig/build_parts.py <版本>           # 生成载入 PSD
#       python live2d/rig/build_parts.py <版本> frames    # 裁出参考取景图（基础版）

import json
import struct
import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image
from scipy.ndimage import binary_fill_holes, map_coordinates

ROOT        = Path(__file__).resolve().parents[2]
SHEETS_RAW  = ROOT / 'local' / 'raw-png' / 'sheets'
SHEETS_WEBP = ROOT / 'character' / 'sheets'

KEY_SOLID     = 0      # 绿色超出量不超过此值的像素完全不透明（人物配色本身的超出量不大于 0）
KEY_CLEAR     = 200    # 绿色超出量达到此值的像素完全透明（GPT 的绿底约为 247）
EDGE_WIDTH    = 4      # 离不透明区不超过此距离（生成图像素）的边缘像素按最近的前景色重求 alpha
AGREE         = 40     # 配准只计入两图颜色相差（0–255）小于此值的像素，排除补画和改动的地方
MIN_PIXELS    = 300    # 计入的像素少于此数时不配准，沿用所依据的图的位置
LARGE_PART    = 20000  # 计入的像素多于此数的大件才配仿射，其余只配平移
COLOR_BINS    = 8      # 校色表每个通道分的格数
MIN_BIN       = 200    # 校色表一格至少要有的计入像素数，少于此数的格不校正
MAX_SKEW      = 0.02   # 仿射的线性部分与单位矩阵逐项相差不超过此值才采用（GPT 改图的缩放漂移约 0.5%）
SPECK         = 24     # 画布上面积小于此值（像素）的孤立碎块删掉
FEATHER       = 6      # 擦除多边形边缘的羽化宽度（高斯 sigma，画布像素）
CUT_FEATHER   = 1      # 切口多边形边缘的羽化宽度（高斯 sigma，画布像素）；切口贴着手腕和袖口描线，只需抗锯齿
OVER_LIGHT    = 190    # 带 over 的衬底盖过亮度（0–255）高于此值的像素，再亮 OVER_RAMP 全盖；指缝的深色描线和粉色折痕更暗，留着
OVER_RAMP     = 20
ELBOW_FEATHER = 0.11   # 上臂切口羽化的宽度（圆头半径的比例：标准版约 10、Q 版约 13 像素）
ELBOW_BLEND   = 0.5    # 前臂原画在切线以上渐隐到圆头里的宽度（圆头半径的比例，件的 elbow 项可另给 blend）；比上臂羽化宽，静止拼合仍几乎是原画
PALETTE_BINS  = 16     # 调色表每个通道分的格数
PALETTE_SIGMA = 20     # 调色表里颜色影响范围（高斯 sigma，0–255）
SHEET_COVER   = 2      # 垫底复核图的放大倍数
COVER_MARGIN  = 6      # 垫底的件在凸包外再扩出的宽度（画布像素），给眼珠转动留余量
COVER_ALPHA   = 10     # 所盖的件 alpha 超过此值（0–255）的像素都要垫全实，包括描线外的淡边
COVER_RIM     = 2      # 垫全实的范围在这些像素外再扩出的宽度（画布像素）


# 取景输入稿：把高清中性稿在取景框（母图像素）内的部分铺在绿底上，缩放到生图尺寸，返回 (高, 宽, 3) uint8
def frame_image(spec, art, framing):

    reference      = Image.open(art / spec['reference']['file']).convert('RGBA')
    k              = spec['reference']['scale']  # 高清中性稿每个母图像素的像素数
    x0, y0, x1, y1 = spec['framings'][framing]['box']

    green = Image.new('RGBA', reference.size, (0, 255, 0, 255))
    green.alpha_composite(reference)

    return np.asarray(green.convert('RGB').resize(spec['framings'][framing]['size'], Image.LANCZOS, box=(x0 * k, y0 * k, x1 * k, y1 * k)))


# 去绿底：rgb 是 (高, 宽, 3) uint8，返回 (高, 宽, 4) float32 的直通 RGBA，取值 0–1；
# 透明和半透明像素的颜色都是最近的不透明像素的颜色，重采样时不会混进绿底或别的颜色。
#   solid : 绿色超出量不超过此值的像素算完全不透明；描线发绿的分离稿（深色描线像素的超出量到三十几）在件上用 key_solid 调高，
#           否则这些描线像素被当成边缘、换成旁边皮肤的颜色或变半透明，描线断成一串浅点、指缝透出后面
def key(rgb, solid=KEY_SOLID):

    color  = rgb.astype(np.float32)
    excess = color[..., 1] - np.maximum(color[..., 0], color[..., 2])
    green  = np.median(color[excess > 150], axis=0)  # 这张图实际的绿底颜色
    alpha  = np.clip((KEY_CLEAR - excess) / (KEY_CLEAR - solid), 0, 1)

    # 靠近不透明区的边缘像素按“绿底 → 最近的不透明像素颜色”这条线上的位置重求 alpha：
    # 绿色超出量只对描线这类中性色准，没有描线的皮肤边缘（腿根、腕口）会被估得偏实
    core         = alpha >= 1
    dist, labels = cv2.distanceTransformWithLabels((~core).astype(np.uint8), cv2.DIST_L2, 3, labelType=cv2.DIST_LABEL_PIXEL)
    nearest      = color[core][labels - 1]  # 每个像素最近的不透明像素的颜色，标签按扫描顺序编号
    toward       = nearest - green
    projected    = ((color - green) * toward).sum(-1) / np.maximum((toward ** 2).sum(-1), 1)
    edge         = ~core & (alpha > 0) & (dist <= EDGE_WIDTH)
    alpha[edge]  = np.clip(projected[edge], 0, 1)

    # 颜色：不透明像素保持原色，其余取最近的不透明像素颜色（生成图边缘的色度比亮度更糊，减去绿底会留下偏黄的边）
    fg = np.where(core[..., None], color, nearest)

    return np.dstack([fg / 255, alpha])


# 把 RGBA 缩放到给定尺寸，缩小用面积平均，放大用 Lanczos，插值的过冲截到 0–1
def resize(rgba, size):

    shrink = size[0] < rgba.shape[1]

    return np.clip(cv2.resize(rgba, size, interpolation=cv2.INTER_AREA if shrink else cv2.INTER_LANCZOS4), 0, 1)


# ECC 比较用的灰度：RGBA 预乘到黑底、转灰度、轻微模糊，返回 float32
def ecc_gray(rgba):

    return cv2.GaussianBlur(cv2.cvtColor(np.ascontiguousarray(rgba[..., :3] * rgba[..., 3:]), cv2.COLOR_RGB2GRAY), (0, 0), 1.5)


# 一次 ECC：从 warp 出发，求 moving 对 fixed 的 2×3 变换（fixed 坐标 → moving 坐标）
def ecc(fixed, moving, warp, motion, mask):

    criteria = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 200, 1e-6)

    return cv2.findTransformECC(fixed, moving, warp.copy(), motion, criteria, mask, 5)[1]


# 校色：按校色表改 RGBA 的颜色，表在 RGB 空间里三线性插值
#   rgba   : (高, 宽, 4) 直通 RGBA，取值 0–1
#   table  : (n, n, n, 3)，每格中心颜色要加上的 RGB 差（0–1）
#   return : 校色后的 RGBA
def recolor(rgba, table):

    coords = rgba[..., :3].reshape(-1, 3).T * len(table) - 0.5  # 颜色在表格里的坐标，格中心在整数处
    shift  = np.stack([map_coordinates(table[..., c], coords, order=1, mode='nearest') for c in range(3)], -1)

    return np.dstack([np.clip(rgba[..., :3] + shift.reshape(rgba.shape[:2] + (3,)), 0, 1), rgba[..., 3]])


# 调色表：parts.json 的 palette_shift（全体件共用，或写在单件上只调这一件）列出 [原色, 目标色]（0–255），每格按与各原色的距离加权（高斯，PALETTE_SIGMA），
# 权重和超过 1 时取加权平均，相近的两组不叠加；离所有原色都远的颜色几乎不变，返回 recolor 用的表
def palette_table(pairs):

    grid    = (np.indices((PALETTE_BINS,) * 3).reshape(3, -1).T + 0.5) / PALETTE_BINS * 255  # 每格中心颜色 (格数, 3)
    weights = np.stack([np.exp(-((grid - source) ** 2).sum(-1) / (2 * PALETTE_SIGMA ** 2)) for source, _ in pairs], -1)
    shifts  = np.array([np.subtract(target, source) for source, target in pairs], float) / 255
    table   = weights @ shifts / np.maximum(weights.sum(-1), 1)[:, None]

    return table.reshape((PALETTE_BINS,) * 3 + (3,))


# 摆放：parts.json 的 placement 把件从画出来的位置挪到人设比例的位置（画布像素）：以 about 为中心依次缩放 scale、
# 在屏幕上逆时针转 rotate 度、平移 shift；给了 ramp 时转角随离 about 的距离从 ramp[0] 处的 0 平滑变到 ramp[1] 处的全角，
# 静止手臂这样从肩头往下弯过去，肩盖和接缝保持画出来的样子。place 为 None 时不动。
#   return : (2, 高, 宽) float32，画布上每个像素在画出来时的画布坐标
def drawn_points(place, canvas):

    ys, xs = np.mgrid[:canvas[1], :canvas[0]].astype(np.float32)
    if place is None:
        return np.stack([xs, ys])

    # 摆放后相对 about 的位置
    cx, cy = place['about']
    dx, dy = place.get('shift', [0, 0])
    xs, ys = xs - cx - dx, ys - cy - dy

    # 每个像素的转角：没有 ramp 时处处是全角
    weight = 1.0
    if 'ramp' in place:
        near, far = place['ramp']
        ramp      = np.clip((np.hypot(xs, ys) - near) / (far - near), 0, 1)
        weight    = ramp * ramp * (3 - 2 * ramp)
    angle    = np.radians(place.get('rotate', 0)) * weight
    cos, sin = np.cos(angle), np.sin(angle)

    # 逆着摆放走回去：先反转（y 朝下的画布上逆时针为正），再反缩放
    sx, sy = place.get('scale', [1, 1])

    return np.stack([cx + (cos * xs - sin * ys) / sx, cy + (sin * xs + cos * ys) / sy]).astype(np.float32)


# 配准一张生成图到它所依据的图
#   moving : 生成图的 RGBA
#   fixed  : 所依据的图的 RGBA
#   return : 3×3 矩阵，把 fixed 的像素坐标映射到 moving 的像素坐标；
#            校色表，见 recolor
def register(moving, fixed):

    # 生成图先缩放到所依据的图的尺寸，两图颜色一致的不透明像素才计入
    h, w   = fixed.shape[:2]
    scale  = np.diag([moving.shape[1] / w, moving.shape[0] / h, 1])
    moving = resize(moving, (w, h))
    agree  = (moving[..., 3] > 0.95) & (fixed[..., 3] > 0.95) & (np.abs(moving[..., :3] - fixed[..., :3]).max(-1) < AGREE / 255)
    table  = np.zeros((COLOR_BINS,) * 3 + (3,))
    if agree.sum() < MIN_PIXELS:
        return scale, table

    # 校色表：GPT 分离稿的偏色随颜色而不同（衣料、头发、领结的红通道高 5–12/255，皮肤几乎不变），
    # 所以按颜色分格，取格内计入像素“依据图 − 生成图”的平均差；样本少于 MIN_BIN 的格不校正
    cell  = np.minimum((moving[agree, :3] * COLOR_BINS).astype(int), COLOR_BINS - 1)  # 每个计入像素所在的格 (N, 3)
    flat  = np.ravel_multi_index(cell.T, (COLOR_BINS,) * 3)
    count = np.bincount(flat, minlength=COLOR_BINS ** 3)
    diff  = fixed[agree, :3] - moving[agree, :3]
    mean  = np.stack([np.bincount(flat, diff[:, c], COLOR_BINS ** 3) for c in range(3)], -1) / np.maximum(count, 1)[:, None]
    table = np.where((count >= MIN_BIN)[:, None], mean, 0).reshape(table.shape)

    # 先配平移，像素够多时再从平移出发配仿射；ECC 不收敛（腮红这类小而淡的件）或仿射的线性部分偏离单位矩阵
    # 超过 MAX_SKEW（领结曾配成压扁一半）时停在上一步，GPT 改图的取景偏差本来就在一个像素左右
    fixed, moving, mask = ecc_gray(fixed), ecc_gray(moving), agree.astype(np.uint8)
    motions             = [cv2.MOTION_TRANSLATION, cv2.MOTION_AFFINE] if agree.sum() > LARGE_PART else [cv2.MOTION_TRANSLATION]
    warp                = np.eye(2, 3, dtype=np.float32)
    for motion in motions:
        try:
            fitted = ecc(fixed, moving, warp, motion, mask)
        except cv2.error:
            break
        if np.abs(fitted[:, :2] - np.eye(2)).max() > MAX_SKEW:
            break
        warp = fitted

    return scale @ np.vstack([warp, [0, 0, 1]]), table


# 把一张图重采样到画布，返回画布大小的直通 RGBA
#   matrix : “画布像素 → 图像素”的 3×3 矩阵（画出来时的位置）
#   points : 画布上每个像素在画出来时的画布坐标，见 drawn_points
def to_canvas(rgba, matrix, points):

    # 比画布精细的图先按面积平均缩到画布分辨率附近，避免重采样时混叠
    density = np.sqrt(abs(np.linalg.det(matrix[:2, :2])))  # 每个画布像素对应的图像素数
    if density > 1:
        size   = (round(rgba.shape[1] / density), round(rgba.shape[0] / density))
        matrix = np.diag([size[0] / rgba.shape[1], size[1] / rgba.shape[0], 1]) @ matrix
        rgba   = resize(rgba, size)

    map_x  = (matrix[0, 0] * points[0] + matrix[0, 1] * points[1] + matrix[0, 2]).astype(np.float32)
    map_y  = (matrix[1, 0] * points[0] + matrix[1, 1] * points[1] + matrix[1, 2]).astype(np.float32)
    warped = cv2.remap(rgba.astype(np.float32), map_x, map_y, cv2.INTER_LANCZOS4, borderMode=cv2.BORDER_CONSTANT, borderValue=0)

    return np.clip(warped, 0, 1)


# 多边形在画布上的覆盖：polygon 是画出来时的画布坐标顶点 [[x, y], ...]，跟着件一起摆放（points 见 drawn_points），
# 边缘按 sigma（画布像素）高斯羽化，返回 (高, 宽) float32，多边形里为 1
def polygon_weight(polygon, points, sigma):

    weight = np.zeros(points.shape[1:], np.float32)
    cv2.fillPoly(weight, [np.array(polygon, np.int32)], 1)

    return cv2.remap(cv2.GaussianBlur(weight, (0, 0), sigma), points[0], points[1], cv2.INTER_LINEAR)


# 擦掉一个多边形，边缘按 sigma（画布像素）羽化，只改 alpha
def erase(rgba, polygon, points, sigma):

    rgba[..., 3] *= 1 - polygon_weight(polygon, points, sigma)

    return rgba


# 衬底：多边形里在件的下面垫一层平涂的 color（0–255 RGB），件盖在它上面，边缘按 CUT_FEATHER 抗锯齿。
# 抬起的手的腕桩两侧垫上袖口内衬色：袖口开口贴着手腕描线的外沿挖，手绕腕转动时开口边上露出的是内衬，不是身后。
# over 时底色先盖过多边形里的浅色像素（亮度过 OVER_LIGHT 起渐盖），压书的手指缝里只留描线，不剩浅色书页边
def backing(rgba, polygon, color, points, over):

    inside = polygon_weight(polygon, points, CUT_FEATHER)
    color  = np.array(color, np.float32) / 255
    if over:
        light          = np.clip((rgba[..., :3].mean(-1) * 255 - OVER_LIGHT) / OVER_RAMP, 0, 1) * inside
        rgba[..., :3] += (color - rgba[..., :3]) * light[..., None]

    weight = inside * (1 - rgba[..., 3])   # 衬底露出来的份额
    alpha  = rgba[..., 3] + weight

    rgba[..., :3] = (rgba[..., :3] * rgba[..., 3:] + color * weight[..., None]) / np.maximum(alpha, 1e-6)[..., None]
    rgba[..., 3]  = alpha

    return rgba


# 肘部分件：rgba 是画布上的件 (高, 宽, 4) float；joint 是 parts.json 的 elbows 一项：point 肘点 P、normal 静止前臂切线的单位法向
# （指向前臂）、radius 圆头半径 r（P 处袖子的半宽）、可选 flare（上臂袖子往上收窄的斜率：离切线每往上 1 像素、每侧半宽少多少；
# 圆头在切线以上不超出这个锥，静止时不从上臂袖子两侧冒出来；缺省 0，即整圆）；keep 'upper' 留切线以上（上臂），'lower' 留切线以下（前臂）；
# turn 是这张前臂画稿的朝向比静止前臂多转的角度（度，朝画面右为正，即屏幕上逆时针），切线跟着转；blend 是原画渐隐进圆头的宽度
# （圆头半径的比例，缺省 ELBOW_BLEND；画稿自带圆肘端、肘端描线横过切线的件取小值，让那段描线落在圆头里不留直线）
#   1. 上臂：原画不动，切线以上最后 ELBOW_FEATHER·r 像素羽化，切口不描边，压在前臂上
#   2. 前臂：袖子两侧轮廓沿切线方向挪，与圆头在切线处相切：先把切线处的两侧挪到正好 ±r（离切线越远挪得越少，到 r 处不挪；
#      画稿肘端比圆头宽就收、窄就放），再把仍凹进圆头的地方推到圆上，从切线以上 blend·r 处到切线以下 r 处都这样挪；
#      静止前臂切线处本来就是 ±r，只推 1–3 像素
#   3. 前臂：切线以上补半个圆头，填袖子的底色，外圈描边（颜色、粗细取袖子两侧的描线）；原画在切线以上 blend·r 内
#      渐隐到圆头里（画稿肘端的褶和描线淡出、不留直边），静止时从上臂羽化里透出来的几乎是原画
def elbow(rgba, joint, keep, turn, blend):

    P, r   = np.array(joint['point'], float), joint['radius']
    flare  = joint.get('flare', 0)
    angle  = np.arctan2(*joint['normal']) + np.radians(turn)
    n      = np.array([np.sin(angle), np.cos(angle)])  # 切线法向，指向前臂
    t      = np.array([n[1], -n[0]])                   # 沿切线
    ys, xs = np.mgrid[:rgba.shape[0], :rgba.shape[1]].astype(np.float32)
    s, u   = (xs - P[0]) * n[0] + (ys - P[1]) * n[1], (xs - P[0]) * t[0] + (ys - P[1]) * t[1]

    # 1. 上臂
    if keep == 'upper':
        rgba[..., 3] *= np.clip(-s / (ELBOW_FEATHER * r), 0, 1)
        return rgba

    # 离切线 ks 处（切线以上 blend 到切线以下 r）沿切线方向取样（us 从 -2r 到 2r）：袖子两侧轮廓 lo、hi 是过 u=0 的不透明段两端，
    # 缺段的行按 ±r；lum 留着量描线粗细
    blend  = blend * r
    ks, us = np.arange(-np.ceil(blend), r + 1), np.arange(-2 * r, 2 * r + 1)
    line   = P[:, None, None] + ks[None, :, None] * n[:, None, None] + us[None, None, :] * t[:, None, None]
    solid  = map_coordinates(rgba[..., 3], [line[1], line[0]], order=1) > 0.5
    lum    = map_coordinates(rgba[..., :3].mean(-1), [line[1], line[0]], order=1)
    lo, hi = np.full(len(ks), -float(r)), np.full(len(ks), float(r))
    for i, row in enumerate(solid):
        a = b = int(2 * r)
        if not row[a]:
            continue
        while a > 0 and row[a - 1]:
            a -= 1
        while b < len(row) - 1 and row[b + 1]:
            b += 1
        lo[i], hi[i] = us[a], us[b]
    lo, hi = (np.convolve(np.pad(v, 2, mode='edge'), np.ones(5) / 5, 'valid') for v in (lo, hi))

    # 2. 轮廓：切线处的差 (±r 减切线处轮廓) 按 1 - s / r 挪过去，圆头在 s 处的半宽 chord（圆的半弦，切线以上再按 flare 收），
    #    目标轮廓 lo2 = min(挪后, -chord)、hi2 = max(挪后, chord)；输出点 (s, u) 取原图沿切线 lo + (u - lo2)(hi - lo) / (hi2 - lo2) 处；
    #    取样范围以外原样
    shift        = np.clip(1 - ks / r, 0, 1)
    chord        = np.minimum(np.sqrt(np.maximum(r ** 2 - ks ** 2, 0)), r + flare * np.minimum(ks, 0))
    lo2, hi2     = np.minimum(lo - (r + lo[ks == 0]) * shift, -chord), np.maximum(hi + (r - hi[ks == 0]) * shift, chord)
    lo_s, hi_s   = np.interp(s, ks, lo), np.interp(s, ks, hi)
    lo2_s, hi2_s = np.interp(s, ks, lo2), np.interp(s, ks, hi2)
    src_u        = np.where((s >= ks[0]) & (s <= r), lo_s + (u - lo2_s) * (hi_s - lo_s) / (hi2_s - lo2_s), u)
    rgba         = cv2.remap(rgba, (P[0] + s * n[0] + src_u * t[0]).astype(np.float32), (P[1] + s * n[1] + src_u * t[1]).astype(np.float32),
                         cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0)

    # 3. 圆头：袖子底色取切线以下 r 内不透明像素亮度 40–90 百分位的中位色，描线色取最暗 1.5% 的中位色（描线只占袖子两侧一窄条，取多了会混进深色的褶）；描线粗细：切线以下 r 内
    #    每行两侧从轮廓往里数，比“往里 30 像素内最暗处”和“再往里 30 像素的中位亮度”的中间值暗的像素数，取中位数
    near   = (s >= 0) & (s <= r) & (np.abs(u) < r) & (rgba[..., 3] > 0.95)
    pixels = rgba[near][:, :3]
    bright = pixels.mean(-1)
    fill   = np.median(pixels[(bright >= np.percentile(bright, 40)) & (bright <= np.percentile(bright, 90))], 0)
    ink    = np.median(pixels[bright <= np.percentile(bright, 1.5)], 0)
    runs   = []
    for i in np.nonzero((ks >= 0) & (ks < r))[0]:
        for edge, step in ((int(round(lo[i] + 2 * r)), 1), (int(round(hi[i] + 2 * r)), -1)):
            band = lum[i, edge::step]
            runs.append(np.argmax(band[:30] >= (band[:30].min() + np.median(band[30:60])) / 2))
    width  = max(1, float(np.median(runs)))
    #    画稿在切线以上只留圆头里的部分，离切线 blend 内线性淡出，再往上是平涂的圆头，原画压在圆头上；
    #    edge 是到圆头边的距离（圆外为正）：圆和 flare 锥两者里更靠外的那个
    edge          = np.maximum(np.hypot(xs - P[0], ys - P[1]) - r, np.abs(u) - r - flare * np.minimum(s, 0))
    disc          = np.clip(0.5 - edge, 0, 1)
    cap           = disc * np.clip(1 - s, 0, 1)                   # 切线以上的半个圆头，与切线以下重叠一个像素，边缘抗锯齿
    ring          = np.clip(edge + width + 0.5, 0, 1)[..., None]  # 外圈描边
    a             = rgba[..., 3] * np.where(s >= 0, 1, disc * np.clip(1 + s / blend, 0, 1))
    alpha         = a + cap * (1 - a)
    rgba[..., :3] = (rgba[..., :3] * a[..., None] + (fill * (1 - ring) + ink * ring) * (cap * (1 - a))[..., None]) / np.maximum(alpha, 1e-6)[..., None]
    rgba[..., 3]  = alpha

    return rgba


# 描外轮廓：rgba 是画布上的件 (高, 宽, 4) float。分离稿在贴着别的东西的地方（压在书上的拳底）常把轮廓画成浅色的边，
# 这里沿整件剪影往里描一圈描线：描线色取最暗 5% 的中位色，粗细取剪影上已有深色描线的那段（深色描线带的面积 ÷ 深色边界的长度），
# 剪影外的半透明边也染成描线色；本来比描线色暗的像素不变。剪影里四周全实的半透明小坑（描线内沿被去底抠出、透出身后的浅色点）
# 补成全实，通到剪影外的缝（指缝）不动
def outline(rgba):

    solid         = rgba[..., 3] > 0.5
    inside        = cv2.distanceTransform(solid.astype(np.uint8), cv2.DIST_L2, 3)       # 到剪影外最近处的距离
    lum           = rgba[..., :3].mean(-1)
    ink           = np.median(rgba[solid & (lum <= np.percentile(lum[solid], 5))][:, :3], 0)
    dark          = solid & (lum < (np.median(lum[solid]) + ink.mean()) / 2)
    width         = max(1.5, (dark & (inside <= 8)).sum() / max((dark & (inside <= 1)).sum(), 1))
    weight        = np.where(solid, np.clip(width + 0.5 - inside, 0, 1), rgba[..., 3] > 0) * (lum > ink.mean())
    rgba[..., :3] = rgba[..., :3] * (1 - weight[..., None]) + ink * weight[..., None]
    full          = rgba[..., 3] > 0.95
    rgba[binary_fill_holes(full) & ~full, 3] = 1

    return rgba


# 删掉孤立碎块：alpha 连通块面积小于 SPECK 的清零（重采样振铃在边缘外留下的淡碎块，alpha 约 5% 以下）
def drop_specks(rgba):

    _, labels, stats, _ = cv2.connectedComponentsWithStats((rgba[..., 3] > 0.02).astype(np.uint8), connectivity=8)
    small               = np.flatnonzero(stats[:, cv2.CC_STAT_AREA] < SPECK)

    rgba[np.isin(labels, small[small > 0]), 3] = 0  # 标签 0 是背景

    return rgba


# 成对的件只留画面一侧：在 alpha 横向范围的中间一半里找列和最小的竖线，side 为 'l' 留左边，'r' 留右边
def keep_side(rgba, side):

    columns = rgba[..., 3].sum(axis=0)
    x0, x1  = np.flatnonzero(columns)[[0, -1]]
    quarter = (x1 - x0) // 4
    cut     = x0 + quarter + int(np.argmin(columns[x0 + quarter:x1 - quarter]))
    if columns[cut] > 0:
        print(f'  {side}: 两半在 x={cut} 处相连，从这里切开')

    rgba = rgba.copy()
    if side == 'l':
        rgba[:, cut:, 3] = 0
    else:
        rgba[:, :cut, 3] = 0

    return rgba


# 合成柔和底腮红：以同侧腮红斜线中心与眼白下缘定位，生成顺颧骨微扬的宽扁高斯蜜桃粉柔晕，平滑裁在脸部轮廓内，
# 与原有斜线腮红严密对齐、无硬边圆点感，返回画布大小的 uint8 RGBA
def synth_blush_soft(face, eye_white, strokes, side):

    sy, sx = np.nonzero(strokes[..., 3] > 30)
    ey, ex = np.nonzero(eye_white[..., 3] > 128)
    ew     = float(ex.max() - ex.min())
    cx     = 0.55 * float(sx.mean()) + 0.45 * float(ex.mean())
    cy     = 0.72 * float(sy.mean()) + 0.28 * (float(ey.max()) + 0.14 * ew)
    rx, ry = 0.62 * ew, 0.34 * ew

    pad_x, pad_y = int(np.ceil(rx * 2.6)), int(np.ceil(ry * 2.6))
    bx0, bx1     = max(0, int(cx - pad_x)), min(face.shape[1], int(cx + pad_x))
    by0, by1     = max(0, int(cy - pad_y)), min(face.shape[0], int(cy + pad_y))
    gy, gx       = np.mgrid[by0:by1, bx0:bx1].astype(np.float32)
    ang          = np.radians(-7.0 if side == 'l' else 7.0)
    dx, dy       = gx - cx, gy - cy
    u            = (dx * np.cos(ang) - dy * np.sin(ang)) / rx
    v            = (dx * np.sin(ang) + dy * np.cos(ang)) / ry
    glow         = np.exp(-0.5 * (u * u + v * v) * 2.2)

    erode                     = max(3, round(ew * 0.04))
    mask                      = cv2.erode((face[by0:by1, bx0:bx1, 3] > 200).astype(np.uint8), np.ones((2 * erode + 1,) * 2, np.uint8))
    mask                      = cv2.GaussianBlur(mask.astype(np.float32), (0, 0), max(2.0, ew * 0.03))
    out                       = np.zeros_like(face)
    out[by0:by1, bx0:bx1, :3] = np.array([245, 148, 142], np.uint8)
    out[by0:by1, bx0:bx1, 3]  = (np.clip(glow * mask, 0.0, 1.0) * 255.0).round().astype(np.uint8)

    return out


# 合成星星眼高光：按同侧虹膜的实心范围在 4× 超采样局部图上绘制清透冰白柔光、浅暖白星晕与四角星高光（主星 + 外侧小星），返回画布大小的 uint8 RGBA
def synth_eye_star(iris, side):

    solid          = iris[..., 3] > 180
    ys, xs         = np.nonzero(solid)
    x0, x1, y0, y1 = int(xs.min()), int(xs.max()) + 1, int(ys.min()), int(ys.max()) + 1
    w, h           = x1 - x0, y1 - y0
    r              = min(w, h)
    ss             = 4
    gy, gx         = np.mgrid[:h * ss, :w * ss].astype(np.float32) / ss
    cx, cy         = w * 0.5, h * 0.56

    # 清澈冰白柔光 + 紧致浅暖白星晕，再叠锐利纯白四角主星与两颗利落小星（避免大面积黄光叠青瞳发绿发浑）
    dx, dy = gx - cx, gy - cy
    glow_a = 0.24 * np.exp(-((dx / (0.26 * r)) ** 2 + ((gy - h * 0.68) / (0.20 * r)) ** 2) * 1.9)
    halo_a = 0.42 * np.exp(-((dx / (0.19 * r)) ** 2 + (dy / (0.23 * r)) ** 2) * 2.2)
    d_main = (np.abs(dx) / (0.22 * r)) ** 0.46 + (np.abs(dy) / (0.28 * r)) ** 0.46
    main_a = np.clip((1.0 - d_main) * 7.0, 0.0, 1.0)
    sx     = cx + (-0.22 if side == 'l' else 0.22) * r
    sy     = h * 0.72
    d_mini = (np.abs(gx - sx) / (0.085 * r)) ** 0.48 + (np.abs(gy - sy) / (0.105 * r)) ** 0.48
    mini_a = 0.92 * np.clip((1.0 - d_mini) * 6.0, 0.0, 1.0)

    # 逐层预乘合成（底→顶：清透冰白光、浅暖白星晕、副星、雪白主星）
    rgb = np.zeros((h * ss, w * ss, 3), np.float32)
    a   = np.zeros((h * ss, w * ss), np.float32)
    for col, la in (([228, 246, 255], glow_a), ([255, 244, 200], halo_a), ([255, 250, 224], mini_a), ([255, 255, 252], main_a)):
        rgb = np.array(col, np.float32) * la[..., None] + rgb * (1.0 - la[..., None])
        a   = la + a * (1.0 - la)

    # 降采样回画布分辨率，并裁在轻微内缩后的虹膜实心区内，避免溢出深色虹膜外描边
    rgb                   = cv2.resize(rgb, (w, h), interpolation=cv2.INTER_AREA)
    a                     = cv2.resize(a, (w, h), interpolation=cv2.INTER_AREA)
    erode                 = max(2, round(r * 0.06))
    mask                  = cv2.erode(solid[y0:y1, x0:x1].astype(np.uint8), np.ones((2 * erode + 1,) * 2, np.uint8))
    mask                  = cv2.GaussianBlur(mask.astype(np.float32), (0, 0), 1.0)
    a_out                 = np.clip(a * mask, 0.0, 1.0)
    fg                    = np.clip(rgb / np.maximum(a, 1e-4)[..., None], 0.0, 255.0)
    out                   = np.zeros_like(iris)
    out[y0:y1, x0:x1, :3] = fg.round().astype(np.uint8)
    out[y0:y1, x0:x1, 3]  = (a_out * 255.0).round().astype(np.uint8)

    return out


# 合成弯月笑眼 ⌒：按同侧眼白范围与上睫毛描线色、中段粗细在 4× 超采样局部图上绘制上拱闭眼弧，返回画布大小的 uint8 RGBA
def synth_eye_smile(white, lash, side):

    w_ys, w_xs     = np.nonzero(white[..., 3] > 128)
    x0, x1, y0, y1 = int(w_xs.min()), int(w_xs.max()) + 1, int(w_ys.min()), int(w_ys.max()) + 1
    ew, eh         = x1 - x0, y1 - y0

    # 从上睫毛取描线颜色（最暗 20% 实心像素的中位色）和中段粗细
    l_solid = lash[..., 3] > 128
    l_cols  = np.flatnonzero(l_solid.any(axis=0))
    l_rows  = l_solid[:, l_cols]
    heights = len(l_rows) - l_rows[::-1].argmax(axis=0) - l_rows.argmax(axis=0)
    band    = float(np.median(heights[len(heights) // 4: 3 * len(heights) // 4]))
    l_pix   = lash[lash[..., 3] > 200][:, :3].astype(np.float32)
    l_lum   = l_pix.mean(-1)
    ink     = np.median(l_pix[l_lum <= np.percentile(l_lum, 20)], axis=0)

    # 笑眼弧横向略宽于眼白（外眼角稍展），中段高拱、两端自然收尖
    left   = x0 - (0.14 if side == 'l' else 0.08) * ew
    right  = x1 + (0.08 if side == 'l' else 0.14) * ew
    mid_x  = (left + right) * 0.5
    half_w = (right - left) * 0.5
    base_y = y0 + 0.62 * eh
    arch   = 0.28 * eh
    pad    = int(np.ceil(band * 2.5))
    bx0    = max(0, int(np.floor(left)) - pad)
    bx1    = min(white.shape[1], int(np.ceil(right)) + pad)
    by0    = max(0, int(np.floor(base_y - arch)) - pad)
    by1    = min(white.shape[0], int(np.ceil(base_y)) + pad)

    ss     = 4
    bw, bh = bx1 - bx0, by1 - by0
    gy, gx = np.mgrid[:bh * ss, :bw * ss].astype(np.float32) / ss
    gx, gy = gx + bx0, gy + by0
    u      = (gx - mid_x) / half_w
    uc     = np.clip(u, -1.0, 1.0)
    cos_u  = np.maximum(np.cos(0.5 * np.pi * uc), 0.0)
    cy     = base_y - arch * (cos_u ** 1.25)
    # 沿曲线法向估距（除以 sqrt(1 + (dy/dx)^2)），避免两侧斜率较大处线条偏细
    slope = (arch * 1.25 * (0.5 * np.pi) / half_w) * (cos_u ** 0.25) * np.sin(0.5 * np.pi * uc)
    dist  = np.where(np.abs(u) <= 1.0, np.abs(gy - cy) / np.hypot(1.0, slope),
                      np.minimum(np.hypot(gx - left, gy - base_y), np.hypot(gx - right, gy - base_y)))
    thick = (0.14 + 0.44 * (cos_u ** 0.75)) * band
    alpha = np.clip(thick - dist + 0.5 / ss, 0.0, 1.0)
    alpha = cv2.resize(alpha, (bw, bh), interpolation=cv2.INTER_AREA)

    out                       = np.zeros_like(white)
    out[by0:by1, bx0:bx1, :3] = ink.round().astype(np.uint8)
    out[by0:by1, bx0:bx1, 3]  = (np.clip(alpha, 0.0, 1.0) * 255.0).round().astype(np.uint8)

    return out


# 垫底：件（眼白）在它和所盖的件（虹膜）合起来的凸包、再外扩 COVER_MARGIN 的范围里，往所盖的件和 under 所列的件（睫毛）下面长；
# 所盖的件 alpha 超过 COVER_ALPHA 的地方（连淡边）再外扩 COVER_RIM 都长成全实，绑定里所盖的件按它裁切时淡边不被裁掉。
# 补出来的像素取静止时这里本来露出的颜色（原来的眼白叠在 below 上），静止画面不变；只有虹膜实心处底下取它不透明像素的中位色，
# 眼珠往上、往两边转时露出眼白
#   rgba    : 件的 uint8 RGBA；covered：所盖的件的 uint8 RGBA 列表；under：可以往下长的其余件的 uint8 RGBA 列表
#   below   : 静止时它下面各件叠出来的 uint8 RGB
#   return  : 补过的 uint8 RGBA
def cover(rgba, covered, under, below):

    rims  = [cv2.dilate((other[..., 3] > COVER_ALPHA).astype(np.uint8) * 255, np.ones((2 * COVER_RIM + 1,) * 2, np.uint8)) for other in covered]
    shape = np.logical_or.reduce([rgba[..., 3] > 127] + [rim > 0 for rim in rims])
    hull  = np.zeros(shape.shape, np.uint8)
    cv2.fillConvexPoly(hull, cv2.convexHull(np.argwhere(shape)[:, ::-1].astype(np.int32)), 255)
    hull = cv2.dilate(hull, np.ones((2 * COVER_MARGIN + 1,) * 2, np.uint8))
    hide = np.maximum.reduce(rims + [other[..., 3] for other in under])

    # 新 alpha 和补出来的像素；静止时露出的颜色 = 原色 × 原 alpha + below × 补上的 alpha，再除以新 alpha
    old   = rgba[..., 3:].astype(float)
    alpha = np.maximum(old, np.minimum(hull, hide)[..., None].astype(float))
    seen  = (rgba[..., :3] * old + below * (alpha - old)) / np.maximum(alpha, 1)
    body  = np.logical_or.reduce([other[..., 3] > 250 for other in covered])
    white = np.median(rgba[rgba[..., 3] > 250][:, :3], axis=0)
    grow  = alpha[..., 0] > old[..., 0]
    out   = rgba.copy()

    out[grow, :3] = np.where(body[grow, None], white, seen[grow]).round()
    out[..., 3]   = alpha[..., 0]

    return out


# 垫底复核图：每个带 cover 的件一行，放大 SHEET_COVER 倍，左边只叠到所盖的件为止（不带睫毛这些盖在上面的件），右边是完整的默认显示
#   built  : 各件的 uint8 RGBA
#   return : PIL RGB
def cover_sheet(spec, built):

    order = [part['name'] for part in spec['parts'] if not part.get('hidden')]
    rows  = []
    for part in (part for part in spec['parts'] if 'cover' in part):
        names  = [part['name']] + part['cover']
        ys, xs = np.nonzero(np.logical_or.reduce([built[name][..., 3] > 127 for name in names]))
        box    = (xs.min() - 40, ys.min() - 40, xs.max() + 40, ys.max() + 40)
        last   = max(order.index(name) for name in part['cover'])
        tiles  = []
        for shown in (order[:last + 1], order):
            comp = Image.new('RGBA', tuple(spec['canvas']), (236, 232, 226, 255))
            for name in shown:
                comp.alpha_composite(Image.fromarray(built[name]))
            tile = comp.crop(box).convert('RGB')
            tiles.append(tile.resize((tile.width * SHEET_COVER, tile.height * SHEET_COVER), Image.LANCZOS))
        rows.append(tiles)
    width = max(sum(tile.width for tile in row) + 10 for row in rows)
    out   = Image.new('RGB', (width, sum(row[0].height + 10 for row in rows)), (128, 128, 128))
    y     = 0
    for row in rows:
        out.paste(row[0], (0, y))
        out.paste(row[1], (row[0].width + 10, y))
        y += row[0].height + 10

    return out


# 读取 write_psd 写出的无压缩 8 位 RGBA PSD，返回 {图层名: 画布大小的 uint8 RGBA}
def read_psd(path):

    data   = Path(path).read_bytes()
    h, w   = struct.unpack('>II', data[14:22])
    pos    = 26
    pos   += 4 + struct.unpack('>I', data[pos:pos + 4])[0]
    pos   += 4 + struct.unpack('>I', data[pos:pos + 4])[0]
    pos   += 8
    count  = abs(struct.unpack('>h', data[pos:pos + 2])[0])
    pos   += 2
    recs   = []
    for _ in range(count):
        t, left, b, r, nch = struct.unpack('>iiiiH', data[pos:pos + 18])
        pos               += 18
        ch_info            = [struct.unpack('>hI', data[pos + i * 6:pos + (i + 1) * 6]) for i in range(nch)]
        pos               += nch * 6 + 12
        ex_len             = struct.unpack('>I', data[pos:pos + 4])[0]
        ex                 = data[pos + 4:pos + 4 + ex_len]
        pos               += 4 + ex_len
        recs.append((ex[9:9 + ex[8]].decode('ascii'), (t, left, b, r), ch_info))
    layers = {}
    for name, (t, left, b, r), ch_info in recs:
        lh, lw = b - t, r - left
        chs    = {}
        for cid, clen in ch_info:
            chs[cid] = np.frombuffer(data[pos + 2:pos + clen], np.uint8).reshape(lh, lw)
            pos     += clen
        rgba              = np.zeros((h, w, 4), np.uint8)
        rgba[t:b, left:r] = np.dstack([chs[0], chs[1], chs[2], chs[-1]])
        layers[name]      = rgba

    return layers


# 收平短袖外鼓：沿袖段逐行把蓬蓬袖外侧鼓包收整为贴臂自然短袖，裸臂与手部保持原宽不变
def slim_sleeve(rgba, side):

    h, w     = rgba.shape[:2]
    solid    = rgba[..., 3] > 0.4
    ys, _    = np.nonzero(solid)
    y0, y1   = int(ys.min()), int(ys.max())
    r, b     = rgba[..., 0], rgba[..., 2]
    cream    = solid & (b > 0.72) & ((r - b) < 0.13) & (np.arange(h)[:, None] < y0 + int((y1 - y0) * 0.42))
    cys      = np.nonzero(cream.sum(axis=1) > solid.sum(axis=1) * 0.35)[0]
    sy0, sy1 = int(cys.min()), int(cys.max())

    lo, hi = np.full(h, np.nan, np.float32), np.full(h, np.nan, np.float32)
    for y in range(y0, y1 + 1):
        cols = np.nonzero(solid[y])[0]
        if len(cols) >= 4:
            lo[y], hi[y] = float(cols[0]), float(cols[-1])

    arm_w         = float(np.nanmedian((hi - lo)[sy1 + 12:sy1 + 52]))
    valid         = ~np.isnan(lo)
    idx           = np.arange(h)
    ker           = np.ones(9, np.float32) / 9.0
    lo_s          = np.convolve(np.pad(np.interp(idx, idx[valid], lo[valid]).astype(np.float32), 4, mode='edge'), ker, 'valid')
    hi_s          = np.convolve(np.pad(np.interp(idx, idx[valid], hi[valid]).astype(np.float32), 4, mode='edge'), ker, 'valid')
    target_cuff_w = arm_w * 1.18
    xs_row        = np.arange(w, dtype=np.float32)
    map_x         = np.broadcast_to(xs_row[None, :], (h, w)).copy()
    map_y         = np.broadcast_to(np.arange(h, dtype=np.float32)[:, None], (h, w)).copy()

    for y in range(y0, sy1 + 1):
        cur_w = hi_s[y] - lo_s[y]
        if cur_w < 8:
            continue
        u              = np.clip((y - sy0) / max(sy1 - sy0, 1), 0.0, 1.0)
        des_w          = min(cur_w, target_cuff_w * (0.50 + 0.50 * (np.sin(0.5 * np.pi * (u / 0.30)) ** 0.75))) if u < 0.30 else min(cur_w, target_cuff_w * (1.03 - 0.05 * ((u - 0.30) / 0.70)))
        new_lo, new_hi = (hi_s[y] - des_w, hi_s[y]) if side == 'l' else (lo_s[y], lo_s[y] + des_w)
        scale          = cur_w / max(des_w, 1.0)
        map_x[y]       = np.where(xs_row < new_lo, lo_s[y] + (xs_row - new_lo),
                                  np.where(xs_row > new_hi, hi_s[y] + (xs_row - new_hi), lo_s[y] + (xs_row - new_lo) * scale))

    return np.clip(cv2.remap(rgba.astype(np.float32), map_x, map_y, cv2.INTER_LANCZOS4, borderMode=cv2.BORDER_CONSTANT, borderValue=0), 0, 1)


# 柔化膝部重影：在腿部中段内部（避开外轮廓描线）将偏暗的膝盖块面与重线向周围肤色轻柔提亮，贴近基准版清淡膝线
def soften_knees(rgba):

    out   = rgba.copy()
    solid = out[..., 3] > 0.5
    ys, _ = np.nonzero(solid)
    if len(ys) == 0:
        return out
    y0, y1 = int(ys.min()), int(ys.max())
    h      = out.shape[0]
    yy     = np.arange(h, dtype=np.float32)[:, None]
    band   = np.clip((yy - (y0 + 0.33 * (y1 - y0))) / 18.0, 0.0, 1.0) * np.clip(((y0 + 0.47 * (y1 - y0)) - yy) / 18.0, 0.0, 1.0)
    inside = cv2.distanceTransform(solid.astype(np.uint8), cv2.DIST_L2, 3)
    inner  = np.clip((inside - 10.0) / 6.0, 0.0, 1.0) * band
    ref_m  = solid & (inside > 14.0) & (((yy >= y0 + 0.24 * (y1 - y0)) & (yy <= y0 + 0.32 * (y1 - y0))) | ((yy >= y0 + 0.49 * (y1 - y0)) & (yy <= y0 + 0.58 * (y1 - y0))))
    if ref_m.sum() < 100:
        return out
    skin         = np.median(out[ref_m, :3], axis=0)
    lum          = out[..., :3].mean(-1)
    sk_lum       = float(skin.mean())
    dark         = np.clip((sk_lum - lum - 0.015) / 0.06, 0.0, 1.0)
    blend        = np.where(lum < 0.55, 0.65, 0.78) * dark * inner
    out[..., :3] = out[..., :3] * (1.0 - blend[..., None]) + skin * blend[..., None]

    return out


# 上半收窄：将披肩等上半宽出的肩翼按平滑权重向中心线收拢 shrink 比例，下半结带保持原宽
def slim_top(rgba, shrink):

    h, w   = rgba.shape[:2]
    ys, xs = np.nonzero(rgba[..., 3] > 0.3)
    y0, y1 = int(ys.min()), int(ys.max())
    cx     = float((xs.min() + xs.max()) * 0.5)
    mid_y  = y0 + 0.52 * (y1 - y0)
    xs_row = np.arange(w, dtype=np.float32)
    map_x  = np.broadcast_to(xs_row[None, :], (h, w)).copy()
    map_y  = np.broadcast_to(np.arange(h, dtype=np.float32)[:, None], (h, w)).copy()
    for y in range(y0, y1 + 1):
        u        = np.clip((y - y0) / max(mid_y - y0, 1.0), 0.0, 1.0)
        sx       = 1.0 - shrink * (1.0 - u * u * (3 - 2 * u))
        map_x[y] = cx + (xs_row - cx) / sx

    return np.clip(cv2.remap(rgba.astype(np.float32), map_x, map_y, cv2.INTER_LANCZOS4, borderMode=cv2.BORDER_CONSTANT, borderValue=0), 0, 1)


# 逐行扫描腿部不透明区的左右边界并平滑插值，供双版本腿型轮廓对齐使用
def leg_edges(mask, y0, y1):

    h  = mask.shape[0]
    lo = np.full(h, np.nan, np.float32)
    hi = np.full(h, np.nan, np.float32)
    for y in range(y0, y1 + 1):
        cols = np.nonzero(mask[y])[0]
        if len(cols) >= 8:
            lo[y], hi[y] = float(cols[0]), float(cols[-1])
    valid = ~np.isnan(lo)
    if valid.sum() < 10:
        return None, None
    idx  = np.arange(h)
    ker  = np.ones(15, np.float32) / 15.0
    lo_s = np.convolve(np.pad(np.interp(idx, idx[valid], lo[valid]).astype(np.float32), 7, mode='edge'), ker, 'valid')
    hi_s = np.convolve(np.pad(np.interp(idx, idx[valid], hi[valid]).astype(np.float32), 7, mode='edge'), ker, 'valid')
    return lo_s, hi_s


# 贴合基准腿型：在画布空间把变体腿部（脚踝以上）逐行水平中心与宽度平滑拉向基准版腿部，鞋与踝带保持原样
def match_leg_profile(rgba, ref_u8, strength=0.85, ankle_y_frac=0.74):

    h, w   = rgba.shape[:2]
    solid  = rgba[..., 3] > 0.35
    rsolid = ref_u8[..., 3] > 90
    ys, _  = np.nonzero(solid)
    if len(ys) < 40:
        return rgba
    y0, y1  = int(ys.min()), int(ys.max())
    span    = max(y1 - y0, 1)
    y_fade0 = y0 + int(span * (ankle_y_frac - 0.18))
    y_fade1 = y0 + int(span * ankle_y_frac)

    slo, shi = leg_edges(solid, y0, y1)
    rlo, rhi = leg_edges(rsolid, y0, y1)
    if slo is None or rlo is None:
        return rgba

    xs_row = np.arange(w, dtype=np.float32)
    map_x  = np.broadcast_to(xs_row[None, :], (h, w)).copy()
    map_y  = np.broadcast_to(np.arange(h, dtype=np.float32)[:, None], (h, w)).copy()

    for y in range(y0, y_fade1 + 1):
        cur_w = shi[y] - slo[y]
        ref_w = rhi[y] - rlo[y]
        if cur_w < 12 or ref_w < 12:
            continue
        t        = 1.0 if y <= y_fade0 else 1.0 - ((y - y_fade0) / max(y_fade1 - y_fade0, 1))
        wt       = strength * (t * t * (3.0 - 2.0 * t))
        nlo      = slo[y] * (1.0 - wt) + rlo[y] * wt
        nhi      = shi[y] * (1.0 - wt) + rhi[y] * wt
        des_w    = max(nhi - nlo, 8.0)
        scale    = cur_w / des_w
        map_x[y] = np.where(xs_row < nlo, slo[y] + (xs_row - nlo),
                            np.where(xs_row > nhi, shi[y] + (xs_row - nhi), slo[y] + (xs_row - nlo) * scale))

    return np.clip(cv2.remap(rgba.astype(np.float32), map_x, map_y, cv2.INTER_LANCZOS4, borderMode=cv2.BORDER_CONSTANT, borderValue=0), 0, 1)


# 把去绿底后的单件原稿裁紧并投放到画布指定包围盒 box = [x0, y0, x1, y1]（可选按竖向比例切片与羽化、绕顶中点微旋）
def place_plate(rgba, box, canvas, side=None, crop_y=None, feather_y=0, rotate=0.0):

    if side is not None:
        rgba = keep_side(rgba, side)
    ys, xs = np.nonzero(rgba[..., 3] > 0.08)
    crop   = rgba[ys.min():ys.max() + 1, xs.min():xs.max() + 1].copy()
    ch     = crop.shape[0]
    if crop_y is not None:
        r0 = max(0, int(round(crop_y[0] * ch)))
        r1 = min(ch, int(round(crop_y[1] * ch)))
        if feather_y > 0 and r0 > 0:
            ramp                 = np.linspace(0.0, 1.0, min(feather_y, r1 - r0), dtype=np.float32)[:, None]
            crop[r0:r0 + len(ramp), :, 3] *= ramp
        if feather_y > 0 and r1 < ch:
            ramp                 = np.linspace(1.0, 0.0, min(feather_y, r1 - r0), dtype=np.float32)[:, None]
            crop[r1 - len(ramp):r1, :, 3] *= ramp
        crop = crop[r0:r1]
        if crop_y[0] > 0 or crop_y[1] < 1:
            box_h = box[3] - box[1]
            box   = [box[0], box[1] + crop_y[0] * box_h, box[2], box[1] + crop_y[1] * box_h]

    x0, y0, x1, y1 = box
    tw, th         = max(1, int(round(x1 - x0))), max(1, int(round(y1 - y0)))
    scaled         = resize(crop, (tw, th))
    out            = np.zeros((canvas[1], canvas[0], 4), np.float32)
    ix0, iy0       = int(round(x0)), int(round(y0))
    sx0, sy0       = max(0, -ix0), max(0, -iy0)
    dx0, dy0       = max(0, ix0), max(0, iy0)
    dx1, dy1       = min(canvas[0], ix0 + tw), min(canvas[1], iy0 + th)
    if dx1 > dx0 and dy1 > dy0:
        out[dy0:dy1, dx0:dx1] = scaled[sy0:sy0 + (dy1 - dy0), sx0:sx0 + (dx1 - dx0)]
    if abs(rotate) > 1e-4:
        pivot = ((x0 + x1) * 0.5, y0)
        mat   = cv2.getRotationMatrix2D(pivot, rotate, 1.0)
        out   = np.clip(cv2.warpAffine(out, mat, canvas, flags=cv2.INTER_LANCZOS4, borderMode=cv2.BORDER_CONSTANT, borderValue=0), 0, 1)

    return out


# 把换装原稿里的暖桃肤色平滑拉齐到基础脸部的亮肤色中位数，衣物、描线与蓝/金色保持不动
def match_skin(rgba, target_rgb):

    rgb  = rgba[..., :3] * 255.0
    skin = (rgba[..., 3] > 0.85) & (rgb[..., 0] > 220) & (rgb[..., 1] > 180) & ((rgb[..., 0] - rgb[..., 2]) > 22) & ((rgb[..., 0] - rgb[..., 1]) > 14)
    if skin.sum() < 200:
        skin = (rgba[..., 3] > 0.85) & (rgb[..., 0] > 195) & (rgb[..., 1] > 140) & ((rgb[..., 0] - rgb[..., 2]) > 22) & ((rgb[..., 0] - rgb[..., 1]) > 14)
    if skin.sum() < 200:
        return rgba
    src          = np.median(rgb[skin], axis=0)
    dist         = np.linalg.norm(rgb - src, axis=-1)
    w            = np.exp(-(dist ** 2) / (2.0 * 32.0 ** 2)) * (rgba[..., 3] > 0.05)
    shift        = (target_rgb - src) / 255.0
    out          = rgba.copy()
    out[..., :3] = np.clip(rgba[..., :3] + w[..., None] * shift, 0.0, 1.0)

    return out


# 把绿幕抠图后换装原稿中偏橄榄/黄绿的深色描线统一校准到角色紫棕描线色，保留棕鞋、金星与衣料原色
def fix_plate_ink(rgba, ink_rgb):

    rgb   = rgba[..., :3] * 255.0
    max_c = rgb.max(axis=-1)
    # 仅作用于极暗且蓝通道偏弱的橄榄/黄绿描线，避免波及棕色鞋面或金黄色绣线
    w_dark       = np.clip((105.0 - max_c) / 35.0, 0.0, 1.0)
    w_cast       = np.clip((rgb[..., 1] - rgb[..., 2] - 2.0) / 6.0, 0.0, 1.0)
    w            = w_dark * w_cast * (rgba[..., 3] > 0.05)
    lum          = rgb.mean(axis=-1, keepdims=True)
    ink_lum      = max(float(ink_rgb.mean()), 1.0)
    target       = np.clip(ink_rgb * (lum / ink_lum), 0.0, 255.0) / 255.0
    out          = rgba.copy()
    out[..., :3] = rgba[..., :3] * (1.0 - w[..., None]) + target * w[..., None]

    return out


# 从基础模型的手部图层里剥离旧雾蓝针织袖与暗蓝衬底，只保留与皮肤连通的手部主块，不误伤手指紫棕外描线
def strip_sleeve(rgba):

    out     = rgba.astype(np.float32) / 255.0
    r, g, b = rgba[..., 0].astype(int), rgba[..., 1].astype(int), rgba[..., 2].astype(int)
    solid   = rgba[..., 3] > 20
    skin    = solid & (r > 195) & ((r - b) > 18) & ((r - g) > 10)
    # 仅从成片蓝灰针织袖/暗蓝衬底（连通面积 ≥ 40px 且蓝通道严格高于红通道）起种，避免误删手指抗锯齿紫棕描线
    cool_raw                 = solid & (b > r + 4) & (r < 165)
    _, clab, cstats, _       = cv2.connectedComponentsWithStats(cool_raw.astype(np.uint8), connectivity=8)
    big_cool                 = np.isin(clab, np.flatnonzero(cstats[1:, cv2.CC_STAT_AREA] >= 40) + 1)
    skin_protect             = cv2.dilate(skin.astype(np.uint8), np.ones((9, 9), np.uint8)) > 0
    cool_zone                = cv2.dilate(big_cool.astype(np.uint8), np.ones((15, 15), np.uint8)) > 0
    cool                     = big_cool | (solid & (b >= r - 2) & (r < 155) & cool_zone & ~skin_protect)
    cool_near                = cv2.dilate(cool.astype(np.uint8), np.ones((19, 19), np.uint8)) > 0
    skin_near                = cv2.dilate(skin.astype(np.uint8), np.ones((11, 11), np.uint8)) > 0
    dark_line                = solid & (r < 115) & (g < 105) & (b < 115) & cool_near & ~skin_near
    out[cool | dark_line, 3] = 0.0

    _, lab = cv2.connectedComponents((out[..., 3] > 0.08).astype(np.uint8))
    good   = np.unique(lab[skin & (out[..., 3] > 0.1)])
    out[~np.isin(lab, good[good > 0]), 3] = 0.0

    return out


# 沿部件指定边界（top / bottom / left / right）裁掉 trim 像素并向内做 feather 像素的平滑渐隐，消除脖颈与手腕接缝硬边
def feather_edge(rgba, edge, trim=0, feather=14):

    ys, xs = np.nonzero(rgba[..., 3] > 0.08)
    if len(ys) == 0:
        return rgba
    out    = rgba.copy()
    h, w   = out.shape[:2]
    if edge == 'bottom':
        end          = int(ys.max()) - trim
        yy           = np.arange(h, dtype=np.float32)[:, None]
        out[..., 3] *= np.clip((end - yy) / max(feather, 1), 0.0, 1.0)
    elif edge == 'top':
        start        = int(ys.min()) + trim
        yy           = np.arange(h, dtype=np.float32)[:, None]
        out[..., 3] *= np.clip((yy - start) / max(feather, 1), 0.0, 1.0)
    elif edge == 'left':
        start        = int(xs.min()) + trim
        xx           = np.arange(w, dtype=np.float32)[None, :]
        out[..., 3] *= np.clip((xx - start) / max(feather, 1), 0.0, 1.0)
    elif edge == 'right':
        end          = int(xs.max()) - trim
        xx           = np.arange(w, dtype=np.float32)[None, :]
        out[..., 3] *= np.clip((end - xx) / max(feather, 1), 0.0, 1.0)
    elif edge == 'top_left':
        diag         = (np.arange(h, dtype=np.float32)[:, None] + np.arange(w, dtype=np.float32)[None, :]) * 0.70710678
        start        = float(((ys + xs) * 0.70710678).min()) + trim
        out[..., 3] *= np.clip((diag - start) / max(feather, 1), 0.0, 1.0)

    return out


# 沿垂直中轴的剖线测出不透明手臂的半宽（优先取最贴近中轴的连续段，无有效命中时返回 None）
def arm_half_width(mask, center, perp, min_hits=1):

    h, w    = mask.shape
    ds      = np.arange(-120.0, 120.5, 0.5)
    xs      = np.round(center[0] + ds * perp[0]).astype(int)
    ys      = np.round(center[1] + ds * perp[1]).astype(int)
    ok      = (xs >= 0) & (xs < w) & (ys >= 0) & (ys < h)
    hit     = np.zeros_like(ok)
    hit[ok] = mask[ys[ok], xs[ok]]
    idx     = np.nonzero(hit)[0]
    if len(idx) < min_hits:
        return None
    segs = np.split(idx, np.where(np.diff(idx) > 1)[0] + 1)
    best = min(segs, key=lambda s: abs(ds[s].mean()))
    return float((ds[best[-1]] - ds[best[0]]) * 0.5)


# 裸臂肘部平滑分切：上臂在肘心上方 4px 处淡出（压在静止前臂之上，弯曲时永不伸出肘底飘线）；
# 静止前臂在肘心补出 4× 超采样的圆头球关节与外描线，旋转至 -55°..+45° 换件边界时肘外侧永不撕出三角空洞
def bare_elbow_cut(rgba, joint, keep, skin, ink, stroke=5.0):

    h, w   = rgba.shape[:2]
    px, py = joint['point']
    nx, ny = joint['normal']
    yy, xx = np.ogrid[:h, :w]
    along  = (xx - px) * nx + (yy - py) * ny
    out    = rgba.copy()
    if keep == 'upper':
        out[..., 3] *= np.clip((-4.0 - along) / 14.0, 0.0, 1.0)
        return out

    # 实测原稿在肘心处的真实半宽，使补出的圆肘球与前臂两侧轮廓严格齐平
    measured     = arm_half_width(rgba[..., 3] > 0.25, (px, py), np.array([-ny, nx]), min_hits=8)
    r0           = measured if measured is not None else float(joint['radius'])
    out[..., 3] *= np.clip((along + 14.0) / 14.0, 0.0, 1.0)

    # 在肘心局部 4× 网格上合成带外描线的上圆头球关节，叠在裁切后的静止前臂底层
    pad    = int(np.ceil(r0 + stroke * 2 + 8))
    bx0    = max(0, int(np.floor(px)) - pad)
    bx1    = min(w, int(np.ceil(px)) + pad)
    by0    = max(0, int(np.floor(py)) - pad)
    by1    = min(h, int(np.ceil(py)) + pad)
    bw, bh = bx1 - bx0, by1 - by0
    ss     = 4
    gy, gx = np.mgrid[:bh * ss, :bw * ss].astype(np.float32) / ss
    gx, gy = gx + bx0, gy + by0
    dist   = np.hypot(gx - px, gy - py)
    g_al   = (gx - px) * nx + (gy - py) * ny
    sdf    = dist - r0
    # 下缘在 along ∈ [0..14] 淡出，避免越过实心前臂向外透出
    cap_a  = np.clip(0.5 - sdf, 0.0, 1.0) * np.clip((14.0 - g_al) / 14.0, 0.0, 1.0)
    line_w = np.clip((sdf + stroke) * 1.6, 0.0, 1.0) * np.clip((4.0 - g_al) / 10.0, 0.0, 1.0)
    rgb    = skin * (1.0 - line_w[..., None]) + ink * line_w[..., None]
    a_ds   = cv2.resize(cap_a, (bw, bh), interpolation=cv2.INTER_AREA)
    pre_ds = cv2.resize(rgb * cap_a[..., None], (bw, bh), interpolation=cv2.INTER_AREA)
    rgb_ds = np.where(a_ds[..., None] > 1e-4, pre_ds / np.maximum(a_ds[..., None], 1e-4), skin)

    cap                       = np.zeros((h, w, 4), np.float32)
    cap[by0:by1, bx0:bx1, :3] = np.clip(rgb_ds / 255.0, 0.0, 1.0)
    cap[by0:by1, bx0:bx1, 3]  = np.clip(a_ds, 0.0, 1.0)

    return composite_rgba(out, cap)


# 从已就位的静止手臂（上臂 + 静止前臂）沿肘→腕中轴实测平滑的截面半径曲线，供合成裸前臂复刻同款粗细走势
def forearm_profile(upper, forearm, p0, p1, n=48, wrist_t=0.88):

    comp   = Image.fromarray(upper)
    comp.alpha_composite(Image.fromarray(forearm))
    alpha  = np.asarray(comp)[..., 3] > 64
    p0, p1 = np.asarray(p0, float), np.asarray(p1, float)
    vec    = (p1 - p0) * wrist_t
    u_dir  = vec / max(float(np.hypot(*vec)), 1e-6)
    perp   = np.array([-u_dir[1], u_dir[0]])
    raw    = np.zeros(n, float)

    for i, t in enumerate(np.linspace(0.0, 1.0, n)):
        half   = arm_half_width(alpha, p0 + t * vec, perp)
        raw[i] = half if half is not None else (raw[i - 1] if i > 0 else 50.0)

    kernel = np.array([1.0, 4.0, 6.0, 4.0, 1.0]) / 16.0
    return np.convolve(np.pad(raw, 2, mode='edge'), kernel, mode='valid')


# 绘制 4× 超采样的裸前臂段（中轴 p0 → p1，复刻静止前臂实测廓形并平滑贴合两端半径 r0、r1），
# 腕端以 p1 为圆心做圆头球关节并淡去前端描线，使独立手部叠在上方绕腕旋转时无平切台阶与破口；
# 肘端仅在正对上臂的内侧区域淡去描线，保证外侧肘弯轮廓完整且内侧无切肤黑线
def draw_bare_arm(canvas, p0, p1, r0, r1, skin, ink, stroke, shade_side, upper_dir, profile):

    p0, p1 = np.asarray(p0, float), np.asarray(p1, float)
    vec    = p1 - p0
    length = float(np.hypot(*vec))
    u_dir  = vec / max(length, 1e-6)

    # 离散采样中轴，求包围盒并在局部 4× 网格上算到中轴的平滑距离
    ts     = np.linspace(0.0, 1.0, 48)
    pts    = p0 + ts[:, None] * (p1 - p0)
    prof   = np.interp(ts, np.linspace(0.0, 1.0, len(profile)), profile)
    rads   = prof + (1.0 - ts) * (r0 - prof[0]) + ts * (r1 - prof[-1])
    pad    = int(np.ceil(max(float(rads.max()), r0, r1) + stroke * 2 + 8))
    bx0    = max(0, int(np.floor(pts[:, 0].min())) - pad)
    bx1    = min(canvas[0], int(np.ceil(pts[:, 0].max())) + pad)
    by0    = max(0, int(np.floor(pts[:, 1].min())) - pad)
    by1    = min(canvas[1], int(np.ceil(pts[:, 1].max())) + pad)
    bw, bh = bx1 - bx0, by1 - by0

    ss     = 4
    gy, gx = np.mgrid[:bh * ss, :bw * ss].astype(np.float32) / ss
    gx, gy = gx + bx0, gy + by0
    best_d = np.full((bh * ss, bw * ss), 1e9, np.float32)
    best_r = np.full_like(best_d, r0)
    best_s = np.zeros_like(best_d)
    for i in range(len(pts) - 1):
        a, b   = pts[i], pts[i + 1]
        ab     = b - a
        ab2    = float(ab @ ab)
        frac   = np.clip(((gx - a[0]) * ab[0] + (gy - a[1]) * ab[1]) / max(ab2, 1e-6), 0.0, 1.0)
        qx, qy = a[0] + frac * ab[0], a[1] + frac * ab[1]
        d      = np.hypot(gx - qx, gy - qy)
        r_here = rads[i] + frac * (rads[i + 1] - rads[i])
        seg_u  = ab / max(np.sqrt(ab2), 1e-6)
        side_v = ((gx - qx) * (-seg_u[1]) + (gy - qy) * seg_u[0]) / np.maximum(r_here, 1.0)
        closer = d - r_here < best_d - best_r
        best_d = np.where(closer, d, best_d)
        best_r = np.where(closer, r_here, best_r)
        best_s = np.where(closer, side_v, best_s)

    # 腕端自然形成以 p1 为圆心的半圆肤色球关节（侧面描线保持全实延伸过腕心后再在掌内淡出，杜绝腕侧糊边真空带）；
    # 肘端仅在正对上臂内侧核心淡去描线，确保外/下肘弯轮廓 100% 实心连续
    sdf        = best_d - best_r
    alpha      = np.clip(0.5 - sdf, 0.0, 1.0)
    w_u        = (gx - p1[0]) * u_dir[0] + (gy - p1[1]) * u_dir[1]
    end_fade   = np.clip((0.55 * r1 - w_u) / max(0.30 * r1, 1.0), 0.0, 1.0)
    up         = np.asarray(upper_dir, float)
    up         = up / max(np.hypot(*up), 1e-6)
    ex, ey     = gx - p0[0], gy - p0[1]
    e_u        = ex * u_dir[0] + ey * u_dir[1]
    e_up       = ex * up[0] + ey * up[1]
    in_overlap = np.clip((e_up - r0 * 0.25) / (r0 * 0.30), 0.0, 1.0) * np.clip((r0 * 0.55 - e_u) / (r0 * 0.35), 0.0, 1.0)
    elbow_keep = 1.0 - in_overlap
    line_w     = np.clip((sdf + stroke) * 1.6, 0.0, 1.0) * end_fade * elbow_keep
    shadow     = skin * np.array([0.96, 0.905, 0.885], np.float32)
    sh_w       = np.clip((best_s * shade_side - 0.58) * 5.0, 0.0, 1.0)
    fill_rgb   = skin * (1.0 - sh_w[..., None]) + shadow * sh_w[..., None]
    rgb        = fill_rgb * (1.0 - line_w[..., None]) + ink * line_w[..., None]

    # 降采样到画布分辨率（按直通 alpha 保留清晰描边色）
    a_ds   = cv2.resize(alpha, (bw, bh), interpolation=cv2.INTER_AREA)
    pre_ds = cv2.resize(rgb * alpha[..., None], (bw, bh), interpolation=cv2.INTER_AREA)
    rgb_ds = np.where(a_ds[..., None] > 1e-4, pre_ds / np.maximum(a_ds[..., None], 1e-4), skin)

    out                       = np.zeros((canvas[1], canvas[0], 4), np.float32)
    out[by0:by1, bx0:bx1, :3] = np.clip(rgb_ds / 255.0, 0.0, 1.0)
    out[by0:by1, bx0:bx1, 3]  = np.clip(a_ds, 0.0, 1.0)

    return out


# 在直通 RGBA 图层上叠加前景，透明像素保持零色值。
def composite_rgba(front, back):

    fa    = front[..., 3:]
    ba    = back[..., 3:]
    alpha = fa + ba * (1.0 - fa)
    rgb   = np.where(alpha > 1e-5, (front[..., :3] * fa + back[..., :3] * ba * (1.0 - fa)) / np.maximum(alpha, 1e-5), 0.0)
    return np.dstack([rgb, alpha])


# 拆分看书合层：按书本范围与左右手区域把整张看书件分成左书页、右封面、左前臂含手、右前臂含手四层，
# 手指遮挡的封面区域用封面纯色垫底后 TELEA 修补，确保开合过程中手与封面边缘无破洞、无书签碎块泄漏
def split_read(read_rgba, spine_x, book_poly, hand_boxes):

    h, w       = read_rgba.shape[:2]
    r, g, b, a = [read_rgba[..., c].astype(np.float32) for c in range(4)]
    solid      = a > 15
    skin       = solid & (r > 195) & ((r - g) >= 18) & ((r - b) >= 22) & (b >= 135)
    dark       = solid & (r < 120) & (g < 105) & (b < 115)
    ys, xs     = np.mgrid[:h, :w]

    hands = {}
    for side, (hx0, hy0, hx1, hy1) in hand_boxes.items():
        seed        = skin & (xs >= hx0) & (xs <= hx1) & (ys >= hy0) & (ys <= hy1)
        dil         = cv2.dilate(seed.astype(np.uint8), np.ones((11, 11), np.uint8)) > 0
        hand        = seed | (dark & dil & (xs >= hx0 - 8) & (xs <= hx1 + 8) & (ys >= hy0 - 8) & (ys <= hy1 + 8))
        hands[side] = (cv2.morphologyEx(hand.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8)) > 0) & solid

    in_book = np.zeros((h, w), np.uint8)
    cv2.fillPoly(in_book, [np.array(book_poly, np.int32)], 1)
    in_book = in_book > 0

    arms = {}
    for side, cond in (('l', xs < spine_x), ('r', xs >= spine_x)):
        raw              = (solid & ~in_book & cond) | hands[side]
        _, lab, stats, _ = cv2.connectedComponentsWithStats(raw.astype(np.uint8), connectivity=8)
        good             = set(np.unique(lab[hands[side]])) | set(np.flatnonzero(stats[:, cv2.CC_STAT_AREA] >= 1500))
        good.discard(0)
        arms[side] = np.isin(lab, list(good))

    book_only  = solid & ~arms['l'] & ~arms['r']
    bys, bxs   = np.nonzero(book_only)
    bx0, by0   = max(0, int(bxs.min()) - 15), max(0, int(bys.min()) - 15)
    bx1, by1   = min(w, int(bxs.max()) + 16), min(h, int(bys.max()) + 16)
    sub_rgb    = read_rgba[by0:by1, bx0:bx1, :3].copy()
    sub_a      = read_rgba[by0:by1, bx0:bx1, 3].copy()
    sub_hole   = cv2.dilate((hands['l'] | hands['r'])[by0:by1, bx0:bx1].astype(np.uint8), np.ones((15, 15), np.uint8))
    valid_book = book_only[by0:by1, bx0:bx1] & (sub_hole == 0)
    cover_px   = sub_rgb[valid_book]
    navy_px    = cover_px[(cover_px[:, 2] > cover_px[:, 0] + 10) & (cover_px[:, 0] < 110)]
    navy_med   = np.median(navy_px, axis=0).astype(np.uint8) if len(navy_px) > 50 else np.array([74, 83, 108], np.uint8)
    inp_rgb    = cv2.inpaint(np.where(valid_book[..., None], sub_rgb, navy_med), sub_hole, 11, cv2.INPAINT_TELEA)

    book_full = np.zeros_like(read_rgba)
    sub_xs    = xs[by0:by1, bx0:bx1]
    sub_in    = in_book[by0:by1, bx0:bx1]
    for half_cond in (sub_xs < spine_x, sub_xs >= spine_x):
        pts_h  = np.argwhere(book_only[by0:by1, bx0:bx1] & half_cond)[:, ::-1].astype(np.int32)
        hull_m = np.zeros(sub_a.shape, np.uint8)
        cv2.fillConvexPoly(hull_m, cv2.convexHull(pts_h), 255)
        fill_h                          = half_cond & (sub_hole > 0) & (hull_m > 0) & sub_in
        keep_b                          = half_cond & valid_book
        book_full[by0:by1, bx0:bx1, :3] = np.where(fill_h[..., None], inp_rgb, np.where(keep_b[..., None], sub_rgb, book_full[by0:by1, bx0:bx1, :3]))
        book_full[by0:by1, bx0:bx1, 3]  = np.where(fill_h, 255, np.where(keep_b, sub_a, book_full[by0:by1, bx0:bx1, 3]))

    sx                    = int(round(spine_x))
    book_l                = book_full.copy()
    book_l[:, sx + 2:, 3] = 0
    book_r                = book_full.copy()
    book_r[:, :sx - 2, 3] = 0
    arm_l                 = np.zeros_like(read_rgba)
    arm_l[arms['l']]      = read_rgba[arms['l']]
    arm_r                 = np.zeros_like(read_rgba)
    arm_r[arms['r']]      = read_rgba[arms['r']]

    return {'book_l': book_l, 'book_r': book_r, 'arm_l': arm_l, 'arm_r': arm_r}


# 合成指点起势前臂：沿袖口切线裁去 forearm_r_side 原手掌并补齐袖口深色外描线，叠在旋正并剥离暗衬底的 point_hand 之上
def synth_point_mid(side_rgba, point_hand_rgba, cuff_line, hand_pivot, hand_target, hand_rot, hand_scale, ink):

    h, w            = side_rgba.shape[:2]
    ys, xs          = np.mgrid[:h, :w].astype(np.float32)
    p0, p1          = np.array(cuff_line[0], float), np.array(cuff_line[1], float)
    v               = p1 - p0
    n               = np.array([v[1], -v[0]]) / np.hypot(*v)
    dist            = (xs - p0[0]) * n[0] + (ys - p0[1]) * n[1]
    sleeve          = side_rgba.astype(np.float32) / 255.0
    border          = np.clip((dist + 5.0) / 1.5, 0.0, 1.0) * np.clip((1.5 - dist) / 1.5, 0.0, 1.0) * (sleeve[..., 3] > 0.5)
    ink_f           = np.array(ink, np.float32) / 255.0
    sleeve[..., :3] = sleeve[..., :3] * (1.0 - border[..., None]) + ink_f * border[..., None]
    sleeve[..., 3] *= np.clip((2.0 - dist) / 2.0, 0.0, 1.0)

    hand       = feather_edge(strip_sleeve(point_hand_rgba), 'bottom', trim=4, feather=6)
    mat        = cv2.getRotationMatrix2D((float(hand_pivot[0]), float(hand_pivot[1])), -hand_rot, float(hand_scale))
    mat[0, 2] += float(hand_target[0] - hand_pivot[0])
    mat[1, 2] += float(hand_target[1] - hand_pivot[1])
    hand_w     = np.clip(cv2.warpAffine(hand, mat, (w, h), flags=cv2.INTER_LANCZOS4, borderMode=cv2.BORDER_CONSTANT, borderValue=0), 0, 1)

    out = drop_specks(composite_rgba(sleeve, hand_w))

    return (out * 255.0).round().clip(0, 255).astype(np.uint8)


# 构建单张分离稿件：去底、配准、逐级校色、摆放、切分、垫衬底、肘部补圆头与去噪，返回 uint8 RGBA
def build_part(part, spec, gen, images, matrices, tables, palette, canvas):

    iso              = key(np.asarray(Image.open(gen / part['file']).convert('RGB')), part.get('key_solid', KEY_SOLID))
    transform, table = register(iso, images[part['on']])
    iso              = recolor(iso, table)

    on = part['on']
    while on in spec['drawings']:
        iso = recolor(iso, tables[on])
        on  = spec['drawings'][on]['on']
    iso = recolor(iso, palette)
    if 'palette_shift' in part:
        iso = recolor(iso, palette_table(part['palette_shift']))

    place  = spec['placements'][part['place']] if 'place' in part else None
    points = drawn_points(place, canvas)

    rgba = to_canvas(iso, transform @ matrices[part['on']], points)
    rgba = keep_side(rgba, part['side']) if 'side' in part else rgba
    for mask in part.get('erase', []):
        rgba = erase(rgba, spec['masks'][mask], points, FEATHER)
    for mask in part.get('cut', []):
        rgba = erase(rgba, spec['masks'][mask], points, CUT_FEATHER)
    if 'backing' in part:
        rgba = backing(rgba, spec['masks'][part['backing']['mask']], part['backing']['color'], points, part['backing'].get('over', False))
    if 'outline' in part:
        rgba = outline(rgba)
    for joint in part.get('elbow', []):
        rgba = elbow(rgba, spec['elbows'][joint['side']], joint['keep'], joint.get('turn', 0), joint.get('blend', ELBOW_BLEND))

    rgba         = drop_specks(rgba)
    rgba[..., 1] = np.minimum(rgba[..., 1], rgba[..., [0, 2]].max(-1))

    return (rgba * 255).round().astype(np.uint8)


# 变体复核图：把静止全身合成图与各姿势手臂拼成两张审阅图，便于进 Cubism 前肉眼确认接缝
def variant_review(spec, built, review_dir):

    canvas = tuple(spec['canvas'])
    full   = Image.new('RGBA', canvas, (236, 232, 226, 255))
    for part in spec['parts']:
        if not part.get('hidden'):
            full.alpha_composite(Image.fromarray(built[part['name']]))
    full.resize((1024, 1536), Image.LANCZOS).convert('RGB').save(review_dir / 'preview.png')

    poses = [
        ('wave',       ['upper_r', 'forearm_r_wave', 'wave_hand']),
        ('point',      ['upper_r', 'forearm_r_point', 'point_hand']),
        ('side',       ['upper_r', 'forearm_r_side']),
        ('point_mid',  ['upper_r', 'forearm_r_point_mid']),
        ('chest',      ['upper_r', 'forearm_r_chest']),
        ('book_low',   ['upper_l', 'forearm_l_book_low', 'hand_l_book_low']),
        ('book_chest', ['upper_l', 'book', 'forearm_l_book_chest', 'hand_l_book_chest']),
        ('read',       ['upper_l', 'upper_r', 'read_book_l', 'read_book_r', 'read_arm_l', 'read_arm_r']),
    ]
    order = {part['name']: i for i, part in enumerate(spec['parts'])}
    sheet = Image.new('RGBA', (len(poses) * 420, 620), (236, 232, 226, 255))
    for idx, (_, names) in enumerate(poses):
        comp = Image.new('RGBA', canvas, (0, 0, 0, 0))
        for name in sorted(names, key=order.__getitem__):
            comp.alpha_composite(Image.fromarray(built[name]))
        arr    = np.asarray(comp)
        ys, xs = np.nonzero(arr[..., 3] > 20)
        tile   = comp.crop((max(0, xs.min() - 24), max(0, ys.min() - 24), min(canvas[0], xs.max() + 24), min(canvas[1], ys.max() + 24)))
        tile.thumbnail((400, 580), Image.LANCZOS)
        sheet.alpha_composite(tile, (idx * 420 + (420 - tile.width) // 2, (620 - tile.height) // 2))
    sheet.convert('RGB').save(review_dir / 'arms.png')


# 写 Cubism 载入用的 PSD：RGB 8 位带透明，每件一层，裁到画的范围、放在画布原位
#   path   : 输出路径
#   layers : [(名字, 画布大小的 uint8 RGBA, 是否隐藏)]，从下往上
#   canvas : (宽, 高)
def write_psd(path, layers, canvas):

    width, height   = canvas
    records, pixels = [], []
    merged          = np.zeros((height, width, 4), np.float32)
    for name, rgba, hidden in layers:

        # 裁到 alpha 范围；有的读取器给奇数长度的通道补齐、有的不补，宽高都是奇数时多带一列
        ys, xs                   = np.nonzero(rgba[..., 3])
        top, left, bottom, right = ys.min(), xs.min(), ys.max() + 1, xs.max() + 1
        if (right - left) % 2 and (bottom - top) % 2:
            right, left = (right + 1, left) if right < width else (right, left - 1)
        crop     = rgba[top:bottom, left:right]
        channels = [struct.pack('>H', 0) + np.ascontiguousarray(crop[..., c]).tobytes() for c in (0, 1, 2, 3)]

        # 图层记录：范围、四个通道（R、G、B、透明）、正常混合、不透明度 255、隐藏标志、名字
        name_data = bytes([len(name)]) + name.encode('ascii')
        name_data = name_data + b'\0' * (-len(name_data) % 4)
        extra     = struct.pack('>II', 0, 0) + name_data
        record    = struct.pack('>iiiiH', top, left, bottom, right, 4)
        record   += b''.join(struct.pack('>hI', c, len(data)) for c, data in zip((0, 1, 2, -1), channels, strict=True))
        record   += b'8BIMnorm' + struct.pack('>BBBB', 255, 0, 2 if hidden else 0, 0) + struct.pack('>I', len(extra)) + extra
        records.append(record)
        pixels.append(b''.join(channels))

        # 合成图只叠可见层
        if not hidden:
            a      = rgba[..., 3:].astype(np.float32) / 255
            merged = np.dstack([rgba[..., :3] * a + merged[..., :3] * (1 - a), 255 * a + merged[..., 3:] * (1 - a)])

    # 图像资源区放一块版本信息（0x0421：版本 1、带合成图、写入/读取程序名、文件版本 1）；
    # 资源区为空时 Cubism 的 PSD 导入报签名错误
    writer, reader = 'Adobe Photoshop'.encode('utf-16-be'), 'Adobe Photoshop CS6'.encode('utf-16-be')
    version        = struct.pack('>IBI', 1, 1, len(writer) // 2) + writer + struct.pack('>I', len(reader) // 2) + reader + struct.pack('>I', 1)
    resources      = b'8BIM' + struct.pack('>HHI', 0x0421, 0, len(version)) + version + b'\0' * (len(version) % 2)

    layer_info  = struct.pack('>h', -len(records)) + b''.join(records) + b''.join(pixels)
    layer_info += b'\0' * (len(layer_info) % 2)
    layer_mask  = struct.pack('>I', len(layer_info)) + layer_info + struct.pack('>I', 0)
    merged      = merged.round().clip(0, 255).astype(np.uint8)
    with open(path, 'wb') as out:
        out.write(b'8BPS' + struct.pack('>H6xHIIHH', 1, 4, height, width, 8, 3))
        out.write(struct.pack('>I', 0))
        out.write(struct.pack('>I', len(resources)) + resources)
        out.write(struct.pack('>I', len(layer_mask)) + layer_mask)
        out.write(struct.pack('>H', 0))
        for c in range(4):
            out.write(np.ascontiguousarray(merged[..., c]).tobytes())


# 换装变体构建：继承基础版本 PSD 的头部/手部/书本图层，替换新服装原稿并程序化合成配套裸前臂与看书件，写出载入 PSD 与复核图
def build_variant(edition, art, gen, spec, canvas):

    base_layers   = read_psd(ROOT / 'local' / 'psd' / spec['base'] / 'xiaoqing.psd')
    face          = base_layers['face']
    skin_mask     = (face[..., 3] > 240) & (face[..., 0] > 220) & (face[..., 1] > 180)
    skin_rgb      = np.median(face[skin_mask, :3], axis=0).astype(np.float32)
    ink_rgb       = np.array(spec.get('ink', [58, 43, 49]), np.float32)
    stroke        = float(spec.get('stroke', 5.5))
    plate_cache   = {}
    rest_profiles = {}
    built         = {}

    for part in spec['parts']:
        name = part['name']
        if part.get('from_base'):
            rgba = base_layers[name]
            if part.get('strip_sleeve') or 'feather' in part or part.get('match_skin') or 'erase' in part:
                f = strip_sleeve(rgba) if part.get('strip_sleeve') else rgba.astype(np.float32) / 255.0
                if part.get('match_skin'):
                    f = match_skin(f, skin_rgb)
                if 'erase' in part:
                    points = drawn_points(None, canvas)
                    for mask in part['erase']:
                        f = erase(f, spec['masks'][mask], points, CUT_FEATHER)
                if 'feather' in part:
                    edge, trim, width = part['feather']
                    f                 = feather_edge(f, edge, trim=trim, feather=width)
                rgba = (f * 255.0).round().clip(0, 255).astype(np.uint8)
            built[name] = rgba
            print(f'{name}: from_base ({spec["base"]})')
            continue

        if 'plate' in part:
            pfile = part['plate']
            ks    = part.get('key_solid', spec.get('plate_key_solid', 75))
            if (pfile, ks) not in plate_cache:
                plate_cache[(pfile, ks)] = key(np.asarray(Image.open(gen / pfile).convert('RGB')), ks)
            src  = plate_cache[(pfile, ks)]
            side = part.get('side')
            if part.get('slim_sleeve') and side is not None:
                src, side = slim_sleeve(keep_side(src, side), side), None
            if part.get('soften_knees'):
                src, side = (soften_knees(keep_side(src, side)), None) if side is not None else (soften_knees(src), None)
            if 'slim_top' in part:
                src = slim_top(src, float(part['slim_top']))
            rgba = place_plate(src, part['box'], canvas, side=side,
                               crop_y=part.get('crop_y'), feather_y=part.get('feather_y', 0), rotate=part.get('rotate', 0.0))
            if part.get('match_leg') and name in base_layers:
                rgba = match_leg_profile(rgba, base_layers[name],
                                         strength     = float(part.get('match_leg_strength', 0.85)),
                                         ankle_y_frac = float(part.get('match_leg_ankle', 0.74)))
            if part.get('match_skin'):
                rgba = match_skin(rgba, skin_rgb)
            rgba = fix_plate_ink(rgba, ink_rgb)
            if 'feather' in part:
                edge, trim, width = part['feather']
                rgba              = feather_edge(rgba, edge, trim=trim, feather=width)
            for joint in part.get('bare_elbow', []):
                rgba = bare_elbow_cut(rgba, spec['elbows'][joint['side']], joint['keep'], skin_rgb, ink_rgb, stroke)
            rgba         = drop_specks(rgba)
            rgba[..., 1] = np.minimum(rgba[..., 1], rgba[..., [0, 2]].max(-1))
            built[name]  = (rgba * 255.0).round().clip(0, 255).astype(np.uint8)
            print(f'{name}: plate {pfile}')
            continue

        if part.get('synth') == 'bare_forearm':
            arm_info  = spec['anchors']['arms'].get(part.get('arm', name), {})
            side      = part['elbow'][0]['side']
            upper_dir = -np.asarray(spec['elbows'][side]['normal'], float)
            hand_rgba = strip_sleeve(base_layers[name]) if part.get('hand_from_base') else None
            if hand_rgba is not None:
                hand_rgba = match_skin(hand_rgba, skin_rgb)
                if 'hand_feather' in part:
                    edge, trim, width = part['hand_feather']
                    hand_rgba         = feather_edge(hand_rgba, edge, trim=trim, feather=width)
            if side not in rest_profiles:
                rest_arm            = spec['anchors']['arms'][f'forearm_{side}_rest']
                rest_profiles[side] = forearm_profile(built[f'upper_{side}'], built[f'forearm_{side}_rest'], rest_arm['elbow'], rest_arm['wrist'])
            elbow_pt = arm_info.get('elbow', spec['elbows'][side]['point'])
            wrist_pt = part['wrist'] if 'wrist' in part else arm_info['wrist']
            rgba     = draw_bare_arm(canvas, elbow_pt, wrist_pt, part['r_elbow'], part['r_wrist'], skin_rgb, ink_rgb, stroke, part.get('shade_side', 1.0), upper_dir, rest_profiles[side])
            if hand_rgba is not None:
                rgba = composite_rgba(hand_rgba, rgba)
            rgba        = drop_specks(rgba)
            built[name] = (rgba * 255.0).round().clip(0, 255).astype(np.uint8)
            print(f'{name}: synth bare_forearm')
            continue

        raise ValueError(f'未知变体件配置：{name}')

    review = ROOT / 'local' / 'work' / f'art-{edition}' / 'review'
    review.mkdir(parents=True, exist_ok=True)
    variant_review(spec, built, review)
    layers = [(part['name'], built[part['name']], part.get('hidden', False)) for part in spec['parts']]
    write_psd(art / 'xiaoqing.psd', layers, canvas)
    print(f'{art / "xiaoqing.psd"}: {len(layers)} 层，{canvas[0]} × {canvas[1]}')


if __name__ == '__main__':

    # 1. 配置
    edition = sys.argv[1]                                # 版本：standard / chibi / standard-summer / chibi-summer
    step    = sys.argv[2] if len(sys.argv) > 2 else ''   # frames 只写参考取景图
    art     = ROOT / 'local' / 'psd' / edition
    meta    = ROOT / 'live2d' / 'art-meta' / edition
    gen     = art / 'gen'
    spec    = json.loads((meta / 'parts.json').read_text(encoding='utf-8'))
    canvas  = tuple(spec['canvas'])                      # 画布 (宽, 高)

    if 'base' in spec:
        build_variant(edition, art, gen, spec, canvas)
        sys.exit()

    scale = spec['canvas_scale']                         # 每个母图像素对应的画布像素数

    # 2. 生图输入稿：取景框裁出的中性稿和设定图参考格
    if step == 'frames':
        gen.mkdir(parents=True, exist_ok=True)
        for name in spec['framings']:
            Image.fromarray(frame_image(spec, art, name)).save(gen / f'frame_{name}.png')
        for name, design in spec['design'].items():
            raw  = SHEETS_RAW / edition / design['sheet']
            src  = raw if raw.is_file() else (SHEETS_WEBP / edition / design['sheet']).with_suffix('.webp')
            crop = Image.open(src).convert('RGB').crop(design['box'])
            crop.resize((crop.width * design['scale'], crop.height * design['scale']), Image.LANCZOS).save(gen / f'design_{name}.png')
        sys.exit()

    # 3. 取景输入稿到画布的变换：画布像素 ÷ scale 得母图像素，减去取景框左上角再乘取景的放大倍数；
    #    images 是各图去底后的 RGBA，matrices 是画布像素到该图像素的 3×3 矩阵
    images, matrices, tables = {}, {}, {}
    for name, framing in spec['framings'].items():
        x0, y0, x1, y1 = framing['box']
        zoom           = np.array(framing['size']) / [x1 - x0, y1 - y0]  # 每个母图像素对应的取景像素数 (x, y)
        images[name]   = key(frame_image(spec, art, name))
        matrices[name] = np.array([[zoom[0] / scale, 0, -x0 * zoom[0]], [0, zoom[1] / scale, -y0 * zoom[1]], [0, 0, 1]])

    # 4. 重描稿和姿态/表情稿逐张配准到所依据的图（parts.json 里依据的图排在前面）；tables 是各图对所依据的图的校色表
    for name, drawing in spec['drawings'].items():
        images[name]            = key(np.asarray(Image.open(gen / drawing['file']).convert('RGB')))
        transform, tables[name] = register(images[name], images[drawing['on']])
        matrices[name]          = transform @ matrices[drawing['on']]
        print(f'{name}: {drawing["file"]} → {drawing["on"]}')

    # 5. 分离稿配准、校色、摆放、重采样到画布、分左右；palette 是把颜色调向人设配色的表，built 是各件的 uint8 RGBA
    palette = palette_table(spec['palette_shift'])
    built   = {}
    for part in spec['parts']:
        if 'synth' in part:
            continue
        built[part['name']] = build_part(part, spec, gen, images, matrices, tables, palette, canvas)
        print(f'{part["name"]}: {part["file"]} → {part["on"]}')

    # 5b. 程序化合成件（柔和底腮红、星星眼高光、弯月笑眼、副本、指点起势、看书拆分）：所有普通件就位后统一生成
    read_parts = None
    if 'read_split' in spec:
        rs         = spec['read_split']
        read_raw   = build_part(rs, spec, gen, images, matrices, tables, palette, canvas)
        read_parts = split_read(read_raw, rs['spine_x'], rs['book_poly'], rs['hand_boxes'])
    for part in spec['parts']:
        if 'synth' not in part:
            continue
        kind = part['synth']
        if kind == 'blush_soft':
            s                   = part['side']
            built[part['name']] = synth_blush_soft(built['face'], built[f'eye_white_{s}'], built[f'blush_{s}'], s)
        elif kind == 'eye_star':
            s                   = part['side']
            built[part['name']] = synth_eye_star(built[f'iris_{s}'], s)
        elif kind == 'eye_smile':
            s                   = part['side']
            built[part['name']] = synth_eye_smile(built[f'eye_white_{s}'], built[f'lash_upper_{s}'], s)
        elif kind == 'copy':
            built[part['name']] = built[part['source']].copy()
        elif kind == 'point_mid':
            built[part['name']] = synth_point_mid(built['forearm_r_side'], built['point_hand'], part['cuff_line'],
                                                  part['hand_pivot'], part['hand_target'], part['hand_rot'], part['hand_scale'], part['ink'])
        elif kind == 'read_split':
            built[part['name']] = read_parts[part['slot']]
        else:
            raise ValueError(f'未知合成件类型：{part["name"]} ({kind})')
        print(f'{part["name"]}: synth {kind}')

    # 6. 带 cover 的件（眼白）垫到所盖的件（虹膜）下面；带 floor 的件（眼白、虹膜）在 floor 件（下睫毛）实心的那些列里截到它的最低实心行，
    #    睫毛随下睑上抬时下面不露出眼白和虹膜；再查所盖的件 alpha 超过 COVER_ALPHA、下面眼白不全实的像素数（应为 0），出复核图
    visible = [part['name'] for part in spec['parts'] if not part.get('hidden')]  # 默认显示的件，从下往上
    for part in spec['parts']:
        if 'cover' not in part:
            continue
        below = Image.new('RGBA', canvas, (0, 0, 0, 0))
        for name in visible[:visible.index(part['name'])]:
            below.alpha_composite(Image.fromarray(built[name]))
        built[part['name']] = cover(built[part['name']], [built[name] for name in part['cover']], [built[name] for name in part.get('under', [])], np.asarray(below)[..., :3])
    for part in spec['parts']:
        if 'floor' not in part:
            continue
        solid  = built[part['floor']][..., 3] > 127
        bottom = np.where(solid.any(0), solid.shape[0] - 1 - np.argmax(solid[::-1], 0), solid.shape[0])  # 每列 floor 件最低的实心行，没有它的列不截
        built[part['name']][np.arange(solid.shape[0])[:, None] > bottom, 3] = 0
    for part in spec['parts']:
        if 'cover' not in part:
            continue
        for name in part['cover']:
            outside = int(((built[name][..., 3] > COVER_ALPHA) & (built[part['name']][..., 3] < 255)).sum())
            print(f'{name} 在 {part["name"]} 外或下面不全实：{outside} 像素')
    review = ROOT / 'work' / f'art-{edition}' / 'review'
    review.mkdir(parents=True, exist_ok=True)
    cover_sheet(spec, built).save(review / 'eyes.png')

    # 7. 写载入 PSD
    layers = [(part['name'], built[part['name']], part.get('hidden', False)) for part in spec['parts']]
    write_psd(art / 'xiaoqing.psd', layers, canvas)
    print(f'{art / "xiaoqing.psd"}: {len(layers)} 层，{canvas[0]} × {canvas[1]}')


# fmt: on
