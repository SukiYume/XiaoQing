"""保留模型回复内容，并按自然边界组织发送段落。"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence

from ..config.config import ResponsePostProcessConfig, ResponseSplitterConfig
from .media_evidence import INBOUND_MEDIA_MARKER_RE

_RE_MULTI_SPACE      = re.compile(r"[ \t]{2,}")
_SENTENCE_TAIL_CHARS = frozenset("。！？!?～~…")
# 链接、邮箱、代码和列表这类要原样看清的内容不按分句拆气泡。
_CLAUSE_SPLIT_BLOCK_RE = re.compile(
    r"```|https?://|www\.|[\w.+-]+@[\w-]+\.[\w.]+|^\s*(?:[-*•]|\d+[.、)])\s*\S", re.M
)
_QUOTE_PAIRS = {"“": "”", "‘": "’", "「": "」", "『": "』"}
# 书名号和括号里的感叹号、问号不是句末（《孤独摇滚！》）；只在后文确实有配对时才保护。
_BRACKET_PAIRS          = {"《": "》", "（": "）", "(": ")", "【": "】"}
_OPENING_PAIRS          = _QUOTE_PAIRS | _BRACKET_PAIRS
_CLOSING_MARKS          = frozenset(_OPENING_PAIRS.values())
_CLAUSE_TRAILING_COMMAS = "，,、"
_BRACKET_SPAN           = 60
# 超过这么多字的一条是讲解、文稿这类成品：标点照原样发，不按聊天短句去掉行尾句号。
LONG_BUBBLE_CHARS = 80


def _pairs_nearby(text: str, index: int, closer: str) -> bool:
    """括号或引号在附近配上了才算数；“:(”这类表情和落单的半个括号不算。"""

    span = text[index + 1 : index + 1 + _BRACKET_SPAN].split("\n", 1)[0]
    end  = span.find(closer)
    return end >= 0 and text[index] not in span[:end]


def split_chat_reply(text: str) -> list[str]:
    """
    将聊天回复按连贯文本块拆分成多条消息，同时保护代码块不被拆分

    Args:
        text: 完整的聊天回复文本

    Returns:
        拆分后的消息列表
    """
    if not text:
        return []

    lines           = text.split("\n")
    messages        = []
    current_message = []
    in_code_block   = False

    for line in lines:
        stripped = line.strip()

        # 处理代码块标记
        if stripped.startswith("```"):
            if in_code_block:
                # 代码块结束
                current_message.append(line)
                messages.append("\n".join(current_message).strip())
                current_message = []
                in_code_block   = False
            else:
                # 代码块开始
                if current_message:
                    messages.append("\n".join(current_message).strip())
                    current_message = []
                in_code_block = True
                current_message.append(line)
            continue

        if in_code_block or stripped:
            current_message.append(line)
        elif current_message:
            # 普通文本，遇到空行则拆分
            messages.append("\n".join(current_message).strip())
            current_message = []

    # 处理未闭合的代码块或普通最后一段
    if current_message:
        messages.append("\n".join(current_message).strip())

    return [m for m in messages if m]


def _strip_prefix(text: str, bot_name: str) -> str:
    s = text.strip()
    # 示例标签偶尔会被带入单条回复；完整对话稿保留各人的标签。
    if s.startswith(("你：", "你:")) and not re.search(r"\n\s*[^\n:：]{1,20}[:：]", s):
        return s[2:].strip()
    if bot_name:
        for sep in (":", "：", "-", "—"):
            prefix = f"{bot_name}{sep}"
            if s.startswith(prefix):
                s = s[len(prefix) :].strip()
                break
    return s


def _drop_unpaired_lenticular(text: str) -> str:
    """去掉配不上对的【】：读图摘要用【】代替方括号，模型偶尔把半个括号抄进回复。"""

    if "【" not in text and "】" not in text:
        return text
    opened : list[int] = []
    dropped: set[int]  = set()
    for index, char in enumerate(text):
        if char == "【":
            opened.append(index)
        elif char == "】":
            if opened:
                opened.pop()
            else:
                dropped.add(index)
    dropped.update(opened)
    return "".join(char for index, char in enumerate(text) if index not in dropped)


def _normalize(text: str) -> str:
    s      = text.replace("\r\n", "\n").replace("\r", "\n")
    chunks = s.split("```")
    for index in range(0, len(chunks), 2):
        chunks[index] = _RE_MULTI_SPACE.sub(" ", _drop_unpaired_lenticular(chunks[index]))
        chunks[index] = re.sub(r"\n{3,}", "\n\n", chunks[index])
    return "```".join(chunks).strip()


def split_sentences(text: str) -> list[str]:
    s = text.strip()
    if not s:
        return []
    if "```" in s:
        return split_chat_reply(s)

    quote_stack: list[str] = []
    out        : list[str] = []
    start                  = 0
    index                  = 0
    while index < len(s):
        char         = s[index]
        closed_quote = False
        if char in _QUOTE_PAIRS:
            quote_stack.append(_QUOTE_PAIRS[char])
        elif char in _BRACKET_PAIRS and _pairs_nearby(s, index, _BRACKET_PAIRS[char]):
            quote_stack.append(_BRACKET_PAIRS[char])
        elif quote_stack and char == quote_stack[-1]:
            quote_stack.pop()
            closed_quote = True
        elif char == '"':
            if quote_stack and quote_stack[-1] == '"':
                quote_stack.pop()
                closed_quote = True
            else:
                quote_stack.append('"')

        boundary = char in "。！？!?" and not quote_stack
        if closed_quote and not quote_stack and index > 0 and s[index - 1] in "。！？!?":
            boundary = True
        if not boundary:
            index += 1
            continue

        end = index + 1
        # 连用的句末标点和语气尾巴属于同一句，例如“！！！”“？！”“。～”。
        while end < len(s) and s[end] in _SENTENCE_TAIL_CHARS | _CLOSING_MARKS | {'"'}:
            end += 1
        sentence = s[start:end].strip()
        if sentence:
            out.append(sentence)
        start = end
        index = end

    remainder = s[start:].strip()
    if remainder:
        out.append(remainder)
    return out or [s]


def _clause_cuts(sentence: str) -> list[tuple[int, int]]:
    """分句位置：逗号之后，以及省略号、波浪号之后；括号与引号里面不切，数字之间的逗号不切。

    返回 (片段结束位置, 下一片段开始位置)；两者之间是被切掉的逗号。
    """

    cuts : list[tuple[int, int]] = []
    stack: list[str]             = []
    index                        = 0
    while index < len(sentence):
        char = sentence[index]
        if char in _OPENING_PAIRS and _pairs_nearby(sentence, index, _OPENING_PAIRS[char]):
            stack.append(_OPENING_PAIRS[char])
        elif stack and char == stack[-1]:
            stack.pop()
        elif not stack and char in "，,":
            before = sentence[index - 1] if index else ""
            after  = sentence[index + 1] if index + 1 < len(sentence) else ""
            if not (before.isdigit() and after.isdigit()):
                cuts.append((index, index + 1))
        elif not stack and char in "…～~":
            end = index
            while end + 1 < len(sentence) and sentence[end + 1] in "…～~":
                end += 1
            if end + 1 < len(sentence):
                # 省略号和波浪号留在前一个气泡末尾，是语气的一部分。
                cuts.append((end + 1, end + 1))
            index = end
        index += 1
    return cuts


def _split_clauses(sentence: str, max_pieces: int) -> list[str]:
    """把一句按分句拆成至多 ``max_pieces`` 段；相邻两段合起来最短的先合回去。"""

    if max_pieces <= 1:
        return [sentence]
    pieces: list[str] = []
    joins : list[str] = []
    start             = 0
    for end, resume in _clause_cuts(sentence):
        piece = sentence[start:end].strip()
        if piece:
            pieces.append(piece)
            joins.append(sentence[end:resume])
        start = resume
    tail = sentence[start:].strip()
    if tail:
        pieces.append(tail)
    joins = joins[: max(0, len(pieces) - 1)]
    while len(pieces) > max_pieces:
        pair = min(range(len(pieces) - 1), key=lambda i: len(pieces[i]) + len(pieces[i + 1]))
        pieces[pair : pair + 2] = [pieces[pair] + joins[pair] + pieces[pair + 1]]
        del joins[pair]
    return [piece.rstrip(_CLAUSE_TRAILING_COMMAS).strip() for piece in pieces if piece.strip()]


def _spread_clauses(
    sentences: list[str], *, limit: int, min_chars: int, max_chars: int, bubble_chars: int
) -> list[str]:
    """气泡数还没用完时，把较长的句子再按分句拆开，模拟逐句发送的节奏。

    拆到大约每 ``bubble_chars`` 字一个气泡为止：二十来字的一句话发一两条，不硬拆满。
    """

    total = len("".join(sentences))
    if total > max_chars or _CLAUSE_SPLIT_BLOCK_RE.search("\n".join(sentences)):
        return sentences
    limit             = min(limit, max(len(sentences), -(-total // bubble_chars)))
    result            = list(sentences)
    settled: set[str] = set()
    while len(result) < limit:
        candidates = [
            index
            for index, sentence in enumerate(result)
            if len(sentence) >= min_chars and sentence not in settled
        ]
        if not candidates:
            break
        index = max(candidates, key=lambda i: len(result[i]))
        pieces = _split_clauses(result[index], limit - len(result) + 1)
        if len(pieces) <= 1:
            settled.add(result[index])
            continue
        result[index : index + 1] = pieces
    return result


def _merge_to_limit(pieces: list[str], limit: int, *, joiner: str) -> list[str]:
    """气泡数超出上限时，把合起来最短的相邻两段并成一条，直到不超出。"""

    merged = list(pieces)
    while len(merged) > max(1, limit):
        pair = min(range(len(merged) - 1), key=lambda i: len(merged[i]) + len(merged[i + 1]))
        merged[pair : pair + 2] = [merged[pair] + joiner + merged[pair + 1]]
    return merged


def process_llm_response(
    response_text: str,
    cfg: ResponsePostProcessConfig,
    *,
    bot_name: str,
    enable_splitter: bool = True,
    clause_split: bool    = True,
) -> list[str]:
    """清理回复并分成气泡，正文不截断。

    - 她自己用空行分了段（讲解、步骤、带代码）：一段一个气泡，段内的句子和标点不动；段数超过
      气泡上限时把最短的相邻两段并成一条。
    - 一整段的长内容（超过 ``clause_split_max_chars``）：按句子分成几条，每条里句子连着写。
    - 其余的短回复：按句末标点分句，气泡数没用完时再按逗号、省略号把较长的句子拆开
      （``clause_split``，对方要求了句数或篇幅时由调用方关闭）。

    对方要的是一篇成品（检讨、文案）时调用方关掉 ``enable_splitter``，整篇作为一条发出。
    """
    text = response_text or ""
    if cfg.enable_response_post_process:
        text = _strip_prefix(text, bot_name=bot_name)
    # 整条回复本身是 JSON 时原样发出，不分句也不清洗。
    structured_text = text.strip()
    if structured_text.startswith(("{", "[")):
        try:
            json.loads(structured_text)
        except ValueError:
            pass
        else:
            return [structured_text]
    if cfg.enable_response_post_process:
        text = text.strip().strip('"').strip("'").strip()
        text = _normalize(text)

    if not text:
        return []

    splitter: ResponseSplitterConfig = cfg.splitter
    if splitter.enable and enable_splitter:
        limit      = max(1, splitter.max_sentence_num)
        paragraphs = split_chat_reply(text)
        if len(paragraphs) > 1:
            return _merge_to_limit(paragraphs, limit, joiner="\n")
        sentences = []
        for sentence in split_sentences(text):
            while "```" not in sentence and len(sentence) > splitter.max_length:
                boundary = max(sentence.rfind(mark, 0, splitter.max_length) for mark in "，,；;\n ")
                if boundary < splitter.max_length // 2:
                    break
                sentences.append(sentence[: boundary + 1].strip())
                sentence = sentence[boundary + 1 :].strip()
            if sentence:
                sentences.append(sentence)
        if len(text) > splitter.clause_split_max_chars:
            return _merge_to_limit(sentences, limit, joiner="")
        if clause_split and splitter.clause_split:
            sentences = _spread_clauses(
                sentences,
                limit        = limit,
                min_chars    = splitter.clause_split_min_chars,
                max_chars    = splitter.clause_split_max_chars,
                bubble_chars = splitter.clause_bubble_chars,
            )
        # 句子比气泡多时，排在后面的几句连着写进最后一条。
        if len(sentences) > limit:
            sentences = sentences[: limit - 1] + ["".join(sentences[limit - 1 :])]
        return sentences

    return [text]


def _without_blank_lines(part: str) -> str:
    """去掉代码块外的空行：气泡边界只由分段结果决定，不由正文里的空行决定。"""

    kept: list[str] = []
    in_code_block   = False
    for line in part.split("\n"):
        if line.strip().startswith("```"):
            in_code_block = not in_code_block
        if in_code_block or line.strip() or line.strip().startswith("```"):
            kept.append(line)
    return "\n".join(kept).strip()


def join_reply(parts: Sequence[str]) -> str:
    """把分段结果合成一段文本，段与段之间用空行分隔。

    最终发送按空行（并保护代码块）拆成气泡，所以分段边界必须是空行、段内不能再有空行：
    关闭分段时整段回复仍是一个气泡，开启分句时每句各成一个气泡。
    """

    cleaned = [_without_blank_lines(p) for p in parts if p and p.strip()]
    return "\n\n".join(part for part in cleaned if part).strip()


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
