"""
arxiv_filter 插件公共工具
"""

import json
import re
from pathlib import Path
from typing import Any

# 推理入口返回文本，main.py 按下面这些片段判断结果类型、读回每篇正例；两边必须用同一份。
POSITIVE_HEADER_PREFIX = "----- Positive #"
NO_PAPERS_MARKER       = "No papers found"
NO_POSITIVES_MARKER    = "No positive predictions"
TITLE_LABEL            = "Title      : "
LINK_LABEL             = "Link       : "
SCORE_LABEL            = "Probability: "

ARXIV_ABS_URL_PREFIX = "https://arxiv.org/abs/"
ARXIV_ID_RE          = re.compile(r"\d{4}\.\d{4,5}")


def load_plugin_config() -> dict[str, Any]:
    """加载插件 config.json，文件不存在时返回空字典"""
    config_path = Path(__file__).with_name("config.json")
    if not config_path.exists():
        return {}
    with config_path.open(encoding="utf-8") as stream:
        payload = json.load(stream)
    if not isinstance(payload, dict):
        raise ValueError("arxiv_filter config.json must contain a JSON object")
    return payload


def parse_positives(text: str) -> list[dict[str, Any]]:
    """从推理文本读回每篇正例 ``{"arxiv_id", "title", "score"}``，顺序同列表里的序号。

    没有链接行的正例（输入数据不带 arXiv 编号时）没有编号可认，跳过。
    """

    papers: list[dict[str, Any]] = []
    for block in text.split(POSITIVE_HEADER_PREFIX)[1:]:
        fields = {
            label: line[len(label) :].strip()
            for line in block.splitlines()
            for label in (TITLE_LABEL, LINK_LABEL, SCORE_LABEL)
            if line.startswith(label)
        }
        link = ARXIV_ID_RE.search(fields.get(LINK_LABEL, ""))
        if link is not None:
            papers.append(
                {
                    "arxiv_id": link.group(),
                    "title"   : fields.get(TITLE_LABEL, ""),
                    "score"   : float(fields.get(SCORE_LABEL, "0")),
                }
            )
    return papers
