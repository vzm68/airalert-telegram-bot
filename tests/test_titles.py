from bot.config import ReputationConfig
from bot.db.models import Member
from bot.services.titles import title_for
from tests.test_dispatch import (  # noqa: F401
    ANNA,
    BOHDAN,
    CHAT,
    Chat,
    Message,
    User,
    env,  # noqa: F401  (fixture)
)

CFG = ReputationConfig()


def test_title_boundaries():
    expected = {
        -1: "опущений", 0: "забродівший", 1: "каловічок", 5: "каловічок", 6: "проходимець", 10: "проходимець",
        11: "підручний", 19: "підручний", 20: "порядочний", 50: "порядочний", 51: "активіст", 100: "активіст",
        101: "смотрящій", 150: "смотрящій", 151: "говядина", 10_000: "говядина",
    }  # fmt: skip
    assert {rep: title_for(rep, CFG) for rep in expected} == expected


async def set_rep(sessionmaker, user_id, rep):
    async with sessionmaker() as s:
        member = await s.get(Member, (CHAT.id, user_id))
        member.reputation = rep
        await s.commit()


async def test_restricted_member_is_locked_out(env, sessionmaker, monkeypatch):  # noqa: F811
    from bot.handlers import games as games_handlers

    monkeypatch.setattr(games_handlers, "DICE_ANIMATION", 0)
    bot, say, _ = env
    await say(ANNA, "привіт")
    await say(BOHDAN, "привіт")
    await set_rep(sessionmaker, BOHDAN.id, -2)

    for cmd in ("/slot 1", "/pay @anna 1", "/lottery 1", "/duel @anna 1", "/random Пиво"):
        await say(BOHDAN, cmd)
        assert "опущений" in bot.texts()[-1], cmd
    await say(ANNA, "/duel @bohdan 1")  # can't challenge a restricted member either
    assert "опущений" in bot.texts()[-1]

    await say(BOHDAN, "/stats")
    assert "🚫 <b>опущений</b>" in bot.texts()[-1]
    await say(BOHDAN, "/balance")
    assert "10 калетів" in bot.texts()[-1]  # nothing was charged

    # giveaway: can't join
    from tests.test_dispatch import as_message, buttons

    await say(ANNA, "/random Кава")
    post = bot.calls[-1]
    await bot.press(BOHDAN, as_message(post), buttons(post)[0])
    assert "опущений" in (bot.calls[-1].text or "")


async def test_title_change_is_announced_and_restricted_cannot_vote(env, sessionmaker):  # noqa: F811
    bot, say, react = env
    m_anna = await say(ANNA, "жарт")
    m_bohdan = await say(BOHDAN, "ще жарт")
    await react(BOHDAN, m_anna, "🔥")  # Anna 0 -> 1: забродівший -> каловічок
    assert "каловічок" in bot.texts()[-1]

    await set_rep(sessionmaker, BOHDAN.id, -1)
    calls = len(bot.calls)
    await react(BOHDAN, m_anna, None)  # removing a vote is allowed
    await react(BOHDAN, m_anna, "👎")  # but a restricted member can't vote
    async with sessionmaker() as s:
        assert (await s.get(Member, (CHAT.id, ANNA.id))).reputation == 0
    # Anna's own reaction lifts Bohdan out of restriction
    await react(ANNA, m_bohdan, "❤")
    assert any("більше не «опущений»" in (getattr(c, "text", "") or "") for c in bot.calls[calls:])


async def test_daily_rewards_skip_restricted(sessionmaker):
    from types import SimpleNamespace

    from bot.config import AppConfig
    from bot.jobs.rewards import pay_daily_rewards
    from tests.test_community import CHAT as CHAT_ID
    from tests.test_community import DAY, post

    async with sessionmaker() as s:
        await post(s, 1, 9, name="Аня")
        await post(s, 2, 5, name="Богдан")
        await post(s, 3, 3, name="Віра")
        await post(s, 4, 1, name="Гліб")
        (await s.get(Member, (CHAT_ID, 1))).reputation = -5
        await s.commit()

    async def send_message(*_, **__):
        return None

    app = SimpleNamespace(
        config=AppConfig(), sessionmaker=sessionmaker,
        settings=SimpleNamespace(chats=[CHAT_ID]), bot=SimpleNamespace(send_message=send_message),
    )  # fmt: skip
    await pay_daily_rewards(app, DAY)
    async with sessionmaker() as s:
        balances = {u: (await s.get(Member, (CHAT_ID, u))).balance for u in (1, 2, 3, 4)}
    assert balances == {1: 10, 2: 20, 3: 15, 4: 12}


async def test_restriction_is_announced_despite_cooldown(env, sessionmaker):  # noqa: F811
    """Real case: +1 (announced), then quick 👎👎 -> 0 (rate-limited) -> -1 must still be announced."""
    from tests.test_dispatch import Message as _M  # noqa: F401

    bot, say, react = env
    m1 = await say(BOHDAN, "раз")
    m2 = await say(BOHDAN, "два")
    m3 = await say(BOHDAN, "три")
    await react(ANNA, m1, "🔥")  # 0 -> 1: announced
    assert "каловічок" in bot.texts()[-1]
    await react(ANNA, m2, "👎")  # 1 -> 0: within cooldown, silent
    assert "забродівший" not in bot.texts()[-1]
    await react(ANNA, m3, "👎")  # 0 -> -1: must be announced
    await react(ANNA, m1, "👎")  # -1 -> -2: same title, silent
    restricted = [t for t in bot.texts() if "тепер «опущений»" in t]
    assert len(restricted) == 1
