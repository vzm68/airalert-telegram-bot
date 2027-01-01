from datetime import UTC, datetime, timedelta

import pytest
from aiogram.methods import AnswerCallbackQuery, EditMessageText
from sqlalchemy import select, update

from bot.config import MarketConfig
from bot.db.models import Deposit, MarketBet, Member
from bot.handlers import market as handlers
from bot.services import bank, market
from bot.services.crypto import Ticker, price_text
from bot.services.http import HttpError
from tests.test_dispatch import ANNA, BOHDAN, CHAT, as_sent, balance_of, env  # noqa: F401  (fixture)
from tests.test_roulette import button, last_sent


class FakeCrypto:
    def __init__(self):
        self.now, self.final, self.asked, self.down = {"BTC": 50_000.0, "DOGE": 0.1}, {}, [], False

    async def tickers(self, symbols):
        if self.down:
            raise HttpError("502")
        return [Ticker(s, self.now.get(s, 1.0), 1.5) for s in symbols]

    async def price(self, symbol):
        if self.down:
            raise HttpError("502")
        return self.now[symbol]

    async def price_at(self, symbol, moment):
        self.asked.append((symbol, moment))
        if self.down:
            raise HttpError("502")
        return self.final.get(symbol)


@pytest.fixture
async def desk(env, sessionmaker):  # noqa: F811
    bot, say, _ = env
    handlers._used.clear()
    crypto = bot._app.crypto = FakeCrypto()
    await say(ANNA, "привіт")
    await say(BOHDAN, "привіт")
    async with sessionmaker() as s:
        await s.execute(update(Member).values(balance=100))
        await bank.deposit(s, CHAT.id, 1000)
        s.add(Deposit(chat_id=CHAT.id, user_id=BOHDAN.id, amount=800))  # the bank's own money is 200
        await s.commit()

    async def expire(ago=timedelta(seconds=5)):
        async with sessionmaker() as s:
            await s.execute(update(MarketBet).values(expires_at=datetime.now(UTC) - ago))
            await s.commit()
        await handlers.market_tick(bot._app)

    async def till():
        async with sessionmaker() as s:
            return await bank.balance(s, CHAT.id)

    return bot, say, crypto, expire, till


def last_edit(bot):
    return next(c for c in reversed(bot.calls) if isinstance(c, EditMessageText))


def answers(bot):
    return [c.text or "" for c in bot.calls if isinstance(c, AnswerCallbackQuery)]


async def opened(bot, say, user=ANNA):
    await say(user, "біржа")
    call = last_sent(bot)
    return call, as_sent(bot, call)


def test_whole_prizes():
    cfg = MarketConfig()
    assert [market.prize(n, cfg) for n in (10, 20, 30, 70, 110)] == [19, 38, 57, 133, 209]
    assert price_text(97250.5) == "97 250.50" and price_text(0.0464800) == "0.04648"


async def test_a_right_guess(desk, sessionmaker):
    bot, say, crypto, expire, till = desk
    call, msg = await opened(bot, say)
    assert "$50 000.00" in call.text and "Баланс: 100" in call.text
    await bot.press(BOHDAN, msg, button(call, "Вище"))
    assert "не твоя" in answers(bot)[-1]
    await bot.press(ANNA, msg, button(call, "➕"))
    panel = last_edit(bot)
    assert "20 калетів" in panel.text and "<b>38</b>" in panel.text
    await bot.press(ANNA, msg, button(panel, "Вище"))
    assert "BTC</b> буде <b>📈 вище</b> $50 000.00" in last_edit(bot).text and "виграш 38" in last_edit(bot).text
    await bot.press(ANNA, msg, button(panel, "Вище"))  # a double tap
    assert "вже прийнято" in answers(bot)[-1]
    assert await balance_of(sessionmaker, ANNA) == 80 and await till() == 1000

    await bot.press(BOHDAN, msg, button(last_edit(bot), "Ще ставка"))  # anyone can, from under the bet
    assert "Богдан" in last_sent(bot).text
    await handlers.market_tick(bot._app)
    assert await balance_of(sessionmaker, ANNA) == 80  # too early

    crypto.final["BTC"] = 50_000.01
    await expire()
    assert "<b>+18</b>" in bot.texts()[-1] and "З банку: 18" in bot.texts()[-1]
    assert await balance_of(sessionmaker, ANNA) == 118 and await till() == 982
    sent = len(bot.calls)
    await expire()  # paid once
    assert len(bot.calls) == sent and await balance_of(sessionmaker, ANNA) == 118


@pytest.mark.parametrize(
    "action, final, balance, change", [("Вище", 49_999, 90, 10), ("Нижче", 49_999, 109, -9), ("Нижче", 50_000, 100, 0)]
)
async def test_results(desk, sessionmaker, action, final, balance, change):
    bot, say, crypto, expire, till = desk
    call, msg = await opened(bot, say)
    await bot.press(ANNA, msg, button(call, action))
    crypto.final["BTC"] = final
    await expire()
    assert await balance_of(sessionmaker, ANNA) == balance and await till() == 1000 + change


async def test_the_stake_is_limited_by_balance_and_bank(desk, sessionmaker):
    bot, say, crypto, expire, till = desk
    call, msg = await opened(bot, say)
    await bot.press(ANNA, msg, button(call, "Максимум"))
    # half of the bank's own 200 covers the wins of 110, but there are only 100 on the balance
    assert "100 калетів" in last_edit(bot).text
    await bot.press(ANNA, msg, button(last_edit(bot), "➕"))
    assert "Більше ніж 100" in answers(bot)[-1] or "Більше ніж 100" in answers(bot)[-2]
    async with sessionmaker() as s:
        await market.place(s, CHAT.id, BOHDAN.id, "BTC", True, "1d", 90, 1.0, datetime.now(UTC), MarketConfig(),
                           bot._app.config.economy)  # fmt: skip
        assert await market.room(s, CHAT.id, MarketConfig()) == 20
        await s.commit()
    await bot.press(ANNA, msg, handlers.MarketCb(action="up", user_id=1, symbol="BTC", term="1h", stake=100).pack())
    assert "щонайбільше 20" in answers(bot)[-1] and await balance_of(sessionmaker, ANNA) == 100
    await bot.press(ANNA, msg, handlers.MarketCb(action="up", user_id=1, symbol="BTC", term="1h", stake=20).pack())
    assert await balance_of(sessionmaker, ANNA) == 80  # a refused panel still works
    await opened(bot, say)
    assert "не може прийняти" in last_sent(bot).text


async def test_bets_ending_together_make_one_message(desk, sessionmaker):
    bot, say, crypto, expire, _ = desk
    for user, action in ((ANNA, "Вище"), (BOHDAN, "Нижче")):
        call, msg = await opened(bot, say, user)
        await bot.press(user, msg, button(call, action))
    call, msg = await opened(bot, say)
    await bot.press(ANNA, msg, button(call, "Відкриті ставки"))
    assert "Аня: 10 на BTC 📈 вище" in last_edit(bot).text and "Богдан: 10 на BTC 📉 нижче" in last_edit(bot).text
    await bot.press(ANNA, msg, button(last_edit(bot), "Назад"))
    assert "Ставка:" in last_edit(bot).text
    crypto.final["BTC"] = 51_000
    sent = len(bot.texts())
    await expire()
    assert len(bot.texts()) == sent + 1 and "+9" in bot.texts()[-1] and "−10" in bot.texts()[-1]
    assert "У банк: 1" in bot.texts()[-1]


async def test_no_price_means_waiting_then_a_refund(desk, sessionmaker):
    bot, say, crypto, expire, till = desk
    crypto.down = True
    await say(ANNA, "/exchange")
    assert "недоступні" in bot.texts()[-1]
    crypto.down = False
    call, msg = await opened(bot, say)
    crypto.down = True
    await bot.press(ANNA, msg, button(call, "Вище"))
    assert "недоступний" in answers(bot)[-1] and await balance_of(sessionmaker, ANNA) == 100
    crypto.down = False
    await bot.press(ANNA, msg, button(call, "Вище"))
    crypto.down = True
    await expire()
    assert await balance_of(sessionmaker, ANNA) == 90  # asks again later
    await expire(timedelta(days=1, minutes=1))
    assert "повернуто" in bot.texts()[-1]
    assert await balance_of(sessionmaker, ANNA) == 100 and await till() == 1000
    async with sessionmaker() as s:
        assert (await s.scalar(select(MarketBet.done))) is True


async def test_restricted_members_cant_play(desk, sessionmaker):
    bot, say, *_ = desk
    async with sessionmaker() as s:
        await s.execute(update(Member).values(reputation=-1))
        await s.commit()
    await say(ANNA, "/exchange")
    assert bot.texts()[-1].startswith("❌")
