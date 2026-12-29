"""Crash: a rocket climbs step by step, whoever takes the money before it explodes gets the bet × the multiplier.

The multipliers and the chips are such that every payout is a whole number of kalets. The step where the rocket
explodes is drawn before the start and doesn't depend on the bets. Bets live in the database: after a restart in
the middle of a flight those who have not taken the money get their bets back.
All functions take an open AsyncSession; callers commit.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import CrashConfig, EconomyConfig
from bot.db.models import CrashBet, CrashRound, User
from bot.services import bank
from bot.services.community import EconomyError, as_utc, change_balance, money
from bot.services.games import take_bet

BETTING, FLYING, DONE = "betting", "flying", "done"
STEPS = (10, 12, 14, 16, 18, 20, 24, 30, 40, 50)  # multipliers × 10; the first one is the launch pad
TOP = len(STEPS) - 1
UNIT = 5  # bets are multiples of it, so × 1.2 or × 2.4 is always whole


def label(step: int) -> str:
    return f"x{STEPS[step] / 10:g}"


def payout(amount: int, step: int) -> int:
    return amount * STEPS[step] // 10


def draw(edge: float) -> int:
    """The last step the rocket reaches. It gets to a multiplier m with the chance (1 - edge) / m, so the
    expected loss is the same `edge` wherever a member stops."""
    point = 10 * (1 - edge) / (1 - secrets.SystemRandom().random())
    return max(i for i, m in enumerate(STEPS) if i == 0 or m <= point)


def ceiling(total: int, till: int, cfg: CrashConfig) -> int:
    """The step where everybody is paid: together they can't win more than a share of the bank."""
    limit = till * cfg.bank_share
    return max(i for i in range(1, TOP + 1) if i == 1 or payout(total, i) - total <= limit)


# ------------------------------------------------------------------ rounds


async def active_round(session: AsyncSession, chat_id: int) -> CrashRound | None:
    return await session.scalar(select(CrashRound).where(CrashRound.chat_id == chat_id, CrashRound.phase != DONE))


async def unfinished(session: AsyncSession) -> list[CrashRound]:
    return list((await session.scalars(select(CrashRound).where(CrashRound.phase != DONE))).all())


async def open_round(
    session: AsyncSession, chat_id: int, opener_id: int, now: datetime, cfg: CrashConfig
) -> CrashRound:
    if await bank.balance(session, chat_id) * cfg.bank_share < UNIT:
        raise EconomyError("Банк зараз надто бідний для цієї гри, спробуй іншу")
    closes = now + timedelta(seconds=cfg.betting_seconds)
    rnd = CrashRound(chat_id=chat_id, opener_id=opener_id, phase=BETTING, closes_at=closes)
    session.add(rnd)
    await session.flush()
    return rnd


async def history(session: AsyncSession, chat_id: int, limit: int = 8) -> list[int]:
    """The steps the latest rockets reached, newest first."""
    rows = await session.scalars(
        select(CrashRound.reached)
        .where(CrashRound.chat_id == chat_id, CrashRound.reached.is_not(None), CrashRound.phase == DONE)
        .order_by(CrashRound.id.desc())
        .limit(limit)
    )
    return list(rows.all())


@dataclass(slots=True)
class Player:
    user: User
    amount: int
    step: int | None  # where the money was taken
    won: int = 0  # known after the round


async def players(session: AsyncSession, round_id: int) -> list[Player]:
    rows = await session.execute(
        select(User, CrashBet)
        .join(User, User.id == CrashBet.user_id)
        .where(CrashBet.round_id == round_id)
        .order_by(CrashBet.id)
    )
    return [Player(user, bet.amount, bet.step) for user, bet in rows.all()]


# ------------------------------------------------------------------ bets


async def _bet_of(session: AsyncSession, round_id: int, user_id: int) -> CrashBet | None:
    return await session.scalar(select(CrashBet).where(CrashBet.round_id == round_id, CrashBet.user_id == user_id))


def _check_open(rnd: CrashRound, now: datetime) -> None:
    if rnd.phase != BETTING or as_utc(rnd.closes_at) <= now:
        raise EconomyError("Ставки вже закрито")


async def place_bet(
    session: AsyncSession, rnd: CrashRound, user_id: int, amount: int, now: datetime, cfg: CrashConfig,
    eco: EconomyConfig,
) -> int:  # fmt: skip
    """Add `amount` to the member's bet; returns the whole bet."""
    _check_open(rnd, now)
    if amount < UNIT or amount % UNIT:
        raise EconomyError(f"Ставка має бути кратною {UNIT}")
    bet = await _bet_of(session, rnd.id, user_id)
    mine = (bet.amount if bet else 0) + amount
    if mine > cfg.max_bet:
        raise EconomyError(f"Максимум {money(cfg.max_bet, eco)} за раунд на гравця")
    limit = int(await bank.balance(session, rnd.chat_id) * cfg.bank_share)
    free = limit - sum(p.amount for p in await players(session, rnd.id))
    if amount > free:
        raise EconomyError(f"Банк приймає на раунд не більше {limit}, лишилося місця на {max(free, 0) // UNIT * UNIT}")
    await take_bet(session, rnd.chat_id, user_id, amount, "crash_bet", eco)
    if bet:
        bet.amount = mine
    else:
        session.add(CrashBet(round_id=rnd.id, user_id=user_id, amount=amount))
        rnd.closes_at = max(as_utc(rnd.closes_at), now + timedelta(seconds=cfg.extend_seconds))
    return mine


async def take_back(session: AsyncSession, rnd: CrashRound, user_id: int, now: datetime, eco: EconomyConfig) -> int:
    _check_open(rnd, now)
    bet = await _bet_of(session, rnd.id, user_id)
    if bet is None:
        return 0
    amount = bet.amount
    await session.execute(delete(CrashBet).where(CrashBet.id == bet.id))
    await change_balance(session, rnd.chat_id, user_id, amount, "crash_refund", start_balance=eco.start_balance)
    return amount


async def cash_out(session: AsyncSession, rnd: CrashRound, user_id: int, step: int) -> int:
    """Fix the win; the money comes with the end of the round."""
    bet = await _bet_of(session, rnd.id, user_id)
    if bet is None:
        raise EconomyError("Ти не ставив(ла) в цьому раунді")
    if bet.step is not None:
        raise EconomyError(f"Ти вже забрав(ла) {payout(bet.amount, bet.step)} на {label(bet.step)}")
    bet.step = step
    return payout(bet.amount, step)


# ------------------------------------------------------------------ flight


async def launch(session: AsyncSession, rnd: CrashRound, cfg: CrashConfig) -> tuple[int, int]:
    """(the last step the rocket reaches, the step where everybody is paid)."""
    total = sum(p.amount for p in await players(session, rnd.id))
    rnd.phase, rnd.reached = FLYING, draw(cfg.edge)
    return rnd.reached, ceiling(total, await bank.balance(session, rnd.chat_id), cfg)


async def settle(
    session: AsyncSession, rnd: CrashRound, eco: EconomyConfig, *, top: int | None = None, refund: bool = False
) -> tuple[list[Player], int]:
    """Finish the round and pay. Those still in the rocket lose, unless it is at the `top` (they are paid)
    or the flight was interrupted (`refund`). Returns the table and the change of the bank."""
    table = await players(session, rnd.id)
    rnd.phase = DONE
    if refund or not table:
        rnd.reached = None  # not a real flight, so not in the history
    for p in table:
        if p.step is None and top is not None:
            p.step = top
        p.won = payout(p.amount, p.step) if p.step is not None else p.amount if refund else 0
        if p.won:
            await change_balance(
                session, rnd.chat_id, p.user.id, p.won, "crash_win", start_balance=eco.start_balance
            )  # fmt: skip
    change = await bank.settle_game(session, rnd.chat_id, sum(p.won - p.amount for p in table)) if table else 0
    return table, change
