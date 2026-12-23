"""Blackjack played by the whole chat: everybody against the dealer, all at the same time.

Bets, hands and the deck are stored in the database, so a restart in the middle of a round loses nothing.
All functions take an open AsyncSession; callers commit.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.config import BlackjackConfig, EconomyConfig
from bot.db.models import BlackjackHand, BlackjackRound, User
from bot.services import bank
from bot.services.community import EconomyError, as_utc, change_balance, money
from bot.services.games import take_bet

BETTING, PLAYING, DONE = "betting", "playing", "done"
SUITS = {"S": "♠️", "H": "♥️", "D": "♦️", "C": "♣️"}
RANKS = "A23456789TJQK"


# ------------------------------------------------------------------ cards: "AS" = ace of spades, "THKD" = 10♥ K♦


def split(cards: str) -> list[str]:
    return [cards[i : i + 2] for i in range(0, len(cards), 2)]


def new_deck() -> str:
    deck = [r + s for r in RANKS for s in SUITS]
    secrets.SystemRandom().shuffle(deck)
    return "".join(deck)


def card_label(card: str) -> str:
    return f"{'10' if card[0] == 'T' else card[0]}{SUITS[card[1]]}"


def cards_label(cards: str) -> str:
    return " ".join(card_label(c) for c in split(cards))


def total(cards: str) -> int:
    """Best total: one ace is worth 11 unless that is too much."""
    ranks = [c[0] for c in split(cards)]
    points = sum(1 if r == "A" else 10 if r in "TJQK" else int(r) for r in ranks)
    return points + 10 if "A" in ranks and points <= 11 else points


def is_blackjack(cards: str) -> bool:
    return len(cards) == 4 and total(cards) == 21


def payout(cards: str, bet: int, dealer: str) -> int:
    """Total return including the bet itself: blackjack pays 3:2 (rounded down), a win 1:1, a push gives it back."""
    mine, theirs = total(cards), total(dealer)
    if mine > 21:
        return 0
    if is_blackjack(cards) or is_blackjack(dealer):
        if is_blackjack(cards) and is_blackjack(dealer):
            return bet
        return bet + bet * 3 // 2 if is_blackjack(cards) else 0
    if theirs > 21 or mine > theirs:
        return bet * 2
    return bet if mine == theirs else 0


# ------------------------------------------------------------------ rounds


@dataclass(slots=True)
class Player:
    user: User
    hand: BlackjackHand

    def net(self, dealer: str) -> int:
        return payout(self.hand.cards, self.hand.bet, dealer) - self.hand.bet


async def active_round(session: AsyncSession, chat_id: int) -> BlackjackRound | None:
    return await session.scalar(
        select(BlackjackRound).where(BlackjackRound.chat_id == chat_id, BlackjackRound.phase != DONE)
    )


async def open_round(
    session: AsyncSession, chat_id: int, opener_id: int, now: datetime, cfg: BlackjackConfig
) -> BlackjackRound:
    rnd = BlackjackRound(
        chat_id=chat_id, opener_id=opener_id, phase=BETTING, closes_at=now + timedelta(seconds=cfg.betting_seconds),
        deck="", dealer="",
    )  # fmt: skip
    session.add(rnd)
    await session.flush()
    return rnd


async def due_rounds(session: AsyncSession, now: datetime) -> list[BlackjackRound]:
    rows = await session.scalars(
        select(BlackjackRound).where(BlackjackRound.phase != DONE, BlackjackRound.closes_at <= now)
    )
    return list(rows.all())


async def players(session: AsyncSession, round_id: int) -> list[Player]:
    """In the order people joined the table."""
    rows = await session.execute(
        select(User, BlackjackHand)
        .join(User, User.id == BlackjackHand.user_id)
        .where(BlackjackHand.round_id == round_id)
        .order_by(BlackjackHand.id)
    )
    return [Player(user, hand) for user, hand in rows.all()]


async def _hand(session: AsyncSession, round_id: int, user_id: int) -> BlackjackHand | None:
    return await session.scalar(
        select(BlackjackHand).where(BlackjackHand.round_id == round_id, BlackjackHand.user_id == user_id)
    )


# ------------------------------------------------------------------ bets


def _check_betting(rnd: BlackjackRound, now: datetime) -> None:
    if rnd.phase != BETTING or as_utc(rnd.closes_at) <= now:
        raise EconomyError("Ставки вже закрито")


async def place_bet(
    session: AsyncSession, rnd: BlackjackRound, user_id: int, amount: int, now: datetime,
    cfg: BlackjackConfig, eco: EconomyConfig,
) -> int:  # fmt: skip
    """Add `amount` to the member's bet; returns the whole bet."""
    _check_betting(rnd, now)
    if amount < 1:
        raise EconomyError("Ставка має бути більшою за нуль")
    hand = await _hand(session, rnd.id, user_id)
    if hand is None and len(await players(session, rnd.id)) >= cfg.max_players:
        raise EconomyError(f"За столом уже {cfg.max_players} гравців, місць немає")
    if (hand.bet if hand else 0) + amount > cfg.max_bet:
        raise EconomyError(f"Максимальна ставка — {money(cfg.max_bet, eco)}")
    await take_bet(session, rnd.chat_id, user_id, amount, "blackjack_bet", eco)
    if hand:
        hand.bet += amount
        return hand.bet
    session.add(BlackjackHand(round_id=rnd.id, user_id=user_id, bet=amount, cards="", standing=False))
    # only for the first bet of a member, so the round can't be prolonged forever
    rnd.closes_at = max(as_utc(rnd.closes_at), now + timedelta(seconds=cfg.extend_seconds))
    return amount


async def take_back(session: AsyncSession, rnd: BlackjackRound, user_id: int, now: datetime, eco: EconomyConfig) -> int:
    """Leave the table while bets are still open."""
    _check_betting(rnd, now)
    hand = await _hand(session, rnd.id, user_id)
    if hand is None:
        return 0
    bet = hand.bet
    await session.delete(hand)
    await change_balance(session, rnd.chat_id, user_id, bet, "blackjack_refund", start_balance=eco.start_balance)
    return bet


# ------------------------------------------------------------------ playing


def _draw(rnd: BlackjackRound) -> str:
    """One deck is always enough: even 10 busted hands and the dealer take at most 326 of its 340 points."""
    card, rnd.deck = rnd.deck[:2], rnd.deck[2:]
    return card


async def deal(session: AsyncSession, rnd: BlackjackRound, now: datetime, cfg: BlackjackConfig) -> list[Player]:
    """Two cards to everybody. Without bets the round is over."""
    table = await players(session, rnd.id)
    if not table:
        rnd.phase = DONE
        return table
    rnd.phase, rnd.deck = PLAYING, new_deck()
    for p in table:
        p.hand.cards = _draw(rnd) + _draw(rnd)
        p.hand.standing = is_blackjack(p.hand.cards)
    rnd.dealer = _draw(rnd) + _draw(rnd)
    rnd.closes_at = now + timedelta(seconds=cfg.turn_seconds)
    # the dealer checks for a blackjack at once, so nobody doubles a bet that is already lost
    if is_blackjack(rnd.dealer) or all(p.hand.standing for p in table):
        rnd.closes_at = now
    return table


async def move(
    session: AsyncSession, rnd: BlackjackRound, user_id: int, action: str, now: datetime,
    cfg: BlackjackConfig, eco: EconomyConfig,
) -> BlackjackHand:  # fmt: skip
    """`hit`, `stand` or `double`. The round is due as soon as nobody has anything to decide."""
    if rnd.phase == BETTING:
        raise EconomyError("Карти ще не роздано")
    if rnd.phase == DONE or as_utc(rnd.closes_at) <= now:
        raise EconomyError("Час на ходи вийшов")
    hand = await _hand(session, rnd.id, user_id)
    if hand is None:
        raise EconomyError("Ти не граєш у цьому раунді, заходь у наступний")
    if hand.standing:
        raise EconomyError(f"Ти вже закінчив(ла): {total(hand.cards)}. Чекаємо на інших")
    if action == "double":
        if len(hand.cards) != 4:
            raise EconomyError("Подвоїти можна лише на перших двох картах")
        await take_bet(session, rnd.chat_id, user_id, hand.bet, "blackjack_double", eco)
        hand.bet *= 2
    if action != "stand":
        hand.cards += _draw(rnd)
    hand.standing = action != "hit" or total(hand.cards) >= 21
    if all(p.hand.standing for p in await players(session, rnd.id)):
        rnd.closes_at = now
    else:  # time to think about the new card; a hand has few cards, so this can't last long
        rnd.closes_at = max(as_utc(rnd.closes_at), now + timedelta(seconds=cfg.think_seconds))
    return hand


async def settle(session: AsyncSession, rnd: BlackjackRound, eco: EconomyConfig) -> tuple[list[Player], int]:
    """The dealer draws to 17 and the winners are paid. Returns the table and the change of the bank.

    Whoever has not decided stands with what they have.
    """
    table = await players(session, rnd.id)
    if any(total(p.hand.cards) <= 21 and not is_blackjack(p.hand.cards) for p in table):
        while total(rnd.dealer) < 17:
            rnd.dealer += _draw(rnd)
    rnd.phase = DONE
    change = await bank.settle_game(session, rnd.chat_id, sum(p.net(rnd.dealer) for p in table))
    for p in table:
        p.hand.standing = True
        if won := payout(p.hand.cards, p.hand.bet, rnd.dealer):
            await change_balance(session, rnd.chat_id, p.user.id, won, "blackjack_win", start_balance=eco.start_balance)
    return table, change


async def give_time(session: AsyncSession, now: datetime, cfg: BlackjackConfig) -> list[int]:
    """After a restart nobody could play while the bot was down: hands in progress get a full turn again."""
    rows = (await session.scalars(select(BlackjackRound).where(BlackjackRound.phase == PLAYING))).all()
    given = []
    for rnd in rows:
        if any(not p.hand.standing for p in await players(session, rnd.id)) and not is_blackjack(rnd.dealer):
            rnd.closes_at = now + timedelta(seconds=cfg.turn_seconds)
            given.append(rnd.id)
    return given
