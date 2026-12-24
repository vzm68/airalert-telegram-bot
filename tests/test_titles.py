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
        101: "говядина", 150: "говядина", 151: "смотрящій", 10_000: "смотрящій",
    }  # fmt: skip
    assert {rep: title_for(rep, CFG) for rep in expected} == expected


async def set_rep(sessionmaker, user_id, rep):
    async with sessionmaker() as s:
        member = await s.get(Member, (CHAT.id, user_id))
        member.reputation = rep
        await s.commit()


async def test_restricted_member_is_locked_out(env, sessionmaker):  # noqa: F811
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
    from bot.jobs.rewards import pay_daily_rewards
    from tests.test_community import CHAT as CHAT_ID
    from tests.test_community import DAY, post, rewards_app

    async with sessionmaker() as s:
        await post(s, 1, 9, name="Аня")
        await post(s, 2, 5, name="Богдан")
        await post(s, 3, 3, name="Віра")
        await post(s, 4, 1, name="Гліб")
        (await s.get(Member, (CHAT_ID, 1))).reputation = -5
        await s.commit()

    sent = []
    app = rewards_app(sessionmaker, sent)
    await pay_daily_rewards(app, DAY)
    assert "🚫 Опущений, хто писав (1): ⭐️ +1" in sent[0][1] and "✍️" not in sent[0][1]
    async with sessionmaker() as s:
        balances = {u: (await s.get(Member, (CHAT_ID, u))).balance for u in (1, 2, 3, 4)}
    assert balances == {1: 10, 2: 20, 3: 15, 4: 13}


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


async def test_missed_demotion_is_announced_later(env, sessionmaker, monkeypatch):  # noqa: F811
    """Real case: 10 -> 11 (announced), then a series of 👎 within the cooldown must not be lost."""
    from bot.handlers import reactions
    from tests.test_dispatch import env_app

    bot, say, react = env
    app = env_app(bot)
    app.config.reputation.burst_votes = 0  # one member votes a lot here
    clock = [1000.0]
    monkeypatch.setattr(reactions.monotime, "monotonic", lambda: clock[0])
    posts = [await say(BOHDAN, str(i)) for i in range(8)]
    async with sessionmaker() as s:
        (await s.get(Member, (CHAT.id, BOHDAN.id))).reputation = 10
        await s.commit()

    await react(ANNA, posts[0], "🔥")
    assert "отримує титул «підручний»" in bot.texts()[-1]
    calls = len(bot.calls)
    for m in posts[1:7]:
        await react(ANNA, m, "👎")  # 11 -> 5, through two titles
    clock[0] += 300
    await reactions.announce_missed_titles(app)
    assert len(bot.calls) == calls  # still quiet

    clock[0] += 301
    await reactions.announce_missed_titles(app)
    await reactions.announce_missed_titles(app)
    assert len(bot.calls) == calls + 1  # one summary for the whole series
    assert "понижено до «каловічок» (+5)" in bot.texts()[-1]

    # there and back again within the cooldown: the chat already knows the right title
    await react(ANNA, posts[7], "🔥")  # 6: проходимець
    await react(ANNA, posts[7], None)  # 5 again
    clock[0] += 601
    await reactions.announce_missed_titles(app)
    assert len(bot.calls) == calls + 1

    # the nightly summary has already told about the new title
    clock[0] += 1
    await react(ANNA, posts[7], "🔥")  # announced: проходимець
    await react(ANNA, posts[7], None)  # missed: каловічок
    reactions.title_shown(app, CHAT.id, BOHDAN.id, 5)
    calls = len(bot.calls)
    clock[0] += 601
    await reactions.announce_missed_titles(app)
    assert len(bot.calls) == calls


async def test_toggling_restriction_does_not_spam(env, sessionmaker, monkeypatch):  # noqa: F811
    """Real case: one member adds and removes a reaction on someone with 0 reputation."""
    from bot.handlers import reactions
    from tests.test_dispatch import env_app

    bot, say, react = env
    app = env_app(bot)
    clock = [1000.0]
    monkeypatch.setattr(reactions.monotime, "monotonic", lambda: clock[0])
    m = await say(BOHDAN, "привіт")
    calls = len(bot.calls)
    for _ in range(5):
        await react(ANNA, m, "👎")
        clock[0] += 2
        await react(ANNA, m, None)
        clock[0] += 2
    assert len(bot.calls) == calls + 1 and "тепер «опущений»" in bot.texts()[-1]

    clock[0] += 601
    await reactions.announce_missed_titles(app)
    assert len(bot.calls) == calls + 2 and "більше не «опущений»" in bot.texts()[-1]
    clock[0] += 601
    await reactions.announce_missed_titles(app)
    assert len(bot.calls) == calls + 2


def test_invisible_names_are_replaced():
    from bot.utils import visible_name

    assert visible_name(1, "musa", "\ufe0e") == "@musa"
    assert visible_name(1, None, "\u3164", "\u200b") == "1"
    assert visible_name(1, "kraizz", "🌹") == "🌹"
    assert visible_name(1, "x", "Ⴀⵔⵔ", None) == "Ⴀⵔⵔ"
    assert visible_name(1, "x", "Оля", "К") == "Оля К"
