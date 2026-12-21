"""Kalet games: 🎰 slot machine, dice duels and a daily lottery.

Randomness for slots and duels comes from Telegram's animated dice (sendDice), so nobody,
including the bot owner, can rig the outcome. The lottery uses the OS CSPRNG.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import EconomyConfig, LotteryConfig, SlotConfig
from bot.db.models import LotteryTicket, Member
from bot.services.community import EconomyError, change_balance, ensure_member, money

# ------------------------------------------------------------------ slot

SLOT_SYMBOLS = ["▪️", "🍇", "🍋", "7️⃣"]  # bar, grapes, lemon, seven — Telegram's encoding order
SEVEN = 3


def slot_reels(value: int) -> list[int]:
    """Decode Telegram 🎰 value (1..64) into three reel symbols (0..3)."""
    if not 1 <= value <= 64:
        raise ValueError(f"slot value out of range: {value}")
    v = value - 1
    return [(v >> (2 * i)) & 3 for i in range(3)]


def slot_multiplier(value: int, cfg: SlotConfig) -> tuple[int, str]:
    reels = slot_reels(value)
    distinct = len(set(reels))
    if distinct == 1:
        return (cfg.jackpot, "ДЖЕКПОТ") if reels[0] == SEVEN else (cfg.triple, "три в ряд")
    if distinct == 2:
        return cfg.pair, "пара"
    return 0, "мимо"


def check_bet(bet: int, min_bet: int, max_bet: int, eco: EconomyConfig) -> None:
    if bet < min_bet or bet > max_bet:
        raise EconomyError(f"Ставка від {money(min_bet, eco)} до {money(max_bet, eco)}")


async def take_bet(
    session: AsyncSession, chat_id: int, user_id: int, bet: int, reason: str, eco: EconomyConfig
) -> Member:
    member = await ensure_member(session, chat_id, user_id, eco.start_balance)
    if member.balance < bet:
        raise EconomyError(f"Недостатньо коштів: на рахунку {money(member.balance, eco)}")
    return await change_balance(session, chat_id, user_id, -bet, reason, start_balance=eco.start_balance)


# ------------------------------------------------------------------ duel


def duel_payout(bet: int, fee: float) -> tuple[int, int]:
    """(prize for the winner, burned) from a pot of two bets."""
    pot = bet * 2
    burned = int(pot * fee)
    return pot - burned, burned


# ------------------------------------------------------------------ lottery


async def buy_tickets(
    session: AsyncSession, chat_id: int, user_id: int, day: date, count: int, cfg: LotteryConfig, eco: EconomyConfig
) -> int:
    """Buy tickets for today's draw; returns the member's ticket total for the day."""
    if count <= 0:
        raise EconomyError("Кількість квитків має бути більшою за нуль")
    row = await session.get(LotteryTicket, (chat_id, day, user_id))
    have = row.tickets if row else 0
    if have + count > cfg.max_tickets_per_day:
        raise EconomyError(f"Максимум {cfg.max_tickets_per_day} квитків на день (у тебе вже {have})")
    await take_bet(session, chat_id, user_id, count * cfg.ticket_price, "lottery_ticket", eco)
    if row is None:
        row = LotteryTicket(chat_id=chat_id, day=day, user_id=user_id, tickets=0)
        session.add(row)
    row.tickets += count
    return row.tickets


@dataclass(slots=True)
class LotteryState:
    pot: int
    tickets: int
    players: int
    entries: list[tuple[int, int]]  # (user_id, tickets)


async def lottery_state(session: AsyncSession, chat_id: int, day: date, cfg: LotteryConfig) -> LotteryState:
    rows = (
        await session.scalars(select(LotteryTicket).where(LotteryTicket.chat_id == chat_id, LotteryTicket.day == day))
    ).all()
    entries = [(r.user_id, r.tickets) for r in rows if r.tickets > 0]
    total = sum(t for _, t in entries)
    return LotteryState(pot=total * cfg.ticket_price, tickets=total, players=len(entries), entries=entries)


@dataclass(slots=True)
class LotteryResult:
    winner_id: int
    winner_tickets: int
    prize: int
    burned: int
    state: LotteryState


def pick_weighted(entries: list[tuple[int, int]], rng: secrets.SystemRandom | None = None) -> int:
    rng = rng or secrets.SystemRandom()
    ticket = rng.randrange(sum(t for _, t in entries))
    for user_id, tickets in entries:
        if ticket < tickets:
            return user_id
        ticket -= tickets
    raise AssertionError("unreachable")


async def draw_lottery(
    session: AsyncSession, chat_id: int, day: date, cfg: LotteryConfig, eco: EconomyConfig, rng=None
) -> LotteryResult | None:
    state = await lottery_state(session, chat_id, day, cfg)
    if not state.entries:
        return None
    winner = pick_weighted(state.entries, rng)
    burned = int(state.pot * cfg.fee)
    prize = state.pot - burned
    await change_balance(session, chat_id, winner, prize, "lottery_win", start_balance=eco.start_balance)
    return LotteryResult(winner, dict(state.entries)[winner], prize, burned, state)
