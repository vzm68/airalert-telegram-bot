from datetime import UTC, datetime, timedelta

import pytest
from aiogram.methods import DeleteMessages
from aiogram.types import User
from sqlalchemy import select, update

from bot.db.models import CleanupMessage
from bot.handlers import bank as bank_handlers
from bot.handlers import menu, roulette
from tests.test_dispatch import ANNA, BOHDAN, CHAT, as_sent, env  # noqa: F401  (fixture)
from tests.test_roulette import button, last_sent


@pytest.fixture
async def chat(env, sessionmaker, monkeypatch):  # noqa: F811
    bot, say, _ = env
    menu._menus.clear()
    monkeypatch.setattr(roulette, "SUSPENSE", 0)
    cleaner = bot._app.cleaner

    async def later(seconds):
        """Deleted message ids after `seconds`."""
        await cleaner.tick(bot, sessionmaker)
        async with sessionmaker() as s:
            for row in await s.scalars(select(CleanupMessage)):
                row.delete_at -= timedelta(seconds=seconds)
            await s.commit()
        count = len(bot.calls)
        await cleaner.tick(bot, sessionmaker)
        return sorted(i for c in bot.calls[count:] if isinstance(c, DeleteMessages) for i in c.message_ids)

    return bot, say, later


async def test_answers_go_with_their_commands(chat):
    bot, say, later = chat
    talk = await say(ANNA, "привіт")
    word = await say(ANNA, "баланс")
    first = bot.next_id
    top = await say(BOHDAN, "/top день")
    second = bot.next_id
    assert await later(290) == []
    assert await later(20) == sorted([word.message_id, first, top.message_id, second])
    assert await later(100_000) == [] and talk.message_id  # usual messages are never touched


async def test_answers_are_closed_by_who_asked(chat):
    bot, say, later = chat

    def deleted():
        return [i for c in bot.calls if isinstance(c, DeleteMessages) for i in c.message_ids]

    await say(BOHDAN, "привіт")
    for text in (
        "баланс",
        "/balance @bohdan",
        "/stats",
        "/top",
        "/top слова",
        "/chatstats",
        "/rich",
        "/rep",
        "/titles",
        "/day",
    ):
        asked = await say(ANNA, text)
        call = last_sent(bot)
        msg = as_sent(bot, call)
        before = deleted()
        await bot.press(BOHDAN, msg, button(call, "Закрити"))
        assert deleted() == before
        await bot.press(ANNA, msg, button(call, "Закрити"))
        assert deleted() == [*before, asked.message_id, msg.message_id]


async def test_errors_go_sooner_and_results_stay(chat):
    bot, say, later = chat
    await say(ANNA, "привіт")
    await say(BOHDAN, "привіт")
    await say(ANNA, "/pay @bohdan 3")  # a proof who gave what
    await say(ANNA, "/day сніговик")
    await say(ANNA, "Хто пілот дня?")
    assert await later(100_000) == []
    wrong = await say(ANNA, "/pay @bohdan 500")
    hint = await say(ANNA, "/pay")
    assert await later(61) == sorted([wrong.message_id, bot.next_id - 1, hint.message_id, bot.next_id])
    for name in ("кіт", "пес", "лис", "вовк", "заєць", "їжак"):
        question = await say(ANNA, f"Хто {name} дня?")
        if bot.texts()[-1].startswith("❌"):
            break
    assert await later(61) == [bot.next_id] and question.message_id  # only the bot's error, not the question


async def test_a_reply_saves_the_answer(chat):
    bot, say, later = chat
    await say(ANNA, "/rich")
    answer = as_sent(bot, last_sent(bot)).model_copy(update={"from_user": User(id=bot.id, is_bot=True, first_name="b")})
    await later(100)
    await say(BOHDAN, "ого", reply_to=answer)
    assert await later(100_000) == []


async def test_panels_live_while_they_are_used(chat):
    bot, say, later = chat
    await say(ANNA, "/bank")
    call = last_sent(bot)
    msg = as_sent(bot, call)
    assert await later(170) == []
    await bot.press(ANNA, msg, button(call, "Мій рахунок"))  # nothing is edited, but the panel is in use
    assert await later(170) == []
    assert await later(20) == [msg.message_id]

    await say(ANNA, "/menu")
    assert await later(200) == [bot.next_id]
    await bank_handlers.remind_debtors(bot._app, 0)
    assert await later(100_000) == []


async def test_only_finished_tables_go(chat, sessionmaker):
    from bot.db.models import RouletteRound

    bot, say, later = chat
    await say(ANNA, "/roulette")
    call = last_sent(bot)
    msg = as_sent(bot, call)
    await bot.press(ANNA, msg, button(call, "Червоне"))
    assert await later(100_000) == []
    async with sessionmaker() as s:
        await s.execute(update(RouletteRound).values(closes_at=datetime.now(UTC) - timedelta(seconds=1)))
        await s.commit()
    await roulette.roulette_tick(bot._app)
    for task in list(roulette.run_background.__globals__["_background"]):
        await task
    assert "Випало" in bot.texts()[-1]
    assert await later(290) == []
    again = bot.calls[-1]
    await bot.press(ANNA, msg, button(again, "Новий раунд"))  # the same message, a new round
    assert await later(100_000) == []


async def test_switched_off(chat):
    bot, say, later = chat
    bot._app.cleaner.cfg.answers = 0
    await say(ANNA, "/rich")
    assert await later(100_000) == []
    bot._app.cleaner.cfg.enabled = False
    await say(ANNA, "/bank")
    assert await later(100_000) == [] and CHAT.id in bot._app.cleaner.chats
