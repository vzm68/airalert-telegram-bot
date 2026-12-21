"""/daily: a small random bonus once per local day, growing with a streak of consecutive days."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import DailyBonusConfig, EconomyConfig
from bot.db.models import Member
from bot.services.community import EconomyError, change_balance, ensure_member


class AlreadyClaimed(EconomyError):
    def __init__(self, streak: int):
        super().__init__("already claimed")
        self.streak = streak


@dataclass(slots=True)
class Claim:
    base: int
    streak: int
    streak_bonus: int
    milestone: int
    member: Member

    @property
    def total(self) -> int:
        return self.base + self.streak_bonus + self.milestone


def current_streak(member: Member, today: date) -> int:
    """Streak that is still alive (claimed today or yesterday), else 0."""
    if member.daily_last and member.daily_last >= today - timedelta(days=1):
        return member.daily_streak
    return 0


def streak_bonus(streak: int, cfg: DailyBonusConfig) -> int:
    return min(max(streak - 1, 0) * cfg.streak_step, cfg.streak_cap)


async def claim(
    session: AsyncSession,
    chat_id: int,
    user_id: int,
    today: date,
    cfg: DailyBonusConfig,
    eco: EconomyConfig,
    rng: secrets.SystemRandom | None = None,
) -> Claim:
    member = await ensure_member(session, chat_id, user_id, eco.start_balance)
    if member.daily_last == today:
        raise AlreadyClaimed(member.daily_streak)
    streak = member.daily_streak + 1 if member.daily_last == today - timedelta(days=1) else 1
    base = (rng or secrets.SystemRandom()).randint(cfg.min, max(cfg.min, cfg.max))
    result = Claim(base, streak, streak_bonus(streak, cfg), cfg.milestones.get(streak, 0), member)
    member.daily_last, member.daily_streak = today, streak
    await change_balance(session, chat_id, user_id, result.total, "daily_bonus", start_balance=eco.start_balance)
    return result
