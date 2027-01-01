"""«Біржа»: will the price of a coin be higher or lower in an hour, a day or a week?

A right guess brings the stake × `payout`, a wrong one goes to the bank. The stake is held until the end; then the
price of that very moment decides, so a restart or a late check changes nothing.
All functions take an open AsyncSession; callers commit.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import EconomyConfig, MarketConfig
from bot.db.models import Deposit, MarketBet, User
from bot.services import bank
from bot.services.community import EconomyError, change_balance, money
from bot.services.games import take_bet

UNIT = 10  # every stake is a multiple of it
# key -> (length, «ставка на ...», «за ...»)
TERMS = {
    "1h": (timedelta(hours=1), "1 година", "за годину"),
    "1d": (timedelta(days=1), "1 доба", "за добу"),
    "1w": (timedelta(days=7), "1 тиждень", "за тиждень"),
}


def prize(stake: int, cfg: MarketConfig) -> int:
    return int(round(stake * cfg.payout, 6))  # 10 × 1.9 must not become 18.999


async def room(session: AsyncSession, chat_id: int, cfg: MarketConfig) -> int:
    """How much more the chat may stake: all open bets together can't win more than a share of the bank's own money."""
    saved = await session.scalar(select(func.sum(Deposit.amount)).where(Deposit.chat_id == chat_id)) or 0
    own = await bank.balance(session, chat_id) - saved
    promised = (
        await session.scalar(
            select(func.sum(MarketBet.prize - MarketBet.stake)).where(
                MarketBet.chat_id == chat_id, MarketBet.done.is_(False)
            )
        )
        or 0
    )
    free = own * cfg.bank_share - promised
    return max(0, int(free / (prize(UNIT, cfg) - UNIT))) * UNIT


async def place(
    session: AsyncSession, chat_id: int, user_id: int, symbol: str, up: bool, term: str, stake: int, price: float,
    now: datetime, cfg: MarketConfig, eco: EconomyConfig,
) -> MarketBet:  # fmt: skip
    if symbol not in cfg.symbols or term not in TERMS:
        raise EconomyError("Такої ставки вже немає, відкрий біржу ще раз")
    if stake < UNIT or stake % UNIT:
        raise EconomyError(f"Ставка має бути кратною {UNIT}")
    await take_bet(session, chat_id, user_id, stake, "market_bet", eco)  # takes the write lock too
    if stake > (free := await room(session, chat_id, cfg)):
        raise EconomyError(
            f"Банк може прийняти ще щонайбільше {money(free, eco)}"
            if free
            else "Банк зараз не може прийняти більше ставок, зачекай, доки завершаться відкриті"
        )
    bet = MarketBet(
        chat_id=chat_id, user_id=user_id, symbol=symbol, up=up, term=term, stake=stake, prize=prize(stake, cfg),
        opened_price=price, opened_at=now, expires_at=now + TERMS[term][0], done=False,
    )  # fmt: skip
    session.add(bet)
    await session.flush()
    return bet


async def open_bets(session: AsyncSession, chat_id: int) -> list[tuple[MarketBet, User]]:
    rows = await session.execute(
        select(MarketBet, User)
        .join(User, User.id == MarketBet.user_id)
        .where(MarketBet.chat_id == chat_id, MarketBet.done.is_(False))
        .order_by(MarketBet.expires_at, MarketBet.id)
    )
    return [(b, u) for b, u in rows.all()]


async def due(session: AsyncSession, now: datetime) -> list[MarketBet]:
    rows = await session.scalars(
        select(MarketBet)
        .where(MarketBet.done.is_(False), MarketBet.expires_at <= now.astimezone(UTC))
        .order_by(MarketBet.id)
    )
    return list(rows.all())


@dataclass(slots=True)
class Settled:
    bet: MarketBet
    user: User


async def settle(
    session: AsyncSession, chat_id: int, prices: dict[int, float | None], eco: EconomyConfig
) -> tuple[list[Settled], int]:
    """Finish the bets (id -> the final price; None = it is unknown, so the stake goes back).
    Returns them and the change of the bank."""
    table, net = [], 0
    for bet_id, price in prices.items():
        bet = await session.get(MarketBet, bet_id)
        if bet is None or bet.done:
            continue
        bet.done, bet.closed_price = True, price
        if price is None or price == bet.opened_price:
            bet.won = bet.stake
        else:
            bet.won = bet.prize if (price > bet.opened_price) == bet.up else 0
        if bet.won:
            reason = "market_refund" if bet.won == bet.stake else "market_win"
            await change_balance(session, chat_id, bet.user_id, bet.won, reason, start_balance=eco.start_balance)
        net += bet.won - bet.stake
        table.append(Settled(bet, await session.get(User, bet.user_id)))
    return table, await bank.settle_game(session, chat_id, net) if table else 0
