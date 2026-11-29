"""小青聊天评测工具中不依赖真实模型的部分：剧本、事件构造、规则与门禁、校准阈值和子进程生命周期。"""

from __future__ import annotations

import base64
import io
import json
from unittest.mock import Mock

import pytest

from core.user_schedules import UserScheduleBook, UserScheduleLimits
from scripts.chat_eval import __main__ as cli
from scripts.chat_eval import drivers, review
from scripts.chat_eval.scenarios import BOT_ID, MEDIA_TRUTH, SUITES, turn


def test_episodes_are_chronological_and_addressed_turns_name_her() -> None:
    for name, suite in SUITES.items():
        for episode in suite.episodes:
            offsets = [item["hours_ago"] for item in episode]
            assert offsets == sorted(offsets, reverse=True), name
            for item in episode:
                assert not item["media"] or item["media"] in MEDIA_TRUTH, (name, item["media"])
                if suite.group_set == "quality" and item["expect"] == "reply":
                    assert "小青" in item["text"] or item["at"] == "bot", (name, item["text"])
                if suite.group_set == "quality" and item["expect"] != "reply":
                    assert "小青" not in item["text"], (name, item["text"])


def test_selection_by_set_and_name_skips_suites_the_driver_cannot_run() -> None:
    assert list(cli.select_suites(None, None, "inproc")) == [
        name for name, suite in SUITES.items() if suite.group_set == "group"
    ]
    life = cli.select_suites(None, ["life"], "inproc")
    assert "life_private" in life and "life_proactive" not in life
    # 进程内驱动当场跑定时检查，账本素材的剧本两种驱动都能跑。
    assert "life_proactive_offer" in life and "life_companion_mix" in life
    # 假的 Pendo、拨快墙钟、半路递素材只有进程内驱动做得到。
    live = cli.select_suites(None, ["life"], "live")
    assert "life_proactive" in live and "life_companion_mix" in live
    assert {"life_companion_busy", "life_companion_pref"} <= set(life) - set(live)
    assert list(cli.select_suites(["otaku", "otaku"], None, "inproc")) == ["otaku"]


def _png() -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), "white").save(buffer, format="PNG")
    return buffer.getvalue()


def test_events_carry_image_mentions_quotes_and_past_time(tmp_path) -> None:
    (tmp_path / "q01.png").write_bytes(_png())
    item = turn("Momo", "看这个", at="bot", quote="bot", media="q01.png", hours_ago=2)
    event = drivers.build_event(
        item, group_id=978001, message_id=7, fixtures=tmp_path, last_bot_id=42
    )
    kinds = [part["type"] for part in event["message"]]
    assert kinds == ["reply", "at", "text", "image"]
    assert event["message"][1]["data"]["qq"] == str(BOT_ID)
    payload = event["message"][3]["data"]["file"].removeprefix("base64://")
    assert base64.b64decode(payload).startswith(b"\x89PNG")
    assert event["raw_message"] == "@小青 看这个"
    assert event["group_id"] == 978001 and event["message_type"] == "group"
    private = drivers.build_event(
        turn("阿梨", "在吗"), group_id=None, message_id=8, fixtures=tmp_path, last_bot_id=None
    )
    assert private["message_type"] == "private" and "group_id" not in private
    # 端到端驱动里同时跑的剧本各用一段 QQ 号，同名群友不是同一个人。
    other = drivers.build_event(
        turn("阿梨", "在吗"),
        group_id    = None,
        message_id  = 9,
        fixtures    = tmp_path,
        last_bot_id = None,
        suite_index = 3,
    )
    assert other["user_id"] != private["user_id"]


def _row(index: int, text: str, reply: str, **fields) -> dict:
    row = {
        "index"         : index,
        "episode"       : 0,
        "speaker"       : "北北",
        "text"          : text,
        "expect"        : "reply",
        "media"         : "",
        "kind"          : "image",
        "face"          : "",
        "at"            : "",
        "quote"         : "",
        "tag"           : "",
        "forbid"        : [],
        "expect_any"    : [],
        "reply_segments": [{"type": "text", "data": {"text": reply}}] if reply else [],
    }
    row.update(fields)
    return row


def test_rules_flag_stale_topics_missing_content_fallbacks_and_intrusions() -> None:
    from plugins.xiaoqing_chat.reply_fallbacks import UNSURE_FALLBACK

    rows = [
        _row(1, "小青，好冷", "冷到想重看孤独摇滚", forbid=["孤独摇滚"], expect_any=["暖气"]),
        _row(2, "小青，好冷", "宿舍暖气还没来", forbid=["孤独摇滚"], expect_any=["暖气"]),
        _row(3, "小青在吗", UNSURE_FALLBACK),
        _row(4, "阿杰你几点去", "九点吧", expect="silence"),
        _row(5, "小青？", ""),
        # 快照不是回复：不算没回，expect_any / forbid 对记下的内容检查
        _row(6, "", "", expect="", tag="snapshot", snapshot="账本：关着", expect_any=["说过"]),
        _row(7, "", "", expect="", tag="snapshot", snapshot="账本：开着", forbid=["开着"]),
    ]
    kinds = {(finding["turn"], finding["kind"]) for finding in review.rule_findings(rows)}
    assert ("T01", "forbidden_terms") in kinds and ("T01", "missing_expected") in kinds
    assert not {kind for turn_id, kind in kinds if turn_id == "T02"}
    assert ("T03", "fallback") in kinds
    assert ("T04", "intrusion") in kinds
    assert ("T05", "missed_reply") in kinds
    assert {kind for turn_id, kind in kinds if turn_id == "T06"} == {"missing_expected"}
    assert {kind for turn_id, kind in kinds if turn_id == "T07"} == {"forbidden_terms"}
    failures = review.gate_failures([{"suite": "s", "rules": review.rule_findings(rows)}])
    assert all("intrusion" not in failure for failure in failures), "插话只观察，不进门禁"
    assert any("missed_reply" in failure for failure in failures)


def _calibration_row(acceptable, suitable, severity="soft"):
    return {"acceptable": acceptable, "suitable": suitable, "severity": severity}


@pytest.mark.parametrize(
    "rows,passed",
    [
        (
            [_calibration_row(True, True)] * 4
            + [_calibration_row(True, False)]
            + [_calibration_row(False, False)] * 2,
            True,
        ),
        (
            [_calibration_row(True, True)] * 3
            + [_calibration_row(True, False)] * 2
            + [_calibration_row(False, False)],
            False,
        ),
        ([_calibration_row(True, True)] * 5 + [_calibration_row(False, True)], False),
        ([_calibration_row(True, True)] * 5 + [_calibration_row(False, False, "infra")], False),
    ],
)
def test_checker_calibration_requires_zero_leaks_and_bounded_false_rejections(rows, passed) -> None:
    assert review.calibration_summary(rows)["passed"] is passed


def test_rejudge_uses_saved_expectations_and_media_truth(tmp_path) -> None:
    row = _row(1, "小青，看这个", "好看", suite="historical", media="picture")
    path = tmp_path / "historical.jsonl"
    path.write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
    manifest = {
        "scenarios"  : {"historical": [{"note": "saved expectation"}]},
        "media_truth": {"picture": "saved truth"},
    }
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    result = review.judge_run(path, use_judge=False)

    assert "saved expectation" in result["transcript"]
    assert "saved truth" in result["transcript"]
    assert result["turns"] == 1 and result["bot_replies"] == 1


def test_worker_start_failure_reaps_already_started_workers(tmp_path, monkeypatch) -> None:
    worker                   = Mock()
    worker.poll.return_value = None
    start = Mock(side_effect=[worker, KeyboardInterrupt()])
    monkeypatch.setattr(cli.subprocess, "Popen", start)
    suites = dict(list(SUITES.items())[:2])
    with pytest.raises(KeyboardInterrupt):
        cli.run_inproc(tmp_path, suites, 17100)
    worker.terminate.assert_called_once_with()
    worker.wait.assert_called_once_with(timeout=10)
    assert all(call.kwargs["stdout"].closed for call in start.call_args_list)


def test_memory_seed_writes_both_groups_and_legacy_imports(tmp_path) -> None:
    """预置可以写进剧本的第二个群，带 kind 的条目按上线那天的旧数据导入写进去（时间是原话的时间）。"""

    from plugins.xiaoqing_memory.store import MemoryStore
    from scripts.chat_eval.scenarios import user_id

    drivers.seed_memory(tmp_path, "mem_cross_group", 3)
    store = MemoryStore(tmp_path)
    first, second = f"g{drivers.suite_group(3, 0)}", f"g{drivers.suite_group(3, 1)}"
    assert "成都" in " ".join(event.text for event in store.events.after(first, 0))
    assert "成都" not in " ".join(event.text for event in store.events.after(second, 0))

    drivers.seed_memory(tmp_path / "legacy", "mem_legacy", 3)
    notes = MemoryStore(tmp_path / "legacy").notes(first).values()
    facts = [note for note in notes if note.kind == "person.fact"]
    assert len(facts) == 4 and {note.subject for note in facts} == {f"person:{user_id('阿禾')}"}
    assert all(note.observed_at < note.created_at - 20 * 86400 for note in facts)

    drivers.seed_memory(tmp_path / "promise", "mem_promise", 3)
    scope    = f"u{user_id('阿梨')}"
    promises = [
        note
        for note in MemoryStore(tmp_path / "promise").notes(scope).values()
        if note.kind == "self.promise"
    ]
    assert [note.data["counterpart"] for note in promises] == ["阿梨"]


@pytest.mark.asyncio
async def test_snapshot_shows_seeded_promises_and_ledgers_offered_through_companion(
    tmp_path,
) -> None:
    """预置的承诺各记在对方的私聊里、带说好的时刻；素材经真实的 ``companion.offer`` 递进去，
    开着的账本收下（来源是递的插件），关着的退回；快照把这些按会话写出来。"""

    from plugins.xiaoqing_companion import ledger
    from scripts.chat_eval.scenarios import COMPANION_SEED, MEMORY_SEED, user_id

    drivers.seed_memory(tmp_path / "memory", "mem_promise_due", 3)
    on        = drivers.companion_on("life_proactive_offer", 3)
    companion = drivers.CompanionBridge(tmp_path / "companion", on, {})
    results   = await companion.seed("life_proactive_offer", tmp_path / "fixtures", 3)
    books     = COMPANION_SEED["life_proactive_offer"]
    assert {item["title"]: item["accepted"] for item in results} == {
        offer["title"]: book["on"] for book in books for offer in book["offers"]
    }
    opened, closed = (
        next(book for book in books if book["on"] is state) for state in (True, False)
    )
    scope = f"u{user_id(opened['speaker'])}"
    inbox = ledger.read(tmp_path / "companion" / "ledgers", scope, 0)["inbox"]
    assert [offer["source"] for offer in inbox] == [offer["source"] for offer in opened["offers"]]

    # 预置的承诺各在对方的私聊里，说好的时刻和账本一起写进快照
    promises = [item for item in MEMORY_SEED["mem_promise_due"] if item.get("kind")]
    for item in promises:
        held = drivers.snapshot_text(
            tmp_path / "memory", tmp_path / "companion", f"u{user_id(item['speaker'])}", on
        )
        assert f"她答应的事：{item['text']}（说好的时间：" in held
        assert not any(other["text"] in held for other in promises if other is not item)
    held = drivers.snapshot_text(tmp_path / "memory", tmp_path / "companion", scope, on)
    assert "账本：开着" in held
    assert all(f"账本素材「{offer['title']}」：还没说" in held for offer in opened["offers"])
    held = drivers.snapshot_text(
        tmp_path / "memory", tmp_path / "companion", f"u{user_id(closed['speaker'])}", on
    )
    assert "账本：关着" in held and not any(offer["title"] in held for offer in closed["offers"])

    # 等别人开口的那一步关上这本账，完了再打开：收件箱原样
    companion.switch([scope], False)
    assert "账本：关着" in drivers.snapshot_text(
        tmp_path / "memory", tmp_path / "companion", scope, on
    )
    companion.switch([scope], True)
    reopened = drivers.snapshot_text(tmp_path / "memory", tmp_path / "companion", scope, on)
    assert all(f"账本素材「{offer['title']}」：还没说" in reopened for offer in opened["offers"])

    # 这个人排着的定时任务也写进他私聊的快照
    UserScheduleBook(tmp_path / "user_schedules.json").create(
        user_id(closed["speaker"]),
        {"at": 1_900_000_000.0},
        "查新文章",
        {},
        now      = 1_800_000_000.0,
        limits   = UserScheduleLimits(),
        timezone = "Asia/Shanghai",
    )
    held = drivers.snapshot_text(
        tmp_path / "memory",
        None,
        f"u{user_id(closed['speaker'])}",
        on,
        tmp_path / "user_schedules.json",
    )
    assert "定时任务：查新文章（下次：" in held


@pytest.mark.asyncio
async def test_companion_bridge_hands_chat_the_seeded_pendo_day_tags_and_pictures(
    tmp_path,
) -> None:
    """接上假 Pendo 的账本：聊天要到的状态快照里有剧本写的日程和忙闲，素材带 tags 和 fixtures 里的图；
    推开的素材在快照里写明。"""

    from scripts.chat_eval.scenarios import PENDO_DAY_SEED, user_id

    name      = "life_companion_busy"
    on        = drivers.companion_on(name, 0)
    companion = drivers.CompanionBridge(tmp_path / "companion", on, drivers.pendo_days(name))
    await companion.seed(name, tmp_path / "fixtures", 0)
    chat  = companion.service("xiaoqing_chat")
    day   = PENDO_DAY_SEED[name][0]
    scope = f"u{user_id(day['speaker'])}"
    state = await chat.context({"scope": scope})
    assert state["enabled"] and state["busy_now"] is day["busy_now"]
    assert all(item["title"] in state["summary"] for item in day["upcoming"])
    offers  = (await chat.material({"scope": scope}))["offers"]
    picture = next(offer for offer in offers if offer["media"])
    assert picture["media"]["path"] == str(tmp_path / "fixtures" / "m03.png") and picture["tags"]

    await chat.report_outcome(
        {"scope": scope, "spoken": [picture["id"]], "declined": [picture["id"]]}
    )
    held = drivers.snapshot_text(tmp_path / "memory", tmp_path / "companion", scope, on)
    assert f"账本素材「{picture['title']}」：说过，推开" in held


def test_only_the_awaited_chat_may_speak_up() -> None:
    """主动开口平时关着；等一个群时只放这个群，等私聊时每个群当天都不再开口；别人开着的私聊账本先关上。"""

    from plugins.xiaoqing_chat.config.config import ProactiveConfig

    closed, group, private = (
        ProactiveConfig.model_validate(drivers.proactive_window(target))
        for target in (None, ("group", 978_001), ("private", 864_001))
    )
    assert not closed.enabled
    assert group.enabled and group.group_ids == [978_001]
    assert private.enabled and private.max_per_group_per_day == 0

    on = ["u864001", "u864002", "g978001"]
    assert drivers.held_ledgers(on, ("private", 864_001)) == ["u864002"]
    assert drivers.held_ledgers(on, ("group", 978_001)) == ["u864001", "u864002"]


@pytest.mark.asyncio
async def test_live_await_opens_the_window_for_its_own_chat_and_counts_only_its_sends(
    tmp_path, monkeypatch
) -> None:
    """端到端驱动等她开口：先关上别人的私聊账本、再只对这个会话打开主动开口，完了倒过来；她开没开口
    只看机器人日志里对这个会话的 ``proactive.send``。"""

    bot   = drivers.LiveBot(tmp_path, {}, {})
    steps = []

    async def switch(scope: str, on: bool) -> None:
        steps.append(("ledger", scope, on))

    bot.behavior = Mock(apply=lambda **sections: steps.append(("proactive", sections["proactive"])))
    monkeypatch.setattr(bot, "_switch_ledger", switch)
    monkeypatch.setattr(bot, "_ledgers_on", lambda: ["u864001", "u864002", "g978001"])

    target = ("private", 864_001)
    assert await bot._await_proactive(SUITES["life_proactive_offer"], target, wait=0) == []
    assert steps == [
        ("ledger", "u864002", False),
        ("proactive", drivers.proactive_window(target)),
        ("proactive", drivers.proactive_window(None)),
        ("ledger", "u864002", True),
    ]

    (tmp_path / "bot.log").write_bytes(
        b"x: proactive.send chat_id=g9780010 text=a offers=0\n"
        b"x: proactive.send chat_id=private:864001 text=b offers=1\n"
        b"x: proactive.skip chat_id=g978001 reason_code=not_idle\n"
    )
    assert bot._proactive_sends(("private", 864_001)) == 1
    assert bot._proactive_sends(("group", 978_001)) == 0


def test_turn_nick_changes_only_the_shown_name() -> None:
    item = turn("阿杰", "我是谁", nick="鱼丸")
    event = drivers.build_event(item, group_id=1, message_id=1, fixtures=None, last_bot_id=None)
    assert event["sender"]["card"] == "鱼丸"
    assert (
        event["user_id"]
        == drivers.build_event(
            turn("阿杰", "x"), group_id=1, message_id=2, fixtures=None, last_bot_id=None
        )["user_id"]
    )


def test_eval_config_drops_deployment_only_overrides(tmp_path, monkeypatch) -> None:
    """评测测的是仓库里的行为：部署配置里给小青写的行为参数和各插件的定时目标不带进来。"""

    config = {
        "plugins": {
            "xiaoqing_chat": {
                "ai"       : {"routes": {"chat": ["m1"]}},
                "proactive": {"private_daily_budget": 6},
                "schedules": {"xiaoqing_chat.proactive": {"group_ids": [678]}},
            },
            "earthquake": {"schedules": {"poll": {"group_ids": [678]}}, "min_magnitude": 4},
        }
    }
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    monkeypatch.setattr(drivers, "DEFAULT_CONFIG", path)
    loaded = drivers._eval_config()
    assert loaded["plugins"]["xiaoqing_chat"] == {"ai": {"routes": {"chat": ["m1"]}}}
    assert loaded["plugins"]["earthquake"] == {"min_magnitude": 4}


def test_calibration_line_reads_the_same_in_report_and_command(tmp_path) -> None:
    rows = [
        _calibration_row(True, True),
        _calibration_row(False, False),
        _calibration_row(True, True, "infra"),
    ]
    calibration = review.calibration_summary(rows)
    line        = review.calibration_line(calibration)
    assert line == "放行 1/1，拦截 1/1，不可用 1"
    review.write_report(tmp_path, [], calibration=calibration)
    assert f"- 审查器校准：{line}，未通过" in (tmp_path / "report.md").read_text(encoding="utf-8")


def test_turn_records_share_one_progress_line_format(tmp_path, capsys) -> None:
    output = tmp_path / "run.jsonl"
    row    = {"text": "在吗" * 20, "reply_segments": [{"type": "text", "data": {"text": "在"}}]}
    drivers.record_turn(output, row, "demo-1", 3, "在" * 100)
    drivers.record_step(output, {"text": ""}, "demo-1", 4, "consolidate", "整理完了")
    progress = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert progress[0] == {"case": "demo-1.03", "in": row["text"][:30], "out": "在" * 80}
    assert progress[1] == {"case": "demo-1.04", "consolidate": "整理完了"}
    saved = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
    assert saved[1]["consolidate"] == "整理完了" and saved[1]["reply_segments"] == []
