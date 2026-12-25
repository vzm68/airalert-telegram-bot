"""The bank of a group: everything lost in games, fees and shop spending goes there; it pays game winnings,
loans and interest on deposits. Deposits are in the same till, so the bank may be short of money for a while.

All functions take an open AsyncSession; callers commit.
"""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, timedelta, tzinfo

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import BankConfig, EconomyConfig, ReputationConfig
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
    plural,
)  # fmt: skip
from bot.services.titles import loan_limit, title_for

PERCENT = ("відсоток", "відсотки", "відсотків")


def _share(amount: int, rate: float) -> int:
    """Rounded up; round() first, because 35 * 0.2 is 7.000000000000001."""
    return math.ceil(round(amount * rate, 6))


def debt_for(amount: int, cfg: BankConfig) -> int:
    return amount + _share(amount, cfg.interest)


def principal(loan: Loan | None, cfg: BankConfig) -> int:
    """What is left of the loan itself. It is given back first, the interest last."""
    return max(0, loan.debt - _share(loan.amount, cfg.interest)) if loan else 0


def split_debt(loan: Loan, cfg: BankConfig) -> str:
    """«120 (100 + 20 відсотків)»."""
    interest = loan.debt - principal(loan, cfg)
    if loan.debt == interest:
        return f"{loan.debt} (лише відсотки)"
    return f"{loan.debt} ({loan.debt - interest} + {interest} {plural(interest, PERCENT)})"


def paid_off(loan: Loan, cfg: BankConfig) -> str:
    """What the closed loan has cost."""
    interest = _share(loan.amount, cfg.interest)
    return f"позика {loan.amount} + {interest} {plural(interest, PERCENT)}"


def collect_from(loan_amount: int, debt: int, cfg: BankConfig) -> int:
    """The balance at which the debt is taken automatically: the member keeps at least the reserve."""
    return debt + _share(min(loan_amount, debt), cfg.reserve)


def with_more(loan: Loan | None, amount: int, cfg: BankConfig) -> tuple[int, int]:
    """(amount, debt) after taking `amount` more. The interest is of the whole sum: ten loans of 1 cost as one of 10."""
    taken, debt = (loan.amount, loan.debt) if loan else (0, 0)
    return taken + amount, debt + amount + _share(taken + amount, cfg.interest) - _share(taken, cfg.interest)


def smallest_loan(balance: int, cfg: BankConfig, loan: Loan | None = None) -> int:
    """A smaller sum would be taken back at once, so the member would just lose the interest."""
    amount = 1
    while balance + amount >= collect_from(*with_more(loan, amount, cfg), cfg):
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
    own = await balance(session, chat_id) - sum(x.total for x in await _deposits(session, chat_id))
    missing = await _capital(session, chat_id, day, cfg) - own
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


def loanable(available: int, cfg: BankConfig) -> int:
    """The most this bank lends to one member, so nobody can empty it."""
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
    session: AsyncSession,
    chat_id: int,
    user_id: int,
    amount: int,
    cfg: BankConfig,
    eco: EconomyConfig,
    rep: ReputationConfig,
    tz: tzinfo = UTC,
) -> Loan | None:
    """Raises EconomyError when the member can't take `amount` (more); returns the loan they already have."""
    if amount < 1:
        raise EconomyError("Сума має бути більшою за нуль")
    member = await ensure_member(session, chat_id, user_id, eco.start_balance)
    if loan := await active_loan(session, chat_id, user_id):
        await session.refresh(loan)  # ensure_member has just taken the write lock: nobody else changes it now
        if datetime.now(tz).date() > due_day(loan, cfg, tz):
            raise EconomyError(f"Позику прострочено, добрати не можна. Спершу поверни {money(loan.debt, eco)}: /repay")
    if (savings := await savings_of(session, chat_id, user_id)) and savings.total:
        raise EconomyError(f"У тебе {money(savings.total, eco)} на депозиті. Спершу зніми їх: /withdraw")
    if await waiting(session, chat_id):
        raise EconomyError("Банк у скрутному становищі: спершу виплати вкладникам, позик поки немає")
    used, limit = principal(loan, cfg), loan_limit(member.reputation, rep)
    if amount > (free := max(0, limit - used)):
        title = f"Кредитний ліміт титулу «{title_for(member.reputation, rep)}» — до {limit}"
        if used:
            title += f", уже взято {used}. " + (f"Можна добрати ще {free}" if free else "Поверни частину: /repay")
        raise EconomyError(f"{title}. Вища репутація — більший ліміт: /titles")
    available = await balance(session, chat_id)
    if amount > (most := max(0, loanable(available + used, cfg) - used)):
        raise EconomyError(
            f"У банку {money(available, eco)}, одна людина може взяти до {cfg.max_share:.0%} каси, "
            f"тобто зараз до {most}"
        )
    if (least := smallest_loan(member.balance, cfg, loan)) > free:
        raise EconomyError(f"З балансом {member.balance} позика тобі ще не потрібна: вона одразу повернулася б у банк")
    if least > amount:
        raise EconomyError(
            f"З балансом {member.balance} така позика одразу повернулася б у банк з комісією. "
            f"Тобі є сенс брати від {least}"
        )
    return loan


async def borrow(
    session: AsyncSession,
    chat_id: int,
    user_id: int,
    amount: int,
    cfg: BankConfig,
    eco: EconomyConfig,
    rep: ReputationConfig,
    tz: tzinfo = UTC,
) -> tuple[Loan, Member]:
    """A new loan or an addition to the current one, which keeps its day of return."""
    loan = await check_loan(session, chat_id, user_id, amount, cfg, eco, rep, tz)
    taken = await session.execute(
        update(Bank).where(Bank.chat_id == chat_id, Bank.balance >= amount).values(balance=Bank.balance - amount)
    )
    if not taken.rowcount:
        raise EconomyError("У банку вже немає такої суми")
    total, debt = with_more(loan, amount, cfg)
    if loan is None:
        loan = Loan(chat_id=chat_id, user_id=user_id, amount=total, debt=debt)
        session.add(loan)
    else:
        loan.amount, loan.debt = total, debt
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


async def levy(
    session: AsyncSession, chat_id: int, today: date, cfg: BankConfig, eco: EconomyConfig, tz: tzinfo
) -> list[tuple[int, Loan, Member]]:
    """Take a share of every debtor's balance: (paid, loan, member). A loan taken today is left alone."""
    taken = []
    for loan in await active_loans(session, chat_id):
        member = await ensure_member(session, chat_id, loan.user_id, eco.start_balance)
        await session.refresh(loan)  # ensure_member has just taken the write lock: nobody else changes it now
        if loan.repaid_at is not None or as_utc(loan.taken_at).astimezone(tz).date() >= today:
            continue
        share = cfg.levy_overdue if today > due_day(loan, cfg, tz) else cfg.levy
        if (paid := min(loan.debt, _share(max(member.balance, 0), share))) > 0:
            taken.append((paid, loan, await _take_debt(session, loan, paid, eco)))
    return taken


# ------------------------------------------------------------------ deposits


async def savings_of(session: AsyncSession, chat_id: int, user_id: int) -> Deposit | None:
    return await session.get(Deposit, (chat_id, user_id), populate_existing=True)


async def _deposits(session: AsyncSession, chat_id: int) -> list[Deposit]:
    return list((await session.scalars(select(Deposit).where(Deposit.chat_id == chat_id))).all())


async def all_savings(session: AsyncSession, chat_id: int) -> list[Deposit]:
    rows = await session.scalars(
        select(Deposit)
        .where(Deposit.chat_id == chat_id, Deposit.amount > 0)
        .order_by(Deposit.amount.desc(), Deposit.user_id)
    )
    return list(rows.all())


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
        savings = Deposit(chat_id=chat_id, user_id=user_id, amount=0, bearing=0, accrued=0, earned=0, pending=0)
        session.add(savings)
    if savings.amount + amount > cfg.max_deposit:
        raise EconomyError(f"На депозиті може бути до {money(cfg.max_deposit, eco)}, у тебе вже {savings.amount}")
    if savings.pending:
        raise EconomyError(f"Спершу дочекайся виплати: у черзі твої {money(savings.pending, eco)}")
    savings.amount += amount
    await deposit(session, chat_id, amount)
    member = await change_balance(session, chat_id, user_id, -amount, "deposit_in", start_balance=eco.start_balance)
    return savings, member


async def waiting(session: AsyncSession, chat_id: int) -> list[Deposit]:
    """The queue of members whose savings the bank could not give back at once."""
    rows = await session.scalars(
        select(Deposit)
        .where(Deposit.chat_id == chat_id, Deposit.pending > 0)
        .order_by(Deposit.pending_since, Deposit.user_id)
    )
    return list(rows.all())


async def _pay_pending(session: AsyncSession, savings: Deposit, eco: EconomyConfig) -> tuple[int, Member]:
    """Pay as much of the request as the bank has."""
    paid = await _pay_out(session, savings.chat_id, savings.pending)
    if paid:
        savings.pending -= paid
        await change_balance(
            session, savings.chat_id, savings.user_id, paid, "deposit_out", start_balance=eco.start_balance
        )
    if not savings.pending:
        savings.pending_since = None
    return paid, await ensure_member(session, savings.chat_id, savings.user_id, eco.start_balance)


async def withdraw(
    session: AsyncSession, chat_id: int, user_id: int, amount: int | None, eco: EconomyConfig
) -> tuple[int, int, Deposit, Member]:
    """Ask `amount` (None = everything) back: (asked, paid now, savings, member). The rest waits in the queue."""
    await ensure_member(session, chat_id, user_id, eco.start_balance)
    savings = await savings_of(session, chat_id, user_id)
    if savings is None or not savings.amount:
        if savings and savings.pending:
            raise EconomyError(f"Твої {money(savings.pending, eco)} вже в черзі на виплату")
        raise EconomyError("На депозиті нічого немає")
    amount = savings.amount if amount is None else amount
    if amount < 1:
        raise EconomyError("Сума має бути більшою за нуль")
    if amount > savings.amount:
        raise EconomyError(f"На депозиті лише {money(savings.amount, eco)}")
    first = (await waiting(session, chat_id) or [savings])[0]
    savings.amount -= amount
    savings.bearing = min(savings.bearing, savings.amount)
    savings.pending += amount
    savings.pending_since = savings.pending_since or datetime.now(UTC)
    await session.flush()
    if first is not savings:  # others have been waiting longer
        return amount, 0, savings, await ensure_member(session, chat_id, user_id, eco.start_balance)
    paid, member = await _pay_pending(session, savings, eco)
    return amount, paid, savings, member


async def pay_queue(session: AsyncSession, chat_id: int, eco: EconomyConfig) -> list[Member]:
    """Give the bank's money to those who wait; returns whose request is completely paid now."""
    done = []
    for savings in await waiting(session, chat_id):
        await ensure_member(session, chat_id, savings.user_id, eco.start_balance)  # the write lock
        await session.refresh(savings)
        paid, member = await _pay_pending(session, savings, eco)
        if savings.pending:
            break  # the bank is empty
        if paid:
            done.append(member)
    return done


async def pay_interest(session: AsyncSession, chat_id: int, cfg: BankConfig) -> int:
    """Once a night. Only kalets that have stayed since the previous night earn, so a deposit for five minutes doesn't.

    Interest only grows what the bank owes; the kalets leave the bank when the member takes them.
    """
    rows = await session.scalars(select(Deposit).where(Deposit.chat_id == chat_id))
    total = 0
    for savings in rows.all():
        savings.accrued += _share(savings.bearing * 1000, cfg.deposit_weekly / 7)
        whole, savings.accrued = divmod(savings.accrued, 1000)
        savings.amount += whole
        savings.earned += whole
        savings.bearing = savings.amount
        total += whole
    return total


async def richest(session: AsyncSession, chat_id: int, limit: int) -> list[tuple[Member, int]]:
    """(member, savings): a deposit must not cost a place in the rating."""
    saved = func.coalesce(Deposit.amount + Deposit.pending, 0)
    rows = await session.execute(
        select(Member, saved)
        .outerjoin(Deposit, (Deposit.chat_id == Member.chat_id) & (Deposit.user_id == Member.user_id))
        .where(Member.chat_id == chat_id)
        .order_by((Member.balance + saved).desc(), Member.joined_at)
        .limit(limit)
    )
    return [(m, s) for m, s in rows.all()]
