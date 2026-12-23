"""European roulette (single zero) played by the whole chat: one table, many players, one spin.

Bets are taken from the balance at once and stored in the database, so a restart in the middle
of a round loses nothing: the round is simply spun when the bot is back.
All functions take an open AsyncSession; callers commit.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import EconomyConfig, RouletteConfig
from bot.db.models import RouletteBet, RouletteRound, User
from bot.services import bank
from bot.services.community import EconomyError, as_utc, change_balance, money
from bot.services.games import take_bet

RED = frozenset({1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36})

# code -> (label, winning numbers); straight numbers are added below
SPOTS: dict[str, tuple[str, frozenset[int]]] = {
    "red": ("🔴 Червоне", RED),
    "black": ("⚫️ Чорне", frozenset(range(1, 37)) - RED),
    "even": ("Парне", frozenset(range(2, 37, 2))),
    "odd": ("Непарне", frozenset(range(1, 37, 2))),
    "low": ("1–18", frozenset(range(1, 19))),
    "high": ("19–36", frozenset(range(19, 37))),
    "d1": ("1–12", frozenset(range(1, 13))),
    "d2": ("13–24", frozenset(range(13, 25))),
    "d3": ("25–36", frozenset(range(25, 37))),
    "c1": ("Колонка 1", frozenset(range(1, 37, 3))),
    "c2": ("Колонка 2", frozenset(range(2, 37, 3))),
    "c3": ("Колонка 3", frozenset(range(3, 37, 3))),
}


def number_label(n: int) -> str:
    return f"{'🟢' if n == 0 else '🔴' if n in RED else '⚫️'} {n}"


SPOTS |= {str(n): (number_label(n), frozenset({n})) for n in range(37)}

ALIASES = {
    "червоне": "red", "червоний": "red", "красное": "red", "чорне": "black", "чорний": "black", "черное": "black",
    "парне": "even", "четное": "even", "непарне": "odd", "нечетное": "odd", "зеро": "0", "zero": "0",
    "1-18": "low", "19-36": "high", "1-12": "d1", "13-24": "d2", "25-36": "d3",
    "кол1": "c1", "кол2": "c2", "кол3": "c3", "col1": "c1", "col2": "c2", "col3": "c3",
}  # fmt: skip


def label(spot: str) -> str:
    return SPOTS[spot][0]


def multiplier(spot: str) -> int:
    """Total return per unit including the bet itself: 36 for a number, 3 for a dozen, 2 for red."""
    return 36 // len(SPOTS[spot][1])


def payout(spot: str, amount: int, result: int) -> int:
    return amount * multiplier(spot) if result in SPOTS[spot][1] else 0


def spin() -> int:
    return secrets.randbelow(37)


def parse_bet(args: str | None) -> tuple[list[str], int]:
    """`17 5` -> 5 on 17; `7 17 red 5` -> 5 on each. The last number is always the amount."""
    words = (args or "").lower().replace("–", "-").replace("ё", "е").replace(",", " ").split()
    if len(words) < 2 or not (words[-1].isascii() and words[-1].isdigit()):
        raise EconomyError(
            "Формат: <code>/bet 17 5</code> — 5 на число 17, <code>/bet 7 17 чорне 5</code> — по 5 на кожне"
        )
    spots = []
    for word in words[:-1]:
        spot = ALIASES.get(word, word)
        if spot not in SPOTS:
            raise EconomyError("Не знаю такої ставки. Можна: 0–36, червоне, чорне, парне, непарне, "
                               "1-18, 19-36, 1-12, 13-24, 25-36, кол1, кол2, кол3")  # fmt: skip
        if spot not in spots:
            spots.append(spot)
    return spots, int(words[-1])


# ------------------------------------------------------------------ rounds


async def active_round(session: AsyncSession, chat_id: int) -> RouletteRound | None:
    return await session.scalar(
        select(RouletteRound).where(RouletteRound.chat_id == chat_id, RouletteRound.finished.is_(False))
    )


async def open_round(
    session: AsyncSession, chat_id: int, opener_id: int, now: datetime, cfg: RouletteConfig
) -> RouletteRound:
    rnd = RouletteRound(chat_id=chat_id, opener_id=opener_id, closes_at=now + timedelta(seconds=cfg.betting_seconds))
    session.add(rnd)
    await session.flush()
    return rnd


async def due_rounds(session: AsyncSession, now: datetime) -> list[RouletteRound]:
    rows = await session.scalars(
        select(RouletteRound).where(RouletteRound.finished.is_(False), RouletteRound.closes_at <= now)
    )
    return list(rows.all())


async def history(session: AsyncSession, chat_id: int, limit: int = 8) -> list[int]:
    """Latest results, newest first."""
    rows = await session.scalars(
        select(RouletteRound.result)
        .where(RouletteRound.chat_id == chat_id, RouletteRound.result.is_not(None))
        .order_by(RouletteRound.id.desc())
        .limit(limit)
    )
    return list(rows.all())


@dataclass(slots=True)
class Player:
    user: User
    bets: list[tuple[str, int]] = field(default_factory=list)  # (spot, amount)

    @property
    def staked(self) -> int:
        return sum(a for _, a in self.bets)

    def won(self, result: int) -> int:
        return sum(payout(s, a, result) for s, a in self.bets)


async def players(session: AsyncSession, round_id: int) -> list[Player]:
    """Everyone's bets in the order people joined the table."""
    rows = await session.execute(
        select(User, RouletteBet)
        .join(User, User.id == RouletteBet.user_id)
        .where(RouletteBet.round_id == round_id)
        .order_by(RouletteBet.id)
    )
    found: dict[int, Player] = {}
    for user, bet in rows.all():
        found.setdefault(user.id, Player(user)).bets.append((bet.spot, bet.amount))
    return list(found.values())


# ------------------------------------------------------------------ bets


async def place_bets(
    session: AsyncSession,
    rnd: RouletteRound,
    user_id: int,
    spots: list[str],
    amount: int,
    now: datetime,
    cfg: RouletteConfig,
    eco: EconomyConfig,
) -> int:
    """Put `amount` on every spot; returns the member's total stake in the round."""
    if rnd.finished or as_utc(rnd.closes_at) <= now:
        raise EconomyError("Ставки вже закрито")
    if amount < 1:
        raise EconomyError("Ставка має бути більшою за нуль")
    rows = (
        await session.scalars(select(RouletteBet).where(RouletteBet.round_id == rnd.id, RouletteBet.user_id == user_id))
    ).all()
    mine = {b.spot: b for b in rows}
    total = sum(b.amount for b in rows) + amount * len(spots)
    if total > cfg.max_bet:
        raise EconomyError(f"Максимум {money(cfg.max_bet, eco)} за раунд на гравця")
    for spot in spots:
        on_spot = (mine[spot].amount if spot in mine else 0) + amount
        if spot.isdigit() and on_spot > cfg.max_number_bet:
            raise EconomyError(f"На одне число — максимум {money(cfg.max_number_bet, eco)}")
    await take_bet(session, rnd.chat_id, user_id, amount * len(spots), "roulette_bet", eco)
    for spot in spots:
        if spot in mine:
            mine[spot].amount += amount
        else:
            session.add(RouletteBet(round_id=rnd.id, user_id=user_id, spot=spot, amount=amount))
    if not rows:  # the first bet of this member, so the round can't be prolonged forever
        rnd.closes_at = max(as_utc(rnd.closes_at), now + timedelta(seconds=cfg.extend_seconds))
    return total


async def take_back(session: AsyncSession, rnd: RouletteRound, user_id: int, now: datetime, eco: EconomyConfig) -> int:
    """Return all of the member's bets while the table is still open."""
    if rnd.finished or as_utc(rnd.closes_at) <= now:
        raise EconomyError("Ставки вже закрито")
    where = (RouletteBet.round_id == rnd.id, RouletteBet.user_id == user_id)
    total = sum((await session.scalars(select(RouletteBet.amount).where(*where))).all())
    if total:
        await session.execute(delete(RouletteBet).where(*where))
        await change_balance(session, rnd.chat_id, user_id, total, "roulette_refund", start_balance=eco.start_balance)
    return total


async def settle(session: AsyncSession, rnd: RouletteRound, eco: EconomyConfig) -> tuple[list[Player], int]:
    """Close the round, spin if there are bets, pay the winners; returns the table and the change of the bank."""
    change = 0
    table = await players(session, rnd.id)
    rnd.finished = True
    if table:
        rnd.result = spin()
        change = await bank.settle_game(session, rnd.chat_id, sum(p.won(rnd.result) - p.staked for p in table))
        for p in table:
            if won := p.won(rnd.result):
                await change_balance(
                    session, rnd.chat_id, p.user.id, won, "roulette_win", start_balance=eco.start_balance
                )
    return table, change
