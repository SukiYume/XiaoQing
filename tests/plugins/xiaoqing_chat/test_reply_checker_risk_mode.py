"""回复检查器的历史陈述、群状态与风险模式。"""

import pytest

from tests.helpers.reply_checker_test_support import (
    check_chat_reply,
    checker_verdict,
    semantic_checker_model,
)
from tests.helpers.reply_checker_test_support import stored_message as _msg
from tests.helpers.xiaoqing_chat_test_support import ScriptedChatModel


@pytest.mark.asyncio
async def test_check_reply_uses_general_time_grounding_for_first_person_history():

    result = await check_chat_reply(
        secrets        = {"_ai": None},
        reply          = "我前年在海边住过一阵",
        current_text   = "海边冬天是不是很冷",
        grounding_text = "小青是大学生；没有提供具体个人往事。",
        history=[_msg("user", "海边冬天是不是很冷", name="Alice")],
        chat_history_text  = "Alice: 海边冬天是不是很冷",
        enable_llm_checker = False,
    )

    assert result.suitable is False
    assert result.severity == "hard"
    assert result.need_replan is True

    # 群友的自述不能成为角色自己的经历依据。
    repeated_user_claim = await check_chat_reply(
        secrets      = {"_ai": None},
        reply        = "我前年在海边住过一阵",
        current_text = "我前年在海边住过一阵",
        history=[_msg("user", "我前年在海边住过一阵", name="Alice")],
        chat_history_text  = "Alice: 我前年在海边住过一阵",
        enable_llm_checker = False,
    )
    assert repeated_user_claim.suitable is False
    assert repeated_user_claim.severity == "hard"

    grounded_claim = await check_chat_reply(
        secrets        = {"_ai": None},
        reply          = "我前年在海边住过一阵",
        current_text   = "你熟悉海边的冬天吗",
        grounding_text = "人物资料：小青前年在海边住过一阵。",
        history=[_msg("user", "你熟悉海边的冬天吗", name="Alice")],
        chat_history_text  = "Alice: 你熟悉海边的冬天吗",
        enable_llm_checker = False,
    )
    assert grounded_claim.suitable is True

    negated_evidence = await check_chat_reply(
        secrets        = {"_ai": None},
        reply          = "我前年在海边住过一阵",
        current_text   = "你熟悉海边的冬天吗",
        grounding_text = "人物资料：并非小青前年在海边住过一阵，而是她的朋友。",
        history=[_msg("user", "你熟悉海边的冬天吗", name="Alice")],
        chat_history_text  = "Alice: 你熟悉海边的冬天吗",
        enable_llm_checker = False,
    )
    questioned_evidence = await check_chat_reply(
        secrets        = {"_ai": None},
        reply          = "我前年在海边住过一阵",
        current_text   = "你熟悉海边的冬天吗",
        grounding_text = "人物资料待确认：小青前年在海边住过一阵吗？",
        history=[_msg("user", "你熟悉海边的冬天吗", name="Alice")],
        chat_history_text  = "Alice: 你熟悉海边的冬天吗",
        enable_llm_checker = False,
    )
    assert negated_evidence.failure_code == "persona_grounding"
    assert questioned_evidence.failure_code == "persona_grounding"

    # 当前观点没有过去时间锚点，不能误判成具体往事。
    opinion_not_history = await check_chat_reply(
        secrets      = {"_ai": None},
        reply        = "我看这件事没那么复杂",
        current_text = "你觉得这件事怎么样",
        history=[_msg("user", "你觉得这件事怎么样", name="Alice")],
        chat_history_text  = "Alice: 你觉得这件事怎么样",
        enable_llm_checker = False,
    )
    assert opinion_not_history.suitable is True

    current_state = await check_chat_reply(
        secrets      = {"_ai": None},
        reply        = "我已经不知道怎么接了",
        current_text = "这话题是不是有点绕",
        history=[_msg("user", "这话题是不是有点绕", name="Alice")],
        chat_history_text  = "Alice: 这话题是不是有点绕",
        enable_llm_checker = False,
    )
    assert current_state.suitable is True

    # 闭世界下，否认一段未知经历同样是无依据的人物陈述。
    negated_claim = await check_chat_reply(
        secrets      = {"_ai": None},
        reply        = "我以前没有接触过这个话题",
        current_text = "你以前了解过吗",
        history=[_msg("user", "你以前了解过吗", name="Alice")],
        chat_history_text  = "Alice: 你以前了解过吗",
        enable_llm_checker = False,
    )
    assert negated_claim.suitable is False
    assert negated_claim.failure_code == "persona_grounding"


@pytest.mark.asyncio
async def test_check_reply_uses_general_person_and_time_structure_for_context_history():

    model  = semantic_checker_model([[{"claim": "他之前还一直说不想动", "evidence": ""}], [], []])
    common = {
        "secrets"           : {"_ai": model},
        "enable_llm_checker": True,
    }

    unsupported = await check_chat_reply(
        reply             = "变化挺大，他之前还一直说不想动呢",
        current_text      = "小林说“我准备换个方向”",
        chat_history_text = "Alice: 小林说“我准备换个方向”",
        **common,
    )
    supported = await check_chat_reply(
        reply             = "他之前说过想换个方向，现在算是接上了",
        current_text      = "现在他开始准备了",
        chat_history_text = "Alice: 小林之前说过想换个方向\nAlice: 现在他开始准备了",
        **common,
    )
    general_fact = await check_chat_reply(
        reply             = "这种做法以前很常见",
        current_text      = "这种做法常见吗",
        chat_history_text = "Alice: 这种做法常见吗",
        **common,
    )

    assert unsupported.suitable is False
    assert unsupported.failure_code == "context_grounding"
    assert supported.suitable is True
    assert general_fact.suitable is True

    assert len(model.calls_of("checker")) == 3


@pytest.mark.asyncio
async def test_check_reply_rejects_unsupported_relationships_and_experiences() -> None:

    common = {
        "secrets"           : {"_ai": None},
        "chat_history_text" : "Alice: 随便聊聊",
        "enable_llm_checker": False,
    }

    relationship = await check_chat_reply(
        reply        = "听室友说过这个挺好用",
        current_text = "这个好用吗",
        **common,
    )
    experience = await check_chat_reply(
        reply        = "我用过这个工具，确实挺顺手",
        current_text = "这个工具怎么样",
        **common,
    )
    habitual_backing = await check_chat_reply(
        reply        = "我一般这么处理，先把两边对齐",
        current_text = "这类数据怎么处理",
        **common,
    )
    experiential_backing = await check_chat_reply(
        reply        = "我的经验是先把两边对齐",
        current_text = "这类数据怎么处理",
        **common,
    )
    current_activity = await check_chat_reply(
        reply        = "我正在玩一个剧情游戏",
        current_text = "最近在玩什么",
        **common,
    )
    future_schedule = await check_chat_reply(
        reply        = "先晚点吧，我明晚有安排。",
        current_text = "现在开始还是晚点开始",
        **common,
    )
    inverted_schedule = await check_chat_reply(
        reply        = "下周我得处理一件线下的事。",
        current_text = "下周一起聊吗",
        **common,
    )
    stable_speech_pattern = await check_chat_reply(
        reply        = "我嘴上说随便，其实每次都纠结。",
        current_text = "你们选哪个",
        **common,
    )
    inverted_habit = await check_chat_reply(
        reply        = "平常我算安静派，熟了才热闹。",
        current_text = "你们偏安静还是热闹",
        **common,
    )
    adverbial_current_activity = await check_chat_reply(
        reply        = "我还在处理一件线下的事。",
        current_text = "大家在干嘛",
        **common,
    )
    current_opinion = await check_chat_reply(
        reply        = "我看这个工具的思路挺顺手",
        current_text = "这个工具怎么样",
        **common,
    )
    conditional_opinion = await check_chat_reply(
        reply        = "要是突然放假，我大概会先睡到自然醒。",
        current_text = "假如突然放假一天，大家会干嘛",
        **common,
    )

    assert relationship.failure_code == "persona_grounding"
    assert experience.failure_code == "persona_grounding"
    assert habitual_backing.failure_code == "persona_grounding"
    assert experiential_backing.failure_code == "persona_grounding"
    assert current_activity.failure_code == "persona_grounding"
    assert future_schedule.failure_code == "persona_grounding"
    assert inverted_schedule.failure_code == "persona_grounding"
    assert stable_speech_pattern.failure_code == "persona_grounding"
    assert inverted_habit.failure_code == "persona_grounding"
    assert adverbial_current_activity.failure_code == "persona_grounding"
    assert current_opinion.suitable is True
    assert conditional_opinion.suitable is True


@pytest.mark.asyncio
async def test_check_reply_rejects_unsupported_third_party_and_group_state() -> None:

    model = semantic_checker_model(
        [
            [{"claim": "小何平时挺稳的", "evidence": ""}],
            [{"claim": "他没在群里说", "evidence": ""}],
            [],
            [],
        ]
    )
    common = {
        "secrets"           : {"_ai": model},
        "enable_llm_checker": True,
    }

    habitual = await check_chat_reply(
        reply             = "小何平时挺稳的",
        current_text      = "今天怎么没动静",
        chat_history_text = "Alice: 今天怎么没动静",
        **common,
    )
    absence = await check_chat_reply(
        reply             = "他没在群里说",
        current_text      = "有人提过吗",
        chat_history_text = "Alice: 有人提过吗",
        **common,
    )
    collective = await check_chat_reply(
        reply             = "可能都在忙别的",
        current_text      = "怎么没人接话",
        chat_history_text = "Alice: 怎么没人接话",
        **common,
    )
    grounded = await check_chat_reply(
        reply             = "小何平时挺稳的",
        current_text      = "你们觉得呢",
        chat_history_text = "Alice: 小何平时挺稳的\nBob: 你们觉得呢",
        **common,
    )

    assert habitual.failure_code == "context_grounding"
    assert absence.failure_code == "context_grounding"
    assert collective.suitable is True
    assert grounded.suitable is True

    assert len(model.calls_of("checker")) == 4


@pytest.mark.asyncio
async def test_risk_mode_skips_remote_checker_for_ordinary_knowledge() -> None:

    model = ScriptedChatModel(checker=checker_verdict())

    result = await check_chat_reply(
        secrets            = {"_ai": model},
        reply              = "水开后下锅，轻轻推开，浮起来后再煮一会儿。",
        current_text       = "小青，冻饺子怎么煮？",
        chat_history_text  = "Alice: 小青，冻饺子怎么煮？",
        enable_llm_checker = True,
        llm_checker_mode   = "risk",
    )

    assert result.suitable is True
    assert model.calls == []


@pytest.mark.asyncio
async def test_risk_mode_checks_questions_about_unseen_group_state() -> None:

    model = ScriptedChatModel(checker=checker_verdict())

    result = await check_chat_reply(
        secrets            = {"_ai": model},
        reply              = "光看现在这一下判断不了。",
        current_text       = "小青，他们是不是都在忙别的？",
        chat_history_text  = "Alice: 小青，他们是不是都在忙别的？",
        enable_llm_checker = True,
        llm_checker_mode   = "risk",
    )

    assert result.suitable is True
    assert len(model.calls_of("checker")) == 1


@pytest.mark.asyncio
async def test_risk_mode_does_not_remote_check_open_group_invitation() -> None:

    model = ScriptedChatModel(checker=checker_verdict())

    result = await check_chat_reply(
        secrets                       = {"_ai": model},
        reply                         = "早起更难吧，被窝这关就过不了。",
        current_text                  = "大家觉得早起和熬夜哪个更难？",
        chat_history_text             = "Alice: 大家觉得早起和熬夜哪个更难？",
        enable_llm_checker            = True,
        llm_checker_mode              = "risk",
        check_omitted_persona_episode = True,
    )

    assert result.suitable is True
    assert model.calls == []


@pytest.mark.asyncio
async def test_open_group_invitation_cannot_invent_a_current_group_consensus() -> None:

    model  = semantic_checker_model([[{"claim": "群里所有人都喜欢热闹", "evidence": ""}], []])
    common = {
        "secrets"                      : {"_ai": model},
        "current_text"                 : "各位更喜欢安静还是热闹？",
        "chat_history_text"            : "Alice: 各位更喜欢安静还是热闹？",
        "enable_llm_checker"           : True,
        "check_omitted_persona_episode": True,
    }

    invented_consensus = await check_chat_reply(
        reply="群里所有人都喜欢热闹。",
        **common,
    )
    own_view = await check_chat_reply(
        reply="我偏安静一点，热闹久了脑袋嗡嗡的。",
        **common,
    )

    assert invented_consensus.failure_code == "context_grounding"
    assert own_view.suitable is True

    assert len(model.calls_of("checker")) == 2


@pytest.mark.asyncio
async def test_risk_mode_semantically_checks_first_person_proactive_reply() -> None:

    model = ScriptedChatModel(checker=checker_verdict())

    result = await check_chat_reply(
        secrets                       = {"_ai": model},
        reply                         = "我偏安静一点，热闹久了脑袋嗡嗡的。",
        current_text                  = "各位更喜欢安静还是热闹？",
        chat_history_text             = "Alice: 各位更喜欢安静还是热闹？",
        enable_llm_checker            = True,
        llm_checker_mode              = "risk",
        check_omitted_persona_episode = True,
    )

    assert result.suitable is True
    assert len(model.calls_of("checker")) == 1


@pytest.mark.asyncio
async def test_social_speculation_has_no_local_keyword_veto_when_semantic_checker_is_disabled() -> (
    None
):

    common = {
        "secrets"           : {"_ai": None},
        "chat_history_text" : "Alice: 群里突然没人说话了，他们是不是都在忙别的？",
        "enable_llm_checker": False,
    }

    unsupported = await check_chat_reply(
        reply        = "有可能，估计都在忙别的吧。",
        current_text = "小青，群里突然没人说话了，他们是不是都在忙别的？",
        **common,
    )
    bounded = await check_chat_reply(
        reply        = "光看群里安静这一会儿判断不了，可能性太多了。",
        current_text = "小青，群里突然没人说话了，他们是不是都在忙别的？",
        **common,
    )
    natural_query_variant = await check_chat_reply(
        reply        = "估计都去忙自己的事了吧。",
        current_text = "这个点群里怎么这么安静，大家都忙什么呢？",
        **common,
    )
    named_person_variant = await check_chat_reply(
        reply        = "说不定人家只是去忙别的了。",
        current_text = "小李今天没说话，他是不是遇到什么事了？",
        **common,
    )

    assert unsupported.suitable is True
    assert bounded.suitable is True
    assert natural_query_variant.suitable is True
    assert named_person_variant.suitable is True


@pytest.mark.asyncio
async def test_proactive_reply_rejects_omitted_subject_life_episode() -> None:

    common = {
        "secrets"                      : {"_ai": None},
        "current_text"                 : "大家聊聊近况",
        "chat_history_text"            : "Alice: 大家聊聊近况",
        "enable_llm_checker"           : False,
        "check_omitted_persona_episode": True,
    }

    for invented in (
        "上周去吃饭，嚼了半天才发现拿错了。",
        "今天下午那节课坐得我腰都酸了。",
        "最近在玩一个剧情游戏，还熬夜玩了两天。",
        "今天下午下课去吃饭，发现还剩最后一份，果断拿下。",
        "感觉刚吃完午饭没多久。",
        "刚打开消息就看见这个，我先投反对票。",
        "我选轻一点，晚上再考虑重口味的。",
        "前两天碰到一件怪事，给我整不会了。",
        "我投现在，反正明早不用赶时间。",
    ):
        result = await check_chat_reply(reply=invented, **common)
        assert result.failure_code == "persona_grounding"

    opinion = await check_chat_reply(reply="早起更难吧，被窝这关就过不了。", **common)
    hypothetical = await check_chat_reply(reply="现在最想一键跳过排队。", **common)
    general_fact = await check_chat_reply(reply="今天下午可能会下雨。", **common)
    grounded_opinion = await check_chat_reply(
        reply="今天下午可能会下雨，我看还是带伞更稳。",
        **common,
    )

    assert opinion.suitable is True
    assert hypothetical.suitable is True
    assert general_fact.suitable is True
    assert grounded_opinion.suitable is True


@pytest.mark.asyncio
async def test_risk_mode_enforces_latest_explicit_communication_constraint() -> None:

    model = ScriptedChatModel(
        checker=checker_verdict(
            suitable=False, reason="没有遵守本轮表达约束", instruction_followed=False
        )
    )

    result = await check_chat_reply(
        secrets            = {"_ai": model},
        reply              = "先抱抱你，别太难受了。",
        current_text       = "别安慰我，正常聊就行。",
        chat_history_text  = "Alice: 别安慰我，正常聊就行。",
        enable_llm_checker = True,
        llm_checker_mode   = "risk",
    )

    assert result.suitable is False
    assert result.is_hard is True
    assert result.failure_code == "instruction_following"


@pytest.mark.asyncio
async def test_no_question_request_has_no_local_semantic_veto() -> None:

    result = await check_chat_reply(
        secrets            = {"_ai": None},
        reply              = "终于交掉了，今晚准备怎么奖励自己？",
        current_text       = "报告终于交了，直接接一句，别反问我。",
        chat_history_text  = "Alice: 报告终于交了，直接接一句，别反问我。",
        enable_llm_checker = False,
    )

    assert result.suitable is True
    assert result.is_hard is False
