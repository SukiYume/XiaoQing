# fmt: off

# 小青原生绑定：载入 PSD，按版本数据在 Cubism Editor 里原生建网格、变形器、关键形和物理，存成可手调的
# .cmo3，再原生导出带动作和表情的运行包。各版只在数据上不同。
#   1. 载入 PSD，删去数据里没有的图层；各部件按贴图铺规则网格，按 PSD 叠放定绘制顺序，
#      归入部件文件夹；由 parts.json 的锚点派生头、身体的几何，换件表展开成不透明度台阶。
#   2. 建变形器树：变形器框取子对象包围盒外扩，先父后子按父局部坐标创建；部件挂到各自的变形器下，设剪贴。
#   3. 建或改参数；每个带动作的对象按参数加键，每个关键形 = 静止时的画布坐标依次经过 shapes.py 的
#      动作函数，再换成父变形器的局部坐标（根下为画布像素，旋转变形器下为相对枢轴的像素，弯曲变形器下为
#      框内 0..1）；不透明度、乘算色和旋转角按参数值分段插值。
#   4. 建物理组。
#   5. 排贴图集，存 local/work/rig/<版本>/xiaoqing.cmo3，打开存下文件的副本核对绑定完整。
#   6. 写 motion3 和 exp3，按 Cubism 5.0 原生导出运行包到 local/work/rig/<版本>/dist，再补齐交付件：model3 的眨眼/口型组、
#      图标、viewer.json、xiaoqing.vtube.json 和 VTube Studio 用的动作、表情变体（shell.py）。
#   7. 全部成功之后才替换交付的 local/cmo3/<版本>.cmo3 和运行包；中途失败时上一版原样留着。
# 数据：live2d/configs/<版本>.json（变形器树、部件动作、换件参数、参数、眼睑设置、物理、取景框、点击区域），
#       live2d/art-meta/<版本>/parts.json（美术给的锚点和换件表），live2d/configs/performance.json（各版共用的动作、表情、桌宠行为和面捕映射）。
# 输出：local/cmo3/<版本>.cmo3；运行包写到版本数据的 dist（dist/models/<版本>/）；中间文件在 local/work/rig/<版本>/。
# 运行：<cubism53-native-mcp>/.venv/Scripts/python.exe -X utf8 live2d/rig/rig.py standard
#       Cubism Editor 5.3 需已在运行；开始时关掉编辑器里所有已存盘的文档（有未存改动的文档时报错停下）。
#       每一段（PSD 载入、贴图与网格、变形器、各组关键形、物理、贴图集、保存、导出、替换交付件）结束时打印一行：
#       开始以来的秒数、编辑器的工作集与私有内存、整机空闲内存（Windows）。

import asyncio
import ctypes
import json
import os
import shutil
import sys
import time
from itertools import pairwise
from pathlib import Path

import numpy as np
import shapes
import shell
from cubism import cubism
from PIL import Image

PIPELINE = Path(__file__).resolve().parents[2]

MARGIN          = 0.1    # 变形器框在子对象包围盒外每边扩出的比例
DRAW_BASE       = 200    # 最底层部件的绘制顺序值（Cubism 0..1000，大者在前）
DRAW_STEP       = 10     # PSD 里相邻两层的绘制顺序间隔，留出手调插层的空位
ATLAS           = 4096   # 贴图集页的边长，像素
PAD             = 32     # 贴图集里材质之间的间隔，像素；须大于网格伸出图像的边距，否则运行时采到邻件的像素
SDK_TARGET      = '5.0'  # 运行包的 Cubism 版本：VTube Studio 1.35 带的 Core 5.0 最高只读 moc 版本 5（编辑器缺省导出 5.3 的版本 6）
EXPRESSION_FADE = 0.5    # 表情淡入淡出秒数
ICON            = 256    # 图标边长，像素
POLL            = 0.3    # 轮询 Cubism 作业的间隔，秒
STEP            = 0.002  # 换件台阶两侧离切换点的参数距离（被别的动作打断、淡出越过切换点时，叠化只占这么窄一段）
SWITCH_CLEAR    = 0.02   # 动作里换件参数的键离台阶至少这么远（停在台阶上的键让两件各显一半）
BODY_DEPTH      = 0.6    # 身体柱体的前后半径与半肩宽之比
CYLINDER        = 1e4    # 身体柱体的竖向半径，像素（取极大，转身只随左右位置变化）

ICON_BACKGROUND = (241, 236, 228, 255)  # 图标的底色

# 动作里可写成锚点名（或部件上的点）的字段；不传给 shapes 函数的字段；不移动点的动作（不透明度、乘算色、旋转角）
GEOMETRY      = {'center', 'radius', 'root', 'tip', 'pivot', 'eye', 'start', 'tops', 'keys', 'values', 'rest', 'drawn'}
NOT_ARGUMENTS = {'fn', 'param', 'x', 'y', 'tilt', 'smile', 'form', 'line', 'fade', 'keys', 'form_keys', 'values', 'chain', 'from'}
NOT_GEOMETRY  = ('fade', 'tint', 'rotate', 'aim')


# 按 "a.b.c" 在锚点表里取值；不是字符串的值原样返回
def anchor(value, anchors):

    if not isinstance(value, str):
        return value
    for key in value.split('.'):
        anchors = anchors[key]

    return anchors


# 换件的台阶：rule 给 "above": a（参数高于 a 时生效）、"below": b（低于 b）或 "between": [a, b]（在 a、b 之间），
# 值可写锚点名；返回 [[参数原值, 0 或 1], ...]，跳变挤在 ±STEP 之内，参数连续经过时一帧换完，看不到中间态。
# 区间的一端是参数的端点时用 above / below：落在端点上的台阶点在范围外，端点处会取到台阶中间的 0.5
def switch_curve(rule, anchors):

    if 'above' in rule:
        a = anchor(rule['above'], anchors)
        return [[a - STEP, 0], [a + STEP, 1]]
    if 'below' in rule:
        b = anchor(rule['below'], anchors)
        return [[b - STEP, 1], [b + STEP, 0]]
    a, b = rule['between']

    return [[a - STEP, 0], [a + STEP, 1], [b - STEP, 1], [b + STEP, 0]]


# 一个动作的 motion3：curves 是 {参数: [[帧, 值, 插值], ...]}，插值说该键到下一键的段：linear 线性段，
# step 阶梯段（到下一键的时刻才跳到它的值），smooth 两端切线水平的贝塞尔段（控制点在段长的 1/3、2/3 处）
def motion3(motion, fps):

    curves, segment_count, point_count = [], 0, 0
    for param, keys in motion['curves'].items():
        segments = [keys[0][0] / fps, keys[0][1]]
        for (fa, va, kind), (fb, vb, _) in pairwise(keys):
            ta, tb = fa / fps, fb / fps
            if kind == 'smooth':
                segments    += [1, ta + (tb - ta) / 3, va, tb - (tb - ta) / 3, vb, tb, vb]
                point_count += 3
            else:
                segments    += [{'linear': 0, 'step': 2}[kind], tb, vb]
                point_count += 1
        curves.append({'Target': 'Parameter', 'Id': param, 'Segments': segments})
        segment_count += len(keys) - 1
        point_count   += 1

    return {'Version': 3,
            'Meta': {'Duration': motion['frames'] / fps, 'Fps': fps, 'Loop': motion['loop'], 'AreBeziersRestricted': True,
                     'FadeInTime': motion['fade'][0], 'FadeOutTime': motion['fade'][1], 'CurveCount': len(curves),
                     'TotalSegmentCount': segment_count, 'TotalPointCount': point_count, 'UserDataCount': 0, 'TotalUserDataSize': 0},
            'Curves': curves}


# 分段线性插值：table 是 [[参数原值, 标量或向量], ...]，返回 value 处的 (k,) 数组，参数在两端之外取端值
def interpolate(value, table):

    xs = [x for x, _ in table]
    ys = np.array([y for _, y in table], float).reshape(len(table), -1)

    return np.array([np.interp(value, xs, column) for column in ys.T])


# 写 JSON 文件（UTF-8，中文原样，缩进 1），缺的目录一并建
def write_json(path, value):

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding='utf-8')


# 等 Cubism 的后台作业结束，失败时报出作业的错误
async def finish(call, request_id):

    while True:
        job = await call('job_status', request_id=request_id)
        if job['state'] == 'succeeded':
            return job['result']
        if job['state'] == 'failed':
            raise RuntimeError(f'{request_id}: {job["error"]}')
        await asyncio.sleep(POLL)


# Windows 的进程内存计数（psapi PROCESS_MEMORY_COUNTERS_EX）和整机内存状态（MEMORYSTATUSEX）
class ProcessMemory(ctypes.Structure):
    _fields_ = [('cb', ctypes.c_ulong), ('PageFaultCount', ctypes.c_ulong)] + [(name, ctypes.c_size_t) for name in (
        'PeakWorkingSetSize', 'WorkingSetSize', 'QuotaPeakPagedPoolUsage', 'QuotaPagedPoolUsage', 'QuotaPeakNonPagedPoolUsage',
        'QuotaNonPagedPoolUsage', 'PagefileUsage', 'PeakPagefileUsage', 'PrivateUsage')]


class SystemMemory(ctypes.Structure):
    _fields_ = [('dwLength', ctypes.c_ulong), ('dwMemoryLoad', ctypes.c_ulong)] + [(name, ctypes.c_ulonglong) for name in (
        'ullTotalPhys', 'ullAvailPhys', 'ullTotalPageFile', 'ullAvailPageFile', 'ullTotalVirtual', 'ullAvailVirtual', 'ullAvailExtendedVirtual')]


# 编辑器进程的工作集、私有内存和整机空闲内存，GB
def memory(pid):

    kernel32                     = ctypes.windll.kernel32
    kernel32.OpenProcess.restype = ctypes.c_void_p  # 句柄是指针宽度，缺省的 int 返回值会截断

    handle  = ctypes.c_void_p(kernel32.OpenProcess(0x1000, False, pid))  # 0x1000 = PROCESS_QUERY_LIMITED_INFORMATION
    process = ProcessMemory(cb=ctypes.sizeof(ProcessMemory))
    system  = SystemMemory(dwLength=ctypes.sizeof(SystemMemory))
    kernel32.K32GetProcessMemoryInfo(handle, ctypes.byref(process), process.cb)
    kernel32.CloseHandle(handle)
    kernel32.GlobalMemoryStatusEx(ctypes.byref(system))

    return process.WorkingSetSize / 2**30, process.PrivateUsage / 2**30, system.ullAvailPhys / 2**30


class Rig:

    # 读入版本数据、各版共用的 performance.json 和美术的 live2d/art-meta/<edition>/parts.json（锚点和换件表从那里来；版本数据只补上
    # 眼睑的设置 eyes 和动作里按版本给的姿势朝向 poses，同样按名字取）
    #   edition : 版本名，对应 live2d/configs/<edition>.json
    def __init__(self, edition):

        self.edition = edition
        self.doc     = None                          # 编辑器里正在绑定的文档 UID
        self.canvas  = None                          # 画布 (宽, 高)，像素，载入 PSD 时读出
        self.params  = None                          # 参数 ID → {min, max, default}，make_params 从文档读回
        self.frames  = None                          # 取景框名 → [x0, y0, x1, y1]，prepare 按锚点解出
        self.pid     = None                          # 编辑器进程号，clear_outputs 从桥接的状态读出
        self.start   = None                          # 构建开始的时刻（time.time() 的秒数），run 记下
        self.data    = json.loads((PIPELINE / 'live2d' / 'configs' / f'{edition}.json').read_text(encoding='utf-8'))
        self.show    = json.loads((PIPELINE / 'live2d' / 'configs' / 'performance.json').read_text(encoding='utf-8'))
        self.art     = json.loads((PIPELINE / 'live2d' / 'art-meta' / edition / 'parts.json').read_text(encoding='utf-8'))
        # 换装沿用美术清单指定的基础版绑定；部件与文件夹按名称覆盖，其余字段整项覆盖。
        if base := self.art.get('base'):
            defaults = json.loads((PIPELINE / 'live2d' / 'configs' / f'{base}.json').read_text(encoding='utf-8'))
            for key in ('parts', 'folders'):
                self.data[key] = {**defaults[key], **self.data.get(key, {})}
            self.data = {**defaults, **self.data}
        self.anchors   = {**self.art['anchors'], 'eyes': self.data['eyes'], 'poses': self.data['poses']}
        self.deformers = {d['name']: d for d in self.data['deformers']}
        self.parts     = self.data['parts']
        self.work      = PIPELINE / 'local' / 'work' / 'rig' / edition
        self.saved     = self.work / 'xiaoqing.cmo3'   # 本次构建存的工程，构建完留在编辑器里的文档就是它
        self.staging   = self.work / 'dist'            # 本次构建导出的运行包
        self.model     = PIPELINE / 'local' / 'cmo3' / f'{edition}.cmo3'
        self.dist      = PIPELINE / self.data['dist']  # 交付的运行包目录（dist/models/<版本>）
        for obj in [*self.deformers.values(), *self.parts.values()]:
            obj.setdefault('motions', [])

    # 部件载入之后：派生锚点，把动作和枢轴里的锚点名换成坐标，把换件表展开成各部件的不透明度台阶，给贴着闭合线张嘴的
    # 动作备好闭合线的中线和淡出，解出取景框
    def prepare(self):

        # 派生锚点：头的椭球取脸框，头的 Z 转轴在下巴与颈根之间；身体的柱体以两肩关节中点为胸、裙子上沿为腰
        a               = self.anchors
        x0, y0, x1, y1  = a['face_box']
        half            = (a['shoulder_joint_r'][0] - a['shoulder_joint_l'][0]) / 2
        chest           = np.mean([a['shoulder_joint_l'], a['shoulder_joint_r']], axis=0).tolist()
        waist           = [a['neck_base'][0], self.part_point({'part': 'skirt', 'at': 'top'})[1]]
        a['head']       = {'center': a['head_center'], 'radius': [(x1 - x0) / 2, (y1 - y0) / 2, (x1 - x0) / 2],
                           'pivot': np.mean([a['chin'], a['neck_base']], axis=0).tolist()}
        a['body']       = {'chest': chest, 'waist': waist, 'center': np.mean([chest, waist], axis=0).tolist(),
                           'radius': [half, CYLINDER, BODY_DEPTH * half]}

        for d in self.deformers.values():
            if d['kind'] == 'rotation':
                d['pivot'] = np.array(self.point(d['pivot']), float)
        for obj in [*self.deformers.values(), *self.parts.values()]:
            for m in obj['motions']:
                if 'of' in m:
                    m.update({**self.data['turns'][m.pop('of')], **m})  # 转动继承 turns 里的共用设置
                for key in GEOMETRY & m.keys():
                    m[key] = self.point(m[key])

        # 换件：parts.json 的 swaps 说每种状态显示哪些件、藏哪些件，版本数据说由哪个参数在什么值切换（台阶）
        for name, rule in self.data['swaps'].items():
            swap   = self.art['swaps'][name]
            active = switch_curve(rule, self.anchors)
            for part in swap['show'] + rule.get('show', []):
                self.parts[part]['motions'].append({'fn': 'fade', 'param': rule['param'], 'values': active})
            for part in swap['hide'] + rule.get('hide', []):
                self.parts[part]['motions'].append({'fn': 'fade', 'param': rule['param'], 'values': [[x, 1 - v] for x, v in active]})

        # 贴着闭合线张嘴（open_mouth）：张口件的不透明框存进动作；它的 line（闭合线件）求出中线，并从张嘴到 fade 起淡出、
        # 到 breaks 的 hold 时没了
        for part in self.parts.values():
            for m in [m for m in part['motions'] if m['fn'] == 'open_mouth']:
                ys, xs         = np.nonzero(part['alpha'] > shapes.ALPHA_FLOOR)
                m['box']       = np.add([xs.min(), ys.min(), xs.max() + 1, ys.max() + 1], [*part['origin'], *part['origin']])
                line           = self.parts[m['line']]
                line['centre'] = shapes.centreline(line['alpha'], line['origin'])
                line['motions'].append({'fn': 'fade', 'param': m['param'], 'values': [[m['fade'], 1], [m['breaks'][0], 0]]})

        self.frames = {name: self.frame(spec) for name, spec in self.data['frames'].items()}

    # 锚点名、坐标，或部件上的点 {"part": 名, "at": "top" | "center" | "bottom" | 0..1}：静止包围盒竖中线上的上沿 /
    # 中心 / 下沿，或从上沿往下该比例处（如耳坠顶上耳钉的中心）；再给 "x"（锚点名或坐标）时取部件在这一列最上面的
    # 不透明像素（如肩关节正上方的肩头顶）。这几种写法的列表得到点的列表
    def point(self, value):

        if isinstance(value, dict):
            return self.part_point(value)
        if isinstance(value, list) and value and isinstance(value[0], (str, dict)):
            return [self.point(v) for v in value]

        return anchor(value, self.anchors)

    def part_point(self, spec):

        part = self.parts[spec['part']]
        if 'x' in spec:
            x      = self.point(spec['x'])[0]
            column = part['alpha'][:, round(x - part['origin'][0])] > shapes.ALPHA_FLOOR
            return [x, part['origin'][1] + column.argmax()]
        x0, y0, x1, y1 = part['box']
        at             = {'top': 0, 'center': 0.5, 'bottom': 1}.get(spec['at'], spec['at'])

        return [(x0 + x1) / 2, y0 + at * (y1 - y0)]

    # 取景框：at 列出的点（锚点名或部件上的点）的中点加 offset 为中心、宽高 size 的框 [x0, y0, x1, y1]，画布像素取整；
    # 跟着锚点走，美术改了比例也框得住
    def frame(self, spec):

        x, y = np.mean(self.point(spec['at']), axis=0) + spec['offset']
        w, h = spec['size']

        return [round(x - w / 2), round(y - h / 2), round(x + w / 2), round(y + h / 2)]

    # ---------- 几何：动作求值与坐标换算 ----------

    # 参数值归一：默认值不为 0 的参数（睁眼）除以默认值，静止为 1、睁大时超过 1；其余正值除以最大值、
    # 负值除以最小值的绝对值，落在 -1..1
    def norm(self, value, param):

        p = self.params[param]
        if p['default']:
            return value / p['default']

        return value / (p['max'] if value >= 0 else -p['min'])

    # 一个动作依赖的参数
    def params_of(self, m):

        if m['fn'] in ('turn', 'look'):
            return [m['x'], m['y']]
        if m['fn'] == 'lid':
            return [m['param'], m['tilt']] + ([m['smile']] if 'smile' in m else [])
        if m['fn'] == 'open_mouth':
            return [m['param'], m['form']]
        if m['fn'] == 'follow':
            return [p for name in m['chain'] for n in self.deformers[name]['motions'] for p in self.params_of(n)]

        return [m['param']]

    # 一个动作要求的键：fade/tint 的分段点加参数两端（Cubism 在最外侧的键之外不保持端值）；其余每个参数取最小、
    # 默认、最大值，主参数 param 写了 keys 时用它，动作分段（open_mouth 的 breaks）时再加上分段点
    def keys_of(self, m):

        if 'values' in m:
            return {m['param']: [self.params[m['param']]['min'], *(v for v, _ in m['values']), self.params[m['param']]['max']]}
        keys = {p: sorted({self.params[p][k] for k in ('min', 'default', 'max')}) for p in self.params_of(m)}
        if 'keys' in m:
            keys[m['param']] = m['keys']
        if 'form_keys' in m:
            keys[m['form']] = m['form_keys']
        if 'breaks' in m:
            keys[m['param']] = sorted({*keys[m['param']], *m['breaks']})

        return keys

    # 依次施加对象的位移类动作
    #   points : (N, 2) 静止时的画布坐标
    #   values : {参数 ID: 参数原值}，含全部参数
    #   return : (N, 2) 该参数组合下、父变形器静止时的画布坐标
    def apply(self, motions, points, values):

        for m in motions:
            args = {k: v for k, v in m.items() if k not in NOT_ARGUMENTS}
            if m['fn'] in NOT_GEOMETRY:
                continue
            if m['fn'] in ('turn', 'look'):
                points = getattr(shapes, m['fn'])(points, self.norm(values[m['x']], m['x']), self.norm(values[m['y']], m['y']), **args)
            elif m['fn'] == 'lid':
                smile_t = self.norm(values[m['smile']], m['smile']) if 'smile' in m else 0.0
                points  = shapes.lid(points, self.norm(values[m['param']], m['param']), self.norm(values[m['tilt']], m['tilt']), smile_t=smile_t, **args)
            elif m['fn'] == 'open_mouth':
                line   = self.parts[m['line']]
                bent   = self.apply(line['motions'], np.vstack([line['rest'], line['centre']]), values)[len(line['rest']):]
                points = shapes.open_mouth(points, self.norm(values[m['param']], m['param']), self.norm(values[m['form']], m['form']), bent, **args)
            elif m['fn'] == 'follow':
                tip    = np.array([m['tip']], float)
                delta  = (self.pose(m['chain'], tip, values)[0] - tip[0]) * m.get('scale', [1, 1])
                points = points + np.outer(shapes.ramp(points, m['root'], m['tip']), delta)
            else:
                points = getattr(shapes, m['fn'])(points, self.norm(values[m['param']], m['param']), **args)

        return points

    # 一串变形器（由内到外）在该参数组合下对画布点的作用，用于让脖子上沿跟随下巴
    def pose(self, chain, points, values):

        for name in chain:
            d = self.deformers[name]
            if d['kind'] == 'warp':
                points = self.apply(d['motions'], points, values)
            else:
                points = shapes.spin(points, 1, self.angle(d, values), d['pivot'])

        return points

    # 旋转变形器在该参数组合下的角度（度，Cubism 与 shapes.spin 一样以画面上顺时针为正）：rotate 在参数到端点时转
    # angle 度；aim 是前臂画稿绕肘对准前臂参数给的朝向（shapes.aim），乘 share（缺省 1；挂在手上的书再绕握点
    # 反转一部分，只跟着前臂转过 1 + share 倍）
    def angle(self, obj, values):

        return sum(
            m['angle'] * self.norm(values[m['param']], m['param']) if m['fn'] == 'rotate'
            else shapes.aim(values[m['param']], m['rest'], m['drawn']) * m.get('share', 1)
            for m in obj['motions']
        )

    # 画布坐标换成父变形器的局部坐标；父变形器都在静止形态（未旋转的旋转变形器、轴对齐矩形的弯曲变形器）
    def local(self, parent, points):

        if parent is None:
            return points
        d = self.deformers[parent]
        if d['kind'] == 'rotation':
            return points - d['pivot']
        x0, y0, x1, y1 = d['box']

        return (points - [x0, y0]) / [x1 - x0, y1 - y0]

    # 变形器下所有子对象的画布包围盒 [x0, y0, x1, y1]
    def extent(self, name):

        boxes = [self.parts[p]['box'] for p in self.parts if self.parts[p]['parent'] == name]
        for d in self.deformers.values():
            if d['parent'] != name:
                continue
            boxes.append(self.box(d) if d['kind'] == 'warp' else self.extent(d['name']))
        boxes = np.array(boxes)

        return np.concatenate([boxes[:, :2].min(axis=0), boxes[:, 2:].max(axis=0)])

    # 弯曲变形器的框：子对象包围盒每边外扩 MARGIN
    def box(self, d):

        if 'box' not in d:
            x0, y0, x1, y1 = self.extent(d['name'])
            pad            = MARGIN * np.array([x1 - x0, y1 - y0])
            d['box']       = np.array([x0 - pad[0], y0 - pad[1], x1 + pad[0], y1 + pad[1]])

        return d['box']

    # 弯曲变形器静止网格点的画布坐标，(列+1)×(行+1) 个点，逐行从左上起
    def grid(self, d):

        x0, y0, x1, y1 = d['box']
        xs, ys         = np.meshgrid(np.linspace(x0, x1, d['grid'][0] + 1), np.linspace(y0, y1, d['grid'][1] + 1))

        return np.stack([xs.ravel(), ys.ravel()], axis=1)

    # ---------- 1. 载入与布网 ----------

    # 载入 PSD（图层与数据的部件一一对应），部件全部设为可见（显隐交给不透明度关键形），逐件铺网格、定绘制顺序、归入文件夹
    async def load(self, call):

        imported    = await call('import_psd', path=str(PIPELINE / self.data['psd']))
        self.doc    = imported['document_uid']
        self.progress('PSD import')
        self.canvas = (imported['canvas_width'], imported['canvas_height'])
        meshes      = {layer['layer']['path'][-1]: layer['art_mesh_guids'][0] for layer in imported['layers']}
        if meshes.keys() != self.parts.keys():
            raise ValueError(f'PSD 图层与数据的部件不一致：PSD 多出 {sorted(meshes.keys() - self.parts.keys())}，缺少 {sorted(self.parts.keys() - meshes.keys())}')

        # 网格：导出各部件贴图，按数据里的间距（像素，越小越密）铺规则网格（shapes.grid_mesh），不用 Cubism 的
        # 自动布网：它对分成几块的图层时而只网住其中一块。绘制顺序按 PSD 叠放给成显式值（导入结果自顶向下列出），
        # 之后归入部件文件夹也不改变遮挡
        stack = list(meshes)[::-1]
        (self.work / 'textures').mkdir(parents=True)
        for name, part in self.parts.items():
            part['guid']                  = meshes[name]
            texture                       = self.work / 'textures' / f'{name}.png'
            exported                      = await call('export_mesh_texture', document_uid=self.doc, object_guid=part['guid'], path=str(texture))
            part['alpha'], part['origin'] = np.asarray(Image.open(texture))[..., 3], exported['image_to_source'][2::3]
            positions, indices            = shapes.grid_mesh(part['alpha'], part['origin'], self.data['mesh'].get(name, self.data['mesh']['default']))
            await call('set_visibility', document_uid=self.doc, object_guid=part['guid'], visible=True)
            await call('set_mesh_topology', document_uid=self.doc, object_guid=part['guid'], positions=positions.ravel().tolist(), indices=indices.tolist())

            mesh = await call('object', document_uid=self.doc, object_guid=part['guid'])
            await call('set_form_properties', document_uid=self.doc, object_guid=part['guid'], form_guid=mesh['forms'][0]['guid'],
                       properties={'draw_order': DRAW_BASE + DRAW_STEP * stack.index(name)})
            part['rest'] = np.array(mesh['source_positions']).reshape(-1, 2)
            part['box']  = np.concatenate([part['rest'].min(axis=0), part['rest'].max(axis=0)])
        self.progress(f'textures and meshes ({sum(len(p["rest"]) for p in self.parts.values())} vertices)')

        # 部件文件夹：只管在 Cubism 里手调时好找，遮挡由上面的绘制顺序决定
        for folder, members in self.data['folders'].items():
            guid = (await call('create_part', document_uid=self.doc, name=folder))['guid']
            for name in members:
                await call('move_to_part', document_uid=self.doc, object_guid=self.parts[name]['guid'], part_guid=guid)

    # ---------- 2. 变形器树 ----------

    # 先父后子建变形器（数据里父在子前），部件挂到各自的变形器下，设剪贴
    async def build_tree(self, call):

        # 弯曲变形器的框；摆动没写根和梢时以框的上沿中点为根、下沿中点为梢（"from": "bottom" 时反过来，如往上翘的呆毛）
        for d in self.deformers.values():
            if d['kind'] != 'warp':
                continue
            x0, y0, x1, y1 = self.box(d)
            for m in d['motions']:
                if m['fn'] not in ('sway', 'lift') or 'root' in m:
                    continue
                ends                = [[(x0 + x1) / 2, y0], [(x0 + x1) / 2, y1]]
                m['root'], m['tip'] = ends[::-1] if m.get('from') == 'bottom' else ends

        for d in self.deformers.values():
            parent = self.deformers[d['parent']]['guid'] if d['parent'] else None
            if d['kind'] == 'warp':
                (x0, y0), (x1, y1) = self.local(d['parent'], d['box'].reshape(2, 2))
                cols, rows         = d['grid']

                # 贝塞尔分段须与网格相同：缺省 2×2 时 Cubism 按贝塞尔控制柄插值网格，写入的逐点位置不再照原样生效
                made = await call('create_warp', document_uid=self.doc, name=d['name'], x=x0, y=y0, width=x1 - x0, height=y1 - y0,
                                  columns=cols, rows=rows, bezier_columns=cols, bezier_rows=rows, parent_guid=parent)
                d['rest'] = self.grid(d)
            else:
                (x, y), = self.local(d['parent'], d['pivot'][None])
                made    = await call('create_rotation', document_uid=self.doc, name=d['name'], x=x, y=y, parent_guid=parent)
            d['guid'] = made['guid']

        for part in self.parts.values():
            if part['parent']:
                await call('reparent', document_uid=self.doc, object_guid=part['guid'], parent_guid=self.deformers[part['parent']]['guid'])
            if 'clip' in part:
                await call('set_clipping', document_uid=self.doc, object_guid=part['guid'], mask_guids=[self.parts[m]['guid'] for m in part['clip']])

    # ---------- 3. 参数与关键形 ----------

    # 数据里的参数：新模型自带的标准参数改范围，其余新建；读回全部参数的范围和默认值。
    # 参数 ID 和显示名里的左右（L/R、左/右）是角色自己的左右，与 Live2D 的标准参数和 VTube Studio 的面捕输入一致：
    # ParamEyeLOpen 开闭的是画面右边那只眼。部件名、锚点名、变形器名里的 _l/_r、L/R 是画面的左右
    async def make_params(self, call):

        existing = {p['id'] for p in (await call('objects', document_uid=self.doc, sections=['parameters']))['parameters']}
        for p in self.data['parameters']:
            if p['id'] in existing:
                await call('update_parameter', document_uid=self.doc, parameter_id=p['id'], patch={'minimum': p['min'], 'maximum': p['max'], 'default_value': p['default']})
            else:
                await call('create_parameter', document_uid=self.doc, id=p['id'], name=p['name'], minimum=p['min'], maximum=p['max'], default_value=p['default'])
        listed      = (await call('objects', document_uid=self.doc, sections=['parameters']))['parameters']
        self.params = {p['id']: {'min': p['minimum'], 'max': p['maximum'], 'default': p['default']} for p in listed}

    # 眼睑线：按眼白、闭眼件、上睫毛和虹膜的 alpha 求每列的上下沿、闭眼线、睫毛带和视线用的掩码，内眼角取朝头中心
    # 的一侧，连同两眼共用的 switch/flat/wide/tilt 存进锚点表供 lid、look 动作使用
    def eye_lines(self):

        eyes = self.anchors['eyes']
        for eye in eyes['sides'].values():
            roles  = ('white', 'closed', 'lash', 'iris', 'smile') if 'smile' in eye else ('white', 'closed', 'lash', 'iris')
            pieces = {role: (self.parts[eye[role]]['alpha'], self.parts[eye[role]]['origin']) for role in roles}
            eye.update(shapes.eye_lines(**pieces))
            eye.update({k: eyes[k] for k in ('switch', 'flat', 'wide', 'tilt')})
            eye['inner'] = np.sign(self.anchors['head']['center'][0] - eye['x'].mean())

    # 一组编辑交给编辑器作为一次批量编辑：先 plan 取凭据，再带同一组编辑 apply。整批只登记一次撤销、只刷新一次文档；
    # 逐个编辑时每次都重建整个文档的模型实例和面板，上千次写关键形下来编辑器内存一路上涨
    #   edits : [{'operation': 操作名, 'arguments': {'object_guid': ..., 其余参数}}]
    async def batch(self, call, edits):

        if not edits:
            return
        plan = await call('edit_batch', document_uid=self.doc, mode='plan', edits=edits)
        await call('edit_batch', document_uid=self.doc, mode='apply', edits=edits, plan_id=plan['plan_id'])

    # 构造一条 Cubism 批量编辑记录
    def edit_item(self, operation, obj, **arguments):

        return {'operation': operation, 'arguments': {'object_guid': obj['guid'], **arguments}}

    # 一组对象的全部关键形：一批编辑给每个对象按动作涉及的参数加键，读回各对象的关键形，再一批编辑写入位置、角度和
    # 不透明度（同一对象的加键和写关键形不能在同一批里）；乘算色批量编辑不支持，逐个写。
    # fade / tint 的 values 是 [[参数原值, 不透明度或 RGB 乘算色], ...]，其间线性插值。返回关键形数
    async def keyforms(self, call, objects):

        grids = []
        for obj in objects:
            keys = {}
            for m in obj['motions']:
                for p, values in self.keys_of(m).items():
                    keys[p] = sorted(set(keys.get(p, [])) | set(values))
            for p, values in keys.items():
                values = [v for v in values if self.params[p]['min'] <= v <= self.params[p]['max']]  # 台阶点可能落在参数范围外
                grids.append(self.edit_item('add_parameter_keys', obj, parameter_id=p, values=values))
        await self.batch(call, grids)

        defaults, forms, colors, count = {p: v['default'] for p, v in self.params.items()}, [], [], 0
        for obj in objects:
            fades = [m for m in obj['motions'] if m['fn'] == 'fade']
            tints = [m for m in obj['motions'] if m['fn'] == 'tint']
            for form in (await call('object', document_uid=self.doc, object_guid=obj['guid']))['forms']:
                values = {**defaults, **form['keys'][0]}
                count += 1
                if obj.get('kind') == 'rotation':
                    forms.append(self.edit_item('set_form_properties', obj, form_guid=form['guid'], properties={'angle': self.angle(obj, values)}))
                    continue
                points = self.local(obj['parent'], self.apply(obj['motions'], obj['rest'], values))
                forms.append(self.edit_item('set_form_positions', obj, form_guid=form['guid'], positions=points.ravel().tolist()))
                if fades:
                    forms.append(self.edit_item('set_form_properties', obj, form_guid=form['guid'], properties={'opacity': float(np.prod([interpolate(values[m['param']], m['values']) for m in fades]))}))
                if tints:
                    colors.append({'object_guid': obj['guid'], 'form_guid': form['guid'], 'multiply_color': np.prod([interpolate(values[m['param']], m['values']) for m in tints], axis=0).tolist()})
        await self.batch(call, forms)
        for color in colors:
            await call('set_form_colors', document_uid=self.doc, **color)

        return count

    # ---------- 4. 物理 ----------

    # 每组一条两质点的摆：输入头、身体与呼吸参数，按各材质的柔度/延迟/加速度输出到该组摆动参数
    async def physics(self, call):

        edits = []
        for g in self.data['physics']['groups']:
            inputs = g.get('inputs', self.data['physics']['inputs'])
            edits.append({
                'action'    : 'add',
                'name'      : g['name'],
                'inputs'    : [{'parameter_id': p, 'type': kind, 'weight': w} for p, kind, w in inputs],
                'outputs'   : [{'parameter_id': g['output'], 'type': 'angle', 'weight': 100, 'vertex_index': 1, 'scale': g['scale']}],
                'particles' : [{'position': [0, 0], 'mobility': 1, 'delay': 1, 'acceleration': 1, 'radius': 0},
                               {'position': [0, g['length']], 'mobility': g.get('mobility', 0.9), 'delay': g.get('delay', 0.9),
                                'acceleration': g.get('acceleration', 1.5), 'radius': g['length']}],
            })
        await call('edit_physics_groups', document_uid=self.doc, edits=edits)

    # ---------- 5. 贴图集、保存与核对 ----------

    # 贴图集：材质按原尺寸（Cubism 的自动排布会把每件缩放到同样大小）从高到低逐行排进 ATLAS 见方的页，排满开新页
    async def atlas(self, call):

        materials                   = sorted((await call('edit_texture_atlas', document_uid=self.doc, action='inspect'))['unplaced_materials'], key=lambda m: -m['height'])
        placements, page, x, y, row = [], None, ATLAS, ATLAS, 0  # 起始游标在页外，第一件就开页
        for m in materials:
            if x + m['width'] + PAD > ATLAS:
                x, y, row = 0, y + row, 0
            if y + m['height'] + PAD > ATLAS:
                name      = f'xiaoqing_{len({p["page_guid"] for p in placements})}'
                pages     = (await call('edit_texture_atlas', document_uid=self.doc, action='create_page', name=name, width=ATLAS, height=ATLAS))['pages']
                page      = next(p['guid'] for p in pages if p['name'] == name)
                x, y, row = 0, 0, 0
            placements.append({'material_guid': m['guid'], 'page_guid': page, 'x': x + PAD, 'y': y + PAD})
            x, row = x + m['width'] + PAD, max(row, m['height'] + PAD)
        await call('edit_texture_atlas', document_uid=self.doc, action='place', placements=placements)

    # 文档的绑定摘要：每个对象的 ID 与关键形数、参数 ID、物理组的质点和输出
    async def summary(self, call, doc):

        objects = await call('objects', document_uid=doc)
        physics = (await call('physics', document_uid=doc))['groups']

        return ([(o['id'], o['keyform_count']) for o in objects['objects']], [p['id'] for p in objects['parameters']],
                [(g['name'], g['vertices'], g['outputs']) for g in physics])

    # 另存为新文件。编辑器忙时桥接会在写盘开始后先报超时，这时等文档换到新路径、没有未存的改动再继续
    async def save_as(self, call, path):

        try:
            await call('save_as_new', document_uid=self.doc, path=str(path))
        except RuntimeError as error:
            if 'timed out after starting' not in str(error):
                raise
            while True:
                info = await call('document', document_uid=self.doc)
                if info['file'] and Path(info['file']).resolve() == path.resolve() and not info['modified']:
                    return
                await asyncio.sleep(POLL)

    # 存 local/work/rig/<版本>/xiaoqing.cmo3（clear_outputs 清空了 work，save_as_new 只写新路径），再打开存下文件的副本，
    # 核对绑定摘要不变；之后继续用内存里的这份文档。不按原路径重开：动画场景引用过的工程路径在同一编辑器会话里重开，
    # 拿到的是场景缓存的旧模型
    async def save(self, call):

        await self.save_as(call, self.saved)
        copy = self.work / 'reopen-check.cmo3'
        shutil.copyfile(self.saved, copy)
        reopened      = (await call('open_project', path=str(copy), wait_seconds=30))['document_uid']
        before, after = await self.summary(call, self.doc), await self.summary(call, reopened)
        await call('close_saved', document_uid=reopened, wait_seconds=30)
        copy.unlink()
        if before != after:
            raise RuntimeError(f'{self.saved} 重开后绑定不一致')
        print(f'saved {self.saved}; reopened intact: {len(after[0])} objects, {sum(k for _, k in after[0])} keyforms, '
              f'{len(after[1])} parameters, {len(after[2])} physics groups')

    # ---------- 6. 动作、表情与运行包 ----------

    # 动作按 performance.json 直接写成 motion3。不经 Cubism 的动画场景：编辑器在同一会话里按路径缓存场景链接过的
    # 模型，重建后新加的参数在缓存的旧模型里不存在，写不进时间轴
    #   return : [{'group': 动作组, 'path': motion3 路径}]，按 performance.json 的顺序
    def motions(self):

        exported = []
        for name, motion in self.show['motions'].items():
            path = self.work / 'motions' / f'{name}.motion3.json'
            write_json(path, motion3({**motion, 'curves': self.curves(name, motion)}, self.show['fps']))
            exported.append({'group': motion['group'], 'path': str(path)})

        return exported

    # 动作键里的前臂朝向（度，0 朝下、朝画面右为正，上臂不外展时）：数值照用；名字按本版的锚点取，取到前臂画稿
    # （elbow、wrist）时是那张画稿的朝向，取到版本数据 poses 里的数值时照用
    def heading(self, value):

        value = self.point(value)

        return value if isinstance(value, (int, float)) else shapes.heading(value)

    # 一个动作的全部曲线（performance.json 手写的 curves），补齐首尾键后核对：每条曲线从第 0 帧开始、到最后一帧为止；
    # 同一帧不能有两个键；不循环的动作结束时每个参数回到默认值；换件参数的阶梯跳变落在淡入之后、淡出之前（淡入淡出时
    # 运行时把参数和前一个动作按权重混合，阶梯会变成半透明的叠化）；换件参数的键不停在台阶上（停在台阶上两件各显一半）。
    # 换件参数连续经过台阶（前臂转角）时一帧换完，不受淡入淡出限制。
    # 前臂参数（performance.json 的 headings）的键写朝向（见 heading）：数值各版共用；画稿的锚点名各取本版那张画稿的
    # 朝向；poses.<名> 取本版版本数据给的朝向（如 Read 换图前两臂停的地方）。减去垂手前臂画稿的朝向得到参数值
    def curves(self, name, motion):

        fps    = self.show['fps']
        window = (motion['fade'][0] * fps, motion['frames'] - motion['fade'][1] * fps)
        keys   = {p: [list(k) for k in ks] for p, ks in motion['curves'].items()}
        for p in self.show['headings'].keys() & keys.keys():
            base    = self.heading(self.show['headings'][p])
            keys[p] = [[f, self.heading(v) - base, kind] for f, v, kind in keys[p]]
        edges  = {}  # 换件参数 → 它的所有台阶点
        for rule in self.data['swaps'].values():
            edges.setdefault(rule['param'], []).extend(x for x, _ in switch_curve(rule, self.anchors))
        for p, ks in keys.items():
            ks.sort(key=lambda k: k[0])
            if ks[0][0] > 0:
                ks.insert(0, [0, 0, 'step'])
            if ks[-1][0] < motion['frames']:
                ks.append([motion['frames'], ks[-1][1], 'step'])
            frames = [k[0] for k in ks]
            if len(set(frames)) < len(frames):
                raise ValueError(f'{name}: {p} 同一帧有两个键 {frames}')
            if not motion['loop'] and ks[-1][1] != self.params[p]['default']:
                raise ValueError(f'{name}: {p} 结束时停在 {ks[-1][1]}')
            jumps = [b[0] for a, b in pairwise(ks) if a[2] == 'step' and a[1] != b[1] and p in edges]
            if any(not window[0] <= f <= window[1] for f in jumps):
                raise ValueError(f'{name}: {p} 在淡入淡出时换件 {jumps}')
            parked = [k for k in ks if any(abs(k[1] - x) < SWITCH_CLEAR for x in edges.get(p, []))]
            if parked:
                raise ValueError(f'{name}: {p} 的键停在换件台阶上 {parked}')

        return keys

    # 一个表情写成 exp3
    #   rows : [[参数, 值, Add/Multiply/Overwrite], ...]
    async def expression3(self, call, path, rows):

        path.parent.mkdir(parents=True, exist_ok=True)
        await call('export_expression3', document_uid=self.doc, path=str(path), fade_in_seconds=EXPRESSION_FADE, fade_out_seconds=EXPRESSION_FADE,
                   parameters=[{'id': p, 'value': v, 'blend': blend} for p, v, blend in rows])

    # performance.json 的表情
    #   return : [{'name': 表情名, 'path': exp3 路径}]
    async def expressions(self, call):

        exported = []
        for name, expression in self.show['expressions'].items():
            path = self.work / 'expressions' / f'{name}.exp3.json'
            await self.expression3(call, path, expression['parameters'])
            exported.append({'name': name, 'path': str(path)})

        return exported

    # VTube Studio 的快捷键用的动作和表情变体，写进运行包但不登记进 model3（查看器和桌宠照旧用登记的那份）。VTube Studio
    # 里动作和表情写到的参数盖过面捕，所以手势动作（behaviour.gestures 的组）只留面捕（tracking）和自动呼吸不驱动的曲线：
    # 手臂、手、换姿态、看书抬放；表情去掉面捕张嘴（MouthOpen）驱动的参数那几行，没有这种行的表情不另存
    #   return : {登记的文件名: 变体的文件名}
    async def vts_variants(self, call):

        tracked  = {output for _, output, *_ in self.show['tracking']} | {'ParamBreath'}
        lips     = {'ParamMouthOpenY'}
        variants = {}
        for name, motion in self.show['motions'].items():
            if motion['group'] not in self.show['behaviour']['gestures']:
                continue
            file           = f'{name}.motion3.json'
            variants[file] = shell.vts_file(file)
            curves         = {p: keys for p, keys in self.curves(name, motion).items() if p not in tracked}
            write_json(self.staging / 'motions' / variants[file], motion3({**motion, 'curves': curves}, self.show['fps']))
        for name, expression in self.show['expressions'].items():
            rows = [row for row in expression['parameters'] if row[0] not in lips]
            if len(rows) == len(expression['parameters']):
                continue
            file           = f'{name}.exp3.json'
            variants[file] = shell.vts_file(file)
            await self.expression3(call, self.staging / 'expressions' / variants[file], rows)

        return variants

    # 每个部件的点击区域：沿父变形器往上找，第一个在 hit_areas 里点名的变形器定区域，到根时归点名为 null 的区域
    #   return : {区域名: [部件名]}，部件名即运行时的可绘制对象 ID
    def hit_areas(self):

        by_deformer, areas = {d: area for area, d in self.data['hit_areas'].items()}, {}
        for name, part in self.parts.items():
            parent = part['parent']
            while parent not in by_deformer:
                parent = self.deformers[parent]['parent']
            areas.setdefault(by_deformer[parent], []).append(name)

        return areas

    # 图标：中性姿态的头部取景框补成正方形渲染，铺在浅底上缩到 ICON 见方
    async def icon(self, call):

        x0, y0, x1, y1 = self.frames['head']
        side           = max(x1 - x0, y1 - y0)
        cx, cy         = (x0 + x1) // 2, (y0 + y1) // 2
        left, top      = min(max(cx - side // 2, 0), self.canvas[0] - side), min(max(cy - side // 2, 0), self.canvas[1] - side)
        request_id     = f'{self.edition}-icon-{self.doc}'
        await call('render_pose_set', document_uid=self.doc, directory=str(self.work / 'icon'), request_id=request_id, poses=[{'name': 'icon'}],
                   width=self.canvas[0], height=self.canvas[1], crop=(left, top, left + side, top + side))
        await finish(call, request_id)

        image = Image.new('RGBA', (side, side), ICON_BACKGROUND)
        image.alpha_composite(Image.open(self.work / 'icon' / 'icon.png').convert('RGBA'))
        image.convert('RGB').resize((ICON, ICON), Image.LANCZOS).save(self.staging / 'icon.png')

    # 运行包：按 SDK_TARGET 原生导出 moc3、贴图、物理、动作、表情和 model3 到 local/work/rig/<版本>/dist，再补上 model3 的
    # 眨眼和口型组（导出时为空，查看器和桌宠靠它们自动眨眼、对口型），写图标、VTube Studio 用的变体、viewer.json 和
    # xiaoqing.vtube.json
    async def package(self, call, motions, expressions):

        request_id = f'{self.edition}-package-{self.doc}'
        await call('export_runtime_package', document_uid=self.doc, directory=str(self.staging), request_id=request_id, name='xiaoqing',
                   target_version=SDK_TARGET, motions=motions, expressions=expressions)
        result = await finish(call, request_id)

        model3            = Path(result['model3'])
        setting           = json.loads(model3.read_text(encoding='utf-8'))
        setting['Groups'] = [{'Target': 'Parameter', 'Name': 'EyeBlink', 'Ids': ['ParamEyeLOpen', 'ParamEyeROpen']},
                             {'Target': 'Parameter', 'Name': 'LipSync', 'Ids': ['ParamMouthOpenY']}]
        write_json(model3, setting)

        await self.icon(call)
        variants = await self.vts_variants(call)
        write_json(self.staging / 'viewer.json', shell.viewer(self.frames, self.anchors['head']['center'], self.show, setting, self.hit_areas()))
        write_json(self.staging / 'xiaoqing.vtube.json', shell.vtube(self.data['name'], self.edition, setting, set(self.params), self.show, variants, self.data['vtube']))
        print(f'package {self.staging}:', ', '.join(sorted(p.relative_to(self.staging).as_posix() for p in self.staging.rglob('*') if p.is_file())))

    # 换上交付件：工程先复制到交付位置旁的临时名再改名盖上旧的；运行包目录先把旧的挪进 work，再把新的挪过去（挪不过去时
    # 把旧的挪回原处再报错，交付目录不会空着），最后删旧的。前面每一步（保存、重开核对、导出、补写）都成功后才调用，
    # 中途失败时交付的上一版原样留着
    def deliver(self):

        partial = self.model.with_name(self.model.name + '.partial')
        self.model.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self.saved, partial)
        os.replace(partial, self.model)

        replaced = self.work / 'replaced-dist'
        self.dist.parent.mkdir(parents=True, exist_ok=True)
        if self.dist.exists():
            self.dist.rename(replaced)
        try:
            self.staging.rename(self.dist)
        except OSError:
            if replaced.exists():
                replaced.rename(self.dist)
            raise
        if replaced.exists():
            shutil.rmtree(replaced)
        print(f'delivered {self.model} and {self.dist}')

    # ---------- 整体流程 ----------

    # 关掉编辑器里所有文档（上一次的输出、另一个版本留着的），清空中间文件目录。编辑器的内存只涨不回，留着另一个
    # 版本的文档再建会多占约 7 GB；close_saved 拒绝关有未存改动的文档，这时构建在动手前就报错停下，不丢别人的改动。
    # 交付的模型和运行包不在这里动（deliver 在最后换上新的）
    async def clear_outputs(self, call):

        status   = await call('status')
        self.pid = status['editor_pid']
        for row in status['documents']:
            await call('close_saved', document_uid=row['document_uid'], wait_seconds=30)
        shutil.rmtree(self.work, ignore_errors=True)

    # 构建进度一行：阶段、开始以来的秒数、编辑器进程的工作集与私有内存、整机空闲内存；构建被内存看门狗停下时据此查是哪一段
    def progress(self, stage):

        working, private, free = memory(self.pid)
        print(f'{stage:40s} {time.time() - self.start:5.0f} s   editor working set {working:5.2f} GB, private {private:5.2f} GB; free {free:5.2f} GB', flush=True)

    async def run(self):

        self.start = time.time()
        async with cubism() as call:
            await self.clear_outputs(call)
            self.progress('start')
            try:
                # 1. 载入与布网，派生锚点
                await self.load(call)
                self.prepare()

                # 2. 变形器树
                await self.build_tree(call)
                self.progress('deformers')

                # 3. 参数与关键形：先变形器，再按部件文件夹分组，每组两批批量编辑（加键、写关键形），每组之后打印一行
                await self.make_params(call)
                self.eye_lines()
                foldered = {name for names in self.data['folders'].values() for name in names}
                groups   = {'deformers': list(self.deformers.values()), **{f: [self.parts[n] for n in names] for f, names in self.data['folders'].items()},
                            'parts in no folder': [p for n, p in self.parts.items() if n not in foldered]}
                for group, members in groups.items():
                    forms = await self.keyforms(call, [obj for obj in members if obj['motions']])
                    self.progress(f'keyforms {group} ({forms})')

                # 4. 物理
                await self.physics(call)
                self.progress('physics')

                # 5. 贴图集、保存与核对
                await self.atlas(call)
                self.progress('atlas')
                await self.save(call)
                self.progress('save and reopen check')

                # 6. 动作、表情与运行包
                await self.package(call, self.motions(), await self.expressions(call))
                self.progress('export')

                # 7. 换上交付件
                self.deliver()
                self.progress('deliver')
            except BaseException:
                # 半成品存到 local/work/rig/<版本>/failed.cmo3 再关闭，编辑器里不留未保存的文档
                if self.doc is None:
                    raise
                failed = self.work / 'failed.cmo3'
                failed.unlink(missing_ok=True)
                await self.save_as(call, failed)
                await call('close_saved', document_uid=self.doc, wait_seconds=30)
                raise


if __name__ == '__main__':
    asyncio.run(Rig(sys.argv[1]).run())


# fmt: on
