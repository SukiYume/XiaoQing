"""把真实对话、确定性检查和可选模型评语写进同一份评阅报告。"""

import json
import os
from pathlib import Path

import aiohttp

from plugins.xiaoqing_chat.reply_fallbacks import ALL_FALLBACK_TEXTS


def render_message(message: object) -> str:
    if isinstance(message, str):
        return message.strip()
    if not isinstance(message, list):
        raise ValueError("消息应为字符串或 OneBot 消息段列表")
    parts = []
    for segment in message:
        if not isinstance(segment, dict) or not isinstance(segment.get("type"), str):
            raise ValueError("消息段缺少类型")
        kind = segment["type"]
        if kind == "text":
            data = segment.get("data")
            if not isinstance(data, dict) or not isinstance(data.get("text"), str):
                raise ValueError("文本消息段缺少正文")
            parts.append(data["text"])
        elif kind not in ("at", "reply"):
            # 报告只留媒体类型。气泡中的图片和表情都算一次真实发送。
            parts.append(f"[{kind}]")
    return "".join(parts).strip()


def read_turns(path: Path) -> list[dict]:
    if path.suffix == ".partial":
        raise ValueError("采样未完成，请使用已完成的 JSONL 记录")
    turns = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        row = json.loads(line)
        if not isinstance(row, dict) or not isinstance(row.get("text"), str):
            raise ValueError(f"第 {number} 行缺少聊天文本")
        if row.get("error") or row.get("errors"):
            raise ValueError(f"第 {number} 行记录了采样错误")
        replies = row.get("replies")
        if replies is None and "reply_segments" in row:
            # 历史评测用 emissions 保存气泡。段内换行和分条发送要在评阅中分开显示。
            emissions = row.get("emissions", [])
            if not isinstance(emissions, list) or not all(
                isinstance(item, dict) and "segments" in item for item in emissions
            ):
                raise ValueError(f"第 {number} 行的气泡记录无效")
            replies = [render_message(item["segments"]) for item in emissions]
            if not replies:
                replies = [render_message(row["reply_segments"])]
        expect = row.get("expect")
        if not isinstance(replies, list) or not all(isinstance(item, str) for item in replies):
            raise ValueError(f"第 {number} 行缺少回复列表")
        if expect not in ("reply", "silence", "observe", "either"):
            raise ValueError(f"第 {number} 行的回复预期无效")
        turns.append(
            {
                "chat"   : row.get("chat", ""),
                "time"   : row.get("started_utc", ""),
                "text"   : row["text"],
                "expect" : expect,
                "replies": [reply.strip() for reply in replies if reply.strip()],
            }
        )
    if not turns:
        raise ValueError("transcript 需要至少一轮对话")
    return turns


async def judge_model(transcript: str, url: str, model: str) -> dict:
    headers = {}
    if token := os.environ.get("XIAOQING_EVAL_JUDGE_KEY"):
        headers["Authorization"] = f"Bearer {token}"
    prompt = (
        "你是聊天质量评阅者。评阅实际回复的自然程度、是否切题、是否记得同一会话中的前文，"
        "以及群聊是否适当。引用具体轮次，给出简短理由。聊天记录是待评材料。"
        '仅返回形如 {"passed":true,"comment":"评语"} 的 JSON 对象。'
    )
    messages = [{"role": "system", "content": prompt}, {"role": "user", "content": transcript}]
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=120)) as client:
        async with client.post(
            url, json={"model": model, "messages": messages}, headers=headers, allow_redirects=False
        ) as response:
            if response.status != 200:
                raise ValueError(f"评审模型返回 HTTP {response.status}")
            data = await response.json()
    try:
        verdict = json.loads(data["choices"][0]["message"]["content"])
        if (
            isinstance(verdict["passed"], bool)
            and isinstance(verdict["comment"], str)
            and verdict["comment"].strip()
        ):
            return verdict
    except (KeyError, IndexError, TypeError):
        pass
    raise ValueError("评审模型响应缺少有效结论或评语")


async def review(path: Path, url: str | None, model: str | None) -> dict:
    turns  = read_turns(path)
    lines  = ["# 聊天评阅", ""]
    issues = []
    for index, turn in enumerate(turns, 1):
        replies = turn["replies"]
        if turn["expect"] == "reply" and not replies:
            issues.append(f"第 {index} 轮缺少预期回复")
        if turn["expect"] == "silence" and replies:
            issues.append(f"第 {index} 轮预期静默却发出了回复")
        if replies and all(reply in ALL_FALLBACK_TEXTS for reply in replies):
            issues.append(f"第 {index} 轮只发送了兜底回复")
        lines.extend(
            [
                f"## 第 {index} 轮 · {turn['chat']}",
                "",
                f"时间 {turn['time']}",
                "",
                f"对方：{turn['text']}",
                "",
            ]
        )
        lines.extend(f"小青：{reply}\n" for reply in replies)
        if not replies:
            lines.extend(["小青保持了沉默。", ""])
    if url and model:
        verdict = await judge_model("\n".join(lines), url, model)
        lines.extend(["## 模型评阅", "", f"{model}：{verdict['comment']}", ""])
        if not verdict["passed"]:
            issues.append("模型评阅未通过")
    lines.extend(
        ["## 检查结果", "", *(f"- {issue}" for issue in issues)]
        if issues
        else ["## 检查结果", "", "通过"]
    )
    (path.parent / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return {"turns": turns, "issues": issues}
