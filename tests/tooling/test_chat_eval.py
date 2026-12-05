"""用回环 HTTP 服务验收采样、离线评阅、模型评语和退出码。"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from scripts.chat_eval.__main__ import main


@pytest.fixture
def endpoint():
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append((self.path, body, self.headers.get("Authorization")))
            if self.path == "/event":
                assert self.headers["X-XiaoQing-Response-Mode"] == "actions"
                target  = "group_id" if body["message_type"] == "group" else "user_id"
                payload = {
                    "actions": [
                        {
                            "action": "send_msg",
                            "params": {
                                target   : body[target],
                                "message": [
                                    {"type": "text", "data": {"text": "先从你喜欢的开始。"}}
                                ],
                            },
                        }
                    ]
                }
            elif self.path == "/judge":
                content = json.dumps({"passed": False, "comment": "第二轮重复了第一轮，缺少承接。"})
                payload = {"choices": [{"message": {"content": content}}]}
            else:
                self.send_error(503)
                return
            data = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", calls
        finally:
            server.shutdown()
            worker.join()


def test_live_sampling_and_independent_review(tmp_path, endpoint, monkeypatch):
    url, calls = endpoint
    monkeypatch.setenv("XIAOQING_EVAL_TOKEN", "synthetic-inbound")
    monkeypatch.setenv("XIAOQING_EVAL_JUDGE_KEY", "synthetic-judge")
    args = ["run", "--endpoint", url + "/event", "--out-dir", str(tmp_path)]
    assert main(args) == 0
    path = tmp_path / "transcript.jsonl"
    rows = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
    assert {r["chat"] for r in rows} == {"group", "private"}
    assert all(r["replies"] == ["先从你喜欢的开始。"] for r in rows)
    assert len({body["message_id"] for _, body, _ in calls}) == len(rows)
    assert all(auth == "Bearer synthetic-inbound" for _, _, auth in calls)
    assert main(["judge", str(path)]) == 0
    assert "先从你喜欢的开始。" in (tmp_path / "report.md").read_text("utf-8")
    assert (
        main(["judge", str(tmp_path), "--judge-url", url + "/judge", "--model", "synthetic"]) == 1
    )
    assert calls[-1][2] == "Bearer synthetic-judge"
    assert "第二轮重复" in (tmp_path / "report.md").read_text("utf-8")
    assert main(args) == 2


def test_missing_reply_and_unexpected_send_appear_with_evidence(tmp_path):
    path = tmp_path / "transcript.jsonl"
    rows = [
        {"text": "你好", "expect": "reply", "replies": []},
        {"text": "同学，帮我拿书", "expect": "silence", "replies": ["给你"]},
    ]
    path.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
    assert main(["judge", str(path)]) == 1
    report = (tmp_path / "report.md").read_text("utf-8")
    assert "第 1 轮缺少预期回复" in report and "第 2 轮预期静默" in report
    assert "同学，帮我拿书" in report


def test_sampling_failure_returns_an_error(tmp_path, endpoint):
    url, _ = endpoint
    assert main(["run", "--endpoint", url + "/down", "--out-dir", str(tmp_path)]) == 2
    assert not (tmp_path / "report.md").exists()


def test_invalid_transcript_reports_failure(tmp_path):
    path = tmp_path / "transcript.jsonl"
    path.write_text('{"text":"hello","expect":"reply"}', encoding="utf-8")
    assert main(["judge", str(path)]) == 2
    assert not (tmp_path / "report.md").exists()
