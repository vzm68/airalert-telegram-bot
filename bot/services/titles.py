"""Titles by reputation, and the restriction of members with negative reputation."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import ReputationConfig
from bot.db.models import Member
from bot.services.community import EconomyError


def is_restricted(reputation: int) -> bool:
    return reputation < 0


def title_for(reputation: int, cfg: ReputationConfig) -> str:
    if is_restricted(reputation):
        return cfg.restricted_title
    best = None
    for tier in sorted(cfg.titles, key=lambda t: t.min):
        if reputation >= tier.min:
            best = tier.title
    return best or ""


def loan_limit(reputation: int, cfg: ReputationConfig) -> int:
    """How much the bank lends to a member with this reputation."""
    limit = 0
    for tier in sorted(cfg.titles, key=lambda t: t.min):
        if reputation >= tier.min and tier.loan is not None:
            limit = tier.loan
    return limit


async def reputation_of(session: AsyncSession, chat_id: int, user_id: int) -> int:
    member = await session.get(Member, (chat_id, user_id))
    return member.reputation if member else 0


async def ensure_active(
    session: AsyncSession, chat_id: int, user_id: int, cfg: ReputationConfig, name: str | None = None
) -> None:
    """Raise a user-facing error if the member is restricted. `name` = someone else (e.g. a duel opponent)."""
    rep = await reputation_of(session, chat_id, user_id)
    if not is_restricted(rep):
        return
    if name:
        raise EconomyError(f"{name} має титул «{cfg.restricted_title}» ({rep:+d}) — з ним(нею) не можна")
    raise EconomyError(
        f"🚫 Твій титул «{cfg.restricted_title}» (репутація {rep:+d}). "
        "Участь в активностях закрита, доки репутація не підніметься до 0"
    )


async def restricted_ids(session: AsyncSession, chat_id: int) -> set[int]:
    rows = await session.scalars(select(Member.user_id).where(Member.chat_id == chat_id, Member.reputation < 0))
    return set(rows.all())
