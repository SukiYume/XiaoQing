# fmt: off

# 打包发布成品：将 dist/ 下已构建的各套产物分别压缩到 local/release/，方便上传 GitHub Releases 或离线分发。
#   1. 逐项检查源目录是否存在，缺失项跳过并打印提示，不因未构建某个目标而中断。
#   2. 写入临时 zip 后原子替换正式文件，避免半成品残留。
#   3. 单独复制 32 页设定资料集 PDF，便于直接在线阅览或下载。
# 输出：local/release/xiaoqing-*.zip 与 xiaoqing-character-book.pdf。
# 运行：python docs/character-design/live2d/tools/package_release.py

import shutil
import zipfile
from pathlib import Path

ROOT    = Path(__file__).resolve().parents[2]
DIST    = ROOT / 'dist'
RELEASE = ROOT / 'local' / 'release'

ARCHIVES = [
    ('xiaoqing-live2d-models.zip',        'models',      'models'),
    ('xiaoqing-desktop-pet-win64.zip',    'desktop-pet', 'xiaoqing-desktop-pet'),
    ('xiaoqing-web-pet.zip',              'web-pet',     'web-pet'),
    ('xiaoqing-codex-pet.zip',            'codex-pet',   'codex-pet'),
    ('xiaoqing-character-book-reader.zip', 'book',       'xiaoqing-character-book'),
]

BOOK_PDF = DIST / 'book' / 'xiaoqing-character-book.pdf'


# 把 source_dir 下全部文件写入 zip（按 arc_root 作为压缩包顶层目录），写完后原子改名
def pack_dir(source_dir, archive_path, arc_root):

    tmp_path = archive_path.with_suffix('.zip.tmp')
    files    = sorted(p for p in source_dir.rglob('*') if p.is_file())
    with zipfile.ZipFile(tmp_path, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6, strict_timestamps=False) as zf:
        for item in files:
            zf.write(item, Path(arc_root) / item.relative_to(source_dir))
    tmp_path.replace(archive_path)

    return len(files), archive_path.stat().st_size


if __name__ == '__main__':

    # 1. 准备发布输出目录
    RELEASE.mkdir(parents=True, exist_ok=True)

    # 2. 按清单逐项打包已构建的 dist/ 子目录
    for archive_name, src_name, arc_root in ARCHIVES:
        src_dir = DIST / src_name
        if not src_dir.is_dir():
            print(f'跳过 {archive_name}（未找到 {src_dir}）')
            continue
        dst_zip      = RELEASE / archive_name
        count, size  = pack_dir(src_dir, dst_zip, arc_root)
        print(f'{dst_zip}  ({count} 个文件, {size / 1024 / 1024:.2f} MB)')

    # 3. 单独复制 32 页设定资料集 PDF
    if BOOK_PDF.is_file():
        dst_pdf = RELEASE / 'xiaoqing-character-book.pdf'
        tmp_pdf = dst_pdf.with_suffix('.pdf.tmp')
        shutil.copyfile(BOOK_PDF, tmp_pdf)
        tmp_pdf.replace(dst_pdf)
        print(f'{dst_pdf}  ({dst_pdf.stat().st_size / 1024 / 1024:.2f} MB)')
    else:
        print(f'跳过 xiaoqing-character-book.pdf（未找到 {BOOK_PDF}）')

# fmt: on
