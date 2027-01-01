from bot.whats_new import NOTES, Note, announce_updates
from tests.test_dispatch import env, env_app  # noqa: F401  (fixture)

A, B, C = Note("a", "перше"), Note("b", "друге"), Note("c", "третє")


async def test_each_note_is_posted_once(env):  # noqa: F811
    bot, _, _ = env
    app = env_app(bot)
    await announce_updates(app, [A, B])
    assert "друге" in bot.texts()[-1] and "перше" not in bot.texts()[-1]
    await announce_updates(app, [A, B])  # restart
    assert len(bot.calls) == 1
    await announce_updates(app, [A, B, C])
    assert len(bot.calls) == 2 and "третє" in bot.texts()[-1] and "друге" not in bot.texts()[-1]


async def test_old_notes_may_be_removed(env):  # noqa: F811
    bot, _, _ = env
    app = env_app(bot)
    await announce_updates(app, [A])
    await announce_updates(app, [B, C])
    assert "друге" in bot.texts()[-1] and "третє" in bot.texts()[-1]
    await announce_updates(app, [B, C])
    assert len(bot.calls) == 2


def test_real_notes():
    assert len({n.id for n in NOTES}) == len(NOTES)
    assert all(len(n.text) < 1000 for n in NOTES)
