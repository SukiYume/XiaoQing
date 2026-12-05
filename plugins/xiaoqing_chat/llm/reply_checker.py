"""依据本轮实际可用的消息与附件，检查待发送的文字。"""

from __future__ import annotations

import re
from collections.abc import Sequence

from .media_evidence import INBOUND_MEDIA_MARKER_RE

# 模型有时会在句尾补一个训练语料里的网盘网址。邮箱要匹配整个地址，避免同域不同人混淆。
_ADDRESS = re.compile(
    r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}"
    r"|(?:https?://|www\.)[^\s，。！？、；）)】\]<>“”\x22\x27]+"
    r"|(?<![A-Z0-9.-])[A-Z0-9-]+(?:\.[A-Z0-9-]+)*\.(?:com|cn|net|org|io|cc|top|xyz|tv|me)(?![A-Z])"
    r"(?:/[^\s，。！？、；）)】\]<>“”\x22\x27]*)?",
    re.I | re.ASCII,
)
_QUOTED_SPEECH = re.compile(
    r"(?:你|您|他|她)(?:刚才|之前|刚刚)?(?:说过?|写过?|提到)[：:\s]*[“\x22]([^”\x22\n]+)[”\x22]"
)
_VISUAL_CLAIM = re.compile(
    r"(?:图(?:片)?(?:里|上|中)|画面(?:里|上|中)|我(?:能)?看(?:到|见)(?:了)?|能看出)"
)
_UNAVAILABLE = re.compile(
    r"(?:(?:我这边|我这儿|我|这边)?(?:这张图|这张|图片|图)?(?:还|也)?"
    r"(?:[没未]看(?:到|见|清)|看不(?:到|见|清)|没(?:显示|加载|收到))(?:这张图|图片|图)?"
    r"|(?:麻烦|可以|能不能|能|请)?(?:你)?(?:重|再|补)发(?:一下|一次|一遍|张图|图片)?"
    r"|(?:可以|能不能|能|请)?(?:描述|说)一下)(?:呀|啊|呢|嘛|吗|吧|了)*"
)
_SENTENCES = re.compile(r"[，,。.!！?？；;\n]+")
_CODE      = re.compile(r"```[\s\S]*?```|`[^`\n]*`")


def _addresses(text: str) -> set[str]:
    return {match.group().rstrip(".:：") for match in _ADDRESS.finditer(text)}


def check_reply(
    *,
    reply: str,
    current_text: str,
    sources: Sequence[str]         = (),
    current_media_unreadable: bool = False,
    images_seen: bool              = False,
    has_outbound_media: bool       = False,
) -> str:
    """空串表示可以发送，其他返回值直接用于一次修正。"""
    text = reply.strip()
    if not text:
        return "" if has_outbound_media else "请给出可以发出的回复。"
    evidence = "\n".join((current_text, *sources))
    # 示例代码中的网址只用于说明；正文里的地址仍需与完整来源匹配。
    prose   = _CODE.sub("", text)
    missing = _addresses(prose) - _addresses(evidence)
    if missing:
        return f"请删除材料中没有出现的地址 {min(missing)[:80]}。"
    for quote in _QUOTED_SPEECH.findall(prose):
        if quote not in evidence:
            return "请核对引用的原话，或改为不带引号的回复。"
    if current_media_unreadable and not images_seen:
        caption = INBOUND_MEDIA_MARKER_RE.sub("", current_text).strip()
        for sentence in filter(None, (part.strip() for part in _SENTENCES.split(prose))):
            if sentence in caption or _UNAVAILABLE.fullmatch(sentence):
                continue
            if not caption or _VISUAL_CLAIM.search(sentence):
                return "当前附件缺少可用的画面依据，请只回应用户文字，或请对方重发。"
    return ""
