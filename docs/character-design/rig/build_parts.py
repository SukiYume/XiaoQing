# fmt: off

# 分件素材：把原稿去底、配准到统一画布，直接写出 Cubism 载入 PSD（art/<版本>/xiaoqing.psd）。
#   1. frames 步骤：按 parts.json 的取景框把高清中性稿裁成生图输入稿 gen/frame_<取景>.png，
#      把设定图上的参考格裁成 gen/design_<名>.png，供重新绘制单件时参考。
#   2. 去底：绿色超出量 G - max(R, B) 给出 alpha（件上的 key_solid 调高算全实的上限），边缘按“绿底 → 最近的前景色”重求 alpha，
#      透明和边缘像素的颜色取最近的前景色。
#   3. 配准：每张生成图用 ECC 配准到它所依据的图（取景输入稿、重描稿或姿态/表情稿），同时按颜色分格求校色表；
#      逐级连乘到取景输入稿，再由取景框映射到画布；颜色按 palette_shift 调向人设配色。
#      按 parts.json 的 placements 把件挪到人设比例的位置（缩放、转动、平移，手臂从肩头往下弯过去），重采样到画布。
#   4. 成对画在一张图里的件（双眼、双眉、双腿……）在两半之间最空的竖线处分成画面左右两件；
#      按 parts.json 的 erase 擦掉指定多边形（手臂肩盖在平涂衣料里收口的地方），边缘羽化；cut 的多边形只抗锯齿地切掉；
#      带 backing 的件在多边形里垫一层平涂底色；带 outline 的件沿剪影描一圈描线；
#      带 elbow 的手臂件在肘部切成上臂或前臂，前臂补圆头与外圈描边；带 soften 的件化开成柔边；删掉孤立淡碎块并压回偏绿振铃。
#   5. 带 cover 的件（眼白）垫到虹膜和睫毛下面；带 floor 的件截到下睫毛实心底沿；打印虹膜露出的像素数，写出 PSD。
# 输出：art/<版本>/xiaoqing.psd；work/art-<版本>/review/eyes.png（垫底复核图）。
# 运行：python rig/build_parts.py <版本>           # 生成载入 PSD
#       python rig/build_parts.py <版本> frames    # 裁出参考取景图

import sys, json, struct
from pathlib import Path

import numpy as np
import cv2
from scipy.ndimage import binary_fill_holes, map_coordinates

from PIL import Image

ROOT   = Path(__file__).resolve().parent.parent
SHEETS = ROOT / 'reference'

KEY_SOLID      = 0      # 绿色超出量不超过此值的像素完全不透明（人物配色本身的超出量不大于 0）
KEY_CLEAR      = 200    # 绿色超出量达到此值的像素完全透明（GPT 的绿底约为 247）
EDGE_WIDTH     = 4      # 离不透明区不超过此距离（生成图像素）的边缘像素按最近的前景色重求 alpha
AGREE          = 40     # 配准只计入两图颜色相差（0–255）小于此值的像素，排除补画和改动的地方
MIN_PIXELS     = 300    # 计入的像素少于此数时不配准，沿用所依据的图的位置
LARGE_PART     = 20000  # 计入的像素多于此数的大件才配仿射，其余只配平移
COLOR_BINS     = 8      # 校色表每个通道分的格数
MIN_BIN        = 200    # 校色表一格至少要有的计入像素数，少于此数的格不校正
MAX_SKEW       = 0.02   # 仿射的线性部分与单位矩阵逐项相差不超过此值才采用（GPT 改图的缩放漂移约 0.5%）
SPECK          = 24     # 画布上面积小于此值（像素）的孤立碎块删掉
FEATHER        = 6      # 擦除多边形边缘的羽化宽度（高斯 sigma，画布像素）
CUT_FEATHER    = 1      # 切口多边形边缘的羽化宽度（高斯 sigma，画布像素）；切口贴着手腕和袖口描线，只需抗锯齿
OVER_LIGHT     = 190    # 带 over 的衬底盖过亮度（0–255）高于此值的像素，再亮 OVER_RAMP 全盖；指缝的深色描线和粉色折痕更暗，留着
OVER_RAMP      = 20
ELBOW_FEATHER  = 0.11   # 上臂切口羽化的宽度（圆头半径的比例：标准版约 10、Q 版约 13 像素）
ELBOW_BLEND    = 0.5    # 前臂原画在切线以上渐隐到圆头里的宽度（圆头半径的比例，件的 elbow 项可另给 blend）；比上臂羽化宽，静止拼合仍几乎是原画
PALETTE_BINS   = 16     # 调色表每个通道分的格数
PALETTE_SIGMA  = 20     # 调色表里颜色影响范围（高斯 sigma，0–255）
SHEET_COVER    = 2      # 垫底复核图的放大倍数
COVER_MARGIN   = 6      # 垫底的件在凸包外再扩出的宽度（画布像素），给眼珠转动留余量
COVER_ALPHA    = 10     # 所盖的件 alpha 超过此值（0–255）的像素都要垫全实，包括描线外的淡边
COVER_RIM      = 2      # 垫全实的范围在这些像素外再扩出的宽度（画布像素）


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
    if place is None: return np.stack([xs, ys])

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
    if agree.sum() < MIN_PIXELS: return scale, table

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
        if np.abs(fitted[:, :2] - np.eye(2)).max() > MAX_SKEW: break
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
        if not row[a]: continue
        while a > 0 and row[a - 1]: a -= 1
        while b < len(row) - 1 and row[b + 1]: b += 1
        lo[i], hi[i] = us[a], us[b]
    lo, hi = (np.convolve(np.pad(v, 2, mode='edge'), np.ones(5) / 5, 'valid') for v in (lo, hi))

    # 2. 轮廓：切线处的差 (±r 减切线处轮廓) 按 1 - s / r 挪过去，圆头在 s 处的半宽 chord（圆的半弦，切线以上再按 flare 收），
    #    目标轮廓 lo2 = min(挪后, -chord)、hi2 = max(挪后, chord)；输出点 (s, u) 取原图沿切线 lo + (u - lo2)(hi - lo) / (hi2 - lo2) 处；
    #    取样范围以外原样
    shift    = np.clip(1 - ks / r, 0, 1)
    chord    = np.minimum(np.sqrt(np.maximum(r ** 2 - ks ** 2, 0)), r + flare * np.minimum(ks, 0))
    lo2, hi2 = np.minimum(lo - (r + lo[ks == 0]) * shift, -chord), np.maximum(hi + (r - hi[ks == 0]) * shift, chord)
    at       = lambda v: np.interp(s, ks, v)
    src_u    = np.where((s >= ks[0]) & (s <= r), at(lo) + (u - at(lo2)) * (at(hi) - at(lo)) / (at(hi2) - at(lo2)), u)
    rgba     = cv2.remap(rgba, (P[0] + s * n[0] + src_u * t[0]).astype(np.float32), (P[1] + s * n[1] + src_u * t[1]).astype(np.float32),
                         cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0)

    # 3. 圆头：袖子底色取切线以下 r 内不透明像素亮度 40–90 百分位的中位色，描线色取最暗 1.5% 的中位色（描线只占袖子两侧一窄条，取多了会混进深色的褶）；描线粗细：切线以下 r 内
    #    每行两侧从轮廓往里数，比“往里 30 像素内最暗处”和“再往里 30 像素的中位亮度”的中间值暗的像素数，取中位数
    near   = (s >= 0) & (s <= r) & (np.abs(u) < r) & (rgba[..., 3] > 0.95)
    pixels = rgba[near][:, :3]; bright = pixels.mean(-1)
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
    if columns[cut] > 0: print(f'  {side}: 两半在 x={cut} 处相连，从这里切开')

    rgba = rgba.copy()
    if side == 'l': rgba[:, cut:, 3] = 0
    else:           rgba[:, :cut, 3] = 0

    return rgba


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
    hull  = cv2.dilate(hull, np.ones((2 * COVER_MARGIN + 1,) * 2, np.uint8))
    hide  = np.maximum.reduce(rims + [other[..., 3] for other in under])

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
            for name in shown: comp.alpha_composite(Image.fromarray(built[name]))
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
        record   += b''.join(struct.pack('>hI', c, len(data)) for c, data in zip((0, 1, 2, -1), channels))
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
        for c in range(4): out.write(np.ascontiguousarray(merged[..., c]).tobytes())


if __name__ == '__main__':

    # 1. 配置
    edition = sys.argv[1]                                # 版本：standard 或 chibi
    step    = sys.argv[2] if len(sys.argv) > 2 else ''   # frames 只写参考取景图
    art     = ROOT / 'art' / edition
    gen     = art / 'gen'
    spec    = json.loads((art / 'parts.json').read_text(encoding='utf-8'))
    scale   = spec['canvas_scale']                       # 每个母图像素对应的画布像素数
    canvas  = tuple(spec['canvas'])                      # 画布 (宽, 高)

    # 2. 生图输入稿：取景框裁出的中性稿和设定图参考格
    if step == 'frames':
        for name in spec['framings']:
            Image.fromarray(frame_image(spec, art, name)).save(gen / f'frame_{name}.png')
        for name, design in spec['design'].items():
            crop = Image.open(SHEETS / edition / design['sheet']).convert('RGB').crop(design['box'])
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
        iso              = key(np.asarray(Image.open(gen / part['file']).convert('RGB')), part.get('key_solid', KEY_SOLID))
        transform, table = register(iso, images[part['on']])
        iso              = recolor(iso, table)

        # 逐级套上所依据的图的校色表，颜色一直拉回到取景输入稿（中性稿），再调向人设配色；件自己的 palette_shift 只调这一件
        on = part['on']
        while on in spec['drawings']:
            iso = recolor(iso, tables[on])
            on  = spec['drawings'][on]['on']
        iso = recolor(iso, palette)
        if 'palette_shift' in part: iso = recolor(iso, palette_table(part['palette_shift']))

        # 摆放后画布上每个像素在画出来时的位置，重采样和擦除多边形都按它取
        place  = spec['placements'][part['place']] if 'place' in part else None
        points = drawn_points(place, canvas)

        # 重采样到画布、分左右、擦掉和切掉指定多边形、垫衬底、删碎块；人物配色里没有偏绿的颜色，重采样振铃让描线带出的一点绿压回 max(R, B)
        rgba         = to_canvas(iso, transform @ matrices[part['on']], points)
        rgba         = keep_side(rgba, part['side']) if 'side' in part else rgba
        for mask in part.get('erase', []): rgba = erase(rgba, spec['masks'][mask], points, FEATHER)
        for mask in part.get('cut', []):   rgba = erase(rgba, spec['masks'][mask], points, CUT_FEATHER)
        if 'backing' in part: rgba = backing(rgba, spec['masks'][part['backing']['mask']], part['backing']['color'], points, part['backing'].get('over', False))
        if 'outline' in part: rgba = outline(rgba)
        for joint in part.get('elbow', []): rgba = elbow(rgba, spec['elbows'][joint['side']], joint['keep'], joint.get('turn', 0), joint.get('blend', ELBOW_BLEND))

        # 柔边的件（淡红晕）分离成单色实心形状：整件取不透明像素的中位色（形状边上绿底混出的偏黄像素不算），alpha 化开成柔边
        if 'soften' in part:
            rgba[..., :3] = np.median(rgba[rgba[..., 3] > 0.99][:, :3], axis=0)
            rgba[..., 3]  = cv2.GaussianBlur(rgba[..., 3], (0, 0), part['soften'])

        rgba         = drop_specks(rgba)
        rgba[..., 1] = np.minimum(rgba[..., 1], rgba[..., [0, 2]].max(-1))

        built[part['name']] = (rgba * 255).round().astype(np.uint8)
        print(f'{part["name"]}: {part["file"]} → {part["on"]}')

    # 6. 带 cover 的件（眼白）垫到所盖的件（虹膜）下面；带 floor 的件（眼白、虹膜）在 floor 件（下睫毛）实心的那些列里截到它的最低实心行，
    #    睫毛随下睑上抬时下面不露出眼白和虹膜；再查所盖的件 alpha 超过 COVER_ALPHA、下面眼白不全实的像素数（应为 0），出复核图
    visible = [part['name'] for part in spec['parts'] if not part.get('hidden')]  # 默认显示的件，从下往上
    for part in spec['parts']:
        if 'cover' not in part: continue
        below = Image.new('RGBA', canvas, (0, 0, 0, 0))
        for name in visible[:visible.index(part['name'])]: below.alpha_composite(Image.fromarray(built[name]))
        built[part['name']] = cover(built[part['name']], [built[name] for name in part['cover']], [built[name] for name in part.get('under', [])], np.asarray(below)[..., :3])
    for part in spec['parts']:
        if 'floor' not in part: continue
        solid  = built[part['floor']][..., 3] > 127
        bottom = np.where(solid.any(0), solid.shape[0] - 1 - np.argmax(solid[::-1], 0), solid.shape[0])  # 每列 floor 件最低的实心行，没有它的列不截
        built[part['name']][np.arange(solid.shape[0])[:, None] > bottom, 3] = 0
    for part in spec['parts']:
        if 'cover' not in part: continue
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
