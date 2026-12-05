"""明确点名时可发送的简短反馈，以及复盘时识别这些反馈所需的原文。"""

GENERATION_BUSY_REPLY = "消息有点多，我缓一下再回"
MISSING_EVIDENCE_REPLY = "这个细节我还不能确认。"
STALLED_REPLIES = ("我这边卡了 消息半天发不出去", "等等 我这边卡住了", "网卡成 PPT 了")
ALL_FALLBACK_TEXTS = frozenset((GENERATION_BUSY_REPLY, MISSING_EVIDENCE_REPLY, *STALLED_REPLIES))
