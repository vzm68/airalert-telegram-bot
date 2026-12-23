from datetime import datetime, timedelta

from bot.config import BoxConfig
from bot.db.models import Member
from bot.db.state import get_state, set_state
from bot.handlers import box
from bot.services import bank
from tests.test_dispatch import ANNA, BOHDAN, CHAT, as_sent, balance_of, env, env_app  # noqa: F401  (fixture)
from tests.test_roulette import last_sent


def test_plan_day(app_config):
    cfg, midnight = BoxConfig(), datetime(2026, 12, 23, tzinfo=app_config.tz)
    for _ in range(200):
        first, second = box.plan_day(midnight, cfg)
        assert 9 <= first.hour < 16 <= second.hour < 23
    assert box.plan_day(midnight.replace(hour=23), cfg) == []
    assert box.plan_day(midnight, BoxConfig(per_day=0)) == []


async def test_box_has_one_winner(env, sessionmaker):  # noqa: F811
    bot, say, _ = env
    app = env_app(bot)
    for user in (ANNA, BOHDAN):
        await say(user, "привіт усім")
    app.config.box.min = app.config.box.max = 5
    now = datetime.now(app.config.tz)
    past, later = (now - timedelta(minutes=5)).isoformat(), (now + timedelta(hours=30)).isoformat()
    async with sessionmaker() as s:
        await bank.deposit(s, CHAT.id, 20)
        await set_state(s, box._key(CHAT.id), {"day": now.date().isoformat(), "times": [past, past, later]})
        (await s.get(Member, (CHAT.id, BOHDAN.id))).reputation = -1
        await s.commit()

    before = len(bot.calls)
    await box.box_tick(app)
    await box.box_tick(app)
    assert len(bot.calls) == before + 1  # two missed boxes are one, and it is not repeated
    msg = as_sent(bot, last_sent(bot))
    assert "Скринька" in bot.texts()[-1]

    await bot.press(BOHDAN, msg, "box")
    assert "опущений" in bot.calls[-1].text  # restricted: the box is still closed
    await bot.press(ANNA, msg, "box")
    assert "відкриває скриньку" in bot.texts()[-1] and await balance_of(sessionmaker, ANNA) == 15
    await bot.press(ANNA, msg, "box")
    assert "вже забрали" in bot.calls[-1].text and await balance_of(sessionmaker, ANNA) == 15
    async with sessionmaker() as s:
        assert await bank.balance(s, CHAT.id) == 15
        assert (await get_state(s, box._key(CHAT.id)))["times"] == [later]


async def test_admin_posts_a_box(env):  # noqa: F811
    bot, say, _ = env
    await say(BOHDAN, "/box")
    assert not bot.calls
    await say(ANNA, "/box")  # before the first tick of the job
    assert "Скринька" in bot.texts()[0]
    await box.box_tick(env_app(bot))
