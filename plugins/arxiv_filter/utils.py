"""
arxiv_filter 插件公共工具
"""

import json
import re
from pathlib import Path
from typing import Any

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


def format_papers(papers: list[dict[str, Any]]) -> str:
    """筛出的论文 ``{"arxiv_id", "title", "score"}`` 排成带序号的文本。"""

    return "\n".join(
        f"\n----- Positive #{index} -----\n"
        f"Title      : {paper['title']}\n"
        f"Link       : {ARXIV_ABS_URL_PREFIX}{paper['arxiv_id']}\n"
        f"Probability: {paper['score']:.4f}"
        for index, paper in enumerate(papers, 1)
    )
