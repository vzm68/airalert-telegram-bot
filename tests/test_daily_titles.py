import random
from datetime import timedelta

import pytest

from bot.config import DailyTitlesConfig
from bot.db.models import Member
from bot.services import bank, daily_titles
from bot.services.community import EconomyError
from tests.test_community import CHAT, DAY, post
from tests.test_dispatch import (
    ANNA,
    BOHDAN,
    as_sent,
    balance_of,
    env,  # noqa: F401  (fixture)
)
from tests.test_dispatch import CHAT as GROUP
from tests.test_roulette import button

CFG = DailyTitlesConfig(max_per_user=2)


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("Хто сніговик дня?", "сніговик"),
        ("хто тут лох дня", "лох"),
        ("Кто лох дня?", "лох"),
        ("кто сегодня красавчик дня", "красавчик"),
        ("Хто сьогодні головний філософ дня ?!", "головний філософ"),
    ],
)
def test_question_regex(text, name):
    assert daily_titles.QUESTION_RE.match(text).group("name") == name


@pytest.mark.parametrize("text", ["гарного дня", "до кінця дня", "хто дня", "Хто прийде завтра?"])
def test_question_regex_ignores_normal_talk(text):
    assert daily_titles.QUESTION_RE.match(text) is None


def test_normalize():
    assert daily_titles.normalize("  Сніговик   дня ", CFG) == ("Сніговик", "сніговик")
    with pytest.raises(EconomyError):
        daily_titles.normalize("дня", CFG)
    with pytest.raises(EconomyError):
        daily_titles.normalize("x" * 41, CFG)


async def test_assign_once_per_day_and_limits(sessionmaker):
    async with sessionmaker() as s:
        await post(s, 1)
        await post(s, 2)
        await post(s, 3, day=DAY - timedelta(days=30))  # inactive: never picked
        await post(s, 4)
        (await s.get(Member, (CHAT, 4))).reputation = -1  # restricted: never picked
        rng = random.Random(3)
        first = await daily_titles.assign(s, CHAT, DAY, "сніговик дня", 1, CFG, rng)
        assert first.created and first.user.id in (1, 2)
        again = await daily_titles.assign(s, CHAT, DAY, "СНІГОВИК", 2, CFG, rng)
        assert not again.created and again.user.id == first.user.id
        await daily_titles.assign(s, CHAT, DAY, "філософ", 1, CFG, rng)
        with pytest.raises(EconomyError):
            await daily_titles.assign(s, CHAT, DAY, "третій", 1, CFG, rng)  # max 2 per user per day
        tomorrow = await daily_titles.assign(s, CHAT, DAY + timedelta(days=1), "сніговик", 1, CFG, rng)
        assert tomorrow.created  # a new day, a new draw
        picks = set()
        for i in range(20):  # only active, non-restricted members are ever picked
            picks.add((await daily_titles.assign(s, CHAT, DAY, f"титул{i}", 100 + i, CFG, rng)).user.id)
        assert picks == {1, 2}


async def test_dispatch_flow(env):  # noqa: F811
    bot, say, _ = env
    await say(ANNA, "привіт")
    await say(BOHDAN, "привіт")
    await say(ANNA, "Хто сніговик дня?")
    announcement = bot.texts()[-1]
    assert "Сніговик дня</b>" in announcement and "до кінця доби" in announcement
    holder = "Аня" if "Аня" in announcement else "Богдан"
    await say(BOHDAN, "/day сніговик")
    assert "вже визначено" in bot.texts()[-1] and holder in bot.texts()[-1]
    await say(BOHDAN, "/day")
    assert f"сніговик дня — <b>{holder}</b>" in bot.texts()[-1]
    await say(ANNA if holder == "Аня" else BOHDAN, "/stats")
    assert "🎖 Сьогодні: сніговик дня" in bot.texts()[-1]


async def test_titles_cost_kalets(env, sessionmaker):  # noqa: F811
    bot, say, _ = env

    async def money_of():
        async with sessionmaker() as s:
            return [await balance_of(sessionmaker, u) for u in (ANNA, BOHDAN)], await bank.balance(s, GROUP.id)

    await say(ANNA, "привіт")
    await say(BOHDAN, "привіт")
    await say(BOHDAN, "Хто лох дня?")
    assert await money_of() == ([10, 9], 1)
    call = bot.calls[-1]
    msg = as_sent(bot, call)
    holder, other = (ANNA, BOHDAN) if "Аня" in call.text else (BOHDAN, ANNA)
    await say(ANNA, "Хто лох дня?")  # only shows who it is
    assert await money_of() == ([10, 9], 1)

    await bot.press(other, msg, button(call, "Зняти"))
    assert "лише той, хто його носить" in bot.calls[-1].text
    await bot.press(holder, msg, button(call, "Зняти"))
    assert "знімає з себе титул «лох дня» за 2" in bot.texts()[-1] and (await money_of())[1] == 3
    await bot.press(holder, msg, button(call, "Зняти"))
    assert "вже знято" in bot.calls[-1].text.replace("уже", "вже") and (await money_of())[1] == 3
    await say(other, "Хто лох дня?")
    assert "відкупився" in bot.texts()[-1] and (await money_of())[1] == 3
    await say(holder, "/stats")
    assert "лох" not in bot.texts()[-1]
    await say(holder, "/day")
    assert "титулів ще немає" in bot.texts()[-1]

    async with sessionmaker() as s:
        (await s.get(Member, (GROUP.id, ANNA.id))).balance = 0
        await s.commit()
    await say(ANNA, "Хто філософ дня?")
    assert "Недостатньо" in bot.texts()[-1]
    await say(ANNA, "/day")
    assert "титулів ще немає" in bot.texts()[-1]  # nothing was given for free


async def test_evening_summary(env, sessionmaker):  # noqa: F811
    from datetime import datetime

    from bot.db.models import DailyTitle
    from bot.handlers.daily_titles import summarize_titles

    bot, say, _ = env
    await summarize_titles(bot._app)
    assert not bot.calls  # no titles, no message
    await say(ANNA, "привіт")
    await say(BOHDAN, "привіт")
    now = datetime.now(bot._app.config.tz).date()
    async with sessionmaker() as s:
        for i, (day, key, user, removed) in enumerate((
            (now, "лох", ANNA, False), (now, "кіт", BOHDAN, False), (now, "<пес>", BOHDAN, False),
            (now, "знятий", ANNA, True), (now - timedelta(days=1), "вчорашній", ANNA, False),
        )):  # fmt: skip
            s.add(DailyTitle(chat_id=GROUP.id, day=day, key=key, name=key, user_id=user.id, created_by=1,
                             removed=removed, created_at=datetime(2026, 12, 30, 9, i)))  # fmt: skip
        await s.commit()
    await summarize_titles(bot._app)
    assert bot.texts()[-1].endswith("• <b>Богдан</b>: кіт, &lt;пес&gt;\n• <b>Аня</b>: лох")
