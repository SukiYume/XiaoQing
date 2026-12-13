"""人设卡各节交给谁，以及作息时段的读法。"""

from datetime import datetime

import pytest

from core.sdk.persona import SCOPE_CHAT, PersonaCard

CARD = """<!-- 说明不交给模型 -->
## 身份
{{name}}是学生
## 说话〔聊天〕
短一点
## 帮忙〔办事〕
说清结果
## 心境〔心境〕
- 有点困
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
        for body in ("小青是学生", "短一点", "说清结果", "有点困", "说明不交给模型")
    }
    assert readers == {
        "小青是学生"  : ["facts", "agent"],
        "短一点"    : ["chat"],
        "说清结果"   : ["agent"],
        "有点困"    : [],
        "说明不交给模型": [],
    }
    assert card.moods == ("有点困",)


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


@pytest.mark.parametrize(
    "text", ["", "## 说话〔闲聊〕\n短", "## 作息〔作息〕\n- 周八 08:00-09:00 上课"]
)
def test_unreadable_card_is_rejected(text):
    with pytest.raises(ValueError):
        PersonaCard.parse(text)
