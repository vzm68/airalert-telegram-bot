import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from aiogram.methods import DeleteMessage, EditMessageReplyMarkup, EditMessageText, SendMessage
from sqlalchemy import select

from bot.config import RouletteConfig
from bot.db.models import Member, RouletteRound
from bot.handlers import games as games_handlers
from bot.handlers import roulette as handlers
from bot.services import roulette
from bot.services.community import EconomyError, as_utc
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

CFG = RouletteConfig()


def test_wheel_layout_and_house_edge():
    assert len(roulette.RED) == 18 and len(roulette.SPOTS) == 12 + 37
    assert roulette.multiplier("17") == 36 and roulette.multiplier("d1") == 3 and roulette.multiplier("red") == 2
    for spot in roulette.SPOTS:  # every bet returns 36/37
        assert sum(roulette.payout(spot, 1, n) for n in range(37)) == 36, spot
    assert [s for s in roulette.SPOTS if roulette.payout(s, 1, 0)] == ["0"]
    assert roulette.payout("c1", 5, 34) == 15 and roulette.payout("c3", 5, 36) == 15
    assert {roulette.spin() for _ in range(5000)} == set(range(37))


def test_parse_bet():
    assert roulette.parse_bet("17 5") == (["17"], 5)
    assert roulette.parse_bet("7, 17 Чорне 19–36 кол2 3") == (["7", "17", "black", "high", "c2"], 3)
    assert roulette.parse_bet("7 7 3") == (["7"], 3)
    for bad in (None, "17", "37 5", "17 x", "017 5", "17 -5"):
        with pytest.raises(EconomyError):
            roulette.parse_bet(bad)


def button(call, text):
    return next(b.callback_data for row in call.reply_markup.inline_keyboard for b in row if text in b.text)


def last_sent(bot):
    return next(c for c in reversed(bot.calls) if isinstance(c, SendMessage))


@pytest.fixture
async def table(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(handlers, "SUSPENSE", 0)
    handlers._chips.clear()
    handlers._dirty.clear()
    bot, say, _ = env

    async def tick():
        await handlers.roulette_tick(env_app(bot))
        await asyncio.gather(*games_handlers._background)

    return bot, say, tick


async def time_is_up(sessionmaker):
    async with sessionmaker() as s:
        rnd = await s.scalar(select(RouletteRound).where(RouletteRound.finished.is_(False)))
        rnd.closes_at = datetime.now(UTC) - timedelta(seconds=1)
        await s.commit()


async def test_shared_round(table, sessionmaker, monkeypatch):
    bot, say, tick = table
    before = sent_count(bot)
    cmd = await say(ANNA, "/roulette")
    call = last_sent(bot)
    msg = as_sent(bot, call)
    assert "Стіл порожній" in call.text
    assert isinstance(bot.calls[-1], DeleteMessage) and bot.calls[-1].message_id == cmd.message_id

    await bot.press(ANNA, msg, button(call, "🪙 5"))
    await bot.press(ANNA, msg, button(call, "Червоне"))
    assert "5 на 🔴 Червоне" in bot.calls[-1].text
    await bot.press(BOHDAN, msg, button(call, "13–24"))  # Bohdan has his own chip
    await bot.press(BOHDAN, msg, button(call, "13–24"))
    await say(BOHDAN, "/bet 17 3")
    assert edits(bot) == []  # many taps...
    await tick()
    assert len(edits(bot)) == 1  # ...one redraw
    assert "🔴 Червоне — 5" in edits(bot)[-1] and "13–24 — 2, ⚫️ 17 — 3" in edits(bot)[-1]
    assert [await balance_of(sessionmaker, u) for u in (ANNA, BOHDAN)] == [5, 5]

    monkeypatch.setattr(roulette, "spin", lambda: 17)
    await time_is_up(sessionmaker)
    await bot.press(ANNA, msg, button(call, "Червоне"))
    assert "вже закрито" in bot.calls[-1].text
    await tick()
    result = edits(bot)[-1]
    assert all(c.reply_markup for c in bot.calls if isinstance(c, EditMessageText))  # buttons never disappear
    assert "Випало <b>⚫️ 17</b>" in result
    assert result.index("ставка 5 → виплата 114 (<b>+109") < result.index("Аня</b>: <b>-5")  # 3*36 + 2*3 - 5
    assert [await balance_of(sessionmaker, u) for u in (ANNA, BOHDAN)] == [5, 119]
    assert sent_count(bot) == before + 1  # the whole round is one message

    count = len(bot.calls)
    await tick()
    assert len(bot.calls) == count  # settled once

    # the next round opens in the same message and shows the history
    await bot.press(BOHDAN, msg, button(bot.calls[-1], "Новий раунд"))
    assert "Останні: ⚫️ 17" in edits(bot)[-1] and sent_count(bot) == before + 1


async def test_take_back_and_spin_early(table, sessionmaker, monkeypatch):
    bot, say, tick = table
    await say(BOHDAN, "привіт")
    await say(ANNA, "/roulette")
    call = last_sent(bot)
    msg = as_sent(bot, call)
    await bot.press(ANNA, msg, button(call, "Крутити"))
    assert "Спершу зробіть ставки" in bot.calls[-1].text
    await bot.press(ANNA, msg, button(call, "Чорне"))
    await bot.press(ANNA, msg, button(call, "Забрати"))
    assert "Повернуто 1 калет" in bot.calls[-1].text and await balance_of(sessionmaker, ANNA) == 10
    await bot.press(ANNA, msg, button(call, "Чорне"))
    await bot.press(BOHDAN, msg, button(call, "Крутити"))
    assert "лише той, хто відкрив" in bot.calls[-1].text
    await bot.press(ANNA, msg, button(call, "Крутити"))
    monkeypatch.setattr(roulette, "spin", lambda: 0)
    await tick()
    assert "🟢 0" in edits(bot)[-1] and await balance_of(sessionmaker, ANNA) == 9


async def test_late_player_prolongs_the_round_once(table, sessionmaker):
    bot, say, _ = table
    await say(ANNA, "/roulette")

    async def seconds_left(set_to=None):
        async with sessionmaker() as s:
            rnd = await s.scalar(select(RouletteRound))
            if set_to is not None:
                rnd.closes_at = datetime.now(UTC) + timedelta(seconds=set_to)
                await s.commit()
            return (as_utc(rnd.closes_at) - datetime.now(UTC)).total_seconds()

    await say(ANNA, "/bet red 1")
    assert await seconds_left() > 55  # never shortened
    await seconds_left(set_to=5)
    await say(ANNA, "/bet red 1")
    assert await seconds_left() < 6  # already at the table
    await say(BOHDAN, "/bet black 1")
    assert 18 < await seconds_left() <= 20


async def test_limits_and_empty_round(table, sessionmaker):
    bot, say, tick = table
    await say(ANNA, "/bet 17 11")
    assert "На одне число" in bot.texts()[-1]
    await say(ANNA, "/bet red 101")
    assert "Максимум 100" in bot.texts()[-1]
    await say(ANNA, "/bet red 50")
    assert "Недостатньо" in bot.texts()[-1]
    async with sessionmaker() as s:
        assert (await s.scalars(select(RouletteRound))).all() == []  # a rejected bet opens nothing
        assert (await s.get(Member, (CHAT.id, ANNA.id))).balance == 10
    await say(ANNA, "/roulette")
    first = bot.next_id
    await say(BOHDAN, "/roulette")  # the same table moves down
    assert any(isinstance(c, DeleteMessage) and c.message_id == first for c in bot.calls)
    await time_is_up(sessionmaker)
    await tick()
    assert "Ніхто не поставив" in edits(bot)[-1]


async def test_new_round_far_from_the_table_is_a_new_message(table, sessionmaker):
    bot, say, tick = table
    await say(ANNA, "/roulette")
    msg = as_sent(bot, last_sent(bot))
    await time_is_up(sessionmaker)
    await tick()
    data = button(bot.calls[-1], "Новий раунд")
    old = msg.model_copy(update={"message_id": -100}).as_(bot)  # many messages ago
    before = sent_count(bot)
    await bot.press(ANNA, old, data)
    assert sent_count(bot) == before + 1
    markup = next(c.reply_markup for c in reversed(bot.calls) if isinstance(c, EditMessageReplyMarkup))
    assert [b.text for row in markup.inline_keyboard for b in row] == ["✖️ Закрити"]  # the old result can go


async def test_close_deletes_only_a_finished_table(table, sessionmaker):
    bot, say, tick = table
    await say(ANNA, "/roulette")
    msg = as_sent(bot, last_sent(bot))
    await time_is_up(sessionmaker)
    await tick()
    result = bot.calls[-1]

    def deleted():
        return [c.message_id for c in bot.calls if isinstance(c, DeleteMessage)].count(msg.message_id)

    await bot.press(ANNA, msg, button(result, "Новий раунд"))  # the same message is a live table now
    await bot.press(BOHDAN, msg, button(result, "Закрити"))  # a tap that came too late
    assert "новий раунд" in bot.calls[-1].text and deleted() == 0
    await time_is_up(sessionmaker)
    await tick()
    await bot.press(BOHDAN, msg, button(bot.calls[-1], "Закрити"))
    assert deleted() == 1


async def test_restricted_cannot_bet(table, sessionmaker):
    bot, say, _ = table
    await say(BOHDAN, "привіт")
    await say(ANNA, "/roulette")
    call = last_sent(bot)
    async with sessionmaker() as s:
        (await s.get(Member, (CHAT.id, BOHDAN.id))).reputation = -1
        await s.commit()
    await bot.press(BOHDAN, as_sent(bot, call), button(call, "Чорне"))
    assert "опущений" in bot.calls[-1].text
    assert await balance_of(sessionmaker, BOHDAN) == 10


def test_result_shows_the_payout():
    from types import SimpleNamespace as Obj

    from bot.config import AppConfig
    from bot.handlers.roulette import _result_text

    def player(name, *bets):
        return roulette.Player(Obj(display_name=name), list(bets))

    table = [player("Аня", ("d2", 1)), player("Богдан", ("d1", 9), ("d2", 9)), player("Віка", ("red", 5))]
    text = _result_text(Obj(result=20), table, 0, [], Obj(config=AppConfig()))
    assert "🎉 <b>Аня</b>: ставка 1 → виплата 3 (<b>+2</b>) · 13–24\n" in text
    assert "🎉 <b>Богдан</b>: ставка 18 → виплата 27 (<b>+9</b>) · 1–12 — 9, 13–24 — 9\n" in text
    assert "💸 <b>Віка</b>: <b>-5</b> · 🔴 Червоне" in text
