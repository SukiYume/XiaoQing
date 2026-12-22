"""人设卡各节交给谁，作息时段的读法和每天的浮动，以及她的一天从哪到哪。"""

from datetime import date, datetime, timedelta

import pytest

from core.sdk.persona import SCOPE_CHAT, PersonaCard, clock_text, day_key, day_minute, life_day

CARD = """<!-- 说明不交给模型 -->
## 身份
{{name}}是学生
## 说话〔聊天〕
短一点
## 帮忙〔办事〕
说清结果
## 心境〔心境〕
- 有点困
## 手头〔手头〕
- 借来的书：读到第十二页
## 作息〔作息〕
- 周五至周一 23:00-07:00 睡觉（睡）
- 工作日 08:00-11:50 上课（忙）
- 每天 08:00-24:00 自习
"""


def test_each_reader_gets_its_own_sections():
    card  = PersonaCard.parse(CARD)
    texts = {
        "facts": card.facts("小青"),
        "chat" : card.scoped(SCOPE_CHAT, "小青"),
        "agent": card.for_agent("小青"),
    }
    readers = {
        body: [name for name, text in texts.items() if body in text]
        for body in ("小青是学生", "短一点", "说清结果", "有点困", "借来的书", "说明不交给模型")
    }
    assert readers == {
        "小青是学生"  : ["facts", "agent"],
        "短一点"    : ["chat"],
        "说清结果"   : ["agent"],
        "有点困"    : [],
        "借来的书"   : [],
        "说明不交给模型": [],
    }
    assert card.moods == ("有点困",)
    assert card.pursuits == (("借来的书", "读到第十二页"),)


@pytest.mark.parametrize(
    ("moment", "activity"),
    [
        (datetime(2026, 12, 11, 23, 30), "睡觉"),  # 周五夜里
        (datetime(2026, 12, 15, 6, 59), "睡觉"),  # 周一那晚睡到周二早上
        (datetime(2026, 12, 16, 6, 59), None),  # 周二那晚没写
        (datetime(2026, 12, 15, 9), "上课"),  # 前面的条目优先
        (datetime(2026, 12, 12, 9), "自习"),
    ],
)
def test_routine_slot_at_a_moment(moment, activity):
    slot = PersonaCard.parse(CARD).slot_at(moment)
    assert (slot and slot.activity) == activity


DRIFTING = """## 身份
学生
## 作息〔作息〕
- 每天 23:00-07:00 ±40 睡觉（睡）
- 每天 08:00-11:50 上课（忙）
"""


def _spans(card: PersonaCard, day: date) -> list[tuple[int, int, str]]:
    return [(span.start, span.end, span.slot.activity) for span in card.day_plan(day) if span.slot]


def test_drifting_slots_move_within_their_range_and_a_day_reads_the_same_for_everyone():
    card  = PersonaCard.parse(DRIFTING)
    first = date(2026, 12, 14)
    days = [first + timedelta(days=offset) for offset in range(14)]
    wakes, beds = [], []
    for day in days:
        woke, lesson, slept = _spans(card, day)
        # 她的一天从凌晨 5 点开头的那段觉算起，到次日凌晨 5 点；没写浮动的上课是准点。
        assert (woke[0], slept[1], lesson[:2]) == (5 * 60, 29 * 60, (8 * 60, 11 * 60 + 50))
        wakes.append(woke[1])
        beds.append(slept[0])
    assert all(7 * 60 - 40 <= minute <= 7 * 60 + 40 for minute in wakes)
    assert all(23 * 60 - 40 <= minute <= 23 * 60 + 40 for minute in beds)
    assert len(set(wakes)) > 7 and len(set(beds)) > 7, "每天各偏各的"
    # 另一处重新读同一张卡，同一天还是同一份。
    again = PersonaCard.parse(DRIFTING)
    assert [again.day_plan(day) for day in days] == [card.day_plan(day) for day in days]
    # 此刻在做什么跟着当天的浮动走：睡下之前是自由时间，睡下之后算睡觉。
    bed = datetime(2026, 12, 14) + timedelta(minutes=beds[0])
    wake = datetime(2026, 12, 14) + timedelta(minutes=wakes[0])
    assert card.slot_at(bed - timedelta(minutes=1)) is None
    assert (
        card.slot_at(bed).activity == card.slot_at(wake - timedelta(minutes=1)).activity == "睡觉"
    )
    assert card.slot_at(wake) is None


def test_her_day_runs_until_five_in_the_morning():
    late = datetime(2026, 12, 15, 4, 59)
    assert life_day(late) == date(2026, 12, 14) and day_key(late) == "2026-12-14"
    assert life_day(datetime(2026, 12, 15, 5, 0)) == date(2026, 12, 15)
    # 过了午夜的钟点接着前一天往上数，写出来还是钟面上的时间。
    assert day_minute(life_day(late), late) == 28 * 60 + 59
    assert clock_text(28 * 60 + 59) == "04:59"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "## 说话〔闲聊〕\n短",
        "## 作息〔作息〕\n- 周八 08:00-09:00 上课",
        "## 手头〔手头〕\n- 只有名字没有进展",
    ],
)
def test_unreadable_card_is_rejected(text):
    with pytest.raises(ValueError):
        PersonaCard.parse(text)
