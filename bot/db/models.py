"""Database models.

Kept deliberately small: a key/value table for runtime state that must survive restarts
and event logs that power the digest (and future statistics).
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from bot.utils import visible_name


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class State(Base):
    """Arbitrary JSON state by key (alert status, pinger status, outage hashes...)."""

    __tablename__ = "state"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class AlertEvent(Base):
    __tablename__ = "alert_events"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    region_uid: Mapped[int] = mapped_column(Integer, index=True)
    region_name: Mapped[str] = mapped_column(String(128))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PowerEvent(Base):
    """A confirmed change of a place's reachability (≈ power / internet)."""

    __tablename__ = "power_events"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    place_id: Mapped[str] = mapped_column(String(64), index=True)
    online: Mapped[bool] = mapped_column(Boolean)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True, default=utcnow)


# ------------------------------------------------------------------ community


class User(Base):
    """Telegram user as last seen (for display names and @username lookups)."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    username: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    first_name: Mapped[str] = mapped_column(String(128), default="")
    last_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    @property
    def display_name(self) -> str:
        return visible_name(self.id, self.username, self.first_name, self.last_name)


class Member(Base):
    """A user inside a specific group chat: wallet and reputation live here."""

    __tablename__ = "members"

    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), primary_key=True, autoincrement=False)
    balance: Mapped[int] = mapped_column(Integer, default=0)
    reputation: Mapped[int] = mapped_column(Integer, default=0)
    # daily bonus: last rewarded local day and the current streak of consecutive days
    daily_last: Mapped[date | None] = mapped_column(Date, nullable=True)
    daily_streak: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # days in a row without a counted message, as of the last nightly settlement
    silent_days: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    user: Mapped[User] = relationship(lazy="joined")


class DailyStat(Base):
    """Messages per member per local day."""

    __tablename__ = "daily_stats"

    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    messages: Mapped[int] = mapped_column(Integer, default=0)
    last_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MessageAuthor(Base):
    """message_id -> author, needed because reaction updates don't say whose message it was."""

    __tablename__ = "message_authors"

    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    message_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    user_id: Mapped[int] = mapped_column(BigInteger)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class ReputationVote(Base):
    """Current vote of one user on one message: +1, -1 (0 rows are deleted)."""

    __tablename__ = "reputation_votes"

    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    message_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    voter_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    author_id: Mapped[int] = mapped_column(BigInteger, index=True)
    value: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CleanupMessage(Base):
    """A message of the bot that is deleted later, see services/cleanup.py."""

    __tablename__ = "cleanup_messages"

    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    message_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    command_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # deleted together with the answer
    delete_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    seconds: Mapped[int] = mapped_column(Integer)  # every tap postpones it by this much
    panel: Mapped[bool] = mapped_column(Boolean)


class Transaction(Base):
    """Ledger of every balance change (start bonus, daily rewards, transfers, admin grants)."""

    __tablename__ = "transactions"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, index=True)
    user_id: Mapped[int] = mapped_column(BigInteger, index=True)
    amount: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(String(64))
    counterparty_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ------------------------------------------------------------------ shop, lottery, giveaways


class ShopItem(Base):
    __tablename__ = "shop_items"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, index=True)
    title: Mapped[str] = mapped_column(String(128))
    price: Mapped[int] = mapped_column(Integer)
    stock: Mapped[int | None] = mapped_column(Integer, nullable=True)  # None = unlimited
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Purchase(Base):
    __tablename__ = "purchases"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, index=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("shop_items.id"))
    user_id: Mapped[int] = mapped_column(BigInteger, index=True)
    price: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    item: Mapped[ShopItem] = relationship(lazy="joined")


class LotteryTicket(Base):
    """Tickets bought by a member for the draw of a given local day."""

    __tablename__ = "lottery_tickets"

    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    tickets: Mapped[int] = mapped_column(Integer, default=0)


class Giveaway(Base):
    __tablename__ = "giveaways"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    chat_id: Mapped[int] = mapped_column(BigInteger)
    message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    title: Mapped[str] = mapped_column(String(256))
    creator_id: Mapped[int] = mapped_column(BigInteger)
    winners_count: Mapped[int] = mapped_column(Integer, default=1)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    finished: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class GiveawayEntry(Base):
    __tablename__ = "giveaway_entries"

    giveaway_id: Mapped[int] = mapped_column(ForeignKey("giveaways.id"), primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    winner: Mapped[bool] = mapped_column(Boolean, default=False)
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DailyTitle(Base):
    """A fun title ("сніговик дня") randomly given to a member until the end of the local day."""

    __tablename__ = "daily_titles"
    __table_args__ = (UniqueConstraint("chat_id", "day", "key", name="uq_daily_title"),)

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    chat_id: Mapped[int] = mapped_column(BigInteger)
    day: Mapped[date] = mapped_column(Date, index=True)
    key: Mapped[str] = mapped_column(String(64))  # normalized name, for "already given today"
    name: Mapped[str] = mapped_column(String(64))  # as typed: "сніговик"
    user_id: Mapped[int] = mapped_column(BigInteger, index=True)
    created_by: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # the holder has paid to drop it; the row stays, so nobody can give the same title again that day
    removed: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())


class Reminder(Base):
    """/remind 30m зняти пральку -> the bot pings the user (or someone else) at due_at."""

    __tablename__ = "reminders"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    chat_id: Mapped[int] = mapped_column(BigInteger)
    user_id: Mapped[int] = mapped_column(BigInteger, index=True)  # who set it
    target_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # who gets pinged (None = author)
    text: Mapped[str] = mapped_column(String(512))
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # the /remind message, for reply
    sent: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class WheelGame(Base):
    """«Поле чудес»: a word revealed letter by letter until someone guesses it."""

    __tablename__ = "wheel_games"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, index=True)
    word: Mapped[str] = mapped_column(String(32))
    category: Mapped[str] = mapped_column(String(32))
    revealed: Mapped[list[int]] = mapped_column(JSON, default=list)  # opened letter positions
    message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)  # current board message
    next_reveal_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    finished: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    winner_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    reward: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class WheelAttempt(Base):
    __tablename__ = "wheel_attempts"

    game_id: Mapped[int] = mapped_column(ForeignKey("wheel_games.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0)


class CustomWord(Base):
    """Words added by admins with /addword (on top of the built-in list)."""

    __tablename__ = "custom_words"

    word: Mapped[str] = mapped_column(String(32), primary_key=True)
    category: Mapped[str] = mapped_column(String(64))
    added_by: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RouletteRound(Base):
    """One spin of the shared roulette table."""

    __tablename__ = "roulette_rounds"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, index=True)
    opener_id: Mapped[int] = mapped_column(BigInteger)
    message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    closes_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    result: Mapped[int | None] = mapped_column(Integer, nullable=True)  # None = nobody bet


class RouletteBet(Base):
    __tablename__ = "roulette_bets"
    __table_args__ = (UniqueConstraint("round_id", "user_id", "spot"),)

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    round_id: Mapped[int] = mapped_column(ForeignKey("roulette_rounds.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    spot: Mapped[str] = mapped_column(String(8))  # "red", "d1", "17"...
    amount: Mapped[int] = mapped_column(Integer)


class CrashRound(Base):
    """One flight of the shared rocket."""

    __tablename__ = "crash_rounds"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, index=True)
    opener_id: Mapped[int] = mapped_column(BigInteger)
    message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    phase: Mapped[str] = mapped_column(String(8), index=True)  # betting | flying | done
    closes_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    reached: Mapped[int | None] = mapped_column(Integer, nullable=True)  # index in crash.STEPS; None = no flight


class CrashBet(Base):
    __tablename__ = "crash_bets"
    __table_args__ = (UniqueConstraint("round_id", "user_id"),)

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    round_id: Mapped[int] = mapped_column(ForeignKey("crash_rounds.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    amount: Mapped[int] = mapped_column(Integer)
    step: Mapped[int | None] = mapped_column(Integer, nullable=True)  # where the money was taken


class MarketBet(Base):
    """A bet on the price of a coin; the stake is held until `expires_at`."""

    __tablename__ = "market_bets"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, index=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    symbol: Mapped[str] = mapped_column(String(10))
    up: Mapped[bool] = mapped_column(Boolean)
    term: Mapped[str] = mapped_column(String(4))  # key of market.TERMS
    stake: Mapped[int] = mapped_column(Integer)
    prize: Mapped[int] = mapped_column(Integer)  # for a right guess, with the stake
    opened_price: Mapped[float] = mapped_column(Float)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    done: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    closed_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    won: Mapped[int | None] = mapped_column(Integer, nullable=True)


class BlackjackRound(Base):
    """One deal at the shared blackjack table."""

    __tablename__ = "blackjack_rounds"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, index=True)
    opener_id: Mapped[int] = mapped_column(BigInteger)
    message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    phase: Mapped[str] = mapped_column(String(8), index=True)  # betting | playing | done
    closes_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # end of the current phase
    deck: Mapped[str] = mapped_column(String(104))  # cards left, two characters each: "ASTH..."
    dealer: Mapped[str] = mapped_column(String(104))


class BlackjackHand(Base):
    __tablename__ = "blackjack_hands"
    __table_args__ = (UniqueConstraint("round_id", "user_id"),)

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    round_id: Mapped[int] = mapped_column(ForeignKey("blackjack_rounds.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))
    bet: Mapped[int] = mapped_column(Integer)
    cards: Mapped[str] = mapped_column(String(104))
    standing: Mapped[bool] = mapped_column(Boolean, default=False)  # nothing more to decide


# ------------------------------------------------------------------ bank


class Bank(Base):
    """Kalets lost in games, fees and shop spending; loans are given from here."""

    __tablename__ = "banks"

    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    balance: Mapped[int] = mapped_column(Integer, default=0)


class Loan(Base):
    __tablename__ = "loans"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, index=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), index=True)
    amount: Mapped[int] = mapped_column(Integer)
    debt: Mapped[int] = mapped_column(Integer)  # what is still left of amount + interest
    taken_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    repaid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MemberLoan(Base):
    """Kalets one member lends to another. Not taken yet = a request that waits for the lender's answer."""

    __tablename__ = "member_loans"

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, index=True)
    borrower_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), index=True)
    lender_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), index=True)
    amount: Mapped[int] = mapped_column(Integer)
    debt: Mapped[int] = mapped_column(Integer)  # what is still left
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    taken_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    repaid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Deposit(Base):
    """A member's savings. The kalets themselves are in the bank and work there: this is what the bank owes."""

    __tablename__ = "deposits"

    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), primary_key=True, autoincrement=False)
    amount: Mapped[int] = mapped_column(Integer, default=0)
    bearing: Mapped[int] = mapped_column(Integer, default=0)  # the part that has been here since the last night
    accrued: Mapped[int] = mapped_column(Integer, default=0)  # interest not paid yet, in 1/1000
    earned: Mapped[int] = mapped_column(Integer, default=0)  # all interest ever paid
    # asked back, but the bank had no money: paid in the order of `pending_since` as soon as it has
    pending: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    pending_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    @property
    def total(self) -> int:
        return self.amount + self.pending
