"""Group activity statistics, the kalet economy and reputation.

All functions take an open AsyncSession; callers commit.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo

from aiogram.types import User as TgUser
from sqlalchemy import Select, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import EconomyConfig, ReputationConfig
from bot.db.models import DailyStat, Member, MessageAuthor, ReputationVote, Transaction, User


class EconomyError(Exception):
    """User-facing error (message is shown in the chat)."""


# ------------------------------------------------------------------ helpers


def plural(n: int, forms: tuple[str, str, str]) -> str:
    """Ukrainian plural: 1 калет, 2 калети, 5 калетів, 21 калет, 11 калетів."""
    n = abs(n)
    if n % 10 == 1 and n % 100 != 11:
        return forms[0]
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return forms[1]
    return forms[2]


def money(n: int, cfg: EconomyConfig) -> str:
    return f"{n} {plural(n, cfg.currency)} {cfg.emoji}".rstrip()


def currency_name(cfg: EconomyConfig, form: int = 2) -> str:
    """The currency word (default: genitive plural, "калетів") with its emoji."""
    return f"{cfg.currency[form]} {cfg.emoji}".rstrip()


def as_utc(dt: datetime) -> datetime:
    """SQLite returns naive datetimes; everything is stored in UTC."""
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _insert(session: AsyncSession, model):
    if session.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    return insert(model)


# ------------------------------------------------------------------ users & members


async def touch_user(session: AsyncSession, tg: TgUser) -> None:
    stmt = _insert(session, User).values(
        id=tg.id, username=tg.username, first_name=tg.first_name or "", last_name=tg.last_name
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[User.id],
        set_={"username": tg.username, "first_name": tg.first_name or "", "last_name": tg.last_name},
    )
    await session.execute(stmt)


async def ensure_member(session: AsyncSession, chat_id: int, user_id: int, start_balance: int) -> Member:
    """Get the member, creating it with the start balance on first sight. The User row must exist."""
    stmt = (
        _insert(session, Member)
        .values(chat_id=chat_id, user_id=user_id, balance=start_balance, reputation=0)
        .on_conflict_do_nothing(index_elements=[Member.chat_id, Member.user_id])
    )
    result = await session.execute(stmt)
    if result.rowcount and start_balance:
        session.add(Transaction(chat_id=chat_id, user_id=user_id, amount=start_balance, reason="start"))
    member = await session.get(Member, (chat_id, user_id), populate_existing=True)
    assert member is not None
    return member


async def find_user(session: AsyncSession, username: str) -> User | None:
    username = username.lstrip("@")
    return await session.scalar(select(User).where(func.lower(User.username) == username.lower()))


# ------------------------------------------------------------------ message stats


async def record_message(
    session: AsyncSession,
    *,
    chat_id: int,
    user: TgUser,
    message_id: int,
    sent_at: datetime,
    day: date,
    count: bool,
    start_balance: int,
) -> None:
    await touch_user(session, user)
    await ensure_member(session, chat_id, user.id, start_balance)
    if count:
        stmt = _insert(session, DailyStat).values(
            chat_id=chat_id, user_id=user.id, day=day, messages=1, last_at=sent_at
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=[DailyStat.chat_id, DailyStat.user_id, DailyStat.day],
            set_={"messages": DailyStat.messages + 1, "last_at": sent_at},
        )
        await session.execute(stmt)
    await session.execute(
        _insert(session, MessageAuthor)
        .values(chat_id=chat_id, message_id=message_id, user_id=user.id, sent_at=sent_at)
        .on_conflict_do_nothing(index_elements=[MessageAuthor.chat_id, MessageAuthor.message_id])
    )


@dataclass(slots=True)
class Periods:
    today: int = 0
    week: int = 0
    month: int = 0
    total: int = 0


def period_starts(today: date) -> tuple[date, date]:
    """Rolling windows: last 7 and last 30 days including today."""
    return today - timedelta(days=6), today - timedelta(days=29)


async def _periods(session: AsyncSession, today: date, *where) -> Periods:
    week_start, month_start = period_starts(today)
    m = DailyStat.messages
    row = (
        await session.execute(
            select(
                func.coalesce(func.sum(m).filter(DailyStat.day == today), 0),
                func.coalesce(func.sum(m).filter(DailyStat.day >= week_start), 0),
                func.coalesce(func.sum(m).filter(DailyStat.day >= month_start), 0),
                func.coalesce(func.sum(m), 0),
            ).where(*where)
        )
    ).one()
    return Periods(*map(int, row))


@dataclass(slots=True)
class MemberStats:
    user: User
    member: Member
    messages: Periods
    rank_total: int | None
    rank_today: int | None
    members_total: int


async def _rank(session: AsyncSession, chat_id: int, user_id: int, since: date | None) -> int | None:
    totals = _totals_query(chat_id, since).subquery()
    mine = await session.scalar(select(totals.c.messages).where(totals.c.user_id == user_id))
    if not mine:
        return None
    higher = await session.scalar(select(func.count()).select_from(totals).where(totals.c.messages > mine))
    return int(higher or 0) + 1


async def member_stats(session: AsyncSession, chat_id: int, user_id: int, today: date) -> MemberStats | None:
    member = await session.get(Member, (chat_id, user_id))
    if member is None:
        return None
    periods = await _periods(session, today, DailyStat.chat_id == chat_id, DailyStat.user_id == user_id)
    members_total = await session.scalar(select(func.count()).select_from(Member).where(Member.chat_id == chat_id))
    return MemberStats(
        user=member.user,
        member=member,
        messages=periods,
        rank_total=await _rank(session, chat_id, user_id, None),
        rank_today=await _rank(session, chat_id, user_id, today),
        members_total=int(members_total or 0),
    )


@dataclass(slots=True)
class ChatStats:
    messages: Periods
    active_today: int
    active_week: int
    members: int


async def chat_stats(session: AsyncSession, chat_id: int, today: date) -> ChatStats:
    week_start, _ = period_starts(today)

    async def active(since: date) -> int:
        q = select(func.count(func.distinct(DailyStat.user_id))).where(
            DailyStat.chat_id == chat_id, DailyStat.day >= since, DailyStat.messages > 0
        )
        return int(await session.scalar(q) or 0)

    members = await session.scalar(select(func.count()).select_from(Member).where(Member.chat_id == chat_id))
    return ChatStats(
        messages=await _periods(session, today, DailyStat.chat_id == chat_id),
        active_today=await active(today),
        active_week=await active(week_start),
        members=int(members or 0),
    )


def _totals_query(chat_id: int, since: date | None, until: date | None = None) -> Select:
    q = select(
        DailyStat.user_id.label("user_id"),
        func.sum(DailyStat.messages).label("messages"),
        func.max(DailyStat.last_at).label("last_at"),
    ).where(DailyStat.chat_id == chat_id)
    if since is not None:
        q = q.where(DailyStat.day >= since)
    if until is not None:
        q = q.where(DailyStat.day <= until)
    return q.group_by(DailyStat.user_id)


async def top_messages(
    session: AsyncSession, chat_id: int, since: date | None, limit: int | None, until: date | None = None
) -> list[tuple[User, int]]:
    totals = _totals_query(chat_id, since, until).subquery()
    rows = await session.execute(
        select(User, totals.c.messages)
        .join(totals, totals.c.user_id == User.id)
        .where(totals.c.messages > 0)
        # ties: whoever reached the count earlier wins
        .order_by(totals.c.messages.desc(), totals.c.last_at.asc())
        .limit(limit)
    )
    return [(u, int(n)) for u, n in rows.all()]


async def top_members(session: AsyncSession, chat_id: int, by: str, limit: int) -> list[Member]:
    column = Member.balance if by == "balance" else Member.reputation
    rows = await session.scalars(
        select(Member).where(Member.chat_id == chat_id).order_by(column.desc(), Member.joined_at).limit(limit)
    )
    return list(rows.all())


# ------------------------------------------------------------------ economy


async def change_balance(
    session: AsyncSession,
    chat_id: int,
    user_id: int,
    amount: int,
    reason: str,
    *,
    start_balance: int,
    counterparty_id: int | None = None,
) -> Member:
    member = await ensure_member(session, chat_id, user_id, start_balance)
    member.balance += amount
    session.add(
        Transaction(chat_id=chat_id, user_id=user_id, amount=amount, reason=reason, counterparty_id=counterparty_id)
    )
    return member


async def transfer(
    session: AsyncSession, chat_id: int, from_id: int, to_id: int, amount: int, cfg: EconomyConfig
) -> tuple[Member, Member]:
    if amount <= 0:
        raise EconomyError("Сума має бути більшою за нуль")
    if from_id == to_id:
        raise EconomyError("Переказ самому собі — це просто перекладання з кишені в кишеню 🙃")
    sender = await ensure_member(session, chat_id, from_id, cfg.start_balance)
    if sender.balance < amount:
        raise EconomyError(f"Недостатньо коштів: на рахунку {money(sender.balance, cfg)}")
    sender = await change_balance(
        session, chat_id, from_id, -amount, "transfer_out", start_balance=cfg.start_balance, counterparty_id=to_id
    )
    receiver = await change_balance(
        session, chat_id, to_id, amount, "transfer_in", start_balance=cfg.start_balance, counterparty_id=from_id
    )
    return sender, receiver


# ------------------------------------------------------------------ reputation


@dataclass(slots=True)
class VoteResult:
    author_id: int
    delta: int
    reputation: int


async def apply_vote(
    session: AsyncSession,
    *,
    chat_id: int,
    message_id: int,
    voter_id: int,
    value: int,
    day_start: datetime,
    daily_limit: int,
    start_balance: int,
    burst_votes: int = 0,
    burst_minutes: int = 5,
) -> VoteResult | None:
    """Set voter's vote on a message to value (-1, 0, +1). Returns the author's change or None."""
    author = await session.get(MessageAuthor, (chat_id, message_id))
    if author is None or author.user_id == voter_id:
        return None
    vote = await session.get(ReputationVote, (chat_id, message_id, voter_id))
    old = vote.value if vote else 0
    if value == old:
        return None
    if old == 0 and daily_limit:
        given_today = await session.scalar(
            select(func.count())
            .select_from(ReputationVote)
            .where(ReputationVote.voter_id == voter_id, ReputationVote.created_at >= day_start)
        )
        if (given_today or 0) >= daily_limit:
            return None
    if old == 0 and burst_votes:  # likes one after another for the same member are boosting
        recent = await session.scalar(
            select(func.count())
            .select_from(ReputationVote)
            .where(
                ReputationVote.chat_id == chat_id,
                ReputationVote.voter_id == voter_id,
                ReputationVote.author_id == author.user_id,
                ReputationVote.created_at > datetime.now(UTC) - timedelta(minutes=burst_minutes),
            )
        )
        if (recent or 0) >= burst_votes:
            return None

    if value == 0:
        await session.delete(vote)
    elif vote is None:
        session.add(
            ReputationVote(
                chat_id=chat_id, message_id=message_id, voter_id=voter_id, author_id=author.user_id, value=value
            )
        )
    else:
        vote.value = value

    member = await ensure_member(session, chat_id, author.user_id, start_balance)
    member.reputation += value - old
    return VoteResult(author.user_id, value - old, member.reputation)


@dataclass(slots=True)
class RatingChange:
    user: User
    delta: int
    reputation: int  # after the change
    silent_days: int = 0


async def silent_members(session: AsyncSession, chat_id: int, day: date, tz: tzinfo) -> list[Member]:
    """Members without counted messages on `day`. Those first seen that day or later are not judged yet."""
    wrote = select(DailyStat.user_id).where(DailyStat.chat_id == chat_id, DailyStat.day == day, DailyStat.messages > 0)
    rows = await session.scalars(select(Member).where(Member.chat_id == chat_id, Member.user_id.not_in(wrote)))
    return [m for m in rows.all() if as_utc(m.joined_at).astimezone(tz).date() < day]


def reward_activity(member: Member, place: int | None, cfg: ReputationConfig) -> RatingChange:
    """Nightly rating for a member who wrote something; `place` is 0-based, None = outside the top."""
    in_top = place is not None and place < len(cfg.daily_rewards)
    delta = cfg.daily_rewards[place] if in_top else cfg.active_reward
    member.reputation += delta
    member.silent_days = 0
    return RatingChange(member.user, delta, member.reputation)


def punish_silence(member: Member, cfg: ReputationConfig) -> RatingChange:
    """-1 for the first silent day, -2 for the second in a row and so on."""
    member.silent_days += 1
    penalty = member.silent_days * cfg.silence_step
    if cfg.silence_max:
        penalty = min(penalty, cfg.silence_max)
    member.reputation -= penalty
    return RatingChange(member.user, -penalty, member.reputation, member.silent_days)


async def prune_message_authors(session: AsyncSession, before: datetime) -> int:
    result = await session.execute(delete(MessageAuthor).where(MessageAuthor.sent_at < before))
    return result.rowcount or 0
