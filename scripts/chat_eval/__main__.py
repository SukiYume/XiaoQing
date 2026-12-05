"""向隔离的小青实例发送合成群聊和私聊消息，保存实际回复供评阅。"""

import argparse
import asyncio
import json
import os
import secrets
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import aiohttp

from . import review

# 群聊在睡觉时段会受作息影响；私聊也采一段，让评阅者能区分作息和语气。
SAMPLES = {
    "private": (
        ("我刚学会煮面，但是一紧张忘记放盐了。", "reply"),
        ("那我下次怎么记住这件事？", "reply"),
    ),
    "group": (
        ("小青，下雨天宅在家，你会选听歌还是拼图？", "reply"),
        ("小林，我把你的伞放门口啦。", "observe"),
    ),
}


async def run_samples(args: argparse.Namespace) -> Path:
    output = args.out_dir / "transcript.jsonl"
    args.out_dir.mkdir(parents=True, exist_ok=True)
    partial = output.with_suffix(".partial")
    if output.exists():
        raise ValueError(f"结果已存在：{output}")
    # 毫秒时间种子撞号会触发 Core 消息去重。每次运行给事件和测试会话分配独立号段。
    base = 100_000_000 + secrets.randbelow(800_000_000)
    user, group = args.user_id or base, args.group_id or (base + 1)
    message_id = secrets.randbelow(2_000_000_000)
    headers    = {"X-XiaoQing-Response-Mode": "actions"}
    if token := os.environ.get("XIAOQING_EVAL_TOKEN"):
        headers["Authorization"] = f"Bearer {token}"
    with partial.open("x", encoding="utf-8", newline="\n") as stream:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=args.timeout)
        ) as client:
            for scope, turns in SAMPLES.items():
                for text, expect in turns:
                    message_id += 1
                    event = {
                        "post_type"   : "message",
                        "message_type": scope,
                        "sub_type"    : "normal" if scope == "group" else "friend",
                        "time"        : int(time.time()),
                        "message_id"  : message_id,
                        "user_id"     : user,
                        "message"     : text,
                        "raw_message" : text,
                        "sender"      : {"user_id": user, "nickname": "测试同学", "role": "member"},
                    }
                    if scope == "group":
                        event["group_id"] = group
                    row = {
                        "chat"       : scope,
                        "text"       : text,
                        "expect"     : expect,
                        "replies"    : [],
                        "started_utc": datetime.now(UTC).isoformat(),
                    }
                    try:
                        async with client.post(
                            args.endpoint, json=event, headers=headers, allow_redirects=False
                        ) as response:
                            if response.status != 200:
                                raise ValueError(f"实例返回 HTTP {response.status}")
                            body = await response.json()
                        if not isinstance(body, dict) or not isinstance(body.get("actions"), list):
                            raise ValueError("实例响应缺少 OneBot actions 列表")
                        for action in body["actions"]:
                            if not isinstance(action, dict):
                                raise ValueError("OneBot action 格式错误")
                            if action.get("action") not in (
                                "send_private_msg",
                                "send_group_msg",
                                "send_msg",
                            ):
                                continue
                            params = action.get("params")
                            if not isinstance(params, dict):
                                raise ValueError("发送动作缺少参数")
                            target = "group_id" if scope == "group" else "user_id"
                            if str(params.get(target)) != str(event[target]) or (
                                scope == "private" and params.get("group_id")
                            ):
                                raise ValueError("回复指向其他会话")
                            bubble = review.render_message(params.get("message"))
                            if bubble:
                                row["replies"].append(bubble)
                    except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
                        row["error"] = (
                            str(exc) if isinstance(exc, ValueError) else type(exc).__name__
                        )
                        stream.write(json.dumps(row, ensure_ascii=False) + "\n")
                        raise ValueError(f"采样中断，逐轮记录在 {partial}") from exc
                    stream.write(json.dumps(row, ensure_ascii=False) + "\n")
                    stream.flush()
    partial.rename(output)
    return output


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scripts.chat_eval", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="在已启动的隔离实例上采样并评阅")
    run.add_argument("--endpoint", required=True, help="隔离实例的 HTTP /event 地址")
    run.add_argument("--out-dir", required=True, type=Path, help="本次评测的结果目录")
    run.add_argument("--user-id", type=int, help="隔离实例的测试用户号，默认随机分配")
    run.add_argument("--group-id", type=int, help="隔离实例的测试群号，默认随机分配")
    run.add_argument("--timeout", type=float, default=120, help="单轮请求时限，单位秒")
    judge = commands.add_parser("judge", help="重新评阅已保存的 transcript")
    judge.add_argument("path", type=Path, help="transcript.jsonl 或含该文件的目录")
    for command in (run, judge):
        command.add_argument("--judge-url", help="评审模型的 OpenAI 兼容 chat/completions 完整地址")
        command.add_argument("--model", help="评审模型名称")
    args = parser.parse_args(argv)
    if bool(args.judge_url) != bool(args.model):
        parser.error("--judge-url 和 --model 需要成对提供")
    try:
        if args.command == "run":
            if not 0 < args.timeout < float("inf"):
                parser.error("--timeout 需要是有限正数")
            path = asyncio.run(run_samples(args))
        else:
            path = args.path / "transcript.jsonl" if args.path.is_dir() else args.path
        report = asyncio.run(review.review(path, args.judge_url, args.model))
        print(
            f"{path.parent / 'report.md'} ({len(report['turns'])} 轮，{len(report['issues'])} 项问题)"
        )
        return 1 if report["issues"] else 0
    except (OSError, ValueError, aiohttp.ClientError) as exc:
        print(f"评测未完成：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
