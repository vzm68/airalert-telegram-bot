"""The bank of a group: everything lost in games, fees and shop spending goes there; it pays game winnings,
loans and interest on deposits.

All functions take an open AsyncSession; callers commit.
"""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, timedelta, tzinfo

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import BankConfig, EconomyConfig
from bot.db.models import Bank, Deposit, Loan, Member
from bot.db.state import get_state, set_state
from bot.services.community import (
    EconomyError,
    RatingChange,
    _insert,
    as_utc,
    change_balance,
    chat_stats,
    ensure_member,
    money,
)  # fmt: skip


def _share(amount: int, rate: float) -> int:
    """Rounded up; round() first, because 35 * 0.2 is 7.000000000000001."""
    return math.ceil(round(amount * rate, 6))


def debt_for(amount: int, cfg: BankConfig) -> int:
    return amount + _share(amount, cfg.interest)


def collect_from(loan_amount: int, debt: int, cfg: BankConfig) -> int:
    """The balance at which the debt is taken automatically: the member keeps at least the reserve."""
    return debt + _share(loan_amount, cfg.reserve)


def smallest_loan(balance: int, cfg: BankConfig) -> int:
    """A smaller loan would be taken back at once, so the member would just lose the interest."""
    amount = 1
    while balance + amount >= collect_from(amount, debt_for(amount, cfg), cfg):
        amount += 1
    return amount


async def balance(session: AsyncSession, chat_id: int) -> int:
    return await session.scalar(select(Bank.balance).where(Bank.chat_id == chat_id)) or 0


async def deposit(session: AsyncSession, chat_id: int, amount: int) -> None:
    if amount <= 0:
        return
    stmt = _insert(session, Bank).values(chat_id=chat_id, balance=amount)
    await session.execute(
        stmt.on_conflict_do_update(index_elements=[Bank.chat_id], set_={"balance": Bank.balance + amount})
    )


async def _pay_out(session: AsyncSession, chat_id: int, amount: int) -> int:
    """Take up to `amount` out of the bank; returns how much there was."""
    # a no-op write takes the lock, so the balance can't change between reading and paying
    await session.execute(update(Bank).where(Bank.chat_id == chat_id).values(balance=Bank.balance))
    paid = min(amount, await balance(session, chat_id))
    if paid > 0:
        await session.execute(update(Bank).where(Bank.chat_id == chat_id).values(balance=Bank.balance - paid))
    return max(paid, 0)


# ------------------------------------------------------------------ games


async def settle_game(session: AsyncSession, chat_id: int, players_net: int) -> int:
    """The bank plays against the members: gets what they lost together or pays what they won.

    Returns the change of the bank. An empty bank never spoils a win: the game itself adds the rest.
    """
    if players_net > 0:
        return -await _pay_out(session, chat_id, players_net)
    await deposit(session, chat_id, -players_net)
    return -players_net


def game_line(players_net: int, change: int) -> str:
    """How the round has changed the bank, for the result message."""
    if change > 0:
        return f"🏦 У банк: {change}"
    parts = [f"🏦 З банку: {-change}"] if change else []
    if missing := players_net + change:
        parts.append(
            f"у касі бракувало, ще {missing} додала гра" if change else f"🏦 Каса порожня, {missing} додала гра"
        )
    return ", ".join(parts)


# ------------------------------------------------------------------ growing with the group


async def _capital(session: AsyncSession, chat_id: int, day: date, cfg: BankConfig) -> int:
    active = (await chat_stats(session, chat_id, day)).active_week
    return max(cfg.min_capital, cfg.capital_per_member * active)


async def open_bank(session: AsyncSession, chat_id: int, today: date, cfg: BankConfig) -> None:
    """The starting capital, given once."""
    key = f"bank_open:{chat_id}"
    if await get_state(session, key) is None:
        capital = await _capital(session, chat_id, today, cfg)
        await deposit(session, chat_id, capital)
        await set_state(session, key, {"capital": capital})


async def support(session: AsyncSession, chat_id: int, day: date, cfg: BankConfig) -> None:
    """A poor bank gets a little for everyone who wrote on `day`, up to the capital a group of this size needs."""
    missing = await _capital(session, chat_id, day, cfg) - await balance(session, chat_id)
    wrote = (await chat_stats(session, chat_id, day)).active_today
    await deposit(session, chat_id, min(missing, wrote * cfg.daily_support))


# ------------------------------------------------------------------ loans


async def active_loan(session: AsyncSession, chat_id: int, user_id: int) -> Loan | None:
    return await session.scalar(
        select(Loan).where(Loan.chat_id == chat_id, Loan.user_id == user_id, Loan.repaid_at.is_(None))
    )


async def active_loans(session: AsyncSession, chat_id: int) -> list[Loan]:
    rows = await session.scalars(
        select(Loan).where(Loan.chat_id == chat_id, Loan.repaid_at.is_(None)).order_by(Loan.debt.desc(), Loan.id)
    )
    return list(rows.all())


def limit_for(reputation: int, cfg: BankConfig) -> int:
    return max((limit for least, limit in cfg.limits.items() if reputation >= least), default=0)


def loanable(available: int, cfg: BankConfig) -> int:
    """The largest loan this bank gives: one member can't empty it."""
    return int(available * cfg.max_share)


def due_day(loan: Loan, cfg: BankConfig, tz: tzinfo) -> date:
    """The last day to give the loan back without a penalty."""
    return as_utc(loan.taken_at).astimezone(tz).date() + timedelta(days=cfg.loan_days)


async def punish_overdue(
    session: AsyncSession, chat_id: int, day: date, cfg: BankConfig, eco: EconomyConfig, tz: tzinfo
) -> list[RatingChange]:
    """Overdue debts cost reputation, but not below 0: a restricted member could not earn the debt back."""
    changes = []
    for loan in await active_loans(session, chat_id):
        if day <= due_day(loan, cfg, tz):
            continue
        member = await ensure_member(session, chat_id, loan.user_id, eco.start_balance)
        if (penalty := min(cfg.overdue_penalty, member.reputation)) > 0:
            member.reputation -= penalty
            changes.append(RatingChange(member.user, -penalty, member.reputation))
    return changes


async def ensure_no_debt(session: AsyncSession, chat_id: int, user_id: int, eco: EconomyConfig) -> None:
    """Otherwise borrowed kalets could be handed to a friend and never returned."""
    if loan := await active_loan(session, chat_id, user_id):
        raise EconomyError(f"Спершу поверни борг банку ({money(loan.debt, eco)}): /repay")


async def check_loan(
    session: AsyncSession, chat_id: int, user_id: int, amount: int, cfg: BankConfig, eco: EconomyConfig
) -> None:
    """Raises EconomyError when this loan can't be given."""
    if amount < 1:
        raise EconomyError("Сума має бути більшою за нуль")
    member = await ensure_member(session, chat_id, user_id, eco.start_balance)
    if loan := await active_loan(session, chat_id, user_id):
        raise EconomyError(f"Ти вже винен(на) банку {money(loan.debt, eco)}. Спершу поверни борг: /repay")
    if (savings := await savings_of(session, chat_id, user_id)) and savings.amount:
        raise EconomyError(f"У тебе {money(savings.amount, eco)} на депозиті. Спершу зніми їх: /withdraw")
    limit = limit_for(member.reputation, cfg)
    if amount > limit:
        raise EconomyError(
            f"З репутацією {member.reputation} можна позичити до {limit}. Вища репутація — більший ліміт"
        )
    available = await balance(session, chat_id)
    if amount > (most := loanable(available, cfg)):
        raise EconomyError(
            f"У банку {money(available, eco)}, одна позика — до {cfg.max_share:.0%} каси, тобто до {most}"
        )
    if (least := smallest_loan(member.balance, cfg)) > limit:
        raise EconomyError(f"З балансом {member.balance} позика тобі ще не потрібна: вона одразу повернулася б у банк")
    if least > amount:
        raise EconomyError(
            f"З балансом {member.balance} така позика одразу повернулася б у банк з комісією. "
            f"Тобі є сенс брати від {least}"
        )


async def borrow(
    session: AsyncSession, chat_id: int, user_id: int, amount: int, cfg: BankConfig, eco: EconomyConfig
) -> tuple[Loan, Member]:
    await check_loan(session, chat_id, user_id, amount, cfg, eco)
    taken = await session.execute(
        update(Bank).where(Bank.chat_id == chat_id, Bank.balance >= amount).values(balance=Bank.balance - amount)
    )
    if not taken.rowcount:
        raise EconomyError("У банку вже немає такої суми")
    loan = Loan(chat_id=chat_id, user_id=user_id, amount=amount, debt=debt_for(amount, cfg))
    session.add(loan)
    member = await change_balance(session, chat_id, user_id, amount, "loan", start_balance=eco.start_balance)
    return loan, member


async def _take_debt(session: AsyncSession, loan: Loan, amount: int, eco: EconomyConfig) -> Member:
    """`loan.debt` is what is still left; the loan is over when nothing is."""
    member = await change_balance(
        session, loan.chat_id, loan.user_id, -amount, "loan_repay", start_balance=eco.start_balance
    )
    await deposit(session, loan.chat_id, amount)
    loan.debt -= amount
    if not loan.debt:
        loan.repaid_at = datetime.now(UTC)
    return member


async def repay(
    session: AsyncSession, chat_id: int, user_id: int, amount: int | None, eco: EconomyConfig
) -> tuple[int, Loan, Member]:
    """Give back `amount` (None = the whole debt) without waiting for the reserve; returns what was paid."""
    member = await ensure_member(session, chat_id, user_id, eco.start_balance)
    loan = await active_loan(session, chat_id, user_id)
    if loan is None:
        raise EconomyError("Ти нічого не винен(на) банку")
    if amount is not None and amount < 1:
        raise EconomyError("Сума має бути більшою за нуль")
    paid = loan.debt if amount is None else min(amount, loan.debt)
    if member.balance < paid:
        hint = f". Можна частинами: <code>/repay {member.balance}</code>" if member.balance > 0 else ""
        raise EconomyError(f"Борг {money(loan.debt, eco)}, а в тебе {money(member.balance, eco)}{hint}")
    return paid, loan, await _take_debt(session, loan, paid, eco)


async def collect(
    session: AsyncSession, chat_id: int, cfg: BankConfig, eco: EconomyConfig
) -> list[tuple[int, Loan, Member]]:
    """Take the debts of everybody who can afford it and still keeps the reserve: (paid, loan, member)."""
    collected = []
    for loan in await active_loans(session, chat_id):
        member = await ensure_member(session, chat_id, loan.user_id, eco.start_balance)
        await session.refresh(loan)  # ensure_member has just taken the write lock: nobody else changes it now
        if loan.repaid_at is None and member.balance >= collect_from(loan.amount, loan.debt, cfg):
            paid = loan.debt
            collected.append((paid, loan, await _take_debt(session, loan, paid, eco)))
    return collected


# ------------------------------------------------------------------ deposits


async def savings_of(session: AsyncSession, chat_id: int, user_id: int) -> Deposit | None:
    return await session.get(Deposit, (chat_id, user_id), populate_existing=True)


async def total_savings(session: AsyncSession, chat_id: int) -> int:
    return await session.scalar(select(func.sum(Deposit.amount)).where(Deposit.chat_id == chat_id)) or 0


async def save(
    session: AsyncSession, chat_id: int, user_id: int, amount: int, cfg: BankConfig, eco: EconomyConfig
) -> tuple[Deposit, Member]:
    """Move kalets from the balance to the deposit."""
    if amount < 1:
        raise EconomyError("Сума має бути більшою за нуль")
    member = await ensure_member(session, chat_id, user_id, eco.start_balance)
    await ensure_no_debt(session, chat_id, user_id, eco)  # otherwise the debt could hide here
    if member.balance < amount:
        raise EconomyError(f"Недостатньо коштів: на рахунку {money(member.balance, eco)}")
    savings = await savings_of(session, chat_id, user_id)
    if savings is None:
        savings = Deposit(chat_id=chat_id, user_id=user_id, amount=0, bearing=0, accrued=0, earned=0)
        session.add(savings)
    if savings.amount + amount > cfg.max_deposit:
        raise EconomyError(f"На депозиті може бути до {money(cfg.max_deposit, eco)}, у тебе вже {savings.amount}")
    savings.amount += amount
    member = await change_balance(session, chat_id, user_id, -amount, "deposit_in", start_balance=eco.start_balance)
    return savings, member


async def withdraw(
    session: AsyncSession, chat_id: int, user_id: int, amount: int | None, eco: EconomyConfig
) -> tuple[int, Deposit, Member]:
    """Take `amount` (None = everything) back; returns what was taken."""
    await ensure_member(session, chat_id, user_id, eco.start_balance)
    savings = await savings_of(session, chat_id, user_id)
    if savings is None or not savings.amount:
        raise EconomyError("На депозиті нічого немає")
    amount = savings.amount if amount is None else amount
    if amount < 1:
        raise EconomyError("Сума має бути більшою за нуль")
    if amount > savings.amount:
        raise EconomyError(f"На депозиті лише {money(savings.amount, eco)}")
    savings.amount -= amount
    savings.bearing = min(savings.bearing, savings.amount)
    member = await change_balance(session, chat_id, user_id, amount, "deposit_out", start_balance=eco.start_balance)
    return amount, savings, member


async def pay_interest(session: AsyncSession, chat_id: int, cfg: BankConfig) -> int:
    """Once a night. Only kalets that have stayed since the previous night earn, so a deposit for five minutes doesn't.

    Whole kalets are added to the deposit; what the bank can't pay now is paid on a better night.
    """
    rows = await session.scalars(select(Deposit).where(Deposit.chat_id == chat_id).order_by(Deposit.amount))
    paid_total = 0
    for savings in rows.all():
        savings.accrued += _share(savings.bearing * 1000, cfg.deposit_weekly / 7)
        if savings.accrued >= 1000:
            paid = await _pay_out(session, chat_id, savings.accrued // 1000)
            savings.accrued -= paid * 1000
            savings.amount += paid
            savings.earned += paid
            paid_total += paid
        savings.bearing = savings.amount
    return paid_total


async def richest(session: AsyncSession, chat_id: int, limit: int) -> list[tuple[Member, int]]:
    """(member, savings): a deposit must not cost a place in the rating."""
    saved = func.coalesce(Deposit.amount, 0)
    rows = await session.execute(
        select(Member, saved)
        .outerjoin(Deposit, (Deposit.chat_id == Member.chat_id) & (Deposit.user_id == Member.user_id))
        .where(Member.chat_id == chat_id)
        .order_by((Member.balance + saved).desc(), Member.joined_at)
        .limit(limit)
    )
    return [(m, s) for m, s in rows.all()]
