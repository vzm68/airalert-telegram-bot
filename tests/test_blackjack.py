import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from aiogram.methods import DeleteMessage, EditMessageText
from pydantic import ValidationError
from sqlalchemy import select

from bot.config import BlackjackConfig
from bot.db.models import BlackjackHand, BlackjackRound, Member
from bot.handlers import blackjack as handlers
from bot.handlers import games as games_handlers
from bot.services import blackjack
from bot.services.community import as_utc
from tests.test_dispatch import (
    ANNA,
    BOHDAN,
    CHAT,
    as_sent,
    balance_of,
    edits,
    env,  # noqa: F401  (fixture)
    env_app,
    sent_count,
)
from tests.test_roulette import button, last_sent


def test_totals_and_payouts():
    assert len(set(blackjack.split(blackjack.new_deck()))) == 52
    assert blackjack.cards_label("THAS") == "10♥️ A♠️"
    for cards, points in (("ASKH", 21), ("ASAH", 12), ("ASAH9C", 21), ("ASKH5C", 16), ("KSQH5C", 25), ("AS6H", 17)):
        assert blackjack.total(cards) == points, cards
    assert blackjack.is_blackjack("ASTH") and not blackjack.is_blackjack("7S7H7D")
    for mine, dealer, expected in (
        ("KSQH", "KD9H", 20), ("KSQH", "KDQC", 10), ("KS8H", "KD9H", 0),
        ("KSQH5C", "KD6H9C", 0),  # a bust loses even if the dealer busts too
        ("KS2H", "KD6H9C", 20), ("ASKH", "KD9H", 25), ("ASKH", "ADKC", 10), ("7S7H7D", "ADKC", 0),
        ("ASKH", "7S7H7D", 25),
    ):  # fmt: skip
        assert blackjack.payout(mine, 10, dealer) == expected, (mine, dealer)
    assert blackjack.payout("ASKH", 1, "KD9H") == 2  # 3:2 is rounded down


def test_one_deck_is_enough_for_a_full_table():
    with pytest.raises(ValidationError):
        BlackjackConfig(max_players=11)


@pytest.fixture
async def table(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(handlers, "SUSPENSE", 0)
    monkeypatch.setattr(handlers, "TAP_PAUSE", 0)
    monkeypatch.setattr(handlers, "_started", True)
    handlers._dirty.clear()
    handlers._last_move.clear()
    bot, say, _ = env

    async def tick():
        await handlers.blackjack_tick(env_app(bot))
        await asyncio.gather(*games_handlers._background)

    def stack(cards):
        """Players' cards in the order they joined, then the dealer's, then the ones drawn."""
        monkeypatch.setattr(blackjack, "new_deck", lambda: cards)

    return bot, say, tick, stack


async def set_deadline(sessionmaker, seconds):
    async with sessionmaker() as s:
        rnd = await s.scalar(select(BlackjackRound).where(BlackjackRound.phase != blackjack.DONE))
        rnd.closes_at = datetime.now(UTC) + timedelta(seconds=seconds)
        await s.commit()


async def test_shared_round(table, sessionmaker):
    bot, say, tick, stack = table
    before = sent_count(bot)
    await say(ANNA, "/blackjack")
    call = last_sent(bot)
    msg = as_sent(bot, call)
    assert "Стіл порожній" in call.text
    await bot.press(ANNA, msg, button(call, "+5"))
    await bot.press(BOHDAN, msg, button(call, "+1"))
    await bot.press(BOHDAN, msg, button(call, "+1"))
    assert "Твоя ставка: 2" in bot.calls[-1].text
    await bot.press(BOHDAN, msg, button(call, "Роздати"))
    assert "лише той, хто відкрив" in bot.calls[-1].text

    stack("6S5HTSTH9D7CTD8S")  # Anna 11, Bohdan 20, dealer 16; then 10♦, 8♠
    await bot.press(ANNA, msg, button(call, "Роздати"))
    await tick()
    dealt = bot.calls[-1]
    assert "Дилер: 9♦️ 🂠" in dealt.text and "7♣️" not in dealt.text  # the second card is hidden
    assert "6♠️ 5♥️ = <b>11</b> · думає" in dealt.text

    await bot.press(ANNA, msg, button(dealt, "Подвоїти"))
    assert "10♦️ → 21" in bot.calls[-1].text and await balance_of(sessionmaker, ANNA) == 0
    await bot.press(ANNA, msg, button(dealt, "Ще"))
    assert "вже закінчив" in bot.calls[-1].text
    await tick()
    assert "досить ✋" in edits(bot)[-1] and "думає" in edits(bot)[-1]  # Bohdan is still playing
    await bot.press(BOHDAN, msg, button(dealt, "Досить"))
    await tick()  # nobody is left to wait for
    result = edits(bot)[-1]
    assert "9♦️ 7♣️ 8♠️ = <b>24</b> · перебір" in result
    assert result.index("ставка 10 → виплата 20 (<b>+10") < result.index("Богдан</b>: ставка 2 → виплата 4 (<b>+2")
    assert [await balance_of(sessionmaker, u) for u in (ANNA, BOHDAN)] == [20, 12]
    assert all(c.reply_markup for c in bot.calls if isinstance(c, EditMessageText))
    assert sent_count(bot) == before + 1  # the whole round is one message

    finished, count = bot.calls[-1], len(bot.calls)
    await tick()
    assert len(bot.calls) == count  # settled once
    await bot.press(BOHDAN, msg, button(finished, "Новий раунд"))
    assert "Стіл порожній" in edits(bot)[-1] and sent_count(bot) == before + 1

    def deleted():
        return any(isinstance(c, DeleteMessage) and c.message_id == msg.message_id for c in bot.calls)

    assert not deleted()  # the message is reused, not removed
    await bot.press(ANNA, msg, button(finished, "Закрити"))  # too late: a live table
    assert "новий раунд" in bot.calls[-1].text and not deleted()
    await set_deadline(sessionmaker, -1)
    await tick()
    assert "Ніхто не поставив" in edits(bot)[-1]
    await bot.press(ANNA, msg, button(bot.calls[-1], "Закрити"))
    assert deleted()


async def test_bust_timeout_and_strangers(table, sessionmaker):
    bot, say, tick, stack = table
    await say(BOHDAN, "привіт")
    await say(ANNA, "/bj")
    call = last_sent(bot)
    msg = as_sent(bot, call)
    await bot.press(ANNA, msg, button(call, "+1"))
    stack("TS6HTDTCKH")
    await set_deadline(sessionmaker, -1)
    await bot.press(ANNA, msg, button(call, "+1"))
    assert "вже закрито" in bot.calls[-1].text
    await tick()
    dealt = bot.calls[-1]
    await bot.press(BOHDAN, msg, button(dealt, "Ще"))
    assert "не граєш" in bot.calls[-1].text
    await bot.press(ANNA, msg, button(dealt, "Ще"))
    assert "Перебір" in bot.calls[-1].text
    await tick()
    assert "Дилер: 10♦️ 10♣️" in edits(bot)[-1] and "перебір" in edits(bot)[-1]
    assert await balance_of(sessionmaker, ANNA) == 9

    # nobody presses anything: the hand stands by itself
    await bot.press(ANNA, msg, button(bot.calls[-1], "Новий раунд"))
    await bot.press(ANNA, msg, button(bot.calls[-2], "+1"))
    stack("TSTHTD7C")
    await set_deadline(sessionmaker, -1)
    await tick()
    await set_deadline(sessionmaker, -1)
    await tick()
    assert "Аня</b>: ставка 1 → виплата 2 (<b>+1" in edits(bot)[-1] and await balance_of(sessionmaker, ANNA) == 10


async def test_dealer_blackjack_ends_the_round_at_once(table, sessionmaker):
    bot, say, tick, stack = table
    await say(ANNA, "/blackjack")
    call = last_sent(bot)
    msg = as_sent(bot, call)
    await bot.press(ANNA, msg, button(call, "+5"))
    await bot.press(BOHDAN, msg, button(call, "+5"))
    stack("5S6HASKSADKC")
    await bot.press(ANNA, msg, button(call, "Роздати"))
    await tick()
    assert "Богдан</b>: ставка 5 → виплата 5 (<b>0" in edits(bot)[-1] and "Аня</b>: <b>-5" in edits(bot)[-1]
    assert [await balance_of(sessionmaker, u) for u in (ANNA, BOHDAN)] == [5, 10]


async def test_bets_limits_and_restricted(table, sessionmaker, app_config):
    bot, say, _, _ = table
    app_config.games.blackjack.max_players = 1
    await say(BOHDAN, "привіт")
    await say(ANNA, "/blackjack")
    call = last_sent(bot)
    msg = as_sent(bot, call)
    await bot.press(ANNA, msg, button(call, "+50"))
    assert "Недостатньо" in bot.calls[-1].text
    await bot.press(ANNA, msg, button(call, "+10"))
    await bot.press(BOHDAN, msg, button(call, "+10"))
    assert "місць немає" in bot.calls[-1].text
    await bot.press(ANNA, msg, button(call, "Забрати"))
    assert "Повернуто 10" in bot.calls[-1].text and await balance_of(sessionmaker, ANNA) == 10
    async with sessionmaker() as s:
        assert (await s.scalars(select(BlackjackHand))).all() == []
        (await s.get(Member, (CHAT.id, BOHDAN.id))).reputation = -1
        await s.commit()
    await bot.press(BOHDAN, msg, button(call, "+1"))
    assert "опущений" in bot.calls[-1].text and await balance_of(sessionmaker, BOHDAN) == 10


async def test_double_tap_takes_one_card(table, sessionmaker, monkeypatch):
    bot, say, tick, stack = table
    await say(ANNA, "/blackjack")
    call = last_sent(bot)
    msg = as_sent(bot, call)
    await bot.press(ANNA, msg, button(call, "+1"))
    stack("2S2HTD7C2D2C")
    await bot.press(ANNA, msg, button(call, "Роздати"))
    await tick()
    dealt = bot.calls[-1]
    monkeypatch.setattr(handlers, "TAP_PAUSE", 60)
    await bot.press(ANNA, msg, button(dealt, "Ще"))
    await bot.press(ANNA, msg, button(dealt, "Ще"))
    assert "Не так швидко" in bot.calls[-1].text
    async with sessionmaker() as s:
        assert (await s.scalar(select(BlackjackHand))).cards == "2S2H2D"


async def test_restart_gives_time_to_finish_the_hand(table, sessionmaker, monkeypatch):
    bot, say, tick, stack = table
    await say(ANNA, "/blackjack")
    call = last_sent(bot)
    msg = as_sent(bot, call)
    await bot.press(ANNA, msg, button(call, "+1"))
    stack("5S6HTD7C")
    await bot.press(ANNA, msg, button(call, "Роздати"))
    await tick()
    await set_deadline(sessionmaker, -100)  # the bot was down
    monkeypatch.setattr(handlers, "_started", False)
    await tick()
    async with sessionmaker() as s:
        rnd = await s.scalar(select(BlackjackRound))
        assert rnd.phase == blackjack.PLAYING and as_utc(rnd.closes_at) > datetime.now(UTC)
    assert "думає" in edits(bot)[-1]
