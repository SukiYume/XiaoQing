# fmt: off

# 从图册和书稿生成《小青》。一份书页同时用于印刷和离线阅读。
#   1. 收集图版，在书用副本上统一纸色、裁出局部并排齐三视图。
#   2. Chrome 量取版面尺寸，按印刷尺寸编码图片，核对两个版本的边界与比例。
#   3. 打印后校正 A4 纸张取整误差，检查页数与文件大小。
# 输出：dist/book/ 下的两份 HTML、插图目录和 PDF。
# 运行：python docs/character-design/character/book/src/build_book.py

import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from string import Template

import numpy as np
from catalogue import (
    CHAPTERS,
    COLOURS,
    CROPS,
    DRESS,
    MODELS,
    OUTFITS,
    PAGES,
    PARAMS,
    PLATES,
    SCENES,
)
from diagrams import diagrams
from PIL import Image, ImageOps
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, NameObject, NumberObject
from scipy.ndimage import binary_fill_holes

SRC    = Path(__file__).resolve().parent
BOOK   = SRC.parent
CHAR   = BOOK.parent
DESIGN = CHAR.parent
ROOT   = DESIGN.parents[1]
STAGE  = ROOT / 'plugins/xiaoqing_life/site/assets'
DEST   = DESIGN / 'dist/book'
A4     = (210 * 72 / 25.4, 297 * 72 / 25.4)
PAPER  = (250, 246, 240)


# 用四边的中位色估计纸白。只沿与外沿相通的浅色区域渐变，保护轮廓内的肤色和织物。
# 单独截出的转面图还需消去穿过整排的浅色辅助线。
def match_paper(image, guides=False):

    rgb     = np.asarray(image, dtype=np.int16)
    edge    = np.concatenate((rgb[0], rgb[-1], rgb[:, 0], rgb[:, -1]))
    white   = np.median(edge, axis=0).astype(np.int16)
    delta   = np.abs(rgb - white).max(axis=2)
    limit   = 50 if guides else 8
    opacity = np.clip((limit + 9 - delta) / 9, 0, 1)
    opacity[binary_fill_holes(delta >= limit + 9)] = 0
    mask    = Image.fromarray(np.rint(255 * opacity).astype(np.uint8))

    return Image.composite(Image.new('RGB', image.size, PAPER), image, mask)


# 三列共用同一画框。颅顶与鞋底分别落在第 81、1401 行，留足呆毛和鞋下的空间。
def dress_view(image, center, crown, sole):

    scale = (sole - crown) / 1320
    left  = center - 393 * scale
    top   = 64 + crown - 81 * scale
    box   = (left, top, left + 786 * scale, top + 1460 * scale)
    sheet = ImageOps.expand(image, border=(0, 64), fill=PAPER)

    return sheet.resize((786, 1460), Image.Resampling.LANCZOS, box=box)


# 根据正文引用收集图片，保持整个 dist 目录可移动
def collect_images(folder):

    folder.mkdir()
    files = {f'A{i:02}': (BOOK / 'assets' / f'{name}.webp', DESIGN / 'local/raw-png/book' / f'{name}.png') for i, name in enumerate(PLATES, 1)}
    for edition, prefix, indices in [('standard', 'S', range(1, 9)), ('chibi', 'Q', (1, 2, 3, 6, 7, 8))]:
        for i in indices:
            webp                     = next((CHAR / 'sheets' / edition).glob(f'{i:02}-*.webp'))
            png                      = DESIGN / 'local/raw-png/sheets' / edition / webp.with_suffix('.png').name
            files[f'{prefix}{i:02}'] = (webp, png)

    for key, (file, png) in files.items():
        with Image.open(png if png.exists() else file) as original:
            image = original.convert('RGB')
        if key == 'A01':
            top   = image.height - round(image.width * 297 / 210)
            image = image.crop((0, top, image.width, image.height))
        elif key not in ('A04', 'A10', 'A11'):
            image = match_paper(image, guides=key == 'A06')

        if key not in ('S08', 'A06'):
            image.save(folder / f'{key}.webp', lossless=True, method=2)
        for name, (source, box) in CROPS.items():
            if key == source:
                detail = image.crop(box)
                if key == 'S02':
                    detail = match_paper(detail, guides=True)
                detail.save(folder / f'{name}.webp', lossless=True, method=2)
        for name, (source, center, crown, sole) in DRESS.items():
            if key == source:
                view = dress_view(image, center, crown, sole)
                view.save(folder / f'{name}.webp', lossless=True, method=2)

    for model in MODELS:
        with Image.open(DESIGN / 'dist/models' / model / 'icon.png') as icon:
            icon.save(folder / f'{model}.webp', lossless=True)
    for key, _, _ in SCENES:
        shutil.copyfile(STAGE / f'{key}.webp', folder / f'{key}.webp')
    shutil.copyfile(STAGE / 'travel/2026-11-17/1.webp', folder / 'lisbon.webp')
    shutil.copyfile(DESIGN / 'dist/codex-pet/spritesheet.webp', folder / 'pet.webp')


# 场景标识和句子位置来自书目，台词直接取自观测站
def scene_gallery():

    source = (STAGE / 'stage.js').read_text(encoding='utf8')
    cards  = []
    for key, kind, index in SCENES:
        scene = source.split(f'  {key}: {{', 1)[1].split('\n  }', 1)[0]
        name  = re.search(r'name: "([^"]+)"', scene)[1]
        lines = json.loads(re.search(rf'{kind}: (\[.*?\])', scene)[1])
        cards.append(f'<figure><img src="assets/{key}.webp" alt="{name}"><figcaption><b>{name}</b>{lines[index]}</figcaption></figure>')

    return ''.join(cards)


def book_tables():

    contents = ''
    for i, (n, title, en, description) in enumerate(CHAPTERS):
        end       = CHAPTERS[i + 1][0] - 1 if i + 1 < len(CHAPTERS) else 31
        contents += f'<a href="#p{n}"><small>{en}</small><h3>{title}</h3><p>{description}</p><strong>{n:02}–{end:02}</strong></a>'

    palette = ''
    key     = ''
    for name, hexcode, material in COLOURS:
        rgb      = ' '.join(str(v) for v in bytes.fromhex(hexcode))
        chip     = f'<span style="background:#{hexcode}"></span>'
        palette += f'<div>{chip}<b>{name}</b>　{material}<code>#{hexcode}<br>{rgb}</code></div>'
        key     += chip

    outfits = ''
    for i, (name, when, upper, lower, shoes, hair, origin) in enumerate(OUTFITS, 1):
        outfits += (f'<tr><td><b>{i:02}　{name}</b><br>{when}</td><td>{upper}<br>{lower}</td>'
                    f'<td>{shoes}<br>{hair}</td><td>{origin}</td></tr>')
    params = ''.join(f'<tr><td><code>{k}</code></td><td>{v}</td></tr>' for k, v in PARAMS)
    models = ''.join(f'<figure><img src="assets/{key}.webp" alt="{name}头像"><figcaption><b>{name}</b><code>{key}</code></figcaption></figure>'
                     for key, name in MODELS.items())

    return {'contents': contents, 'key': key, 'palette': palette, 'outfits': outfits, 'models': models, 'params': params, 'scenes': scene_gallery()}


# 偶页左侧为外口，奇页右侧为外口。封面、扉页和封底不挂页眉
def compose():

    source   = Template((SRC / 'pages.html').read_text(encoding='utf8')).substitute(book_tables(), **diagrams())
    sections = re.split(r'<!-- (\d\d) -->', source)[1:]
    numbers  = list(map(int, sections[::2]))
    if numbers != list(range(1, 33)) or len(PAGES) != 32:
        raise ValueError(f'书页顺序有误 {numbers}')
    pages  = []
    drawer = []
    for n, ((layout, title, subtitle), body) in enumerate(zip(PAGES, sections[1::2], strict=True), 1):
        chapter = max(i for i, ch in enumerate(CHAPTERS) if n >= ch[0])
        english = CHAPTERS[chapter][2]
        running = '小青　·　公式角色设定资料集' if n % 2 == 0 else english
        header  = f'<header>{running}</header><footer><b>{n:02}</b><span>XIAOQING　 /　 01</span></footer>'
        if n in (1, 2, 32):
            header = ''

        heading = f'<div class="heading"><h2>{title}</h2><small>{subtitle}</small></div>'
        if layout == 'chapter-sheet':
            heading = f'<div class="heading"><strong>{chapter:02}</strong><div><small>{chapter:02} / {english.upper()}</small><h2>{title}</h2></div></div>'
        if n in (1, 2, 4, 32):
            heading = ''
        pages.append(f'<section class="book-page tpl-{layout}" id="p{n}" aria-label="{n} {title}">{header}<div class="body">{heading}{body}</div></section>')
        drawer.append(f'<a href="#p{n}"><span>{n:02}</span>{title}</a>')

    return '\n'.join(pages), ''.join(drawer)


# 同一套版式在两种入口中内联，印刷文件独立于阅读器的翻页脚本
def write_html(folder):

    pages, drawer = compose()
    style         = (SRC / 'book.css').read_text(encoding='utf8')
    head          = ('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
             f'<title>小青 · 公式角色设定资料集</title><style>{style}</style>')
    reader = Template((SRC / 'reader.html').read_text(encoding='utf8')).substitute(pages=pages, drawer=drawer)
    check  = (SRC / 'check.js').read_text(encoding='utf8')
    (folder / 'index.html').write_text(head + reader, encoding='utf8')
    (folder / 'print.html').write_text(f'{head}<body>{pages}<script>{check}</script></body></html>', encoding='utf8')


# 限定在独立配置目录中运行无头 Chrome
def chrome_run(command, *args):

    result = subprocess.run([*command, *args], capture_output=True, timeout=120, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode:
        raise RuntimeError(result.stderr.decode('utf8', 'replace')[-1600:])

    return result.stdout.decode('utf8')


def check_layout(command, page):

    dom   = chrome_run(command, '--dump-dom', '--virtual-time-budget=5000', page.as_uri() + '?check')
    check = re.search(r'<output id="check">(.+?)</output>', dom)
    if not check:
        raise RuntimeError('Chrome 未返回页面检查结果')
    report = json.loads(check[1])
    widths = report.pop('widths')
    print(page.parent.name, report)
    if report['pages'] != 32 or report['errors']:
        raise ValueError('排版检查未通过')

    return widths


# 浏览器每英寸 96 个 CSS 像素。按最大用图宽度选取印刷采样密度，保留原图给阅读器放大。
# 透明图保留透明通道，其他图用不抽色的 JPEG 直接嵌入 PDF，文字和矢量图留给浏览器。
def press_copy(folder, widths):

    press = folder / 'press'
    press.mkdir()
    html = (folder / 'print.html').read_text(encoding='utf8')
    for source, width in widths.items():
        with Image.open(folder / source) as image:
            inches = width / 96
            pixels = round(min(294 * inches, max(256 * inches, image.width)))
            height = round(pixels * image.height / image.width)
            bitmap = image.resize((pixels, height), Image.Resampling.LANCZOS)
        stem = Path(source).stem
        if 'A' in bitmap.getbands():
            path = press / f'{stem}.png'
            bitmap.save(path)
        else:
            path = press / f'{stem}.jpg'
            bitmap.save(path, quality=95, subsampling=0, optimize=True)
        html = html.replace(f'src="{source}"', f'src="{path.name}"')

    page = press / 'print.html'
    page.write_text(html, encoding='utf8')

    return page


def print_book(chrome, folder):

    command = [chrome, '--headless=new', '--disable-gpu', '--no-first-run', '--disable-extensions', f'--user-data-dir={folder / "profile"}']
    widths  = check_layout(command, folder / 'print.html')
    page    = press_copy(folder, widths)
    check_layout(command, page)
    draft = folder / 'chrome.pdf'
    chrome_run(command, '--no-pdf-header-footer', f'--print-to-pdf={draft}', page.as_uri())
    pdf = PdfWriter()
    pdf.append(PdfReader(draft, strict=True), import_outline=False)
    pdf.pdf_header = '%PDF-1.7'
    if len(pdf.pages) != 32:
        raise ValueError(f'分页结果为 {len(pdf.pages)} 页')

    # Chrome 按设备点取整。只做等比放大和纸边裁齐，保留原始字形和图像比例
    for sheet in pdf.pages:
        w, h = map(float, (sheet.mediabox.width, sheet.mediabox.height))
        if max(abs(w - A4[0]), abs(h - A4[1])) > 1:
            raise ValueError(f'纸型异常 {w} × {h} pt')
        sheet.scale_by(max(A4[0] / w, A4[1] / h, 1))
        sheet.mediabox.upper_right = A4
        sheet.cropbox.upper_right  = A4

        # JPEG 会使纸白漂移一级，末尾色块也可能取整。以至少三个角相同的纸白做单色蒙版。
        for item in sheet.images:
            if not item.name.endswith('.jpg'):
                continue
            image   = item.image
            corners = [image.getpixel((x, y)) for x in (0, image.width - 1) for y in (0, image.height - 1)]
            color   = max(corners, key=corners.count)
            if corners.count(color) >= 3 and all(abs(a - b) <= 1 for a, b in zip(color, PAPER, strict=True)):
                obj                      = item.indirect_reference.get_object()
                obj[NameObject('/Mask')] = ArrayObject([NumberObject(c) for c in color for _ in range(2)])

    pdf.add_metadata({'/Title': '小青 · 公式角色设定资料集', '/Subject': 'XIAOQING — Official Character Design & Setting Works'})
    for n, name, _, _ in CHAPTERS:
        pdf.add_outline_item(name, n - 1)
    pdf.add_outline_item('封底', 31)
    output = folder / 'xiaoqing-character-book.pdf'
    pdf.write(output)
    pages = PdfReader(output, strict=True).pages
    if len(pages) != 32:
        raise ValueError(len(pages))
    for sheet in pages:
        for box in (sheet.mediabox, sheet.cropbox):
            if abs(float(box.width) - A4[0]) + abs(float(box.height) - A4[1]) > 0.01:
                raise ValueError(box)
    if output.stat().st_size > 25_000_000:
        raise ValueError(f'PDF 超过 25 MB，大小为 {output.stat().st_size:,} 字节')
    print(f'{len(pages)} pages, A4, {output.stat().st_size:,} bytes')


if __name__ == '__main__':

    # 1. 构建环境
    chrome = os.environ.get('CHROME_PATH') or shutil.which('google-chrome') or r'C:\Program Files\Google\Chrome\Application\chrome.exe'
    work   = DESIGN / 'local/work/book-qa'
    work.mkdir(parents=True, exist_ok=True)

    # 2. 生成并检查后再替换输出文件
    with tempfile.TemporaryDirectory(dir=work) as staging:
        folder = Path(staging)
        collect_images(folder / 'assets')
        write_html(folder)
        print_book(chrome, folder)

        (DEST / 'assets').mkdir(parents=True, exist_ok=True)
        for file in [*(folder / 'assets').iterdir(), *folder.glob('*.html'), folder / 'xiaoqing-character-book.pdf']:
            file.replace(DEST / file.relative_to(folder))

# fmt: on
