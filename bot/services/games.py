"""Kalet games: 🎰 slot machine, dice duels and a daily lottery.

Slots and duels live in a single edited message, so they can't use Telegram's animated dice
(those are always separate messages). All randomness comes from the OS CSPRNG; the slot keeps
Telegram's 1..64 encoding, so the odds are the same as with the animated 🎰.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import EconomyConfig, LotteryConfig, SlotConfig
from bot.db.models import LotteryTicket, Member
from bot.services import bank
from bot.services.community import EconomyError, change_balance, ensure_member, money

# ------------------------------------------------------------------ slot

SLOT_SYMBOLS = ["🔔", "🍇", "🍋", "7️⃣"]  # Telegram's encoding order (its "bar" is shown as a bell)
SEVEN = 3
JACKPOT = "ДЖЕКПОТ"


BET_LADDER = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000]


def slot_spin() -> int:
    return secrets.randbelow(64) + 1


def slot_line(value: int) -> str:
    return " ".join(SLOT_SYMBOLS[r] for r in slot_reels(value))


def next_bet(bet: int, step: int, cfg: SlotConfig) -> int:
    """The neighbouring bet on the ladder (step is +1 or -1), kept within the limits."""
    if step > 0:
        return min(next((b for b in BET_LADDER if b > bet), cfg.max_bet), cfg.max_bet)
    return max(next((b for b in reversed(BET_LADDER) if b < bet), cfg.min_bet), cfg.min_bet)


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
        return (cfg.jackpot, JACKPOT) if reels[0] == SEVEN else (cfg.triple, "три в ряд")
    if distinct == 2:
        return cfg.pair, "пара"
    return 0, "мимо"


def check_bet(bet: int, min_bet: int, max_bet: int, eco: EconomyConfig) -> None:
    if bet < min_bet or bet > max_bet:
        raise EconomyError(f"Ставка від {money(min_bet, eco)} до {money(max_bet, eco)}")


def outcome(staked: int, won: int) -> str:
    """The net alone looks like a wrong payout: a dozen pays x3, but the member is up by two bets."""
    net = f"{won - staked:+d}" if won != staked else "0"
    return f"ставка {staked} → виплата {won} (<b>{net}</b>)" if won else f"<b>{net}</b>"


async def take_bet(
    session: AsyncSession, chat_id: int, user_id: int, bet: int, reason: str, eco: EconomyConfig
) -> Member:
    member = await ensure_member(session, chat_id, user_id, eco.start_balance)
    if member.balance < bet:
        raise EconomyError(f"Недостатньо коштів: на рахунку {money(member.balance, eco)}")
    return await change_balance(session, chat_id, user_id, -bet, reason, start_balance=eco.start_balance)


# ------------------------------------------------------------------ duel


DUEL_ROUNDS = 3  # draws are re-rolled; that many draws in a row is a tie


def roll_die() -> int:
    return secrets.randbelow(6) + 1


def duel_rolls() -> list[tuple[int, int]]:
    """Rounds of a duel; the last one decides it (or is a draw too)."""
    rounds: list[tuple[int, int]] = []
    while len(rounds) < DUEL_ROUNDS:
        rounds.append((roll_die(), roll_die()))
        if rounds[-1][0] != rounds[-1][1]:
            break
    return rounds


def duel_payout(bet: int, fee: float) -> tuple[int, int]:
    """(prize for the winner, fee for the bank) from a pot of two bets."""
    pot = bet * 2
    taken = int(pot * fee)
    return pot - taken, taken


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
    fee: int  # goes to the bank
    state: LotteryState
    refunded: bool = False  # the only player got everything back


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
    if state.players == 1:  # nobody to play against: no fee either
        only, tickets = state.entries[0]
        await change_balance(session, chat_id, only, state.pot, "lottery_refund", start_balance=eco.start_balance)
        return LotteryResult(only, tickets, state.pot, 0, state, refunded=True)
    winner = pick_weighted(state.entries, rng)
    fee = int(state.pot * cfg.fee)
    prize = state.pot - fee
    await bank.deposit(session, chat_id, fee)
    await change_balance(session, chat_id, winner, prize, "lottery_win", start_balance=eco.start_balance)
    return LotteryResult(winner, dict(state.entries)[winner], prize, fee, state)
