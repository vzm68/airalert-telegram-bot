"""Loans between members: no interest and no due day, given back with /pay.

A row is a request until `taken_at` is set, then a debt until `repaid_at` is. Callers commit.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import EconomyConfig, ReputationConfig
from bot.db.models import Member, MemberLoan, User
from bot.services import bank
from bot.services.community import EconomyError, as_utc, ensure_member, money, transfer
from bot.services.titles import ensure_active

REQUEST_LIFE = timedelta(hours=24)


async def debts(
    session: AsyncSession, chat_id: int, *, borrower: int | None = None, lender: int | None = None
) -> list[MemberLoan]:
    """Debts that are not given back yet, the oldest first."""
    query = select(MemberLoan).where(
        MemberLoan.chat_id == chat_id, MemberLoan.taken_at.is_not(None), MemberLoan.repaid_at.is_(None)
    )
    if borrower is not None:
        query = query.where(MemberLoan.borrower_id == borrower)
    if lender is not None:
        query = query.where(MemberLoan.lender_id == lender)
    return list((await session.scalars(query.order_by(MemberLoan.taken_at, MemberLoan.id))).all())


async def owed(session: AsyncSession, chat_id: int, borrower: int, lender: int) -> int:
    return sum(x.debt for x in await debts(session, chat_id, borrower=borrower, lender=lender))


async def total_debts(session: AsyncSession, chat_id: int) -> dict[int, int]:
    """borrower -> what they owe to all members together."""
    totals: dict[int, int] = defaultdict(int)
    for x in await debts(session, chat_id):
        totals[x.borrower_id] += x.debt
    return dict(totals)


async def by_person(session: AsyncSession, chat_id: int, user_id: int) -> tuple[list, list]:
    """([(user, sum) this member owes to], [(user, sum) who owe this member])."""

    async def named(loans: list[MemberLoan], side: str) -> list[tuple[User, int]]:
        sums: dict[int, int] = defaultdict(int)
        for x in loans:
            sums[getattr(x, side)] += x.debt
        return [(await session.get(User, uid), n) for uid, n in sorted(sums.items(), key=lambda p: -p[1])]

    return (
        await named(await debts(session, chat_id, borrower=user_id), "lender_id"),
        await named(await debts(session, chat_id, lender=user_id), "borrower_id"),
    )


async def _check(
    session: AsyncSession, chat_id: int, borrower: int, lender: int, amount: int, eco: EconomyConfig
) -> Member:
    """The rules that must hold both when asking and when agreeing; returns the lender."""
    member = await ensure_member(session, chat_id, lender, eco.start_balance)
    if back := await owed(session, chat_id, lender, borrower):
        raise EconomyError(
            f"{member.user.display_name} і так винен(на) тобі {money(back, eco)}: хай поверне через /pay"
        )
    if await bank.active_loan(session, chat_id, lender):  # the bank's kalets must not leave through a friend
        raise EconomyError(f"{member.user.display_name} має борг банку, тож не може позичати іншим")
    if member.balance < amount:
        raise EconomyError(f"{member.user.display_name} має лише {money(member.balance, eco)}")
    return member


async def ask(
    session: AsyncSession,
    chat_id: int,
    borrower: int,
    lender: int,
    amount: int,
    eco: EconomyConfig,
    rep: ReputationConfig,
) -> MemberLoan:
    if amount < 1:
        raise EconomyError("Сума має бути більшою за нуль")
    if borrower == lender:
        raise EconomyError("Позичити в себе не вийде: ти собі й так довіряєш 🙃")
    await ensure_active(session, chat_id, borrower, rep)
    member = await _check(session, chat_id, borrower, lender, amount, eco)
    await ensure_active(session, chat_id, lender, rep, member.user.display_name)
    # a new request replaces the previous one to the same member
    await session.execute(
        delete(MemberLoan).where(
            MemberLoan.chat_id == chat_id,
            MemberLoan.borrower_id == borrower,
            MemberLoan.lender_id == lender,
            MemberLoan.taken_at.is_(None),
        )
    )
    loan = MemberLoan(chat_id=chat_id, borrower_id=borrower, lender_id=lender, amount=amount, debt=amount)
    session.add(loan)
    await session.flush()
    return loan


async def pending(session: AsyncSession, chat_id: int, loan_id: int) -> MemberLoan:
    loan = await session.get(MemberLoan, loan_id, populate_existing=True)
    if (
        loan is None
        or loan.chat_id != chat_id
        or loan.taken_at is not None
        or datetime.now(UTC) - as_utc(loan.created_at) > REQUEST_LIFE
    ):
        raise EconomyError("Цей запит уже неактуальний")
    return loan


async def agree(
    session: AsyncSession, loan: MemberLoan, eco: EconomyConfig, rep: ReputationConfig
) -> tuple[Member, Member]:
    """The lender said yes: (lender, borrower)."""
    chat_id, loan_id = loan.chat_id, loan.id
    await ensure_member(session, chat_id, loan.lender_id, eco.start_balance)  # the write lock: a double tap waits here
    loan = await pending(session, chat_id, loan_id)
    member = await _check(session, chat_id, loan.borrower_id, loan.lender_id, loan.amount, eco)
    await ensure_active(session, chat_id, loan.lender_id, rep)
    await ensure_active(session, chat_id, loan.borrower_id, rep, "Цей учасник")
    member, borrower = await transfer(session, chat_id, loan.lender_id, loan.borrower_id, loan.amount, eco)
    loan.taken_at = datetime.now(UTC)
    return member, borrower


async def pay(
    session: AsyncSession,
    chat_id: int,
    sender: int,
    receiver: int,
    amount: int,
    eco: EconomyConfig,
    rep: ReputationConfig,
) -> tuple[Member, int, int]:
    """/pay: a transfer that first covers the sender's debt to the receiver: (sender, returned, still owed).

    Giving a debt back is always allowed; anything above it is a present, closed for those who owe the bank.
    """
    await ensure_member(session, chat_id, sender, eco.start_balance)  # the write lock
    loans = await debts(session, chat_id, borrower=sender, lender=receiver)
    debt = sum(x.debt for x in loans)
    if amount > debt:
        await ensure_active(session, chat_id, sender, rep)
        if debt and await bank.active_loan(session, chat_id, sender):
            raise EconomyError(f"З боргом банку можна повернути лише те, що винен(на): {money(debt, eco)}")
        await bank.ensure_no_debt(session, chat_id, sender, eco)
    member, _ = await transfer(session, chat_id, sender, receiver, amount, eco)
    left = amount
    for x in loans:
        part = min(left, x.debt)
        x.debt -= part
        left -= part
        if not x.debt:
            x.repaid_at = x.repaid_at or datetime.now(UTC)
        if not left:
            break
    returned = amount - left
    return member, returned, debt - returned
