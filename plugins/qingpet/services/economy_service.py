"""群经济汇总与金币账本一致性展示。"""

from .database import Database


def format_group_stats(db: Database, group_id: int) -> str:
    """用一次聚合查询生成管理员命令使用的群统计文本，并附上金币账本核对结果。"""
    stats, ledger = db.get_group_economy_snapshot(group_id)
    coins_per_pet = round(stats.total_coins / stats.total_pets, 1) if stats.total_pets else 0.0
    lines         = [
        "📊 群宠物统计",
        "",
        f"🐾 宠物总数: {stats.total_pets}",
        f"👥 今日活跃: {stats.active_today}",
        f"💰 金币总量: {stats.total_coins}",
        f"💰 人均金币: {coins_per_pet}",
        f"🎯 经验总量: {stats.total_experience}",
        f"💕 亲密总量: {stats.total_intimacy}",
        f"🌟 平均照顾评分: {round(stats.average_care_score, 1)}%",
    ]
    if ledger.status == "unavailable":
        lines.append("⚠️ 金币账本: 查询失败，请稍后重试")
    elif ledger.consistent:
        label = "已建立基线" if ledger.status == "baseline_created" else "一致"
        lines.append(f"📒 金币账本: {label}")
    else:
        lines.append(f"⚠️ 金币账本: 余额与账本不一致 (差异 {ledger.difference:+d})")
    return "\n".join(lines) + "\n"
