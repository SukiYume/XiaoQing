# fmt: off

# 绑定几何：把画布像素坐标的点按参数值移到关键形位置。
#   每个动作函数输入 (N, 2) 的画布坐标 points（y 向下）和归一化参数值 t（参数值除以该侧端点的绝对值，
#   落在 -1..1 或 0..1；睁眼这类默认值不为 0 的参数除以默认值，1 为静止），返回新的 (N, 2) 坐标。
#   rig.py 按版本数据里每个对象列出的动作依次调用它们（数据里的 fn 就是这里的函数名），再把结果换到父变形器的
#   局部坐标。另有三个由贴图 alpha 出发的函数：grid_mesh 给部件铺网格，eye_lines 求眼睑线，centreline 求闭合线的
#   中线；heading 量前臂画稿的朝向，aim 不移动点，给前臂旋转变形器算角度。
# 输入的锚点、半径和位移量都是画布像素，换一份数据不用改这里。

import numpy as np

WIDE_LOWER  = 0.08  # 睁大时下睑下降量与上睑抬高量之比（保持虹膜贴着下睑，避免露底白眼显呆）
FLATTEN     = 2     # 上睑落下时睑弧变平的次方：比整体下落快，半闭时已近乎平直
LOWER_LAG   = 8     # 下睑上抬的次方：先几乎不动，快合上时才抬起去接上睑；半闭（0.5）时抬起不到 1 像素，虹膜下缘的描边不被切掉
LASH_SLOPE  = 0.5   # 上睫毛贴眼下沿的下落量从中段往内眼角每像素最多减少这么多（像素/像素）：内眼角的眼白很矮、上睑落到下睑就停，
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

    h, w   = alpha.shape
    xs, ys = np.unique(np.r_[np.arange(0, w, spacing), w]), np.unique(np.r_[np.arange(0, h, spacing), h])
    solid  = alpha > ALPHA_FLOOR
    vertex = {}  # (列号, 行号) → 顶点序号
    at     = lambda i, j: vertex.setdefault((i, j), len(vertex))

    triangles = []
    for j in range(len(ys) - 1):
        for i in range(len(xs) - 1):
            if not solid[max(ys[j] - MESH_MARGIN, 0):ys[j + 1] + MESH_MARGIN, max(xs[i] - MESH_MARGIN, 0):xs[i + 1] + MESH_MARGIN].any(): continue
            a, b, c, d = at(i, j), at(i + 1, j), at(i, j + 1), at(i + 1, j + 1)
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


# 手臂绕肩关节摆：点绕 pivot 转 angle·t·held 度
def swing(points, t, angle, pivot, tops, hold, reach):

    return rotated(points, pivot, np.radians(angle * t * held(points, tops, hold, reach)))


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


# 眼睑线：每列眼白的上沿 top、下沿 bottom；画好的闭眼件每列按 alpha 加权的中心线 closed，以及拟合它中段
# （两端各去 10%，上扬的睫毛不算）的直线 line——两睑先在这条直线上合上，再一起弯成闭眼弧。
# closed 和 line 都限制在该列眼白的上下沿之间。另在上睫毛的各列上求：贴眼的下沿 edge、这一列的高度 height、
# 中段（中间一半的列）高度的中位数 band（睫毛带本身的粗细），以及不受眼白限制的 closed 和 line（圆眼的
# 眼白在眼角处很矮，限制在它里面的线到眼角会翘起来）
# 视线用的两张掩码也在这里取：虹膜（alpha > ALPHA_FLOOR）和眼白完全不透明的范围（alpha ≥ OPAQUE）
#   white, closed, lash, iris : 眼白、闭眼件、上睫毛、虹膜各自的 (贴图 alpha 0..255, 左上角的画布坐标)
#   return                    : dict，x 为眼白各列中心的画布 x，top / bottom / closed / line 为同长度的画布 y；
#                               lash 为 {x, edge, height, band, closed, line}，x 为上睫毛各列中心；
#                               iris、sclera 为 (布尔掩码, 左上角的画布坐标)
def eye_lines(white, closed, lash, iris):

    (white_alpha, white_origin), (closed_alpha, closed_origin), (lash_alpha, lash_origin) = white, closed, lash
    columns = lambda alpha: np.flatnonzero((alpha > 128).any(axis=0))
    first   = lambda rows: rows.argmax(axis=0)                    # 每列第一个不透明像素的行
    last    = lambda rows: len(rows) - rows[::-1].argmax(axis=0)  # 每列最后一个不透明像素的下一行

    cols   = columns(white_alpha)
    rows   = white_alpha[:, cols] > 128
    top    = white_origin[1] + first(rows)
    bottom = white_origin[1] + last(rows)
    x      = white_origin[0] + cols + 0.5

    weight        = closed_alpha.astype(float)
    filled        = np.flatnonzero(weight.sum(axis=0) > 0)
    center        = closed_origin[1] + (weight[:, filled] * np.arange(len(weight))[:, None]).sum(axis=0) / weight[:, filled].sum(axis=0)
    arc_x         = closed_origin[0] + filled + 0.5
    middle        = slice(int(0.1 * len(filled)), int(0.9 * len(filled)))
    slope, offset = np.polyfit(arc_x[middle], center[middle], 1)

    lash_cols = columns(lash_alpha)
    lash_rows = lash_alpha[:, lash_cols] > 128
    lash_x    = lash_origin[0] + lash_cols + 0.5
    height    = last(lash_rows) - first(lash_rows)
    band      = np.median(height[len(height) // 4: 3 * len(height) // 4])
    lash      = {'x': lash_x, 'edge': lash_origin[1] + last(lash_rows), 'height': height, 'band': band,
                 'closed': np.interp(lash_x, arc_x, center), 'line': slope * lash_x + offset}

    return {'x': x, 'top': top, 'bottom': bottom, 'closed': np.clip(np.interp(x, arc_x, center), top, bottom),
            'line': np.clip(slope * x + offset, top, bottom), 'lash': lash,
            'iris': trim_mask(iris[0] > ALPHA_FLOOR, iris[1]), 'sclera': trim_mask(white_alpha >= OPAQUE, white_origin)}


# 眨眼、睁大和睑的倾斜：eye 是 eye_lines 的结果加上 switch、flat、wide、tilt 四项设置和 inner（内眼角在 x 的
# 哪一侧，+1 / -1）；t 为睁眼程度（1 为静止），tilt_t 为倾斜 -1..1
#   1 → flat      ：上睑整体落向直线 line，睑弧按 FLATTEN 次方更快变平（半闭时是一条平稳的直线）；下睑按 LOWER_LAG
#                   次方先几乎不动、最后抬起，两睑在 flat 时合在 line 上，什么都不露
#   flat → switch ：合着的两睑一起从直线弯成画好的闭眼弧，之后换上闭眼件
#   t > 1         ：睁大，上睑每多 1 抬高 wide 倍该列的开口高度，下睑略降
#   tilt_t        ：上睑一侧压低 tilt 倍眼高：正值压内眼角（生气），负值压外眼角（难过）；闭着时没有效果
#   role = white  眼白在上下睑之间按比例拉伸或压缩，合眼时整块收成一线；眼白上沿不高过落下后的上睫毛贴眼下沿
#                 （静止时就藏在睫毛后面的那段照旧藏着）：内眼角眼白很矮，上睑在那里停在内眼角，上睫毛内端
#                 按 LASH_SLOPE 落得更低，不压时眼白的内眼角尖留在原处、从睫毛上面露出一根竖线；被压到下睑以下
#                 的列收在上沿
#          upper  上睫毛：睁着时随上睑逐列平移；合上的过程中（到 flat 为止）逐渐变成：每列贴眼的下沿落在睫毛
#                 自己的合眼线上（眼白之外也是直线或闭眼弧），这一列的高度收到中段的粗细——圆眼上浮在眼角上方
#                 的睫毛尾、沿外眼角垂下的那段都收进睑线，合上时整条睫毛是一条粗细均匀的带子，不留竖钩；
#                 每列的下落量从中段往内眼角最多每像素减少 LASH_SLOPE，睫毛内端跟着相邻的列一起落，不被斜拉
#          lower  下睫毛随下睑逐列平移
#   虹膜不在这里动（见 look）：它剪贴到同侧眼白，被落下的眼睑遮住而不被压扁
def lid(points, t, tilt_t, eye, role):

    x, top, bottom, line = eye['x'], eye['top'], eye['bottom'], eye['line']
    bend                 = min(max((eye['flat'] - t) / (eye['flat'] - eye['switch']), 0), 1)
    shut                 = lambda lines: lines['line'] + bend * (lines['closed'] - lines['line'])  # 合上时的睑线
    if t >= 1:
        height = bottom - top  # 每列按自己的开口高度张开，眼角不被拉成竖条
        upper  = top - (t - 1) * eye['wide'] * height
        lower  = bottom + (t - 1) * eye['wide'] * height * WIDE_LOWER
    elif t >= eye['flat']:
        # 用 1.35 次方缓入，避免摄像头睁眼值略低于 1（约 0.8–0.9）时上眼睑过早压扁显困
        k     = ((1 - t) / (1 - eye['flat'])) ** 1.35
        arch  = top - line                               # 睁眼弧离直线的高度（负值在上）
        level = arch[len(arch) // 4: 3 * len(arch) // 4].mean()  # 其中段的平均：整体下落的部分
        upper = np.maximum(line + (1 - k) * level + (1 - k) ** FLATTEN * (arch - level), top)
        lower = bottom + k ** LOWER_LAG * (line - bottom)
    else:
        upper = lower = shut(eye)

    side  = (x - x.min()) / (x.max() - x.min())
    side  = side if eye['inner'] > 0 else 1 - side       # 外眼角 0 .. 内眼角 1
    upper = upper + eye['tilt'] * (bottom - top).max() * (tilt_t * side if tilt_t > 0 else -tilt_t * (1 - side))
    upper = np.minimum(upper, lower)

    # 上睫毛各列贴眼下沿的下落量 fall：睁着时随上睑，合上的过程中渐渐落到睫毛自己的合眼线上（上睑此刻的高度换过去）
    lash    = eye['lash']
    column  = lambda curve: np.interp(lash['x'], x, curve)  # 眼白各列的曲线取到睫毛各列上
    closing = min(max((1 - t) / (1 - eye['flat']), 0), 1)
    shut_at = column(upper) + shut(lash) - column(shut(eye))
    fall    = (1 - closing) * (column(upper) - column(top)) + closing * (shut_at - lash['edge'])

    # 从中段往内眼角，fall 每像素最多减少 LASH_SLOPE；外眼角一半不动（那里睫毛尾的下落量本来就该小，见上面的收拢）。
    # order 把各列从外眼角排到内眼角，reach 在中段以内为正
    order       = np.argsort(lash['x'] * eye['inner'])
    reach       = LASH_SLOPE * ((lash['x'][order] - x.mean()) * eye['inner']).clip(0)
    held        = np.maximum.accumulate(np.where(reach > 0, fall[order] + reach, -np.inf)) - reach
    fall[order] = np.where(reach > 0, held, fall[order])

    at             = lambda curve: np.interp(points[:, 0], x, curve)          # 眼白左右之外沿用端点的值
    on_lash        = lambda curve: np.interp(points[:, 0], lash['x'], curve)  # 睫毛左右之外沿用端点的值
    y              = points[:, 1]
    t0, b0, up, lo = at(top), at(bottom), at(upper), at(lower)
    if role == 'white':
        # 眼白上沿藏在上睫毛下沿上方 2 像素处，避免半闭眼时两条抗锯齿边之间透出浅色细缝
        up    = np.maximum(up, np.minimum(t0, on_lash(lash['edge']) - 2.0) + on_lash(fall))
        moved = up + (y - t0) / np.maximum(b0 - t0, 1) * (np.maximum(lo, up) - up)
    if role == 'lower': moved = y + lo - b0
    if role == 'upper':
        edge    = on_lash(lash['edge'])
        squeeze = np.minimum(lash['band'] / on_lash(lash['height']), 1)
        moved   = edge + on_lash(fall) - (edge - y) * ((1 - closing) + closing * squeeze)

    return np.stack([points[:, 0], moved], axis=1)


# 检查压缩率 k 下所有虹膜像素是否都落在眼白完全不透明的范围里
def iris_fits(pixels, way, reach, rear, front, k, sclera):

    white, corner = sclera
    moved         = pixels + np.outer(reach - k * np.clip(pixels @ way - rear, 0, front - rear), way)
    col, row      = np.floor(moved - corner).astype(int).T
    inside        = (col >= 0) & (col < white.shape[1]) & (row >= 0) & (row < white.shape[0])

    return (inside & white[np.clip(row, 0, white.shape[0] - 1), np.clip(col, 0, white.shape[1] - 1)]).all()


# 视线：虹膜朝 (x·dx, y·dy) 像素移动，但每个虹膜像素（含抗锯齿边）都留在眼白完全不透明的范围里，描边不被眼白
# 边切掉。移不下的部分由虹膜沿移动方向整体压缩吸收：后沿移满，往前每像素少移 k 像素，像眼球转向一侧时虹膜变窄；
# k 取刚好放得下的最小值（二分），压缩是仿射的，虹膜仍是原来的形状。后沿之后、前沿之前的点（网格外圈）随后沿、前沿
#   x, y : ParamEyeBallX/Y 这类参数的归一化值；dx, dy 为 ±1 时的位移（像素，画布 y 向下）
#   eye  : eye_lines 的结果（用其中 iris 和 sclera 两张掩码）
def look(points, x, y, dx, dy, eye):

    move  = np.array([x * dx, y * dy], float)
    reach = np.hypot(*move)
    if reach == 0: return points

    way          = move / reach
    bits, origin = eye['iris']
    rows, cols   = np.nonzero(bits)
    pixels       = origin + np.stack([cols, rows], axis=1) + 0.5
    rear, front  = (pixels @ way).min(), (pixels @ way).max()      # 虹膜沿移动方向的后沿、前沿
    carried      = lambda at, k: at + np.outer(reach - k * np.clip(at @ way - rear, 0, front - rear), way)

    low, high = 0.0, reach / (front - rear)  # high：前沿不动
    if not iris_fits(pixels, way, reach, rear, front, low, eye['sclera']):
        for _ in range(16):
            mid       = (low + high) / 2
            low, high = (low, mid) if iris_fits(pixels, way, reach, rear, front, mid, eye['sclera']) else (mid, high)
        low = high

    return carried(points, low)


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
    shaped     = lambda u: open_form(open_d(points, u, min_width, min_height, start, max_width, max_height), u, f,
                                     widen, narrow, lift, flatten, corner_up)
    if t >= knee: return shaped(t)

    x0, y0, x1, y1 = box
    u              = (points[:, 0] - (x0 + x1) / 2) / ((x1 - x0) / 2)
    v              = (points[:, 1] - y0) / (y1 - y0)
    s              = np.linspace(-1, 1, len(line))
    height         = min(t, hold) / knee * (min_height + (max_height - min_height) * knee) * (y1 - y0)
    along          = np.stack([np.interp(u, s, line[:, 0]), np.interp(u, s, line[:, 1]) + v * height], axis=1)
    if t <= hold: return along

    return along + (shaped(knee) - along) * (t - hold) / (knee - hold)


# 闭合线的嘴形：t>0 嘴角上扬 lift 像素；t<0 按二次曲线下撇 drop 像素（轻微负值保持自然，接近 -1 时才明显撇嘴），
# 嘴角同时向外（t<0 向内）widen 像素；s 是点在嘴宽上的位置 -1..1
def bend(points, t, lift, drop, widen):

    center = (points.min(axis=0) + points.max(axis=0)) / 2
    s      = (points[:, 0] - center[0]) / ((points[:, 0].max() - points[:, 0].min()) / 2)
    dy     = (-lift * t if t > 0 else drop * t * t) * s ** 2

    return points + np.stack([widen * t * s, dy], axis=1)


# 张口的圆滑元音嘴形（A / I / U / E / O）：
#   利用半椭圆 → 整椭圆的精确逐列竖向平移 0.5·(1 - sqrt(1 - s²))·h，把平顶 D 形画稿无折角地化成数学光滑椭圆：
#   f > 0（I / E）：横向拉宽 widen、纵向压扁 flatten（半开 I 时压扁更强）、嘴角顺滑上扬，形成灵动横展笑口
#   f = 0（A）    ：轻度椭圆化（0.28）消除平顶硬角，得到柔和可爱的圆弧开口
#   f < 0（U / O）：完全椭圆化（1.0）配合横向收窄 narrow，全开为圆润竖椭圆 O、半开为紧致小圆 U，无棱角不发尖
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
    oval     = (1.0 - pos) * (0.28 + 0.72 * neg)
    nar_eff  = narrow + 0.05 * mid_k
    sx       = 1.0 + 2.0 * (widen * pos - nar_eff * neg)
    sy       = 1.0 - pos * (flatten + 0.20 * mid_k) + neg * (0.06 * (1.0 - mid_k) - 0.16 * mid_k)
    y_oval   = (v + 0.5 * oval * (1.0 - semi) - 0.20 * oval) * h
    smile_dy = pos * (-lift * v * s ** 2 - corner_up * (1.0 - v) * s ** 2 - 0.06) * h

    return np.stack([cx + (points[:, 0] - cx) * sx, y0 + y_oval * sy + smile_dy], axis=1)


# 缩放：t=1 时横向放大 sx 倍、纵向 sy 倍（0 为不变），绕 pivot（缺省为这些点的包围盒中心）
def scale(points, t, sx=0.0, sy=0.0, pivot=None):

    pivot = (points.min(axis=0) + points.max(axis=0)) / 2 if pivot is None else np.asarray(pivot, float)

    return pivot + (points - pivot) * [1 + sx * t, 1 + sy * t]


# fmt: on
