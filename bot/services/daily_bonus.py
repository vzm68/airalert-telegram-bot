"""A small random bonus once per local day, growing with a streak of consecutive days."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import DailyBonusConfig, EconomyConfig
from bot.db.models import Member, Transaction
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
    member: Member

    @property
    def total(self) -> int:
        return self.base + self.streak_bonus


def current_streak(member: Member, today: date) -> int:
    """Streak that is still alive (claimed today or yesterday), else 0."""
    if member.daily_last and member.daily_last >= today - timedelta(days=1):
        return member.daily_streak
    return 0


async def describe(session: AsyncSession, member: Member, today: date) -> str:
    """A line for the profile; empty when there is no streak."""
    streak = current_streak(member, today)
    if not streak:
        return ""
    if member.daily_last < today:
        return f"🔥 Серія: {streak} дн."
    got = await session.scalar(
        select(Transaction.amount)
        .where(
            Transaction.chat_id == member.chat_id,
            Transaction.user_id == member.user_id,
            Transaction.reason == "daily_bonus",
        )
        .order_by(Transaction.id.desc())
        .limit(1)
    )
    return f"🎁 Бонус дня: +{got or 0} · 🔥 серія {streak} дн."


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
    if member.daily_last and member.daily_last >= today:  # later = an old message delivered late
        raise AlreadyClaimed(member.daily_streak)
    streak = member.daily_streak + 1 if member.daily_last == today - timedelta(days=1) else 1
    base = (rng or secrets.SystemRandom()).randint(cfg.min, max(cfg.min, cfg.max))
    result = Claim(base, streak, streak_bonus(streak, cfg), member)
    member.daily_last, member.daily_streak = today, streak
    await change_balance(session, chat_id, user_id, result.total, "daily_bonus", start_balance=eco.start_balance)
    return result
