# fmt: off

# 绑定几何：把画布像素坐标的点按参数值移到关键形位置。
#   每个动作函数输入 (N, 2) 的画布坐标 points（y 向下）和归一化参数值 t（参数值除以该侧端点的绝对值，
#   落在 -1..1 或 0..1；睁眼这类默认值不为 0 的参数除以默认值，1 为静止），返回新的 (N, 2) 坐标。
#   rig.py 按版本数据里每个对象列出的动作依次调用它们（数据里的 fn 就是这里的函数名），再把结果换到父变形器的
#   局部坐标。另有三个由贴图 alpha 出发的函数：grid_mesh 给部件铺网格，eye_lines 求眼睑线，centreline 求闭合线的
#   中线；heading 量前臂画稿的朝向，aim 不移动点，给前臂旋转变形器算角度。
# 输入的锚点、半径和位移量都是画布像素，换一份数据不用改这里。

import numpy as np

WIDE_LOWER = 0.08  # 睁大时下睑下降量与上睑抬高量之比（保持虹膜贴着下睑，避免露底白眼显呆）
FLATTEN    = 0.80  # 上睑落下时睑弧变平的次方：保持柔和自然弧度，避免半闭眼被压成僵直死鱼眼横杠
LOWER_LAG  = 3.5   # 下睑上抬的次方：先轻缓抬起，随上睑落下自然接拢，过渡顺滑
LASH_SLOPE = 0.5   # 上睫毛贴眼下沿的下落量从中段往内眼角每像素最多减少这么多（像素/像素）：内眼角的眼白很矮、上睑落到下睑就停，
                   # 不限时那几列的下落量在几像素里骤减，睫毛尖被斜拉出细丝；眼白上沿跟着压下，不从睫毛上面露出来
MESH_MARGIN = 2    # 网格格子离不透明像素这么近（像素）就保留
ALPHA_FLOOR = 10   # alpha 高于它（0..255）算不透明
OPAQUE      = 250  # alpha 不低于它算完全不透明（虹膜剪贴到眼白，眼白要在这个程度以上虹膜才不变淡）


# 网格：贴图矩形内间距 spacing 像素的规则网格，碰到不透明像素（含 MESH_MARGIN 外扩）的格子保留，每格两个三角形；
# 分开的几块都覆盖到，网格不出贴图矩形
#   alpha   : (H, W) 贴图的 alpha，0..255
#   origin  : 贴图左上角的画布坐标
#   spacing : 网格间距，像素；要沿线弯曲的部件（睫毛、嘴线）取小值
#   return  : (positions (N, 2) 画布坐标, indices (3M,) 三角形的顶点序号)
def grid_mesh(alpha, origin, spacing):

    h, w      = alpha.shape
    xs, ys    = np.unique(np.r_[np.arange(0, w, spacing), w]), np.unique(np.r_[np.arange(0, h, spacing), h])
    solid     = alpha > ALPHA_FLOOR
    vertex    = {}  # (列号, 行号) → 顶点序号
    triangles = []
    for j in range(len(ys) - 1):
        for i in range(len(xs) - 1):
            if not solid[max(ys[j] - MESH_MARGIN, 0):ys[j + 1] + MESH_MARGIN, max(xs[i] - MESH_MARGIN, 0):xs[i + 1] + MESH_MARGIN].any():
                continue
            a          = vertex.setdefault((i, j), len(vertex))
            b          = vertex.setdefault((i + 1, j), len(vertex))
            c          = vertex.setdefault((i, j + 1), len(vertex))
            d          = vertex.setdefault((i + 1, j + 1), len(vertex))
            triangles += [a, b, d, a, d, c]
    positions = np.array([[xs[i], ys[j]] for i, j in vertex], float) + origin

    return positions, np.array(triangles)


# 沿 root→tip 方向的权重：投影在 root 处为 0、tip 处为 1，两端之外截断，返回 (N,)
def ramp(points, root, tip):

    axis = np.subtract(tip, root, dtype=float)

    return np.clip((points - root) @ axis / (axis @ axis), 0, 1)


# 椭球转头：点按椭球表面深度加 depth 绕竖轴转 yaw·x 度、绕横轴转 pitch·y 度，再正交投影回画面
#   center    : 椭球中心（画布像素）
#   radius    : [rx, ry, rz] 椭球半径（像素），scale 统一放大，头发层用比脸大的椭球
#   depth     : 相对椭球表面的深度，单位 rz；正值在表面前，负值在后（后发）
#   x, y      : ParamAngleX/Y 这类参数的归一化值，正值朝画面右、朝上
#   root, tip : 可选的衰减方向，位移乘 ramp（身体从腰到胸逐渐转动）
#   chin_z    : 纵向深度半径缩放（>1 时下巴保持前凸深度，转头时随口眼同步横向移动，不滞留发平）
#   taper     : 下半脸 3/4 侧面收颊系数（0 关闭；正值在横向转头时轻收远侧脸颊与下颌角，避免圆脸发方显胖）
#   return    : 转动后的 (N, 2) 画布坐标
def turn(points, x, y, center, radius, depth, yaw, pitch, scale=1.0, root=None, tip=None, chin_z=1.0, taper=0.0):

    rx, ry, rz = np.multiply(radius, scale)
    X, Y       = (points - center).T
    Z          = rz * (np.sqrt(np.clip(1 - (X / rx) ** 2 - (Y / (ry * chin_z)) ** 2, 0, None)) + depth)
    a, b       = np.radians(yaw * x), np.radians(pitch * y)

    # 先绕竖轴（转向左右），再绕横轴（抬头低头，画面 y 向下所以抬头是减）
    X1 = X * np.cos(a) + Z * np.sin(a)
    Z1 = -X * np.sin(a) + Z * np.cos(a)
    Y2 = Y * np.cos(b) - Z1 * np.sin(b)

    # 3/4 侧面收颊：下半脸在横向转头时远侧脸颊向内微收并略提、近侧下颌轻收，保持柔和的 3/4 轮廓
    if taper and x != 0:
        side = np.sign(x)
        u, v = X / rx, np.clip(Y / ry, 0, 1)
        far  = np.clip(u * side, 0, 1)
        near = np.clip(-u * side, 0, 1)
        s    = abs(x)
        X1   = X1 - side * rx * taper * s * (far ** 1.5 * v ** 1.3 - 0.45 * near ** 1.6 * v ** 1.6)
        Y2   = Y2 - ry * taper * s * (0.28 * far ** 1.5 * v ** 1.5 + 0.15 * near ** 1.6 * v ** 1.8)

    moved  = center + np.stack([X1, Y2], axis=1) - points
    weight = 1.0 if root is None else ramp(points, root, tip)[:, None]

    return points + moved * weight


# 呼吸：沿 root→tip 逐渐抬高，tip 一侧上移 amount 像素
def lift(points, t, root, tip, amount):

    return points - np.outer(ramp(points, root, tip) * amount * t, [0, 1])


# 摆动：垂直于 root→tip 方向平移，根部不动、梢部移 amount 像素，权重按 ramp 的 power 次方增长
def sway(points, t, root, tip, amount, power=2.0):

    axis = np.subtract(tip, root, dtype=float)
    side = np.array([axis[1], -axis[0]]) / np.hypot(*axis)  # 竖直下垂时指向画面右

    return points + np.outer(ramp(points, root, tip) ** power * amount * t, side)


# 平移：t=±1 时移 (dx, dy) 像素
def shift(points, t, dx=0.0, dy=0.0):

    return points + np.array([dx, dy]) * t


# 0..1 的平滑阶梯，两端斜率为 0
def smoothstep(u):

    return u * u * (3 - 2 * u)


# 每个点绕 pivot 转各自的角度 a（弧度，标量或逐点数组；画面上正角度为顺时针）
def rotated(points, pivot, a):

    d = points - pivot

    return pivot + np.stack([d[:, 0] * np.cos(a) - d[:, 1] * np.sin(a), d[:, 0] * np.sin(a) + d[:, 1] * np.cos(a)], axis=1)


# 绕 pivot 转 angle·t 度；pivot 缺省时取这些点的包围盒中心
def spin(points, t, angle, pivot=None):

    pivot = (points.min(axis=0) + points.max(axis=0)) / 2 if pivot is None else np.asarray(pivot, float)

    return rotated(points, pivot, np.radians(angle * t))


# 手臂动作的权重：离最近的肩头顶点（tops）hold 像素以内为 0，到 reach 像素平滑增到 1——肩头顶的轮廓留在原处接着躯干，
# 不随手臂动出双线或尖角
def held(points, tops, hold, reach):

    near = np.min([np.hypot(*(points - top).T) for top in tops], axis=0)

    return smoothstep(np.clip((near - hold) / (reach - hold), 0, 1))


# 手臂绕肩关节摆：点绕 pivot 转 angle·t·held 度；angle 也可写为 [负向度, 正向度] 支持非对称内收上限
def swing(points, t, angle, pivot, tops, hold, reach):

    deg = (angle[0] if t < 0 else angle[1]) if isinstance(angle, (list, tuple)) else angle

    return rotated(points, pivot, np.radians(deg * t * held(points, tops, hold, reach)))


# 一张前臂画稿的朝向：肘→腕的方向，度，0 朝下、朝画面右为正，落在 ±180 内
#   arm : {elbow, wrist} 锚点（画布像素）
def heading(arm):

    return np.degrees(np.arctan2(*np.subtract(arm['wrist'], arm['elbow'])))


# 前臂对准：一张前臂画稿整件绕肘转到参数给的朝向，返回它的旋转变形器的角度（度，画面上顺时针为正）。
#   value : 前臂参数的原值——前臂相对垂手前臂的朝向角，度，画面上逆时针为正（前臂尖朝画面右转）
#   rest  : 垂手前臂的 {elbow, wrist} 锚点；drawn : 这张画稿的 {elbow, wrist} 锚点
# 画稿朝向与垂手朝向之差取在 ±180 度内，参数等于这个差时画稿按原样显示
def aim(value, rest, drawn):

    offset = (heading(drawn) - heading(rest) + 180) % 360 - 180

    return offset - value


# 布尔掩码裁到有内容的范围，左上角跟着挪
def trim_mask(bits, origin):

    rows, cols = np.flatnonzero(bits.any(axis=1)), np.flatnonzero(bits.any(axis=0))

    return bits[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1], np.asarray(origin, float) + [cols[0], rows[0]]


# 提取 alpha > 128 的有效列及其每列首尾行号（用于眼白与上睫毛轮廓采样）
def opaque_span(alpha):

    cols  = np.flatnonzero((alpha > 128).any(axis=0))
    rows  = alpha[:, cols] > 128
    first = rows.argmax(axis=0)
    last  = len(rows) - rows[::-1].argmax(axis=0)

    return cols, first, last


# 眼睑线：每列眼白的上沿 top、下沿 bottom；画好的闭眼件每列按 alpha 加权的中心线 closed，以及其中段水平高度
# line（取水平高度避免拟合斜线导致中性半闭眼呈内低外高斜眼）；若传入笑眼件 smile，则同样提取其上拱中心线 smile_arc，
# 让笑眼闭眼时上下睑直接沿上拱弧收拢，不在半闭态压平后曲率反转。
# closed、line 与 smile_arc 在眼白上都限制在该列眼白的上下沿之间。另在上睫毛各列上求贴眼下沿 edge、高度 height、
# 中段粗细 band 及不受眼白限制的 closed / line / smile_arc。
# 视线用的两张掩码也在这里取：虹膜（alpha > ALPHA_FLOOR）和眼白完全不透明的范围（alpha ≥ OPAQUE）
#   white, closed, lash, iris, smile : 各自的 (贴图 alpha 0..255, 左上角的画布坐标)；smile 可选
#   return                           : dict，含眼白各列曲线、lash 曲线及 iris/sclera 掩码
def eye_lines(white, closed, lash, iris, smile=None):

    (white_alpha, white_origin), (closed_alpha, closed_origin), (lash_alpha, lash_origin) = white, closed, lash
    cols, first, last = opaque_span(white_alpha)
    top               = white_origin[1] + first
    bottom            = white_origin[1] + last
    x                 = white_origin[0] + cols + 0.5

    weight = closed_alpha.astype(float)
    filled = np.flatnonzero(weight.sum(axis=0) > 0)
    center = closed_origin[1] + (weight[:, filled] * np.arange(len(weight))[:, None]).sum(axis=0) / weight[:, filled].sum(axis=0)
    arc_x  = closed_origin[0] + filled + 0.5
    middle = slice(int(0.15 * len(filled)), int(0.85 * len(filled)))
    level  = float(np.median(center[middle]))  # 水平合眼高度，避免半闭眼带出斜眼感

    lash_cols, lash_first, lash_last = opaque_span(lash_alpha)
    lash_x                           = lash_origin[0] + lash_cols + 0.5
    height                           = lash_last - lash_first
    band                             = np.median(height[len(height) // 4: 3 * len(height) // 4])
    lash_out                         = {'x': lash_x, 'edge': lash_origin[1] + lash_last, 'height': height, 'band': band,
                                        'closed': np.interp(lash_x, arc_x, center), 'line': np.full_like(lash_x, level)}

    if smile is not None:
        s_alpha, s_origin = smile
        s_w               = s_alpha.astype(float)
        s_filled          = np.flatnonzero(s_w.sum(axis=0) > 0)
        s_center          = s_origin[1] + (s_w[:, s_filled] * np.arange(len(s_w))[:, None]).sum(axis=0) / s_w[:, s_filled].sum(axis=0)
        s_x               = s_origin[0] + s_filled + 0.5
        smile_white       = np.clip(np.interp(x, s_x, s_center), top, bottom)
        lash_out['smile'] = np.interp(lash_x, s_x, s_center)
    else:
        smile_white       = np.clip(np.interp(x, arc_x, center), top, bottom)
        lash_out['smile'] = lash_out['closed']

    return {'x': x, 'top': top, 'bottom': bottom, 'closed': np.clip(np.interp(x, arc_x, center), top, bottom),
            'line': np.clip(np.full_like(x, level), top, bottom), 'smile': smile_white, 'lash': lash_out,
            'iris': trim_mask(iris[0] > ALPHA_FLOOR, iris[1]), 'sclera': trim_mask(white_alpha >= OPAQUE, white_origin)}


# 计算某条眼线集合在当前笑眼程度 smile_t 与合眼收弧比例 bend 下的目标合眼曲线
def lid_shut(lines, smile_t, bend):

    mid = lines['line'] + smile_t * (lines['smile'] - lines['line'])
    end = lines['closed'] + smile_t * (lines['smile'] - lines['closed'])

    return mid + bend * (end - mid)


# 眨眼、睁大、笑眼下睑弧与睑的倾斜：eye 是 eye_lines 的结果加上 switch、flat、wide、tilt 四项设置和 inner（内眼角在 x 的
# 哪一侧，+1 / -1）；t 为睁眼程度（1 为静止），tilt_t 为倾斜 -1..1，smile_t 为笑眼程度 0..1
#   1 → flat      ：上睑整体落向目标合眼线（中性时为水平线 line，smile_t > 0 时平滑过渡到上拱笑眼弧 smile），
#                   避免笑眼闭眼途经平直死鱼眼再突然翻转；下睑平滑抬起，两睑在 flat 时合在一起
#   flat → switch ：合着的两睑继续平滑收成最终闭眼弧 / 笑眼弧，之后无跳变地换上对应闭眼件
#   t > 1         ：睁大，上睑每多 1 抬高 wide 倍该列的开口高度，下睑略降
#   tilt_t        ：上睑一侧压低 tilt 倍眼高：正值压内眼角（生气），负值压外眼角（难过）；闭着时没有效果
#   smile_t       ：睁着时下睑柔和圆润上拱（最多抬高 0.16 倍眼高，圆肩无折角）；闭眼时上下睑同步收向笑眼弧
#   role          ：'white' 裁在眼白开口内，'upper' 随上睑移动，'lower' 随下睑移动
def lid(points, t, tilt_t, eye, role, smile_t=0.0):

    x, top, bottom = eye['x'], eye['top'], eye['bottom']
    bend           = min(max((eye['flat'] - t) / (eye['flat'] - eye['switch']), 0), 1)
    # 笑眼程度 > 0 时把合眼目标线平滑推向上拱笑眼弧，消除半闭死鱼眼与换件曲率反转
    line = eye['line'] + smile_t * (eye['smile'] - eye['line'])

    if t >= 1:
        height = bottom - top  # 每列按自己的开口高度张开，眼角不被拉成竖条
        upper  = top - (t - 1) * eye['wide'] * height
        lower  = bottom + (t - 1) * eye['wide'] * height * WIDE_LOWER
    elif t >= eye['flat']:
        k     = ((1 - t) / (1 - eye['flat'])) ** 1.15
        arch  = top - line                                       # 睁眼弧离目标合眼线的高度（负值在上）
        level = arch[len(arch) // 4: 3 * len(arch) // 4].mean()  # 其中段的平均：整体下落的部分
        upper = np.maximum(line + (1 - k) * level + (1 - k) ** FLATTEN * (arch - level), top)
        lower = bottom + (k ** (2.2 if smile_t > 0.3 else LOWER_LAG)) * (line - bottom)
    else:
        upper = lower = lid_shut(eye, smile_t, bend)

    side  = (x - x.min()) / (x.max() - x.min())
    side  = side if eye['inner'] > 0 else 1 - side       # 外眼角 0 .. 内眼角 1
    upper = upper + eye['tilt'] * (bottom - top).max() * (tilt_t * side if tilt_t > 0 else -tilt_t * (1 - side))
    upper = np.minimum(upper, lower)
    if smile_t > 0 and t > eye['flat']:
        open_k = min((t - eye['flat']) / (1.0 - eye['flat']), 1.0)
        # 宽肩正弦弧（0.85 次方）保证下眼睑圆润托起、不折出斜切尖角
        lower  = np.maximum(lower - smile_t * open_k * 0.16 * (bottom - top).max() * (np.sin(np.pi * side) ** 0.85), upper + 2.0)

    # 上睫毛各列贴眼下沿的下落量 fall：睁着时随上睑，合上的过程中渐渐落到睫毛自己的合眼线 / 笑眼弧上
    lash     = eye['lash']
    lx       = lash['x']
    closing  = min(max((1 - t) / (1 - eye['flat']), 0), 1)
    upper_l  = np.interp(lx, x, upper)
    shut_at  = upper_l + lid_shut(lash, smile_t, bend) - np.interp(lx, x, lid_shut(eye, smile_t, bend))
    fall     = (1 - closing) * (upper_l - np.interp(lx, x, top)) + closing * (shut_at - lash['edge'])

    # 负倾斜（难过/困）时外眼尾超出的睫毛尖同步平滑下垂，避免末尾向上反折成小钩
    if tilt_t < 0:
        outer = np.clip((x.min() - lx) if eye['inner'] > 0 else (lx - x.max()), 0, None)
        fall  = fall + (-tilt_t) * outer * 0.35

    # 从中段往内眼角，fall 每像素最多减少 LASH_SLOPE；外眼角一半不动（那里睫毛尾的下落量本来就该小，见上面的收拢）。
    # order 把各列从外眼角排到内眼角，reach 在中段以内为正
    order       = np.argsort(lx * eye['inner'])
    reach       = LASH_SLOPE * ((lx[order] - x.mean()) * eye['inner']).clip(0)
    held        = np.maximum.accumulate(np.where(reach > 0, fall[order] + reach, -np.inf)) - reach
    fall[order] = np.where(reach > 0, held, fall[order])

    px             = points[:, 0]
    y              = points[:, 1]
    t0, b0, up, lo = np.interp(px, x, top), np.interp(px, x, bottom), np.interp(px, x, upper), np.interp(px, x, lower)
    if role == 'white':
        # 眼白上沿藏在上睫毛下沿上方 2 像素处，避免半闭眼时两条抗锯齿边之间透出浅色细缝
        up    = np.maximum(up, np.minimum(t0, np.interp(px, lx, lash['edge']) - 2.0) + np.interp(px, lx, fall))
        moved = up + (y - t0) / np.maximum(b0 - t0, 1) * (np.maximum(lo, up) - up)
    if role == 'lower':
        moved = y + lo - b0
    if role == 'upper':
        edge    = np.interp(px, lx, lash['edge'])
        squeeze = np.minimum(lash['band'] / np.interp(px, lx, lash['height']), 1)
        moved   = edge + np.interp(px, lx, fall) - (edge - y) * ((1 - closing) + closing * squeeze)

    return np.stack([px, moved], axis=1)


# 检查移动后的虹膜像素是否全部落在眼白完全不透明的范围里
def iris_fits(moved, sclera):

    white, corner = sclera
    col, row      = np.floor(moved - corner).astype(int).T
    inside        = (col >= 0) & (col < white.shape[1]) & (row >= 0) & (row < white.shape[0])

    return (inside & white[np.clip(row, 0, white.shape[0] - 1), np.clip(col, 0, white.shape[1] - 1)]).all()


# 视线：虹膜朝 (x·dx, y·dy) 平移并仅做轻度轴对齐透视收窄（横向最多 10%、纵向最多 6%，不做对角斜切），
# 二分求解留在眼白全不透明范围内的最大位移比例，消除对角视线时虹膜被斜拉成香蕉/平行四边形的畸变
#   x, y : ParamEyeBallX/Y 这类参数的归一化值；dx, dy 为 ±1 时的位移（像素，画布 y 向下）
#   eye  : eye_lines 的结果（用其中 iris 和 sclera 两张掩码）
def look(points, x, y, dx, dy, eye):

    move  = np.array([x * dx, y * dy], float)
    reach = np.hypot(*move)
    if reach == 0:
        return points

    bits, origin = eye['iris']
    rows, cols   = np.nonzero(bits)
    pixels       = origin + np.stack([cols, rows], axis=1) + 0.5
    center       = (pixels.min(axis=0) + pixels.max(axis=0)) / 2
    scale        = np.array([1.0 - 0.10 * abs(x), 1.0 - 0.06 * abs(y)])
    scaled_px    = center + (pixels - center) * scale

    low, high = 0.0, 1.0
    if not iris_fits(scaled_px + move * high, eye['sclera']):
        for _ in range(16):
            mid       = (low + high) / 2
            low, high = (mid, high) if iris_fits(scaled_px + move * mid, eye['sclera']) else (low, mid)
        high = low

    return center + (points - center) * scale + move * high


# 一条线状部件的中线：每一列不透明像素按 alpha 加权的竖中心，从左到右
#   alpha, origin : 贴图的 alpha (H, W) 和左上角的画布坐标
#   return        : (M, 2) 画布坐标，每个有不透明像素的列一个点（取像素中心）
def centreline(alpha, origin):

    a       = np.where(alpha > ALPHA_FLOOR, alpha, 0).astype(float)
    columns = np.nonzero(a.sum(axis=0))[0]
    rows    = np.arange(a.shape[0]) + 0.5

    return np.stack([columns + 0.5, rows @ a[:, columns] / a[:, columns].sum(axis=0)], axis=1) + origin


# 画好的 D 形嘴缩放：绕平的上缘中点，宽从 min_width 变到 max_width（轻微非线性让小口起步更灵动）、
# 高从 min_height 变到 max_height；平边从 start（画布 y，闭合线的高度）随张开平滑上移
def open_d(points, t, min_width, min_height, start, max_width=1.0, max_height=1.0):

    edge   = points[:, 1].min()
    middle = (points[:, 0].min() + points[:, 0].max()) / 2
    wide   = min_width + (max_width - min_width) * (t ** 0.85)
    tall   = min_height + (max_height - min_height) * t

    return np.stack([middle + (points[:, 0] - middle) * wide, start + (edge - start) * (t * max_height) + (points[:, 1] - edge) * tall], axis=1)


# 张嘴：t、f 是张嘴、嘴形参数的归一值，breaks = [hold, knee]。
#   knee 以上：open_d 缩放后再按张口度 t 与嘴形 f 变形（open_form），区分 A / I / U / E / O 五种圆润元音轮廓。
#   hold 以下：贴着闭合线张开。line 是此刻（同一嘴形下）闭合线的中线，从左到右；张口画稿不透明框 box 的每一列按它在
#     框里的横向位置落到中线上对应的点（框的两端对齐中线两端），列里的点按离框上沿的比例往下排，总高从 0 按
#     t/knee 长（knee 时是 D 的高）。闭合线在 hold 之前淡出（rig 按动作的 fade、breaks 给它加不透明度），它显示时
#     张口的上缘一直压在它的中线上。
#   hold 到 knee：从 hold 时贴线的形状线性变到 knee 时的形状。
def open_mouth(points, t, f, line, box, min_width, min_height, start, breaks, widen, narrow, lift,
               flatten=0.0, corner_up=0.0, max_width=1.0, max_height=1.0):

    hold, knee = breaks
    if t >= knee:
        return open_form(open_d(points, t, min_width, min_height, start, max_width, max_height), t, f, widen, narrow, lift, flatten, corner_up)

    x0, y0, x1, y1 = box
    u              = (points[:, 0] - (x0 + x1) / 2) / ((x1 - x0) / 2)
    v              = (points[:, 1] - y0) / (y1 - y0)
    s              = np.linspace(-1, 1, len(line))
    height         = min(t, hold) / knee * (min_height + (max_height - min_height) * knee) * (y1 - y0)
    along          = np.stack([np.interp(u, s, line[:, 0]), np.interp(u, s, line[:, 1]) + v * height], axis=1)
    if t <= hold:
        return along
    at_knee = open_form(open_d(points, knee, min_width, min_height, start, max_width, max_height), knee, f, widen, narrow, lift, flatten, corner_up)

    return along + (at_knee - along) * (t - hold) / (knee - hold)


# 闭合线的嘴形：t>0 嘴角上扬 lift 像素；t<0 中段轻拱、两端平滑下弯 drop 像素，把默认微笑弧自然翻成委屈弧（不折出平顶方框）；
# 嘴角同时向外（t<0 向内）widen 像素；s 是点在嘴宽上的位置 -1..1
def bend(points, t, lift, drop, widen):

    center = (points.min(axis=0) + points.max(axis=0)) / 2
    s      = (points[:, 0] - center[0]) / ((points[:, 0].max() - points[:, 0].min()) / 2)
    dy     = -lift * t * s ** 2 if t > 0 else drop * ((-t) ** 1.35) * (0.68 * s ** 2 - 0.32 * (1.0 - s ** 2))

    return points + np.stack([widen * t * s, dy], axis=1)


# 张口的圆滑元音嘴形（A / I / U / E / O）：
#   利用半椭圆 → 整椭圆的精确逐列竖向平移 0.5·(1 - sqrt(1 - s²))·h，把平顶 D 形画稿无折角地化成数学光滑椭圆：
#   f > 0（笑口 / I）：全开时保留柔和上拱的圆角大笑轮廓（不平杠、不发尖），半开 I 时适度横展压扁以区分元音
#   f = 0（A）      ：轻度椭圆化（0.34）消除平顶硬角，得到柔和可爱的圆弧开口
#   f < 0（U / O）  ：完全椭圆化（1.0）配合横向收窄 narrow，全开为圆润竖椭圆 O、半开为紧致小圆 U，无棱角不发尖
def open_form(points, open_t, f, widen, narrow, lift, flatten=0.0, corner_up=0.0):

    x0, y0 = points.min(axis=0)
    x1, y1 = points.max(axis=0)
    w, h   = x1 - x0, max(y1 - y0, 1)
    cx     = (x0 + x1) / 2
    s      = np.clip((points[:, 0] - cx) / (w / 2), -1, 1)
    v      = np.clip((points[:, 1] - y0) / h, 0, 1)
    pos    = max(f, 0)
    neg    = max(-f, 0)
    mid_k  = np.clip(1.0 - max(open_t - 0.45, 0) / 0.55, 0, 1)  # 半开（I / U）为 1，全开（E / O）为 0

    semi     = np.sqrt(np.clip(1.0 - s ** 2, 0.0, 1.0))
    oval     = 0.34 + 0.52 * neg * (1.0 - 0.45 * mid_k) - 0.14 * pos * mid_k
    nar_eff  = narrow + 0.02 * mid_k
    sx       = 1.0 + 2.0 * ((widen + 0.08 * mid_k) * pos - nar_eff * neg)
    sy       = 1.0 - pos * (flatten + 0.34 * mid_k) + neg * (0.04 * (1.0 - mid_k) - 0.26 * mid_k)
    y_oval   = (v + 0.5 * oval * (1.0 - semi) - 0.20 * oval) * h
    smile_dy = pos * (-lift * v * s ** 2 - corner_up * mid_k * (1.0 - v) * s ** 2 - 0.03) * h + neg * (0.14 * mid_k * s ** 2 * h)

    return np.stack([cx + (points[:, 0] - cx) * sx, y0 + y_oval * sy + smile_dy], axis=1)


# 眉毛弯曲：t>0 向上弯成欢喜拱眉（中段上拱 arch 像素）；t<0 中段下压、两端轻翘形成委屈或皱眉弧
def brow_form(points, t, arch, furrow):

    x0, x1 = points[:, 0].min(), points[:, 0].max()
    s      = (points[:, 0] - (x0 + x1) / 2) / max((x1 - x0) / 2, 1.0)
    dy     = -arch * t * (1.0 - s ** 2) if t > 0 else furrow * (-t) * (0.65 * (1.0 - s ** 2) - 0.35 * s ** 2)

    return points + np.stack([np.zeros_like(dy), dy], axis=1)


# 缩放：t=1 时横向放大 sx 倍、纵向 sy 倍（0 为不变），绕 pivot（缺省为这些点的包围盒中心）；
# sx/sy 也可写为 [负向倍率, 正向倍率] 以支持非对称缩瞳/扩瞳
def scale(points, t, sx=0.0, sy=0.0, pivot=None):

    pivot = (points.min(axis=0) + points.max(axis=0)) / 2 if pivot is None else np.asarray(pivot, float)
    rx    = (sx[0] if t < 0 else sx[1]) if isinstance(sx, (list, tuple)) else sx
    ry    = (sy[0] if t < 0 else sy[1]) if isinstance(sy, (list, tuple)) else sy

    return pivot + (points - pivot) * [1 + rx * t, 1 + ry * t]


# 看书书页开合：t=0 为合书态（左半页沿书脊 spine_x 折收，右封面按 shear 拉正并移至合书位），t=1 回到摊开画稿原位
def book_cover(points, t, spine_x, side, closed_shift, shear, closed_rot=0.0, half_w=240.0, width_scale=1.14, pivot=None):

    u       = 1.0 - np.clip(t, 0.0, 1.0)
    dx      = points[:, 0] - spine_x
    x_scale = (0.06 + 0.94 * (np.clip(t, 0.0, 1.0) ** 0.78)) if side == 'l' else (1.0 + (width_scale - 1.0) * u)
    moved   = np.stack([spine_x + dx * x_scale, points[:, 1] + (dx / half_w) * shear * u], axis=1)
    pivot   = (points.min(axis=0) + points.max(axis=0)) / 2 if pivot is None else np.asarray(pivot, float)

    return rotated(moved, pivot, np.radians(closed_rot * u)) + np.asarray(closed_shift, float) * u


# 看书前臂随书开合：t=0 腕部收至合书握位 closed_wrist，t=1 回到摊开握位 wrist；肘端固定、前臂平滑伸缩偏转、手掌整体刚性随动
def reach_arm(points, t, elbow, wrist, closed_wrist):

    t         = np.clip(t, 0.0, 1.0)
    elbow     = np.asarray(elbow, float)
    wrist     = np.asarray(wrist, float)
    v_open    = wrist - elbow
    len_open  = max(float(np.hypot(*v_open)), 1e-6)
    dir_open  = v_open / len_open
    n_open    = np.array([-dir_open[1], dir_open[0]])
    wr_cur    = wrist * t + np.asarray(closed_wrist, float) * (1.0 - t)
    v_cur     = wr_cur - elbow
    len_cur   = float(np.hypot(*v_cur))
    dir_cur   = v_cur / max(len_cur, 1e-6)
    rel       = points - elbow
    along     = rel @ dir_open
    perp      = rel @ n_open
    w_along   = smoothstep(np.clip(along / len_open, 0.0, 1.0))
    ang_delta = (np.arctan2(dir_cur[1], dir_cur[0]) - np.arctan2(dir_open[1], dir_open[0]) + np.pi) % (2 * np.pi) - np.pi
    ang_pt    = ang_delta * (0.20 + 0.55 * w_along)
    hand_ang  = ang_delta * 0.35
    hand_dir  = dir_open * np.cos(hand_ang) + n_open * np.sin(hand_ang)
    hand_n    = -dir_open * np.sin(hand_ang) + n_open * np.cos(hand_ang)
    forearm_p = elbow + np.outer((along / len_open) * len_cur, dir_cur) + (-np.outer(np.sin(ang_pt), dir_open) + np.outer(np.cos(ang_pt), n_open)) * perp[:, None]
    hand_p    = wr_cur + np.outer(np.maximum(along - len_open, 0.0), hand_dir) + np.outer(perp, hand_n)

    return np.where((along <= 0)[:, None], points, np.where((along >= len_open)[:, None], hand_p, forearm_p))


# 身后取书：t=0 藏于裙后 hide_center，t=1 精确对齐前臂在 switch 角度切出前景书本时的刚体位置与倾角
def book_reach(points, t, rest, drawn, switch, hide_center):

    a_book = aim(switch, rest, drawn)
    c0     = (points.min(axis=0) + points.max(axis=0)) / 2
    c1     = rotated(rotated(c0[None], np.asarray(drawn['grip'], float), np.radians(a_book * -0.85)),
                     np.asarray(drawn['elbow'], float), np.radians(a_book))[0]
    s      = smoothstep(np.clip(t, 0.0, 1.0))

    return rotated(points, c0, np.radians(a_book * 0.15 * s)) + (np.asarray(hide_center, float) * (1.0 - s) + c1 * s - c0)


# fmt: on
