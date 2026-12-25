import random
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from aiogram.methods import SetMessageReaction

from bot.config import DailyBonusConfig, EconomyConfig, RemindersConfig
from bot.db.models import Member, Reminder
from bot.services import daily_bonus, reminders
from bot.services.reminders import ReminderError
from tests.test_community import CHAT as C
from tests.test_community import post
from tests.test_dispatch import (
    ANNA,
    BOHDAN,
    CHAT,
    balance_of,
    env,  # noqa: F401  (fixture)
)

TZ = ZoneInfo("Europe/Kyiv")
NOW = datetime(2026, 12, 20, 14, 0, tzinfo=TZ)
D0 = date(2026, 12, 1)


# ------------------------------------------------------------------ daily bonus


async def test_daily_streak(sessionmaker):
    cfg = DailyBonusConfig(min=2, max=2, streak_step=1, streak_cap=3)
    eco = EconomyConfig()
    rng = random.Random(1)
    async with sessionmaker() as s:
        await post(s, 7)
        got = [(await daily_bonus.claim(s, C, 7, D0 + timedelta(days=i), cfg, eco, rng)).total for i in range(6)]
        assert got == [2, 3, 4, 5, 5, 5]  # +1 per day, capped at +3
        with pytest.raises(daily_bonus.AlreadyClaimed):
            await daily_bonus.claim(s, C, 7, D0 + timedelta(days=5), cfg, eco, rng)
        after_gap = await daily_bonus.claim(s, C, 7, D0 + timedelta(days=8), cfg, eco, rng)
        assert (after_gap.streak, after_gap.total) == (1, 2)  # missed a day: streak burns
        assert (await s.get(Member, (C, 7))).balance == 10 + sum(got) + 2


async def test_first_message_brings_the_bonus(env, sessionmaker, app_config):  # noqa: F811
    bot, say, _ = env
    app_config.daily_bonus = DailyBonusConfig(min=2, max=2)
    today = datetime.now(app_config.tz).date()

    def reactions():
        return [c for c in bot.calls if isinstance(c, SetMessageReaction)]

    for text in ("/daily", "😂😂", "/balance"):  # not counted messages
        await say(ANNA, text)
    assert not reactions() and await balance_of(sessionmaker, ANNA) == 10
    msg = await say(ANNA, "привіт")
    await say(ANNA, "як справи")  # once a day
    assert [c.message_id for c in reactions()] == [msg.message_id] and await balance_of(sessionmaker, ANNA) == 12
    await say(ANNA, "/balance")
    assert "Бонус дня: +2 · 🔥 серія 1 дн." in bot.texts()[-1]

    async with sessionmaker() as s:
        member = await s.get(Member, (CHAT.id, ANNA.id))
        member.daily_last, member.daily_streak = today - timedelta(days=1), 6
        await s.commit()
    await say(ANNA, "/stats")
    assert "🔥 Серія: 6 дн." in bot.texts()[-1]
    await say(ANNA, "знову я")
    assert isinstance(bot.calls[-1], SetMessageReaction)  # no message, only the reaction
    assert await balance_of(sessionmaker, ANNA) == 20  # 2 + 6 for the 7th day in a row

    app_config.daily_bonus.max = 0
    await say(BOHDAN, "привіт")
    async with sessionmaker() as s:
        (await s.get(Member, (CHAT.id, BOHDAN.id))).reputation = -1
        await s.commit()
    app_config.daily_bonus.max = 2
    await say(BOHDAN, "привіт усім")  # restricted members get nothing
    assert len(reactions()) == 2 and await balance_of(sessionmaker, BOHDAN) == 10


# ------------------------------------------------------------------ reminders


@pytest.mark.parametrize(
    ("args", "due", "user", "text"),
    [
        ("30m зняти пральку", NOW + timedelta(minutes=30), None, "зняти пральку"),
        ("1h30m дзвінок", NOW + timedelta(minutes=90), None, "дзвінок"),
        ("2год обід", NOW + timedelta(hours=2), None, "обід"),
        ("18:00 @user забрати посилку", NOW.replace(hour=18), "user", "забрати посилку"),
        ("9:30 кава", (NOW + timedelta(days=1)).replace(hour=9, minute=30), None, "кава"),  # already past today
        ("завтра оплата", (NOW + timedelta(days=1)).replace(hour=9), None, "оплата"),
        ("завтра 7.15 підйом", (NOW + timedelta(days=1)).replace(hour=7, minute=15), None, "підйом"),
        ("25.12 10:00 Різдво", datetime(2026, 12, 25, 10, 0, tzinfo=TZ), None, "Різдво"),
        ("01.01 новий рік", datetime(2027, 1, 1, 9, 0, tzinfo=TZ), None, "новий рік"),  # next year
    ],
)
def test_parse(args, due, user, text):
    p = reminders.parse(args, NOW)
    assert (p.due, p.username, p.text) == (due, user, text)


@pytest.mark.parametrize("args", ["колись потім", "31.02 x", "25:00 x"])
def test_parse_errors(args):
    with pytest.raises(ReminderError):
        reminders.parse(args, NOW)


def test_validate():
    cfg = RemindersConfig(max_days=10)
    with pytest.raises(ReminderError):
        reminders.validate(NOW + timedelta(days=11), NOW, cfg)
    with pytest.raises(ReminderError):
        reminders.validate(datetime(2026, 1, 1, tzinfo=TZ), NOW, cfg)


async def test_remind_flow(env, sessionmaker):  # noqa: F811
    from bot.handlers.reminders import send_due_reminders
    from tests.test_dispatch import as_message, buttons, env_app

    bot, say, _ = env
    await say(BOHDAN, "привіт")
    await say(ANNA, "/remind 30m зняти пральку")
    assert "Нагадаю" in bot.texts()[-1] and "зняти пральку" in bot.texts()[-1]
    await say(ANNA, "/remind 1h @bohdan забрати посилку")
    assert "для <b>Богдан" in bot.texts()[-1]
    await say(ANNA, "/remind 2h видалити")
    confirm = bot.calls[-1]
    await say(ANNA, "/remind колись")
    assert "Не зрозумів" in bot.texts()[-1]

    await bot.press(BOHDAN, as_message(confirm), buttons(confirm)[0])  # not the author
    await bot.press(ANNA, as_message(confirm), buttons(confirm)[0])
    await say(BOHDAN, "/reminders")
    assert "забрати посилку" in bot.texts()[-1] and "від Аня" in bot.texts()[-1]

    async with sessionmaker() as s:
        rows = (await s.scalars(Reminder.__table__.select())).all()
        assert len(rows) == 2  # one cancelled
        for r in await s.scalars(__import__("sqlalchemy").select(Reminder)):
            r.due_at = datetime.now(UTC) - timedelta(seconds=1)
        await s.commit()
    await send_due_reminders(env_app(bot))
    sent = bot.texts()[-2:]
    assert any("Аня" in t and "зняти пральку" in t for t in sent)
    assert any("Богдан" in t and "(від Аня)" in t and "посилку" in t for t in sent)
    calls = len(bot.calls)
    await send_due_reminders(env_app(bot))
    assert len(bot.calls) == calls  # delivered once
