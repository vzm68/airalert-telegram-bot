"""Giveaways: /random <title> -> members press "join" -> random winner when time is up."""

from __future__ import annotations

import re
import secrets
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.db.models import Giveaway, GiveawayEntry, User

DURATION_RE = re.compile(r"^(\d{1,4})(m|min|хв|h|год|г|d|д)$", re.IGNORECASE)
WINNERS_RE = re.compile(r"^[xх](\d{1,2})$", re.IGNORECASE)
UNITS = {"m": 1, "min": 1, "хв": 1, "h": 60, "год": 60, "г": 60, "d": 1440, "д": 1440}


class GiveawayError(Exception):
    pass


def parse_args(args: str | None, default_minutes: int, max_days: int) -> tuple[int, int, str]:
    """ "2h x3 Розіграш пива" -> (120 minutes, 3 winners, "Розіграш пива"). Options may come in any order first."""
    tokens = (args or "").split()
    minutes, winners = default_minutes, 1
    while tokens:
        if m := DURATION_RE.match(tokens[0]):
            minutes = int(m.group(1)) * UNITS[m.group(2).lower()]
        elif m := WINNERS_RE.match(tokens[0]):
            winners = int(m.group(1))
        else:
            break
        tokens.pop(0)
    title = " ".join(tokens).strip()
    if not title:
        raise GiveawayError("Вкажи, що розігруємо")
    if not 1 <= minutes <= max_days * 1440:
        raise GiveawayError(f"Тривалість від 1 хвилини до {max_days} днів")
    if not 1 <= winners <= 20:
        raise GiveawayError("Переможців від 1 до 20")
    return minutes, winners, title[:256]


async def create(
    session: AsyncSession, chat_id: int, creator_id: int, title: str, minutes: int, winners: int, now: datetime
) -> Giveaway:
    g = Giveaway(
        chat_id=chat_id, creator_id=creator_id, title=title, winners_count=winners,
        ends_at=now + timedelta(minutes=minutes),
    )  # fmt: skip
    session.add(g)
    await session.flush()
    return g


async def toggle_entry(session: AsyncSession, giveaway_id: int, user_id: int) -> bool | None:
    """Join (True) or leave (False). None if the giveaway is over or unknown."""
    g = await session.get(Giveaway, giveaway_id)
    if g is None or g.finished:
        return None
    entry = await session.get(GiveawayEntry, (giveaway_id, user_id))
    if entry is None:
        session.add(GiveawayEntry(giveaway_id=giveaway_id, user_id=user_id))
        joined = True
    else:
        await session.delete(entry)
        joined = False
    await session.flush()
    return joined


async def participants(session: AsyncSession, giveaway_id: int) -> list[User]:
    rows = await session.scalars(
        select(User)
        .join(GiveawayEntry, GiveawayEntry.user_id == User.id)
        .where(GiveawayEntry.giveaway_id == giveaway_id)
        .order_by(GiveawayEntry.joined_at)
    )
    return list(rows.all())


async def count(session: AsyncSession, giveaway_id: int) -> int:
    q = select(func.count()).select_from(GiveawayEntry).where(GiveawayEntry.giveaway_id == giveaway_id)
    return int(await session.scalar(q) or 0)


async def due(session: AsyncSession, now: datetime) -> list[Giveaway]:
    rows = await session.scalars(select(Giveaway).where(Giveaway.finished.is_(False), Giveaway.ends_at <= now))
    return list(rows.all())


async def finish(session: AsyncSession, g: Giveaway, rng=None, excluded: set[int] | None = None) -> list[User]:
    rng = rng or secrets.SystemRandom()
    users = [u for u in await participants(session, g.id) if u.id not in (excluded or set())]
    winners = rng.sample(users, min(g.winners_count, len(users)))
    for w in winners:
        entry = await session.get(GiveawayEntry, (g.id, w.id))
        entry.winner = True
    g.finished = True
    return winners


async def cancel(session: AsyncSession, g: Giveaway) -> None:
    await session.execute(delete(GiveawayEntry).where(GiveawayEntry.giveaway_id == g.id))
    g.finished = True
