"""聊天侧取用：问近况、提过去、话题重合、无关不给；听懂与可以用；去回声；冷却；入队。"""

from __future__ import annotations

import random
from datetime import timedelta
from pathlib import Path
from typing import Any

from plugins.xiaoqing_life import resonance
from plugins.xiaoqing_life import turn_context as tc
from plugins.xiaoqing_life.digest import Resonance
from plugins.xiaoqing_life.stores import LifeStore
from tests.helpers.xiaoqing_life_test_support import at, make_cfg, new_store

MOMENT = at(14, 0)
NOW    = MOMENT.timestamp()
HOUR   = 3600.0
DAY    = 86400.0
# 群里常见的、跟她的网上生活无关的话
UNRELATED = (
    "把IP地址发我一下",
    "这个函数叫什么",
    "发一下日志",
    "我最近忙死了",
    "我刷到一个视频",
    "我之前说过这个bug",
    "我昨天加班到很晚",
    "这周末去打本吗",
    "项目有进展吗",
    "你怎么知道他不来",
)


class Rng(random.Random):
    def __init__(self, value: float) -> None:
        super().__init__(0)
        self.value = value

    def random(self) -> float:
        return self.value


def _episode(n: int, title: str, ago: float, **kw: Any) -> dict[str, Any]:
    return {
        "id"       : f"e{n}",
        "at"       : NOW - ago,
        "activity" : "hot_scroll",
        "source"   : "bili_popular",
        "item_id"  : f"bili_popular:{n}",
        "title"    : title,
        "reaction" : "挺有意思的",
        "feeling"  : "like",
        "share"    : False,
        "topics"   : [],
        "term_keys": [],
        "thread_id": "",
        **kw,
    }


def _term(
    store: LifeStore, name: str, meaning: str, *, status="known", seen_ago=DAY, **kw: Any
) -> None:
    store.terms[name] = {
        "term"          : name,
        "meaning"       : meaning,
        "usage"         : kw.pop("usage", ""),
        "tone"          : "夸",
        "status"        : status,
        "verified"      : False,
        "sources"       : ["a", "b"],
        "first_seen"    : NOW - 5 * DAY,
        "last_seen"     : NOW - seen_ago,
        "last_suggested": 0.0,
        **kw,
    }


def _call(
    store,
    text="",
    *,
    recent     = (),
    bot_recent = (),
    unknown    = (),
    rng        = 0.99,
    cfg        = None,
    mode       = "reply",
    moment     = MOMENT,
):
    payload = {
        "version"      : 1,
        "mode"         : mode,
        "text"         : text,
        "recent"       : list(recent),
        "bot_recent"   : list(bot_recent),
        "is_private"   : False,
        "unknown_terms": list(unknown),
    }
    return tc.turn_context(store, cfg or make_cfg(), payload, moment, Rng(rng))


def test_asking_about_recent_life_gives_up_to_three_recent_episodes_share_first(
    tmp_path: Path,
) -> None:
    store = new_store(tmp_path)
    store.episodes += [
        _episode(1, "猫猫的一天", 2 * HOUR),
        _episode(2, "新显卡评测", 5 * HOUR, share=True),
        _episode(3, "月全食直播", 30 * HOUR),
        _episode(4, "今年的最后一场雨", 20 * HOUR),
        _episode(5, "三天前的视频", 3 * DAY),
        # 为小课题查资料时读到的：那是小课题的材料，不当成她最近刷到的
        _episode(6, "锅具预热实验", HOUR, share=True, activity="thread_continue", thread_id="t1"),
    ]
    store.state["diary"] = {"day": "2026-11-05", "text": "今天刷了不少猫", "episode_ids": ["e1"]}
    response, _ = _call(store, "最近刷到啥好玩的了吗")
    lines = response["life_lines"]
    assert lines.startswith("你最近上网看到的") and "记录外的细节就是记不清" in lines
    assert lines.count("「") == 3 and "三天前的视频" not in lines and "锅具预热" not in lines
    assert lines.index("新显卡评测") < lines.index("猫猫的一天")  # share 优先
    assert "今天 12:00 刷B站热门，点开了「猫猫的一天」" in lines
    assert "今天大概：今天刷了不少猫" in lines
    assert response["episode_ids"] == ["e2", "e1", "e4"]


def test_referring_to_the_past_widens_to_a_week_with_summaries_after_detail_days(
    tmp_path: Path,
) -> None:
    store = new_store(tmp_path)
    store.episodes += [_episode(1, "昨天的视频", 28 * HOUR), _episode(2, "上周的视频", 8 * DAY)]
    near, _ = _call(store, "你昨天看了什么")
    assert "昨天 10:00 刷B站热门，点开了「昨天的视频」" in near["life_lines"]
    cfg = make_cfg(episode_detail_days=3)
    store.episodes.append(_episode(3, "五天前的视频", 5 * DAY))
    far, _ = _call(store, "前几天你看了啥", cfg=cfg)
    assert (
        "五天前的视频」（细节记不清了）" in far["life_lines"]
        and "你当时觉得" not in far["life_lines"].split("五天前")[1]
    )
    assert "上周的视频" not in far["life_lines"]  # 8 天超出一周


def test_topic_overlap_surfaces_one_recent_episode_and_unrelated_chat_gets_nothing(
    tmp_path: Path,
) -> None:
    store = new_store(tmp_path)
    store.episodes += [
        _episode(1, "猎户座大星云拍摄教程", 6 * HOUR, topics=["天文摄影"]),
        _episode(2, "新显卡评测", 3 * HOUR, topics=["装机"]),
        _episode(3, "很久以前的天文视频", 5 * DAY, topics=["天文摄影"]),
    ]
    response, _ = _call(store, "我周末想试试天文摄影")
    assert (
        "猎户座大星云拍摄教程" in response["life_lines"] and "新显卡" not in response["life_lines"]
    )
    assert response["life_lines"].count("「") == 1 and "很久以前" not in response["life_lines"]
    assert _call(store, "今天中午吃什么好呢")[0] is None
    assert _call(store, "最近刷到啥好玩的", cfg=make_cfg())[0] is not None
    # 她自己的感想（“挺有意思的”）跟哪段话都能凑出字面重合，不算话题对得上
    assert _call(store, "这个人说话挺有意思的")[0] is None


def _cued_store(tmp_path: Path) -> LifeStore:
    """经历、小课题、查明白的事和触动各一条：标题、话题和下面几句话没有字面重合，只有 cues 对得上。"""

    store = new_store(tmp_path)
    store.episodes.append(
        _episode(1, "时间为什么会变慢", 6 * HOUR, topics=["相对论"], cues=["黑洞", "星际穿越"])
    )
    store.threads.append(
        {"id": "t1", "title": "猎户座大星云怎么拍", "why": "想拍星云", "status": "open",
         "notes": [], "takeaway": "", "cues": ["赤道仪"]}
    )  # fmt: skip
    store.learnings.append(
        {"id": "l1", "topic": "手机拍月亮", "text": "长焦端加三脚架最稳", "cues": ["演唱会"],
         "created_at": NOW - DAY, "confidence": "verified"}
    )  # fmt: skip
    # 这条经历已经过了话题对得上的三天，触动她的那一刻还记着（触动带着经历的 cues）
    old = _episode(
        5, "四年后的最后一次点名", 5 * DAY, topics=["校园"], cues=["毕业"], uploader="", url=""
    )
    store.episodes.append(old)
    felt = Resonance(
        "bili_popular:5", "舍不得", "老师点到最后一个名字停了很久", "到齐了", "comment"
    )
    resonance.add(store.resonances, felt, old, float(old["at"]))
    return store


def test_cues_bring_up_what_the_chat_names_in_other_words(tmp_path: Path) -> None:
    """朋友换了个说法聊到同一件事：标题和话题对不上，cues 里的词原样出现在话里就想得起来；没出现就不给。"""

    store = _cued_store(tmp_path)
    for text, expected in (
        ("昨晚重温了星际穿越，好震撼", "点开了「时间为什么会变慢」"),
        ("我新买了个赤道仪", "你在查的小事：猎户座大星云怎么拍"),
        ("下周去演唱会想拍清楚点", "长焦端加三脚架最稳"),
        ("下个月就要毕业了", "看「四年后的最后一次点名」时有一刻让你舍不得"),
    ):
        response = _call(store, text)[0]
        assert response is not None and expected in response["life_lines"], text
    assert _call(store, "昨晚看了场电影")[0] is None


def test_unrelated_chat_still_gets_nothing_when_material_has_cues(tmp_path: Path) -> None:
    """给少不给多：素材带了 cues，无关的闲聊照样什么都不给。"""

    store = _cued_store(tmp_path)
    for text in (*UNRELATED, "今天中午吃什么好呢", "这个人说话挺有意思的"):
        assert _call(store, text)[0] is None, text


def test_cues_need_the_thing_they_ask_about(tmp_path: Path) -> None:
    """各类问法只认指向那件事的说法：技术群里的“地址”“叫什么”、自己的事、别人的进展都不算在问她。"""

    store = new_store(tmp_path)
    store.episodes += [
        _episode(1, "猫猫的一天", 2 * HOUR, url="https://www.bilibili.com/video/BV1"),
        _episode(2, "昨天的雨", 28 * HOUR),
    ]
    store.journal.append({"kind": "weekly", "at": NOW - DAY, "week": "w", "text": "这周刷了很多猫"})
    for text in UNRELATED:
        assert _call(store, text)[0] is None, text
    # 真在问她的照常给
    asked = {
        "你刚说的那个视频叫啥，链接发我": "BV1",
        "最近都在刷啥"         : "猫猫的一天",
        "你昨天看了什么"        : "昨天的雨",
        "这周过得怎么样"        : "这周刷了很多猫",
    }
    for text, expected in asked.items():
        response = _call(store, text)[0]
        assert response is not None and expected in response["life_lines"], text


def test_episodes_she_just_talked_about_are_not_offered_again(tmp_path: Path) -> None:
    store = new_store(tmp_path)
    store.episodes.append(_episode(1, "猫猫的一天", 2 * HOUR))
    response, _ = _call(store, "最近刷到啥好玩的", bot_recent=["我刚看了个猫猫的一天，笑死"])
    assert response is None


def test_threads_are_phrased_by_state(tmp_path: Path) -> None:
    store = new_store(tmp_path)
    store.threads += [
        {
            "id"      : "t1",
            "title"   : "猎户座大星云怎么拍",
            "why"     : "想拍星云",
            "status"  : "open",
            "steps"   : 1,
            "notes"   : [],
            "takeaway": "",
        },
        {
            "id"      : "t2",
            "title"   : "这个梗哪来的",
            "why"     : "好奇",
            "status"  : "done",
            "steps"   : 3,
            "notes"   : [],
            "takeaway": "来自某个直播切片",
        },
    ]
    asking, _ = _call(store, "最近在忙什么")
    assert "你在查的小事：猎户座大星云怎么拍（还没查完，可以说在研究）" in asking["life_lines"]
    done, _ = _call(store, "你知道这个梗哪来的吗")
    assert "你前几天查过：这个梗哪来的，收获：来自某个直播切片" in done["life_lines"]
    store.threads[0]["status"] = "reviewing"
    reviewing, _ = _call(store, "最近在忙什么")
    assert "还没查完" not in reviewing["life_lines"] and "查得差不多了" in reviewing["life_lines"]


def test_understood_terms_come_from_the_message_or_recent_turns_and_include_fading(
    tmp_path: Path,
) -> None:
    store = new_store(tmp_path)
    _term(store, "哈基米", "对猫咪的爱称", usage="看到猫时感叹")
    _term(store, "南北绿豆", "对哈基米的另一种说法", status="fading")
    _term(store, "没出现", "不相关")
    response, _ = _call(store, "你看这个哈基米", recent=["刚才有人提到南北绿豆"])
    notes = response["slang_notes"]
    assert notes.startswith("你在网上学到的说法") and "对得上时也可以自己用" in notes
    assert "「哈基米」：对猫咪的爱称，看到猫时感叹" in notes and "「南北绿豆」" in notes
    assert "没出现" not in notes and "可以顺手用的" not in notes  # 掷骰没中不推荐
    assert set(response["term_keys"]) == {"哈基米", "南北绿豆"}


def test_usable_term_needs_known_fresh_relevant_unspoken_and_cooled(tmp_path: Path) -> None:
    store = new_store(tmp_path)
    _term(store, "哈基米", "对猫咪的爱称", usage="看到猫图拍得好可爱时感叹")
    ask = "你家猫图拍得好可爱，是什么猫"
    response, dirty = _call(store, ask, rng=0.0)
    assert "可以顺手用的：「哈基米」" in response["slang_notes"] and dirty
    assert store.terms["哈基米"]["last_suggested"] == NOW
    assert _call(store, ask, rng=0.0)[0] is None  # 冷却期内不再推
    store.terms["哈基米"]["last_suggested"] = NOW - 7 * HOUR
    assert _call(store, ask, rng=0.0)[0] is not None  # 过了冷却
    store.terms["哈基米"]["last_suggested"] = 0.0
    assert _call(store, ask, bot_recent=["哈基米哈基米"], rng=0.0)[0] is None  # 她刚说过
    assert _call(store, "完全无关的话题讨论", rng=0.0)[0] is None
    store.terms["哈基米"]["status"] = "fading"
    assert _call(store, ask, rng=0.0)[0] is None
    store.terms["哈基米"] |= {"status": "known", "last_seen": NOW - 22 * DAY}
    assert _call(store, ask, rng=0.0)[0] is None  # 21 天没看到不推
    store.terms["哈基米"]["last_seen"] = NOW - DAY
    assert _call(store, ask, rng=0.99)[0] is None  # 概率没中
    assert _call(store, ask, cfg=make_cfg(active_use_probability=0.0), rng=0.0)[0] is None


def test_expression_hint_needs_situation_overlap_and_respects_cooldown(tmp_path: Path) -> None:
    store = new_store(tmp_path)
    store.expressions.append(
        {
            "id"            : "x1",
            "situation"     : "当想夸一件事又顺带损一下时",
            "pattern"       : "X基础，Y不基础",
            "kind"          : "phrase",
            "sources"       : ["a", "b"],
            "first_seen"    : NOW - DAY,
            "last_seen"     : NOW - DAY,
            "last_suggested": 0.0,
        }
    )
    response, dirty = _call(store, "这个手机想夸一下又想损一下", rng=0.0)
    assert response["expression_hint"] == "当想夸一件事又顺带损一下时：X基础，Y不基础" and dirty
    assert _call(store, "这个手机想夸一下又想损一下", rng=0.0)[0] is None
    assert _call(store, "今天天气不错", rng=0.0)[0] is None


def test_group_words_go_to_baike_only_after_two_days_without_session_info(tmp_path: Path) -> None:
    """群里没确认意思的说法只记词本身和日期；两天以上都出现过才去百科查（只出现一回的多半是临时说法）。"""

    store = new_store(tmp_path)
    _term(store, "哈基米", "已知")
    words = ["绝绝子", "绝绝子", "哈基米", "nmsl", "加微信领福利", " "]
    yesterday = MOMENT - timedelta(days=1)
    response, dirty = _call(store, "你好", unknown=words, moment=yesterday)
    assert response is None and dirty and store.state["lookup_queue"] == []
    assert _call(store, "你好", unknown=words, moment=yesterday)[1] is False  # 同一天再听到不算
    response, dirty = _call(store, "你好", unknown=words)
    assert response is None and dirty and store.state["lookup_queue"] == ["绝绝子"]
    assert set(store.state["group_words"]) == {"绝绝子"}  # 已知的、脏话、屏蔽词不记
    # 百科查词关着：照样记下，不排队
    off = make_cfg(sources={"baike_lookup": False})
    store.state["lookup_queue"] = []
    _call(store, "你好", unknown=["绝绝子2"], cfg=off, moment=yesterday)
    _call(store, "你好", unknown=["绝绝子2"], cfg=off)
    assert store.state["lookup_queue"] == [] and "绝绝子2" in store.state["group_words"]
    for n in range(30):
        tc.enqueue_unknown(store, [f"词{n}"], make_cfg(), yesterday)
        tc.enqueue_unknown(store, [f"词{n}"], make_cfg(), MOMENT)
    assert len(store.state["lookup_queue"]) == 20


def test_proactive_mode_returns_no_candidates_for_now_and_bad_payloads_are_tolerated(
    tmp_path: Path,
) -> None:
    store = new_store(tmp_path)
    store.episodes.append(_episode(1, "猫猫的一天", HOUR, share=True))
    proactive = _call(store, "", mode="proactive")[0]
    assert proactive["share_candidates"][0]["episode_id"] == "e1" and proactive["life_lines"] == ""
    payload = {
        "text"         : 5,
        "recent"       : "x",
        "bot_recent"   : [1, None],
        "unknown_terms": {"a": 1},
        "mode"         : 3,
    }
    response, dirty = tc.turn_context(store, make_cfg(), payload, MOMENT, Rng(0.9))
    assert response is None and not dirty
    clean = tc.clean_payload(
        {
            "text"         : "x" * 900,
            "recent"       : ["a"] * 20,
            "unknown_terms": [f"{n}" + "长" * 30 for n in range(9)],
        }
    )
    assert len(clean["text"]) == 500 and len(clean["recent"]) == 8 and len(clean["unknown"]) == 3
    assert len(clean["unknown"][0]) == 12


def _payload(text: str, **kw: Any) -> dict[str, Any]:
    return {"version": 1, "mode": "reply", "text": text, "recent": [], "bot_recent": [], **kw}


def test_a_learning_already_said_in_the_thread_line_is_not_repeated(tmp_path: Path) -> None:
    """同一句收获在给聊天的生活块里只出现一次（小课题行、自己查明白的、更正行不重复）。"""

    store    = new_store(tmp_path)
    takeaway = "不粘锅涂层建议低于250℃使用，约260℃以上才分解"
    store.threads.append(
        {"id": "t1", "title": "不粘锅能烧到多少度", "why": "怕烧坏", "status": "done",
         "takeaway": takeaway, "confidence": "verified", "notes": [], "updated_at": NOW - DAY}
    )  # fmt: skip
    store.learnings.append(
        {"id": "l1", "topic": "不粘锅能烧到多少度", "text": takeaway, "thread_id": "t1",
         "episode_ids": [], "created_at": NOW - DAY, "last_used": 0.0, "confidence": "verified"}
    )  # fmt: skip
    reply, _ = tc.turn_context(
        store, make_cfg(), _payload("不粘锅能烧到多少度来着"), MOMENT, Rng(0.9)
    )
    assert reply is not None
    assert reply["life_lines"].count(takeaway) == 1


def test_terms_she_verified_are_handed_back_for_the_group_jargon(tmp_path: Path) -> None:
    store                    = new_store(tmp_path)
    store.terms["city不city"] = {
        "term": "city不city", "meaning": "时髦不时髦", "usage": "", "tone": "中性", "sources": ["baike:city不city"],
        "status": "known", "verified": True, "first_seen": NOW, "last_seen": NOW, "last_suggested": 0.0,
    }  # fmt: skip
    request = _payload(
        "你这身也太city不city了", is_private=False, unknown_terms=["city不city", "依托答辩"]
    )
    reply, _ = tc.turn_context(store, make_cfg(), request, MOMENT, Rng(0.9))
    assert reply is not None
    assert reply["verified_terms"] == [{"term": "city不city", "meaning": "时髦不时髦"}]


def test_shown_keys_name_what_life_lines_actually_gave(tmp_path: Path) -> None:
    from plugins.xiaoqing_life import memory_bridge

    store = new_store(tmp_path)
    store.episodes.append(_episode(1, "猫猫打太极", 2 * HOUR, share=True))
    store.learnings.append(
        {
            "id"        : "l1",
            "topic"     : "天文",
            "text"      : "星云是气体和尘埃",
            "confidence": "verified",
            "created_at": NOW - DAY,
        }
    )
    store.journal.append(
        {
            "kind"       : "diary",
            "at"         : NOW - DAY,
            "day"        : "2026-01-04",
            "text"       : "昨天刷了好多猫猫",
            "episode_ids": [],
        }
    )
    asked, _ = _call(store, "最近刷到啥好玩的")
    assert asked is not None and asked["shown_keys"] == ["e1"]
    learned, _ = _call(store, "最近学到啥了")
    assert learned is not None and "l1" in learned["shown_keys"]
    week, _ = _call(store, "这几天过得怎么样")
    assert week is not None and "diary:2026-01-04" in week["shown_keys"]
    # 和发布到统一记忆时用的键一致，聊天才能对上
    ops  = memory_bridge.pending_ops(store, make_cfg(), 0.0)
    keys = {op["key"] for op in ops}
    assert {"e1", "l1", "diary:2026-01-04"} <= keys


def test_terms_the_group_block_already_explained_are_not_explained_again(tmp_path: Path) -> None:
    store = new_store(tmp_path)
    _term(store, "绝绝子", "非常好", seen_ago=DAY)
    _term(store, "哈基米", "猫猫", seen_ago=DAY)
    payload = {
        "version"        : 1,
        "mode"           : "reply",
        "text"           : "这只哈基米真是绝绝子",
        "recent"         : [],
        "bot_recent"     : [],
        "is_private"     : False,
        "unknown_terms"  : [],
        "explained_terms": ["绝绝子"],
    }
    result, _ = tc.turn_context(store, make_cfg(), payload, MOMENT, Rng(0.0))
    assert result is not None
    assert "哈基米" in result["slang_notes"] and "绝绝子" not in result["slang_notes"]
    # 群友用到了还是记下：词条的“在聊天里听到过”照常更新
    assert "chat" in store.terms["绝绝子"]["sources"]
    # 不交 explained_terms 时两个都会解释
    again, _ = tc.turn_context(
        store, make_cfg(), {**payload, "explained_terms": []}, MOMENT, Rng(0.0)
    )
    assert again is not None and "绝绝子" in again["slang_notes"]


def test_one_detailed_episode_brings_the_saying_learned_there(tmp_path: Path) -> None:
    """说起一条经历时带上从这条底下学到的说法：她讲这条时就能顺口用上。"""

    store = new_store(tmp_path)
    store.episodes.append(
        _episode(1, "我的世界克苏鲁全集", 2 * HOUR, topics=["我的世界"], term_keys=["克总发糖"])
    )
    _term(store, "克总发糖", "调侃克苏鲁内容像在发糖")
    lines = _call(store, "最近刷到啥好玩的")[0]["life_lines"]
    assert "这条底下大家在说「克总发糖」（调侃克苏鲁内容像在发糖）" in lines


def test_given_items_count_when_she_mentions_them_and_when_someone_answers(
    tmp_path: Path,
) -> None:
    """交出去的经历她说起了算一次用上；说起之后有人开口算判过一次，下一个开口的人接着她的话说算一次有人接话。
    都只算一次。"""

    store = new_store(tmp_path)
    store.episodes.append(_episode(1, "猫猫第一次看雪", 2 * HOUR))
    _call(store, "最近刷到啥好玩的")
    said   = "今天刷到猫猫第一次看雪，歪着头看了半天"
    recent = ["最近刷到啥好玩的", said, "猫猫看雪也太可爱了"]
    for _ in range(2):
        _call(store, "猫猫看雪也太可爱了", recent=recent, bot_recent=[said])
    counts = store.state["stats"][tc.day_key(MOMENT)]
    assert [counts[f"chat.life_{key}"] for key in ("used", "judged", "engaged")] == [1, 1, 1]
    # 没说起的不算；说起了但后面的话和她那句对不上，算用上、判过，不算有人接话
    store.episodes.append(_episode(2, "新显卡评测", HOUR))
    _call(store, "最近刷到啥好玩的")
    other = "看了个新显卡评测，有点贵"
    _call(store, "吃饭去了", recent=[other, "吃饭去了"], bot_recent=[other])
    counts = store.state["stats"][tc.day_key(MOMENT)]
    assert [counts[f"chat.life_{key}"] for key in ("used", "judged", "engaged")] == [2, 2, 1]
    assert (counts["chat.reply_judged"], counts["chat.reply_engaged"]) == (2, 1)


def test_every_reply_is_judged_once_as_the_baseline_for_life_material(tmp_path: Path) -> None:
    """对照：她的每条回复（用没用生活素材都算）在之后有人开口时判一次有没有人接她的话，口径和生活素材那边
    一样；还没人开口的先不判，之后几轮还在最近对话里的不再判。落盘的只有指纹，不存回复原文。"""

    store  = new_store(tmp_path)
    first  = "周末去爬山了，腿到现在还酸"
    second = "那家店的拉面汤底很浓"
    turns  = [
        ["周末干嘛了", first],
        ["周末干嘛了", first, "爬山了腿酸很正常"],
        ["周末干嘛了", first, "爬山了腿酸很正常", second, "饿了"],
        [first, "爬山了腿酸很正常", second, "饿了", "去吃饭"],
    ]
    for recent in turns:
        mine = [line for line in recent if line in (first, second)]
        _call(store, "嗯嗯", recent=recent, bot_recent=mine)
    counts = store.state["stats"][tc.day_key(MOMENT)]
    assert (counts["chat.reply_judged"], counts["chat.reply_engaged"]) == (2, 1)
    assert "chat.life_judged" not in counts  # 这几轮没有交出去的生活素材
    assert first not in str(store.state) and second not in str(store.state)
