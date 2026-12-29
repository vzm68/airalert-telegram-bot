import asyncio
from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import EditMessageText
from sqlalchemy import select

from bot.config import CrashConfig
from bot.db.models import CrashRound
from bot.handlers import crash as handlers
from bot.handlers import games as games_handlers
from bot.handlers import menu
from bot.services import bank, crash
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


def test_payouts_are_whole_and_the_edge_is_the_same_everywhere():
    for amount in (5, 10, 15, 20, 25):
        for step, m in enumerate(crash.STEPS):
            assert crash.payout(amount, step) * 10 == amount * m
    n = 60_000
    reached = Counter(crash.draw(0.05) for _ in range(n))
    for step in range(1, len(crash.STEPS)):
        chance = sum(c for s, c in reached.items() if s >= step) / n
        assert chance * crash.STEPS[step] / 10 == pytest.approx(0.95, abs=0.045)


def test_ceiling_keeps_the_bank():
    cfg = CrashConfig()
    assert [crash.label(crash.ceiling(t, 1000, cfg)) for t in (5, 25, 50, 75, 100)] == ["x5", "x5", "x3", "x2", "x2"]
    for till in range(50, 2000, 50):
        for total in range(5, int(till * 0.1) + 1, 5):
            assert crash.payout(total, crash.ceiling(total, till, cfg)) - total <= till * 0.1


@pytest.fixture
async def rocket(env, sessionmaker, monkeypatch):  # noqa: F811
    bot, say, _ = env
    app = env_app(bot)
    handlers._dirty.clear()
    handlers._flights.clear()
    monkeypatch.setattr(handlers, "_lock", asyncio.Lock())
    app.config.games.crash.step_seconds = 0
    async with sessionmaker() as s:
        await bank.deposit(s, CHAT.id, 1000)
        await s.commit()

    async def fly(reached, at=None):
        """Launch; `at` maps a step to what happens while the chat sees it."""
        monkeypatch.setattr(crash, "draw", lambda edge: reached)
        async with sessionmaker() as s:
            rnd = await s.scalar(select(CrashRound).where(CrashRound.phase == crash.BETTING))
            rnd.closes_at = datetime.now(UTC) - timedelta(seconds=1)
            await s.commit()

        async def pause(_seconds):
            for flight in handlers._flights.values():
                if action := (at or {}).get(flight.step):
                    await action()

        with monkeypatch.context() as m:
            m.setattr(handlers.asyncio, "sleep", pause)
            await handlers.crash_tick(app)
            while games_handlers._background:
                await asyncio.gather(*games_handlers._background, return_exceptions=True)

    async def till():
        async with sessionmaker() as s:
            return await bank.balance(s, CHAT.id)

    return bot, say, fly, till


async def test_flight(rocket, sessionmaker):
    bot, say, fly, till = rocket
    before = sent_count(bot)
    await say(ANNA, "краш")
    call = last_sent(bot)
    msg = as_sent(bot, call)
    await bot.press(ANNA, msg, button(call, "🪙 5"))
    await bot.press(ANNA, msg, button(call, "🪙 5"))
    assert "Твоя ставка: 10" in bot.calls[-1].text
    await bot.press(ANNA, msg, button(call, "🪙 5"))
    assert "Недостатньо коштів" in bot.calls[-1].text
    await bot.press(BOHDAN, msg, button(call, "🪙 10"))
    assert [await balance_of(sessionmaker, u) for u in (ANNA, BOHDAN)] == [0, 0]
    await handlers.crash_tick(env_app(bot))
    assert "На борту: <b>20" in edits(bot)[-1] and "стеля раунду <b>x5" in edits(bot)[-1]

    async def anna_takes():
        shown = next(c for c in reversed(bot.calls) if isinstance(c, EditMessageText))
        await bot.press(ANNA, msg, button(shown, "Забрати x1.4"))
        assert "14 на x1.4" in bot.calls[-1].text
        await bot.press(ANNA, msg, button(shown, "Забрати"))
        assert "вже забрав" in bot.calls[-1].text
        await bot.press(ANNA, msg, button(call, "🪙 5"))
        assert "закрито" in bot.calls[-1].text

    await fly(3, {2: anna_takes})
    result = edits(bot)[-1]
    assert "Краш після x1.6" in result and "ставка 10 → виплата 14 (<b>+4</b>) · x1.4" in result
    assert "Богдан</b>: <b>-10" in result and "У банк: 6" in result
    assert "✅ <b>Аня</b>: забрав(ла) 14" in edits(bot)[-2] and "🧑‍🚀 <b>Богдан</b>: 10 → 16" in edits(bot)[-2]
    assert [await balance_of(sessionmaker, u) for u in (ANNA, BOHDAN)] == [14, 0] and await till() == 1006
    assert sent_count(bot) == before + 1 and not handlers._flights
    await bot.press(BOHDAN, msg, handlers.CrashCb(action="take", round_id=1).pack())
    assert "Не встиг" in bot.calls[-1].text

    await bot.press(ANNA, msg, button(next(c for c in reversed(bot.calls) if isinstance(c, EditMessageText)), "Новий"))
    assert "Останні: x1.6" in edits(bot)[-1] and sent_count(bot) == before + 1


async def bets(bot, say, *users):
    await say(ANNA, "/crash")
    call = last_sent(bot)
    msg = as_sent(bot, call)
    for user in users:
        await bot.press(user, msg, button(call, "🪙 10"))
    return call, msg


async def test_ceiling_pays_everybody(rocket, sessionmaker):
    bot, say, fly, till = rocket
    await bets(bot, say, ANNA, BOHDAN)
    await fly(crash.TOP)
    assert "Стеля x5" in edits(bot)[-1] and "З банку: 80" in edits(bot)[-1]
    assert [await balance_of(sessionmaker, u) for u in (ANNA, BOHDAN)] == [50, 50] and await till() == 920


async def test_everybody_out_ends_the_flight(rocket, sessionmaker):
    bot, say, fly, _ = rocket
    _, msg = await bets(bot, say, ANNA)
    take = handlers.CrashCb(action="take", round_id=1).pack()
    await fly(6, {1: lambda: bot.press(ANNA, msg, take)})
    assert "Усі встигли" in edits(bot)[-1] and "після x2.4" in edits(bot)[-1]
    assert await balance_of(sessionmaker, ANNA) == 12


async def test_crash_at_the_start_and_empty_table(rocket, sessionmaker):
    bot, say, fly, till = rocket
    await bets(bot, say, ANNA)
    await fly(0)
    assert "Краш на старті" in edits(bot)[-1] and await till() == 1010
    await bets(bot, say)
    await fly(5)
    assert "Ніхто не поставив" in edits(bot)[-1]


async def test_interrupted_flights_give_the_bets_back(rocket, sessionmaker, monkeypatch):
    bot, say, fly, till = rocket
    _, msg = await bets(bot, say, ANNA, BOHDAN)
    take = handlers.CrashCb(action="take", round_id=1).pack()

    async def take_and_break():
        await bot.press(ANNA, msg, take)
        raise asyncio.CancelledError  # the bot is being stopped

    await fly(5, {2: take_and_break})
    assert await balance_of(sessionmaker, BOHDAN) == 0
    await handlers.crash_tick(env_app(bot))  # after the restart
    assert "Політ перервано" in edits(bot)[-1]
    assert [await balance_of(sessionmaker, u) for u in (ANNA, BOHDAN)] == [14, 10] and await till() == 996
    count = len(bot.calls)
    await handlers.crash_tick(env_app(bot))
    assert len(bot.calls) == count

    # nobody can see the rocket: somebody has deleted the message
    await bets(bot, say, BOHDAN)

    async def gone(*_args, **_kwargs):
        raise TelegramBadRequest(method=None, message="message to edit not found")

    with monkeypatch.context() as m:
        m.setattr(type(bot), "edit_message_text", gone)
        await fly(5)
        await handlers.crash_tick(env_app(bot))
    assert "Політ перервано" in last_sent(bot).text and await balance_of(sessionmaker, BOHDAN) == 10


async def test_limits(rocket, sessionmaker, app_config):
    bot, say, _, _ = rocket
    call, msg = await bets(bot, say, ANNA)
    await bot.press(ANNA, msg, button(call, "Забрати"))
    assert "Повернуто 10" in bot.calls[-1].text and await balance_of(sessionmaker, ANNA) == 10
    await bot.press(ANNA, msg, button(call, "🪙 25"))
    assert "Недостатньо" in bot.calls[-1].text
    await bot.press(ANNA, msg, button(call, "Запуск"))
    assert "Спершу зробіть ставки" in bot.calls[-1].text
    await bot.press(BOHDAN, msg, button(call, "🪙 10"))
    await bot.press(BOHDAN, msg, button(call, "Запуск"))
    assert "лише той, хто відкрив" in bot.calls[-1].text
    app_config.games.crash.max_bet = 15
    await bot.press(BOHDAN, msg, button(call, "🪙 10"))
    assert "Максимум 15" in bot.calls[-1].text
    async with sessionmaker() as s:
        await bank.settle_game(s, CHAT.id, 850)  # 150 are left, 15 a round
        await s.commit()
    await bot.press(ANNA, msg, button(call, "🪙 10"))
    assert "не більше 15" in bot.calls[-1].text and "на 5" in bot.calls[-1].text


async def test_menu_switch_and_poor_bank(rocket, sessionmaker, app_config):
    bot, say, _, _ = rocket
    menu._menus.clear()
    await say(ANNA, "/menu")
    await bot.press(ANNA, as_sent(bot, last_sent(bot)), menu.MenuCb(page="crash").pack())
    assert "Краш" in last_sent(bot).text
    app_config.games.crash.enabled = False
    await say(ANNA, "/crash")
    assert "доопрацюванні" in bot.texts()[-1]
    app_config.games.crash.enabled = True
    async with sessionmaker() as s:
        (await s.scalar(select(CrashRound))).phase = crash.DONE
        await bank.settle_game(s, CHAT.id, 960)
        await s.commit()
    await say(ANNA, "/crash")
    assert "надто бідний" in bot.texts()[-1]
