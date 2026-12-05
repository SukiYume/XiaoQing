"""来源连续失败后降低使用频率。"""

from __future__ import annotations

from typing import Any

FAIL_THRESHOLD     = 2
UNRELIABLE_SECONDS = 6 * 3600
UNRELIABLE_FACTOR  = 0.2


def record_source(state: dict[str, Any], source: str, ok: bool, now: float) -> None:
    """同一来源连续失败 ≥2 次：6 小时内权重 ×0.2，之后自动恢复。不重试、不绕过风控。"""

    health = state.setdefault("source_health", {}).setdefault(source, {"fails": 0, "until": 0.0})
    if ok:
        health["fails"] = 0
        return
    if health.get("until", 0.0) and now >= float(health["until"]):
        health["fails"], health["until"] = 0, 0.0  # 上次惩罚已过期，从头数
    health["fails"] = int(health.get("fails", 0)) + 1
    if health["fails"] >= FAIL_THRESHOLD:
        health["until"] = now + UNRELIABLE_SECONDS


def health_factor(state: dict[str, Any], source: str, now: float) -> float:
    health = state.get("source_health", {}).get(source)
    if health and now < float(health.get("until", 0.0)):
        return UNRELIABLE_FACTOR
    return 1.0
