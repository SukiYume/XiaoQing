"""决定这一轮给不给她可发素材、给哪几份，再把她点名要发的那份对上真实媒体。

聊天回复、办事回复和主动消息都从 ``offered_media`` 拿素材，冷却、频率和轮换只在这里管。她写的名字只在
这一轮摆出的素材里找，对不上就只发文字。解析只选择第一条有效意图，其余标记必须从可见文本中清除。
图片路径在收集和生成消息 part 两个边界都要重新证明位于插件 data 目录内，媒体注册表只补充元数据，
不授予路径权限。
"""

from __future__ import annotations

import logging
import random
import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from core.shared.log import LogEvent

from ..context_builder import lexical_overlap, lexical_tokens
from ..llm.decorations import recently_decorated
from ..llm.media_evidence import IMAGE_SUMMARY_RE, INBOUND_MEDIA_MARKER_RE, media_part_is_readable
from ..media_registry import MediaRegistryStore, resolve_registered_media_items
from ..memory.memory import StoredMessage, is_own_reply
from ..message_parts import render_stored_message
from .emoji_library import EmojiLibraryEntry, load_emoji_library, resolve_emoji_file_path
from .loading import run_media_blocking
from .markers import build_marker, split_visible_text
from .models import SUPPORTED_IMAGE_SUFFIXES
from .stickers import BuiltinEntry, load_common_stickers

if TYPE_CHECKING:
    from ..runtime_state import ChatRuntime, ChatRuntimeState

log = logging.getLogger(__name__)

MediaMarkerKind = Literal["emoji", "builtin_sticker", "image"]

# 出站标记 ``[想发表情:名字]``：“想发”后面多打的一个“表”字照样认；模型偶尔照着聊天记录写成
# ``[表情包：名字]``，也按同一个意思处理。
_MARKER_RE = re.compile(r"\[(?:想发表?)?(表情包?|内置表情|图片)[:：]([^\]\n]+)\]")
# 写了一半或类别不对的出站标记，从要发的文字里去掉。
_MARKER_RESIDUE_RE = re.compile(r"\[想发[^\]\n]*(?:\]|$)")

_MARKER_KIND_BY_LABEL: dict[str, MediaMarkerKind] = {
    "表情"  : "emoji",
    "表情包" : "emoji",
    "内置表情": "builtin_sticker",
    "图片"  : "image",
}

# 候选的名字最多这么长，画面描述最多写这么多字。
_NAME_MAX_CHARS = 12
_SCENE_CHARS    = 60
# 每轮最多摆几张表情包、几张图片；同一种情绪的表情包最多几张。
_MAX_CANDIDATES  = 8
_MAX_PER_EMOTION = 2
# 她最近这么多条发言里发过的表情不再摆，对方开口要图时不限。
_REPEAT_WINDOW = 30
# 给候选排先后时，连同这一句一起看的前面几句别人的话。
_NEARBY_LINES = 3
# 对方开口要表情或图的话。“发这个表情什么意思”是没看懂，不算。
_MEDIA_REQUEST = (
    r"(?:(?:发|来|整|丢|甩|求)(?:我|我们)?(?:[一两几]?[个张点些][^，。！？,.!?\s]{0,6}?)?"
    r"(?:表情|狗头|梗图|照片|图(?![书表形纸像]))(?!包?了|.{0,6}(?:什么|啥|干嘛|意思))"
    r"|(?:表情包?|狗头|照片|图片?|[这那]张)(?:发我|发来|发一下|再发一?[次遍下])"
    r"|(?:表情包?|狗头|照片|图片?)呢|再[来发]一?张|斗图)"
)
# 接在这些字后面就不是要：拦着（“不要再发图”“别把刚才那张发我”）、嫌多（“老是发表情包”）、
# 说已经发生的事（“刚发图的是你吗”）。“要不要发张图”“能不能来个表情”“刚刚那张发我”仍然是要。
_NOT_ASKING = (
    r"(?:别(?![的人])|[勿甭]|停止|禁止"
    r"|(?!(?<=要)不|(?<=能)不能|(?<=用)不用|(?<=想)不想|(?<=会)不会)不(?:[要能用想会许准必该让]|需要)?"
    r"|(?<![多至])少|没|老|总|又|刚(?!刚?[这那]张)|一直|天天|动不动)"
    r"(?:再|是|在|就|老|总|一直|随便|乱|继续|这么|那么|把|你们?|给(?:我们?|他|她|大家|群里))*"
    r"(?:刚[才刚])?(?:[这那]张)?"
)
# 从头跳过不算要的那些话，后面还有一句要图的才算。
_ASKS_FOR_MEDIA_RE = re.compile(
    rf"\A(?>(?:{_NOT_ASKING}{_MEDIA_REQUEST}|(?!{_MEDIA_REQUEST}).)*){_MEDIA_REQUEST}", re.S
)


@dataclass(frozen=True)
class ImageLibraryEntry:
    media_key  : str
    media_hash : str
    file_path  : Path
    description: str
    marker     : str


MediaEntry = EmojiLibraryEntry | BuiltinEntry | ImageLibraryEntry


@dataclass(frozen=True)
class OfferedMedia:
    """这一轮摆给她的可发素材，她只能发这里面的；空的就是这一轮只发文字。"""

    emojis  : tuple[EmojiLibraryEntry, ...] = ()
    builtins: tuple[BuiltinEntry, ...]      = ()
    images  : tuple[ImageLibraryEntry, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.emojis or self.builtins or self.images)


# ───────────────────────────── 挑这一轮的素材 ─────────────────────────────


def _resolve_authorized_image_path(data_root: Path, raw_path: str | Path) -> Path | None:
    """解析真实图片文件，并拒绝 data 根外路径、目录和非图片后缀。"""

    try:
        root      = data_root.resolve()
        candidate = Path(raw_path)
        if not candidate.is_absolute():
            candidate = root / candidate
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(root)
        if not resolved.is_file() or resolved.suffix.lower() not in SUPPORTED_IMAGE_SUFFIXES:
            return None
        return resolved
    except (OSError, RuntimeError, ValueError):
        return None


def _iter_image_library_files(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    files = {
        resolved
        for path in root.rglob("*")
        if (resolved := _resolve_authorized_image_path(root, path)) is not None
    }
    return sorted(files)


def _name(entry: MediaEntry) -> str:
    """这份素材写进候选的名字：起过名的用名字，没有就用图上的字，再没有就用画面描述的第一小句。"""

    if isinstance(entry, BuiltinEntry):
        return entry.label
    scene, visible_text = split_visible_text(entry.description)
    label = entry.label if isinstance(entry, EmojiLibraryEntry) else ""
    name  = label or visible_text or re.split(r"[，,。；;：:]", scene)[0]
    return name[:_NAME_MAX_CHARS].strip()


def _name_key(name: str) -> str:
    """比对名字时不计全半角、大小写和空白。"""

    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", name)).casefold()


def _reply_images(
    context: Any, sent: Sequence[StoredMessage], *, media_store: MediaRegistryStore
) -> list[ImageLibraryEntry]:
    """能发的图片：素材目录里的在前，``sent`` 这些消息里发过、看得出画面的在后（新的在前）；名字各不相同。"""

    data_root   = Path(context.data_dir)
    library_dir = (data_root / "media" / "reply_images").resolve()
    refs        = [
        {
            "kind"       : "image",
            "file_path"  : str(file_path),
            "description": file_path.stem.replace("_", " "),
        }
        for file_path in _iter_image_library_files(library_dir)
    ]
    refs += [
        part for message in reversed(sent) for part in message.parts if part["kind"] == "image"
    ]
    images: dict[str, ImageLibraryEntry] = {}
    for ref in resolve_registered_media_items(refs, store=media_store):
        path = _resolve_authorized_image_path(data_root, ref.get("file_path", ""))
        if path is None or not media_part_is_readable(ref):
            continue
        entry = ImageLibraryEntry(
            media_key   = ref["media_key"],
            media_hash  = ref.get("media_hash", ""),
            file_path   = path,
            description = ref["description"],
            marker      = ref.get("marker") or build_marker("image", ref["description"], ()),
        )
        images.setdefault(_name_key(_name(entry)), entry)
    return list(images.values())


def _emoji_cues(entry: EmojiLibraryEntry) -> str:
    """看得出这张表情什么时候发的字：名字、图上的字、情绪和用法。

    画面描述不算：里面多是颜色、构图这类字，和对话重合说明不了贴不贴合。
    """

    visible_text = split_visible_text(entry.description)[1]
    return " ".join((entry.label, visible_text, *entry.emotion_tags, entry.usage))


def _pick_emojis(
    library: Sequence[EmojiLibraryEntry], query: set[str], *, by_scene: bool
) -> tuple[EmojiLibraryEntry, ...]:
    """从表情库里挑这一轮的候选：和对话（``query``）字面重合多的在前，同样贴近时最久没发过的在前，再随机轮换；
    每种情绪最多 ``_MAX_PER_EMOTION`` 张，名字各不相同。``by_scene`` 时画面描述也参与比对（对方点名要什么图）。"""

    # 起过名却没写什么时候发的梗图，她判断不了贴不贴合，不摆。
    ranked = sorted(
        (entry for entry in library if entry.usage or not entry.label),
        key=lambda entry: (
            -lexical_overlap(
                query, f"{_emoji_cues(entry)} {entry.description if by_scene else ''}"
            ),
            entry.last_used_ts,
            random.random(),
        ),
    )
    picked  : dict[str, EmojiLibraryEntry] = {}
    emotions: Counter[str]                 = Counter()
    for entry in ranked:
        name    = _name_key(_name(entry))
        emotion = entry.emotion_tags[0]
        if name not in picked and emotions[emotion] < _MAX_PER_EMOTION:
            picked[name] = entry
            emotions[emotion] += 1
    return tuple(picked.values())[:_MAX_CANDIDATES]


async def offered_media(
    context: Any,
    runtime: ChatRuntime,
    state: ChatRuntimeState,
    *,
    chat_id: str,
    text: str                        = "",
    earlier: Sequence[StoredMessage] = (),
) -> OfferedMedia:
    """这一轮摆给她的可发素材；空的就是这一轮不提表情这回事，她写了出站标记也不发。

    对方开口要表情、要图时一定摆。平常先看冷却（``recently_decorated``），过了冷却也只按
    ``media.offer_probability`` 的机会摆。
    ``text`` 是对方这一句，``earlier`` 是这段对话里它之前的消息，用来给候选排先后；她主动开口时两样都没有。
    """

    asked   = bool(_ASKS_FOR_MEDIA_RE.search(INBOUND_MEDIA_MARKER_RE.sub("", text)))
    history = await state.memory_store.get_async(chat_id)
    if not asked and (
        recently_decorated(history) or random.random() >= runtime.cfg.media.offer_probability
    ):
        return OfferedMedia()

    try:
        library = await load_emoji_library(context, runtime, chat_id=chat_id)
    except Exception as exc:
        log.warning(LogEvent("media.library.load_failed", chat_id=chat_id, error=exc))
        library = []
    own = [message for message in history if is_own_reply(message)]
    if not asked:
        sent    = {part.get("media_hash") for m in own[-_REPEAT_WINDOW:] for part in m.parts}
        library = [entry for entry in library if entry.media_hash not in sent]
    said  = [render_stored_message(message) for message in earlier if message.role == "user"]
    query = lexical_tokens(IMAGE_SUMMARY_RE.sub("", "\n".join([*said[-_NEARBY_LINES:], text])))
    # 她自己发过的图只在对方要图时再摆出来（“刚才那张再发一次”）。
    images = await run_media_blocking(
        _reply_images, context, own if asked else (), media_store=state.media_store
    )
    images.sort(key=lambda entry: -lexical_overlap(query, entry.description))
    return OfferedMedia(
        emojis=_pick_emojis(library, query, by_scene=asked),
        builtins = await run_media_blocking(load_common_stickers, context),
        images   = tuple(images[:_MAX_CANDIDATES]),
    )


def _candidate_line(entry: EmojiLibraryEntry | ImageLibraryEntry) -> str:
    """候选写成“名字（画面；写着什么；情绪；什么时候发）”，没有的项不写。"""

    name = _name(entry)
    scene, visible_text = split_visible_text(entry.description)
    notes = [f"画面：{scene[:_SCENE_CHARS]}"] if scene else []
    if visible_text and visible_text != name:
        notes.append(f"写着“{visible_text}”")
    if isinstance(entry, EmojiLibraryEntry):
        notes += [note for note in ("，".join(entry.emotion_tags[:2]), entry.usage) if note]
    return f"- {name}（{'；'.join(notes)}）"


def media_candidates_block(media: OfferedMedia) -> str:
    """写进提示词的素材清单；没有素材时为空。"""

    lines = []
    if media.emojis:
        lines += ["表情包：", *map(_candidate_line, media.emojis)]
    if media.builtins:
        lines.append("内置表情：" + "、".join(entry.label for entry in media.builtins))
    if media.images:
        lines += ["图片：", *map(_candidate_line, media.images)]
    return "\n".join(["可发素材（括号前是名字，括号里是说明）：", *lines]) if lines else ""


# ───────────────────────────── 对上她点名的素材 ─────────────────────────────


def strip_markers(text: str) -> str:
    """去掉出站标记和仿写的媒体标记，内部写法不能当成文字发出去。"""

    cleaned = _MARKER_RESIDUE_RE.sub("", _MARKER_RE.sub("", text))
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    return re.sub(r" *\n *", "\n", cleaned).strip()


def _media_part(context: Any, entry: MediaEntry) -> dict[str, Any] | None:
    """这份素材写进消息的 part；图片已经不在数据目录里时为 None。"""

    if isinstance(entry, EmojiLibraryEntry):
        return {
            "kind"        : "emoji",
            "media_hash"  : entry.media_hash,
            "marker"      : entry.marker,
            "description" : entry.description,
            "emotion_tags": list(entry.emotion_tags),
            "file_path"   : str(resolve_emoji_file_path(context, entry.file_path)),
        }
    if isinstance(entry, BuiltinEntry):
        return {
            "kind"   : "builtin_sticker",
            "face_id": entry.face_id,
            "marker" : f"[内置表情：{entry.label}]",
            "label"  : entry.label,
        }
    file_path = _resolve_authorized_image_path(Path(context.data_dir), entry.file_path)
    if file_path is None:
        return None
    return {
        "kind"       : "image",
        "media_key"  : entry.media_key,
        "media_hash" : entry.media_hash,
        "marker"     : entry.marker,
        "description": entry.description,
        "file_path"  : str(file_path),
    }


def resolve_marker(
    context: Any, kind: MediaMarkerKind, hint: str, media: OfferedMedia
) -> dict[str, Any] | None:
    """她写的 ``hint`` 是这一轮哪份素材的名字，返回它的消息 part；对不上时为 None，只发文字。

    模型常把内置表情写成表情包、把表情包写成内置表情，所以三类里都找，同名时用她写的那一类。
    """

    # 候选写成“名字（说明）”：连说明一起抄进来时取括号前的名字。
    wanted = {_name_key(hint), _name_key(re.split("[（(]", hint, maxsplit=1)[0])}
    pools: dict[MediaMarkerKind, Sequence[MediaEntry]] = {
        "emoji"          : media.emojis,
        "builtin_sticker": media.builtins,
        "image"          : media.images,
    }
    for entry in (*pools.pop(kind), *chain.from_iterable(pools.values())):
        if _name_key(_name(entry)) in wanted:
            return _media_part(context, entry)
    return None


def resolve_outbound_marker(
    context: Any, text: str, media: OfferedMedia, *, chat_id: str
) -> tuple[str, dict[str, Any] | None]:
    """她写在一段话里的出站标记：第一个对上这一轮摆给她的素材（``media``），其余的和没摆时写的都只去掉。

    返回去掉了标记的文字和对上的素材的消息 part（没写、没摆或对不上时为 None）。聊天回复和办事回复共用。
    """

    match = _MARKER_RE.search(text) if media else None
    kind  = _MARKER_KIND_BY_LABEL[match.group(1)] if match else None
    part  = resolve_marker(context, kind, match.group(2), media) if match and kind else None
    log.info(
        LogEvent(
            "reply.media",
            chat_id  = chat_id,
            offered  = bool(media),
            kind     = kind or "none",
            resolved = part is not None,
        )
    )
    return strip_markers(text), part
