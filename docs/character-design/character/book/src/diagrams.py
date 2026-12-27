# fmt: off

# 书内矢量图，坐标随各图的 viewBox 等比缩放。
#   1. 封面星轨、土星线徽、装饰条码和双圈作息图。
#   2. 在裁切后的正视图上按原稿坐标标记六个观察点。
#   3. 观测速写、宿舍平面、地标和人际关系示意图。
# 使用：build_book.py 调用 diagrams() 取得 HTML 模板中的图形。

from math import cos, sin, tau

from catalogue import CROPS, ORBIT

INK   = '#52627C'
GOLD  = '#B88836'
TRACK = ['#414966', '#6893A9', '#D8AA59', '#AE7564', '#9284A2']


# 在页面中内联图形，让文字和路径随页面一起打印
def svg(w, h, label, body):

    return f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="{label}" fill="none" stroke="currentColor">{body}</svg>'


def label(x, y, text, size=15, color=INK):

    return f'<text x="{x}" y="{y}" font-size="{size}" text-anchor="middle" stroke="none" fill="{color}">{text}</text>'


def planet():

    return svg(240, 160, '土星线徽', """
      <g transform="rotate(-24 120 80)" stroke-width="1.5">
        <circle cx="120" cy="80" r="48"/>
        <path d="M74 67 C-72 78 32 111 196 97 Q282 82 166 67 M76 62 C-76 72 9 124 208 102 Q293 79 164 62"/>
        <path d="M79 56 Q120 67 161 56 M76 61 Q120 72 164 61 M85 113 Q120 121 155 113" opacity=".6"/>
      </g>
      <path d="M36 31l2 9 9 2-9 2-2 9-2-9-9-2 9-2z M199 104l2 8 8 2-8 2-2 8-2-8-8-2 8-2z" fill="currentColor"/>
      <circle cx="67" cy="23" r="2"/><circle cx="164" cy="142" r="1.8"/><circle cx="218" cy="80" r="2"/>""")


def sky():

    curves = ''.join(f'<ellipse cx="353" cy="-155" rx="{r}" ry="{r * 0.62}" opacity=".5"/>' for r in (362, 379, 408, 674, 687, 699))
    stars  = ''.join(f'<circle cx="{x}" cy="{y}" r="{r}" fill="currentColor" stroke="none"/>' for x, y, r in [
        (54, 70, 1.8), (175, 117, 1), (699, 110, 2), (721, 159, 1.5), (893, 53, 2), (67, 275, 2),
        (901, 284, 2), (936, 318, 1), (119, 352, 1.5), (746, 371, 1.5), (483, 49, 1.5), (226, 290, 1.5),
    ])

    # 星轨从书名两边渐隐，给中英文题字留净空
    fade = '''<defs><linearGradient id="fade" gradientUnits="userSpaceOnUse" x1="0" x2="1000"><stop offset="0" stop-color="#D8AA59"/>
      <stop offset=".18" stop-color="#D8AA59"/><stop offset=".32" stop-color="#D8AA59" stop-opacity="0"/>
      <stop offset=".68" stop-color="#D8AA59" stop-opacity="0"/><stop offset=".82" stop-color="#D8AA59"/>
      <stop offset="1" stop-color="#D8AA59"/></linearGradient></defs>'''
    tracks = fade + f'<g stroke="url(#fade)">{curves}</g>'
    return svg(1000, 420, '星轨', tracks + stars + '<path d="M140 175v34m-17-17h34m690-37v40m-20-20h40M259 65v20m-10-10h20" stroke-width="1.6"/>')


def barcode():

    x    = 0
    bars = ''
    for width in '121132141212212311142113211113421112131123321211121321122114112':
        bars += f'<rect x="{x}" y="0" width="{width}" height="31"/>'
        x    += int(width) + 2

    return svg(x, 32, '装饰条码', f'<g fill="currentColor" stroke="none">{bars}</g>')


def minutes(clock):

    h, m = map(int, clock.split(':'))

    return h * 60 + m


# 午夜在正上方。用各段起点与终点在圆周上的投影绘制圆弧
def clock_face():

    parts = []
    for r, items in zip((156, 116), ORBIT, strict=True):
        parts.append(f'<circle cx="210" cy="210" r="{r}" stroke="#E9E3DC" stroke-width="30"/>')
        for start, end, k in items:
            a    = minutes(start) * tau / 1440
            b    = minutes(end) * tau / 1440
            x, y = 210 + r * sin(a), 210 - r * cos(a)
            u, v = 210 + r * sin(b), 210 - r * cos(b)
            parts.append(f'<path d="M{x:.2f} {y:.2f} A{r} {r} 0 0 1 {u:.2f} {v:.2f}" stroke="{TRACK[k]}" stroke-width="29"/>')
    for i in range(96):
        a = i * tau / 96
        d = 176 if i % 4 == 0 else 181
        parts.append(f'<path transform="rotate({i * 3.75} 210 210)" d="M210 26 V{210 - d}"/>')
        if i % 12 == 0:
            parts.append(label(210 + 199 * sin(a), 215 - 199 * cos(a), f'{i // 4:02}', 16))

    parts.append(label(210, 207, '24 h', 44))
    parts.append(label(210, 237, '周四  /  周六', 17, GOLD))

    return svg(420, 420, '外圈周四，内圈周六的二十四小时作息', ''.join(parts))


# 图层跟随裁切图尺寸。原图像素 y 减去裁切框顶端即为图内位置
def ruler(key, marks, target, title, scale):

    _, (left, top, right, bottom) = CROPS[key]
    w, h = right - left, bottom - top
    rows = []
    for text, y in zip('顶颏肩腰膝地', marks, strict=True):
        offset = {'颏': -8, '肩': 9}.get(text, 0)
        rows.append(f'<path d="M0 {y - top}h{w}" opacity=".6" stroke-width="2"/>' + label(w + 20, y - top + 9 + offset, text, 27))

    y = marks[0] - top + (marks[-1] - marks[0]) / target
    rows.append(f'<path d="M0 {y:.2f}h{w}" stroke="{GOLD}" stroke-width="5" stroke-dasharray="12 5"/>')
    lines = svg(w + 42, h, title, ''.join(rows))

    return f'<div style="width:{(w + 42) * scale}mm"><img style="width:{w * scale}mm" src="assets/{key}.webp" alt="{title}">{lines}</div>'


def sketch():

    stars = ''.join(f'<circle cx="{x}" cy="{y}" r="{r}" fill="{INK}"/>' for x, y, r in [
        (58, 40, 1.6), (111, 148, 1.4), (239, 44, 2), (273, 112, 1.4), (365, 62, 1.7), (408, 32, 2),
        (411, 136, 1.2), (448, 59, 3), (458, 78, 3), (470, 99, 2.3), (467, 97, 1.8), (472, 94, 1.2),
        (481, 120, 3), (481, 130, 2), (521, 40, 1.2), (541, 101, 1.8), (580, 58, 1), (566, 148, 2),
    ])
    # 内页的铅笔淡痕沿亮核向两侧散开
    cloud = f"""
      <defs><radialGradient id="mist" cx=".48" cy=".52"><stop stop-color="{INK}" stop-opacity=".36"/>
        <stop offset="1" stop-color="{INK}" stop-opacity="0"/></radialGradient></defs>
      <g stroke="none" fill="url(#mist)">
        <ellipse cx="466" cy="99" rx="79" ry="44"/><ellipse cx="475" cy="99" rx="29" ry="23"/>
        <ellipse cx="513" cy="88" rx="47" ry="15" transform="rotate(-34 513 88)"/>
        <ellipse cx="424" cy="91" rx="52" ry="16" transform="rotate(26 424 91)"/>
      </g>
      <g opacity=".31" stroke-width="1" stroke-linecap="round">
        <path d="M362 61 Q405 62 431 87 T477 100 Q500 112 535 72 L554 56"/>
        <path d="M388 70 Q407 72 438 101 Q462 102 463 109 M480 105 Q512 106 528 85"/>
        <path d="M414 74 Q447 97 452 93 L461 90 L474 98 L490 85 Q512 82 532 59"/>
        <path d="M393 83 Q424 89 438 112 Q444 124 465 126 M489 125 Q515 120 530 97"/>
        <path d="M421 107 Q437 130 461 139 M458 116 Q474 110 487 114 L504 108"/>
        <path d="M465 89 Q462 80 468 77 Q478 81 474 84 M484 99 Q491 91 501 91"/>
      </g>"""
    planet_lines = ''.join(f'<path d="M{154 - r} {y} q{r} 8 {2*r} 0"/>' for y, r in [(63, 25), (68, 30), (72, 32), (106, 33), (112, 29)])

    return svg(620, 178, '铅笔速写示例，左土星，右猎户座大星云', f"""
      <g transform="rotate(-23 154 90)" stroke-width="1.5">
        <circle cx="154" cy="90" r="37"/>{planet_lines}
        <path d="M120 76 C-19 82 92 118 225 102 Q291 85 188 76 M122 72 C-54 83 105 126 230 105 Q307 84 186 72"/>
      </g><path d="M310 0v178" opacity=".3"/>{cloud}{stars}""")


def plan():

    items  = [('书桌', 142, 55), ('窗', 22, 109), ('纸箱', 71, 157), ('座椅', 149, 123), ('梯', 256, 119)]
    shapes = ''.join(label(x, y, title, 14) for title, x, y in items)

    return svg(300, 201, '单席宿舍平面图', f"""
      <path d="M34 176V16H286V176H182M34 176H108M37 65v62" stroke-width="3"/>
      <path d="M42 26H240V84H42zM45 129h52v40H45zM241 28v61h34V28zM241 48h34M241 68h34"/>
      <rect x="122" y="97" width="55" height="42" rx="8"/>
      <path d="M150 173Q212 168 219 108L253 90" stroke="{GOLD}" stroke-width="2" stroke-dasharray="5 4"/>{shapes}""")


def campus():

    # 各地标以圆心为原点。银杏叶、倾斜的停车架、钟面和观测镜都有自己的轮廓。
    places = [
        ('银杏树', 79, 68, '''
         <path d="M0 9Q-5 3-20 0Q-21-14-8-17L-3-12L0-19Q16-19 20-2Q6 2 0 9Z" fill="#F3D99D"/>
         <path d="M-12-7Q-1 1 0 9Q1 13 6 18M0 7Q3-2 10-10M-3-12L0 7"/>'''),
        ('歪车架', 246, 84, '''
         <path d="M-19 15H21M-16 15L-11-13Q-10-17-6-17H8Q13-17 12-12L8 15" stroke="#B88836"/>
         <circle cx="-10" cy="7" r="7"/><circle cx="13" cy="7" r="7"/>
         <path d="M-10 7L-4-4H9L0 7H-10M0 7L-6-8M-9-8H-3M13 7L7-10H12"/>'''),
        ('教学楼', 430, 61, '''
         <path d="M-20 16H20M-17 16V-5H-7M7-5H17V16M-7 16V-12L0-18L7-12V16M-3 16V7H3V16"/>
         <circle cy="-6" r="4" fill="#F3D99D"/><path d="M0-8V-6L2-5M-13 0H-11M11 0H13M-13 6H-11M11 6H13"/>'''),
        ('二楼食堂', 605, 82, '''
         <path d="M-18-2H18Q16 10 6 12H-6Q-16 10-18-2Z" fill="#ECD9CA"/>
         <path d="M-7 12V15H7V12M-16-2Q-14-10-8-7Q-5-13 1-8Q9-10 12-2M5-5L14-19M10-5L19-16M-10-12Q-14-15-10-18"/>'''),
        ('奶茶窗口', 537, 219, '''
         <path d="M-12-6H12L9 17H-9Z" fill="#F3D99D"/><path d="M-14-6V-10H14V-6ZM1-10L6-19H11M-11 2Q-6-1 0 2T11 2"/>
         <path d="M0 5L1 8L5 8L2 10L3 13L0 11L-3 13L-2 10L-5 8L-1 8Z" fill="#FAF6F0" stroke-width="1.3"/>'''),
        ('图书馆', 320, 235, '''
         <path d="M-19-10V14Q-9 11 0 16Q9 11 19 14V-10" fill="#DCE5EB"/>
         <path d="M-16-15Q-6-15 0-10Q6-15 16-15V9Q6 8 0 13Q-6 8-16 9Z" fill="#FAF6F0"/>
         <path d="M0-10V13M-12-7L-5-5M-12-1L-5 1M5-5L12-7M5 1L12-1"/>'''),
        ('天台', 106, 215, '''
         <path d="M-14 5L4-20L15-12L-3 13Z" fill="#DCE5EB"/><path d="M2-17L13-9M-1-12L-5-15M-7-13L-4-17"/>
         <path d="M-14 15L-13 5A7 7 0 0 1 1 5L3 15Z" fill="#FAF6F0"/><circle cx="-6" cy="5" r="1.8"/>
         <path d="M-17 15H6V18H-17ZM-16-14V-6M-20-10H-12M16 3V9M13 6H19" stroke="#B88836"/>'''),
    ]
    symbols = ''
    for i, (name, x, y, icon) in enumerate(places, 1):
        color    = INK if i <= 4 else GOLD
        symbols += f'''<g transform="translate({x} {y})" stroke="{color}">
          <circle r="36" fill="#FAF6F0" stroke-width="1.4"/><circle r="31" opacity=".32" stroke-dasharray="1 3"/>
          <g stroke="{INK}" stroke-width="1.9" stroke-linejoin="round" stroke-linecap="round">{icon}</g>
          <circle cx="29" cy="-24" r="12" fill="{color}"/>{label(29, -19, f'{i:02}', 13, '#FFFFFF')}
          {label(0, 59, name, 17)}</g>'''

    return svg(686, 320, '沿银杏树、歪车架、教学楼去二楼食堂，课后去奶茶窗口、图书馆和天台', f"""
      <g stroke="#E3DDD2">
        <path d="M0 177C152 117 347 205 686 147M0 185C152 125 347 213 686 155" stroke-width="2"/>
        <path d="M168 0L151 126M177 0L160 126M370 0L364 63M488 0L475 113M419 214L408 320M428 214L417 320"/>
        <path d="M0 248L41 235L53 296L0 310M197 184L256 192L251 233L192 225ZM623 199L686 181M631 208L686 192"/>
      </g>
      <path d="M79 68H155Q168 68 179 76T205 84H246H306Q320 84 331 72T358 61H430H489Q504 61 516 72T542 82H605" stroke-width="3"/>
      <path d="M139 63L147 68L139 73M293 79L301 84L293 89M473 56L481 61L473 66" stroke-width="2" fill="#F5F1E9"/>
      <path d="M605 82C693 105 641 218 537 219L320 235L106 215M349 63Q377 151 320 235" stroke="{GOLD}" stroke-width="2.4" stroke-dasharray="6 5"/>
      <g stroke="{GOLD}" fill="#FAF6F0" stroke-width="2"><circle cx="349" cy="62" r="4"/>
        <circle cx="211" cy="225" r="3.5"/><circle cx="438" cy="226" r="3.5"/></g>
      <g transform="translate(628 261)" stroke="{GOLD}"><circle r="18"/><path d="M0-25V25M-25 0H25"/>
        <path d="M-5 0L0-18L5 0L0 18Z" fill="#D8AA59"/></g>
      {symbols}""")


def relations():

    groups = [
        ('线上',  49, '#64869E', ('熟人群友', '新人')),
        ('校园', 154, '#857692', ('天文社学长', '室友', '宿管')),
        ('家里', 244, '#AD7742', ('小黑',)),
    ]
    branches = ''
    for group, y, color, names in groups:
        branches += f'''<g stroke="{color}" stroke-width="1.6">
          <path d="M54 146C104 146 94 {y} 143 {y}"/>
          <circle cx="144" cy="{y}" r="27" fill="#FAF6F0"/><circle cx="144" cy="{y}" r="23" fill="{color}" fill-opacity=".10" stroke="none"/>
          {label(144, y+6, group, 16, color)}'''
        for i, name in enumerate(names):
            row       = y + (2*i - len(names) + 1) * 17
            branches += f'<path d="M171 {y}C199 {y} 189 {row} 217 {row}"/><circle cx="217" cy="{row}" r="3.4" fill="{color}"/>'
            branches += label(270, row+6, name, 16)
        branches += '</g>'

    return svg(326, 292, '小青的线上、校园和家中伙伴', f"""
      {branches}<g transform="translate(51 146)">
        <circle r="44" stroke="{GOLD}" stroke-dasharray="1 4"/><circle r="37" fill="#30374B"/>
        <path d="M-23-19L-20-13L-14-12L-20-10L-23-4L-25-10L-31-12L-25-13Z" fill="#D8AA59" stroke="none"/>
        {label(2, 9, '小青', 20, '#FAF6F0')}<circle cx="29" cy="-33" r="4" stroke="none" fill="#D8AA59"/>
      </g>""")


def diagrams():

    rulers  = ruler('front', (86, 238, 263, 405, 717, 997), 6, '标准版正面', 0.105)
    rulers += ruler('small', (204, 459, 480, 573, 796, 919), 2.8, 'Q 版正面', 0.112)
    legend  = ''.join(f'<span style="--chip:{tone}">{name}</span>' for tone, name in zip(TRACK, ['睡眠', '课程', '出门', '用餐', '休闲'], strict=True))

    return {
        'trails': sky(), 'planet': planet(), 'barcode': barcode(), 'clock': clock_face(), 'legend': legend,
        'rulers': rulers, 'sketch': sketch(), 'floor': plan(), 'map': campus(), 'network': relations(),
    }

# fmt: on
