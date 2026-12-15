"""宠物互访、礼物、留言、排行榜、小游戏和展示会服务。"""

import hashlib
import random
import secrets
from collections.abc import Callable
from typing import Any

from ..models import Pet
from ..utils import local_time_text
from ..utils.constants import (
    COOLDOWN_TIMES,
    DAILY_LIMITS,
    GIFT_FRIENDSHIP_GAIN,
    MINIGAME_CONFIG,
    VISIT_COIN_REWARD,
    PetPersonality,
)
from ..utils.formatters import format_pet_card, rank_label
from ..utils.validators import validate_sensitive_content
from .database import Database
from .database_types import MinigameAtomicResult, MinigameOutcome

_RPS_CHOICES = {
    "石头"      : "rock",
    "剪刀"      : "scissors",
    "布"       : "paper",
    "rock"    : "rock",
    "scissors": "scissors",
    "paper"   : "paper",
}
_RPS_NAMES = {"rock": "石头", "scissors": "剪刀", "paper": "布"}
_RPS_BEATS = {"rock": "scissors", "scissors": "paper", "paper": "rock"}
# 猜拳和骰子的胜负：1 赢，0 平，-1 输
_DUEL_RESULTS = {1: "你赢了", 0: "平局", -1: "你输了"}


class SocialService:
    """校验社交请求，并把涉及资产的操作交给数据库原子结算。"""

    def __init__(self, db: Database) -> None:
        self.db = db

    @staticmethod
    def _request_reference(kind: str, message_id: str | None, *parts: object) -> str:
        """由消息 ID 和请求参数算出幂等引用串；同一条消息重投会得到同一个引用。"""
        request_token = str(message_id or secrets.token_hex(16))
        material      = "\0".join((request_token, *(str(part) for part in parts)))
        return f"{kind}:v1:{hashlib.sha256(material.encode('utf-8')).hexdigest()}"

    def _settle_minigame(
        self,
        game_type: str,
        user_id: str,
        group_id: int,
        outcome_factory: Callable[[Pet, Pet | None], MinigameOutcome],
        *,
        message_id: str | None,
        opponent_user_id: str | None = None,
        minimum_energy: int          = 0,
    ) -> MinigameAtomicResult:
        """按消息 ID 幂等结算一局小游戏，冷却取自 ``MINIGAME_CONFIG``。"""
        reference_id = self._request_reference(
            "pet-minigame", message_id, game_type, group_id, user_id, opponent_user_id or ""
        )
        return self.db.settle_minigame_atomic(
            user_id,
            group_id,
            game_type,
            reference_id     = reference_id,
            cooldown_seconds = MINIGAME_CONFIG[game_type]["cooldown"],
            outcome_factory  = outcome_factory,
            opponent_user_id = opponent_user_id,
            minimum_energy   = minimum_energy,
        )

    @staticmethod
    def _duel_outcome(game_type: str, sign: int, **detail: Any) -> MinigameOutcome:
        """猜拳和骰子共用的胜负奖励：赢得金币和经验，平局和输局只得对应金币。"""
        config = MINIGAME_CONFIG[game_type]
        coins, exp = {
            1 : (config["win_coins"], config["win_exp"]),
            0 : (config["draw_coins"], 0),
            -1: (config["lose_coins"], 0),
        }[sign]
        return MinigameOutcome(
            requested_coins = coins,
            experience      = exp,
            payload         = {**detail, "result": _DUEL_RESULTS[sign], "offered_coins": coins > 0},
        )

    @staticmethod
    def _game_reply(text: str, result: MinigameAtomicResult) -> str:
        """游戏文案后面附上按实际结算值生成的奖励摘要。"""
        parts: list[str] = []
        if result.payload.get("offered_coins"):
            parts.append(f"获得{result.coin_grant}金币")
        if result.experience_grant > 0:
            parts.append(f"+ {result.experience_grant}经验")
        if result.energy_cost > 0:
            parts.append(f"消耗{result.energy_cost}精力")
        return f"{text} {' '.join(parts)}" if parts else text

    # ──────────────────── 互访 ────────────────────

    def visit_pet(
        self,
        visitor_user_id: str,
        target_user_id: str,
        group_id: int,
        *,
        message_id: str | None = None,
    ) -> tuple[bool, str]:
        reference_id = self._request_reference(
            "pet-visit", message_id, group_id, visitor_user_id, target_user_id
        )
        result = self.db.visit_pet_atomic(
            visitor_user_id,
            target_user_id,
            group_id,
            coin_reward       = VISIT_COIN_REWARD,
            daily_visit_limit = DAILY_LIMITS["visit"],
            cooldown_seconds  = COOLDOWN_TIMES["visit"],
            reference_id      = reference_id,
        )
        if not result.success:
            return False, result.reason

        if result.visitor_grant == result.target_grant:
            reward_text = f"双方各获得{result.visitor_grant}金币"
        else:
            reward_text = (
                f"访客获得{result.visitor_grant}金币，宠物主人获得{result.target_grant}金币"
            )
        return (True, f"访问了{result.pet_name}，宠物亲密度+{result.intimacy_grant}；{reward_text}")

    # ──────────────────── 送礼 ────────────────────

    def gift_item(
        self, from_user_id: str, to_user_id: str, group_id: int, item_id: str, amount: int
    ) -> tuple[bool, str]:
        success, reason = self.db.gift_item_atomic(
            from_user_id,
            to_user_id,
            group_id,
            item_id,
            amount,
            GIFT_FRIENDSHIP_GAIN,
            DAILY_LIMITS["gift"],
            COOLDOWN_TIMES["gift"],
        )

        if success:
            return True, f"礼物发送成功！双方各获得{GIFT_FRIENDSHIP_GAIN}友情点"
        return False, reason

    # ──────────────────── 查看他人宠物卡片 ────────────────────

    def view_pet_card(self, target_user_id: str, group_id: int) -> tuple[bool, str]:
        """读取指定用户的宠物和账户信息，并生成公开卡片。"""
        target_pet = self.db.get_pet(target_user_id, group_id)
        if target_pet is None:
            return False, "该用户没有宠物"

        target_user = self.db.get_user(target_user_id, group_id)
        if target_user is None:
            return False, "用户不存在"

        card = format_pet_card(target_pet, target_user)
        return True, f"📋 {target_user_id} 的宠物卡片\n\n{card}"

    # ──────────────────── 点赞/摸摸 ───────────────────────────────

    def like_pet(self, user_id: str, target_user_id: str, group_id: int) -> tuple[bool, str]:
        """点赞目标宠物，并执行每用户、每目标的每日次数限制。"""
        if user_id == target_user_id:
            return False, "不能给自己点赞"

        target_pet = self.db.get_pet(target_user_id, group_id)
        if not target_pet:
            return False, "对方没有宠物"

        like_limit = DAILY_LIMITS["like_per_target"]
        success    = self.db.like_pet_atomic(user_id, target_user_id, group_id, like_limit)
        if success:
            return True, f"你摸了摸{target_pet.name}，它看起来很开心！👋"
        return False, f"今日对该宠物的点赞次数已达上限({like_limit}次)或操作失败"

    # ──────────────────── 留言板 ──────────────────────────────────

    def leave_message(
        self, from_user_id: str, to_user_id: str, group_id: int, message: str
    ) -> tuple[bool, str]:
        """给另一用户留言，并执行发送者的每日留言次数限制。"""
        if from_user_id == to_user_id:
            return False, "不能给自己留言"

        # 敏感词检查
        group_config = self.db.get_group_config(group_id)
        ok, err = validate_sensitive_content(message, group_config.sensitive_words)
        if not ok:
            return False, err

        if len(message) > 200:
            return False, "留言内容不能超过200字"

        result = self.db.leave_message_atomic(
            from_user_id, to_user_id, group_id, message, DAILY_LIMITS["message"]
        )
        if result.success:
            return True, f"已给{result.pet_name}留言：{message}"
        return False, result.reason

    def get_messages(self, user_id: str, group_id: int) -> tuple[bool, str]:
        """查看我的宠物收到的留言"""
        messages = self.db.get_messages(user_id, group_id)
        if not messages:
            return True, "📝 暂无留言"

        lines = ["📝 留言板", ""]
        for msg in messages:
            created = local_time_text(msg["created_at"])
            lines.append(f"• [{created}] 来自 {msg['from_user_id']}: {msg['message']}")
        return True, "\n".join(lines)

    # ──────────────────── 排行榜 ────────────────────

    def get_ranking(
        self, group_id: int, ranking_type: str, limit: int
    ) -> list[tuple[str, str, float]]:
        if ranking_type == "coins":
            # 排行榜由数据库一次 JOIN 聚合，避免随榜单长度增加查询次数。
            rows = self.db.get_coins_ranking(group_id, limit)
            return [(row["user_id"], row["pet_name"], row["coins"]) for row in rows]
        rows = self.db.get_pet_ranking(group_id, ranking_type, limit)
        return [(row["user_id"], row["pet_name"], round(float(row["score"]), 1)) for row in rows]

    # ──────────────────── 小游戏 ──────────────────────────────────

    def play_rock_paper_scissors(
        self, user_id: str, group_id: int, player_choice: str, *, message_id: str | None = None
    ) -> tuple[bool, str]:
        """与宠物进行猜拳，并原子结算冷却和奖励。"""
        normalized = _RPS_CHOICES.get(player_choice)
        if not normalized:
            return False, "请选择：石头、剪刀 或 布"

        def outcome_factory(_pet: Pet, _opponent: Pet | None) -> MinigameOutcome:
            npc_choice = random.choice(["rock", "scissors", "paper"])
            if normalized == npc_choice:
                sign = 0
            else:
                sign = 1 if _RPS_BEATS[normalized] == npc_choice else -1
            return self._duel_outcome(
                "rock_paper_scissors", sign, player_choice=normalized, npc_choice=npc_choice
            )

        settlement = self._settle_minigame(
            "rock_paper_scissors", user_id, group_id, outcome_factory, message_id=message_id
        )
        if not settlement.success:
            return False, settlement.reason
        payload = settlement.payload
        text    = (
            f"✊✌️✋ 猜拳\n\n"
            f"你出了：{_RPS_NAMES[payload['player_choice']]}\n"
            f"{settlement.pet_name}出了：{_RPS_NAMES[payload['npc_choice']]}\n\n"
            f"{payload['result']}！"
        )
        return True, self._game_reply(text, settlement)

    def _dice_outcome(self, _pet: Pet, _opponent: Pet | None) -> MinigameOutcome:
        """掷骰子：双方各掷一个六面骰，点数大的赢，相同为平局。"""
        player_dice = random.randint(1, 6)
        pet_dice    = random.randint(1, 6)
        sign        = (player_dice > pet_dice) - (player_dice < pet_dice)
        return self._duel_outcome("dice", sign, player_dice=player_dice, pet_dice=pet_dice)

    def play_dice(
        self, user_id: str, group_id: int, *, message_id: str | None = None
    ) -> tuple[bool, str]:
        """与宠物掷骰子，并原子结算冷却和奖励。"""
        settlement = self._settle_minigame(
            "dice", user_id, group_id, self._dice_outcome, message_id=message_id
        )
        if not settlement.success:
            return False, settlement.reason
        payload = settlement.payload
        text    = (
            f"🎲 骰子\n\n"
            f"你掷出了：{payload['player_dice']}\n"
            f"{settlement.pet_name}掷出了：{payload['pet_dice']}\n\n"
            f"{payload['result']}！"
        )
        return True, self._game_reply(text, settlement)

    @staticmethod
    def _race_outcome(pet: Pet, opponent: Pet | None) -> MinigameOutcome:
        """赛跑：速度是 1–100 的随机数加精力的五分之一（自己按扣掉赛跑消耗后的精力），
        活泼的宠物再加 10，速度高的赢，相同为平局。"""
        if opponent is None:
            raise RuntimeError("race opponent disappeared")
        config       = MINIGAME_CONFIG["race"]
        energy_cost  = config["energy_cost"]
        my_speed     = random.randint(1, 100) + (pet.energy - energy_cost) // 5
        target_speed = random.randint(1, 100) + opponent.energy // 5
        if pet.personality == PetPersonality.LIVELY:
            my_speed += 10
        if opponent.personality == PetPersonality.LIVELY:
            target_speed += 10
        if my_speed > target_speed:
            coins       = config["win_coins"]
            exp         = config["win_exp"]
            outcome_key = "win"
        elif my_speed == target_speed:
            coins       = config["second_coins"]
            exp         = config["draw_exp"]
            outcome_key = "draw"
        else:
            coins       = config["lose_coins"]
            exp         = config["lose_exp"]
            outcome_key = "lose"
        return MinigameOutcome(
            requested_coins = coins,
            experience      = exp,
            energy_cost     = energy_cost,
            payload         = {"result": outcome_key, "offered_coins": coins > 0},
        )

    def race_pet(
        self, user_id: str, target_user_id: str, group_id: int, *, message_id: str | None = None
    ) -> tuple[bool, str]:
        """让两只宠物赛跑，并原子结算精力、冷却和奖励。"""
        if user_id == target_user_id:
            return False, "不能跟自己的宠物赛跑"

        settlement = self._settle_minigame(
            "race",
            user_id,
            group_id,
            self._race_outcome,
            message_id       = message_id,
            opponent_user_id = target_user_id,
            minimum_energy   = MINIGAME_CONFIG["race"]["energy_cost"],
        )
        if not settlement.success:
            return False, settlement.reason
        outcome_key = settlement.payload["result"]
        if outcome_key == "win":
            outcome_text = f"🏆 {settlement.pet_name}赢了！"
        elif outcome_key == "draw":
            outcome_text = "🤝 平局！"
        else:
            outcome_text = f"😔 {settlement.opponent_pet_name}赢了！"

        text = f"🏃 宠物赛跑\n\n{settlement.pet_name} 🆚 {settlement.opponent_pet_name}\n\n{outcome_text}"
        return True, self._game_reply(text, settlement)

    # ──────────────────── 展示会结算 ────────────────────

    def settle_pet_show(self, group_id: int, *, force: bool = True) -> str:
        """原子结算一个已截止或被管理员明确结束的展示会。"""
        settlement = self.db.settle_pet_show_atomic(group_id, force=force)
        if settlement is None:
            return ""

        if not settlement.winners:
            return "🏆 展示会已结束（无投票数据）"

        lines = [f"🏆 {settlement.title} 结果", ""]

        for index, winner in enumerate(settlement.winners):
            line = (
                f"{rank_label(index)} {winner.pet_name} ({winner.user_id}) - {winner.vote_count}票"
            )
            if winner.coins_granted > 0:
                line += f" +{winner.coins_granted}金币"
            if index == 0:
                line += " 🏅展示会冠军"
            lines.append(line)

        lines.extend(("", "🎉 展示会已结束，感谢参与！"))
        return "\n".join(lines)
