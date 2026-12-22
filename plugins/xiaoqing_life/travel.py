"""按当地日期收录小青的旅行明信片。"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

from PIL import Image, ImageOps

from core.sdk.interfaces import PluginContextProtocol
from core.shared.lifecycle import to_thread_owned
from core.shared.log import LogEvent

from .stores import life_data_directory

SEED        = Path(__file__).with_name("site") / "assets/travel"
TRAVEL_ZONE = ZoneInfo("Asia/Shanghai")
# 最近这么多张明信片背面的手记原样交给 Codex：新的一句不和它们同一个开头、同一种句子
_RECENT_NOTES = 8
log           = logging.getLogger(__name__)


def travel_entries(root: Path) -> list[dict]:
    return _read_entries(life_data_directory(root) / "travel")


def _read_entries(directory: Path) -> list[dict]:
    entries = {}
    for folder, prefix in ((SEED, "assets/travel"), (directory, "travel-media")):
        for manifest in folder.glob("????-??-??/entry.json"):
            day = manifest.parent.name
            try:
                entry = json.loads(manifest.read_bytes())
                for n, photo in enumerate(entry["photos"], 1):
                    photo["src"] = f"{prefix}/{day}/{n}.webp"
                entries[day] = {
                    "date"   : day,
                    "country": entry["country"],
                    "city"   : entry["city"],
                    "photos" : entry["photos"],
                }
            except (OSError, ValueError, KeyError, TypeError) as exc:
                log.warning(LogEvent("travel.entry_unreadable", day=day, error=exc))
    return [entries[day] for day in sorted(entries, reverse=True)]


def build_travel_prompt(day: date, recent: list[dict], diary: str) -> tuple[str, tuple[str, ...]]:
    """返回送给 Codex 的完整创作指令，以及按角色、场景、成片顺序附上的三张参考图。

    ``recent`` 是已经收进手帐的各站（新的在前）：画过的地方全部列出，最近几张背面的手记原样给出；
    ``diary`` 是她最近的一篇日记，没有时为空。
    """
    assets     = SEED.parent
    references = (
        assets / "travel-character.webp",
        assets / "library.webp",
        SEED / "2026-11-17/1.webp",
    )
    places  = "、".join(f"{stop['country']}·{stop['city']}" for stop in recent)
    history = f"已经画过{places}。" if places else "这是第一站。"
    notes   = [photo["caption"] for stop in recent for photo in stop["photos"]][:_RECENT_NOTES]
    written = "".join(f"\n- {note}" for note in notes)
    prompt  = f"""为天文系大二学生小青画 {day.isoformat()} 的世界旅行明信片。她还没去过那里，画的是本子里想象的旅程。
{history}每天换一个地区，选一个没画过的目的地，画当地可辨认的景观和一件具体的小事。
用内置 GPT Image 生成一至两张独立的 16:9 横幅插画。以第一张附件为人物原设，沿用脸型、五官比例、
灰紫短发与侧边小辫、蓝眼睛、金色星星耳环。她随身带深蓝色观测笔记本，封面有金色土星。
第二张附件给出观测站的游戏插画风格，第三张给出旅行明信片的取景和质感。为新目的地重新构图。
按目的地所在半球、当天季节、当地气候、地形、时段和活动，逐张搭配上衣或外套、下装、鞋和实用装备。
参考图里的校服属于校园场景。
让视线和动作指向她正留意的事物。人物可落在左或右三分线上，给前进或眺望的方向留出空间。
也可取前景侧影，让她融入中景街巷的人群，或在开阔地貌中只留远处小径上的小小身影。
像抓拍一样捕捉动作和神态，避免反复居中站立、对镜微笑。例如蹲下凝神细看潮池，仰头举起望远镜时
惊讶地挑眉，或靠栏翻笔记时被风吹乱头发，眯眼轻笑。
不同明信片轮换景别和焦段。广角大远景或全景交代地貌与路线，中焦中景表现她与人或物的互动，
长焦压缩街巷、楼群或山脊的层次，半身近景或局部特写用浅景深突出眼神、手势或手中物件。
画两张时选同一目的地的两个时段，让景别、焦段、人物占比、机位角度、动作和光线都拉开差异。
例如清晨用广角从高处俯拍她沿岸行走，黄昏用中长焦从侧面平视近拍她低头速写。衣着和器材随活动变化。
每张插画铺满画面，无字、无边框、无水印。
逐张查看生成结果，替小青在每张明信片背面写一句中文手记。这本旅行手帐的扉页上写着
“想去的地方，先画成一张明信片”，翻的人都知道里面是她照着资料想象着画的；背面是她画完随手写给自己看的一句。
{f"她最近的一篇日记：{diary}" if diary else "她还没写过日记。"}
{f"前几张背面写的是（每一张的开头和句子都不一样，这一张也换一种）：{written}" if written else "这是手帐里的第一句手记。"}
把新图依次复制为 {day}-1.png 和可选的 {day}-2.png，放进本任务的图片产物目录。参考图仅用作输入。
最终回复先给出以下格式的 JSON，再按插件约定列出图片链接。captions 依文件编号排列。
{{"country":"国家或地区","city":"城市或地点","captions":["第一张图的手记"]}}"""
    return prompt, tuple(str(path.resolve(strict=True)) for path in references)


def already_published(directory: Path, day: date) -> bool:
    return any((folder / day.isoformat() / "entry.json").is_file() for folder in (SEED, directory))


async def generate_travel_day(context: PluginContextProtocol, day: date, diary: str) -> None:
    directory = context.data_dir / "travel"
    try:
        if already_published(directory, day):
            return
        recent   = await asyncio.to_thread(_read_entries, directory)
        generate = context.capabilities.services.get("codex.travel_postcards")
        if generate is None:
            raise RuntimeError("旅行绘图服务未加载")
        prompt, references = build_travel_prompt(day, recent, diary)
        result = await generate({"prompt": prompt, "references": references})
        if result["status"] != "done":
            raise RuntimeError(f"Codex 任务状态 {result['status']}")
        text = result["final_text"]
        entry, _ = json.JSONDecoder().raw_decode(text[text.index("{") :])
        captions = entry["captions"]
        if not isinstance(captions, list) or len(captions) not in (1, 2):
            raise ValueError("旅行手记与图片数量应为一至两组")
        files = result["images_by_name"]
        names = [f"{day}-{n}.png" for n in (1, 2)]
        if [name for name in names if name in files] != names[: len(captions)]:
            raise ValueError("旅行图与手记编号不一致")
        photos = [
            (Path(files[name]), caption) for name, caption in zip(names, captions, strict=False)
        ]
        if await to_thread_owned(publish, directory, day, entry["country"], entry["city"], photos):
            log.info(LogEvent("travel.published", day=day.isoformat(), photos=len(photos)))
    except Exception as exc:
        log.warning(LogEvent("travel.failed", day=day.isoformat(), error=exc), exc_info=True)


def publish(
    folder: Path, day: date, country: str, city: str, photos: list[tuple[Path, str]]
) -> bool:
    target = folder / day.isoformat()
    if already_published(folder, day):
        return False
    if not (
        country.strip()
        and city.strip()
        and 1 <= len(photos) <= 2
        and all(caption.strip() for _, caption in photos)
    ):
        raise ValueError("每站需要国家或地区、城市或地点，以及一至两张附有手记的图。")

    folder.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=folder, prefix=".publish-") as temp:
        staged = Path(temp) / "postcards"
        staged.mkdir()
        cards = []
        for n, (source, caption) in enumerate(photos, 1):
            with Image.open(source) as original:
                img = ImageOps.exif_transpose(original).convert("RGB")
                img.thumbnail((1536, 1536), Image.LANCZOS)
                img.save(staged / f"{n}.webp", quality=88, method=6)
                cards.append({"caption": caption.strip(), "width": img.width, "height": img.height})
        manifest = {"country": country.strip(), "city": city.strip(), "photos": cards}
        (staged / "entry.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
        )
        try:
            staged.rename(target)
        except OSError:
            if (target / "entry.json").is_file():
                return False
            raise
    return True


def main() -> None:
    from core.shared.config import default_root

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=default_root())
    parser.add_argument("--date", required=True, type=date.fromisoformat)
    parser.add_argument("--country", required=True)
    parser.add_argument("--city", required=True)
    parser.add_argument(
        "--photo", nargs=2, metavar=("IMAGE", "CAPTION"), action="append", required=True
    )
    args   = parser.parse_args()
    photos = [(Path(source), caption) for source, caption in args.photo]
    added  = publish(
        life_data_directory(args.root) / "travel", args.date, args.country, args.city, photos
    )
    print(f"{args.date} {'已收进旅行手帐' if added else '已收录'}")


if __name__ == "__main__":
    main()
